"""外部只读回执纯内存契约校验与指标复算内核（v3.6.0 · 从 external_receipts.py 抽离，零副作用）。

职责：
- 集中承载 DataQualityReceipt v1.0、VendorEvalReceipt v1.0、ToolReceipt v1.0 的无状态校验、
  PII/路径脱敏、记录级数学重算与买方冻结基准策略评估；
- 所有常量与符号均由 `v2/fde/external_receipts.py` 100% 向后兼容回导。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata

from . import plugin_mount, security_primitives, store

MAX_RECEIPT_BYTES = 2 * 1024 * 1024  # 2 MiB 硬上限
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EMAIL_STRIP_RE = security_primitives.EMAIL_RE
_ABS_PATH_RE = security_primitives.ABS_PATH_ANYWHERE_RE

RECEIPT_KIND_DATA_QUALITY = "data_quality"
RECEIPT_KIND_VENDOR_EVAL = "vendor_eval"
RECEIPT_KIND_TOOL_RUN = "tool_run"
VALID_RECEIPT_KINDS = (RECEIPT_KIND_DATA_QUALITY, RECEIPT_KIND_VENDOR_EVAL, RECEIPT_KIND_TOOL_RUN)
TOOL_RECEIPT_SCHEMA = "tool_receipt/1.0"
TOOL_VERDICTS = ("PASS", "WARN", "BLOCK")

DQ_VERDICTS = ("PASS", "WARN", "BLOCK")
DQ_REQUIRED_COUNT_KEYS = (
    "green",
    "yellow",
    "red",
    "total_cells",
    "auto_fixed",
    "flagged",
    "blocked",
    "cross_column_violations",
)

VENDOR_VERDICTS = ("PASS", "CONDITIONAL", "REJECT")
VENDOR_SPLITS = ("dev", "blind")
VENDOR_BUSINESS_REDLINES = (
    "fabricated_citation",
    "obsolete_sop_adoption",
    "critical_risk_missed",
    "ungrounded_fabrication",
)
DISALLOWED_VENDOR_ADAPTERS = frozenset({"reference", "synthetic"})

DEFAULT_BUYER_GATE_POLICY: dict[str, Any] = {
    "pass_rate_min": 0.95,
    "conditional_rate_min": 0.80,
    "max_fabricated_citations": 0,
    "max_obsolete_sop_adoptions": 0,
    "max_critical_risk_missed": 0,
    "max_ungrounded_fabrications": 0,
    "max_infra_error_rate": 0.20,
    "max_p95_latency_ms": None,
}


class ExternalReceiptError(ValueError):
    """外部只读回执或冻结基准校验/落盘/验真失败。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 240) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ExternalReceiptError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise ExternalReceiptError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise ExternalReceiptError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def _require_sha256(value: Any, label: str) -> str:
    text = _clean_str(value, label, required=True, max_len=64).lower()
    if not _SHA256_RE.match(text):
        raise ExternalReceiptError("invalid", f"{label} 必须是 64 位小写十六进制 SHA-256")
    return text


def _optional_sha256(value: Any, label: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    return _require_sha256(value, label)


def _require_non_neg_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ExternalReceiptError("invalid", f"{label} 必须是非负整数")
    return value


def _require_rate(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExternalReceiptError("invalid", f"{label} 必须是 0..1 之间的数值")
    val = float(value)
    if val != val or val < 0.0 or val > 1.0:
        raise ExternalReceiptError("invalid", f"{label} 必须是 0..1 之间的数值")
    return round(val, 4)


def _safe_basename(raw_path: Any) -> str:
    """剥离宿主机绝对路径，只保留安全文件名标签（防路径泄露）。"""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    norm = text.replace("\\", "/")
    return Path(norm).name[:120]


def _sanitize_free_label(
    value: Any,
    label: str,
    *,
    required: bool = False,
    max_len: int = 120,
) -> str:
    """清洗外部回执自由文本标签：剥离任意位置宿主机绝对路径、密钥与 PII，防经摘要或合规包外泄。"""
    text = _clean_str(value, label, required=required, max_len=max_len)
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text)
    if (
        norm.startswith("/")
        or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha())
        or "\\" in norm
    ):
        text = _safe_basename(norm)
    cleaned = security_primitives.scrub_text_pii_and_secrets(text, max_len=None)
    return cleaned[:max_len]


def _optional_pos_float(value: Any, label: str) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExternalReceiptError("invalid", f"{label} 必须是正数或 null")
    val = float(value)
    if not math.isfinite(val) or val <= 0.0:
        raise ExternalReceiptError("invalid", f"{label} 必须是有限正数")
    return round(val, 2)


