"""轻量语义层只读投影、运行期三态反馈流（严守 R4）与人审三区隔离回流飞轮（v4.4 Change 4 红队加固版）。

架构与红线约束（纯 Python 标准库，0 新增 PG 表，严守 R1 / R2 / R4 / R6）：
1. **轻量语义层（零第二套账本）**：直接只读聚合既有 `context-ledger.json` 的 `business_facts`
   （含可选 `semantic_meta`）与 `system_interfaces`（含可选 `contract_meta`），自动检出同
   `term_key` 下的多条活跃业务事实口径冲突；
2. **运行反馈三态（严守 R4 · fail-closed）**：按 `model_error` / `tool_error` / `business_outcome`
   三态写入 `state_io` 双模流域 `runtime_feedback`；对文本与来源执行 PII/Bearer/密钥全量脱敏；
   当 `outcome_status == "outcome_unknown"`、关联接口不存在、台账损坏、或接口有效重放安全策略不为
   `safe_replay`（含旧版无 `contract_meta` 的 `write_action` 接口默认 `requires_approval`）时，
   无条件派生 `auto_retry_allowed = False`；
3. **人审三区隔离与完整哈希链回流飞轮**：持久化于 `state_io` 双模文档域 `human_review_zones`
   （带 HA CAS 并发保护）：
   - `raw_zone`：只读原始失败样本区（捕获后不可篡改，留存 `sample_sha256`）；
   - `annotation_zone`：标注与候选断言定义区（冻结 `annotation_sha256` 绑定归因、目标路径与断言）；
   - `review_zone`：独立复核签认区（复用 `security_primitives.same_actor_identity` 强制四眼隔离，
     同时锁定 `raw_sample_sha256` 与 `annotation_sha256`）；
   - 晋升至 `golden_eval` 前全链重验 `raw_zone → annotation_zone → review_zone` 完整性，
     并按 `annotation_id` 唯一去重，且经受保护内部通道 `_allow_protected_source=True` 写入黄金集。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from . import context_ledger
from . import golden_eval
from . import security_primitives
from . import state_io
from . import store
from .fs_lock import process_file_lock

SCHEMA_VERSION = "bandi-semantics-feedback/1.0"
FEEDBACK_REL_PATH = Path("feedback") / "runtime-feedback.jsonl"
REVIEW_ZONES_REL_PATH = Path("feedback") / "human-review-zones.json"

FEEDBACK_LAYERS: tuple[str, ...] = ("model_error", "tool_error", "business_outcome")
OUTCOME_STATUSES: tuple[str, ...] = ("known_failure", "known_success", "outcome_unknown")
REVIEW_DECISIONS: tuple[str, ...] = ("approved", "rejected")


class SemanticsFeedbackError(ValueError):
    """语义视图、运行反馈或人审三区隔离飞轮校验与门禁错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _clean_text(value: Any, label: str, *, required: bool = False, max_len: int = 1000, scrub: bool = True) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise SemanticsFeedbackError("invalid", f"{label} 必须是字符串")
    if scrub and text:
        text = security_primitives.scrub_text_pii_and_secrets(text, max_len=max_len)
    if required and not text:
        raise SemanticsFeedbackError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        text = text[:max_len]
    return text


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _raw_sample_core(eid: str, sample: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "engagement_id": eid,
        "feedback_layer": str(sample.get("feedback_layer") or ""),
        "raw_summary": str(sample.get("raw_summary") or ""),
        "feedback_id": str(sample.get("feedback_id") or ""),
        "source_ref": str(sample.get("source_ref") or ""),
        "ac_id": str(sample.get("ac_id") or ""),
    }


def _annotation_core(eid: str, ann: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "engagement_id": eid,
        "sample_id": str(ann.get("sample_id") or ""),
        "raw_sample_sha256": str(ann.get("raw_sample_sha256") or ""),
        "feedback_layer": str(ann.get("feedback_layer") or ""),
        "annotator": str(ann.get("annotator") or ""),
        "root_cause": str(ann.get("root_cause") or ""),
        "expected_behavior": str(ann.get("expected_behavior") or ""),
        "target_path": str(ann.get("target_path") or ""),
        "category": str(ann.get("category") or ""),
        "ac_ids": list(ann.get("ac_ids") or []),
        "assertions": list(ann.get("assertions") or []),
    }


