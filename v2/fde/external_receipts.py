"""外部标准化只读证据回执接入与买方冻结基准登记（v1.8.0 · 纯标准库，严格 fail-closed）。

安全与契约边界（经 DeepSeek Harness V4.1-Flash max + Claude Opus 5.5 high 双跨族评审定案）：
1. **松耦合零导入**：绝不 `import zhclean` 或 `import zh_agent_bench`，零新增第三方运行依赖；
2. **原始字节不可变落盘 + 读时重算 SHA-256**：
   - 先对原始导入字节计算 64 位 SHA-256 并只写一次至 `external-receipts/raw/<sha>.json`（上限 2 MiB）；
   - 每次读取或门禁核验均重算磁盘字节哈希，篡改即 fail-closed 判 `corrupt`；
3. **精准对齐真实上游契约（非假想格式）**：
   - `DataQualityReceipt v1.0`（对齐 `zhclean/governance/receipt.py` & `engine.py`）：
     `schema_version=="1.0"`、`receipt_type=="DataQualityReceipt"`、`verdict ∈ {PASS,WARN,BLOCK}`、
     `counts.{green,yellow,red,total_cells,auto_fixed,flagged,blocked,cross_column_violations}` 强制一致性复算；
     `dry_run=true` 允许 `output.sha256=null` 但严禁算作已完成清洗；
   - `VendorEvalReceipt v1.0`（对齐 `zh-agent-bench/vendor_bakeoff.py`）：
     `schema_version=="vendor_eval_receipt/1.0"`、多候选 `candidates[]` 强制显式指定唯一 `candidate_id` 防串台、
     `redline_violations` 校验真实 `{count, task_ids}` 对象结构（含 `infra_unverified`）、
     逐条重算 `records` 指标/红线并核对买方冻结基准（`dataset_sha256`、`manifest_sha256`、`task_count`、`split=="blind"`）；
4. **防自报伪造与三态可信判定**：
   - 仅当命中买方已登记冻结基准、`split=="blind"`、非 `reference`/`synthetic`、完整 `records` 复算一致、
     `infra_error_count==0` 且满足买方 `gate_policy` 才判 `verified`；否则判 `unverified` 或 `rejected`；
5. **严防 PII 与盲测题面原文泄露**：
   - 剥离 `cross_column_findings[].message/details`（含原始身份证/姓名/主键值）、剥离宿主机绝对路径、
     绝不执行 `rollback_commands`、彻底剥离 `VendorEvalReceipt.task_catalog` 与 `records` 答案明文；
6. **绝不污染既有内核**：绝不写入 `eval-runs/`、绝不自动生成 AC 覆盖证据、始终保持 `l3_acceptance=False`、`dba_reviewed=False`。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from . import store
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock

MAX_RECEIPT_BYTES = 2 * 1024 * 1024  # 2 MiB 硬上限
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

RECEIPT_KIND_DATA_QUALITY = "data_quality"
RECEIPT_KIND_VENDOR_EVAL = "vendor_eval"
VALID_RECEIPT_KINDS = (RECEIPT_KIND_DATA_QUALITY, RECEIPT_KIND_VENDOR_EVAL)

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
    "max_infra_error_rate": 0.0,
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
    if re.match(r"^[A-Za-z]:/", norm) or norm.startswith("/"):
        return Path(norm).name[:120]
    return Path(norm).name[:120]


def _ensure_engagement_exists(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    if not (eng_dir / "engagement.json").is_file():
        raise ExternalReceiptError("not_found", f"Engagement 不存在：{eid}")
    return eng_dir


def receipts_root(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / "external-receipts"


def vendor_gov_dir(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / "vendor-governance"


def _benchmarks_path(data_dir: Path, engagement_id: str) -> Path:
    return vendor_gov_dir(data_dir, engagement_id) / "trusted-benchmarks.json"


def _raw_receipt_path(data_dir: Path, engagement_id: str, receipt_sha256: str) -> Path:
    sha = _require_sha256(receipt_sha256, "receipt_sha256")
    return receipts_root(data_dir, engagement_id) / "raw" / f"{sha}.json"


def _summary_receipt_path(data_dir: Path, engagement_id: str, receipt_sha256: str) -> Path:
    sha = _require_sha256(receipt_sha256, "receipt_sha256")
    return receipts_root(data_dir, engagement_id) / "summaries" / f"{sha}.json"


def _index_path(data_dir: Path, engagement_id: str) -> Path:
    return receipts_root(data_dir, engagement_id) / "index.jsonl"


def _lock_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store.engagement_dir(Path(data_dir), eid) / ".fde.lock"


# ---------------------------------------------------------------------------
# 1. 买方冻结基准登记表（防未签名回执自造低门槛或篡改测试集）
# ---------------------------------------------------------------------------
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
    }


def list_trusted_benchmarks(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """只读列出该 Engagement 已登记的买方冻结基准清单（不创建目录）。"""
    path = _benchmarks_path(data_dir, engagement_id)
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExternalReceiptError("corrupt", f"trusted-benchmarks.json 已损坏：{exc}") from exc
    items = doc.get("benchmarks") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        raise ExternalReceiptError("corrupt", "trusted-benchmarks.json 结构非法")
    return [dict(item) for item in items if isinstance(item, Mapping)]


def get_trusted_benchmark(data_dir: Path, engagement_id: str, benchmark_id: str) -> dict[str, Any] | None:
    bid = store.validate_safe_id(benchmark_id, "benchmark_id")
    for item in list_trusted_benchmarks(data_dir, engagement_id):
        if item.get("benchmark_id") == bid:
            return item
    return None


def register_trusted_benchmark(
    data_dir: Path,
    engagement_id: str,
    *,
    benchmark_id: str,
    scenario: str,
    split: str,
    dataset_sha256: str,
    manifest_sha256: str,
    task_count: int,
    registered_by: str,
    gate_policy: Mapping[str, Any] | None = None,
    benchmark_name: str = "zh-agent-bench",
    note: str = "",
) -> dict[str, Any]:
    """不可变登记一条买方冻结评测基准（同 ID 不同哈希直接 conflict 拒绝篡改）。"""
    _ensure_engagement_exists(data_dir, engagement_id)
    bid = store.validate_safe_id(benchmark_id, "benchmark_id")
    clean_scenario = _clean_str(scenario, "scenario", required=True, max_len=80)
    clean_split = _clean_str(split, "split", required=True, max_len=16).lower()
    if clean_split not in VENDOR_SPLITS:
        raise ExternalReceiptError("invalid", f"split 必须是 {VENDOR_SPLITS}")
    ds_sha = _require_sha256(dataset_sha256, "dataset_sha256")
    mf_sha = _require_sha256(manifest_sha256, "manifest_sha256")
    if isinstance(task_count, bool) or not isinstance(task_count, int) or task_count < 1:
        raise ExternalReceiptError("invalid", "task_count 必须是 >= 1 的整数")
    actor = _clean_str(registered_by, "registered_by", required=True, max_len=120)
    policy = _normalize_buyer_policy(gate_policy)
    if policy["conditional_rate_min"] > policy["pass_rate_min"]:
        raise ExternalReceiptError("invalid", "conditional_rate_min 不得大于 pass_rate_min")

    record = {
        "benchmark_id": bid,
        "benchmark_name": _clean_str(benchmark_name, "benchmark_name", required=True, max_len=80),
        "scenario": clean_scenario,
        "split": clean_split,
        "dataset_sha256": ds_sha,
        "manifest_sha256": mf_sha,
        "task_count": task_count,
        "gate_policy": policy,
        "registered_by": actor,
        "registered_at": _now_iso(),
        "note": _clean_str(note, "note", required=False, max_len=300),
    }

    with process_file_lock(_lock_path(data_dir, engagement_id)):
        existing = list_trusted_benchmarks(data_dir, engagement_id)
        for item in existing:
            if item.get("benchmark_id") == bid:
                same_core = (
                    item.get("dataset_sha256") == ds_sha
                    and item.get("manifest_sha256") == mf_sha
                    and item.get("task_count") == task_count
                    and item.get("split") == clean_split
                    and item.get("scenario") == clean_scenario
                )
                if same_core:
                    return dict(item)
                raise ExternalReceiptError(
                    "conflict",
                    f"冻结基准 {bid} 已存在且哈希/口径不同，禁止覆写已冻结基准（请使用新 benchmark_id）",
                )
        existing.append(record)
        atomic_write_json(
            _benchmarks_path(data_dir, engagement_id),
            {"schema_version": "1.0", "benchmarks": existing},
        )
    return record


# ---------------------------------------------------------------------------
# 2. 原始字节落盘与读时字节级 SHA-256 重算
# ---------------------------------------------------------------------------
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


def _persist_immutable_receipt(
    data_dir: Path,
    engagement_id: str,
    *,
    raw_bytes: bytes,
    receipt_sha256: str,
    summary: dict[str, Any],
) -> dict[str, Any]:
    """在持有项目锁的情况下写一次 raw 字节 + 规范摘要 + index.jsonl（绝不覆盖已有 raw 字节）。"""
    raw_path = _raw_receipt_path(data_dir, engagement_id, receipt_sha256)
    sum_path = _summary_receipt_path(data_dir, engagement_id, receipt_sha256)
    idx_path = _index_path(data_dir, engagement_id)

    with process_file_lock(_lock_path(data_dir, engagement_id)):
        if raw_path.is_file():
            existing_sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
            if existing_sha != receipt_sha256:
                raise ExternalReceiptError(
                    "corrupt",
                    f"磁盘已有回执 raw/{receipt_sha256}.json 字节哈希不匹配（疑似篡改）",
                )
        else:
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_raw = raw_path.parent / f".tmp-{receipt_sha256[:16]}.bin"
            try:
                tmp_raw.write_bytes(bytes(raw_bytes))
                tmp_raw.replace(raw_path)
            except Exception:
                tmp_raw.unlink(missing_ok=True)
                raise

        # 摘要可同内容幂等或更新上下文绑定（如补登 trusted_benchmark 后重验），raw 字节始终不可变
        atomic_write_json(sum_path, summary)

        # index.jsonl 仅首次追加或同一 sha256 不重复追加相同记录
        already_indexed = False
        existing_lines: list[str] = []
        if idx_path.is_file():
            existing_lines = [ln for ln in idx_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            for ln in existing_lines:
                try:
                    row = json.loads(ln)
                except ValueError:
                    raise ExternalReceiptError("corrupt", "external-receipts/index.jsonl 已损坏") from None
                if (
                    row.get("receipt_sha256") == receipt_sha256
                    and row.get("candidate_id", "") == summary.get("candidate_id", "")
                    and row.get("source_id", "") == summary.get("source_id", "")
                ):
                    already_indexed = True
                    break

        if not already_indexed:
            entry = {
                "receipt_sha256": receipt_sha256,
                "receipt_kind": summary["receipt_kind"],
                "verification_status": summary["verification_status"],
                "verdict": summary["verdict"],
                "producer": summary.get("producer", ""),
                "source_id": summary.get("source_id", ""),
                "candidate_id": summary.get("candidate_id", ""),
                "benchmark_id": summary.get("matched_benchmark_id", ""),
                "imported_at": summary["imported_at"],
                "imported_by": summary["imported_by"],
            }
            existing_lines.append(json.dumps(entry, ensure_ascii=False, sort_keys=True))
            atomic_write_text(idx_path, "\n".join(existing_lines) + "\n")

    return summary


def verify_external_receipt_integrity(
    data_dir: Path,
    engagement_id: str,
    receipt_sha256: str,
) -> dict[str, Any]:
    """读取并重算磁盘原始字节 SHA-256；缺失或任意 1 字节篡改立即 fail-closed 抛 ExternalReceiptError。"""
    sha = _require_sha256(receipt_sha256, "receipt_sha256")
    raw_path = _raw_receipt_path(data_dir, engagement_id, sha)
    sum_path = _summary_receipt_path(data_dir, engagement_id, sha)
    if not raw_path.is_file() or not sum_path.is_file():
        raise ExternalReceiptError("not_found", f"外部回执不存在：{sha[:12]}")
    actual_sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    if actual_sha != sha:
        raise ExternalReceiptError(
            "corrupt",
            f"外部回执磁盘字节篡改检测命中：期望 {sha[:12]}，实际 {actual_sha[:12]}",
        )
    try:
        summary = json.loads(sum_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExternalReceiptError("corrupt", f"外部回执摘要损坏：{exc}") from exc
    if not isinstance(summary, dict) or summary.get("receipt_sha256") != sha:
        raise ExternalReceiptError("corrupt", "外部回执摘要与原始哈希不一致")
    return summary


# ---------------------------------------------------------------------------
# 3. DataQualityReceipt v1.0（精准对齐 zhclean 真实产出 + 原始 PII 剥离）
# ---------------------------------------------------------------------------
def import_data_quality_receipt(
    data_dir: Path,
    engagement_id: str,
    raw_bytes: bytes,
    *,
    imported_by: str,
    source_id: str = "",
    producer: str = "",
) -> dict[str, Any]:
    """验真并不可变导入 DataQualityReceipt v1.0（兼容 zhclean 真实结构，剥离 PII 与宿主机路径）。"""
    _ensure_engagement_exists(data_dir, engagement_id)
    actor = _clean_str(imported_by, "imported_by", required=True, max_len=120)
    clean_source_id = store.validate_safe_id(source_id, "source_id") if str(source_id or "").strip() else ""
    receipt_sha256, doc = _parse_bounded_raw_bytes(raw_bytes)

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

    # 按 zhclean/governance/engine.py:185-191 真实规则复算 verdict，拒绝自相矛盾的伪造回执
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

    remediation_complete = (not dry_run) and bool(output_sha256)

    tool_obj = doc.get("tool") if isinstance(doc.get("tool"), Mapping) else {}
    tool_name = _clean_str(tool_obj.get("name") or "unknown", "tool.name", max_len=64)
    tool_version = _clean_str(tool_obj.get("version") or "", "tool.version", max_len=40)
    resolved_producer = _clean_str(producer or tool_name or "external", "producer", max_len=64)

    # P0-4：严格剥离 cross_column_findings 内的 message/details（含真实身份证/姓名/主键值）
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

    # 仅保留 profile_summary 聚合统计，不外泄敏感原始列名到脱敏摘要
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
    elif dry_run or not remediation_complete or verdict == "WARN":
        verification_status = "unverified"
        if dry_run:
            unverified_reasons.append("dry_run_only_not_remediated")
        if verdict == "WARN":
            unverified_reasons.append("yellow_flags_require_human_review")
        if not backup_checksum and not dry_run:
            unverified_reasons.append("backup_checksum_missing")
    else:
        verification_status = "verified"

    summary = {
        "schema_version": "1.0",
        "receipt_kind": RECEIPT_KIND_DATA_QUALITY,
        "receipt_sha256": receipt_sha256,
        "raw_bytes": len(raw_bytes),
        "engagement_id": store.validate_safe_id(engagement_id, "engagement_id"),
        "source_id": clean_source_id,
        "producer": resolved_producer,
        "tool": {"name": tool_name, "version": tool_version},
        "generated_at": _clean_str(doc.get("generated_at") or "", "generated_at", max_len=40),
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
    return _persist_immutable_receipt(
        data_dir,
        engagement_id,
        raw_bytes=raw_bytes,
        receipt_sha256=receipt_sha256,
        summary=summary,
    )


# ---------------------------------------------------------------------------
# 4. VendorEvalReceipt v1.0（精准对齐 zh-agent-bench + 复算 + 剥离 task_catalog）
# ---------------------------------------------------------------------------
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

    total = len(records)
    pass_rate = round(passed / total, 4) if total else 0.0
    infra_rate = round(infra_errors / total, 4) if total else 0.0

    # 与回执自报 metrics / redline_violations 逐项对账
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

    return {
        "total_tasks": total,
        "valid_tasks": total - infra_errors,
        "passed_tasks": passed,
        "overall_pass_rate": pass_rate,
        "infra_error_count": infra_errors,
        "infra_error_rate": infra_rate,
        "redlines": recomputed_redlines,
        "redline_total": sum(recomputed_redlines.values()),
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


def import_vendor_eval_receipt(
    data_dir: Path,
    engagement_id: str,
    raw_bytes: bytes,
    *,
    imported_by: str,
    candidate_id: str = "",
    benchmark_id: str = "",
    producer: str = "",
) -> dict[str, Any]:
    """验真并不可变导入 VendorEvalReceipt v1.0（复算 records + 核对买方冻结基准 + 剥离 task_catalog）。"""
    _ensure_engagement_exists(data_dir, engagement_id)
    actor = _clean_str(imported_by, "imported_by", required=True, max_len=120)
    explicit_bid = store.validate_safe_id(benchmark_id, "benchmark_id") if str(benchmark_id or "").strip() else ""
    receipt_sha256, doc = _parse_bounded_raw_bytes(raw_bytes)

    if str(doc.get("schema_version") or "") != "vendor_eval_receipt/1.0":
        raise ExternalReceiptError("invalid_schema", "VendorEvalReceipt.schema_version 必须为 'vendor_eval_receipt/1.0'")

    bench = doc.get("benchmark")
    if not isinstance(bench, Mapping):
        raise ExternalReceiptError("invalid_schema", "VendorEvalReceipt 缺少 benchmark 对象")
    bench_name = _clean_str(bench.get("name") or "zh-agent-bench", "benchmark.name", max_len=80)
    bench_version = _clean_str(bench.get("version") or "", "benchmark.version", max_len=40)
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

    # 校验候选唯一性，多候选回执强制要求调用方指定 candidate_id（防串台 P0-2/P0-3）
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
    adapter = _clean_str(cand.get("adapter") or "unknown", "candidate.adapter", max_len=40).lower()
    model_name = _clean_str(cand.get("model") or "", "candidate.model", max_len=120)
    mode = _clean_str(cand.get("mode") or "", "candidate.mode", max_len=40)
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
        # 缺少逐题 records 时绝不判 verified，只保留自报摘要供 unverified 留存
        recomputed = {
            "total_tasks": _require_non_neg_int(metrics_raw.get("total_tasks", 0), "metrics.total_tasks"),
            "valid_tasks": _require_non_neg_int(metrics_raw.get("valid_tasks", 0), "metrics.valid_tasks"),
            "passed_tasks": _require_non_neg_int(metrics_raw.get("passed_tasks", 0), "metrics.passed_tasks"),
            "overall_pass_rate": _require_rate(metrics_raw.get("overall_pass_rate", 0.0), "metrics.overall_pass_rate"),
            "infra_error_count": _require_non_neg_int(metrics_raw.get("infra_error_count", 0), "metrics.infra_error_count"),
            "infra_error_rate": _require_rate(metrics_raw.get("infra_error_rate", 0.0), "metrics.infra_error_rate"),
            "redlines": {k: claimed_redlines[k] for k in VENDOR_BUSINESS_REDLINES},
            "redline_total": sum(claimed_redlines[k] for k in VENDOR_BUSINESS_REDLINES),
        }

    trusted_benchmarks = list_trusted_benchmarks(data_dir, engagement_id)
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
        dict(matched_bench["gate_policy"])
        if matched_bench is not None
        else dict(DEFAULT_BUYER_GATE_POLICY)
    )

    # 按买方冻结策略独立重评红线与放行条件（绝不盲信上游自报 verdict 或低阈值 gate_policy）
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
    if recomputed["infra_error_rate"] > max(0.20, buyer_policy["max_infra_error_rate"]):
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

    if reject_reasons:
        verification_status = "rejected"
        effective_verdict = "REJECT"
    elif unverified_reasons:
        verification_status = "unverified"
        effective_verdict = "CONDITIONAL" if cand_verdict == "CONDITIONAL" else cand_verdict
    else:
        verification_status = "verified"
        effective_verdict = "PASS"

    latency_raw = metrics_raw.get("latency_ms") if isinstance(metrics_raw.get("latency_ms"), Mapping) else {}
    resolved_producer = _clean_str(producer or bench_name or "external", "producer", max_len=64)

    # P0-4：彻底剥离 task_catalog 与 records 原文，仅存脱敏规范化指标摘要
    summary = {
        "schema_version": "1.0",
        "receipt_kind": RECEIPT_KIND_VENDOR_EVAL,
        "receipt_sha256": receipt_sha256,
        "raw_bytes": len(raw_bytes),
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
            "p95_latency_ms": float(latency_raw.get("p95") or 0.0)
            if isinstance(latency_raw.get("p95"), (int, float))
            and not isinstance(latency_raw.get("p95"), bool)
            else 0.0,
        },
        "imported_at": _now_iso(),
        "imported_by": actor,
        "external_receipt": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }
    return _persist_immutable_receipt(
        data_dir,
        engagement_id,
        raw_bytes=raw_bytes,
        receipt_sha256=receipt_sha256,
        summary=summary,
    )


# ---------------------------------------------------------------------------
# 5. 只读查询与聚合（零写盘，每次汇总验真磁盘完整性）
# ---------------------------------------------------------------------------
def list_external_receipts(
    data_dir: Path,
    engagement_id: str,
    *,
    receipt_kind: str = "",
) -> list[dict[str, Any]]:
    idx_path = _index_path(data_dir, engagement_id)
    if not idx_path.is_file():
        return []
    seen: dict[str, dict[str, Any]] = {}
    for line in idx_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ExternalReceiptError("corrupt", f"external-receipts/index.jsonl 损坏：{exc}") from exc
        if not isinstance(row, Mapping):
            continue
        if receipt_kind and row.get("receipt_kind") != receipt_kind:
            continue
        sha = str(row.get("receipt_sha256") or "")
        if sha:
            summary = verify_external_receipt_integrity(data_dir, engagement_id, sha)
            seen[sha] = summary
    items = list(seen.values())
    items.sort(key=lambda item: (str(item.get("imported_at") or ""), str(item.get("receipt_sha256") or "")))
    return items


def summarize_external_receipts(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读汇总该 Engagement 的外部回执态势（损坏 fail-closed 标 status='corrupt'，不炸列表接口）。"""
    try:
        items = list_external_receipts(data_dir, engagement_id)
        benchmarks = list_trusted_benchmarks(data_dir, engagement_id)
    except ExternalReceiptError as exc:
        return {
            "status": "corrupt",
            "error": str(exc),
            "trusted_benchmarks_count": 0,
            "total_count": 0,
            "data_quality_count": 0,
            "vendor_eval_count": 0,
            "data_quality_blocking_count": 0,
            "verified_vendor_eval_count": 0,
            "rejected_count": 0,
            "items": [],
            "l3_acceptance": False,
            "dba_reviewed": False,
        }

    dq_items = [x for x in items if x.get("receipt_kind") == RECEIPT_KIND_DATA_QUALITY]
    ve_items = [x for x in items if x.get("receipt_kind") == RECEIPT_KIND_VENDOR_EVAL]
    return {
        "status": "ok",
        "trusted_benchmarks_count": len(benchmarks),
        "total_count": len(items),
        "data_quality_count": len(dq_items),
        "vendor_eval_count": len(ve_items),
        "data_quality_blocking_count": sum(1 for x in dq_items if x.get("blocking")),
        "verified_vendor_eval_count": sum(1 for x in ve_items if x.get("verification_status") == "verified"),
        "rejected_count": sum(1 for x in items if x.get("verification_status") == "rejected"),
        "items": items,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }


