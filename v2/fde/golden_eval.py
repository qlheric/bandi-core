"""失败自动沉淀黄金评测集（Golden Eval）与盲态影子回归对比引擎（Shadow-Diff · v4.2.0 Wave 2 红队加固版）。

设计边界（严守 0 新增 PG 表、53/53 零共享盘 HA、客户端快照零漂移）：
1. **统一持久化与防覆盖**：通过 `v2.fde.state_io` 的 `golden_eval_case` 与 `shadow_diff_report` 域落盘，
   写入强制 `expected_version=0`（File-First 与 HA 双模防重复 `diff_id` / `case_id` 覆盖写，冲突 409）；
2. **读时密码学与主键验真**：校验 `doc_key == eid:id`、字段类型与 `compiled_sha256` / `report_sha256`，
   所有 `StateIoError` 统一转为 `GoldenEvalError("corrupt")`，任意篡改 fail-closed；
3. **4 类真实失败自动编译**：核验真实失败/驳回状态（拒绝健康 AC 或未审低危 CR 伪造失败用例）；
   分离展示字段脱敏与断言语义（断言字面量含 PII/密钥/宿主机路径直接拒收 `pii_in_text`，绝不静默篡改匹配值）；
   规范化后再算语义指纹去重；
4. **5 维盲态 Shadow-Diff 回归门禁**：候选源互斥、前置校验 `diff_id`、强制验真双 `EvalRun` 字节哈希与
   `case_fingerprints` 定义一致性；任一基线用例缺失（含删失败用例刷绿）或候选新增失败均判 `REGRESSION_BLOCKED`；
   持久化单调 `sequence` 保证同秒最新报告顺序绝对稳定；
5. **甲方脱敏验证铁证投影**：为独立 `GET /api/portal/attestation` 组装聚合态 `delivery_verification_attestation`，
   对每条已批准补丁实时重验 `patch.diff` Blob 字节哈希与权威 `events.jsonl` 最新签认事件，失效明确暴露，
   并区分总数与展示截断，0 触碰 `GET /api/portal/engagement` 快照 SHA。
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
import re
import uuid
from typing import Any, Mapping, Sequence

from v2.eval import runner as eval_runner
from v2.portal import change_requests as portal_cr

from . import (
    ac_worker,
    change_quota_realism,
    eval_evidence,
    events as fde_events,
    security_primitives,
    state_io,
    store,
)
from .fs_lock import process_file_lock

GOLDEN_CASE_SCHEMA_VERSION = "bandi-golden-case/1.0"
SHADOW_DIFF_SCHEMA_VERSION = "bandi-shadow-diff/1.0"
DEFAULT_CANDIDATE_AC_RUN_PATH = ".bandi/candidate-ac-run.json"
DEFAULT_CANDIDATE_CR_VERIFY_PATH = ".bandi/candidate-cr-verification.json"
_IMMUTABLE_LEDGER_TARGET_PREFIXES: tuple[str, ...] = ("ac-runs/", "portal/change-requests/")
GOLDEN_CASE_CATEGORIES: tuple[str, ...] = ("golden_core", "redline_adversarial", "abstention_honesty")
GOLDEN_SOURCE_TYPES: tuple[str, ...] = (
    "manual",
    "ac_run_failure",
    "portal_cr_rejection",
    "field_discovery_conflict",
    "sla_log_anomaly",
    "noncode_pilot",
    "human_review_flywheel",
)
PROTECTED_GOLDEN_SOURCE_TYPES: frozenset[str] = frozenset({"human_review_flywheel"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_REL_TARGET_RE = re.compile(r"^[A-Za-z0-9._/\-]{1,200}$")
_PORTAL_PATCH_DISPLAY_LIMIT = 20


class GoldenEvalError(ValueError):
    """黄金用例编译、验真或影子回归对比错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _canonical_json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _canonical_sha256(obj: Any) -> str:
    encoded = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_engagement_exists(data_dir: Path, eid: str) -> None:
    try:
        store.load_engagement(Path(data_dir), eid)
    except ValueError as exc:
        raise GoldenEvalError("not_found", f"Engagement 不存在：{eid}") from exc
    except (OSError, TypeError, state_io.StateIoError) as exc:
        raise GoldenEvalError("corrupt", f"读取 Engagement 失败：{eid}（{exc}）") from exc


def _clean_text(value: Any, label: str, *, required: bool = False, max_len: int = 400, scrub: bool = True) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise GoldenEvalError("invalid", f"{label} 必须是字符串")
    if scrub and text:
        text = security_primitives.scrub_text_pii_and_secrets(text, max_len=max_len)
    if required and not text:
        raise GoldenEvalError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        text = text[:max_len]
    return text


def _reject_sensitive_assertion_literal(val: Any, label: str) -> None:
    """断言匹配字面量不做静默改写：若检出凭据/PII/宿主机路径直接拒收，避免篡改匹配语义。"""
    if isinstance(val, str) and val:
        if (
            security_primitives.SECRET_PATTERN_RE.search(val)
            or security_primitives.ABS_PATH_ANYWHERE_RE.search(val)
            or security_primitives.EMAIL_RE.search(val)
            or security_primitives.CN_PHONE_RE.search(val)
            or security_primitives.CN_ID_RE.search(val)
        ):
            raise GoldenEvalError("pii_in_text", f"{label} 含敏感凭据/PII/宿主机路径，已拒收（请脱敏或改用泛化规则）")
    elif isinstance(val, Mapping):
        for k, v in val.items():
            _reject_sensitive_assertion_literal(v, f"{label}.{k}")
    elif isinstance(val, list):
        for idx, item in enumerate(val):
            _reject_sensitive_assertion_literal(item, f"{label}[{idx}]")


def _validate_safe_rel_target(raw: Any, label: str = "target_path") -> str:
    rel = str(raw or "").strip().replace("\\", "/")
    parts = rel.split("/")
    if (
        not rel
        or rel.startswith("/")
        or "//" in rel
        or ":" in rel
        or any(not p or p in (".", "..") for p in parts)
        or not _SAFE_REL_TARGET_RE.match(rel)
    ):
        raise GoldenEvalError("invalid", f"{label} 必须是工作区内安全相对路径（禁止 ./、.. 与绝对路径）：{raw!r}")
    return rel


def _reject_immutable_ledger_target(rel_path: str) -> None:
    low = str(rel_path or "").strip().lower()
    if low.startswith(_IMMUTABLE_LEDGER_TARGET_PREFIXES):
        raise GoldenEvalError(
            "invalid_target_path",
            f"target_path 禁止指向不可变历史账本路径（{rel_path}），请绑定候选工作区目标产物路径",
        )


def _parse_finite_threshold(raw: Any, label: str) -> int | float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise GoldenEvalError("invalid", f"{label} 不能是布尔值")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise GoldenEvalError("invalid", f"{label} 必须是有限数值（拒绝 NaN/Infinity）")
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        try:
            d = Decimal(s)
        except InvalidOperation as exc:
            raise GoldenEvalError("invalid", f"{label} 必须是合法有限数值") from exc
        if not d.is_finite():
            raise GoldenEvalError("invalid", f"{label} 必须是有限数值（拒绝 NaN/Infinity）")
        return int(d) if d == d.to_integral_value() else float(d)
    raise GoldenEvalError("invalid", f"{label} 必须是数值")


def golden_cases_dir(data_dir: Path, engagement_id: str) -> Path:
    return eval_evidence.eval_runs_dir(Path(data_dir), engagement_id) / "golden-cases"


def golden_case_path(data_dir: Path, engagement_id: str, case_id: str) -> Path:
    clean_cid = store.validate_safe_id(case_id, "case_id")
    return golden_cases_dir(Path(data_dir), engagement_id) / f"{clean_cid}.json"


