"""Client Portal 结构化 Change Request（TASK-065）：客户提交 → FDE 影响评估 → 风险分档批准。

使用说明：
    cr = submit_change_request(data_dir, engagement_id="e1", actor_email="rev@c.com",
                               actor_role="client_reviewer", title="加导出", description="需要 CSV 导出")
    cr = assess_change_request(data_dir, engagement_id="e1", cr_id=cr.cr_id, actor_email="fde@x.com",
                               actor_role="fde", risk_tier="high", impact_analysis="影响 AC-1，+2 人日")
    cr = decide_change_request(data_dir, engagement_id="e1", cr_id=cr.cr_id, actor_email="biz@c.com",
                               actor_role="client_approver", approval_role="business")
    cr = decide_change_request(data_dir, engagement_id="e1", cr_id=cr.cr_id, actor_email="risk@c.com",
                               actor_role="client_approver", approval_role="risk")   # → approved

状态机：
    requested ──assess(standard)──────────────▶ approved（预授权，FDE 记一条 preauthorized）
    requested ──assess(normal/high/emergency)─▶ pending_approval
    pending_approval ──decide──▶ approved | rejected（终态，之后一律 already_decided）

风险分档批准规则：
- normal    ：任一 client_approver 一票定（step="approver"）。
- high      ：client_approver 串行 business → risk；步骤不符 wrong_step；两步邮箱必须不同（same_email）。
- emergency ：先 actor_role="fde_lead"（step="fde_lead"），再任一 client_approver（step="client"，
              approval_role 不限，仅记录）；先来 client 或 fde_lead 重复 → wrong_step；两步邮箱必须不同。
- 任何一步 rejected → 整单 rejected；提交人本人决定 → self_approval_forbidden（即使是 approver）。

存储：<data_dir>/fde/engagements/<id>/portal/change-requests/<cr_id>.json（原子写，store.LOCK 保护）。
提交前确认 Engagement 存在（TASK-085）：不存在 → not_found，不建目录/CR 文件/审计。
本模块不涉及 token / OTP，审计复用 v2.portal.auth.append_audit。
"""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _now, _parse, append_audit
from .models import PortalError

# ---------------------------------------------------------------- 常量

STATUSES: tuple[str, ...] = ("requested", "pending_approval", "approved", "rejected")
TERMINAL_STATUSES: tuple[str, ...] = ("approved", "rejected")
RISK_TIERS: tuple[str, ...] = ("standard", "normal", "high", "emergency")   # 存储时还允许 "" = 未评估
DECISIONS: tuple[str, ...] = ("approved", "rejected")
SUBMITTER_ROLES: tuple[str, ...] = ("client_reviewer", "client_approver")
ASSESSOR_ROLE = "fde"
FDE_LEAD_ROLE = "fde_lead"
APPROVER_ROLE = "client_approver"
HIGH_STEPS: tuple[str, ...] = ("business", "risk")          # high：串行顺序
EMERGENCY_STEPS: tuple[str, ...] = ("fde_lead", "client")   # emergency：串行顺序
OBJECT_TYPE = "change_request"
#: TASK-087：紧急变更 24h 复盘期限与可登记复盘的角色
POST_REVIEW_ROLES: tuple[str, ...] = ("fde", "fde_lead")
POST_REVIEW_HOURS = 24
#: 标准预授权目录固定位置：<data_dir>/fde/portal/standard-catalog.json
STANDARD_CATALOG_RELPATH: tuple[str, ...] = ("fde", "portal", "standard-catalog.json")


class ChangeRequestError(PortalError):
    """CR 错误码：invalid / forbidden / not_found / corrupt / risk_tier_invalid / decision_invalid /
    invalid_state / already_decided / self_approval_forbidden / wrong_step / same_email。"""


