"""切服前必答门禁卡（Pre-Cutover Checklist · v4.4 Change 4 红队加固版 · 固化 D-075/D-078/D-073/D-066）。

设计边界（纯 Python 标准库，0 新增 PG 表，接入 state_io HA 注册表，严守 R1 / R2 / R6）：
1. 独立侧挂 `<data_dir>/fde/engagements/<eid>/pre-cutover-checklist.json`，绝不触碰
   `engagement.json` 7 字段与客户门户快照 SHA-256；
2. 固化 5 项经 12/31 终验实战验证的必答硬门禁（`day0_admin_bootstrap` / `credential_hygiene` /
   `staff_day0_onboarding` / `dry_run_full_chain` / `detached_daemon_watchdog`）；
3. **红队加固**：
   - 读写双向严格布尔校验（拒绝 `"false"` / `"0"` / `1` 等非 bool 值，防 `bool("false") == True`）；
   - 拒绝空/重复项、校验 `engagement_id` 一致性，损坏文档一律返回 `corrupt`（绝不抛未捕获 500）；
   - File-First 与 HA 双模均维护单调 `version` 并支持 `expected_version` CAS 409 冲突保护；
   - HA 模式通过 `append_validated_event_with_document` 在单一 ACID 事务内原子写入门禁卡 + 签认事件，
     File-First 模式在同一跨进程锁内前置校验事件链并在事件写入失败时回滚文档，杜绝孤儿状态。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import events as fde_events
from . import security_primitives
from . import state_io
from . import store
from .fs_lock import process_file_lock

SCHEMA_VERSION = "bandi-pre-cutover/1.0"
CHECKLIST_FILENAME = "pre-cutover-checklist.json"
ADMIN_ROLES: frozenset[str] = frozenset({"fde_lead", "tenant_admin"})

REQUIRED_PRE_CUTOVER_ITEMS: tuple[dict[str, str], ...] = (
    {
        "item_id": "day0_admin_bootstrap",
        "defect_ref": "D-075",
        "title": "Day-0 建库、超管幂等引导与切后真登录校验",
        "guidance": "确认切服脚本包含生产库建库、老板/超管幂等初始化、管理员提权前置校验及切后实测登录探针",
    },
    {
        "item_id": "credential_hygiene",
        "defect_ref": "D-078a",
        "title": "生产强口令策略、禁止明文传密与首登改密",
        "guidance": "确认禁止 6 位数字等弱口令、禁止通过微信/聊天工具明文发送生产密码，并启用首次登录强制改密",
    },
    {
        "item_id": "staff_day0_onboarding",
        "defect_ref": "D-078b",
        "title": "首批员工生产账号与《员工上岗一页卡》就绪",
        "guidance": "确认上线前同步开通首批一线员工账号、核对最小权限边界并交付 1 页白话上岗指引",
    },
    {
        "item_id": "dry_run_full_chain",
        "defect_ref": "D-073",
        "title": "切服脚本 Dry-Run 全段只读贯通（无早退跳过快检）",
        "guidance": "确认 Dry-Run 实际走过路径解析、切后快检与回滚分支，无提前 exit 0 跳过后段逻辑",
    },
    {
        "item_id": "detached_daemon_watchdog",
        "defect_ref": "D-066",
        "title": "后台常驻进程脱离 Agent Shell / Job Object 验证",
        "guidance": "确认通过用户级自启/看门狗或独立系统服务拉起，关闭当前终端后服务与定时任务仍持续存活",
    },
)
REQUIRED_ITEM_IDS: tuple[str, ...] = tuple(it["item_id"] for it in REQUIRED_PRE_CUTOVER_ITEMS)
_REQUIRED_BY_ID: Mapping[str, dict[str, str]] = {it["item_id"]: it for it in REQUIRED_PRE_CUTOVER_ITEMS}


class PreCutoverError(ValueError):
    """切服前必答门禁卡校验、权限或并发错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_text(value: Any, label: str, *, required: bool = False, max_len: int = 400, scrub: bool = True) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise PreCutoverError("invalid", f"{label} 必须是字符串")
    if scrub and text:
        text = security_primitives.scrub_text_pii_and_secrets(text, max_len=max_len)
    if required and not text:
        raise PreCutoverError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        text = text[:max_len]
    return text