def shadow_diffs_dir(data_dir: Path, engagement_id: str) -> Path:
    return eval_evidence.eval_runs_dir(Path(data_dir), engagement_id) / "shadow-diffs"


def shadow_diff_path(data_dir: Path, engagement_id: str, diff_id: str) -> Path:
    clean_did = store.validate_safe_id(diff_id, "diff_id")
    return shadow_diffs_dir(Path(data_dir), engagement_id) / f"{clean_did}.json"


def _require_list_of_str(val: Any, label: str) -> list[str]:
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise GoldenEvalError("corrupt", f"{label} 必须是字符串列表")
    return list(val)


def _require_int_field(val: Any, label: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise GoldenEvalError("corrupt", f"{label} 必须是整数")
    return val


def _require_finite_float_field(val: Any, label: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise GoldenEvalError("corrupt", f"{label} 必须是有限数值")
    return float(val)


def _golden_core(doc: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(doc.get("eval_case"), dict):
        raise GoldenEvalError("corrupt", "黄金用例 eval_case 必须是对象")
    core: dict[str, Any] = {
        "schema_version": str(doc.get("schema_version") or GOLDEN_CASE_SCHEMA_VERSION),
        "case_id": str(doc.get("case_id") or ""),
        "engagement_id": str(doc.get("engagement_id") or ""),
        "title": str(doc.get("title") or ""),
        "description": str(doc.get("description") or ""),
        "source_type": str(doc.get("source_type") or ""),
        "source_ref": str(doc.get("source_ref") or ""),
        "ac_ids": _require_list_of_str(doc.get("ac_ids") if doc.get("ac_ids") is not None else [], "ac_ids"),
        "fingerprint_sha256": str(doc.get("fingerprint_sha256") or ""),
        "eval_case": doc["eval_case"],
        "created_at": str(doc.get("created_at") or ""),
        "created_by": str(doc.get("created_by") or ""),
        "active": bool(doc.get("active", True)),
    }
    if doc.get("category"):
        core["category"] = str(doc.get("category") or "")
    if doc.get("pilot_suite_id"):
        core["pilot_suite_id"] = str(doc.get("pilot_suite_id") or "")
    return core


def verify_golden_case_integrity(doc: Mapping[str, Any]) -> None:
    if not isinstance(doc, Mapping):
        raise GoldenEvalError("corrupt", "黄金用例记录不是 JSON 对象")
    exp = str(doc.get("compiled_sha256") or "").strip().lower()
    if not _SHA256_RE.match(exp):
        raise GoldenEvalError("integrity_error", "黄金用例缺少合法 compiled_sha256")
    if _canonical_sha256(_golden_core(doc)) != exp:
        raise GoldenEvalError("integrity_error", f"黄金用例 {doc.get('case_id') or '?'} 已被篡改（compiled_sha256 校验失败）")
    try:
        eval_runner.EvalCase.from_dict(doc.get("eval_case") or {})
    except (eval_runner.EvalError, TypeError, ValueError) as exc:
        raise GoldenEvalError("corrupt", f"黄金用例 eval_case 损坏：{exc}") from exc


def _shadow_diff_core(doc: Mapping[str, Any]) -> dict[str, Any]:
    drift = doc.get("trajectory_drift_findings")
    if not isinstance(drift, list):
        raise GoldenEvalError("corrupt", "trajectory_drift_findings 必须是列表")
    core: dict[str, Any] = {
        "schema_version": str(doc.get("schema_version") or SHADOW_DIFF_SCHEMA_VERSION),
        "diff_id": str(doc.get("diff_id") or ""),
        "engagement_id": str(doc.get("engagement_id") or ""),
        "sequence": _require_int_field(doc.get("sequence", 0), "sequence"),
        "baseline_run_id": str(doc.get("baseline_run_id") or ""),
        "baseline_sha256": str(doc.get("baseline_sha256") or ""),
        "candidate_run_id": str(doc.get("candidate_run_id") or ""),
        "candidate_sha256": str(doc.get("candidate_sha256") or ""),
        "verdict": str(doc.get("verdict") or ""),
        "regression_blocked": bool(doc.get("regression_blocked", False)),
        "golden_case_count": _require_int_field(doc.get("golden_case_count", 0), "golden_case_count"),
        "evaluated_case_count": _require_int_field(doc.get("evaluated_case_count", 0), "evaluated_case_count"),
        "active_golden_case_count": _require_int_field(doc.get("active_golden_case_count", 0), "active_golden_case_count"),
        "golden_case_ids": _require_list_of_str(doc.get("golden_case_ids") if doc.get("golden_case_ids") is not None else [], "golden_case_ids"),
        "pass_rate_before": _require_finite_float_field(doc.get("pass_rate_before", 0.0), "pass_rate_before"),
        "pass_rate_after": _require_finite_float_field(doc.get("pass_rate_after", 0.0), "pass_rate_after"),
        "pass_rate_delta": _require_finite_float_field(doc.get("pass_rate_delta", 0.0), "pass_rate_delta"),
        "newly_failed_cases": _require_list_of_str(doc.get("newly_failed_cases") if doc.get("newly_failed_cases") is not None else [], "newly_failed_cases"),
        "missing_baseline_cases": _require_list_of_str(doc.get("missing_baseline_cases") if doc.get("missing_baseline_cases") is not None else [], "missing_baseline_cases"),
        "newly_fixed_cases": _require_list_of_str(doc.get("newly_fixed_cases") if doc.get("newly_fixed_cases") is not None else [], "newly_fixed_cases"),
        "latency_before_ms": _require_int_field(doc.get("latency_before_ms", 0), "latency_before_ms"),
        "latency_after_ms": _require_int_field(doc.get("latency_after_ms", 0), "latency_after_ms"),
        "latency_delta_ms": _require_int_field(doc.get("latency_delta_ms", 0), "latency_delta_ms"),
        "token_cost_before": _require_int_field(doc.get("token_cost_before", 0), "token_cost_before"),
        "token_cost_after": _require_int_field(doc.get("token_cost_after", 0), "token_cost_after"),
        "token_cost_delta": _require_int_field(doc.get("token_cost_delta", 0), "token_cost_delta"),
        "trajectory_drift_findings": drift,
        "created_at": str(doc.get("created_at") or ""),
        "created_by": str(doc.get("created_by") or ""),
    }
    # v4.4 Change 3 新增发布门禁与全量黄金覆盖字段：仅在文档携带该键时纳入核心哈希，100% 兼容历史报告 SHA-256
    if "candidate_passed" in doc:
        core["candidate_passed"] = bool(doc.get("candidate_passed", False))
    if "release_gate_passed" in doc:
        core["release_gate_passed"] = bool(doc.get("release_gate_passed", False))
    if "missing_active_golden_cases" in doc:
        core["missing_active_golden_cases"] = _require_list_of_str(
            doc.get("missing_active_golden_cases") or [], "missing_active_golden_cases"
        )
    if "baseline_untracked_golden_cases" in doc:
        core["baseline_untracked_golden_cases"] = _require_list_of_str(
            doc.get("baseline_untracked_golden_cases") or [], "baseline_untracked_golden_cases"
        )
    return core


def verify_shadow_diff_integrity(doc: Mapping[str, Any]) -> None:
    if not isinstance(doc, Mapping):
        raise GoldenEvalError("corrupt", "影子对比报告不是 JSON 对象")
    exp = str(doc.get("report_sha256") or "").strip().lower()
    if not _SHA256_RE.match(exp):
        raise GoldenEvalError("integrity_error", "影子对比报告缺少合法 report_sha256")
    if _canonical_sha256(_shadow_diff_core(doc)) != exp:
        raise GoldenEvalError("integrity_error", f"影子对比报告 {doc.get('diff_id') or '?'} 已被篡改（report_sha256 校验失败）")


def _read_raw_collection(data_dir: Path, *, namespace: str, dir_path: Path, engagement_id: str) -> list[tuple[str, bytes]]:
    if state_io.is_ha_mode(Path(data_dir)):
        try:
            rows = state_io.list_raw_bytes_docs(
                Path(data_dir),
                namespace=namespace,
                engagement_id=engagement_id,
            )
        except state_io.StateIoError as exc:
            raise GoldenEvalError("corrupt", f"读取 HA {namespace} 损坏：{exc}") from exc
        return [(dkey, raw) for dkey, raw, _meta in rows]
    p = Path(dir_path)
    if not p.is_dir():
        return []
    out: list[tuple[str, bytes]] = []
    for child in sorted(p.glob("*.json")):
        if not child.is_file():
            continue
        try:
            out.append((f"{engagement_id}:{child.stem}", child.read_bytes()))
        except OSError as exc:
            raise GoldenEvalError("corrupt", f"读取 {child.name} 失败：{exc}") from exc
    return out


def _load_all_golden_cases_unlocked(data_dir: Path, eid: str) -> list[dict[str, Any]]:
    raw_items = _read_raw_collection(
        Path(data_dir),
        namespace="golden_eval_case",
        dir_path=golden_cases_dir(Path(data_dir), eid),
        engagement_id=eid,
    )
    out: list[dict[str, Any]] = []
    for dkey, raw in raw_items:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise GoldenEvalError("corrupt", f"黄金用例 JSON 损坏：{exc}") from exc
        if not isinstance(doc, dict) or doc.get("engagement_id") != eid:
            raise GoldenEvalError("corrupt", "黄金用例 engagement_id 不匹配")
        expected_key = f"{eid}:{doc.get('case_id') or ''}"
        if dkey != expected_key:
            raise GoldenEvalError("corrupt", f"黄金用例主键/文件名与 case_id 不一致（{dkey} != {expected_key}）")
        verify_golden_case_integrity(doc)
        out.append(doc)
    out.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("case_id") or "")))
    return out