@dataclass(frozen=True)
class ChangeRequest:
    cr_id: str
    engagement_id: str
    title: str
    description: str
    rationale: str = ""
    expected_date: str = ""
    affected_ac_ids: tuple[str, ...] = ()
    submitted_by_email: str = ""
    status: str = "requested"
    risk_tier: str = ""
    impact_analysis: str = ""
    assessed_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    approvals: tuple[dict, ...] = ()
    # TASK-087：旧 JSON 缺这些键时按默认空读入（向后兼容）
    catalog_ref: str = ""
    catalog_version: str = ""
    post_review_due_at: str = ""
    post_review: dict[str, Any] = field(default_factory=dict)
    # v4.4 D-048：FDE 代客起草双字段留痕（旧 JSON 缺失按 "" 兼容；drafted_by_actor 锁定认证操作员身份防主令牌自批）
    drafted_by_fde: str = ""
    on_behalf_of_email: str = ""
    drafted_by_actor: str = ""

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["affected_ac_ids"] = list(self.affected_ac_ids)
        data["approvals"] = [dict(a) for a in self.approvals]
        data["post_review"] = dict(self.post_review)
        if not data.get("drafted_by_actor"):
            data.pop("drafted_by_actor", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChangeRequest":
        names = {f.name for f in fields(cls)}
        picked = {k: v for k, v in data.items() if k in names}   # 忽略多余键（向前兼容）
        picked["affected_ac_ids"] = tuple(str(x) for x in picked.get("affected_ac_ids") or ())
        picked["approvals"] = tuple(dict(a) for a in picked.get("approvals") or () if isinstance(a, dict))
        for key in ("catalog_ref", "catalog_version", "post_review_due_at", "drafted_by_fde", "on_behalf_of_email", "drafted_by_actor"):
            if key in picked:
                picked[key] = "" if picked[key] is None else str(picked[key])
        if "post_review" in picked:
            pr = picked["post_review"]
            picked["post_review"] = dict(pr) if isinstance(pr, dict) else {}
        return cls(**picked)


# ---------------------------------------------------------------- 存储

def change_requests_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "change-requests"


def _check_engagement(engagement_id: str) -> str:
    eid = str(engagement_id or "").strip()
    if not store.is_safe_id(eid):
        raise ChangeRequestError("invalid", "engagement_id 非法")
    return eid


def _require_engagement(data_dir: Path, eid: str) -> None:
    """TASK-085：创建型入口前置校验——Engagement 必须已存在（不存在/非法/读失败 → not_found）。"""
    try:
        fde_store.load_engagement(Path(data_dir), eid)
    except Exception as exc:   # noqa: BLE001 —— 不存在/坏 JSON/字段非法都按 not_found，不逃成 500
        raise ChangeRequestError("not_found", f"engagement 不存在：{eid}") from exc


def _new_cr_id() -> str:
    """cr_ + 96-bit 随机十六进制。"""
    return f"cr_{secrets.token_hex(12)}"


def _path(data_dir: Path, engagement_id: str, cr_id: str) -> Path:
    return change_requests_dir(data_dir, engagement_id) / f"{cr_id}.json"


# ---------------------------------------------------------------- 标准预授权目录（TASK-087）

def standard_catalog_path(data_dir: Path) -> Path:
    """标准预授权目录文件：<data_dir>/fde/portal/standard-catalog.json。"""
    return Path(data_dir).joinpath(*STANDARD_CATALOG_RELPATH)


def load_standard_catalog(data_dir: Path) -> dict[str, Any] | None:
    """只读加载标准预授权目录；文件不存在 → None；存在但结构非法 → corrupt（fail-closed）。

    schema：{"version": 非空字符串, "entries": [{"id": 非空字符串, "title": 非空字符串,
    "enabled": bool（缺省 true）}]}；未知字段忽略；空 entries 合法（表示没有预授权条目）。
    纯只读：绝不创建目录/文件。"""
    path = standard_catalog_path(data_dir)
    if not path.exists():
        return None
    if not path.is_file():
        raise ChangeRequestError("corrupt", "标准预授权目录不是普通文件")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ChangeRequestError("corrupt", "标准预授权目录损坏") from exc
    if not isinstance(raw, dict):
        raise ChangeRequestError("corrupt", "标准预授权目录必须是 JSON 对象")
    version = raw.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ChangeRequestError("corrupt", "标准预授权目录 version 必须是非空字符串")
    entries_raw = raw.get("entries")
    if not isinstance(entries_raw, list):
        raise ChangeRequestError("corrupt", "标准预授权目录 entries 必须是数组")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in entries_raw:
        if not isinstance(item, dict):
            raise ChangeRequestError("corrupt", "标准预授权目录条目必须是对象")
        entry_id, title = item.get("id"), item.get("title")
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise ChangeRequestError("corrupt", "标准预授权目录条目的 id 必须是非空字符串")
        if not isinstance(title, str) or not title.strip():
            raise ChangeRequestError("corrupt", "标准预授权目录条目的 title 必须是非空字符串")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ChangeRequestError("corrupt", "标准预授权目录条目的 enabled 必须是布尔值")
        clean_id = entry_id.strip()
        if clean_id in seen:
            raise ChangeRequestError("corrupt", f"标准预授权目录 id 重复：{clean_id}")
        seen.add(clean_id)
        entries.append({"id": clean_id, "title": title.strip(), "enabled": enabled})
    return {"version": version.strip(), "entries": entries}


def _save(data_dir: Path, cr: ChangeRequest, *, expected_version: int | None = None) -> None:
    repo = store._ha_repo(data_dir)
    if repo is not None:
        repo.put_document(
            "portal_cr",
            f"{cr.engagement_id}:{cr.cr_id}",
            cr.engagement_id,
            cr.as_dict(),
            expected_version=expected_version,
        )
        return
    store._write_json(_path(data_dir, cr.engagement_id, cr.cr_id), cr.as_dict())
    from v2.fde import event_broker as fde_event_broker

    fde_event_broker.publish_portal_update(data_dir, cr.engagement_id, kind="portal_cr")


def _load_cr_with_version(data_dir: Path, engagement_id: str, cr_id: str) -> tuple[ChangeRequest, int | None]:
    eid = _check_engagement(engagement_id)
    if not store.is_safe_id(str(cr_id or "")):
        raise ChangeRequestError("not_found", f"CR 不存在：{cr_id}")
    repo = store._ha_repo(data_dir)
    if repo is not None:
        data, ver = repo.get_document_with_version("portal_cr", f"{eid}:{cr_id}")
        if data is None:
            raise ChangeRequestError("not_found", f"CR 不存在：{cr_id}")
        try:
            return ChangeRequest.from_dict(data), ver
        except TypeError as exc:
            raise ChangeRequestError("corrupt", f"CR 字段缺失：{cr_id}") from exc
    return load_change_request(data_dir, engagement_id, cr_id), None


def load_change_request(data_dir: Path, engagement_id: str, cr_id: str) -> ChangeRequest:
    """按 id 读取；不存在（含非法 id）→ not_found，文件损坏 → corrupt。"""
    eid = _check_engagement(engagement_id)
    if not store.is_safe_id(str(cr_id or "")):
        raise ChangeRequestError("not_found", f"CR 不存在：{cr_id}")
    repo = store._ha_repo(data_dir)
    if repo is not None:
        data = repo.get_document("portal_cr", f"{eid}:{cr_id}")
        if data is None:
            raise ChangeRequestError("not_found", f"CR 不存在：{cr_id}")
        try:
            return ChangeRequest.from_dict(data)
        except TypeError as exc:
            raise ChangeRequestError("corrupt", f"CR 字段缺失：{cr_id}") from exc
    path = _path(data_dir, eid, cr_id)
    if not path.is_file():
        raise ChangeRequestError("not_found", f"CR 不存在：{cr_id}")
    data = store._read_json(path)
    if data is None:
        raise ChangeRequestError("corrupt", f"CR 文件损坏：{cr_id}")
    try:
        return ChangeRequest.from_dict(data)
    except TypeError as exc:
        raise ChangeRequestError("corrupt", f"CR 字段缺失：{cr_id}") from exc


def list_change_requests(data_dir: Path, engagement_id: str, status: str | None = None) -> list[ChangeRequest]:
    """列出该 engagement 的 CR，按 (created_at, cr_id) 稳定排序；坏文件跳过；可按 status 过滤。"""
    eid = _check_engagement(engagement_id)
    if status is not None and status not in STATUSES:
        raise ChangeRequestError("invalid", f"status 必须是 {STATUSES} 之一")
    rows: list[ChangeRequest] = []
    repo = store._ha_repo(data_dir)
    if repo is not None:
        for _key, data in repo.list_documents("portal_cr", engagement_id=eid):
            if not isinstance(data, dict):
                continue
            try:
                cr = ChangeRequest.from_dict(data)
            except TypeError:
                continue
            if status is not None and cr.status != status:
                continue
            rows.append(cr)
        rows.sort(key=lambda c: (c.created_at, c.cr_id))
        return rows
    folder = change_requests_dir(data_dir, eid)
    if folder.is_dir():
        for path in folder.glob("*.json"):
            data = store._read_json(path)
            if data is None:
                continue
            try:
                cr = ChangeRequest.from_dict(data)
            except TypeError:
                continue
            if status is not None and cr.status != status:
                continue
            rows.append(cr)
    rows.sort(key=lambda c: (c.created_at, c.cr_id))
    return rows


# ---------------------------------------------------------------- 通用工具

def _clean_email(actor_email: str) -> str:
    email = str(actor_email or "").strip().lower()
    if not email or "@" not in email:
        raise ChangeRequestError("invalid", "actor_email 不能为空")
    return email


def _audit(data_dir: Path, *, action: str, cr: ChangeRequest, actor_email: str, actor_role: str,
           result: str, detail: dict, ts: datetime) -> None:
    append_audit(
        data_dir, action=action, engagement_id=cr.engagement_id,
        actor_email=actor_email, actor_role=actor_role,
        object_type=OBJECT_TYPE, object_id=cr.cr_id, result=result,
        detail=detail, now=ts,
    )


# ---------------------------------------------------------------- 提交

def submit_change_request(
    data_dir: Path,
    *,
    engagement_id: str,
    actor_email: str,
    actor_role: str,
    title: str,
    description: str,
    rationale: str = "",
    expected_date: str = "",
    affected_ac_ids: Sequence[str] = (),
    now: datetime | None = None,
) -> ChangeRequest:
    """客户提交 CR（仅 client_reviewer / client_approver），初始 requested。"""
    ts = _now(now)
    if actor_role not in SUBMITTER_ROLES:
        raise ChangeRequestError("forbidden", f"只有 {SUBMITTER_ROLES} 可以提交 CR")
    email = _clean_email(actor_email)
    eid = _check_engagement(engagement_id)
    title_s = str(title or "").strip()
    desc_s = str(description or "").strip()
    if not title_s:
        raise ChangeRequestError("invalid", "title 不能为空")
    if not desc_s:
        raise ChangeRequestError("invalid", "description 不能为空")
    if isinstance(affected_ac_ids, str):   # 防止把 "AC-1" 拆成字符
        affected_ac_ids = (affected_ac_ids,)
    acs: list[str] = []
    for ac in affected_ac_ids or ():
        ac_s = str(ac or "").strip()
        if ac_s and ac_s not in acs:   # 去重保序
            acs.append(ac_s)
    _require_engagement(data_dir, eid)   # TASK-085：孤儿 Engagement → not_found，锁前拒绝不落盘

    with store.portal_process_lock(data_dir):
        cr_id = _new_cr_id()
        while _path(data_dir, eid, cr_id).exists():   # 极小概率碰撞：重抽
            cr_id = _new_cr_id()
        stamp = _iso(ts)
        cr = ChangeRequest(
            cr_id=cr_id, engagement_id=eid, title=title_s, description=desc_s,
            rationale=str(rationale or "").strip(), expected_date=str(expected_date or "").strip(),
            affected_ac_ids=tuple(acs), submitted_by_email=email, status="requested", risk_tier="",
            created_at=stamp, updated_at=stamp,
        )
        _save(data_dir, cr)
        _audit(data_dir, action="change_request_submitted", cr=cr, actor_email=email,
               actor_role=actor_role, result="requested",
               detail={"title": title_s, "affected_ac_ids": list(acs)}, ts=ts)
    return cr


def draft_change_request_for_client(
    data_dir: Path,
    *,
    engagement_id: str,
    fde_email: str,
    actor_role: str = ASSESSOR_ROLE,
    on_behalf_of_email: str,
    title: str,
    description: str,
    risk_tier: str,
    impact_analysis: str,
    rationale: str = "",
    expected_date: str = "",
    affected_ac_ids: Sequence[str] = (),
    catalog_ref: str = "",
    catalog_version: str = "",
    actor_id: str = "",
    now: datetime | None = None,
) -> ChangeRequest:
    """v4.4 D-048：FDE 代单老板/小微客户起草并评估 CR，记录双主体留痕，交由客户批准人独立签认。

    - 仅允许 `fde` / `fde_lead` 调用；
    - `submitted_by_email` 与 `drafted_by_fde` 均真实记录 FDE 邮箱（绝不冒充客户提交），
      `on_behalf_of_email` 显式记录被代表的客户邮箱；
    - 客户批准人在 `decide_change_request` 中若非 FDE 起草人本人即可正常批准，化解单老板自审死锁。
    """
    ts = _now(now)
    if actor_role not in (ASSESSOR_ROLE, FDE_LEAD_ROLE):
        raise ChangeRequestError("forbidden", "只有 fde / fde_lead 可以代客起草变更单")
    fde_clean = _clean_email(fde_email)
    client_clean = _clean_email(on_behalf_of_email)
    eid = _check_engagement(engagement_id)
    title_s = str(title or "").strip()
    desc_s = str(description or "").strip()
    impact_s = str(impact_analysis or "").strip()
    if not title_s:
        raise ChangeRequestError("invalid", "title 不能为空")
    if not desc_s:
        raise ChangeRequestError("invalid", "description 不能为空")
    if risk_tier not in RISK_TIERS:
        raise ChangeRequestError("risk_tier_invalid", f"risk_tier 必须是 {RISK_TIERS} 之一")
    if not impact_s:
        raise ChangeRequestError("invalid", "impact_analysis 不能为空")
    if isinstance(affected_ac_ids, str):
        affected_ac_ids = (affected_ac_ids,)
    acs: list[str] = []
    for ac in affected_ac_ids or ():
        ac_s = str(ac or "").strip()
        if ac_s and ac_s not in acs:
            acs.append(ac_s)
    _require_engagement(data_dir, eid)

    with store.portal_process_lock(data_dir):
        cr_id = _new_cr_id()
        while _path(data_dir, eid, cr_id).exists():
            cr_id = _new_cr_id()
        stamp = _iso(ts)
        approvals_tuple: tuple[dict[str, Any], ...] = ()
        status_val = "pending_approval"
        ref = ""
        ver_s = ""
        if risk_tier == "standard":
            ref = catalog_ref.strip() if isinstance(catalog_ref, str) else ""
            ver_s = catalog_version.strip() if isinstance(catalog_version, str) else ""
            if not ref or not ver_s:
                raise ChangeRequestError("standard_not_preauthorized", "standard 档必须提供 catalog_ref 与 catalog_version")
            catalog = load_standard_catalog(data_dir)
            if catalog is None or catalog["version"] != ver_s or not any(
                e["id"] == ref and e.get("enabled") is not False for e in catalog["entries"]
            ):
                raise ChangeRequestError("standard_not_preauthorized", "standard 档未命中已启用预授权目录")
            approvals_tuple = (
                {
                    "step": "preauthorized",
                    "email": fde_clean,
                    "role": actor_role,
                    "approval_role": "",
                    "decision": "approved",
                    "comment": "",
                    "at": stamp,
                    "catalog_ref": ref,
                    "catalog_version": ver_s,
                },
            )
            status_val = "approved"

        cr = ChangeRequest(
            cr_id=cr_id,
            engagement_id=eid,
            title=title_s,
            description=desc_s,
            rationale=str(rationale or "").strip(),
            expected_date=str(expected_date or "").strip(),
            affected_ac_ids=tuple(acs),
            submitted_by_email=fde_clean,
            status=status_val,
            risk_tier=risk_tier,
            impact_analysis=impact_s,
            assessed_by=fde_clean,
            created_at=stamp,
            updated_at=stamp,
            approvals=approvals_tuple,
            catalog_ref=ref,
            catalog_version=ver_s,
            drafted_by_fde=fde_clean,
            on_behalf_of_email=client_clean,
            drafted_by_actor=str(actor_id or "").strip()[:120],
        )
        _save(data_dir, cr)
        _audit(
            data_dir,
            action="change_request_drafted_for_client",
            cr=cr,
            actor_email=fde_clean,
            actor_role=actor_role,
            result=cr.status,
            detail={
                "title": title_s,
                "risk_tier": risk_tier,
                "on_behalf_of_email": client_clean,
                "affected_ac_ids": list(acs),
            },
            ts=ts,
        )
    return cr


# ---------------------------------------------------------------- 评估

def assess_change_request(
    data_dir: Path,
    *,
    engagement_id: str,
    cr_id: str,
    actor_email: str,
    actor_role: str,
    risk_tier: str,
    impact_analysis: str,
    catalog_ref: str = "",
    catalog_version: str = "",
    actor_id: str = "",
    now: datetime | None = None,
) -> ChangeRequest:
    """FDE 影响评估：standard 必须命中版本化预授权目录才 approved；其它分档进入 pending_approval。

    TASK-087：standard 需非空 catalog_ref + catalog_version 且匹配目录中已启用条目，否则
    standard_not_preauthorized（不写盘/不审计/不改状态）；目录损坏 → corrupt。
    其它分档忽略目录参数。"""
    ts = _now(now)
    if actor_role != ASSESSOR_ROLE:
        raise ChangeRequestError("forbidden", "只有 fde 可以评估 CR")
    email = _clean_email(actor_email)
    if risk_tier not in RISK_TIERS:
        raise ChangeRequestError("risk_tier_invalid", f"risk_tier 必须是 {RISK_TIERS} 之一")
    impact = str(impact_analysis or "").strip()
    if not impact:
        raise ChangeRequestError("invalid", "impact_analysis 不能为空")

    from v2.fde import pg_repository as fde_pg_repo

    with store.portal_process_lock(data_dir):
        for _attempt in range(3):
            cr, ver = _load_cr_with_version(data_dir, engagement_id, cr_id)
            if cr.status != "requested":
                raise ChangeRequestError("invalid_state", f"仅 requested 可评估，当前 {cr.status}")
            stamp = _iso(ts)
            if risk_tier == "standard":
                ref = catalog_ref.strip() if isinstance(catalog_ref, str) else ""
                ver_s = catalog_version.strip() if isinstance(catalog_version, str) else ""
                if not ref or not ver_s:
                    raise ChangeRequestError("standard_not_preauthorized",
                                             "standard 档必须提供 catalog_ref 与 catalog_version")
                catalog = load_standard_catalog(data_dir)   # 损坏 → corrupt 上抛（fail-closed）
                if catalog is None:
                    raise ChangeRequestError("standard_not_preauthorized",
                                             "标准预授权目录不存在，standard 档不可预授权")
                if catalog["version"] != ver_s:
                    raise ChangeRequestError("standard_not_preauthorized",
                                             "catalog_version 与标准预授权目录版本不符")
                if not any(e["id"] == ref and e.get("enabled") is not False
                           for e in catalog["entries"]):
                    raise ChangeRequestError("standard_not_preauthorized",
                                             f"catalog_ref 未命中已启用的预授权条目：{ref}")
                entry = {"step": "preauthorized", "email": email, "role": ASSESSOR_ROLE,
                         "approval_role": "", "decision": "approved", "comment": "", "at": stamp,
                         "catalog_ref": ref, "catalog_version": ver_s}
                cr = replace(cr, status="approved", risk_tier=risk_tier, impact_analysis=impact,
                             assessed_by=email, updated_at=stamp, catalog_ref=ref,
                             catalog_version=ver_s, approvals=cr.approvals + (entry,))
                action = "change_request_preapproved"
            else:
                cr = replace(cr, status="pending_approval", risk_tier=risk_tier, impact_analysis=impact,
                             assessed_by=email, updated_at=stamp)
                action = "change_request_assessed"
            try:
                _save(data_dir, cr, expected_version=ver)
            except fde_pg_repo.HaStorageError as exc:
                if exc.code == "version_conflict" and _attempt < 2:
                    continue
                raise ChangeRequestError("invalid_state", "变更单状态发生并发冲突，请刷新后重试") from None
            _audit(data_dir, action=action, cr=cr, actor_email=email, actor_role=actor_role,
                   result=cr.status, detail={"risk_tier": risk_tier}, ts=ts)
            return cr
    raise ChangeRequestError("invalid_state", "变更单评估发生并发冲突")


# ---------------------------------------------------------------- 决定

def _resolve_step(cr: ChangeRequest, email: str, actor_role: str, approval_role: str) -> tuple[str, bool]:
    """按风险分档算出本票的 step，并返回“本票批准后是否整单完成”。不合规直接抛错。"""
    done = [a for a in cr.approvals if a.get("decision") == "approved"]

    if cr.risk_tier == "normal":
        if actor_role != APPROVER_ROLE:
            raise ChangeRequestError("forbidden", "normal 档只能由 client_approver 决定")
        return "approver", True

    if cr.risk_tier == "high":
        if actor_role != APPROVER_ROLE:
            raise ChangeRequestError("forbidden", "high 档只能由 client_approver 决定")
        expected = HIGH_STEPS[len(done)] if len(done) < len(HIGH_STEPS) else ""
        if not expected:
            raise ChangeRequestError("already_decided", "high 档已完成双签")
        if approval_role != expected:
            raise ChangeRequestError("wrong_step", f"当前应由 approval_role={expected} 决定")
        if any(a.get("email") == email for a in done):
            raise ChangeRequestError("same_email", "同一邮箱不能占据两个审批步骤")
        return expected, expected == HIGH_STEPS[-1]

    if cr.risk_tier == "emergency":
        if actor_role not in (FDE_LEAD_ROLE, APPROVER_ROLE):
            raise ChangeRequestError("forbidden", "emergency 档只能由 fde_lead 与 client_approver 决定")
        expected = EMERGENCY_STEPS[len(done)] if len(done) < len(EMERGENCY_STEPS) else ""
        if not expected:
            raise ChangeRequestError("already_decided", "emergency 档已完成双签")
        need_role = FDE_LEAD_ROLE if expected == "fde_lead" else APPROVER_ROLE
        if actor_role != need_role:
            raise ChangeRequestError("wrong_step", f"当前应由 {need_role} 决定")
        if any(a.get("email") == email for a in done):
            raise ChangeRequestError("same_email", "同一邮箱不能占据两个审批步骤")
        return expected, expected == EMERGENCY_STEPS[-1]

    # pending_approval 却无有效分档：数据不一致，拒绝处理
    raise ChangeRequestError("invalid_state", f"未知的 risk_tier：{cr.risk_tier!r}")


def decide_change_request(
    data_dir: Path,
    *,
    engagement_id: str,
    cr_id: str,
    actor_email: str,
    actor_role: str,
    approval_role: str = "",
    decision: str = "approved",
    comment: str = "",
    actor_id: str = "",
    now: datetime | None = None,
) -> ChangeRequest:
    """对 pending_approval 的 CR 投一票；任一拒绝即 rejected，按分档凑齐批准即 approved。"""
    ts = _now(now)
    if decision not in DECISIONS:
        raise ChangeRequestError("decision_invalid", f"decision 必须是 {DECISIONS} 之一")
    email = _clean_email(actor_email)
    clean_actor_id = str(actor_id or "").strip()[:120]
    approval_role = str(approval_role or "").strip()

    from v2.fde import pg_repository as fde_pg_repo

    with store.portal_process_lock(data_dir):
        for _attempt in range(3):
            cr, ver = _load_cr_with_version(data_dir, engagement_id, cr_id)
            if cr.status in TERMINAL_STATUSES:
                raise ChangeRequestError("already_decided", f"CR 已是终态：{cr.status}")
            if cr.status != "pending_approval":
                raise ChangeRequestError("invalid_state", f"仅 pending_approval 可决定，当前 {cr.status}")
            if (
                email == cr.submitted_by_email
                or (cr.drafted_by_fde and email == cr.drafted_by_fde)
                or (cr.drafted_by_actor and clean_actor_id and clean_actor_id == cr.drafted_by_actor)
            ):
                raise ChangeRequestError("self_approval_forbidden", "提交人或代客起草人不能决定自己的 CR")
            step, completes = _resolve_step(cr, email, actor_role, approval_role)

            stamp = _iso(ts)
            entry = {"step": step, "email": email, "role": actor_role, "approval_role": approval_role,
                     "decision": decision, "comment": str(comment or ""), "at": stamp}
            if decision == "rejected":
                new_status = "rejected"
            elif completes:
                new_status = "approved"
            else:
                new_status = "pending_approval"
            updates: dict[str, Any] = {"status": new_status, "updated_at": stamp,
                                       "approvals": cr.approvals + (entry,)}
            # TASK-087：紧急 CR 最终批准（客户票完成）时记录放行时间 + 24h 复盘期限；已有 due 不改写
            if new_status == "approved" and cr.risk_tier == "emergency" and not cr.post_review_due_at:
                updates["post_review_due_at"] = _iso(ts + timedelta(hours=POST_REVIEW_HOURS))
            cr = replace(cr, **updates)
            try:
                _save(data_dir, cr, expected_version=ver)
            except fde_pg_repo.HaStorageError as exc:
                if exc.code == "version_conflict" and _attempt < 2:
                    continue
                raise ChangeRequestError("invalid_state", "变更单审批发生并发冲突，请刷新后重试") from None
            _audit(data_dir, action="change_request_decision", cr=cr, actor_email=email,
                   actor_role=actor_role, result=decision,
                   detail={"step": step, "approval_role": approval_role, "risk_tier": cr.risk_tier,
                           "status": new_status},
                   ts=ts)
            return cr
    raise ChangeRequestError("invalid_state", "变更单审批发生并发冲突")


# ---------------------------------------------------------------- 紧急变更 24h 复盘（TASK-087）

def _post_review_complete(post_review: Any) -> bool:
    """post_review 是否四个字段齐全（summary / evidence_refs / reviewed_by / reviewed_at）。"""
    if not isinstance(post_review, dict):
        return False
    summary = post_review.get("summary")
    refs = post_review.get("evidence_refs")
    reviewed_by = post_review.get("reviewed_by")
    reviewed_at = post_review.get("reviewed_at")
    refs_ok = isinstance(refs, (list, tuple)) and any(
        isinstance(x, str) and x.strip() for x in refs)
    return (isinstance(summary, str) and bool(summary.strip())
            and refs_ok
            and isinstance(reviewed_by, str) and bool(reviewed_by.strip())
            and isinstance(reviewed_at, str) and bool(reviewed_at.strip()))


def _due_overdue(due_at: str, ts: datetime) -> bool:
    """当 now 是否已到/超过复盘期限；期限不可解析时按已逾期 fail-closed。"""
    try:
        due = _parse(str(due_at))
    except (TypeError, ValueError):
        return True
    return ts >= due


def record_post_review(
    data_dir: Path,
    *,
    engagement_id: str,
    cr_id: str,
    actor_email: str,
    actor_role: str,
    summary: str,
    evidence_refs: Sequence[str] | str,
    now: datetime | None = None,
) -> ChangeRequest:
    """登记已批准紧急 CR 的 24h 复盘结论（只允许 fde / fde_lead；不可重复覆盖）。

    evidence_refs 只存标识/描述，不存文件内容；单个字符串按一条引用处理，不拆字符。
    只写 post_review（与 updated_at），不改 post_review_due_at / approvals / status。"""
    ts = _now(now)
    if actor_role not in POST_REVIEW_ROLES:
        raise ChangeRequestError("forbidden", f"只有 {POST_REVIEW_ROLES} 可以登记紧急变更复盘")
    email = _clean_email(actor_email)
    summary_s = str(summary or "").strip()
    if not summary_s:
        raise ChangeRequestError("invalid", "summary 不能为空")
    if isinstance(evidence_refs, str):
        evidence_refs = [evidence_refs]
    elif not isinstance(evidence_refs, (list, tuple)):
        raise ChangeRequestError("invalid", "evidence_refs 必须是字符串序列")
    refs: list[str] = []
    for item in evidence_refs:
        if not isinstance(item, str):
            raise ChangeRequestError("invalid", "evidence_refs 必须全部是字符串")
        ref_s = item.strip()
        if ref_s and ref_s not in refs:   # 去空、去重保序
            refs.append(ref_s)
    if not refs:
        raise ChangeRequestError("invalid", "evidence_refs 至少需要一条非空引用")

    from v2.fde import pg_repository as fde_pg_repo

    with store.portal_process_lock(data_dir):
        for _attempt in range(3):
            cr, ver = _load_cr_with_version(data_dir, engagement_id, cr_id)
            if cr.risk_tier != "emergency" or cr.status != "approved" or not cr.post_review_due_at:
                raise ChangeRequestError(
                    "invalid_state", "仅已批准且带复盘期限的 emergency CR 可登记复盘")
            if cr.post_review:
                raise ChangeRequestError("invalid_state", "该紧急 CR 已登记过复盘，不可重复覆盖")
            stamp = _iso(ts)
            post_review = {"summary": summary_s, "evidence_refs": list(refs),
                           "reviewed_by": email, "reviewed_at": stamp}
            cr = replace(cr, post_review=post_review, updated_at=stamp)
            try:
                _save(data_dir, cr, expected_version=ver)
            except fde_pg_repo.HaStorageError as exc:
                if exc.code == "version_conflict" and _attempt < 2:
                    continue
                raise ChangeRequestError("invalid_state", "紧急变更复盘登记发生并发冲突，请重试") from None
            _audit(data_dir, action="emergency_post_review_recorded", cr=cr, actor_email=email,
                   actor_role=actor_role, result="ok",
                   detail={"evidence_ref_count": len(refs),
                           "post_review_due_at": cr.post_review_due_at,
                           "overdue": _due_overdue(cr.post_review_due_at, ts)},
                   ts=ts)
            return cr
    raise ChangeRequestError("invalid_state", "紧急变更复盘登记发生并发冲突")


def emergency_post_review_state(
    data_dir: Path,
    engagement_id: str,
    *,
    now: datetime | None = None,
) -> dict[str, list[str]]:
    """只读统计该 engagement 的紧急 CR 复盘状态：pending / overdue / completed（按 cr_id 排序）。

    仅统计 risk_tier==emergency 且 status==approved 且 post_review_due_at 非空者；
    旧已批准 emergency 无 due 忽略（不追溯）；completed 优先于期限判断。"""
    ts = _now(now)
    pending: list[str] = []
    overdue: list[str] = []
    completed: list[str] = []
    for cr in list_change_requests(data_dir, engagement_id):
        if cr.risk_tier != "emergency" or cr.status != "approved" or not cr.post_review_due_at:
            continue
        if _post_review_complete(cr.post_review):
            completed.append(cr.cr_id)
        elif _due_overdue(cr.post_review_due_at, ts):
            overdue.append(cr.cr_id)
        else:
            pending.append(cr.cr_id)
    return {"pending": sorted(pending), "overdue": sorted(overdue),
            "completed": sorted(completed)}


__all__ = [
    "STATUSES",
    "RISK_TIERS",
    "DECISIONS",
    "ChangeRequestError",
    "ChangeRequest",
    "change_requests_dir",
    "standard_catalog_path",
    "load_standard_catalog",
    "submit_change_request",
    "draft_change_request_for_client",
    "assess_change_request",
    "decide_change_request",
    "record_post_review",
    "emergency_post_review_state",
    "load_change_request",
    "list_change_requests",
]