def _effective_interface_policies(ifc: Mapping[str, Any]) -> tuple[str, str]:
    """视图与反馈记录共享的统一接口副作用与重放安全派生器（旧 write_action 缺省 requires_approval）。"""
    cmeta = ifc.get("contract_meta") if isinstance(ifc.get("contract_meta"), Mapping) else {}
    access_mode = str(ifc.get("access_mode") or "read_only").strip().lower()
    side_effect = str(
        cmeta.get("side_effect_level") or ("mutating_write" if access_mode == "write_action" else "read_only")
    ).strip().lower()
    retry_safety = str(
        cmeta.get("retry_safety") or ("requires_approval" if access_mode == "write_action" else "safe_replay")
    ).strip().lower()
    return side_effect, retry_safety


def _require_engagement(data_dir: Path, engagement_id: str) -> tuple[str, Path]:
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise SemanticsFeedbackError("invalid", str(exc)) from exc
    if not store.engagement_exists(Path(data_dir), eid):
        raise SemanticsFeedbackError("not_found", f"Engagement 不存在：{eid}")
    return eid, store.engagement_dir(Path(data_dir), eid)


def runtime_feedback_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / FEEDBACK_REL_PATH


def review_zones_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / REVIEW_ZONES_REL_PATH


# ================================================================ 1. 轻量语义层只读视图