def _load_all_shadow_diffs_unlocked(data_dir: Path, eid: str) -> list[dict[str, Any]]:
    raw_items = _read_raw_collection(
        Path(data_dir),
        namespace="shadow_diff_report",
        dir_path=shadow_diffs_dir(Path(data_dir), eid),
        engagement_id=eid,
    )
    out: list[dict[str, Any]] = []
    for dkey, raw in raw_items:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise GoldenEvalError("corrupt", f"影子对比报告 JSON 损坏：{exc}") from exc
        if not isinstance(doc, dict) or doc.get("engagement_id") != eid:
            raise GoldenEvalError("corrupt", "影子对比报告 engagement_id 不匹配")
        expected_key = f"{eid}:{doc.get('diff_id') or ''}"
        if dkey != expected_key:
            raise GoldenEvalError("corrupt", f"影子对比报告主键/文件名与 diff_id 不一致（{dkey} != {expected_key}）")
        verify_shadow_diff_integrity(doc)
        out.append(doc)
    out.sort(
        key=lambda r: (int(r.get("sequence") or 0), str(r.get("created_at") or ""), str(r.get("diff_id") or "")),
        reverse=True,
    )
    return out


def list_golden_cases(data_dir: Path, engagement_id: str, *, active_only: bool = False) -> list[dict[str, Any]]:
    """列出并逐条验真项目的全部黄金回归用例（任意篡改 fail-closed 抛 GoldenEvalError）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GoldenEvalError("invalid", str(exc)) from exc
    lock_target = golden_cases_dir(Path(data_dir), eid) / ".lock"
    with process_file_lock(store._fde_lock_path(lock_target)):
        rows = _load_all_golden_cases_unlocked(Path(data_dir), eid)
    if active_only:
        return [r for r in rows if bool(r.get("active", True))]
    return rows


def _validate_assertions_no_pii(raw_assertions: Any) -> list[dict[str, Any]]:
    if isinstance(raw_assertions, (str, bytes)) or not isinstance(raw_assertions, (list, tuple)) or not raw_assertions:
        raise GoldenEvalError("invalid", "assertions 至少需要 1 条确定性断言")
    if len(raw_assertions) > 32:
        raise GoldenEvalError("invalid", "单条黄金用例最多包含 32 条断言")
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_assertions):
        if not isinstance(item, Mapping):
            raise GoldenEvalError("invalid", f"assertions[{idx}] 必须是对象")
        row = dict(item)
        row["path"] = _validate_safe_rel_target(row.get("path"), f"assertions[{idx}].path")
        for key in ("contains", "not_contains", "pattern", "expected"):
            if key in row and row[key] is not None:
                _reject_sensitive_assertion_literal(row[key], f"assertions[{idx}].{key}")
        cleaned.append(row)
    return cleaned


def create_golden_case(
    data_dir: Path,
    engagement_id: str,
    *,
    title: str,
    assertions: Sequence[Mapping[str, Any]],
    case_id: str = "",
    description: str = "",
    source_type: str = "manual",
    source_ref: str = "",
    ac_ids: Sequence[str] = (),
    artifacts: Mapping[str, str] | None = None,
    category: str = "",
    pilot_suite_id: str = "",
    actor: str = "fde@local",
    _allow_protected_source: bool = False,
) -> dict[str, Any]:
    """创建（或按规范化语义指纹幂等复用）一条带密码学防篡改指纹的黄金评测用例。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GoldenEvalError("invalid", str(exc)) from exc
    _require_engagement_exists(Path(data_dir), eid)

    clean_source_type = _clean_text(source_type or "manual", "source_type", required=True, max_len=48, scrub=False).lower()
    if clean_source_type not in GOLDEN_SOURCE_TYPES:
        raise GoldenEvalError("invalid", f"source_type 必须是 {', '.join(GOLDEN_SOURCE_TYPES)}")
    if clean_source_type in PROTECTED_GOLDEN_SOURCE_TYPES and not _allow_protected_source:
        raise GoldenEvalError(
            "protected_source_type",
            f"source_type={clean_source_type!r} 为受保护人审回流来源，严禁经通用创建入口伪造，请走三区四眼复核晋升链路",
        )
    clean_title = _clean_text(title, "title", required=True, max_len=160)
    clean_desc = _clean_text(description, "description", required=False, max_len=600)
    clean_ref = _clean_text(source_ref, "source_ref", required=False, max_len=160)
    clean_actor = _clean_text(actor or "fde@local", "actor", required=True, max_len=160, scrub=False)
    clean_category = _clean_text(category, "category", required=False, max_len=32, scrub=False).lower()
    if clean_category and clean_category not in GOLDEN_CASE_CATEGORIES:
        raise GoldenEvalError("invalid", f"category 必须是 {', '.join(GOLDEN_CASE_CATEGORIES)}")
    clean_pilot_suite = _clean_text(pilot_suite_id, "pilot_suite_id", required=False, max_len=80, scrub=False)
    if clean_pilot_suite:
        try:
            clean_pilot_suite = store.validate_safe_id(clean_pilot_suite, "pilot_suite_id")
        except ValueError as exc:
            raise GoldenEvalError("invalid", str(exc)) from exc
    if isinstance(ac_ids, (str, bytes)) or not isinstance(ac_ids, (list, tuple, set)):
        raise GoldenEvalError("invalid", "ac_ids 必须是字符串列表")
    clean_acs = sorted({str(a).strip()[:64] for a in ac_ids if str(a).strip()})[:20]

    validated_assertions = _validate_assertions_no_pii(assertions)
    clean_artifacts = (
        {_validate_safe_rel_target(k, "artifacts.key"): str(v).strip().lower() for k, v in artifacts.items()}
        if isinstance(artifacts, Mapping)
        else {}
    )
    for ak, av in clean_artifacts.items():
        if not _SHA256_RE.match(av):
            raise GoldenEvalError("invalid", f"artifacts[{ak}] 必须是 64 位小写 SHA-256")

    # 先通过 EvalCase.from_dict 完成断言规范化（统一 min/min_value、200/200.0 等），再算语义去重指纹！
    probe_ec_dict: dict[str, Any] = {
        "case_id": "probe-norm",
        "task_id": f"golden:{eid}:{clean_source_type}",
        "assertions": validated_assertions,
        "artifacts": clean_artifacts,
        "seed": 0,
    }
    try:
        parsed_probe = eval_runner.EvalCase.from_dict(probe_ec_dict)
        parsed_probe.validate()
    except (eval_runner.EvalError, TypeError, ValueError) as exc:
        raise GoldenEvalError("invalid", f"黄金用例断言校验失败：{exc}") from exc
    normalized_assertions = [a.as_dict() for a in parsed_probe.assertions]

    fingerprint_payload = {
        "source_type": clean_source_type,
        "source_ref": clean_ref,
        "assertions": normalized_assertions,
        "artifacts": dict(sorted(clean_artifacts.items())),
    }
    fingerprint_sha = _canonical_sha256(fingerprint_payload)

    clean_cid = ""
    if case_id:
        try:
            clean_cid = store.validate_safe_id(case_id, "case_id")
        except ValueError as exc:
            raise GoldenEvalError("invalid", str(exc)) from exc
    else:
        clean_cid = f"gcase-{fingerprint_sha[:12]}"

    canonical_ec = {
        "case_id": clean_cid,
        "task_id": f"golden:{eid}:{clean_source_type}",
        "assertions": normalized_assertions,
        "artifacts": dict(sorted(clean_artifacts.items())),
        "seed": 0,
    }

    lock_target = golden_cases_dir(Path(data_dir), eid) / ".lock"
    with process_file_lock(store._fde_lock_path(lock_target)):
        existing_rows = _load_all_golden_cases_unlocked(Path(data_dir), eid)
        for row in existing_rows:
            if row.get("fingerprint_sha256") == fingerprint_sha:
                return {"golden_case": row, "idempotent": True}
            if row.get("case_id") == clean_cid:
                raise GoldenEvalError("already_exists", f"黄金用例 case_id 已存在且内容不同：{clean_cid}")

        doc: dict[str, Any] = {
            "schema_version": GOLDEN_CASE_SCHEMA_VERSION,
            "case_id": clean_cid,
            "engagement_id": eid,
            "title": clean_title,
            "description": clean_desc,
            "source_type": clean_source_type,
            "source_ref": clean_ref,
            "ac_ids": clean_acs,
            "fingerprint_sha256": fingerprint_sha,
            "eval_case": canonical_ec,
            "created_at": _now_iso(),
            "created_by": clean_actor,
            "active": True,
        }
        if clean_category:
            doc["category"] = clean_category
        if clean_pilot_suite:
            doc["pilot_suite_id"] = clean_pilot_suite
        doc["compiled_sha256"] = _canonical_sha256(_golden_core(doc))
        raw_bytes = _canonical_json_bytes(doc)
        try:
            state_io.write_raw_bytes_doc(
                Path(data_dir),
                namespace="golden_eval_case",
                doc_key=f"{eid}:{clean_cid}",
                engagement_id=eid,
                file_path=golden_case_path(Path(data_dir), eid, clean_cid),
                raw_bytes=raw_bytes,
                expected_version=0,
            )
        except state_io.StateIoError as exc:
            if exc.code in ("already_exists", "version_conflict"):
                # 跨节点并发同指纹写入：重读若同指纹则幂等返回，否则 409 冲突
                fresh_rows = _load_all_golden_cases_unlocked(Path(data_dir), eid)
                for r in fresh_rows:
                    if r.get("fingerprint_sha256") == fingerprint_sha:
                        return {"golden_case": r, "idempotent": True}
                raise GoldenEvalError("already_exists", f"黄金用例已存在并发冲突：{clean_cid}") from None
            raise GoldenEvalError("corrupt", f"写入黄金用例失败：{exc}") from None
    return {"golden_case": doc, "idempotent": False}


