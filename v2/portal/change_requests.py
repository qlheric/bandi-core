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

import secrets
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _now, append_audit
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

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["affected_ac_ids"] = list(self.affected_ac_ids)
        data["approvals"] = [dict(a) for a in self.approvals]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChangeRequest":
        names = {f.name for f in fields(cls)}
        picked = {k: v for k, v in data.items() if k in names}   # 忽略多余键（向前兼容）
        picked["affected_ac_ids"] = tuple(str(x) for x in picked.get("affected_ac_ids") or ())
        picked["approvals"] = tuple(dict(a) for a in picked.get("approvals") or () if isinstance(a, dict))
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


def _save(data_dir: Path, cr: ChangeRequest) -> None:
    store._write_json(_path(data_dir, cr.engagement_id, cr.cr_id), cr.as_dict())


def load_change_request(data_dir: Path, engagement_id: str, cr_id: str) -> ChangeRequest:
    """按 id 读取；不存在（含非法 id）→ not_found，文件损坏 → corrupt。"""
    eid = _check_engagement(engagement_id)
    if not store.is_safe_id(str(cr_id or "")):
        raise ChangeRequestError("not_found", f"CR 不存在：{cr_id}")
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
    folder = change_requests_dir(data_dir, eid)
    rows: list[ChangeRequest] = []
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

    with store.LOCK:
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
    now: datetime | None = None,
) -> ChangeRequest:
    """FDE 影响评估：standard 直接预授权 approved；其它分档进入 pending_approval。"""
    ts = _now(now)
    if actor_role != ASSESSOR_ROLE:
        raise ChangeRequestError("forbidden", "只有 fde 可以评估 CR")
    email = _clean_email(actor_email)
    if risk_tier not in RISK_TIERS:
        raise ChangeRequestError("risk_tier_invalid", f"risk_tier 必须是 {RISK_TIERS} 之一")
    impact = str(impact_analysis or "").strip()
    if not impact:
        raise ChangeRequestError("invalid", "impact_analysis 不能为空")

    with store.LOCK:
        cr = load_change_request(data_dir, engagement_id, cr_id)
        if cr.status != "requested":
            raise ChangeRequestError("invalid_state", f"仅 requested 可评估，当前 {cr.status}")
        stamp = _iso(ts)
        if risk_tier == "standard":
            entry = {"step": "preauthorized", "email": email, "role": ASSESSOR_ROLE,
                     "approval_role": "", "decision": "approved", "comment": "", "at": stamp}
            cr = replace(cr, status="approved", risk_tier=risk_tier, impact_analysis=impact,
                         assessed_by=email, updated_at=stamp, approvals=cr.approvals + (entry,))
            action = "change_request_preapproved"
        else:
            cr = replace(cr, status="pending_approval", risk_tier=risk_tier, impact_analysis=impact,
                         assessed_by=email, updated_at=stamp)
            action = "change_request_assessed"
        _save(data_dir, cr)
        _audit(data_dir, action=action, cr=cr, actor_email=email, actor_role=actor_role,
               result=cr.status, detail={"risk_tier": risk_tier}, ts=ts)
    return cr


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
    now: datetime | None = None,
) -> ChangeRequest:
    """对 pending_approval 的 CR 投一票；任一拒绝即 rejected，按分档凑齐批准即 approved。"""
    ts = _now(now)
    if decision not in DECISIONS:
        raise ChangeRequestError("decision_invalid", f"decision 必须是 {DECISIONS} 之一")
    email = _clean_email(actor_email)
    approval_role = str(approval_role or "").strip()

    with store.LOCK:
        cr = load_change_request(data_dir, engagement_id, cr_id)
        if cr.status in TERMINAL_STATUSES:
            raise ChangeRequestError("already_decided", f"CR 已是终态：{cr.status}")
        if cr.status != "pending_approval":
            raise ChangeRequestError("invalid_state", f"仅 pending_approval 可决定，当前 {cr.status}")
        if email == cr.submitted_by_email:
            raise ChangeRequestError("self_approval_forbidden", "提交人不能决定自己的 CR")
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
        cr = replace(cr, status=new_status, updated_at=stamp, approvals=cr.approvals + (entry,))
        _save(data_dir, cr)
        _audit(data_dir, action="change_request_decision", cr=cr, actor_email=email,
               actor_role=actor_role, result=decision,
               detail={"step": step, "approval_role": approval_role, "risk_tier": cr.risk_tier,
                       "status": new_status},
               ts=ts)
    return cr


__all__ = [
    "STATUSES",
    "RISK_TIERS",
    "DECISIONS",
    "ChangeRequestError",
    "ChangeRequest",
    "change_requests_dir",
    "submit_change_request",
    "assess_change_request",
    "decide_change_request",
    "load_change_request",
    "list_change_requests",
]
