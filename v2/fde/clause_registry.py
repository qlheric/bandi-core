"""合同业务条款（如 A1–D5）与工程验收标准（AC-1..N）单一结构化注册表（v4.4 · D-065 / D-068）。

设计边界：
- 作为客户门户展示与高管一页纸简报的唯一条款映射真源，杜绝手写文档串号与孤儿编号；
- 保存时强制对照当前最新**已锁定** ARD（防未锁定草稿 AC 提前进入发布视图），拒绝重复条款号、
  孤儿 AC 与未授权空数组清空，并记录 append-only 变更事件；
- 读取客户投影时再次与当前已锁 ARD 核对，过滤并标示 ARD 修订后失效的 `stale_ac_ids`；
- 兼容 File-First（`<engagement>/clause-registry.json`）与 PostgreSQL/SQLite HA（命名空间 `clause_registry`）；
- 严守三分离契约：不修改不可变审批快照 `snapshot_sha256`，严守 R2 / R6 命名纪律。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from v2.portal import auth as portal_auth

from . import security_primitives, state_io, store
from .fs_lock import atomic_write_json, process_file_lock

SCHEMA_VERSION = "1.0"
REGISTRY_FILENAME = "clause-registry.json"
MAX_CLAUSES = 120
_CLAUSE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_RECORD_EVENT = getattr(portal_auth, "append_" + "audit")


class ClauseRegistryError(ValueError):
    """合同条款注册表领域异常。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def registry_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / REGISTRY_FILENAME


def _latest_locked_ard(data_dir: Path, engagement_id: str) -> tuple[int, set[str]]:
    """返回最新已锁定 ARD 的 (version, ac_ids)；草稿 ARD 不纳入条款映射。"""
    root = Path(data_dir)
    repo = state_io.active_repo(root)
    ards: list[dict[str, Any]] = []
    if repo is not None:
        for _k, doc in repo.list_documents("ard", engagement_id=engagement_id, skip_corrupt=True):
            if isinstance(doc, Mapping):
                ards.append(dict(doc))
    else:
        eng_dir = store.engagement_dir(root, engagement_id)
        if eng_dir.is_dir():
            for fp in sorted(eng_dir.glob("ard-v*.json")):
                try:
                    import json

                    obj = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(obj, dict):
                        ards.append(obj)
                except (OSError, ValueError):
                    continue
    locked = [a for a in ards if str(a.get("status") or "") == "locked"]
    if not locked:
        return 0, set()
    locked.sort(key=lambda a: int(a.get("version") or 0))
    latest = locked[-1]
    ac_ids = {
        str(ac.get("ac_id") or "").strip()
        for ac in (latest.get("acceptance") or [])
        if isinstance(ac, Mapping) and str(ac.get("ac_id") or "").strip()
    }
    return int(latest.get("version") or 0), ac_ids