def _normalize_buyer_policy(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    src = dict(raw or {})
    return {
        "pass_rate_min": _require_rate(
            src.get("pass_rate_min", DEFAULT_BUYER_GATE_POLICY["pass_rate_min"]),
            "gate_policy.pass_rate_min",
        ),
        "conditional_rate_min": _require_rate(
            src.get("conditional_rate_min", DEFAULT_BUYER_GATE_POLICY["conditional_rate_min"]),
            "gate_policy.conditional_rate_min",
        ),
        "max_fabricated_citations": _require_non_neg_int(
            src.get("max_fabricated_citations", DEFAULT_BUYER_GATE_POLICY["max_fabricated_citations"]),
            "gate_policy.max_fabricated_citations",
        ),
        "max_obsolete_sop_adoptions": _require_non_neg_int(
            src.get("max_obsolete_sop_adoptions", DEFAULT_BUYER_GATE_POLICY["max_obsolete_sop_adoptions"]),
            "gate_policy.max_obsolete_sop_adoptions",
        ),
        "max_critical_risk_missed": _require_non_neg_int(
            src.get("max_critical_risk_missed", DEFAULT_BUYER_GATE_POLICY["max_critical_risk_missed"]),
            "gate_policy.max_critical_risk_missed",
        ),
        "max_ungrounded_fabrications": _require_non_neg_int(
            src.get("max_ungrounded_fabrications", DEFAULT_BUYER_GATE_POLICY["max_ungrounded_fabrications"]),
            "gate_policy.max_ungrounded_fabrications",
        ),
        "max_infra_error_rate": _require_rate(
            src.get("max_infra_error_rate", DEFAULT_BUYER_GATE_POLICY["max_infra_error_rate"]),
            "gate_policy.max_infra_error_rate",
        ),
        "max_p95_latency_ms": _optional_pos_float(
            src.get("max_p95_latency_ms", DEFAULT_BUYER_GATE_POLICY["max_p95_latency_ms"]),
            "gate_policy.max_p95_latency_ms",
        ),
    }


def _parse_bounded_raw_bytes(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        raise ExternalReceiptError("invalid", "回执原始字节不能为空")
    if len(raw_bytes) > MAX_RECEIPT_BYTES:
        raise ExternalReceiptError("too_large", f"外部回执超过上限 {MAX_RECEIPT_BYTES} 字节")
    digest = hashlib.sha256(bytes(raw_bytes)).hexdigest()
    try:
        parsed = json.loads(bytes(raw_bytes).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ExternalReceiptError("invalid", f"外部回执不是合法 UTF-8 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise ExternalReceiptError("invalid", "外部回执顶层必须是 JSON 对象")
    return digest, parsed


def _evaluate_data_quality_doc(
    engagement_id: str,
    doc: Mapping[str, Any],
    *,
    receipt_sha256: str,
    raw_bytes_len: int,
    imported_by: str,
    source_id: str = "",
    producer: str = "",
) -> dict[str, Any]:
    """纯内存校验并复算 DataQualityReceipt v1.0（供导入与读时重算复用）。"""
    actor = _clean_str(imported_by, "imported_by", required=True, max_len=120)
    clean_source_id = store.validate_safe_id(source_id, "source_id") if str(source_id or "").strip() else ""

    if str(doc.get("schema_version") or "") != "1.0":
        raise ExternalReceiptError("invalid_schema", "DataQualityReceipt.schema_version 必须为 '1.0'")
    if str(doc.get("receipt_type") or "") != "DataQualityReceipt":
        raise ExternalReceiptError("invalid_schema", "DataQualityReceipt.receipt_type 必须为 'DataQualityReceipt'")

    verdict = str(doc.get("verdict") or "").strip().upper()
    if verdict not in DQ_VERDICTS:
        raise ExternalReceiptError("invalid_schema", f"DataQualityReceipt.verdict 必须是 {DQ_VERDICTS}")

    counts_raw = doc.get("counts")
    if not isinstance(counts_raw, Mapping):
        raise ExternalReceiptError("invalid_schema", "DataQualityReceipt.counts 必须是对象")
    counts: dict[str, int] = {}
    for key in DQ_REQUIRED_COUNT_KEYS:
        if key not in counts_raw:
            raise ExternalReceiptError("invalid_schema", f"DataQualityReceipt.counts 缺少必填键 {key}")
        counts[key] = _require_non_neg_int(counts_raw[key], f"counts.{key}")

    if counts["green"] + counts["yellow"] + counts["red"] != counts["total_cells"]:
        raise ExternalReceiptError(
            "receipt_inconsistent",
            "DataQualityReceipt counts.green + yellow + red 必须等于 total_cells",
        )
    if counts["auto_fixed"] > counts["green"]:
        raise ExternalReceiptError("receipt_inconsistent", "DataQualityReceipt counts.auto_fixed 不得大于 green")
    if counts["flagged"] > counts["total_cells"]:
        raise ExternalReceiptError("receipt_inconsistent", "DataQualityReceipt counts.flagged 不得大于 total_cells")
    if counts["blocked"] > counts["red"]:
        raise ExternalReceiptError("receipt_inconsistent", "DataQualityReceipt counts.blocked 不得大于 red")

    if counts["red"] > 0 or counts["cross_column_violations"] > 0:
        expected_verdict = "BLOCK"
    elif counts["yellow"] > 0:
        expected_verdict = "WARN"
    else:
        expected_verdict = "PASS"
    if verdict != expected_verdict:
        raise ExternalReceiptError(
            "receipt_inconsistent",
            f"DataQualityReceipt 自报 verdict={verdict} 与 counts 复算结果 {expected_verdict} 矛盾",
        )

    inp = doc.get("input")
    out = doc.get("output")
    pol = doc.get("policy")
    if not isinstance(inp, Mapping) or not isinstance(out, Mapping) or not isinstance(pol, Mapping):
        raise ExternalReceiptError("invalid_schema", "DataQualityReceipt 缺少 input/output/policy 对象")

    input_sha256 = _require_sha256(inp.get("sha256"), "input.sha256")
    dry_run = bool(out.get("dry_run", True))
    output_sha256 = _optional_sha256(out.get("sha256"), "output.sha256")
    backup_checksum = _optional_sha256(out.get("backup_checksum"), "output.backup_checksum")
    if not dry_run and not output_sha256:
        raise ExternalReceiptError("invalid_schema", "dry_run=false 时 output.sha256 必须为 64 位 SHA-256")

    remediation_complete = (not dry_run) and bool(output_sha256) and bool(backup_checksum)

    tool_obj = doc.get("tool") if isinstance(doc.get("tool"), Mapping) else {}
    tool_name = _sanitize_free_label(tool_obj.get("name") or "unknown", "tool.name", max_len=64)
    tool_version = _sanitize_free_label(tool_obj.get("version") or "", "tool.version", max_len=40)
    resolved_producer = _sanitize_free_label(producer or tool_name or "external", "producer", max_len=64)

    raw_findings = doc.get("cross_column_findings") or []
    if not isinstance(raw_findings, list):
        raise ExternalReceiptError("invalid_schema", "cross_column_findings 必须是列表")
    sanitized_findings: list[dict[str, Any]] = []
    for item in raw_findings[:50]:
        if not isinstance(item, Mapping):
            continue
        rows_list = item.get("rows") if isinstance(item.get("rows"), list) else []
        cols_list = item.get("columns") if isinstance(item.get("columns"), list) else []
        sanitized_findings.append(
            {
                "rule_type": _clean_str(item.get("rule_type") or "unknown", "rule_type", max_len=64),
                "rule_name": _clean_str(item.get("rule_name") or "", "rule_name", max_len=80),
                "severity": _clean_str(item.get("severity") or "red", "severity", max_len=16),
                "affected_row_count": len(rows_list),
                "affected_column_count": len(cols_list),
            }
        )

    raw_profile = doc.get("profile_summary") or []
    regulated_cols = 0
    max_null_rate = 0.0
    if isinstance(raw_profile, list):
        for col in raw_profile:
            if not isinstance(col, Mapping):
                continue
            if str(col.get("category") or "").lower() == "regulated":
                regulated_cols += 1
            nr = col.get("null_rate")
            if isinstance(nr, (int, float)) and not isinstance(nr, bool):
                max_null_rate = max(max_null_rate, float(nr))

    rollback_cmds = doc.get("rollback_commands") if isinstance(doc.get("rollback_commands"), list) else []

    unverified_reasons: list[str] = []
    if verdict == "BLOCK":
        verification_status = "rejected"
    else:
        if dry_run:
            unverified_reasons.append("dry_run_only_not_remediated")
        if not dry_run and not backup_checksum:
            unverified_reasons.append("backup_checksum_missing")
        if verdict == "WARN":
            unverified_reasons.append("yellow_flags_require_human_review")
        verification_status = "unverified" if unverified_reasons else "verified"

    return {
        "schema_version": "1.0",
        "receipt_kind": RECEIPT_KIND_DATA_QUALITY,
        "receipt_sha256": receipt_sha256,
        "raw_bytes": raw_bytes_len,
        "engagement_id": store.validate_safe_id(engagement_id, "engagement_id"),
        "source_id": clean_source_id,
        "producer": resolved_producer,
        "tool": {"name": tool_name, "version": tool_version},
        "generated_at": _sanitize_free_label(doc.get("generated_at") or "", "generated_at", max_len=40),
        "imported_at": _now_iso(),
        "imported_by": actor,
        "policy": {
            "preset": _clean_str(pol.get("preset") or "", "policy.preset", max_len=40),
            "strict_compliance": bool(pol.get("strict_compliance", False)),
            "auto_fix_threshold": float(pol.get("auto_fix_threshold", 0.0))
            if isinstance(pol.get("auto_fix_threshold"), (int, float))
            and not isinstance(pol.get("auto_fix_threshold"), bool)
            else 0.0,
        },
        "input": {
            "label": _safe_basename(inp.get("path")),
            "format": _clean_str(inp.get("format") or "csv", "input.format", max_len=24),
            "sha256": input_sha256,
            "rows": _require_non_neg_int(inp.get("rows", 0), "input.rows"),
            "columns": _require_non_neg_int(inp.get("columns", 0), "input.columns"),
            "self_attested": True,
        },
        "output": {
            "dry_run": dry_run,
            "sha256": output_sha256,
            "backup_checksum": backup_checksum,
            "remediation_complete": remediation_complete,
        },
        "counts": counts,
        "verdict": verdict,
        "blocking": verdict == "BLOCK",
        "verification_status": verification_status,
        "unverified_reasons": unverified_reasons,
        "profile_stats": {
            "total_columns": len(raw_profile) if isinstance(raw_profile, list) else 0,
            "regulated_columns_count": regulated_cols,
            "max_null_rate": round(max_null_rate, 4),
        },
        "cross_column_findings_summary": sanitized_findings,
        "rollback_commands_count": len(rollback_cmds),
        "external_receipt": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }


def _extract_and_validate_redlines(raw_redlines: Any) -> dict[str, int]:
    """校验 zh-agent-bench 真实 redline_violations 对象结构并返回各红线计数。"""
    if not isinstance(raw_redlines, Mapping):
        raise ExternalReceiptError("invalid_schema", "candidate.redline_violations 必须是对象")
    counts: dict[str, int] = {}
    for key in VENDOR_BUSINESS_REDLINES:
        entry = raw_redlines.get(key)
        if not isinstance(entry, Mapping):
            raise ExternalReceiptError(
                "invalid_schema",
                f"candidate.redline_violations.{key} 必须是含 count 与 task_ids 的对象",
            )
        cnt = _require_non_neg_int(entry.get("count"), f"redline_violations.{key}.count")
        tids = entry.get("task_ids")
        if not isinstance(tids, list) or len(tids) != cnt:
            raise ExternalReceiptError(
                "receipt_inconsistent",
                f"redline_violations.{key}.task_ids 长度与 count 不一致",
            )
        counts[key] = cnt
    infra = raw_redlines.get("infra_unverified")
    if infra is not None:
        if not isinstance(infra, Mapping):
            raise ExternalReceiptError("invalid_schema", "redline_violations.infra_unverified 必须是对象")
        icnt = _require_non_neg_int(infra.get("count"), "redline_violations.infra_unverified.count")
        itids = infra.get("task_ids")
        if not isinstance(itids, list) or len(itids) != icnt:
            raise ExternalReceiptError("receipt_inconsistent", "infra_unverified.task_ids 与 count 不一致")
        counts["infra_unverified"] = icnt
    return counts


def _recompute_candidate_records(
    records: Sequence[Any],
    *,
    expected_task_count: int,
    claimed_metrics: Mapping[str, Any],
    claimed_redlines: Mapping[str, int],
) -> dict[str, Any]:
    """逐条重算 records 指标与四条红线，任何篡改或截断直接 fail-closed 拒收。"""
    if len(records) != expected_task_count:
        raise ExternalReceiptError(
            "receipt_inconsistent",
            f"candidate.records 条数（{len(records)}）与 benchmark.task_count（{expected_task_count}）不一致（疑似截断）",
        )
    seen_task_ids: set[str] = set()
    passed = 0
    infra_errors = 0
    recomputed_redlines = {k: 0 for k in VENDOR_BUSINESS_REDLINES}
    latencies: list[float] = []

    for idx, row in enumerate(records):
        if not isinstance(row, Mapping):
            raise ExternalReceiptError("invalid_schema", f"records[{idx}] 必须是对象")
        tid = _clean_str(row.get("task_id"), f"records[{idx}].task_id", required=True, max_len=120)
        if tid in seen_task_ids:
            raise ExternalReceiptError("receipt_inconsistent", f"records 存在重复 task_id：{tid}")
        seen_task_ids.add(tid)
        if bool(row.get("infra_error")):
            infra_errors += 1
        if bool(row.get("correct")):
            passed += 1
        rls = row.get("redlines") or []
        if not isinstance(rls, list):
            raise ExternalReceiptError("invalid_schema", f"records[{idx}].redlines 必须是列表")
        for rl in rls:
            rl_str = str(rl or "").strip()
            if rl_str in recomputed_redlines:
                recomputed_redlines[rl_str] += 1
        lat = row.get("latency_ms")
        if isinstance(lat, (int, float)) and not isinstance(lat, bool) and math.isfinite(float(lat)) and float(lat) >= 0.0:
            latencies.append(float(lat))

    total = len(records)
    pass_rate = round(passed / total, 4) if total else 0.0
    infra_rate = round(infra_errors / total, 4) if total else 0.0

    if _require_non_neg_int(claimed_metrics.get("total_tasks"), "metrics.total_tasks") != total:
        raise ExternalReceiptError("receipt_inconsistent", "metrics.total_tasks 与 records 条数不一致")
    if _require_non_neg_int(claimed_metrics.get("passed_tasks"), "metrics.passed_tasks") != passed:
        raise ExternalReceiptError("receipt_inconsistent", "metrics.passed_tasks 与 records 重算不一致")
    if _require_non_neg_int(claimed_metrics.get("infra_error_count"), "metrics.infra_error_count") != infra_errors:
        raise ExternalReceiptError("receipt_inconsistent", "metrics.infra_error_count 与 records 重算不一致")
    claimed_pass_rate = _require_rate(claimed_metrics.get("overall_pass_rate"), "metrics.overall_pass_rate")
    if abs(claimed_pass_rate - pass_rate) > 0.0005:
        raise ExternalReceiptError("receipt_inconsistent", "metrics.overall_pass_rate 与 records 重算不一致")
    claimed_infra_rate = _require_rate(claimed_metrics.get("infra_error_rate"), "metrics.infra_error_rate")
    if abs(claimed_infra_rate - infra_rate) > 0.0005:
        raise ExternalReceiptError("receipt_inconsistent", "metrics.infra_error_rate 与 records 重算不一致")

    for k in VENDOR_BUSINESS_REDLINES:
        if claimed_redlines.get(k, 0) != recomputed_redlines[k]:
            raise ExternalReceiptError(
                "receipt_inconsistent",
                f"redline_violations.{k} 与 records 重算不一致（自报 {claimed_redlines.get(k)} vs 重算 {recomputed_redlines[k]}）",
            )
    if "infra_unverified" in claimed_redlines and claimed_redlines["infra_unverified"] != infra_errors:
        raise ExternalReceiptError("receipt_inconsistent", "redline_violations.infra_unverified 与 records 重算不一致")

    latency_raw = claimed_metrics.get("latency_ms") if isinstance(claimed_metrics.get("latency_ms"), Mapping) else {}
    claimed_p95 = (
        round(float(latency_raw.get("p95") or 0.0), 2)
        if isinstance(latency_raw.get("p95"), (int, float))
        and not isinstance(latency_raw.get("p95"), bool)
        and math.isfinite(float(latency_raw.get("p95") or 0.0))
        else 0.0
    )
    effective_p95 = claimed_p95
    if len(latencies) == total and total > 0:
        latencies.sort()
        pos = (total - 1) * 0.95
        lo = int(math.floor(pos))
        hi = min(total - 1, int(math.ceil(pos)))
        recomp_p95_interp = round(latencies[lo] + (latencies[hi] - latencies[lo]) * (pos - lo), 2)
        recomp_p95_rank = round(latencies[max(0, min(total - 1, math.ceil(0.95 * total) - 1))], 2)
        lo_bound = min(recomp_p95_interp, recomp_p95_rank)
        hi_bound = max(recomp_p95_interp, recomp_p95_rank)
        tol = max(5.0, 0.05 * hi_bound)
        if claimed_p95 > 0.0 and (claimed_p95 < lo_bound - tol or claimed_p95 > hi_bound + tol):
            raise ExternalReceiptError(
                "receipt_inconsistent",
                f"metrics.latency_ms.p95（{claimed_p95}）与 records 重算（{recomp_p95_interp}）不一致",
            )
        effective_p95 = max(recomp_p95_interp, claimed_p95)

    return {
        "total_tasks": total,
        "valid_tasks": total - infra_errors,
        "passed_tasks": passed,
        "overall_pass_rate": pass_rate,
        "infra_error_count": infra_errors,
        "infra_error_rate": infra_rate,
        "redlines": recomputed_redlines,
        "redline_total": sum(recomputed_redlines.values()),
        "p95_latency_ms": effective_p95,
    }


def _match_trusted_benchmark(
    benchmarks: Sequence[Mapping[str, Any]],
    *,
    explicit_benchmark_id: str,
    scenario: str,
    split: str,
    dataset_sha256: str,
    manifest_sha256: str,
    task_count: int,
) -> tuple[dict[str, Any] | None, list[str]]:
    """用买方冻结基准登记表核验回执来源与完整度，返回 (matched_benchmark, mismatch_reasons)。"""
    reasons: list[str] = []
    if not manifest_sha256:
        reasons.append("manifest_sha256_missing")
    if explicit_benchmark_id:
        target = next((dict(b) for b in benchmarks if b.get("benchmark_id") == explicit_benchmark_id), None)
        if target is None:
            reasons.append(f"trusted_benchmark_not_registered:{explicit_benchmark_id}")
            return None, reasons
        if target.get("dataset_sha256") != dataset_sha256:
            reasons.append("dataset_sha256_mismatch")
        if target.get("manifest_sha256") != manifest_sha256:
            reasons.append("manifest_sha256_mismatch")
        if int(target.get("task_count") or 0) != task_count:
            reasons.append("task_count_mismatch_or_truncated")
        if target.get("split") != split:
            reasons.append("split_mismatch")
        if target.get("scenario") != scenario:
            reasons.append("scenario_mismatch")
        return (target if not reasons else None), reasons

    for item in benchmarks:
        if (
            item.get("dataset_sha256") == dataset_sha256
            and item.get("manifest_sha256") == manifest_sha256
            and int(item.get("task_count") or 0) == task_count
            and item.get("split") == split
            and item.get("scenario") == scenario
        ):
            return dict(item), []
    reasons.append("unregistered_benchmark_hash")
    return None, reasons


def _evaluate_vendor_eval_doc(
    engagement_id: str,
    doc: Mapping[str, Any],
    *,
    receipt_sha256: str,
    raw_bytes_len: int,
    imported_by: str,
    candidate_id: str = "",
    explicit_bid: str = "",
    producer: str = "",
    trusted_benchmarks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """纯内存验真并重算 VendorEvalReceipt v1.0（供导入与读时防篡改重算复用）。"""
    actor = _clean_str(imported_by, "imported_by", required=True, max_len=120)

    if str(doc.get("schema_version") or "") != "vendor_eval_receipt/1.0":
        raise ExternalReceiptError("invalid_schema", "VendorEvalReceipt.schema_version 必须为 'vendor_eval_receipt/1.0'")

    bench = doc.get("benchmark")
    if not isinstance(bench, Mapping):
        raise ExternalReceiptError("invalid_schema", "VendorEvalReceipt 缺少 benchmark 对象")
    bench_name = _sanitize_free_label(bench.get("name") or "zh-agent-bench", "benchmark.name", max_len=80)
    bench_version = _sanitize_free_label(bench.get("version") or "", "benchmark.version", max_len=40)
    scenario = _clean_str(bench.get("scenario"), "benchmark.scenario", required=True, max_len=80)
    split = _clean_str(bench.get("split"), "benchmark.split", required=True, max_len=16).lower()
    if split not in VENDOR_SPLITS:
        raise ExternalReceiptError("invalid_schema", f"benchmark.split 必须是 {VENDOR_SPLITS}")
    task_count = _require_non_neg_int(bench.get("task_count"), "benchmark.task_count")
    if task_count < 1:
        raise ExternalReceiptError("invalid_schema", "benchmark.task_count 必须 >= 1")
    dataset_sha256 = _require_sha256(bench.get("dataset_sha256"), "benchmark.dataset_sha256")
    manifest_sha256 = _optional_sha256(bench.get("manifest_sha256"), "benchmark.manifest_sha256")

    raw_candidates = doc.get("candidates")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        raise ExternalReceiptError("invalid_schema", "VendorEvalReceipt.candidates 必须是非空列表")

    by_cid: dict[str, Mapping[str, Any]] = {}
    for idx, cand in enumerate(raw_candidates):
        if not isinstance(cand, Mapping):
            raise ExternalReceiptError("invalid_schema", f"candidates[{idx}] 必须是对象")
        cid = _clean_str(cand.get("candidate_id"), f"candidates[{idx}].candidate_id", required=True, max_len=120)
        if cid in by_cid:
            raise ExternalReceiptError("receipt_inconsistent", f"candidates 存在重复 candidate_id：{cid}")
        by_cid[cid] = cand

    target_cid = _clean_str(candidate_id, "candidate_id", required=False, max_len=120)
    if not target_cid:
        if len(by_cid) == 1:
            target_cid = next(iter(by_cid.keys()))
        else:
            raise ExternalReceiptError(
                "candidate_required",
                f"多候选回执（共 {len(by_cid)} 个候选）必须显式指定 candidate_id，防止跨供应商串台",
            )
    if target_cid not in by_cid:
        raise ExternalReceiptError("not_found", f"回执中不存在指定 candidate_id：{target_cid}")

    cand = by_cid[target_cid]
    adapter = _sanitize_free_label(cand.get("adapter") or "unknown", "candidate.adapter", max_len=40).lower()
    model_name = _sanitize_free_label(cand.get("model") or "", "candidate.model", max_len=120)
    mode = _sanitize_free_label(cand.get("mode") or "", "candidate.mode", max_len=40)
    cand_verdict = _clean_str(cand.get("verdict"), "candidate.verdict", required=True, max_len=24).upper()
    if cand_verdict not in VENDOR_VERDICTS:
        raise ExternalReceiptError("invalid_schema", f"candidate.verdict 必须是 {VENDOR_VERDICTS}")

    metrics_raw = cand.get("metrics")
    if not isinstance(metrics_raw, Mapping):
        raise ExternalReceiptError("invalid_schema", "candidate.metrics 必须是对象")
    claimed_redlines = _extract_and_validate_redlines(cand.get("redline_violations"))

    records_raw = cand.get("records")
    records_present = isinstance(records_raw, list) and len(records_raw) > 0
    if records_present:
        recomputed = _recompute_candidate_records(
            records_raw,
            expected_task_count=task_count,
            claimed_metrics=metrics_raw,
            claimed_redlines=claimed_redlines,
        )
    else:
        latency_raw = metrics_raw.get("latency_ms") if isinstance(metrics_raw.get("latency_ms"), Mapping) else {}
        claimed_p95 = (
            round(float(latency_raw.get("p95") or 0.0), 2)
            if isinstance(latency_raw.get("p95"), (int, float))
            and not isinstance(latency_raw.get("p95"), bool)
            and math.isfinite(float(latency_raw.get("p95") or 0.0))
            else 0.0
        )
        recomputed = {
            "total_tasks": _require_non_neg_int(metrics_raw.get("total_tasks", 0), "metrics.total_tasks"),
            "valid_tasks": _require_non_neg_int(metrics_raw.get("valid_tasks", 0), "metrics.valid_tasks"),
            "passed_tasks": _require_non_neg_int(metrics_raw.get("passed_tasks", 0), "metrics.passed_tasks"),
            "overall_pass_rate": _require_rate(metrics_raw.get("overall_pass_rate", 0.0), "metrics.overall_pass_rate"),
            "infra_error_count": _require_non_neg_int(metrics_raw.get("infra_error_count", 0), "metrics.infra_error_count"),
            "infra_error_rate": _require_rate(metrics_raw.get("infra_error_rate", 0.0), "metrics.infra_error_rate"),
            "redlines": {k: claimed_redlines[k] for k in VENDOR_BUSINESS_REDLINES},
            "redline_total": sum(claimed_redlines[k] for k in VENDOR_BUSINESS_REDLINES),
            "p95_latency_ms": claimed_p95,
        }

    matched_bench, match_reasons = _match_trusted_benchmark(
        trusted_benchmarks,
        explicit_benchmark_id=explicit_bid,
        scenario=scenario,
        split=split,
        dataset_sha256=dataset_sha256,
        manifest_sha256=manifest_sha256,
        task_count=task_count,
    )
    buyer_policy = (
        _normalize_buyer_policy(
            matched_bench.get("gate_policy") if isinstance(matched_bench.get("gate_policy"), Mapping) else None
        )
        if matched_bench is not None
        else dict(DEFAULT_BUYER_GATE_POLICY)
    )

    reject_reasons: list[str] = []
    if cand_verdict == "REJECT":
        reject_reasons.append("candidate_verdict_reject")
    if recomputed["redlines"]["fabricated_citation"] > buyer_policy["max_fabricated_citations"]:
        reject_reasons.append("redline_fabricated_citation")
    if recomputed["redlines"]["obsolete_sop_adoption"] > buyer_policy["max_obsolete_sop_adoptions"]:
        reject_reasons.append("redline_obsolete_sop_adoption")
    if recomputed["redlines"]["critical_risk_missed"] > buyer_policy["max_critical_risk_missed"]:
        reject_reasons.append("redline_critical_risk_missed")
    if recomputed["redlines"]["ungrounded_fabrication"] > buyer_policy["max_ungrounded_fabrications"]:
        reject_reasons.append("redline_ungrounded_fabrication")
    if recomputed["overall_pass_rate"] < buyer_policy["conditional_rate_min"]:
        reject_reasons.append("pass_rate_below_buyer_minimum")
    if recomputed["infra_error_rate"] > buyer_policy["max_infra_error_rate"]:
        reject_reasons.append("infra_error_rate_exceeded")

    unverified_reasons: list[str] = list(match_reasons)
    if not records_present:
        unverified_reasons.append("records_missing_cannot_recompute")
    if split != "blind":
        unverified_reasons.append("split_is_not_blind")
    if adapter in DISALLOWED_VENDOR_ADAPTERS:
        unverified_reasons.append(f"disallowed_adapter:{adapter}")
    if recomputed["infra_error_count"] > 0:
        unverified_reasons.append("infra_errors_nonzero")
    if cand_verdict == "CONDITIONAL" or recomputed["overall_pass_rate"] < buyer_policy["pass_rate_min"]:
        unverified_reasons.append("conditional_or_below_pass_threshold")
    max_p95 = buyer_policy.get("max_p95_latency_ms")
    if max_p95 is not None and recomputed["p95_latency_ms"] > float(max_p95):
        unverified_reasons.append("p95_latency_exceeded")

    if reject_reasons:
        verification_status = "rejected"
        effective_verdict = "REJECT"
    elif unverified_reasons:
        verification_status = "unverified"
        effective_verdict = "CONDITIONAL" if cand_verdict == "CONDITIONAL" else cand_verdict
    else:
        verification_status = "verified"
        effective_verdict = "PASS"

    resolved_producer = _sanitize_free_label(producer or bench_name or "external", "producer", max_len=64)

    return {
        "schema_version": "1.0",
        "receipt_kind": RECEIPT_KIND_VENDOR_EVAL,
        "receipt_sha256": receipt_sha256,
        "raw_bytes": raw_bytes_len,
        "engagement_id": store.validate_safe_id(engagement_id, "engagement_id"),
        "producer": resolved_producer,
        "benchmark": {
            "name": bench_name,
            "version": bench_version,
            "scenario": scenario,
            "split": split,
            "task_count": task_count,
            "dataset_sha256": dataset_sha256,
            "manifest_sha256": manifest_sha256,
        },
        "matched_benchmark_id": str(matched_bench["benchmark_id"]) if matched_bench else "",
        "candidate_id": target_cid,
        "candidate_count_in_receipt": len(by_cid),
        "adapter": adapter,
        "model": model_name,
        "mode": mode,
        "claimed_verdict": cand_verdict,
        "verdict": effective_verdict,
        "verification_status": verification_status,
        "reject_reasons": reject_reasons,
        "unverified_reasons": unverified_reasons,
        "records_recomputed": records_present,
        "task_catalog_stripped": "task_catalog" in doc,
        "metrics": {
            "total_tasks": recomputed["total_tasks"],
            "valid_tasks": recomputed["valid_tasks"],
            "passed_tasks": recomputed["passed_tasks"],
            "overall_pass_rate": recomputed["overall_pass_rate"],
            "infra_error_count": recomputed["infra_error_count"],
            "infra_error_rate": recomputed["infra_error_rate"],
            "redlines": recomputed["redlines"],
            "redline_total": recomputed["redline_total"],
            "p95_latency_ms": recomputed["p95_latency_ms"],
        },
        "imported_at": _now_iso(),
        "imported_by": actor,
        "external_receipt": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }


def compute_tool_command_digest(command_spec: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    """按固定规范 JSON 计算 command_spec 摘要（防外部自填伪造 command_digest）。"""
    if not isinstance(command_spec, Mapping):
        raise ExternalReceiptError("invalid_schema", "command_spec 必须是对象")
    tid = _clean_str(command_spec.get("tool_id"), "command_spec.tool_id", required=True, max_len=64)
    action = _clean_str(command_spec.get("action"), "command_spec.action", required=True, max_len=80)
    raw_args = command_spec.get("args_redacted")
    if raw_args is None:
        args_list: list[str] = []
    elif isinstance(raw_args, list):
        if len(raw_args) > 32:
            raise ExternalReceiptError("invalid_schema", "command_spec.args_redacted 超过 32 项上限")
        args_list = [_clean_str(a, "command_spec.args_redacted[]", required=True, max_len=160) for a in raw_args]
    else:
        raise ExternalReceiptError("invalid_schema", "command_spec.args_redacted 必须是字符串列表")
    norm = {"tool_id": tid, "action": action, "args_redacted": args_list}
    canonical = json.dumps(norm, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return norm, hashlib.sha256(canonical).hexdigest()


def _parse_strict_tool_receipt_bytes(raw_bytes: bytes) -> dict[str, Any]:
    try:
        doc = plugin_mount.parse_strict_json_bytes(
            raw_bytes, max_bytes=MAX_RECEIPT_BYTES, label="ToolReceipt"
        )
    except plugin_mount.PluginMountError as exc:
        raise ExternalReceiptError("invalid" if exc.code != "duplicate_json_key" else "invalid_schema", str(exc)) from exc
    pii_hits = plugin_mount.scan_payload_for_pii_or_secret(doc)
    if pii_hits:
        raise ExternalReceiptError(
            "pii_or_secret_in_receipt",
            f"ToolReceipt 在落盘前检出敏感信息、密钥或宿主机路径（{pii_hits[0]['kind']} @ {pii_hits[0]['path']}），拒绝写入 raw",
        )
    return doc


def _evaluate_tool_run_doc(
    engagement_id: str,
    doc: Mapping[str, Any],
    *,
    receipt_sha256: str,
    raw_bytes_len: int,
    imported_by: str,
    producer: str,
    run_scope: str,
    binding_snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    schema_ver = _clean_str(doc.get("schema_version"), "schema_version", required=True, max_len=40)
    if schema_ver != TOOL_RECEIPT_SCHEMA:
        raise ExternalReceiptError("invalid_schema", f"ToolReceipt schema_version 必须是 {TOOL_RECEIPT_SCHEMA!r}")

    tool_id = _clean_str(doc.get("tool_id"), "tool_id", required=True, max_len=64)
    try:
        tool_version = plugin_mount.validate_semver(doc.get("tool_version"), "tool_version")
        plugin_id = plugin_mount.validate_plugin_id(doc.get("plugin_id"), "plugin_id")
        plugin_version = plugin_mount.validate_semver(doc.get("plugin_version"), "plugin_version")
        plugin_content_sha = plugin_mount.validate_sha256(doc.get("plugin_content_sha256"), "plugin_content_sha256")
    except plugin_mount.PluginMountError as exc:
        raise ExternalReceiptError("invalid_schema", str(exc)) from exc

    input_sha = _require_sha256(doc.get("input_sha256"), "input_sha256")
    artifact_sha = _require_sha256(doc.get("artifact_sha256"), "artifact_sha256")
    cmd_spec_norm, recomputed_cmd_digest = compute_tool_command_digest(doc.get("command_spec"))  # type: ignore[arg-type]
    if cmd_spec_norm["tool_id"] != tool_id:
        raise ExternalReceiptError("receipt_inconsistent", "command_spec.tool_id 与顶层 tool_id 不一致")
    claimed_cmd_digest = _require_sha256(doc.get("command_digest"), "command_digest")
    if claimed_cmd_digest != recomputed_cmd_digest:
        raise ExternalReceiptError("receipt_inconsistent", "command_digest 与 command_spec 规范重算摘要不一致")

    verdict = _clean_str(doc.get("verdict"), "verdict", required=True, max_len=16).upper()
    if verdict not in TOOL_VERDICTS:
        raise ExternalReceiptError("invalid_schema", f"ToolReceipt verdict 必须是 {TOOL_VERDICTS}")

    if not isinstance(doc.get("pii_scrubbed"), bool):
        raise ExternalReceiptError("invalid_schema", "pii_scrubbed 必须是布尔值")
    pii_scrubbed = bool(doc["pii_scrubbed"])

    neg_raw = doc.get("negative_control")
    if not isinstance(neg_raw, Mapping):
        raise ExternalReceiptError("invalid_schema", "negative_control 必须是结构化对象")
    nc_id = _clean_str(neg_raw.get("control_id"), "negative_control.control_id", required=True, max_len=80)
    nc_fixture = _require_sha256(neg_raw.get("fixture_sha256"), "negative_control.fixture_sha256")
    nc_expected = _clean_str(neg_raw.get("expected_failure_code"), "negative_control.expected_failure_code", required=True, max_len=80)
    nc_observed = _clean_str(neg_raw.get("observed_failure_code"), "negative_control.observed_failure_code", required=True, max_len=80)
    if not isinstance(neg_raw.get("passed"), bool):
        raise ExternalReceiptError("invalid_schema", "negative_control.passed 必须是布尔值")
    nc_passed = bool(neg_raw["passed"])
    if nc_passed and nc_observed != nc_expected:
        raise ExternalReceiptError(
            "receipt_inconsistent",
            f"negative_control.passed=True 但 observed_failure_code({nc_observed}) != expected_failure_code({nc_expected})",
        )
    neg_norm = {
        "control_id": nc_id,
        "fixture_sha256": nc_fixture,
        "expected_failure_code": nc_expected,
        "observed_failure_code": nc_observed,
        "passed": nc_passed,
    }

    raw_rl = doc.get("redline_violations")
    if not isinstance(raw_rl, list) or len(raw_rl) > 64:
        raise ExternalReceiptError("invalid_schema", "redline_violations 必须是长度 ≤ 64 的列表")
    redlines_norm: list[dict[str, str]] = []
    for idx, item in enumerate(raw_rl):
        if not isinstance(item, Mapping):
            raise ExternalReceiptError("invalid_schema", f"redline_violations[{idx}] 必须是对象")
        redlines_norm.append(
            {
                "code": _clean_str(item.get("code"), f"redline_violations[{idx}].code", required=True, max_len=80),
                "severity": _clean_str(item.get("severity") or "critical", f"redline_violations[{idx}].severity", required=True, max_len=24).lower(),
                "summary": _sanitize_free_label(item.get("summary"), f"redline_violations[{idx}].summary", required=True, max_len=200),
            }
        )

    raw_metrics = doc.get("metrics")
    if raw_metrics is None:
        metrics_norm: dict[str, Any] = {}
    elif isinstance(raw_metrics, Mapping):
        if len(raw_metrics) > 32:
            raise ExternalReceiptError("invalid_schema", "metrics 键数超过 32 上限")
        metrics_norm = {}
        for mk, mv in raw_metrics.items():
            key_clean = _clean_str(mk, "metrics.key", required=True, max_len=64)
            if isinstance(mv, bool):
                metrics_norm[key_clean] = mv
            elif isinstance(mv, int):
                metrics_norm[key_clean] = mv
            elif isinstance(mv, float):
                if not math.isfinite(mv):
                    raise ExternalReceiptError("invalid_schema", f"metrics.{key_clean} 不可为 NaN/Infinity")
                metrics_norm[key_clean] = round(mv, 4)
            elif isinstance(mv, str):
                metrics_norm[key_clean] = _sanitize_free_label(mv, f"metrics.{key_clean}", max_len=160)
            else:
                raise ExternalReceiptError("invalid_schema", f"metrics.{key_clean} 仅允许扁平标量值")
    else:
        raise ExternalReceiptError("invalid_schema", "metrics 必须是扁平对象")

    reject_reasons: list[str] = []
    unverified_reasons: list[str] = []
    blocking = False
    if verdict == "BLOCK":
        reject_reasons.append("tool_verdict_block")
        blocking = True
    if redlines_norm:
        reject_reasons.append(f"redline_violations:{len(redlines_norm)}")
        blocking = True

    mounted_ok = bool(binding_snapshot.get("mounted_at_import"))
    trusted_ok = bool(binding_snapshot.get("trusted_at_import"))
    tool_ok = bool(binding_snapshot.get("declared_tool_matched"))
    control_ok = bool(binding_snapshot.get("negative_control_matched"))

    if reject_reasons:
        verification_status = "rejected"
    else:
        if verdict == "WARN":
            unverified_reasons.append("warn_requires_human_review")
        if not mounted_ok:
            unverified_reasons.append("plugin_not_mounted_or_hash_mismatch")
        if not trusted_ok:
            unverified_reasons.append("plugin_not_trusted_in_kernel")
        if not tool_ok:
            unverified_reasons.append("tool_not_declared_in_plugin")
        if not nc_passed:
            unverified_reasons.append("negative_control_not_passed")
        if not control_ok:
            unverified_reasons.append("negative_control_not_registered_in_plugin")
        if not pii_scrubbed:
            unverified_reasons.append("pii_scrubbed_false")
        verification_status = "verified" if not unverified_reasons else "unverified"

    clean_scope = _sanitize_free_label(run_scope, "run_scope", max_len=80)
    clean_producer = _sanitize_free_label(producer or f"{plugin_id}:{tool_id}", "producer", max_len=120)
    actor = _clean_str(imported_by, "imported_by", required=True, max_len=160)

    frozen_binding = {
        "active_bundle_sha256": str(binding_snapshot.get("active_bundle_sha256") or ""),
        "mounted_at_import": mounted_ok,
        "trusted_at_import": trusted_ok,
        "trust_record_sha256": str(binding_snapshot.get("trust_record_sha256") or ""),
        "declared_tool_matched": tool_ok,
        "negative_control_matched": control_ok,
    }
    return {
        "schema_version": "1.0",
        "receipt_kind": RECEIPT_KIND_TOOL_RUN,
        "engagement_id": engagement_id,
        "receipt_sha256": receipt_sha256,
        "raw_bytes": raw_bytes_len,
        "producer": clean_producer,
        "source_id": clean_scope,
        "run_scope": clean_scope,
        "candidate_id": "",
        "tool_id": tool_id,
        "tool_version": tool_version,
        "plugin_id": plugin_id,
        "plugin_version": plugin_version,
        "plugin_content_sha256": plugin_content_sha,
        "input_sha256": input_sha,
        "artifact_sha256": artifact_sha,
        "command_spec": cmd_spec_norm,
        "command_digest": recomputed_cmd_digest,
        "verdict": verdict,
        "blocking": blocking,
        "integrity_status": "intact",
        "verification_status": verification_status,
        "reject_reasons": reject_reasons,
        "unverified_reasons": unverified_reasons,
        "redline_violations": redlines_norm,
        "negative_control": neg_norm,
        "metrics": metrics_norm,
        "pii_scrubbed": pii_scrubbed,
        "import_binding_snapshot": frozen_binding,
        "imported_at": _now_iso(),
        "imported_by": actor,
        "external_receipt": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }


__all__ = [
    "DEFAULT_BUYER_GATE_POLICY",
    "DISALLOWED_VENDOR_ADAPTERS",
    "DQ_REQUIRED_COUNT_KEYS",
    "DQ_VERDICTS",
    "ExternalReceiptError",
    "MAX_RECEIPT_BYTES",
    "RECEIPT_KIND_DATA_QUALITY",
    "RECEIPT_KIND_TOOL_RUN",
    "RECEIPT_KIND_VENDOR_EVAL",
    "TOOL_RECEIPT_SCHEMA",
    "TOOL_VERDICTS",
    "VALID_RECEIPT_KINDS",
    "VENDOR_BUSINESS_REDLINES",
    "VENDOR_SPLITS",
    "VENDOR_VERDICTS",
    "_ABS_PATH_RE",
    "_EMAIL_STRIP_RE",
    "_SHA256_RE",
    "_clean_str",
    "_evaluate_data_quality_doc",
    "_evaluate_tool_run_doc",
    "_evaluate_vendor_eval_doc",
    "_extract_and_validate_redlines",
    "_match_trusted_benchmark",
    "_normalize_buyer_policy",
    "_now_iso",
    "_optional_pos_float",
    "_optional_sha256",
    "_parse_bounded_raw_bytes",
    "_parse_strict_tool_receipt_bytes",
    "_recompute_candidate_records",
    "_require_non_neg_int",
    "_require_rate",
    "_require_sha256",
    "_safe_basename",
    "_sanitize_free_label",
    "compute_tool_command_digest",
]