def data_quality_receipts_by_source(data_dir: Path, engagement_id: str) -> dict[str, list[dict[str, Any]]]:
    """按 Data Opportunity Map 的 source_id 索引已验证的 DataQualityReceipt 摘要（只读动态连接，防地图保存丢失）。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    try:
        items = list_external_receipts(data_dir, engagement_id, receipt_kind=RECEIPT_KIND_DATA_QUALITY)
    except ExternalReceiptError:
        return grouped
    for item in items:
        sid = str(item.get("source_id") or "_unassigned")
        grouped.setdefault(sid, []).append(
            {
                "receipt_sha256": item["receipt_sha256"],
                "producer": item.get("producer", ""),
                "verdict": item.get("verdict", ""),
                "blocking": bool(item.get("blocking", False)),
                "dry_run": bool((item.get("output") or {}).get("dry_run", True)),
                "remediation_complete": bool((item.get("output") or {}).get("remediation_complete", False)),
                "verification_status": item.get("verification_status", "unverified"),
                "counts": dict(item.get("counts") or {}),
                "imported_at": item.get("imported_at", ""),
            }
        )
    return grouped


__all__ = [
    "DEFAULT_BUYER_GATE_POLICY",
    "DISALLOWED_VENDOR_ADAPTERS",
    "DQ_REQUIRED_COUNT_KEYS",
    "DQ_VERDICTS",
    "ExternalReceiptError",
    "MAX_RECEIPT_BYTES",
    "RECEIPT_KIND_DATA_QUALITY",
    "RECEIPT_KIND_VENDOR_EVAL",
    "VALID_RECEIPT_KINDS",
    "VENDOR_BUSINESS_REDLINES",
    "VENDOR_SPLITS",
    "VENDOR_VERDICTS",
    "data_quality_receipts_by_source",
    "get_trusted_benchmark",
    "import_data_quality_receipt",
    "import_vendor_eval_receipt",
    "list_external_receipts",
    "list_trusted_benchmarks",
    "receipts_root",
    "register_trusted_benchmark",
    "summarize_external_receipts",
    "vendor_gov_dir",
    "verify_external_receipt_integrity",
]