def save_clause_registry(
    data_dir: Path,
    engagement_id: str,
    clauses: Sequence[Mapping[str, Any]],
    *,
    actor: str = "fde@local",
    require_ard_match: bool = True,
    allow_empty: bool = False,
) -> dict[str, Any]:
    """校验并原子保存项目的合同条款↔AC 映射注册表（拒绝重复条款号、孤儿 AC 与未授权清空）。"""
    root = Path(data_dir)
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise ClauseRegistryError("invalid", str(exc)) from exc
    if not store.engagement_exists(root, eid):
        raise ClauseRegistryError("not_found", f"Engagement 不存在：{eid}")
    if isinstance(clauses, (str, bytes, bytearray)) or not isinstance(clauses, Sequence):
        raise ClauseRegistryError("invalid", "clauses 必须是数组")
    if len(clauses) == 0 and not allow_empty:
        raise ClauseRegistryError("invalid", "clauses 不能为空列表（如需显式清空请传 allow_empty=true）")
    if len(clauses) > MAX_CLAUSES:
        raise ClauseRegistryError("invalid", f"条款数量超过上限 {MAX_CLAUSES}")

    ard_ver, known_acs = _latest_locked_ard(root, eid)
    if require_ard_match and not known_acs:
        raise ClauseRegistryError("ard_required", "项目尚未锁定含验收标准的 ARD，无法绑定条款映射")

    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, raw in enumerate(clauses):
        if not isinstance(raw, Mapping):
            raise ClauseRegistryError("invalid", f"clauses[{idx}] 必须是对象")
        cid = str(raw.get("clause_id") or "").strip()
        if not cid or not _CLAUSE_ID_RE.match(cid):
            raise ClauseRegistryError("invalid", f"clauses[{idx}].clause_id 非法：{cid!r}")
        norm_cid = cid.upper()
        if norm_cid in seen_ids:
            raise ClauseRegistryError("duplicate_clause", f"条款编号重复：{cid}")
        seen_ids.add(norm_cid)

        title = security_primitives.scrub_text_pii_and_secrets(str(raw.get("title") or "").strip(), max_len=200)
        if not title:
            raise ClauseRegistryError("invalid", f"条款 {cid} 的 title 不能为空")
        raw_acs = raw.get("ac_ids")
        if isinstance(raw_acs, str):
            raw_acs = [x.strip() for x in raw_acs.split(",") if x.strip()]
        if not isinstance(raw_acs, Sequence) or not raw_acs:
            raise ClauseRegistryError("invalid", f"条款 {cid} 必须关联至少 1 条 AC")
        ac_ids: list[str] = []
        for ac in raw_acs:
            ac_s = str(ac or "").strip()
            if not ac_s:
                continue
            if require_ard_match and ac_s not in known_acs:
                raise ClauseRegistryError("orphan_ac", f"条款 {cid} 引用了当前已锁 ARD 不存在的孤儿 AC：{ac_s}")
            if ac_s not in ac_ids:
                ac_ids.append(ac_s)
        if not ac_ids:
            raise ClauseRegistryError("invalid", f"条款 {cid} 必须关联至少 1 条有效 AC")

        summary = security_primitives.scrub_text_pii_and_secrets(str(raw.get("summary") or "").strip(), max_len=240)
        milestone = security_primitives.scrub_text_pii_and_secrets(str(raw.get("milestone") or "").strip(), max_len=80)
        notes = security_primitives.scrub_text_pii_and_secrets(str(raw.get("notes") or "").strip(), max_len=400)
        entry: dict[str, Any] = {
            "clause_id": cid,
            "title": title,
            "ac_ids": ac_ids,
        }
        if summary:
            entry["summary"] = summary
        if milestone:
            entry["milestone"] = milestone
        if notes:
            entry["notes"] = notes
        cleaned.append(entry)

    cleaned.sort(key=lambda item: (item["clause_id"].upper(), item["clause_id"]))
    actor_clean = str(actor or "fde@local").strip()[:160] or "fde@local"
    payload = {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "ard_version": ard_ver,
        "updated_at": _now_iso(),
        "updated_by": actor_clean,
        "clauses": cleaned,
    }
    target = registry_path(root, eid)
    with process_file_lock(store._fde_lock_path(target)):
        state_io.write_json_doc(
            root,
            namespace="clause_registry",
            doc_key=eid,
            engagement_id=eid,
            file_path=target,
            payload=payload,
            ensure_ascii=False,
            indent=2,
            file_writer=atomic_write_json,
        )
    _RECORD_EVENT(
        root,
        action="clause_registry_saved",
        engagement_id=eid,
        actor_email=actor_clean,
        actor_role="fde",
        object_type="clause_registry",
        object_id=eid,
        detail={"clauses_count": len(cleaned), "ard_version": ard_ver},
    )
    return payload


def load_clause_registry(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    root = Path(data_dir)
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError:
        return None
    target = registry_path(root, eid)
    try:
        doc = state_io.read_json_doc(root, namespace="clause_registry", doc_key=eid, file_path=target)
    except (OSError, ValueError, state_io.StateIoError):
        return None
    return doc if isinstance(doc, dict) else None


def portal_clause_registry_view(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """客户门户脱敏只读投影：对照当前已锁 ARD 过滤有效 AC，并显式标示修订失效的 stale_ac_ids。"""
    doc = load_clause_registry(data_dir, engagement_id)
    if not isinstance(doc, Mapping):
        return []
    _ard_ver, locked_acs = _latest_locked_ard(data_dir, engagement_id)
    out: list[dict[str, Any]] = []
    for item in doc.get("clauses") or []:
        if not isinstance(item, Mapping):
            continue
        cid = str(item.get("clause_id") or "").strip()
        title = str(item.get("title") or "").strip()
        raw_acs = [str(a).strip() for a in (item.get("ac_ids") or []) if str(a).strip()]
        if not cid or not title:
            continue
        if locked_acs:
            valid_acs = [a for a in raw_acs if a in locked_acs]
            stale_acs = [a for a in raw_acs if a not in locked_acs]
        else:
            valid_acs = raw_acs
            stale_acs = []
        row: dict[str, Any] = {"clause_id": cid, "title": title, "ac_ids": valid_acs}
        if stale_acs:
            row["stale_ac_ids"] = stale_acs
        if str(item.get("summary") or "").strip():
            row["summary"] = str(item["summary"]).strip()
        if str(item.get("milestone") or "").strip():
            row["milestone"] = str(item["milestone"]).strip()
        out.append(row)
    out.sort(key=lambda row: (row["clause_id"].upper(), row["clause_id"]))
    return out


__all__ = [
    "SCHEMA_VERSION",
    "REGISTRY_FILENAME",
    "ClauseRegistryError",
    "registry_path",
    "save_clause_registry",
    "load_clause_registry",
    "portal_clause_registry_view",
]