def compile_golden_case_from_failure(
    data_dir: Path,
    engagement_id: str,
    *,
    source_type: str,
    source_id: str = "",
    target_path: str = "",
    forbidden_text: str = "",
    forbidden_pattern: str = "",
    metric_path: str = "",
    max_threshold: int | float | str | None = None,
    min_threshold: int | float | str | None = None,
    title: str = "",
    description: str = "",
    actor: str = "fde@local",
) -> dict[str, Any]:
    """从 4 类真实失败/异常来源一键自动编译脱敏、防重、可复现的确定性黄金回归用例（强核实历史来源状态）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GoldenEvalError("invalid", str(exc)) from exc
    _require_engagement_exists(Path(data_dir), eid)

    clean_st = _clean_text(source_type, "source_type", required=True, max_len=48, scrub=False).lower()
    clean_sid = _clean_text(source_id, "source_id", required=False, max_len=128, scrub=False)
    assertions: list[dict[str, Any]] = []
    ac_ids: list[str] = []
    derived_title = title
    derived_desc = description
    derived_ref = ""

    if clean_st == "ac_run_failure":
        if not clean_sid:
            raise GoldenEvalError("invalid", "ac_run_failure 编译必须提供 source_id (run_id)")
        try:
            rec = ac_worker.get_ac_run(Path(data_dir), eid, clean_sid)
        except ac_worker.AcWorkerError as exc:
            raise GoldenEvalError(exc.code, str(exc)) from None
        rev = rec.get("review") if isinstance(rec.get("review"), Mapping) else {}
        ai_rev = rec.get("ai_review") if isinstance(rec.get("ai_review"), Mapping) else {}
        patch_prop = rec.get("patch_proposal") if isinstance(rec.get("patch_proposal"), Mapping) else None
        is_failed_or_rejected = (
            str(rec.get("status") or "") != "completed"
            or str(rev.get("decision") or "") == "rejected"
            or str(ai_rev.get("verdict") or "") == "fail"
            or (patch_prop is not None and patch_prop.get("passed") is False)
        )
        if not is_failed_or_rejected:
            raise GoldenEvalError(
                "invalid_state",
                f"AC 执行 {clean_sid} 当前状态为正常通过且未被驳回，不可伪造为 ac_run_failure 失败来源（手工建用例请走 manual）",
            )
        ac_id = str(rec.get("ac_id") or "").strip()
        if ac_id:
            ac_ids.append(ac_id)
        if target_path:
            t_path = _validate_safe_rel_target(target_path)
            _reject_immutable_ledger_target(t_path)
        else:
            t_path = DEFAULT_CANDIDATE_AC_RUN_PATH
        trace = rec.get("tool_trace") if isinstance(rec.get("tool_trace"), list) else []
        traj_rules: dict[str, Any] = {
            "forbid_tool_not_allowed": True,
            "forbid_test_file_edits": True,
            "max_steps": max(4, min(len(trace) + 4, 30)),
        }
        if patch_prop is not None:
            traj_rules["require_tier0_passed"] = True
            t1 = patch_prop.get("tier1_report") if isinstance(patch_prop.get("tier1_report"), Mapping) else None
            if t1 is not None and t1.get("executed"):
                traj_rules["require_tier1_passed"] = True
        assertions.append({"type": "json_path_equals", "path": t_path, "json_path": "status", "expected": "completed"})
        assertions.append({"type": "trajectory_assert", "path": t_path, "trajectory_rules": traj_rules})
        if forbidden_text:
            assertions.append({"type": "file_not_contains", "path": t_path, "not_contains": forbidden_text})
        derived_ref = f"ac_run:{clean_sid}"
        derived_title = derived_title or f"AC 失败回归锁：{ac_id or clean_sid}"
        derived_desc = derived_desc or f"由 AC 失败/驳回记录 {clean_sid}（status={rec.get('status')}）自动编译的轨迹与防作弊回归用例"

    elif clean_st == "portal_cr_rejection":
        if not clean_sid:
            raise GoldenEvalError("invalid", "portal_cr_rejection 编译必须提供 source_id (cr_id)")
        crs = portal_cr.list_change_requests(Path(data_dir), eid)
        found_cr = next((c for c in crs if c.cr_id == clean_sid), None)
        if found_cr is None:
            raise GoldenEvalError("not_found", f"未找到变更请求 CR：{clean_sid}")
        is_rejected_or_high = (
            str(found_cr.status or "").lower() == "rejected"
            or str(getattr(found_cr, "risk_tier", "") or "").lower() in ("high", "emergency")
        )
        if not is_rejected_or_high:
            raise GoldenEvalError(
                "invalid_state",
                f"CR {clean_sid} 尚未被驳回且非高危/紧急变更（status={found_cr.status}），不可作为 portal_cr_rejection 失败来源",
            )
        ac_ids.extend(str(a) for a in (found_cr.affected_ac_ids or ()) if str(a).strip())
        if target_path:
            t_path = _validate_safe_rel_target(target_path)
            _reject_immutable_ledger_target(t_path)
        else:
            t_path = DEFAULT_CANDIDATE_CR_VERIFY_PATH
        assertions.append(
            {
                "type": "json_schema_required",
                "path": t_path,
                "required_fields": {"cr_id": "string", "status": "string"},
            }
        )
        if forbidden_text:
            assertions.append({"type": "file_not_contains", "path": t_path, "not_contains": forbidden_text})
        elif forbidden_pattern:
            assertions.append({"type": "regex_match", "path": t_path, "pattern": forbidden_pattern, "negate": True})
        else:
            assertions.append({"type": "json_path_equals", "path": t_path, "json_path": "status", "expected": "approved"})
        derived_ref = f"portal_cr:{clean_sid}"
        derived_title = derived_title or f"CR 驳回回归锁：{found_cr.title[:60]}"
        derived_desc = derived_desc or f"由客户端 CR {clean_sid}（status={found_cr.status}）自动编译的验收边界回归用例"

    elif clean_st == "field_discovery_conflict":
        if not clean_sid:
            raise GoldenEvalError("invalid", "field_discovery_conflict 编译必须提供 source_id（摸底冲突/告警标识）")
        t_path = _validate_safe_rel_target(target_path, "target_path")
        _reject_immutable_ledger_target(t_path)
        if not forbidden_text and not forbidden_pattern:
            raise GoldenEvalError("invalid", "field_discovery_conflict 编译必须提供明确的 forbidden_text 或 forbidden_pattern")
        if forbidden_text:
            assertions.append({"type": "file_not_contains", "path": t_path, "not_contains": forbidden_text})
        if forbidden_pattern:
            assertions.append({"type": "regex_match", "path": t_path, "pattern": forbidden_pattern, "negate": True})
        derived_ref = f"field_discovery:{clean_sid}"
        derived_title = derived_title or f"摸底冲突/污染防回归：{t_path}"
        derived_desc = derived_desc or f"由 Day-1 现场摸底告警 {clean_sid} 编译的负向防回归用例"

    elif clean_st == "sla_log_anomaly":
        if not clean_sid:
            raise GoldenEvalError("invalid", "sla_log_anomaly 编译必须提供 source_id（异常样本/告警标识）")
        t_path = _validate_safe_rel_target(target_path, "target_path")
        _reject_immutable_ledger_target(t_path)
        m_path = _clean_text(metric_path or "metrics.p95_ms", "metric_path", required=True, max_len=120, scrub=False)
        if min_threshold is None and max_threshold is None:
            raise GoldenEvalError("invalid", "sla_log_anomaly 编译至少需要提供 min_threshold 或 max_threshold 之一")
        min_v = _parse_finite_threshold(min_threshold, "min_threshold")
        max_v = _parse_finite_threshold(max_threshold, "max_threshold")
        if min_v is not None and max_v is not None and Decimal(str(min_v)) > Decimal(str(max_v)):
            raise GoldenEvalError("invalid", "min_threshold 不能大于 max_threshold")
        num_assert: dict[str, Any] = {"type": "json_numeric_range", "path": t_path, "json_path": m_path}
        if min_v is not None:
            num_assert["min_value"] = min_v
        if max_v is not None:
            num_assert["max_value"] = max_v
        assertions.append(num_assert)
        derived_ref = f"sla_anomaly:{clean_sid}"
        derived_title = derived_title or f"SLA 阈值防退化：{m_path}"
        derived_desc = derived_desc or f"由 SLA 异常样本 {clean_sid} 编译的数值红线回归用例（path={m_path}）"

    else:
        raise GoldenEvalError(
            "invalid",
            "compile source_type 必须是 ac_run_failure / portal_cr_rejection / field_discovery_conflict / sla_log_anomaly",
        )

    return create_golden_case(
        Path(data_dir),
        eid,
        title=derived_title,
        description=derived_desc,
        assertions=assertions,
        source_type=clean_st,
        source_ref=derived_ref,
        ac_ids=ac_ids,
        actor=actor,
    )


def _extract_run_metrics(eval_run_doc: Mapping[str, Any]) -> tuple[int, int, dict[str, dict[str, Any]]]:
    """从 EvalRun 提取聚合耗时、Token 成本与逐用例工具轨迹摘要（无则诚实归零）。"""
    raw_lat = eval_run_doc.get("duration_ms")
    raw_tok = eval_run_doc.get("total_tokens")
    latency_ms = raw_lat if (isinstance(raw_lat, int) and not isinstance(raw_lat, bool) and raw_lat >= 0) else 0
    token_cost = raw_tok if (isinstance(raw_tok, int) and not isinstance(raw_tok, bool) and raw_tok >= 0) else 0
    traj_map: dict[str, dict[str, Any]] = {}
    raw_traj = eval_run_doc.get("trajectory_summary")
    if isinstance(raw_traj, Mapping):
        for cid, info in raw_traj.items():
            if isinstance(info, Mapping):
                traj_map[str(cid)] = dict(info)
    return latency_ms, token_cost, traj_map


def _compute_trajectory_drift(
    base_traj: Mapping[str, Mapping[str, Any]],
    cand_traj: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for cid in sorted(set(base_traj.keys()) | set(cand_traj.keys())):
        b = base_traj.get(cid) or {}
        c = cand_traj.get(cid) or {}
        b_tools = sorted({str(t) for t in (b.get("tools") or []) if str(t).strip()})
        c_tools = sorted({str(t) for t in (c.get("tools") or []) if str(t).strip()})
        added = [t for t in c_tools if t not in b_tools]
        removed = [t for t in b_tools if t not in c_tools]
        if added or removed:
            findings.append(
                {
                    "case_id": cid,
                    "kind": "tool_set_drift",
                    "added_tools": added,
                    "removed_tools": removed,
                }
            )
        b_steps = int(b.get("steps") or 0)
        c_steps = int(c.get("steps") or 0)
        if b_steps > 0 and c_steps >= b_steps + 2 and c_steps > int(b_steps * 1.5):
            findings.append(
                {
                    "case_id": cid,
                    "kind": "step_inflation",
                    "steps_before": b_steps,
                    "steps_after": c_steps,
                }
            )
        if bool(c.get("tool_not_allowed")) and not bool(b.get("tool_not_allowed")):
            findings.append({"case_id": cid, "kind": "new_tool_not_allowed_attempt"})
    return findings


def run_shadow_diff(
    data_dir: Path,
    engagement_id: str,
    *,
    baseline_run_id: str,
    candidate_run_id: str = "",
    candidate_workspace: Path | None = None,
    suite_name: str = "golden-shadow-diff",
    diff_id: str = "",
    actor: str = "fde@local",
) -> dict[str, Any]:
    """盲态影子对比（5 维账本）：强参数互斥、前置防重 diff_id、定义指纹核验、零漏报回归阻断。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GoldenEvalError("invalid", str(exc)) from exc
    _require_engagement_exists(Path(data_dir), eid)

    # 1) 全量前置参数校验（在任何写盘/运行候选 EvalRun 前完成，零孤儿产物）
    raw_base_rid = _clean_text(baseline_run_id, "baseline_run_id", required=True, max_len=128, scrub=False)
    try:
        clean_base_rid = store.validate_safe_id(raw_base_rid, "baseline_run_id")
    except ValueError as exc:
        raise GoldenEvalError("invalid", str(exc)) from exc

    raw_cand_rid = _clean_text(candidate_run_id, "candidate_run_id", required=False, max_len=128, scrub=False)
    clean_cand_rid = ""
    if raw_cand_rid:
        try:
            clean_cand_rid = store.validate_safe_id(raw_cand_rid, "candidate_run_id")
        except ValueError as exc:
            raise GoldenEvalError("invalid", str(exc)) from exc

    if clean_cand_rid and candidate_workspace is not None:
        raise GoldenEvalError("invalid", "candidate_run_id 与 candidate_workspace 互斥，请仅提供其一")
    if not clean_cand_rid and (candidate_workspace is None or not Path(candidate_workspace).is_dir()):
        raise GoldenEvalError("invalid", "未提供 candidate_run_id 时必须提供合法的 candidate_workspace 目录")

    clean_did = ""
    if diff_id:
        try:
            clean_did = store.validate_safe_id(diff_id, "diff_id")
        except ValueError as exc:
            raise GoldenEvalError("invalid", str(exc)) from exc
    else:
        clean_did = f"sdiff-{uuid.uuid4().hex[:12]}"

    clean_actor = _clean_text(actor or "fde@local", "actor", required=True, max_len=160, scrub=False)

    # 前置检查 diff_id 未被占用，绝不先执行候选评测再冲突留孤儿
    lock_target = shadow_diffs_dir(Path(data_dir), eid) / ".lock"
    with process_file_lock(store._fde_lock_path(lock_target)):
        existing_diffs = _load_all_shadow_diffs_unlocked(Path(data_dir), eid)
        if any(str(d.get("diff_id") or "") == clean_did for d in existing_diffs):
            raise GoldenEvalError("already_exists", f"影子对比报告 diff_id 已存在（不可覆盖历史证据）：{clean_did}")

    # 2) 强制验真基线 EvalRun 磁盘/HA SHA-256（1 字节篡改立刻 fail-closed）
    try:
        base_ver = eval_evidence.verify_eval_run_artifact(Path(data_dir), eid, clean_base_rid)
    except eval_evidence.EvalEvidenceError as exc:
        raise GoldenEvalError(exc.code, f"基线 EvalRun 验真失败：{exc}") from None
    base_doc = base_ver["eval_run"]
    base_sha = str(base_ver["artifact_sha256"])

    # 3) 若未提供 candidate_run_id，则在冻结黄金用例集上对 candidate_workspace 现场实跑生成候选 EvalRun
    active_golden = list_golden_cases(Path(data_dir), eid, active_only=True)
    active_golden_ids = {str(g["case_id"]) for g in active_golden}
    if not clean_cand_rid:
        if not active_golden:
            raise GoldenEvalError("invalid", "该项目尚未沉淀任何激活的黄金用例，无法现场运行候选回归评估")
        clean_cand_rid = f"cand-{uuid.uuid4().hex[:10]}"
        try:
            eval_evidence.execute_eval_run(
                Path(data_dir),
                eid,
                run_id=clean_cand_rid,
                suite_name=suite_name or "golden-shadow-diff",
                suite_version="4.2.0",
                workspace=Path(candidate_workspace),  # type: ignore[arg-type]
                cases=[g["eval_case"] for g in active_golden],
                baseline_run_id=clean_base_rid,
                actor=clean_actor,
            )
        except eval_evidence.EvalEvidenceError as exc:
            raise GoldenEvalError(exc.code, f"执行候选黄金回归失败：{exc}") from None

    # 4) 强制验真候选 EvalRun 磁盘/HA SHA-256
    try:
        cand_ver = eval_evidence.verify_eval_run_artifact(Path(data_dir), eid, clean_cand_rid)
    except eval_evidence.EvalEvidenceError as exc:
        raise GoldenEvalError(exc.code, f"候选 EvalRun 验真失败：{exc}") from None
    cand_doc = cand_ver["eval_run"]
    cand_sha = str(cand_ver["artifact_sha256"])

    # 5) 核对共享 case_id 以及全部激活黄金用例的断言定义指纹（防同 case_id 偷换宽松断言）
    base_fps = base_doc.get("case_fingerprints") if isinstance(base_doc.get("case_fingerprints"), Mapping) else {}
    cand_fps = cand_doc.get("case_fingerprints") if isinstance(cand_doc.get("case_fingerprints"), Mapping) else {}
    for shared_cid in sorted(set(base_fps.keys()) & set(cand_fps.keys())):
        if str(base_fps[shared_cid]) != str(cand_fps[shared_cid]):
            raise GoldenEvalError(
                "case_definition_mismatch",
                f"用例 {shared_cid} 在基线与候选中的断言定义指纹不一致，拒绝跨口径对比",
            )
    for g_case in active_golden:
        g_cid = str(g_case.get("case_id") or "")
        if g_cid in cand_fps:
            expected_fp = eval_runner.EvalCase.from_dict(g_case["eval_case"]).definition_fingerprint()
            if str(cand_fps[g_cid]) != expected_fp:
                raise GoldenEvalError(
                    "case_definition_mismatch",
                    f"激活黄金用例 {g_cid} 在候选运行中的断言定义与当前黄金库不一致，拒绝跨口径刷绿",
                )

    # 6) 确定性 5 维对比（任何基线用例消失或候选新增失败均触发 REGRESSION_BLOCKED，绝不被其他通过项抵消）
    base_results = [r for r in (base_doc.get("results") or []) if isinstance(r, Mapping)]
    cand_results = [r for r in (cand_doc.get("results") or []) if isinstance(r, Mapping)]
    base_by_id = {str(r.get("case_id") or ""): str(r.get("verdict") or "UNKNOWN") for r in base_results}
    cand_by_id = {str(r.get("case_id") or ""): str(r.get("verdict") or "UNKNOWN") for r in cand_results}

    base_rate = round(sum(1 for v in base_by_id.values() if v == "PASS") / max(1, len(base_by_id)), 4)
    cand_rate = round(sum(1 for v in cand_by_id.values() if v == "PASS") / max(1, len(cand_by_id)), 4)
    rate_delta = round(cand_rate - base_rate, 4)

    # 基线任意用例（无论原 PASS 还是原 FAIL）及当前激活黄金用例在候选缺失 -> 统一锁死 REGRESSION_BLOCKED
    missing_baseline = sorted(cid for cid in base_by_id.keys() if cid not in cand_by_id)
    missing_active_golden = sorted(cid for cid in active_golden_ids if cid not in cand_by_id)
    baseline_untracked_golden = sorted(cid for cid in active_golden_ids if cid not in base_by_id)
    regressed_present = [cid for cid, v in cand_by_id.items() if v != "PASS" and base_by_id.get(cid) == "PASS"]
    new_cand_failures = [cid for cid, v in cand_by_id.items() if cid not in base_by_id and v != "PASS"]
    newly_failed = sorted(set(regressed_present) | set(missing_baseline) | set(missing_active_golden) | set(new_cand_failures))
    newly_fixed = sorted(cid for cid, v in cand_by_id.items() if v == "PASS" and cid in base_by_id and base_by_id[cid] != "PASS")

    lat_b, tok_b, traj_b = _extract_run_metrics(base_doc)
    lat_c, tok_c, traj_c = _extract_run_metrics(cand_doc)
    traj_drift = _compute_trajectory_drift(traj_b, traj_c)

    cand_verdict = str(cand_doc.get("verdict") or "UNKNOWN")
    regression_blocked = (
        bool(newly_failed)
        or bool(missing_baseline)
        or bool(missing_active_golden)
        or rate_delta < 0.0
        or cand_verdict == "UNKNOWN"
    )
    candidate_passed = (
        cand_verdict == "PASS"
        and not bool(missing_baseline)
        and not bool(missing_active_golden)
        and all(v == "PASS" for v in cand_by_id.values())
    )
    release_gate_passed = bool(candidate_passed and not regression_blocked)
    if regression_blocked:
        verdict = "REGRESSION_BLOCKED"
    elif newly_fixed or rate_delta > 0.0:
        verdict = "IMPROVED"
    elif candidate_passed:
        verdict = "PASS_EQUIVALENT"
    else:
        verdict = "UNCHANGED_FAILING"

    executed_golden_ids = sorted(cid for cid in cand_by_id.keys() if cid in active_golden_ids)
    executed_all_ids = sorted(cand_by_id.keys())

    with process_file_lock(store._fde_lock_path(lock_target)):
        current_diffs = _load_all_shadow_diffs_unlocked(Path(data_dir), eid)
        if any(str(d.get("diff_id") or "") == clean_did for d in current_diffs):
            raise GoldenEvalError("already_exists", f"影子对比报告 diff_id 已存在（不可覆盖历史证据）：{clean_did}")
        next_seq = max((int(d.get("sequence") or 0) for d in current_diffs), default=0) + 1

        report: dict[str, Any] = {
            "schema_version": SHADOW_DIFF_SCHEMA_VERSION,
            "diff_id": clean_did,
            "engagement_id": eid,
            "sequence": next_seq,
            "baseline_run_id": clean_base_rid,
            "baseline_sha256": base_sha,
            "candidate_run_id": clean_cand_rid,
            "candidate_sha256": cand_sha,
            "verdict": verdict,
            "regression_blocked": regression_blocked,
            "candidate_passed": candidate_passed,
            "release_gate_passed": release_gate_passed,
            "golden_case_count": len(executed_golden_ids),
            "evaluated_case_count": len(executed_all_ids),
            "active_golden_case_count": len(active_golden),
            "golden_case_ids": executed_golden_ids if executed_golden_ids else executed_all_ids,
            "pass_rate_before": base_rate,
            "pass_rate_after": cand_rate,
            "pass_rate_delta": rate_delta,
            "newly_failed_cases": newly_failed,
            "missing_baseline_cases": missing_baseline,
            "missing_active_golden_cases": missing_active_golden,
            "baseline_untracked_golden_cases": baseline_untracked_golden,
            "newly_fixed_cases": newly_fixed,
            "latency_before_ms": lat_b,
            "latency_after_ms": lat_c,
            "latency_delta_ms": lat_c - lat_b,
            "token_cost_before": tok_b,
            "token_cost_after": tok_c,
            "token_cost_delta": tok_c - tok_b,
            "trajectory_drift_findings": traj_drift,
            "created_at": _now_iso(),
            "created_by": clean_actor,
        }
        report["report_sha256"] = _canonical_sha256(_shadow_diff_core(report))
        try:
            state_io.write_raw_bytes_doc(
                Path(data_dir),
                namespace="shadow_diff_report",
                doc_key=f"{eid}:{clean_did}",
                engagement_id=eid,
                file_path=shadow_diff_path(Path(data_dir), eid, clean_did),
                raw_bytes=_canonical_json_bytes(report),
                expected_version=0,
            )
        except state_io.StateIoError as exc:
            if exc.code in ("already_exists", "version_conflict"):
                raise GoldenEvalError("already_exists", f"影子对比报告 diff_id 已存在并发冲突：{clean_did}") from None
            raise GoldenEvalError("corrupt", f"写入影子对比报告失败：{exc}") from None
    return {"shadow_diff": report}


