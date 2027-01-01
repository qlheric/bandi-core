"""结构化业务上下文四层台账与三态知识管理（v2.0.0 · 独立侧挂，零侵入 engagement.json）。

设计边界：
1. **四层业务上下文**：
   - ``raw_sources``：原始资料索引（仓库文档、访谈记录、外部回执、截图、Spec + SHA-256）；
   - ``business_facts``：现有事实（术语口径、业务规则、实例约束、流程事实，带原文出处）；
   - ``confirmed_records``：确认记录（已确认目标、范围、原型决策与最新变更）；
   - ``system_interfaces``：已有系统读/写接口边界（``write_action`` 强制声明 ``approval_policy``，fail-closed）。
2. **三态认知区分 + 订正影响回查**：
   - ``business_facts``（现有事实）/ ``assumptions``（暂时推测）/ ``open_questions``（待确认问题）；
   - 订正 ``business_fact`` 或将假设/待确认问题转正时，自动扫描当前 ARD 受影响 AC 并生成
     ``impact_alerts``，提醒 FDE 复核，直至显式清理；
3. **快速交互原型挂钩**：
   - ``prototypes`` 记录原型快照引用、SHA-256 与客户试用反馈，支持一键沉淀为 ``confirmed_records``；
4. **严格隔离与兼容性**：
   - 落盘至 ``<data_dir>/fde/engagements/<eid>/context-ledger.json``，纯标准库 + 跨进程锁 + 原子写；
   - 严禁暴露给客户 Portal；旧项目无文件时返回 ``status="none"``，零回归。
"""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import state_io, store
from .fs_lock import atomic_write_json, process_file_lock

SCHEMA_VERSION = "1.0"
LEDGER_FILENAME = "context-ledger.json"

RAW_SOURCE_KINDS: tuple[str, ...] = ("repo_doc", "interview", "receipt", "screenshot", "spec", "other")
FACT_CATEGORIES: tuple[str, ...] = ("terminology", "business_rule", "constraint", "workflow")
QUESTION_SEVERITIES: tuple[str, ...] = ("normal", "high")
INTERFACE_PROTOCOLS: tuple[str, ...] = ("rest", "mcp", "sql_readonly", "file", "queue", "other")
INTERFACE_ACCESS_MODES: tuple[str, ...] = ("read_only", "write_action")
INTERFACE_SIDE_EFFECT_LEVELS: tuple[str, ...] = ("read_only", "append_only", "mutating_write")
INTERFACE_RETRY_SAFETIES: tuple[str, ...] = ("safe_replay", "non_replayable", "requires_approval")
DATA_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")
PROTOTYPE_STATUSES: tuple[str, ...] = ("draft", "reviewed", "archived")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_AC_ID_TOKEN_RE = re.compile(r"\bAC-[A-Za-z0-9._-]{1,32}\b")
_ARD_FILE_RE = re.compile(r"^ard-v(\d+)\.json$")