def build_semantic_view(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """直接基于既有 context-ledger.json 聚合轻量业务语义层视图与同术语口径冲突（不造第二套账本）。"""
    eid, _eng_dir = _require_engagement(Path(data_dir), engagement_id)
    try:
        ledger = context_ledger.load_context_ledger(Path(data_dir), eid)
    except context_ledger.ContextLedgerError as exc:
        raise SemanticsFeedbackError(exc.code, str(exc)) from exc

    if ledger is None:
        return {
            "schema_version": SCHEMA_VERSION,
            "engagement_id": eid,
            "status": "empty",
            "terms_count": 0,
            "terms": [],
            "term_conflicts": [],
            "interfaces_count": 0,
            "non_replayable_interfaces_count": 0,
            "interfaces": [],
        }

    term_groups: dict[str, list[dict[str, Any]]] = {}
    terms_out: list[dict[str, Any]] = []
    for fact in ledger.get("business_facts") or []:
        if not isinstance(fact, Mapping) or fact.get("status") != "active":
            continue
        sem = fact.get("semantic_meta")
        if not isinstance(sem, Mapping) or not sem:
            continue
        term_key = str(sem.get("term_key") or "").strip()
        entry = {
            "fact_id": str(fact.get("fact_id") or ""),
            "category": str(fact.get("category") or ""),
            "statement": str(fact.get("statement") or ""),
            "term_key": term_key,
            "aliases": list(sem.get("aliases") or []),
            "metric_formula": str(sem.get("metric_formula") or ""),
            "entity_domain": str(sem.get("entity_domain") or ""),
            "boundary_rules": list(sem.get("boundary_rules") or []),
            "linked_ac_ids": list(fact.get("linked_ac_ids") or []),
            "source_refs": list(fact.get("source_refs") or []),
        }
        terms_out.append(entry)
        if term_key:
            term_groups.setdefault(term_key.lower(), []).append(entry)

    term_conflicts: list[dict[str, Any]] = []
    for norm_key, rows in sorted(term_groups.items()):
        if len(rows) < 2:
            continue
        distinct_defs = {
            (str(r["statement"]).strip(), str(r["metric_formula"]).strip())
            for r in rows
        }
        if len(distinct_defs) >= 2:
            term_conflicts.append(
                {
                    "term_key": rows[0]["term_key"] or norm_key,
                    "fact_ids": [r["fact_id"] for r in rows],
                    "statements": [r["statement"] for r in rows],
                    "metric_formulas": [r["metric_formula"] for r in rows if r["metric_formula"]],
                    "summary": f"术语键 `{rows[0]['term_key']}` 存在 {len(rows)} 条活跃业务事实口径冲突，ARD 锁版前须统一唯一口径",
                }
            )

    interfaces_out: list[dict[str, Any]] = []
    non_replayable_cnt = 0
    for ifc in ledger.get("system_interfaces") or []:
        if not isinstance(ifc, Mapping):
            continue
        cmeta = ifc.get("contract_meta") if isinstance(ifc.get("contract_meta"), Mapping) else {}
        access_mode = str(ifc.get("access_mode") or "read_only")
        side_effect, retry_safety = _effective_interface_policies(ifc)
        if retry_safety == "non_replayable":
            non_replayable_cnt += 1
        interfaces_out.append(
            {
                "interface_id": str(ifc.get("interface_id") or ""),
                "system_name": str(ifc.get("system_name") or ""),
                "interface_ref": str(ifc.get("interface_ref") or ""),
                "protocol": str(ifc.get("protocol") or "rest"),
                "access_mode": access_mode,
                "data_level": str(ifc.get("data_level") or "L2"),
                "approval_policy": str(ifc.get("approval_policy") or ""),
                "http_method": str(cmeta.get("http_method") or ""),
                "path_pattern": str(cmeta.get("path_pattern") or ""),
                "side_effect_level": side_effect,
                "retry_safety": retry_safety,
                "owner_system": str(cmeta.get("owner_system") or ""),
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "status": "valid",
        "terms_count": len(terms_out),
        "terms": terms_out,
        "term_conflicts": term_conflicts,
        "interfaces_count": len(interfaces_out),
        "non_replayable_interfaces_count": non_replayable_cnt,
        "interfaces": interfaces_out,
    }


# ================================================================ 2. 运行期三态反馈流（严守 R4）


def _resolve_interface_retry_safety(data_dir: Path, eid: str, interface_id: str) -> tuple[str, str]:
    """返回 (status, retry_safety_or_reason)；台账损坏或接口不存在一律 fail-closed。"""
    if not interface_id:
        return "unbound", ""
    try:
        ledger = context_ledger.load_context_ledger(Path(data_dir), eid)
    except context_ledger.ContextLedgerError:
        return "corrupt", "ledger_corrupt_no_auto_retry"
    if not ledger:
        return "missing", "unresolved_interface_no_auto_retry"
    for ifc in ledger.get("system_interfaces") or []:
        if isinstance(ifc, Mapping) and str(ifc.get("interface_id") or "") == interface_id:
            _se, rs = _effective_interface_policies(ifc)
            return "ok", rs
    return "missing", "unresolved_interface_no_auto_retry"


def record_runtime_feedback(
    data_dir: Path,
    engagement_id: str,
    *,
    feedback_layer: str,
    outcome_status: str,
    summary: str,
    source_ref: str = "",
    interface_id: str = "",
    ac_id: str = "",
    request_auto_retry: bool = False,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """记录一条脱敏三态运行反馈，严守 R4（outcome_unknown、损坏台账、未知/非 safe_replay 接口均永禁自动重试）。"""
    eid, eng_dir = _require_engagement(Path(data_dir), engagement_id)
    if not isinstance(request_auto_retry, bool):
        raise SemanticsFeedbackError("invalid", "request_auto_retry 必须是布尔值")
    layer = _clean_text(feedback_layer, "feedback_layer", required=True, max_len=32, scrub=False).lower()
    if layer not in FEEDBACK_LAYERS:
        raise SemanticsFeedbackError("invalid", f"feedback_layer 必须是 {FEEDBACK_LAYERS}")
    outcome = _clean_text(outcome_status, "outcome_status", required=True, max_len=32, scrub=False).lower()
    if outcome not in OUTCOME_STATUSES:
        raise SemanticsFeedbackError("invalid", f"outcome_status 必须是 {OUTCOME_STATUSES}")
    clean_summary = _clean_text(summary, "summary", required=True, max_len=1200, scrub=True)
    clean_src = _clean_text(source_ref, "source_ref", required=False, max_len=240, scrub=True)
    clean_ifc = _clean_text(interface_id, "interface_id", required=False, max_len=64, scrub=False)
    clean_ac = _clean_text(ac_id, "ac_id", required=False, max_len=64, scrub=False)
    clean_actor = _clean_text(actor, "actor", required=True, max_len=160, scrub=False)

    ifc_status, ifc_val = _resolve_interface_retry_safety(Path(data_dir), eid, clean_ifc)
    ifc_retry_safety = ifc_val if ifc_status == "ok" else ""
    retry_block_reason = ""
    if outcome == "outcome_unknown":
        auto_retry_allowed = False
        retry_block_reason = "R4_outcome_unknown_no_auto_retry"
    elif ifc_status in ("corrupt", "missing"):
        auto_retry_allowed = False
        retry_block_reason = ifc_val
    elif ifc_status == "ok" and ifc_retry_safety != "safe_replay":
        auto_retry_allowed = False
        retry_block_reason = (
            "interface_non_replayable_no_auto_retry"
            if ifc_retry_safety == "non_replayable"
            else "interface_requires_human_approval"
        )
    elif outcome == "known_success":
        auto_retry_allowed = False
        retry_block_reason = "already_succeeded"
    else:
        auto_retry_allowed = bool(request_auto_retry)

    entry: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "feedback_id": _new_id("fbk"),
        "engagement_id": eid,
        "feedback_layer": layer,
        "outcome_status": outcome,
        "summary": clean_summary,
        "source_ref": clean_src,
        "interface_id": clean_ifc,
        "interface_retry_safety": ifc_retry_safety,
        "ac_id": clean_ac,
        "requested_auto_retry": bool(request_auto_retry),
        "auto_retry_allowed": auto_retry_allowed,
        "retry_block_reason": retry_block_reason,
        "recorded_at": _now_iso(),
        "recorded_by": clean_actor,
    }
    fb_path = eng_dir / FEEDBACK_REL_PATH
    with process_file_lock(store._fde_lock_path(eng_dir / "engagement.json")):
        try:
            state_io.append_jsonl_record(
                Path(data_dir),
                namespace="runtime_feedback",
                engagement_id=eid,
                file_path=fb_path,
                record=entry,
            )
        except (OSError, state_io.StateIoError) as exc:
            raise SemanticsFeedbackError("corrupt", f"写入运行反馈失败：{exc}") from exc
    return {"ok": True, "feedback": entry}


def list_runtime_feedback(data_dir: Path, engagement_id: str, *, layer: str = "") -> dict[str, Any]:
    eid, eng_dir = _require_engagement(Path(data_dir), engagement_id)
    clean_layer = _clean_text(layer, "layer", required=False, max_len=32, scrub=False).lower()
    if clean_layer and clean_layer not in FEEDBACK_LAYERS:
        raise SemanticsFeedbackError("invalid", f"layer 必须是 {FEEDBACK_LAYERS}")
    fb_path = eng_dir / FEEDBACK_REL_PATH
    try:
        _existed, items = state_io.read_jsonl_records(
            Path(data_dir),
            namespace="runtime_feedback",
            engagement_id=eid,
            file_path=fb_path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        raise SemanticsFeedbackError("corrupt", f"读取运行反馈失败：{exc}") from exc

    filtered = [
        dict(it)
        for it in items
        if isinstance(it, Mapping) and (not clean_layer or str(it.get("feedback_layer") or "") == clean_layer)
    ]
    by_layer = {k: 0 for k in FEEDBACK_LAYERS}
    unknown_count = 0
    for it in filtered:
        lv = str(it.get("feedback_layer") or "")
        if lv in by_layer:
            by_layer[lv] += 1
        if str(it.get("outcome_status") or "") == "outcome_unknown":
            unknown_count += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "total": len(filtered),
        "by_layer": by_layer,
        "outcome_unknown_count": unknown_count,
        "items": filtered,
    }


# ================================================================ 3. 人审三区隔离与黄金集回流飞轮


def _empty_zones(eid: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "engagement_id": eid,
        "updated_at": "",
        "raw_zone": [],
        "annotation_zone": [],
        "review_zone": [],
    }


def _validate_zones_doc(doc: Any, eid: str) -> dict[str, Any]:
    if not isinstance(doc, Mapping):
        raise SemanticsFeedbackError("corrupt", "human-review-zones.json 结构非法")
    if str(doc.get("engagement_id") or "") not in ("", eid):
        raise SemanticsFeedbackError("corrupt", "human-review-zones.json engagement_id 不匹配")
    out = _empty_zones(eid)
    out["updated_at"] = str(doc.get("updated_at") or "")
    for key in ("raw_zone", "annotation_zone", "review_zone"):
        rows = doc.get(key, [])
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise SemanticsFeedbackError("corrupt", f"human-review-zones.json 字段 {key} 损坏")
        out[key] = [dict(r) for r in rows]
    return out


def _verify_raw_sample_integrity(eid: str, raw_sample: Mapping[str, Any]) -> str:
    expected = str(raw_sample.get("sample_sha256") or "").strip().lower()
    actual = _canonical_sha256(_raw_sample_core(eid, raw_sample))
    if not expected or actual != expected:
        raise SemanticsFeedbackError(
            "integrity_error",
            f"raw_zone 样本 {raw_sample.get('sample_id') or '?'} 摘要校验失败（疑似被篡改）",
        )
    return actual


def _verify_annotation_integrity(eid: str, ann: Mapping[str, Any], raw_sample: Mapping[str, Any]) -> str:
    raw_sha = _verify_raw_sample_integrity(eid, raw_sample)
    if str(ann.get("raw_sample_sha256") or "").strip().lower() != raw_sha:
        raise SemanticsFeedbackError(
            "integrity_error",
            f"annotation_zone 标注 {ann.get('annotation_id') or '?'} 与 raw_zone 原始摘要不一致",
        )
    expected_ann_sha = str(ann.get("annotation_sha256") or "").strip().lower()
    actual_ann_sha = _canonical_sha256(_annotation_core(eid, ann))
    if expected_ann_sha and actual_ann_sha != expected_ann_sha:
        raise SemanticsFeedbackError(
            "integrity_error",
            f"annotation_zone 标注 {ann.get('annotation_id') or '?'} 内容已被篡改（annotation_sha256 不匹配）",
        )
    return actual_ann_sha


def load_human_review_zones(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    eid, eng_dir = _require_engagement(Path(data_dir), engagement_id)
    fp = eng_dir / REVIEW_ZONES_REL_PATH
    try:
        doc = state_io.read_json_doc(
            Path(data_dir),
            namespace="human_review_zones",
            doc_key=eid,
            file_path=fp,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        raise SemanticsFeedbackError("corrupt", f"读取人审三区隔离台账损坏：{exc}") from exc
    if doc is None:
        return {**_empty_zones(eid), "status": "empty"}
    validated = _validate_zones_doc(doc, eid)
    return {**validated, "status": "valid"}


def _read_zones_locked(data_dir: Path, eid: str, fp: Path) -> tuple[dict[str, Any], int | None]:
    ha_on = state_io.is_ha_mode(Path(data_dir))
    try:
        if ha_on:
            doc, ver = state_io.read_json_doc_with_version(
                Path(data_dir),
                namespace="human_review_zones",
                doc_key=eid,
                file_path=fp,
            )
            return (_empty_zones(eid) if doc is None else _validate_zones_doc(doc, eid)), ver
        doc = state_io.read_json_doc(
            Path(data_dir),
            namespace="human_review_zones",
            doc_key=eid,
            file_path=fp,
        )
        return (_empty_zones(eid) if doc is None else _validate_zones_doc(doc, eid)), None
    except (OSError, ValueError, state_io.StateIoError) as exc:
        raise SemanticsFeedbackError("corrupt", f"读取人审三区隔离台账损坏：{exc}") from exc


def _save_zones_locked(data_dir: Path, eid: str, fp: Path, zones: dict[str, Any], cas_ver: int | None) -> None:
    zones["updated_at"] = _now_iso()
    try:
        state_io.write_json_doc(
            Path(data_dir),
            namespace="human_review_zones",
            doc_key=eid,
            engagement_id=eid,
            file_path=fp,
            payload=zones,
            expected_version=cas_ver,
        )
    except state_io.StateIoError as exc:
        if exc.code == "version_conflict":
            raise SemanticsFeedbackError("version_conflict", "人审三区台账并发冲突，请刷新后重试") from None
        raise SemanticsFeedbackError("corrupt", f"保存人审三区台账失败：{exc}") from None


def ingest_raw_feedback_sample(
    data_dir: Path,
    engagement_id: str,
    *,
    feedback_layer: str,
    raw_summary: str,
    feedback_id: str = "",
    source_ref: str = "",
    ac_id: str = "",
    captured_by: str = "fde@local",
) -> dict[str, Any]:
    """三区隔离第 1 区（raw_zone）：只读捕获脱敏原始失败样本并生成不可篡改 SHA-256 指纹。"""
    eid, eng_dir = _require_engagement(Path(data_dir), engagement_id)
    layer = _clean_text(feedback_layer, "feedback_layer", required=True, max_len=32, scrub=False).lower()
    if layer not in FEEDBACK_LAYERS:
        raise SemanticsFeedbackError("invalid", f"feedback_layer 必须是 {FEEDBACK_LAYERS}")
    clean_raw = _clean_text(raw_summary, "raw_summary", required=True, max_len=1500, scrub=True)
    clean_fb_id = _clean_text(feedback_id, "feedback_id", required=False, max_len=64, scrub=False)
    clean_src = _clean_text(source_ref, "source_ref", required=False, max_len=240, scrub=True)
    clean_ac = _clean_text(ac_id, "ac_id", required=False, max_len=64, scrub=False)
    clean_actor = _clean_text(captured_by, "captured_by", required=True, max_len=160, scrub=False)

    fp = eng_dir / REVIEW_ZONES_REL_PATH
    with process_file_lock(store._fde_lock_path(eng_dir / "engagement.json")):
        zones, cas_ver = _read_zones_locked(Path(data_dir), eid, fp)
        sample_core = {
            "engagement_id": eid,
            "feedback_layer": layer,
            "raw_summary": clean_raw,
            "feedback_id": clean_fb_id,
            "source_ref": clean_src,
            "ac_id": clean_ac,
        }
        sample_sha = _canonical_sha256(sample_core)
        for existing in zones["raw_zone"]:
            if existing.get("sample_sha256") == sample_sha:
                return {"ok": True, "zone": "raw_zone", "sample": existing, "reused": True}
        sample = {
            "sample_id": _new_id("raw"),
            **sample_core,
            "sample_sha256": sample_sha,
            "zone": "raw_zone",
            "immutable": True,
            "captured_at": _now_iso(),
            "captured_by": clean_actor,
        }
        zones["raw_zone"].append(sample)
        _save_zones_locked(Path(data_dir), eid, fp, zones, cas_ver)
    return {"ok": True, "zone": "raw_zone", "sample": sample, "reused": False}


def annotate_feedback_sample(
    data_dir: Path,
    engagement_id: str,
    sample_id: str,
    *,
    annotator: str,
    root_cause: str,
    expected_behavior: str,
    target_path: str,
    assertions: Sequence[Mapping[str, Any]],
    category: str = "golden_core",
    ac_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """三区隔离第 2 区（annotation_zone）：标注员基于 raw_zone 只读样本补充归因与候选工作区断言规格并冻结摘要。"""
    eid, eng_dir = _require_engagement(Path(data_dir), engagement_id)
    clean_sid = _clean_text(sample_id, "sample_id", required=True, max_len=64, scrub=False)
    clean_ann = _clean_text(annotator, "annotator", required=True, max_len=160, scrub=False)
    clean_rc = _clean_text(root_cause, "root_cause", required=True, max_len=600, scrub=True)
    clean_exp = _clean_text(expected_behavior, "expected_behavior", required=True, max_len=600, scrub=True)
    clean_cat = _clean_text(category or "golden_core", "category", required=True, max_len=32, scrub=False).lower()
    if clean_cat not in golden_eval.GOLDEN_CASE_CATEGORIES:
        raise SemanticsFeedbackError("invalid", f"category 必须是 {golden_eval.GOLDEN_CASE_CATEGORIES}")

    try:
        clean_target = golden_eval._validate_safe_rel_target(target_path, "target_path")
        golden_eval._reject_immutable_ledger_target(clean_target)
    except golden_eval.GoldenEvalError as exc:
        raise SemanticsFeedbackError(exc.code, str(exc)) from exc

    if not isinstance(assertions, Sequence) or isinstance(assertions, (str, bytes)) or not assertions:
        raise SemanticsFeedbackError("invalid", "assertions 必须是非空断言列表")
    norm_assertions: list[dict[str, Any]] = []
    for raw_a in assertions:
        if not isinstance(raw_a, Mapping):
            raise SemanticsFeedbackError("invalid", "assertions 每项必须是 JSON 对象")
        row = dict(raw_a)
        if "type" not in row and "kind" in row:
            row["type"] = row.pop("kind")
        row_target = str(row.get("path") or row.get("target") or "").strip() or clean_target
        try:
            checked_t = golden_eval._validate_safe_rel_target(row_target, "assertion.path")
            golden_eval._reject_immutable_ledger_target(checked_t)
        except golden_eval.GoldenEvalError as exc:
            raise SemanticsFeedbackError(exc.code, str(exc)) from exc
        row.pop("target", None)
        row["path"] = checked_t
        if "expected" in row and "contains" not in row and str(row.get("type") or "") == "file_contains":
            row["contains"] = row.pop("expected")
        norm_assertions.append(row)
    try:
        validated_a = golden_eval._validate_assertions_no_pii(norm_assertions)
        probe_case = golden_eval.eval_runner.EvalCase.from_dict(
            {"case_id": "probe-ann", "task_id": f"ann:{eid}", "assertions": validated_a, "artifacts": {}, "seed": 0}
        )
        probe_case.validate()
        canonical_assertions = [a.as_dict() for a in probe_case.assertions]
    except (golden_eval.GoldenEvalError, golden_eval.eval_runner.EvalError, ValueError, TypeError) as exc:
        code = getattr(exc, "code", "invalid")
        raise SemanticsFeedbackError(code, str(exc)) from exc

    clean_acs = sorted({str(a).strip()[:64] for a in ac_ids if str(a).strip()})[:20]

    fp = eng_dir / REVIEW_ZONES_REL_PATH
    with process_file_lock(store._fde_lock_path(eng_dir / "engagement.json")):
        zones, cas_ver = _read_zones_locked(Path(data_dir), eid, fp)
        raw_sample = next((r for r in zones["raw_zone"] if r.get("sample_id") == clean_sid), None)
        if raw_sample is None:
            raise SemanticsFeedbackError("not_found", f"raw_zone 中不存在样本：{clean_sid}")
        raw_sha = _verify_raw_sample_integrity(eid, raw_sample)

        ann: dict[str, Any] = {
            "annotation_id": _new_id("ann"),
            "sample_id": clean_sid,
            "raw_sample_sha256": raw_sha,
            "feedback_layer": str(raw_sample["feedback_layer"]),
            "zone": "annotation_zone",
            "annotator": clean_ann,
            "root_cause": clean_rc,
            "expected_behavior": clean_exp,
            "target_path": clean_target,
            "category": clean_cat,
            "ac_ids": clean_acs or ([str(raw_sample["ac_id"])] if raw_sample.get("ac_id") else []),
            "assertions": canonical_assertions,
            "annotated_at": _now_iso(),
        }
        ann["annotation_sha256"] = _canonical_sha256(_annotation_core(eid, ann))
        zones["annotation_zone"].append(ann)
        _save_zones_locked(Path(data_dir), eid, fp, zones, cas_ver)
    return {"ok": True, "zone": "annotation_zone", "annotation": ann}


def review_feedback_sample(
    data_dir: Path,
    engagement_id: str,
    annotation_id: str,
    *,
    reviewer: str,
    decision: str,
    comment: str = "",
) -> dict[str, Any]:
    """三区隔离第 3 区（review_zone）：全链校验 raw/annotation 完整性 + 统一身份四眼签认并冻结复核指纹。"""
    eid, eng_dir = _require_engagement(Path(data_dir), engagement_id)
    clean_aid = _clean_text(annotation_id, "annotation_id", required=True, max_len=64, scrub=False)
    clean_rev = _clean_text(reviewer, "reviewer", required=True, max_len=160, scrub=False)
    clean_dec = _clean_text(decision, "decision", required=True, max_len=24, scrub=False).lower()
    if clean_dec not in REVIEW_DECISIONS:
        raise SemanticsFeedbackError("invalid", f"decision 必须是 {REVIEW_DECISIONS}")
    clean_comment = _clean_text(comment, "comment", required=(clean_dec == "rejected"), max_len=600, scrub=True)

    fp = eng_dir / REVIEW_ZONES_REL_PATH
    with process_file_lock(store._fde_lock_path(eng_dir / "engagement.json")):
        zones, cas_ver = _read_zones_locked(Path(data_dir), eid, fp)
        ann = next((r for r in zones["annotation_zone"] if r.get("annotation_id") == clean_aid), None)
        if ann is None:
            raise SemanticsFeedbackError("not_found", f"annotation_zone 中不存在标注：{clean_aid}")
        raw_sample = next((r for r in zones["raw_zone"] if r.get("sample_id") == ann.get("sample_id")), None)
        if raw_sample is None:
            raise SemanticsFeedbackError("corrupt", f"关联 raw_zone 样本缺失：{ann.get('sample_id')}")
        raw_sha = _verify_raw_sample_integrity(eid, raw_sample)
        ann_sha = _verify_annotation_integrity(eid, ann, raw_sample)

        annotator = str(ann.get("annotator") or "").strip()
        if security_primitives.same_actor_identity(annotator, clean_rev):
            raise SemanticsFeedbackError(
                "sod_violation",
                f"三区四眼隔离红线：标注员（{annotator}）禁止在 review_zone 自行批准/复核本人标注",
            )
        review_rec = {
            "review_id": _new_id("revz"),
            "annotation_id": clean_aid,
            "sample_id": str(ann.get("sample_id") or ""),
            "raw_sample_sha256": raw_sha,
            "annotation_sha256": ann_sha,
            "zone": "review_zone",
            "reviewer": clean_rev,
            "decision": clean_dec,
            "comment": clean_comment,
            "promoted_golden_case_id": "",
            "reviewed_at": _now_iso(),
        }
        zones["review_zone"].append(review_rec)
        _save_zones_locked(Path(data_dir), eid, fp, zones, cas_ver)
    return {"ok": True, "zone": "review_zone", "review": review_rec}


def promote_reviewed_sample_to_golden(
    data_dir: Path,
    engagement_id: str,
    review_id: str,
    *,
    actor: str = "fde@local",
) -> dict[str, Any]:
    """仅允许 review_zone 中经独立四眼批准且全链哈希未篡改的样本回流至 golden_eval（按 annotation_id 去重）。"""
    eid, eng_dir = _require_engagement(Path(data_dir), engagement_id)
    clean_rid = _clean_text(review_id, "review_id", required=True, max_len=64, scrub=False)
    clean_actor = _clean_text(actor, "actor", required=True, max_len=160, scrub=False)

    fp = eng_dir / REVIEW_ZONES_REL_PATH
    with process_file_lock(store._fde_lock_path(eng_dir / "engagement.json")):
        zones, cas_ver = _read_zones_locked(Path(data_dir), eid, fp)
        rev = next((r for r in zones["review_zone"] if r.get("review_id") == clean_rid), None)
        if rev is None:
            raise SemanticsFeedbackError("review_required", f"未找到已复核记录：{clean_rid}（未过 review_zone 严禁回流黄金集）")
        if str(rev.get("decision") or "") != "approved":
            raise SemanticsFeedbackError("review_not_approved", f"复核记录 {clean_rid} 状态为 {rev.get('decision')}，严禁回流黄金集")
        ann = next((r for r in zones["annotation_zone"] if r.get("annotation_id") == rev.get("annotation_id")), None)
        if ann is None:
            raise SemanticsFeedbackError("corrupt", f"关联标注记录缺失：{rev.get('annotation_id')}")
        raw_sample = next((r for r in zones["raw_zone"] if r.get("sample_id") == ann.get("sample_id")), None)
        if raw_sample is None:
            raise SemanticsFeedbackError("corrupt", f"关联 raw_zone 样本缺失：{ann.get('sample_id')}")

        # 全链防篡改重验：raw_sample → annotation → review_rec
        raw_sha = _verify_raw_sample_integrity(eid, raw_sample)
        ann_sha = _verify_annotation_integrity(eid, ann, raw_sample)
        rev_raw_sha = str(rev.get("raw_sample_sha256") or "").strip().lower()
        rev_ann_sha = str(rev.get("annotation_sha256") or "").strip().lower()
        if (rev_raw_sha and rev_raw_sha != raw_sha) or (rev_ann_sha and rev_ann_sha != ann_sha):
            raise SemanticsFeedbackError(
                "integrity_error",
                f"复核记录 {clean_rid} 绑定的原始样本或标注断言摘要在批准后发生变更，拒绝晋升至黄金集",
            )

        if security_primitives.same_actor_identity(str(ann.get("annotator") or ""), str(rev.get("reviewer") or "")):
            raise SemanticsFeedbackError("sod_violation", "检测到标注员与复核人同体，拒绝回流黄金集")

        # 按 annotation_id 级去重：防止同一标注经多名复核人重复批准后向黄金集写入重复用例
        existing_prom_cid = str(rev.get("promoted_golden_case_id") or "")
        if not existing_prom_cid:
            for peer_rev in zones["review_zone"]:
                if peer_rev.get("annotation_id") == ann.get("annotation_id") and peer_rev.get("promoted_golden_case_id"):
                    existing_prom_cid = str(peer_rev["promoted_golden_case_id"])
                    break
        if existing_prom_cid:
            if not rev.get("promoted_golden_case_id"):
                rev["promoted_golden_case_id"] = existing_prom_cid
                rev["promoted_at"] = _now_iso()
                rev["promoted_by"] = clean_actor
                _save_zones_locked(Path(data_dir), eid, fp, zones, cas_ver)
            return {
                "ok": True,
                "already_promoted": True,
                "review_id": clean_rid,
                "golden_case_id": existing_prom_cid,
            }

        title = f"[飞轮:{ann.get('feedback_layer', 'feedback')}] {str(ann.get('root_cause') or '')[:90]}"
        desc = (
            f"来自三区隔离人审飞轮（raw={ann.get('sample_id')} / ann={ann.get('annotation_id')} / "
            f"rev={clean_rid}，复核人={rev.get('reviewer')}）：{ann.get('expected_behavior', '')}"
        )
        try:
            g_res = golden_eval.create_golden_case(
                Path(data_dir),
                eid,
                title=title,
                assertions=list(ann.get("assertions") or []),
                description=desc,
                source_type="human_review_flywheel",
                source_ref=f"{ann.get('sample_id')}:{ann.get('annotation_id')}",
                ac_ids=list(ann.get("ac_ids") or []),
                category=str(ann.get("category") or "golden_core"),
                actor=clean_actor,
                _allow_protected_source=True,
            )
        except golden_eval.GoldenEvalError as exc:
            raise SemanticsFeedbackError(exc.code, str(exc)) from exc

        g_case = dict(g_res.get("golden_case") or g_res.get("case") or {})
        g_case_id = str(g_case.get("case_id") or "")
        rev["promoted_golden_case_id"] = g_case_id
        rev["promoted_at"] = _now_iso()
        rev["promoted_by"] = clean_actor
        _save_zones_locked(Path(data_dir), eid, fp, zones, cas_ver)
    return {
        "ok": True,
        "already_promoted": False,
        "review_id": clean_rid,
        "golden_case_id": g_case_id,
        "golden_case": g_case,
    }


__all__ = [
    "SCHEMA_VERSION",
    "FEEDBACK_LAYERS",
    "OUTCOME_STATUSES",
    "REVIEW_DECISIONS",
    "SemanticsFeedbackError",
    "runtime_feedback_path",
    "review_zones_path",
    "build_semantic_view",
    "record_runtime_feedback",
    "list_runtime_feedback",
    "load_human_review_zones",
    "ingest_raw_feedback_sample",
    "annotate_feedback_sample",
    "review_feedback_sample",
    "promote_reviewed_sample_to_golden",
]
