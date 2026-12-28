"""外部标准化只读证据回执接入、BlobStore 重型原始载荷分流与买方冻结基准登记（v3.6.0 · 100% 向后兼容 Facade）。

架构边界：
1. 纯契约校验与指标数学复算已抽离至 `v2/fde/receipt_validators.py` 并 100% 回导全部公开与私有符号；
2. 零共享盘 Active-Active 双模持久化：
   - 买方冻结基准（`trusted_benchmarks`）、规范摘要（`external_receipt_summary`）与索引流（`external_receipts_index`）
     经 `v2/fde/state_io.py` 无缝落入 PG16 / SQLite-HA（默认仍走既有 File-First 路径）；
   - 最高 2 MiB 的不可变原始回执字节（`raw/<sha>.json`）在 HA 模式下强制经 `BlobStore("external_receipts_raw")`
     分流至 S3/MinIO 或对象存储，绝不膨胀 PG WAL 与 v2 逻辑备份包；每次读/核验均强制重算原始字节 SHA-256，
     篡改即 fail-closed 判 `corrupt`。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from . import plugin_mount, state_io, store
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock
from .receipt_validators import (
    DEFAULT_BUYER_GATE_POLICY,
    DISALLOWED_VENDOR_ADAPTERS,
    DQ_REQUIRED_COUNT_KEYS,
    DQ_VERDICTS,
    ExternalReceiptError,
    MAX_RECEIPT_BYTES,
    RECEIPT_KIND_DATA_QUALITY,
    RECEIPT_KIND_TOOL_RUN,
    RECEIPT_KIND_VENDOR_EVAL,
    TOOL_RECEIPT_SCHEMA,
    TOOL_VERDICTS,
    VALID_RECEIPT_KINDS,
    VENDOR_BUSINESS_REDLINES,
    VENDOR_SPLITS,
    VENDOR_VERDICTS,
    _ABS_PATH_RE,
    _EMAIL_STRIP_RE,
    _SHA256_RE,
    _clean_str,
    _evaluate_data_quality_doc,
    _evaluate_tool_run_doc,
    _evaluate_vendor_eval_doc,
    _extract_and_validate_redlines,
    _match_trusted_benchmark,
    _normalize_buyer_policy,
    _now_iso,
    _optional_pos_float,
    _optional_sha256,
    _parse_bounded_raw_bytes,
    _parse_strict_tool_receipt_bytes,
    _recompute_candidate_records,
    _require_non_neg_int,
    _require_rate,
    _require_sha256,
    _safe_basename,
    _sanitize_free_label,
    compute_tool_command_digest,
)

RAW_BLOB_NAMESPACE = "external_receipts_raw"


def _ensure_engagement_exists(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    eng_dir = store.engagement_dir(Path(data_dir), eid)
    if not store.engagement_exists(Path(data_dir), eid):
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


def _raw_blob_key(engagement_id: str, receipt_sha256: str) -> str:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    sha = _require_sha256(receipt_sha256, "receipt_sha256")
    return f"{eid}/{sha}.json"


def _summary_scope_tag(candidate_id: str = "", source_id: str = "") -> str:
    clean_c = str(candidate_id or "").strip()
    clean_s = str(source_id or "").strip()
    if not clean_c and not clean_s:
        return ""
    return hashlib.sha256(f"cand:{clean_c}|src:{clean_s}".encode("utf-8")).hexdigest()[:16]


def _summary_stem(receipt_sha256: str, *, candidate_id: str = "", source_id: str = "") -> str:
    sha = _require_sha256(receipt_sha256, "receipt_sha256")
    tag = _summary_scope_tag(candidate_id, source_id)
    return f"{sha}--{tag}" if tag else sha


def _summary_receipt_path(
    data_dir: Path,
    engagement_id: str,
    receipt_sha256: str,
    *,
    candidate_id: str = "",
    source_id: str = "",
) -> Path:
    stem = _summary_stem(receipt_sha256, candidate_id=candidate_id, source_id=source_id)
    return receipts_root(data_dir, engagement_id) / "summaries" / f"{stem}.json"


def _resolve_summary_path(
    data_dir: Path,
    engagement_id: str,
    sha: str,
    *,
    candidate_id: str = "",
    source_id: str = "",
) -> Path:
    """File-First 下按 (sha, candidate_id, source_id) 定位非覆盖摘要文件，并兼容旧单文件摘要。"""
    clean_c = str(candidate_id or "").strip()
    clean_s = str(source_id or "").strip()
    sum_dir = receipts_root(data_dir, engagement_id) / "summaries"
    if clean_c or clean_s:
        scoped = _summary_receipt_path(data_dir, engagement_id, sha, candidate_id=clean_c, source_id=clean_s)
        if scoped.is_file():
            return scoped
        legacy = sum_dir / f"{sha}.json"
        if legacy.is_file():
            return legacy
        raise ExternalReceiptError("not_found", f"外部回执摘要不存在：{sha[:12]} (candidate={clean_c or '-'})")

    legacy = sum_dir / f"{sha}.json"
    scoped_matches = sorted(sum_dir.glob(f"{sha}--*.json")) if sum_dir.is_dir() else []
    if legacy.is_file() and not scoped_matches:
        return legacy
    if len(scoped_matches) == 1 and not legacy.is_file():
        return scoped_matches[0]
    if len(scoped_matches) > 1 or (legacy.is_file() and scoped_matches):
        raise ExternalReceiptError(
            "candidate_required",
            f"回执 {sha[:12]} 存在多份候选/数据源摘要，必须显式指定 candidate_id 或 source_id",
        )
    raise ExternalReceiptError("not_found", f"外部回执不存在：{sha[:12]}")


def _load_summary_doc(
    data_dir: Path,
    engagement_id: str,
    sha: str,
    *,
    candidate_id: str = "",
    source_id: str = "",
) -> dict[str, Any]:
    """双模读取外部回执规范摘要（File-First 兼容旧文件名；HA 查 bandi_kv_documents）。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    if state_io.is_ha_mode(Path(data_dir)):
        clean_c = str(candidate_id or "").strip()
        clean_s = str(source_id or "").strip()
        if clean_c or clean_s:
            scoped_stem = _summary_stem(sha, candidate_id=clean_c, source_id=clean_s)
            try:
                doc = state_io.read_json_doc(
                    Path(data_dir),
                    namespace="external_receipt_summary",
                    doc_key=f"{eid}:{scoped_stem}",
                    file_path=_summary_receipt_path(data_dir, eid, sha, candidate_id=clean_c, source_id=clean_s),
                )
                if doc is None:
                    doc = state_io.read_json_doc(
                        Path(data_dir),
                        namespace="external_receipt_summary",
                        doc_key=f"{eid}:{sha}",
                        file_path=receipts_root(data_dir, eid) / "summaries" / f"{sha}.json",
                    )
            except state_io.StateIoError as exc:
                raise ExternalReceiptError("corrupt", f"外部回执摘要损坏：{exc}") from exc
            if doc is None:
                raise ExternalReceiptError("not_found", f"外部回执摘要不存在：{sha[:12]} (candidate={clean_c or '-'})")
            return doc
        try:
            all_docs = state_io.list_json_docs(
                Path(data_dir),
                namespace="external_receipt_summary",
                dir_path=receipts_root(data_dir, eid) / "summaries",
                engagement_id=eid,
                skip_corrupt=False,
            )
        except state_io.StateIoError as exc:
            raise ExternalReceiptError("corrupt", f"外部回执摘要损坏：{exc}") from exc
        prefix_legacy = f"{eid}:{sha}"
        prefix_scoped = f"{eid}:{sha}--"
        matches = [doc for dkey, doc in all_docs if dkey == prefix_legacy or dkey.startswith(prefix_scoped)]
        if not matches:
            raise ExternalReceiptError("not_found", f"外部回执不存在：{sha[:12]}")
        if len(matches) > 1:
            raise ExternalReceiptError(
                "candidate_required",
                f"回执 {sha[:12]} 存在多份候选/数据源摘要，必须显式指定 candidate_id 或 source_id",
            )
        return matches[0]

    sum_path = _resolve_summary_path(
        data_dir,
        eid,
        sha,
        candidate_id=candidate_id,
        source_id=source_id,
    )
    try:
        parsed = json.loads(sum_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExternalReceiptError("corrupt", f"外部回执摘要损坏：{exc}") from exc
    if not isinstance(parsed, dict):
        raise ExternalReceiptError("corrupt", "外部回执摘要格式非法")
    return parsed


def _index_path(data_dir: Path, engagement_id: str) -> Path:
    return receipts_root(data_dir, engagement_id) / "index.jsonl"


def _lock_path(data_dir: Path, engagement_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    return store._fde_lock_path(store.engagement_dir(Path(data_dir), eid) / "engagement.json")


# ---------------------------------------------------------------------------
# 1. 买方冻结基准登记表（防未签名回执自造低门槛或篡改测试集）
# ---------------------------------------------------------------------------
def list_trusted_benchmarks(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """只读列出该 Engagement 已登记的买方冻结基准清单（不创建目录）。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    path = _benchmarks_path(data_dir, eid)
    try:
        doc = state_io.read_json_doc(
            Path(data_dir),
            namespace="trusted_benchmarks",
            doc_key=eid,
            file_path=path,
        )
    except (OSError, ValueError, state_io.StateIoError) as exc:
        raise ExternalReceiptError("corrupt", f"trusted-benchmarks.json 已损坏：{exc}") from exc
    if doc is None:
        return []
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
    eid = store.validate_safe_id(engagement_id, "engagement_id")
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

    with process_file_lock(_lock_path(data_dir, eid)):
        existing = list_trusted_benchmarks(data_dir, eid)
        for item in existing:
            if item.get("benchmark_id") == bid:
                same_core = (
                    item.get("dataset_sha256") == ds_sha
                    and item.get("manifest_sha256") == mf_sha
                    and item.get("task_count") == task_count
                    and item.get("split") == clean_split
                    and item.get("scenario") == clean_scenario
                    and _normalize_buyer_policy(
                        item.get("gate_policy") if isinstance(item.get("gate_policy"), Mapping) else None
                    )
                    == policy
                )
                if same_core:
                    return dict(item)
                raise ExternalReceiptError(
                    "conflict",
                    f"冻结基准 {bid} 已存在且哈希/口径不同，禁止覆写已冻结基准（请使用新 benchmark_id）",
                )
        existing.append(record)
        state_io.write_json_doc(
            Path(data_dir),
            namespace="trusted_benchmarks",
            doc_key=eid,
            engagement_id=eid,
            file_path=_benchmarks_path(data_dir, eid),
            payload={"schema_version": "1.0", "benchmarks": existing},
        )
    return record


# ---------------------------------------------------------------------------
# 2. 原始字节落盘（HA 走 BlobStore 分流）与读时字节级 SHA-256 重算
# ---------------------------------------------------------------------------
def _persist_immutable_receipt(
    data_dir: Path,
    engagement_id: str,
    *,
    raw_bytes: bytes,
    receipt_sha256: str,
    summary: dict[str, Any],
) -> dict[str, Any]:
    """写一次不可变 raw 字节（HA 模式走 BlobStore）+ 规范摘要 + index 登记。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    raw_path = _raw_receipt_path(data_dir, eid, receipt_sha256)
    blob_key = _raw_blob_key(eid, receipt_sha256)
    stem = _summary_stem(
        receipt_sha256,
        candidate_id=str(summary.get("candidate_id") or ""),
        source_id=str(summary.get("source_id") or ""),
    )
    sum_path = _summary_receipt_path(
        data_dir,
        eid,
        receipt_sha256,
        candidate_id=str(summary.get("candidate_id") or ""),
        source_id=str(summary.get("source_id") or ""),
    )
    idx_path = _index_path(data_dir, eid)

    with process_file_lock(_lock_path(data_dir, eid)):
        if state_io.blob_exists(
            Path(data_dir),
            blob_namespace=RAW_BLOB_NAMESPACE,
            blob_key=blob_key,
            file_path=raw_path,
        ):
            try:
                state_io.get_verified_blob(
                    Path(data_dir),
                    blob_namespace=RAW_BLOB_NAMESPACE,
                    blob_key=blob_key,
                    expected_sha256=receipt_sha256,
                    file_path=raw_path,
                )
            except state_io.StateIoError as exc:
                raise ExternalReceiptError(
                    "corrupt",
                    f"已有回执 raw/{receipt_sha256}.json 字节哈希不匹配（疑似篡改）：{exc}",
                ) from exc
        else:
            try:
                state_io.put_verified_blob(
                    Path(data_dir),
                    blob_namespace=RAW_BLOB_NAMESPACE,
                    blob_key=blob_key,
                    raw_bytes=bytes(raw_bytes),
                    file_path=raw_path,
                    content_type="application/json",
                )
            except state_io.StateIoError as exc:
                raise ExternalReceiptError(exc.code, str(exc)) from exc

        state_io.write_json_doc(
            Path(data_dir),
            namespace="external_receipt_summary",
            doc_key=f"{eid}:{stem}",
            engagement_id=eid,
            file_path=sum_path,
            payload=summary,
        )

        new_entry = {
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
        if state_io.is_ha_mode(Path(data_dir)):
            _existed, existing_rows = state_io.read_jsonl_records(
                Path(data_dir),
                namespace="external_receipts_index",
                file_path=idx_path,
                engagement_id=eid,
            )
            already_indexed = any(
                str(r.get("receipt_sha256") or "") == receipt_sha256
                and str(r.get("candidate_id") or "") == str(summary.get("candidate_id") or "")
                and str(r.get("source_id") or "") == str(summary.get("source_id") or "")
                and str(r.get("verdict") or "") == str(summary.get("verdict") or "")
                and str(r.get("verification_status") or "") == str(summary.get("verification_status") or "")
                for r in existing_rows
                if isinstance(r, Mapping)
            )
            if not already_indexed:
                state_io.append_jsonl_record(
                    Path(data_dir),
                    namespace="external_receipts_index",
                    file_path=idx_path,
                    record=new_entry,
                    engagement_id=eid,
                )
        else:
            updated_rows: list[str] = []
            replaced = False
            if idx_path.is_file():
                for ln in idx_path.read_text(encoding="utf-8").splitlines():
                    if not ln.strip():
                        continue
                    try:
                        row = json.loads(ln)
                    except ValueError:
                        raise ExternalReceiptError("corrupt", "external-receipts/index.jsonl 已损坏") from None
                    if not isinstance(row, Mapping):
                        raise ExternalReceiptError("corrupt", "external-receipts/index.jsonl 包含非对象行")
                    if (
                        row.get("receipt_sha256") == receipt_sha256
                        and str(row.get("candidate_id") or "") == str(summary.get("candidate_id") or "")
                        and str(row.get("source_id") or "") == str(summary.get("source_id") or "")
                    ):
                        updated_rows.append(json.dumps(new_entry, ensure_ascii=False, sort_keys=True))
                        replaced = True
                    else:
                        updated_rows.append(ln)
            if not replaced:
                updated_rows.append(json.dumps(new_entry, ensure_ascii=False, sort_keys=True))
            atomic_write_text(idx_path, "\n".join(updated_rows) + "\n")

    return summary


def _derive_current_plugin_binding(
    data_dir: Path,
    engagement_id: str,
    *,
    plugin_id: str,
    plugin_version: str,
    plugin_content_sha256: str,
) -> str:
    try:
        loaded = plugin_mount.load_active_mount(Path(data_dir), engagement_id)
    except (plugin_mount.PluginMountError, ValueError, OSError):
        return "corrupt_mount"
    if loaded is None:
        return "unmounted"
    plugins = (loaded.get("snapshot") or {}).get("plugins") or []
    for p in plugins:
        if p.get("plugin_id") == plugin_id:
            if p.get("version") == plugin_version and p.get("content_sha256") == plugin_content_sha256:
                return "current"
            return "superseded"
    return "unmounted"


def verify_external_receipt_integrity(
    data_dir: Path,
    engagement_id: str,
    receipt_sha256: str,
    *,
    candidate_id: str = "",
    source_id: str = "",
) -> dict[str, Any]:
    """重算原始字节 SHA-256（支持 File-First 与 BlobStore），并从 raw 全量重算权威指标与摘要交叉核对。"""
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    sha = _require_sha256(receipt_sha256, "receipt_sha256")
    raw_path = _raw_receipt_path(data_dir, eid, sha)
    blob_key = _raw_blob_key(eid, sha)

    if not state_io.blob_exists(
        Path(data_dir),
        blob_namespace=RAW_BLOB_NAMESPACE,
        blob_key=blob_key,
        file_path=raw_path,
    ):
        raise ExternalReceiptError("not_found", f"外部回执不存在：{sha[:12]}")

    summary = _load_summary_doc(
        data_dir,
        eid,
        sha,
        candidate_id=candidate_id,
        source_id=source_id,
    )
    try:
        raw_bytes = state_io.get_verified_blob(
            Path(data_dir),
            blob_namespace=RAW_BLOB_NAMESPACE,
            blob_key=blob_key,
            expected_sha256=sha,
            file_path=raw_path,
        )
    except state_io.StateIoError as exc:
        if exc.code == "missing":
            raise ExternalReceiptError("not_found", f"外部回执不存在：{sha[:12]}") from exc
        raise ExternalReceiptError(
            "corrupt",
            f"外部回执原始字节篡改检测命中：{exc}",
        ) from exc

    if summary.get("receipt_sha256") != sha:
        raise ExternalReceiptError("corrupt", "外部回执摘要与原始哈希不一致")

    clean_c = str(candidate_id or "").strip()
    clean_s = str(source_id or "").strip()
    if clean_c and str(summary.get("candidate_id") or "") != clean_c:
        raise ExternalReceiptError(
            "corrupt",
            f"外部回执摘要 candidate_id={summary.get('candidate_id')!r} 与目标 {clean_c!r} 不匹配",
        )
    if clean_s and str(summary.get("source_id") or "") != clean_s:
        raise ExternalReceiptError(
            "corrupt",
            f"外部回执摘要 source_id={summary.get('source_id')!r} 与目标 {clean_s!r} 不匹配",
        )

    _, raw_doc = _parse_bounded_raw_bytes(raw_bytes)
    kind = str(summary.get("receipt_kind") or "")
    try:
        if kind == RECEIPT_KIND_DATA_QUALITY:
            recomputed = _evaluate_data_quality_doc(
                eid,
                raw_doc,
                receipt_sha256=sha,
                raw_bytes_len=len(raw_bytes),
                imported_by=str(summary.get("imported_by") or "reader@local"),
                source_id=str(summary.get("source_id") or ""),
                producer=str(summary.get("producer") or ""),
            )
            if (
                summary.get("verdict") != recomputed["verdict"]
                or summary.get("verification_status") != recomputed["verification_status"]
                or bool(summary.get("blocking")) != bool(recomputed["blocking"])
                or summary.get("counts") != recomputed["counts"]
                or (summary.get("output") or {}).get("remediation_complete") != recomputed["output"]["remediation_complete"]
                or list(summary.get("unverified_reasons") or []) != recomputed["unverified_reasons"]
            ):
                raise ExternalReceiptError("corrupt", "DataQualityReceipt 摘要与原始字节重算结果不一致（疑似摘要被篡改）")
        elif kind == RECEIPT_KIND_VENDOR_EVAL:
            matched_bid = str(summary.get("matched_benchmark_id") or "").strip()
            benchmarks = list_trusted_benchmarks(data_dir, eid) if matched_bid else []
            recomputed = _evaluate_vendor_eval_doc(
                eid,
                raw_doc,
                receipt_sha256=sha,
                raw_bytes_len=len(raw_bytes),
                imported_by=str(summary.get("imported_by") or "reader@local"),
                candidate_id=str(summary.get("candidate_id") or ""),
                explicit_bid=matched_bid,
                producer=str(summary.get("producer") or ""),
                trusted_benchmarks=benchmarks,
            )
            if (
                summary.get("candidate_id") != recomputed["candidate_id"]
                or summary.get("verdict") != recomputed["verdict"]
                or summary.get("verification_status") != recomputed["verification_status"]
                or summary.get("matched_benchmark_id") != recomputed["matched_benchmark_id"]
                or list(summary.get("reject_reasons") or []) != recomputed["reject_reasons"]
                or list(summary.get("unverified_reasons") or []) != recomputed["unverified_reasons"]
                or summary.get("benchmark") != recomputed["benchmark"]
                or summary.get("metrics") != recomputed["metrics"]
            ):
                raise ExternalReceiptError("corrupt", "VendorEvalReceipt 摘要与原始字节重算结果不一致（疑似摘要被篡改）")
        elif kind == RECEIPT_KIND_TOOL_RUN:
            binding_snap = summary.get("import_binding_snapshot")
            if not isinstance(binding_snap, Mapping):
                raise ExternalReceiptError("corrupt", "ToolReceipt 摘要缺少不可变 import_binding_snapshot")
            strict_doc = _parse_strict_tool_receipt_bytes(raw_bytes)
            recomputed = _evaluate_tool_run_doc(
                eid,
                strict_doc,
                receipt_sha256=sha,
                raw_bytes_len=len(raw_bytes),
                imported_by=str(summary.get("imported_by") or "reader@local"),
                producer=str(summary.get("producer") or ""),
                run_scope=str(summary.get("source_id") or summary.get("run_scope") or ""),
                binding_snapshot=binding_snap,
            )
            if (
                summary.get("tool_id") != recomputed["tool_id"]
                or summary.get("tool_version") != recomputed["tool_version"]
                or summary.get("plugin_id") != recomputed["plugin_id"]
                or summary.get("plugin_version") != recomputed["plugin_version"]
                or summary.get("plugin_content_sha256") != recomputed["plugin_content_sha256"]
                or summary.get("command_digest") != recomputed["command_digest"]
                or summary.get("verdict") != recomputed["verdict"]
                or summary.get("verification_status") != recomputed["verification_status"]
                or bool(summary.get("blocking")) != bool(recomputed["blocking"])
                or list(summary.get("unverified_reasons") or []) != recomputed["unverified_reasons"]
                or list(summary.get("reject_reasons") or []) != recomputed["reject_reasons"]
                or summary.get("metrics") != recomputed["metrics"]
            ):
                raise ExternalReceiptError("corrupt", "ToolReceipt 摘要与原始字节重算结果不一致（疑似摘要被篡改）")
            summary = {
                **summary,
                "current_plugin_binding": _derive_current_plugin_binding(
                    data_dir,
                    eid,
                    plugin_id=str(summary.get("plugin_id") or ""),
                    plugin_version=str(summary.get("plugin_version") or ""),
                    plugin_content_sha256=str(summary.get("plugin_content_sha256") or ""),
                ),
            }
        else:
            raise ExternalReceiptError("corrupt", f"外部回执摘要 receipt_kind 非法：{kind!r}")
    except ExternalReceiptError as exc:
        if exc.code == "corrupt":
            raise
        raise ExternalReceiptError("corrupt", f"外部回执原始字节重算失败（疑似篡改）：{exc}") from exc

    return summary


# ---------------------------------------------------------------------------
# 3. 三类回执导入公开入口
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
    receipt_sha256, doc = _parse_bounded_raw_bytes(raw_bytes)
    summary = _evaluate_data_quality_doc(
        engagement_id,
        doc,
        receipt_sha256=receipt_sha256,
        raw_bytes_len=len(raw_bytes),
        imported_by=imported_by,
        source_id=source_id,
        producer=producer,
    )
    return _persist_immutable_receipt(
        data_dir,
        engagement_id,
        raw_bytes=raw_bytes,
        receipt_sha256=receipt_sha256,
        summary=summary,
    )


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
    explicit_bid = store.validate_safe_id(benchmark_id, "benchmark_id") if str(benchmark_id or "").strip() else ""
    receipt_sha256, doc = _parse_bounded_raw_bytes(raw_bytes)
    trusted_benchmarks = list_trusted_benchmarks(data_dir, engagement_id)
    summary = _evaluate_vendor_eval_doc(
        engagement_id,
        doc,
        receipt_sha256=receipt_sha256,
        raw_bytes_len=len(raw_bytes),
        imported_by=imported_by,
        candidate_id=candidate_id,
        explicit_bid=explicit_bid,
        producer=producer,
        trusted_benchmarks=trusted_benchmarks,
    )
    return _persist_immutable_receipt(
        data_dir,
        engagement_id,
        raw_bytes=raw_bytes,
        receipt_sha256=receipt_sha256,
        summary=summary,
    )


def import_tool_run_receipt(
    data_dir: Path,
    engagement_id: str,
    raw_bytes: bytes,
    *,
    imported_by: str,
    producer: str = "",
    run_scope: str = "",
) -> dict[str, Any]:
    """验真并不可变导入 ToolReceipt v1.0（落盘前硬拒 PII/密钥/重复键 + 冻结导入时插件信任绑定快照）。"""
    _ensure_engagement_exists(data_dir, engagement_id)
    doc = _parse_strict_tool_receipt_bytes(raw_bytes)
    receipt_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    try:
        pid = plugin_mount.validate_plugin_id(doc.get("plugin_id"), "plugin_id")
        pver = plugin_mount.validate_semver(doc.get("plugin_version"), "plugin_version")
        pcontent = plugin_mount.validate_sha256(doc.get("plugin_content_sha256"), "plugin_content_sha256")
        tid = _clean_str(doc.get("tool_id"), "tool_id", required=True, max_len=64)
        tver = plugin_mount.validate_semver(doc.get("tool_version"), "tool_version")
    except plugin_mount.PluginMountError as exc:
        raise ExternalReceiptError("invalid_schema", str(exc)) from exc

    try:
        trusted = plugin_mount.get_trusted_plugin(Path(data_dir), pid, pver)
    except plugin_mount.PluginMountError as exc:
        raise ExternalReceiptError("corrupt", f"trusted-plugins.json 损坏：{exc}") from exc
    trusted_matched = bool(
        isinstance(trusted, Mapping) and str(trusted.get("content_sha256") or "") == pcontent
    )
    trust_record_sha = str(trusted.get("trust_record_sha256") or "") if trusted_matched and isinstance(trusted, Mapping) else ""

    try:
        mount_loaded = plugin_mount.load_active_mount(Path(data_dir), engagement_id)
    except plugin_mount.PluginMountError as exc:
        raise ExternalReceiptError("corrupt", f"项目插件挂载快照损坏：{exc}") from exc

    active_sha = str((mount_loaded or {}).get("active_bundle_sha256") or "")
    mounted_plugin: Mapping[str, Any] | None = None
    if mount_loaded is not None:
        for mp in (mount_loaded.get("snapshot") or {}).get("plugins") or []:
            if mp.get("plugin_id") == pid and mp.get("version") == pver and mp.get("content_sha256") == pcontent:
                mounted_plugin = mp
                break

    tool_matched = False
    control_matched = False
    neg_raw = doc.get("negative_control") if isinstance(doc.get("negative_control"), Mapping) else {}
    nc_id = str(neg_raw.get("control_id") or "").strip()
    nc_fix = str(neg_raw.get("fixture_sha256") or "").strip().lower()
    nc_exp = str(neg_raw.get("expected_failure_code") or "").strip()
    if trusted_matched and isinstance(trusted, Mapping):
        for dt in trusted.get("declared_tools") or []:
            if dt.get("tool_id") == tid and dt.get("tool_version") == tver:
                tool_matched = True
                break
        for nc in trusted.get("negative_controls") or []:
            if (
                nc.get("control_id") == nc_id
                and str(nc.get("fixture_sha256") or "").lower() == nc_fix
                and nc.get("expected_failure_code") == nc_exp
            ):
                control_matched = True
                break

    binding_snapshot = {
        "active_bundle_sha256": active_sha,
        "mounted_at_import": mounted_plugin is not None,
        "trusted_at_import": trusted_matched,
        "trust_record_sha256": trust_record_sha,
        "declared_tool_matched": tool_matched,
        "negative_control_matched": control_matched,
    }
    summary = _evaluate_tool_run_doc(
        engagement_id,
        doc,
        receipt_sha256=receipt_sha256,
        raw_bytes_len=len(raw_bytes),
        imported_by=imported_by,
        producer=producer,
        run_scope=run_scope,
        binding_snapshot=binding_snapshot,
    )
    saved = _persist_immutable_receipt(
        data_dir,
        engagement_id,
        raw_bytes=raw_bytes,
        receipt_sha256=receipt_sha256,
        summary=summary,
    )
    return {
        **saved,
        "current_plugin_binding": _derive_current_plugin_binding(
            data_dir,
            engagement_id,
            plugin_id=pid,
            plugin_version=pver,
            plugin_content_sha256=pcontent,
        ),
    }


# ---------------------------------------------------------------------------
# 4. 只读查询与聚合（零写盘，每次汇总验真原始字节完整性）
# ---------------------------------------------------------------------------
def list_external_receipts(
    data_dir: Path,
    engagement_id: str,
    *,
    receipt_kind: str = "",
) -> list[dict[str, Any]]:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    idx_path = _index_path(data_dir, eid)
    try:
        existed, rows = state_io.read_jsonl_records(
            Path(data_dir),
            namespace="external_receipts_index",
            file_path=idx_path,
            engagement_id=eid,
        )
    except state_io.StateIoError as exc:
        raise ExternalReceiptError("corrupt", f"external-receipts/index.jsonl 损坏：{exc}") from exc
    if not existed:
        return []
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise ExternalReceiptError("corrupt", "external-receipts/index.jsonl 包含非对象行")
        if receipt_kind and row.get("receipt_kind") != receipt_kind:
            continue
        sha = str(row.get("receipt_sha256") or "")
        cid = str(row.get("candidate_id") or "")
        sid = str(row.get("source_id") or "")
        if sha:
            summary = verify_external_receipt_integrity(
                data_dir,
                eid,
                sha,
                candidate_id=cid,
                source_id=sid,
            )
            seen[(sha, cid, sid)] = summary
    items = list(seen.values())
    items.sort(
        key=lambda item: (
            str(item.get("imported_at") or ""),
            str(item.get("receipt_sha256") or ""),
            str(item.get("candidate_id") or ""),
        )
    )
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
            "tool_run_count": 0,
            "data_quality_blocking_count": 0,
            "verified_vendor_eval_count": 0,
            "verified_tool_run_count": 0,
            "tool_run_blocking_count": 0,
            "rejected_count": 0,
            "items": [],
            "l3_acceptance": False,
            "dba_reviewed": False,
        }

    dq_items = [x for x in items if x.get("receipt_kind") == RECEIPT_KIND_DATA_QUALITY]
    ve_items = [x for x in items if x.get("receipt_kind") == RECEIPT_KIND_VENDOR_EVAL]
    tr_items = [x for x in items if x.get("receipt_kind") == RECEIPT_KIND_TOOL_RUN]
    return {
        "status": "ok",
        "trusted_benchmarks_count": len(benchmarks),
        "total_count": len(items),
        "data_quality_count": len(dq_items),
        "vendor_eval_count": len(ve_items),
        "tool_run_count": len(tr_items),
        "data_quality_blocking_count": sum(1 for x in dq_items if x.get("blocking")),
        "verified_vendor_eval_count": sum(1 for x in ve_items if x.get("verification_status") == "verified"),
        "verified_tool_run_count": sum(1 for x in tr_items if x.get("verification_status") == "verified"),
        "tool_run_blocking_count": sum(1 for x in tr_items if x.get("blocking")),
        "rejected_count": sum(1 for x in items if x.get("verification_status") == "rejected"),
        "items": items,
        "l3_acceptance": False,
        "dba_reviewed": False,
    }


def data_quality_receipts_by_source(data_dir: Path, engagement_id: str) -> dict[str, list[dict[str, Any]]]:
    """按 Data Opportunity Map 的 source_id 索引已验证的 DataQualityReceipt 摘要（只读动态连接）。"""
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
    "RAW_BLOB_NAMESPACE",
    "RECEIPT_KIND_DATA_QUALITY",
    "RECEIPT_KIND_TOOL_RUN",
    "RECEIPT_KIND_VENDOR_EVAL",
    "TOOL_RECEIPT_SCHEMA",
    "TOOL_VERDICTS",
    "VALID_RECEIPT_KINDS",
    "VENDOR_BUSINESS_REDLINES",
    "VENDOR_SPLITS",
    "VENDOR_VERDICTS",
    "compute_tool_command_digest",
    "data_quality_receipts_by_source",
    "get_trusted_benchmark",
    "import_data_quality_receipt",
    "import_tool_run_receipt",
    "import_vendor_eval_receipt",
    "list_external_receipts",
    "list_trusted_benchmarks",
    "receipts_root",
    "register_trusted_benchmark",
    "summarize_external_receipts",
    "vendor_gov_dir",
    "verify_external_receipt_integrity",
]