def _require_strict_bool(value: Any, label: str, *, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise PreCutoverError("invalid", f"{label} 必须是布尔值（拒绝字符串/整数隐式转换）")
    return value


def pre_cutover_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / CHECKLIST_FILENAME


def _default_items() -> list[dict[str, Any]]:
    return [
        {
            "item_id": spec["item_id"],
            "defect_ref": spec["defect_ref"],
            "title": spec["title"],
            "checked": False,
            "waived": False,
            "waiver_reason": "",
            "evidence_ref": "",
            "confirmed_by": "",
            "confirmed_at": "",
        }
        for spec in REQUIRED_PRE_CUTOVER_ITEMS
    ]


def _corrupt_view(eid: str, error_text: str) -> dict[str, Any]:
    corrupt = {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "status": "corrupt",
        "configured": True,
        "version": 0,
        "items": _default_items(),
        "error": error_text,
    }
    return {**corrupt, **evaluate_pre_cutover_readiness(corrupt)}


def evaluate_pre_cutover_readiness(doc: Mapping[str, Any]) -> dict[str, Any]:
    """根据门禁卡文档严格确定性计算切服就绪度与阻塞清单（拒绝非 bool 假通过）。"""
    status = str(doc.get("status") or "default")
    if status == "corrupt":
        return {
            "ready_for_cutover": False,
            "status": "corrupt",
            "completed_count": 0,
            "required_count": len(REQUIRED_ITEM_IDS),
            "missing_items": list(REQUIRED_ITEM_IDS),
            "waived_items": [],
            "error": str(doc.get("error") or "pre-cutover-checklist.json 损坏"),
        }

    items = list(doc.get("items") or [])
    by_id = {str(it.get("item_id") or ""): it for it in items if isinstance(it, Mapping)}
    missing: list[str] = []
    waived: list[str] = []
    completed = 0
    for req_id in REQUIRED_ITEM_IDS:
        row = by_id.get(req_id) or {}
        raw_chk = row.get("checked", False)
        raw_wv = row.get("waived", False)
        if not isinstance(raw_chk, bool) or not isinstance(raw_wv, bool) or (raw_chk and raw_wv):
            return {
                "ready_for_cutover": False,
                "status": "corrupt",
                "completed_count": 0,
                "required_count": len(REQUIRED_ITEM_IDS),
                "missing_items": list(REQUIRED_ITEM_IDS),
                "waived_items": [],
                "error": f"门禁项 {req_id} 状态字段损坏或 checked/waived 互斥冲突",
            }
        is_checked = raw_chk and bool(str(row.get("evidence_ref") or "").strip())
        is_waived = raw_wv and bool(str(row.get("waiver_reason") or "").strip())
        if is_checked:
            completed += 1
        elif is_waived:
            completed += 1
            waived.append(req_id)
        else:
            missing.append(req_id)

    return {
        "ready_for_cutover": len(missing) == 0,
        "status": status,
        "completed_count": completed,
        "required_count": len(REQUIRED_ITEM_IDS),
        "missing_items": missing,
        "waived_items": waived,
    }


def _validate_persisted_doc(doc: Any, eid: str, ha_ver: int | None = None) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(doc, Mapping) or not isinstance(doc.get("items"), list):
        return None, "pre-cutover-checklist.json 结构非法"
    stored_eid = str(doc.get("engagement_id") or "").strip()
    if stored_eid and stored_eid != eid:
        return None, f"pre-cutover-checklist.json engagement_id 不匹配：{stored_eid!r} != {eid!r}"
    raw_ver = doc.get("version", 1)
    if isinstance(raw_ver, bool) or not isinstance(raw_ver, int) or raw_ver < 0:
        return None, "pre-cutover-checklist.json version 字段非法"
    eff_ver = int(ha_ver) if (ha_ver is not None and ha_ver > 0) else int(raw_ver or 1)

    raw_by_id: dict[str, Mapping[str, Any]] = {}
    for row in doc["items"]:
        if not isinstance(row, Mapping):
            return None, "pre-cutover-checklist.json 条目不是对象"
        iid = str(row.get("item_id") or "").strip()
        if iid not in _REQUIRED_BY_ID:
            return None, f"pre-cutover-checklist.json 含有未知门禁项：{iid!r}"
        if iid in raw_by_id:
            return None, f"pre-cutover-checklist.json 含有重复门禁项：{iid!r}"
        chk = row.get("checked", False)
        wv = row.get("waived", False)
        if not isinstance(chk, bool) or not isinstance(wv, bool):
            return None, f"门禁项 {iid} 的 checked/waived 不是布尔值"
        if chk and wv:
            return None, f"门禁项 {iid} 同时置位 checked 与 waived"
        raw_by_id[iid] = row

    merged: list[dict[str, Any]] = []
    for spec in REQUIRED_PRE_CUTOVER_ITEMS:
        r = raw_by_id.get(spec["item_id"]) or {}
        merged.append(
            {
                "item_id": spec["item_id"],
                "defect_ref": spec["defect_ref"],
                "title": spec["title"],
                "checked": bool(r.get("checked", False)),
                "waived": bool(r.get("waived", False)),
                "waiver_reason": str(r.get("waiver_reason") or ""),
                "evidence_ref": str(r.get("evidence_ref") or ""),
                "confirmed_by": str(r.get("confirmed_by") or ""),
                "confirmed_at": str(r.get("confirmed_at") or ""),
            }
        )
    return {
        "schema_version": str(doc.get("schema_version") or SCHEMA_VERSION),
        "engagement_id": eid,
        "status": "valid",
        "configured": True,
        "version": eff_ver,
        "items": merged,
        "updated_at": str(doc.get("updated_at") or ""),
        "updated_by": str(doc.get("updated_by") or ""),
    }, ""


def load_pre_cutover_checklist(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读加载切服前必答门禁卡：未配置返回 default 模板，损坏或非法类型 fail-closed 返回 corrupt。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise PreCutoverError("invalid", str(exc)) from exc
    fp = pre_cutover_path(Path(data_dir), eid)
    ha_ver: int | None = None
    try:
        if state_io.is_ha_mode(Path(data_dir)):
            doc, ha_ver = state_io.read_json_doc_with_version(
                Path(data_dir),
                namespace="pre_cutover_checklist",
                doc_key=eid,
                file_path=fp,
            )
        else:
            doc = state_io.read_json_doc(
                Path(data_dir),
                namespace="pre_cutover_checklist",
                doc_key=eid,
                file_path=fp,
            )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        return _corrupt_view(eid, f"pre-cutover-checklist.json 损坏：{type(exc).__name__}")

    if doc is None:
        base = {
            "schema_version": SCHEMA_VERSION,
            "engagement_id": eid,
            "status": "default",
            "configured": False,
            "version": 0,
            "items": _default_items(),
            "updated_at": "",
            "updated_by": "",
        }
        return {**base, **evaluate_pre_cutover_readiness(base)}

    valid_doc, err_msg = _validate_persisted_doc(doc, eid, ha_ver=ha_ver)
    if valid_doc is None:
        return _corrupt_view(eid, err_msg)
    return {**valid_doc, **evaluate_pre_cutover_readiness(valid_doc)}


def _merge_checklist_items(
    existing_doc: Mapping[str, Any] | None,
    incoming_by_id: Mapping[str, Mapping[str, Any]],
    *,
    eid: str,
    clean_actor: str,
    now: str,
    next_version: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    existing_map: dict[str, Mapping[str, Any]] = {}
    if existing_doc is not None:
        validated_old, old_err = _validate_persisted_doc(existing_doc, eid)
        if validated_old is None:
            raise PreCutoverError("corrupt", f"既有切服前门禁卡已损坏，拒绝覆盖：{old_err}")
        for r in validated_old["items"]:
            existing_map[str(r["item_id"])] = r

    final_items: list[dict[str, Any]] = []
    for spec in REQUIRED_PRE_CUTOVER_ITEMS:
        iid = spec["item_id"]
        if iid in incoming_by_id:
            src = incoming_by_id[iid]
            checked = _require_strict_bool(src.get("checked", False), f"{iid}.checked")
            waived = _require_strict_bool(src.get("waived", False), f"{iid}.waived")
            if checked and waived:
                raise PreCutoverError("invalid", f"门禁项 {iid} 不能同时 checked 与 waived")
            ev_ref = _clean_text(src.get("evidence_ref"), f"{iid}.evidence_ref", required=checked, max_len=300, scrub=True)
            w_reason = _clean_text(src.get("waiver_reason"), f"{iid}.waiver_reason", required=waived, max_len=300, scrub=True)
            final_items.append(
                {
                    "item_id": iid,
                    "defect_ref": spec["defect_ref"],
                    "title": spec["title"],
                    "checked": checked,
                    "waived": waived,
                    "waiver_reason": w_reason,
                    "evidence_ref": ev_ref,
                    "confirmed_by": clean_actor if (checked or waived) else "",
                    "confirmed_at": now if (checked or waived) else "",
                }
            )
        elif iid in existing_map:
            old = existing_map[iid]
            final_items.append(
                {
                    "item_id": iid,
                    "defect_ref": spec["defect_ref"],
                    "title": spec["title"],
                    "checked": bool(old["checked"]),
                    "waived": bool(old["waived"]),
                    "waiver_reason": str(old.get("waiver_reason") or ""),
                    "evidence_ref": str(old.get("evidence_ref") or ""),
                    "confirmed_by": str(old.get("confirmed_by") or ""),
                    "confirmed_at": str(old.get("confirmed_at") or ""),
                }
            )
        else:
            final_items.append(
                {
                    "item_id": iid,
                    "defect_ref": spec["defect_ref"],
                    "title": spec["title"],
                    "checked": False,
                    "waived": False,
                    "waiver_reason": "",
                    "evidence_ref": "",
                    "confirmed_by": "",
                    "confirmed_at": "",
                }
            )

    payload = {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "version": int(next_version),
        "items": final_items,
        "updated_at": now,
        "updated_by": clean_actor,
    }
    eval_res = evaluate_pre_cutover_readiness({**payload, "status": "valid"})
    return payload, eval_res


def save_pre_cutover_checklist(
    data_dir: Path,
    engagement_id: str,
    items: Sequence[Mapping[str, Any]],
    *,
    actor: str,
    actor_role: str = "",
    expected_version: int | None = None,
) -> dict[str, Any]:
    """原子更新切服前必答门禁卡（强布尔校验、双模 CAS 锁、单事务/锁内原子写门禁卡与签认事件）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise PreCutoverError("invalid", str(exc)) from exc
    if not store.engagement_exists(Path(data_dir), eid):
        raise PreCutoverError("not_found", f"Engagement 不存在：{eid}")

    clean_role = _clean_text(actor_role, "actor_role", required=False, max_len=40, scrub=False).lower()
    if clean_role not in ADMIN_ROLES:
        raise PreCutoverError(
            "forbidden",
            f"仅 {sorted(ADMIN_ROLES)} 可签认切服前必答门禁卡，当前角色：{clean_role or '<missing>'}",
        )
    clean_actor = _clean_text(actor, "actor", required=True, max_len=160, scrub=False)
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)) or len(items) == 0:
        raise PreCutoverError("invalid", "items 必须是非空门禁项列表")
    if expected_version is not None and (isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0):
        raise PreCutoverError("invalid", "expected_version 必须是非负整数")

    incoming_by_id: dict[str, Mapping[str, Any]] = {}
    for row in items:
        if not isinstance(row, Mapping):
            raise PreCutoverError("invalid", "items 每项必须是 JSON 对象")
        iid = _clean_text(row.get("item_id"), "item_id", required=True, max_len=64, scrub=False)
        if iid not in _REQUIRED_BY_ID:
            raise PreCutoverError("invalid", f"未知 Pre-Cutover 门禁项：{iid!r}")
        if iid in incoming_by_id:
            raise PreCutoverError("invalid", f"items 中存在重复门禁项：{iid!r}")
        # 提前严格校验类型，避免进入事务后才报错
        _require_strict_bool(row.get("checked", False), f"{iid}.checked")
        _require_strict_bool(row.get("waived", False), f"{iid}.waived")
        incoming_by_id[iid] = row

    now = _now_iso()
    fp = pre_cutover_path(Path(data_dir), eid)
    ha_repo = state_io.active_repo(Path(data_dir))
    if ha_repo is not None:
        # HA 模式：在单一 ACID 事务内原子写入门禁卡 + 签认事件链，彻底消除孤儿状态
        def _builder(
            existing_events: list[dict[str, Any]],
            existing_doc: dict[str, Any] | None,
            existing_ver: int,
            _ns_docs: list[dict[str, Any]],
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            next_v = int(existing_ver) + 1
            payload, eval_res = _merge_checklist_items(
                existing_doc, incoming_by_id, eid=eid, clean_actor=clean_actor, now=now, next_version=next_v
            )
            ev_rec = fde_events.build_validated_event_record(
                existing_events,
                eid,
                "signoff.recorded",
                {
                    "scope": "deliverable",
                    "target": "pre_cutover_checklist",
                    "decision": "approved" if eval_res["ready_for_cutover"] else "rejected",
                    "actor_email": clean_actor,
                    "comment": f"completed={eval_res['completed_count']}/{eval_res['required_count']} missing={','.join(eval_res['missing_items'])}",
                },
                actor=clean_actor,
            )
            return ev_rec, payload

        try:
            _ev_rec, saved_payload = ha_repo.append_validated_event_with_document(
                eid,
                "pre_cutover_checklist",
                eid,
                _builder,
                expected_version=expected_version,
            )
        except PreCutoverError:
            raise
        except (fde_events.EventError, fde_events.EventLogError) as exc:
            raise PreCutoverError("corrupt", f"事件哈希链异常，已中止门禁卡写入：{exc}") from None
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", "")
            if code == "version_conflict":
                raise PreCutoverError("version_conflict", "切服前门禁卡并发冲突，请刷新后重试") from None
            raise PreCutoverError("corrupt", f"保存切服前门禁卡失败：{exc}") from None

        eval_res = evaluate_pre_cutover_readiness({**saved_payload, "status": "valid"})
        return {**saved_payload, "status": "valid", "configured": True, **eval_res}

    # File-First 模式：同一跨进程锁内执行版本 CAS、事件链前置验证、落盘与失败回滚
    eng_lock = store._fde_lock_path(store.engagement_dir(Path(data_dir), eid) / "engagement.json")
    with process_file_lock(eng_lock):
        prev_raw: bytes | None = fp.read_bytes() if fp.is_file() else None
        try:
            cur_doc = state_io.read_json_doc(
                Path(data_dir),
                namespace="pre_cutover_checklist",
                doc_key=eid,
                file_path=fp,
            )
        except (OSError, ValueError, state_io.StateIoError) as exc:
            raise PreCutoverError("corrupt", f"既有切服前门禁卡已损坏，拒绝覆盖：{exc}") from None

        cur_ver = 0
        if cur_doc is not None:
            validated_cur, cur_err = _validate_persisted_doc(cur_doc, eid)
            if validated_cur is None:
                raise PreCutoverError("corrupt", f"既有切服前门禁卡已损坏，拒绝覆盖：{cur_err}")
            cur_ver = int(validated_cur["version"])

        if expected_version is not None and int(expected_version) != cur_ver:
            raise PreCutoverError(
                "version_conflict",
                f"切服前门禁卡并发冲突（expected_version={expected_version}，current={cur_ver}）",
            )

        payload, eval_res = _merge_checklist_items(
            cur_doc, incoming_by_id, eid=eid, clean_actor=clean_actor, now=now, next_version=cur_ver + 1
        )
        # 先写入文档再追加事件；若事件链损坏或写入失败，立即在同一把锁内回滚原文档
        try:
            state_io.write_json_doc(
                Path(data_dir),
                namespace="pre_cutover_checklist",
                doc_key=eid,
                engagement_id=eid,
                file_path=fp,
                payload=payload,
                expected_version=None,
            )
        except (OSError, state_io.StateIoError) as exc:
            raise PreCutoverError("corrupt", f"保存切服前门禁卡失败：{exc}") from None

        try:
            fde_events.append_event(
                Path(data_dir),
                eid,
                "signoff.recorded",
                {
                    "scope": "deliverable",
                    "target": "pre_cutover_checklist",
                    "decision": "approved" if eval_res["ready_for_cutover"] else "rejected",
                    "actor_email": clean_actor,
                    "comment": f"completed={eval_res['completed_count']}/{eval_res['required_count']} missing={','.join(eval_res['missing_items'])}",
                },
                actor=clean_actor,
            )
        except (fde_events.EventError, fde_events.EventLogError, OSError, ValueError) as exc:
            try:
                if prev_raw is None:
                    fp.unlink(missing_ok=True)
                else:
                    fp.write_bytes(prev_raw)
            except OSError:
                pass
            raise PreCutoverError("corrupt", f"事件哈希链异常，已回滚门禁卡写入：{exc}") from None

    return {**payload, "status": "valid", "configured": True, **eval_res}


__all__ = [
    "SCHEMA_VERSION",
    "CHECKLIST_FILENAME",
    "ADMIN_ROLES",
    "REQUIRED_PRE_CUTOVER_ITEMS",
    "REQUIRED_ITEM_IDS",
    "PreCutoverError",
    "pre_cutover_path",
    "evaluate_pre_cutover_readiness",
    "load_pre_cutover_checklist",
    "save_pre_cutover_checklist",
]