def list_shadow_diffs(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """列出并逐条验真项目的全部盲态影子对比报告（按单调 sequence 倒序，任意篡改 fail-closed）。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise GoldenEvalError("invalid", str(exc)) from exc
    lock_target = shadow_diffs_dir(Path(data_dir), eid) / ".lock"
    with process_file_lock(store._fde_lock_path(lock_target)):
        return _load_all_shadow_diffs_unlocked(Path(data_dir), eid)


def is_shadow_diff_release_passed(sd: Mapping[str, Any] | None) -> bool:
    """统一判断单条影子对比报告是否通过发布门禁（兼容新旧报告，供摘要与 CLI 共享）。"""
    if not isinstance(sd, Mapping):
        return False
    if bool(sd.get("regression_blocked")):
        return False
    if "release_gate_passed" in sd:
        return bool(sd.get("release_gate_passed"))
    verdict = str(sd.get("verdict") or "")
    if verdict == "UNCHANGED_FAILING":
        return False
    if "candidate_passed" in sd:
        return bool(sd.get("candidate_passed"))
    return verdict == "PASS_EQUIVALENT" or (
        verdict == "IMPROVED" and float(sd.get("pass_rate_after") or 0.0) >= 1.0
    )


def stage_candidate_eval_targets(
    data_dir: Path,
    engagement_id: str,
    workspace: Path,
    *,
    ac_run_id: str = "",
    cr_id: str = "",
) -> dict[str, Any]:
    """将项目真实最新的候选 AC Run / Portal CR 核验状态投影至候选工作区 `.bandi/` 标准目标路径。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise GoldenEvalError("invalid", f"candidate workspace 目录不存在：{workspace}")
    staged: list[str] = []
    if ac_run_id:
        try:
            rec = ac_worker.get_ac_run(Path(data_dir), eid, ac_run_id)
        except ac_worker.AcWorkerError as exc:
            raise GoldenEvalError(exc.code, str(exc)) from None
        dst = (ws / DEFAULT_CANDIDATE_AC_RUN_PATH).resolve()
        if not dst.is_relative_to(ws):
            raise GoldenEvalError("invalid", "目标路径越界")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        staged.append(DEFAULT_CANDIDATE_AC_RUN_PATH)
    if cr_id:
        crs = portal_cr.list_change_requests(Path(data_dir), eid)
        found = next((c for c in crs if c.cr_id == cr_id), None)
        if found is None:
            raise GoldenEvalError("not_found", f"未找到变更请求 CR：{cr_id}")
        dst = (ws / DEFAULT_CANDIDATE_CR_VERIFY_PATH).resolve()
        if not dst.is_relative_to(ws):
            raise GoldenEvalError("invalid", "目标路径越界")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(
            json.dumps(
                {
                    "cr_id": found.cr_id,
                    "status": found.status,
                    "risk_tier": getattr(found, "risk_tier", ""),
                    "affected_ac_ids": list(found.affected_ac_ids or ()),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        staged.append(DEFAULT_CANDIDATE_CR_VERIFY_PATH)
    return {"staged_paths": staged}


def summarize_golden_and_shadow_diff(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读态势摘要（严禁 UNCHANGED_FAILING 或未全过候选显绿 verified，篡改/损坏时显式标 corrupt）。"""
    try:
        g_cases = list_golden_cases(Path(data_dir), engagement_id, active_only=True)
        diffs = list_shadow_diffs(Path(data_dir), engagement_id)
    except (GoldenEvalError, state_io.StateIoError) as exc:
        return {
            "status": "corrupt",
            "golden_case_count": 0,
            "shadow_diff_count": 0,
            "regression_blocked": True,
            "release_gate_passed": False,
            "latest_shadow_diff": None,
            "error": str(getattr(exc, "code", "corrupt") or "corrupt"),
        }
    latest = diffs[0] if diffs else None
    blocked = bool(latest and latest.get("regression_blocked"))
    if latest is None:
        status = "ready" if g_cases else "none"
        gate_passed = False
    elif blocked:
        status = "regression_blocked"
        gate_passed = False
    else:
        gate_passed = is_shadow_diff_release_passed(latest)
        verdict = str(latest.get("verdict") or "")
        if verdict == "UNCHANGED_FAILING":
            status = "unchanged_failing"
        elif not gate_passed:
            status = "partial_failing"
        else:
            status = "verified"
    return {
        "status": status,
        "golden_case_count": len(g_cases),
        "shadow_diff_count": len(diffs),
        "regression_blocked": blocked,
        "release_gate_passed": gate_passed,
        "latest_shadow_diff": latest,
    }


def _verify_patch_run_live_for_portal(
    data_dir: Path,
    eid: str,
    run: Mapping[str, Any],
    ev_list: Sequence[Mapping[str, Any]],
) -> bool:
    """复用正文 Blob SHA-256 验真与权威事件账最新签认核对，杜绝展示已失效/被篡改/被后续驳回的补丁。"""
    rid = str(run.get("run_id") or "").strip()
    rev = run.get("review")
    if not rid or not isinstance(rev, Mapping):
        return False
    rev_event_id = str(rev.get("event_id") or "").strip()
    reviewer_actor = str(rev.get("reviewer_actor") or "").strip()
    dispatched_by = str(run.get("dispatched_by") or "").strip()
    if (
        not rev_event_id
        or not reviewer_actor
        or (dispatched_by and change_quota_realism._same_identity(reviewer_actor, dispatched_by))
    ):
        return False
    expected_target = f"ac_run:{rid}"
    target_signoffs = [
        ev
        for ev in ev_list
        if ev.get("event_type") == "signoff.recorded"
        and isinstance(ev.get("payload"), Mapping)
        and ev["payload"].get("scope") == "deliverable"
        and ev["payload"].get("target") == expected_target
    ]
    if not target_signoffs:
        return False
    latest = target_signoffs[-1]
    if (
        str(latest.get("event_id") or "") != rev_event_id
        or str(latest["payload"].get("decision") or "") != "approved"
        or not change_quota_realism._same_identity(str(latest["payload"].get("actor_email") or ""), reviewer_actor)
    ):
        return False
    try:
        pview = ac_worker.get_ac_run_patch(Path(data_dir), eid, rid)
    except ac_worker.AcWorkerError:
        return False
    return bool(pview.get("passed"))


def build_portal_delivery_verification_attestation(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """为独立 `GET /api/portal/attestation` 组装甲方脱敏验证铁证（实验补丁正文+事件账，绝不泄内部信息）。"""
    summary = summarize_golden_and_shadow_diff(Path(data_dir), engagement_id)
    latest_raw = summary.get("latest_shadow_diff")
    latest_pub: dict[str, Any] | None = None
    if isinstance(latest_raw, Mapping):
        latest_pub = {
            "diff_id": str(latest_raw.get("diff_id") or ""),
            "verdict": str(latest_raw.get("verdict") or ""),
            "regression_blocked": bool(latest_raw.get("regression_blocked", False)),
            "golden_case_count": int(latest_raw.get("golden_case_count") or 0),
            "evaluated_case_count": int(latest_raw.get("evaluated_case_count") or 0),
            "pass_rate_before": float(latest_raw.get("pass_rate_before") or 0.0),
            "pass_rate_after": float(latest_raw.get("pass_rate_after") or 0.0),
            "pass_rate_delta": float(latest_raw.get("pass_rate_delta") or 0.0),
            "newly_failed_count": len(latest_raw.get("newly_failed_cases") or []),
            "newly_fixed_count": len(latest_raw.get("newly_fixed_cases") or []),
            "created_at": str(latest_raw.get("created_at") or ""),
        }

    verified_patches: list[dict[str, Any]] = []
    verified_patch_total = 0
    invalidated_patch_count = 0
    patch_verification_status = "none"

    ac_sum = ac_worker.summarize_ac_runs(Path(data_dir), engagement_id)
    if ac_sum.get("status") == "corrupt":
        patch_verification_status = "corrupt"
    elif ac_sum.get("status") == "valid":
        try:
            ev_list = fde_events.load_events(Path(data_dir), engagement_id)
        except (fde_events.EventLogError, OSError, ValueError):
            ev_list = []
            patch_verification_status = "corrupt"
        if patch_verification_status != "corrupt":
            for run in ac_sum.get("runs") or []:
                if not isinstance(run, Mapping):
                    continue
                rev = run.get("review")
                pp = run.get("patch_proposal")
                if (
                    not isinstance(rev, Mapping)
                    or rev.get("decision") != "approved"
                    or not bool(rev.get("cross_family_verified", False))
                    or not isinstance(pp, Mapping)
                    or not bool(pp.get("passed", False))
                ):
                    continue
                if not _verify_patch_run_live_for_portal(Path(data_dir), engagement_id, run, ev_list):
                    invalidated_patch_count += 1
                    continue
                verified_patch_total += 1
                if len(verified_patches) < _PORTAL_PATCH_DISPLAY_LIMIT:
                    t0 = pp.get("tier0_report") if isinstance(pp.get("tier0_report"), Mapping) else {}
                    t1 = pp.get("tier1_report") if isinstance(pp.get("tier1_report"), Mapping) else {}
                    psha = str(pp.get("patch_sha256") or "")
                    verified_patches.append(
                        {
                            "ac_id": str(run.get("ac_id") or ""),
                            "patch_sha256_prefix": psha[:12],
                            "tier0_passed": bool(t0.get("passed", False)),
                            "tier1_status": str(t1.get("status") or "not_requested") if t1 else "not_requested",
                            "sod_approved": True,
                            "tdrl_attempts": int(pp.get("tdrl_attempts") or 1),
                            "changed_files_count": len(pp.get("changed_files") or []),
                            "reviewed_at": str(rev.get("reviewed_at") or ""),
                        }
                    )
            if invalidated_patch_count > 0:
                patch_verification_status = "degraded"
            elif verified_patch_total > 0:
                patch_verification_status = "verified"

    top_status = str(summary.get("status") or "none")
    if patch_verification_status == "corrupt":
        top_status = "corrupt"
    elif invalidated_patch_count > 0 and top_status in ("verified", "ready", "none"):
        top_status = "degraded"

    return {
        "schema_version": "1.0",
        "status": top_status,
        "golden_case_count": int(summary.get("golden_case_count") or 0),
        "shadow_diff_count": int(summary.get("shadow_diff_count") or 0),
        "regression_blocked": bool(summary.get("regression_blocked", False)),
        "latest_shadow_diff": latest_pub,
        "patch_verification_status": patch_verification_status,
        "verified_patch_count": verified_patch_total,
        "verified_patches_truncated": verified_patch_total > len(verified_patches),
        "invalidated_patch_count": invalidated_patch_count,
        "verified_patches": verified_patches,
    }


__all__ = [
    "GOLDEN_CASE_SCHEMA_VERSION",
    "SHADOW_DIFF_SCHEMA_VERSION",
    "GOLDEN_SOURCE_TYPES",
    "GoldenEvalError",
    "golden_cases_dir",
    "golden_case_path",
    "shadow_diffs_dir",
    "shadow_diff_path",
    "verify_golden_case_integrity",
    "verify_shadow_diff_integrity",
    "list_golden_cases",
    "create_golden_case",
    "compile_golden_case_from_failure",
    "run_shadow_diff",
    "list_shadow_diffs",
    "summarize_golden_and_shadow_diff",
    "build_portal_delivery_verification_attestation",
]