class ContextLedgerError(ValueError):
    """结构化上下文台账读写与校验错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 2000) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ContextLedgerError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise ContextLedgerError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise ContextLedgerError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _clean_str_list(values: Any, label: str, *, max_items: int = 50, max_item_len: int = 200) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        raw_items = [item.strip() for item in re.split(r"[,\n]+", values) if item.strip()]
    elif isinstance(values, Sequence) and not isinstance(values, (bytes, bytearray)):
        raw_items = [str(item or "").strip() for item in values if str(item or "").strip()]
    else:
        raise ContextLedgerError("invalid", f"{label} 必须是字符串列表")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if len(item) > max_item_len:
            raise ContextLedgerError("invalid", f"{label} 条目超过长度上限 {max_item_len}")
        if item not in seen:
            seen.add(item)
            out.append(item)
        if len(out) >= max_items:
            break
    return out


def _clean_sha256(value: Any, label: str = "sha256", *, required: bool = False) -> str:
    text = _clean_str(value, label, required=required, max_len=64).lower()
    if text and not _SHA256_RE.match(text):
        raise ContextLedgerError("invalid", f"{label} 必须是 64 位小写十六进制 SHA-256")
    return text


def _clean_semantic_meta(value: Any) -> dict[str, Any]:
    """校验并规范化 business_facts 的轻量语义元数据（可选、100% 向后兼容旧记录）。"""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ContextLedgerError("invalid", "semantic_meta 必须是 JSON 对象")
    out: dict[str, Any] = {}
    term_key = _clean_str(value.get("term_key"), "semantic_meta.term_key", required=False, max_len=120)
    if term_key:
        out["term_key"] = term_key
    aliases = _clean_str_list(value.get("aliases"), "semantic_meta.aliases", max_items=20, max_item_len=80)
    if aliases:
        out["aliases"] = aliases
    formula = _clean_str(value.get("metric_formula"), "semantic_meta.metric_formula", required=False, max_len=500)
    if formula:
        out["metric_formula"] = formula
    domain = _clean_str(value.get("entity_domain"), "semantic_meta.entity_domain", required=False, max_len=80)
    if domain:
        out["entity_domain"] = domain
    rules = _clean_str_list(value.get("boundary_rules"), "semantic_meta.boundary_rules", max_items=20, max_item_len=240)
    if rules:
        out["boundary_rules"] = rules
    return out


def _clean_contract_meta(value: Any, *, access_mode: str) -> dict[str, Any]:
    """校验并规范化 system_interfaces 的轻量契约元数据（含副作用等级与 R4 重放安全边界）。"""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ContextLedgerError("invalid", "contract_meta 必须是 JSON 对象")
    out: dict[str, Any] = {}
    method = _clean_str(value.get("http_method"), "contract_meta.http_method", required=False, max_len=16).upper()
    if method:
        out["http_method"] = method
    path_pat = _clean_str(value.get("path_pattern"), "contract_meta.path_pattern", required=False, max_len=300)
    if path_pat:
        out["path_pattern"] = path_pat
    in_sum = _clean_str(value.get("input_schema_summary"), "contract_meta.input_schema_summary", required=False, max_len=400)
    if in_sum:
        out["input_schema_summary"] = in_sum
    out_sum = _clean_str(value.get("output_schema_summary"), "contract_meta.output_schema_summary", required=False, max_len=400)
    if out_sum:
        out["output_schema_summary"] = out_sum
    owner_sys = _clean_str(value.get("owner_system"), "contract_meta.owner_system", required=False, max_len=120)
    if owner_sys:
        out["owner_system"] = owner_sys
    raw_se = _clean_str(value.get("side_effect_level"), "contract_meta.side_effect_level", required=False, max_len=32).lower()
    if raw_se:
        if raw_se not in INTERFACE_SIDE_EFFECT_LEVELS:
            raise ContextLedgerError("invalid", f"contract_meta.side_effect_level 必须是 {', '.join(INTERFACE_SIDE_EFFECT_LEVELS)}")
        if access_mode == "read_only" and raw_se != "read_only":
            raise ContextLedgerError("invalid", "read_only 接口的 side_effect_level 必须为 read_only")
        out["side_effect_level"] = raw_se
    raw_rs = _clean_str(value.get("retry_safety"), "contract_meta.retry_safety", required=False, max_len=32).lower()
    if raw_rs:
        if raw_rs not in INTERFACE_RETRY_SAFETIES:
            raise ContextLedgerError("invalid", f"contract_meta.retry_safety 必须是 {', '.join(INTERFACE_RETRY_SAFETIES)}")
        out["retry_safety"] = raw_rs
    return out


def _validate_engagement_exists(data_dir: Path, engagement_id: str) -> tuple[str, Path]:
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise ContextLedgerError("invalid", str(exc)) from exc
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    if not store.engagement_exists(Path(data_dir), eid):
        raise ContextLedgerError("not_found", f"Engagement 不存在：{eid}")
    return eid, eng_dir


def context_ledger_path(data_dir: Path, engagement_id: str) -> Path:
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise ContextLedgerError("invalid", str(exc)) from exc
    return store.engagement_dir(Path(data_dir), eid) / LEDGER_FILENAME


def _empty_ledger(engagement_id: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": engagement_id,
        "updated_at": "",
        "raw_sources": [],
        "business_facts": [],
        "assumptions": [],
        "open_questions": [],
        "confirmed_records": [],
        "system_interfaces": [],
        "prototypes": [],
        "impact_alerts": [],
    }


def _validate_ledger_shape(raw: Any, engagement_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ContextLedgerError("corrupt", "context-ledger.json 必须是 JSON 对象")
    if str(raw.get("engagement_id") or "") not in ("", engagement_id):
        raise ContextLedgerError("corrupt", "context-ledger.json engagement_id 不匹配")
    list_keys = (
        "raw_sources",
        "business_facts",
        "assumptions",
        "open_questions",
        "confirmed_records",
        "system_interfaces",
        "prototypes",
        "impact_alerts",
    )
    out = _empty_ledger(engagement_id)
    out["schema_version"] = str(raw.get("schema_version") or SCHEMA_VERSION)
    out["updated_at"] = str(raw.get("updated_at") or "")
    for key in list_keys:
        val = raw.get(key, [])
        if not isinstance(val, list) or any(not isinstance(item, dict) for item in val):
            raise ContextLedgerError("corrupt", f"context-ledger.json 字段 {key} 结构损坏")
        out[key] = list(val)
    # 逐条校验关键子字段类型，防止畸形条目触发 500 或字符级误迭代（DSH #11）
    for f in out["business_facts"]:
        if not isinstance(f.get("fact_id"), str) or not isinstance(f.get("statement"), str):
            raise ContextLedgerError("corrupt", "business_facts 条目缺少合法字符串字段")
        if not isinstance(f.get("source_refs", []), list) or not isinstance(f.get("linked_ac_ids", []), list):
            raise ContextLedgerError("corrupt", "business_facts 列表字段结构损坏")
        rev = f.get("revision", 1)
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
            raise ContextLedgerError("corrupt", "business_facts.revision 必须是正整数")
    for p in out["prototypes"]:
        if not isinstance(p.get("feedback_notes", []), list) or any(
            not isinstance(n, dict) for n in p.get("feedback_notes", [])
        ):
            raise ContextLedgerError("corrupt", "prototypes.feedback_notes 必须是对象列表")
    for a in out["impact_alerts"]:
        if not isinstance(a.get("impacted_ac_ids", []), list) or any(
            not isinstance(x, str) for x in a.get("impacted_ac_ids", [])
        ):
            raise ContextLedgerError("corrupt", "impact_alerts.impacted_ac_ids 必须是字符串列表")
    for q in out["open_questions"]:
        if not isinstance(q.get("linked_ac_ids", []), list):
            raise ContextLedgerError("corrupt", "open_questions.linked_ac_ids 必须是列表")
    for asm in out["assumptions"]:
        if not isinstance(asm.get("linked_ac_ids", []), list):
            raise ContextLedgerError("corrupt", "assumptions.linked_ac_ids 必须是列表")
    return out


def _data_dir_from_ledger_path(path: Path) -> Path:
    return Path(path).parents[3]


def load_context_ledger(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """只读加载 context-ledger.json；不存在返回 None，损坏抛 ContextLedgerError(corrupt)。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    path = context_ledger_path(Path(data_dir), eid)
    try:
        parsed = state_io.read_json_doc(
            Path(data_dir),
            namespace="context_ledger",
            doc_key=eid,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        raise ContextLedgerError("corrupt", f"context-ledger.json 损坏：{exc}") from exc
    if parsed is None:
        return None
    return _validate_ledger_shape(parsed, eid)


def _read_or_init_locked(path: Path, engagement_id: str) -> dict[str, Any]:
    try:
        parsed = state_io.read_json_doc(
            _data_dir_from_ledger_path(path),
            namespace="context_ledger",
            doc_key=engagement_id,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        raise ContextLedgerError("corrupt", f"context-ledger.json 损坏，拒绝覆写：{exc}") from exc
    if parsed is None:
        return _empty_ledger(engagement_id)
    return _validate_ledger_shape(parsed, engagement_id)


def _save_locked(path: Path, ledger: dict[str, Any]) -> None:
    ledger["updated_at"] = _now_iso()
    eid = str(ledger.get("engagement_id") or path.parent.name)
    state_io.write_json_doc(
        _data_dir_from_ledger_path(path),
        namespace="context_ledger",
        doc_key=eid,
        engagement_id=eid,
        file_path=path,
        payload=ledger,
        ensure_ascii=False,
        indent=2,
    )


def _latest_ard_dict(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    ha_repo = state_io.active_repo(Path(data_dir))
    if ha_repo is not None:
        best_ver = -1
        best_doc: dict[str, Any] | None = None
        for _dk, doc in ha_repo.list_documents("ard", engagement_id=engagement_id, skip_corrupt=True):
            ver = doc.get("version")
            if isinstance(ver, int) and not isinstance(ver, bool) and ver > best_ver:
                best_ver = ver
                best_doc = doc
        return best_doc
    eng_dir = store.engagement_dir(Path(data_dir), engagement_id)
    if not eng_dir.is_dir():
        return None
    best_ver = -1
    best_path: Path | None = None
    for child in eng_dir.iterdir():
        m = _ARD_FILE_RE.match(child.name)
        if m and child.is_file():
            ver = int(m.group(1))
            if ver > best_ver:
                best_ver = ver
                best_path = child
    if best_path is None:
        return None
    try:
        data = json.loads(best_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _find_impacted_ac_ids(
    data_dir: Path,
    engagement_id: str,
    linked_ac_ids: Sequence[str],
    text_hint: str = "",
) -> list[str]:
    """根据显式关联与最新 ARD 验收标准识别可能受影响的 AC ID 列表。"""
    ard = _latest_ard_dict(data_dir, engagement_id)
    known_acs: list[str] = []
    if isinstance(ard, dict):
        for row in ard.get("acceptance") or []:
            if isinstance(row, dict) and str(row.get("ac_id") or "").strip():
                known_acs.append(str(row["ac_id"]).strip())
    known_set = set(known_acs)

    candidates: list[str] = []
    seen: set[str] = set()
    for ac_id in linked_ac_ids:
        clean = str(ac_id or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            candidates.append(clean)
    for token in _AC_ID_TOKEN_RE.findall(str(text_hint or "")):
        if (not known_set or token in known_set) and token not in seen:
            seen.add(token)
            candidates.append(token)
    return candidates


def _append_impact_alert(
    ledger: dict[str, Any],
    *,
    trigger_kind: str,
    trigger_id: str,
    summary: str,
    impacted_ac_ids: Sequence[str],
) -> dict[str, Any] | None:
    clean_acs = [str(a).strip() for a in impacted_ac_ids if str(a).strip()]
    if not clean_acs:
        return None
    alert = {
        "alert_id": _new_id("imp"),
        "trigger_kind": trigger_kind,
        "trigger_id": trigger_id,
        "summary": summary[:400],
        "impacted_ac_ids": clean_acs,
        "status": "open",
        "created_at": _now_iso(),
        "cleared_by": "",
        "cleared_at": "",
        "clear_note": "",
    }
    ledger["impact_alerts"].append(alert)
    return alert


# ================================================================ 写入操作


def add_raw_source(
    data_dir: Path,
    engagement_id: str,
    *,
    kind: str,
    title: str,
    ref: str,
    sha256: str = "",
    bytes_size: int = 0,
    excerpt: str = "",
    actor: str = "fde@local",
    dedupe: bool = True,
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_kind = _clean_str(kind, "kind", required=True, max_len=32).lower()
    if clean_kind not in RAW_SOURCE_KINDS:
        raise ContextLedgerError("invalid", f"kind 必须是 {', '.join(RAW_SOURCE_KINDS)}")
    clean_title = _clean_str(title, "title", required=True, max_len=240)
    clean_ref = _clean_str(ref, "ref", required=True, max_len=500)
    clean_sha = _clean_sha256(sha256, "sha256", required=False)
    clean_excerpt = _clean_str(excerpt, "excerpt", required=False, max_len=1200)
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"
    try:
        clean_bytes = max(0, int(bytes_size or 0))
    except (TypeError, ValueError) as exc:
        raise ContextLedgerError("invalid", "bytes_size 必须是非负整数") from exc

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        if dedupe:
            for existing in ledger["raw_sources"]:
                if existing.get("ref") == clean_ref and existing.get("sha256") == clean_sha:
                    return {"raw_source": existing, "idempotent": True}
        item = {
            "source_id": _new_id("src"),
            "kind": clean_kind,
            "title": clean_title,
            "ref": clean_ref,
            "sha256": clean_sha,
            "bytes_size": clean_bytes,
            "excerpt": clean_excerpt,
            "recorded_at": _now_iso(),
            "recorded_by": clean_actor,
        }
        ledger["raw_sources"].append(item)
        _save_locked(path, ledger)
    return {"raw_source": item, "idempotent": False}


def add_business_fact(
    data_dir: Path,
    engagement_id: str,
    *,
    category: str,
    statement: str,
    source_refs: Sequence[str] | str = (),
    linked_ac_ids: Sequence[str] | str = (),
    semantic_meta: Mapping[str, Any] | None = None,
    actor: str = "fde@local",
    dedupe: bool = False,
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_cat = _clean_str(category, "category", required=True, max_len=32).lower()
    if clean_cat not in FACT_CATEGORIES:
        raise ContextLedgerError("invalid", f"category 必须是 {', '.join(FACT_CATEGORIES)}")
    clean_stmt = _clean_str(statement, "statement", required=True, max_len=1500)
    clean_sources = _clean_str_list(source_refs, "source_refs")
    clean_acs = _clean_str_list(linked_ac_ids, "linked_ac_ids")
    clean_sem = _clean_semantic_meta(semantic_meta)
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        if dedupe:
            for row in ledger["business_facts"]:
                if row.get("statement") == clean_stmt and row.get("status") == "active":
                    return {"business_fact": row, "idempotent": True}
        item: dict[str, Any] = {
            "fact_id": _new_id("fact"),
            "category": clean_cat,
            "statement": clean_stmt,
            "source_refs": clean_sources,
            "linked_ac_ids": clean_acs,
            "status": "active",
            "revision": 1,
            "supersedes": "",
            "superseded_by": "",
            "updated_at": _now_iso(),
            "updated_by": clean_actor,
        }
        if clean_sem:
            item["semantic_meta"] = clean_sem
        ledger["business_facts"].append(item)
        _save_locked(path, ledger)
    return {"business_fact": item, "idempotent": False}


def revise_business_fact(
    data_dir: Path,
    engagement_id: str,
    fact_id: str,
    *,
    new_statement: str,
    reason: str,
    source_refs: Sequence[str] | str | None = None,
    linked_ac_ids: Sequence[str] | str | None = None,
    semantic_meta: Mapping[str, Any] | None = None,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """订正业务事实：保留旧版为 superseded，写入新版本，并自动回查受影响 AC 触发提醒。"""
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_fid = _clean_str(fact_id, "fact_id", required=True, max_len=64)
    clean_stmt = _clean_str(new_statement, "new_statement", required=True, max_len=1500)
    clean_reason = _clean_str(reason, "reason", required=True, max_len=500)
    clean_sem = _clean_semantic_meta(semantic_meta) if semantic_meta is not None else None
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        target: dict[str, Any] | None = None
        for row in ledger["business_facts"]:
            if row.get("fact_id") == clean_fid:
                target = row
                break
        if target is None:
            raise ContextLedgerError("not_found", f"业务事实不存在：{clean_fid}")
        if target.get("status") != "active":
            raise ContextLedgerError("conflict", f"业务事实 {clean_fid} 已被替代，不可重复订正")

        merged_sources = (
            _clean_str_list(source_refs, "source_refs")
            if source_refs is not None
            else list(target.get("source_refs") or [])
        )
        merged_acs = (
            _clean_str_list(linked_ac_ids, "linked_ac_ids")
            if linked_ac_ids is not None
            else list(target.get("linked_ac_ids") or [])
        )
        new_id = _new_id("fact")
        merged_sem = (
            clean_sem
            if clean_sem is not None
            else (dict(target.get("semantic_meta")) if isinstance(target.get("semantic_meta"), Mapping) else {})
        )
        new_fact: dict[str, Any] = {
            "fact_id": new_id,
            "category": target.get("category") or "business_rule",
            "statement": clean_stmt,
            "source_refs": merged_sources,
            "linked_ac_ids": merged_acs,
            "status": "active",
            "revision": int(target.get("revision") or 1) + 1,
            "supersedes": clean_fid,
            "superseded_by": "",
            "revision_reason": clean_reason,
            "updated_at": _now_iso(),
            "updated_by": clean_actor,
        }
        if merged_sem:
            new_fact["semantic_meta"] = merged_sem
        target["status"] = "superseded"
        target["superseded_by"] = new_id
        ledger["business_facts"].append(new_fact)

        impacted = _find_impacted_ac_ids(
            Path(data_dir),
            eid,
            merged_acs,
            f"{target.get('statement', '')} {clean_stmt}",
        )
        alert = _append_impact_alert(
            ledger,
            trigger_kind="fact_revised",
            trigger_id=new_id,
            summary=f"业务事实 {clean_fid} → {new_id} 已订正（{clean_reason}），请回查关联 AC",
            impacted_ac_ids=impacted,
        )
        _save_locked(path, ledger)
    return {"previous_fact": target, "business_fact": new_fact, "impact_alert": alert}


def add_assumption(
    data_dir: Path,
    engagement_id: str,
    *,
    statement: str,
    verification_plan: str = "",
    linked_ac_ids: Sequence[str] | str = (),
    actor: str = "fde@local",
    dedupe: bool = False,
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_stmt = _clean_str(statement, "statement", required=True, max_len=1500)
    clean_plan = _clean_str(verification_plan, "verification_plan", required=False, max_len=600)
    clean_acs = _clean_str_list(linked_ac_ids, "linked_ac_ids")
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        if dedupe:
            for row in ledger["assumptions"]:
                if row.get("statement") == clean_stmt and row.get("status") == "open":
                    return {"assumption": row, "idempotent": True}
        item = {
            "assumption_id": _new_id("asm"),
            "statement": clean_stmt,
            "verification_plan": clean_plan,
            "linked_ac_ids": clean_acs,
            "status": "open",
            "promoted_fact_id": "",
            "resolution_note": "",
            "recorded_at": _now_iso(),
            "recorded_by": clean_actor,
        }
        ledger["assumptions"].append(item)
        _save_locked(path, ledger)
    return {"assumption": item, "idempotent": False}


def resolve_assumption(
    data_dir: Path,
    engagement_id: str,
    assumption_id: str,
    *,
    action: str,
    note: str = "",
    fact_category: str = "business_rule",
    source_refs: Sequence[str] | str = (),
    actor: str = "fde@local",
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_aid = _clean_str(assumption_id, "assumption_id", required=True, max_len=64)
    clean_action = _clean_str(action, "action", required=True, max_len=16).lower()
    if clean_action not in ("promote", "refute"):
        raise ContextLedgerError("invalid", "action 必须是 promote 或 refute")
    clean_note = _clean_str(note, "note", required=False, max_len=600)
    clean_cat = _clean_str(fact_category, "fact_category", required=False, max_len=32).lower() or "business_rule"
    if clean_cat not in FACT_CATEGORIES:
        raise ContextLedgerError("invalid", f"fact_category 必须是 {', '.join(FACT_CATEGORIES)}")
    clean_sources = _clean_str_list(source_refs, "source_refs")
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        target = next((r for r in ledger["assumptions"] if r.get("assumption_id") == clean_aid), None)
        if target is None:
            raise ContextLedgerError("not_found", f"暂时推测不存在：{clean_aid}")
        if target.get("status") != "open":
            raise ContextLedgerError("already_resolved", f"暂时推测 {clean_aid} 已处理（{target.get('status')}）")

        promoted_fact: dict[str, Any] | None = None
        impact_alert: dict[str, Any] | None = None
        if clean_action == "promote":
            fid = _new_id("fact")
            promoted_fact = {
                "fact_id": fid,
                "category": clean_cat,
                "statement": str(target.get("statement") or ""),
                "source_refs": clean_sources,
                "linked_ac_ids": list(target.get("linked_ac_ids") or []),
                "status": "active",
                "revision": 1,
                "supersedes": "",
                "superseded_by": "",
                "updated_at": _now_iso(),
                "updated_by": clean_actor,
            }
            ledger["business_facts"].append(promoted_fact)
            target["status"] = "promoted"
            target["promoted_fact_id"] = fid
        else:
            target["status"] = "refuted"
        target["resolution_note"] = clean_note
        target["resolved_at"] = _now_iso()
        target["resolved_by"] = clean_actor

        impacted = _find_impacted_ac_ids(
            Path(data_dir),
            eid,
            list(target.get("linked_ac_ids") or []),
            str(target.get("statement") or ""),
        )
        if impacted:
            impact_alert = _append_impact_alert(
                ledger,
                trigger_kind="assumption_resolved",
                trigger_id=clean_aid,
                summary=f"暂时推测 {clean_aid} 已{('转正为事实' if clean_action == 'promote' else '证伪')}，请核查关联 AC",
                impacted_ac_ids=impacted,
            )
        _save_locked(path, ledger)
    return {"assumption": target, "business_fact": promoted_fact, "impact_alert": impact_alert}


def add_open_question(
    data_dir: Path,
    engagement_id: str,
    *,
    question: str,
    owner: str = "client_dri",
    severity: str = "normal",
    linked_ac_ids: Sequence[str] | str = (),
    actor: str = "fde@local",
    dedupe: bool = False,
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_q = _clean_str(question, "question", required=True, max_len=1000)
    clean_owner = _clean_str(owner, "owner", required=False, max_len=160) or "client_dri"
    clean_sev = _clean_str(severity, "severity", required=False, max_len=16).lower() or "normal"
    if clean_sev not in QUESTION_SEVERITIES:
        raise ContextLedgerError("invalid", f"severity 必须是 {', '.join(QUESTION_SEVERITIES)}")
    clean_acs = _clean_str_list(linked_ac_ids, "linked_ac_ids")
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        if dedupe:
            for row in ledger["open_questions"]:
                if row.get("question") == clean_q and row.get("status") == "open":
                    return {"open_question": row, "idempotent": True}
        item = {
            "question_id": _new_id("q"),
            "question": clean_q,
            "owner": clean_owner,
            "severity": clean_sev,
            "linked_ac_ids": clean_acs,
            "status": "open",
            "resolution": "",
            "resolved_fact_id": "",
            "recorded_at": _now_iso(),
            "recorded_by": clean_actor,
            "resolved_at": "",
        }
        ledger["open_questions"].append(item)
        _save_locked(path, ledger)
    return {"open_question": item, "idempotent": False}


def resolve_open_question(
    data_dir: Path,
    engagement_id: str,
    question_id: str,
    *,
    resolution: str,
    promote_to_fact: bool = True,
    record_confirmed: bool = False,
    fact_category: str = "business_rule",
    source_refs: Sequence[str] | str = (),
    actor: str = "fde@local",
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_qid = _clean_str(question_id, "question_id", required=True, max_len=64)
    clean_res = _clean_str(resolution, "resolution", required=True, max_len=1500)
    clean_cat = _clean_str(fact_category, "fact_category", required=False, max_len=32).lower() or "business_rule"
    if clean_cat not in FACT_CATEGORIES:
        raise ContextLedgerError("invalid", f"fact_category 必须是 {', '.join(FACT_CATEGORIES)}")
    clean_sources = _clean_str_list(source_refs, "source_refs")
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        target = next((r for r in ledger["open_questions"] if r.get("question_id") == clean_qid), None)
        if target is None:
            raise ContextLedgerError("not_found", f"待确认问题不存在：{clean_qid}")
        if target.get("status") != "open":
            raise ContextLedgerError("already_resolved", f"待确认问题 {clean_qid} 已解决")

        now = _now_iso()
        target["status"] = "resolved"
        target["resolution"] = clean_res
        target["resolved_at"] = now
        target["resolved_by"] = clean_actor

        promoted_fact: dict[str, Any] | None = None
        confirmed_rec: dict[str, Any] | None = None
        if promote_to_fact:
            fid = _new_id("fact")
            promoted_fact = {
                "fact_id": fid,
                "category": clean_cat,
                "statement": f"{target.get('question', '')} → {clean_res}",
                "source_refs": clean_sources,
                "linked_ac_ids": list(target.get("linked_ac_ids") or []),
                "status": "active",
                "revision": 1,
                "supersedes": "",
                "superseded_by": "",
                "updated_at": now,
                "updated_by": clean_actor,
            }
            ledger["business_facts"].append(promoted_fact)
            target["resolved_fact_id"] = fid

        if record_confirmed:
            confirmed_rec = {
                "record_id": _new_id("cnf"),
                "title": f"问题确认：{str(target.get('question') or '')[:80]}",
                "decision": clean_res,
                "scope_impact": "来自待确认问题闭环",
                "confirmed_by": clean_actor,
                "confirmed_at": now,
                "source_refs": clean_sources,
                "linked_ac_ids": list(target.get("linked_ac_ids") or []),
            }
            ledger["confirmed_records"].append(confirmed_rec)

        impacted = _find_impacted_ac_ids(
            Path(data_dir),
            eid,
            list(target.get("linked_ac_ids") or []),
            f"{target.get('question', '')} {clean_res}",
        )
        alert = _append_impact_alert(
            ledger,
            trigger_kind="question_resolved",
            trigger_id=clean_qid,
            summary=f"待确认问题 {clean_qid} 已确认，请回查关联 AC 口径",
            impacted_ac_ids=impacted,
        )
        _save_locked(path, ledger)
    return {
        "open_question": target,
        "business_fact": promoted_fact,
        "confirmed_record": confirmed_rec,
        "impact_alert": alert,
    }


def add_confirmed_record(
    data_dir: Path,
    engagement_id: str,
    *,
    title: str,
    decision: str,
    scope_impact: str = "",
    confirmed_by: str = "client_dri",
    recorded_by: str = "",
    source_refs: Sequence[str] | str = (),
    linked_ac_ids: Sequence[str] | str = (),
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_title = _clean_str(title, "title", required=True, max_len=240)
    clean_dec = _clean_str(decision, "decision", required=True, max_len=1500)
    clean_scope = _clean_str(scope_impact, "scope_impact", required=False, max_len=600)
    clean_by = _clean_str(confirmed_by, "confirmed_by", required=True, max_len=160)
    clean_rec_by = _clean_str(recorded_by, "recorded_by", required=False, max_len=160) or clean_by
    clean_sources = _clean_str_list(source_refs, "source_refs")
    clean_acs = _clean_str_list(linked_ac_ids, "linked_ac_ids")

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        item = {
            "record_id": _new_id("cnf"),
            "title": clean_title,
            "decision": clean_dec,
            "scope_impact": clean_scope,
            "confirmed_by": clean_by,
            "recorded_by": clean_rec_by,
            "confirmed_at": _now_iso(),
            "source_refs": clean_sources,
            "linked_ac_ids": clean_acs,
        }
        ledger["confirmed_records"].append(item)
        _save_locked(path, ledger)
    return {"confirmed_record": item}


def add_system_interface(
    data_dir: Path,
    engagement_id: str,
    *,
    system_name: str,
    interface_ref: str,
    protocol: str = "rest",
    access_mode: str = "read_only",
    data_level: str = "L2",
    approval_policy: str = "",
    notes: str = "",
    contract_meta: Mapping[str, Any] | None = None,
    actor: str = "fde@local",
    dedupe: bool = True,
) -> dict[str, Any]:
    """登记已有业务系统读/写接口边界；write_action 强制要求显式 approval_policy（fail-closed）。"""
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_sys = _clean_str(system_name, "system_name", required=True, max_len=160)
    clean_ref = _clean_str(interface_ref, "interface_ref", required=True, max_len=400)
    clean_proto = _clean_str(protocol, "protocol", required=False, max_len=32).lower() or "rest"
    if clean_proto not in INTERFACE_PROTOCOLS:
        raise ContextLedgerError("invalid", f"protocol 必须是 {', '.join(INTERFACE_PROTOCOLS)}")
    clean_mode = _clean_str(access_mode, "access_mode", required=False, max_len=32).lower() or "read_only"
    if clean_mode not in INTERFACE_ACCESS_MODES:
        raise ContextLedgerError("invalid", f"access_mode 必须是 {', '.join(INTERFACE_ACCESS_MODES)}")
    clean_dl = _clean_str(data_level, "data_level", required=False, max_len=8).upper() or "L2"
    if clean_dl not in DATA_LEVELS:
        raise ContextLedgerError("invalid", f"data_level 必须是 {', '.join(DATA_LEVELS)}")
    clean_policy = _clean_str(approval_policy, "approval_policy", required=False, max_len=600)
    if clean_mode == "write_action" and not clean_policy:
        raise ContextLedgerError(
            "approval_policy_required",
            "write_action 写入类业务接口必须声明明确的审批/回滚策略（approval_policy），禁止无门禁写回生产",
        )
    clean_cmeta = _clean_contract_meta(contract_meta, access_mode=clean_mode)
    clean_notes = _clean_str(notes, "notes", required=False, max_len=800)
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        if dedupe:
            for row in ledger["system_interfaces"]:
                if (
                    row.get("system_name") == clean_sys
                    and row.get("interface_ref") == clean_ref
                    and row.get("access_mode") == clean_mode
                ):
                    if clean_cmeta:
                        existing_cm = dict(row.get("contract_meta") or {}) if isinstance(row.get("contract_meta"), Mapping) else {}
                        for ck in ("side_effect_level", "retry_safety"):
                            if ck in existing_cm and ck in clean_cmeta and existing_cm[ck] != clean_cmeta[ck]:
                                raise ContextLedgerError(
                                    "conflict",
                                    f"接口 {clean_ref} 已声明 {ck}={existing_cm[ck]!r}，与新值 {clean_cmeta[ck]!r} 冲突",
                                )
                        merged_cm = {**existing_cm, **clean_cmeta}
                        if merged_cm != existing_cm:
                            row["contract_meta"] = merged_cm
                            row["updated_at"] = _now_iso()
                            row["updated_by"] = clean_actor
                            _save_locked(path, ledger)
                            return {"system_interface": row, "idempotent": False, "updated_contract_meta": True}
                    return {"system_interface": row, "idempotent": True}
        item: dict[str, Any] = {
            "interface_id": _new_id("ifc"),
            "system_name": clean_sys,
            "interface_ref": clean_ref,
            "protocol": clean_proto,
            "access_mode": clean_mode,
            "data_level": clean_dl,
            "approval_policy": clean_policy,
            "notes": clean_notes,
            "recorded_at": _now_iso(),
            "recorded_by": clean_actor,
        }
        if clean_cmeta:
            item["contract_meta"] = clean_cmeta
        ledger["system_interfaces"].append(item)
        _save_locked(path, ledger)
    return {"system_interface": item, "idempotent": False}


def add_prototype(
    data_dir: Path,
    engagement_id: str,
    *,
    title: str,
    artifact_ref: str,
    artifact_sha256: str = "",
    notes: str = "",
    actor: str = "fde@local",
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_title = _clean_str(title, "title", required=True, max_len=240)
    clean_ref = _clean_str(artifact_ref, "artifact_ref", required=True, max_len=500)
    clean_sha = _clean_sha256(artifact_sha256, "artifact_sha256", required=False)
    clean_notes = _clean_str(notes, "notes", required=False, max_len=800)
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        item = {
            "prototype_id": _new_id("proto"),
            "title": clean_title,
            "artifact_ref": clean_ref,
            "artifact_sha256": clean_sha,
            "notes": clean_notes,
            "status": "draft",
            "feedback_notes": [],
            "promoted_record_id": "",
            "recorded_at": _now_iso(),
            "recorded_by": clean_actor,
        }
        ledger["prototypes"].append(item)
        _save_locked(path, ledger)
    return {"prototype": item}


def add_prototype_feedback(
    data_dir: Path,
    engagement_id: str,
    prototype_id: str,
    *,
    reviewer: str,
    summary: str,
    decision_impact: str = "",
    promote_to_confirmed: bool = False,
    linked_ac_ids: Sequence[str] | str = (),
    recorded_by: str = "",
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_pid = _clean_str(prototype_id, "prototype_id", required=True, max_len=64)
    clean_rev = _clean_str(reviewer, "reviewer", required=True, max_len=160)
    clean_rec_by = _clean_str(recorded_by, "recorded_by", required=False, max_len=160) or clean_rev
    clean_sum = _clean_str(summary, "summary", required=True, max_len=1500)
    clean_imp = _clean_str(decision_impact, "decision_impact", required=False, max_len=600)
    clean_acs = _clean_str_list(linked_ac_ids, "linked_ac_ids")

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        target = next((r for r in ledger["prototypes"] if r.get("prototype_id") == clean_pid), None)
        if target is None:
            raise ContextLedgerError("not_found", f"交互原型不存在：{clean_pid}")

        now = _now_iso()
        note = {
            "note_id": _new_id("fb"),
            "reviewer": clean_rev,
            "recorded_by": clean_rec_by,
            "summary": clean_sum,
            "decision_impact": clean_imp,
            "recorded_at": now,
        }
        target.setdefault("feedback_notes", []).append(note)
        target["status"] = "reviewed"

        confirmed_rec: dict[str, Any] | None = None
        if promote_to_confirmed:
            confirmed_rec = {
                "record_id": _new_id("cnf"),
                "title": f"原型试用确认：{target.get('title', clean_pid)}",
                "decision": clean_sum,
                "scope_impact": clean_imp or "来自交互原型客户反馈",
                "confirmed_by": clean_rev,
                "recorded_by": clean_rec_by,
                "confirmed_at": now,
                "source_refs": [str(target.get("artifact_ref") or clean_pid)],
                "linked_ac_ids": clean_acs,
            }
            ledger["confirmed_records"].append(confirmed_rec)
            target["promoted_record_id"] = confirmed_rec["record_id"]
        _save_locked(path, ledger)
    return {"prototype": target, "feedback": note, "confirmed_record": confirmed_rec}


MAX_PROTOTYPE_HTML_BYTES = 512 * 1024
PROTOTYPE_SANDBOX_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; font-src data:; connect-src 'none'; object-src 'none'; "
    "frame-src 'none'; worker-src 'none'; child-src 'none'; form-action 'none'; base-uri 'none';"
)
_PROTO_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("external_url", re.compile(r"(?:https?|wss?|ftp)://|(?<![A-Za-z0-9:])//[A-Za-z0-9.-]+\.[A-Za-z]{2,}", re.IGNORECASE)),
    ("forbidden_tag", re.compile(r"<\s*(?:base|object|embed|applet|iframe|frame|frameset)\b", re.IGNORECASE)),
    ("external_script_src", re.compile(r"<\s*script\b[^>]*\bsrc\s*=", re.IGNORECASE)),
    ("meta_refresh", re.compile(r"http-equiv\s*=\s*['\"]?\s*refresh\b", re.IGNORECASE)),
    ("parent_escape", re.compile(r"\b(?:window\.parent|window\.top|parent\.location|top\.location|frameElement|window\.opener)\b", re.IGNORECASE)),
    ("storage_or_cookie", re.compile(r"\b(?:document\.cookie|document\.domain|localStorage|sessionStorage|indexedDB)\b", re.IGNORECASE)),
    ("network_api", re.compile(r"\b(?:fetch\s*\(|(?:XMLHttpRequest|sendBeacon|WebSocket|EventSource)\b)", re.IGNORECASE)),
    ("csp_meta_override", re.compile(r"http-equiv\s*=\s*['\"]?\s*content-security-policy\b", re.IGNORECASE)),
)


def scan_prototype_html_safety(html_text: str) -> list[str]:
    """静态扫描离线单文件 HTML 原型，拦截外链、网络调用、父窗口逃逸与存储读取（fail-closed）。"""
    findings: list[str] = []
    for code, pat in _PROTO_FORBIDDEN_PATTERNS:
        if pat.search(html_text):
            findings.append(code)
    return findings


class _PrototypeHeadLocator(HTMLParser):
    """基于标准库 HTMLParser 定位首个真实 <head> 标签位置（原生跳过注释与 script/style 内容，防 <!-- <head> --> 绕过）。"""

    def __init__(self, html_text: str) -> None:
        super().__init__(convert_charrefs=False)
        self._html = html_text
        self._line_starts: list[int] = [0]
        idx = 0
        for line in html_text.splitlines(keepends=True):
            idx += len(line)
            self._line_starts.append(idx)
        self.head_insert_pos: int | None = None
        self.doctype_end_pos: int | None = None
        self._stopped = False

    def _offset(self) -> int:
        line, col = self.getpos()
        base = self._line_starts[line - 1] if 1 <= line <= len(self._line_starts) else len(self._html)
        return base + col

    def handle_decl(self, decl: str) -> None:
        if self._stopped or self.doctype_end_pos is not None:
            return
        if decl.strip().lower().startswith("doctype"):
            start = self._offset()
            gt = self._html.find(">", start)
            if gt != -1:
                self.doctype_end_pos = gt + 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._stopped:
            return
        low = tag.lower()
        if low == "head":
            start = self._offset()
            raw_tag = self.get_starttag_text() or ""
            if raw_tag:
                self.head_insert_pos = start + len(raw_tag)
            else:
                gt = self._html.find(">", start)
                self.head_insert_pos = (gt + 1) if gt != -1 else start
            self._stopped = True
        elif low in ("body", "script", "style"):
            # 若真实 <head> 尚未出现就遇到 body/script/style，立即停止，走头部前置注入，确保 CSP 先于任何脚本生效
            self._stopped = True


def _inject_prototype_csp(html_text: str) -> str:
    meta_tag = f'<meta http-equiv="Content-Security-Policy" content="{PROTOTYPE_SANDBOX_CSP}">'
    locator = _PrototypeHeadLocator(html_text)
    locator.feed(html_text)
    locator.close()
    if locator.head_insert_pos is not None:
        pos = locator.head_insert_pos
        return html_text[:pos] + "\n  " + meta_tag + html_text[pos:]
    if locator.doctype_end_pos is not None:
        pos = locator.doctype_end_pos
        return html_text[:pos] + "\n<head>" + meta_tag + "</head>" + html_text[pos:]
    return "<head>" + meta_tag + "</head>\n" + html_text


def load_safe_prototype_preview(
    data_dir: Path,
    engagement_id: str,
    prototype_id: str,
    *,
    allowed_roots: Sequence[Path] = (),
) -> dict[str, Any]:
    """受控读取单文件离线 HTML 原型（路径囚禁 + 大小上限 + 禁外链/逃逸扫描 + 强注入 CSP）。"""
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_pid = _clean_str(prototype_id, "prototype_id", required=True, max_len=64)
    ledger = load_context_ledger(Path(data_dir), eid)
    if ledger is None:
        raise ContextLedgerError("not_found", f"交互原型不存在：{clean_pid}")
    target = next((r for r in ledger["prototypes"] if r.get("prototype_id") == clean_pid), None)
    if target is None:
        raise ContextLedgerError("not_found", f"交互原型不存在：{clean_pid}")

    raw_ref = str(target.get("artifact_ref") or "").strip().replace("\\", "/")
    if not raw_ref or ":" in raw_ref or raw_ref.startswith("/") or ".." in raw_ref.split("/"):
        raise ContextLedgerError("unsafe_prototype_path", "原型路径仅允许安全相对路径（禁止盘符、绝对路径与 ..）")

    roots: list[Path] = [eng_dir.resolve()]
    for r in allowed_roots:
        try:
            rp = Path(r).resolve()
            if rp.is_dir():
                roots.append(rp)
        except OSError:
            continue

    resolved_file: Path | None = None
    for base in roots:
        cand = base / raw_ref
        try:
            if cand.is_symlink():
                continue
            rp = cand.resolve()
            if rp.is_relative_to(base) and rp.is_file():
                resolved_file = rp
                break
        except OSError:
            continue

    if resolved_file is None:
        raise ContextLedgerError("not_found", f"原型文件不存在或越出受管白名单边界：{raw_ref}")
    if resolved_file.suffix.lower() not in (".html", ".htm"):
        raise ContextLedgerError("unsupported_prototype_type", "离线安全试看仅支持单文件 .html / .htm 原型")

    file_size = resolved_file.stat().st_size
    if file_size > MAX_PROTOTYPE_HTML_BYTES:
        raise ContextLedgerError(
            "prototype_too_large",
            f"原型文件体积 {file_size} 字节超过安全上限 {MAX_PROTOTYPE_HTML_BYTES} 字节",
        )
    raw_bytes = resolved_file.read_bytes()
    if len(raw_bytes) > MAX_PROTOTYPE_HTML_BYTES:
        raise ContextLedgerError(
            "prototype_too_large",
            f"原型文件体积 {len(raw_bytes)} 字节超过安全上限 {MAX_PROTOTYPE_HTML_BYTES} 字节",
        )
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    expected_sha = str(target.get("artifact_sha256") or "").strip().lower()
    if expected_sha and actual_sha != expected_sha:
        raise ContextLedgerError(
            "integrity_error",
            f"原型文件哈希已变更，拒绝预览（expected={expected_sha[:12]} actual={actual_sha[:12]}）",
        )

    html_text = raw_bytes.decode("utf-8", errors="replace")
    violations = scan_prototype_html_safety(html_text)
    if violations:
        raise ContextLedgerError(
            "unsafe_prototype_html",
            f"离线原型未通过静态安全扫描（已拦截：{', '.join(violations)}），禁止预览",
        )

    hardened_html = _inject_prototype_csp(html_text)
    return {
        "prototype_id": clean_pid,
        "title": str(target.get("title") or clean_pid),
        "artifact_ref": raw_ref,
        "sha256": actual_sha,
        "bytes_size": len(raw_bytes),
        "sandbox_policy": "allow-scripts",
        "csp_injected": True,
        "csp": PROTOTYPE_SANDBOX_CSP,
        "html": hardened_html,
    }


def clear_impact_alert(
    data_dir: Path,
    engagement_id: str,
    alert_id: str,
    *,
    actor: str = "fde@local",
    note: str = "",
) -> dict[str, Any]:
    eid, eng_dir = _validate_engagement_exists(Path(data_dir), engagement_id)
    clean_aid = _clean_str(alert_id, "alert_id", required=True, max_len=64)
    clean_actor = _clean_str(actor, "actor", required=False, max_len=160) or "fde@local"
    clean_note = _clean_str(note, "note", required=False, max_len=600)

    path = eng_dir / LEDGER_FILENAME
    with process_file_lock(store._fde_lock_path(path)):
        ledger = _read_or_init_locked(path, eid)
        target = next((r for r in ledger["impact_alerts"] if r.get("alert_id") == clean_aid), None)
        if target is None:
            raise ContextLedgerError("not_found", f"影响回查提醒不存在：{clean_aid}")
        if target.get("status") == "cleared":
            raise ContextLedgerError("already_cleared", f"影响回查提醒 {clean_aid} 已清理")
        target["status"] = "cleared"
        target["cleared_by"] = clean_actor
        target["cleared_at"] = _now_iso()
        target["clear_note"] = clean_note
        _save_locked(path, ledger)
    return {"impact_alert": target}


# ================================================================ 投影摘要


def summarize_context_ledger(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读投影摘要，供 engagement_detail 与 03 需求 / 02 作战台消费（无文件时零侵入返回 none）。"""
    try:
        ledger = load_context_ledger(Path(data_dir), engagement_id)
    except ContextLedgerError as exc:
        return {
            "status": "corrupt",
            "schema_version": SCHEMA_VERSION,
            "raw_sources_count": 0,
            "active_facts_count": 0,
            "open_assumptions_count": 0,
            "open_questions_count": 0,
            "high_severity_open_questions": 0,
            "confirmed_records_count": 0,
            "system_interfaces_count": 0,
            "write_interfaces_count": 0,
            "prototypes_count": 0,
            "open_impact_alerts_count": 0,
            "impacted_ac_ids": [],
            "pre_lock_warnings": [f"context-ledger.json 损坏：{exc}"],
            "error": str(exc),
            "raw_sources": [],
            "business_facts": [],
            "assumptions": [],
            "open_questions": [],
            "confirmed_records": [],
            "system_interfaces": [],
            "prototypes": [],
            "impact_alerts": [],
        }

    if ledger is None:
        return {
            "status": "none",
            "schema_version": SCHEMA_VERSION,
            "raw_sources_count": 0,
            "active_facts_count": 0,
            "open_assumptions_count": 0,
            "open_questions_count": 0,
            "high_severity_open_questions": 0,
            "confirmed_records_count": 0,
            "system_interfaces_count": 0,
            "write_interfaces_count": 0,
            "prototypes_count": 0,
            "open_impact_alerts_count": 0,
            "impacted_ac_ids": [],
            "pre_lock_warnings": [],
            "raw_sources": [],
            "business_facts": [],
            "assumptions": [],
            "open_questions": [],
            "confirmed_records": [],
            "system_interfaces": [],
            "prototypes": [],
            "impact_alerts": [],
        }

    active_facts = [r for r in ledger["business_facts"] if r.get("status") == "active"]
    open_assumptions = [r for r in ledger["assumptions"] if r.get("status") == "open"]
    open_questions = [r for r in ledger["open_questions"] if r.get("status") == "open"]
    high_q = [r for r in open_questions if r.get("severity") == "high"]
    write_ifcs = [r for r in ledger["system_interfaces"] if r.get("access_mode") == "write_action"]
    open_alerts = [r for r in ledger["impact_alerts"] if r.get("status") == "open"]
    impacted_acs: list[str] = []
    seen_ac: set[str] = set()
    for alert in open_alerts:
        for ac_id in alert.get("impacted_ac_ids") or []:
            clean = str(ac_id or "").strip()
            if clean and clean not in seen_ac:
                seen_ac.add(clean)
                impacted_acs.append(clean)

    warnings: list[str] = []
    if high_q:
        warnings.append(f"存在 {len(high_q)} 条高优待确认问题未闭环，建议锁版 ARD 前与客户确认口径")
    elif open_questions:
        warnings.append(f"存在 {len(open_questions)} 条待确认问题未闭环")
    if open_assumptions:
        warnings.append(f"存在 {len(open_assumptions)} 条暂时推测尚未验证转正")
    if open_alerts:
        warnings.append(
            f"存在 {len(open_alerts)} 条业务事实订正回查提醒（涉及 AC：{', '.join(impacted_acs) or '待核对'}）"
        )

    return {
        "status": "valid",
        "schema_version": ledger["schema_version"],
        "updated_at": ledger.get("updated_at", ""),
        "raw_sources_count": len(ledger["raw_sources"]),
        "active_facts_count": len(active_facts),
        "open_assumptions_count": len(open_assumptions),
        "open_questions_count": len(open_questions),
        "high_severity_open_questions": len(high_q),
        "confirmed_records_count": len(ledger["confirmed_records"]),
        "system_interfaces_count": len(ledger["system_interfaces"]),
        "write_interfaces_count": len(write_ifcs),
        "prototypes_count": len(ledger["prototypes"]),
        "open_impact_alerts_count": len(open_alerts),
        "impacted_ac_ids": impacted_acs,
        "pre_lock_warnings": warnings,
        "raw_sources": ledger["raw_sources"],
        "business_facts": ledger["business_facts"],
        "assumptions": ledger["assumptions"],
        "open_questions": ledger["open_questions"],
        "confirmed_records": ledger["confirmed_records"],
        "system_interfaces": ledger["system_interfaces"],
        "prototypes": ledger["prototypes"],
        "impact_alerts": ledger["impact_alerts"],
    }


__all__ = [
    "SCHEMA_VERSION",
    "LEDGER_FILENAME",
    "RAW_SOURCE_KINDS",
    "FACT_CATEGORIES",
    "QUESTION_SEVERITIES",
    "INTERFACE_PROTOCOLS",
    "INTERFACE_ACCESS_MODES",
    "INTERFACE_SIDE_EFFECT_LEVELS",
    "INTERFACE_RETRY_SAFETIES",
    "DATA_LEVELS",
    "PROTOTYPE_STATUSES",
    "ContextLedgerError",
    "context_ledger_path",
    "load_context_ledger",
    "add_raw_source",
    "add_business_fact",
    "revise_business_fact",
    "add_assumption",
    "resolve_assumption",
    "add_open_question",
    "resolve_open_question",
    "add_confirmed_record",
    "add_system_interface",
    "add_prototype",
    "add_prototype_feedback",
    "MAX_PROTOTYPE_HTML_BYTES",
    "PROTOTYPE_SANDBOX_CSP",
    "scan_prototype_html_safety",
    "load_safe_prototype_preview",
    "clear_impact_alert",
    "summarize_context_ledger",
]
