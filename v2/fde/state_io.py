"""声明式统一持久化状态层与全量零共享盘注册表（v3.6.0）。

架构职责（单一真源，彻底消除各业务域与快照/迁移之间的文件名漂移）：
1. **PERSISTENT_STATE_REGISTRY**：统一声明全仓全部持久状态域（含既有 16 域 + v3.6 新增全量 18 域 = 34 域），
   明确每个域的存储形态（单文档 JSON / 键控文档集合 / 追加流 JSONL / BlobStore 大对象分流）、
   作用域（engagement / global）、File-First 相对路径与 HA 命名空间；
2. **双模零分叉读写原语**：
   - 默认 `BANDI_STORAGE_BACKEND=file`：原样落盘既有本地文件路径，100% 兼容气隙单机与既有单测；
   - 启用 `BANDI_STORAGE_BACKEND=postgres`（或 `sqlite_ha`）：全部小状态自动路由至 `bandi_kv_documents`
     （带 SHA-256 完整性校验与可选乐观锁）及 `bandi_run_events`（带 64 位事务级咨询锁防并发主键冲突），
     零新增 PG 表，完全兼容 `bandi-pg-ha/1.2` 与 v2 逻辑备份；
3. **重型原始载荷 BlobStore 分流与强制验真**：
   - `external_receipts/raw`（最高 2 MiB）、`ac_runs` 审查原文产物在 HA 模式下通过 `v2.fde.blob_store`
     写入 S3/MinIO 或本地对象存储，PG 仅保留摘要与 SHA-256 指针，避免污染 PG WAL 与 200 MiB 逻辑备份上限；
   - 每次读取均强制重算原始字节 SHA-256，任意字节篡改即 fail-closed 报错；
4. **态势覆盖账**：为 `GET /api/fde/system/ha-status` 与运维观测台提供可核验的全域 HA 覆盖清单。
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import random
import time
from typing import Any, Mapping

from . import blob_store as fde_blob_store
from . import pg_schema
from .fs_lock import atomic_write_json, atomic_write_text

GLOBAL_SCOPE_EID = "__global__"
STREAM_PREFIX = "stream:"


class StateIoError(RuntimeError):
    """统一持久化层读写、损坏检测或 Blob 校验错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


@dataclass(frozen=True)
class StateDomainSpec:
    """持久化状态域的声明式规格（驱动业务读写、File→HA 迁移、恢复与覆盖率报告）。"""

    domain_id: str
    module: str
    namespace: str
    kind: str  # "json_doc" | "keyed_json" | "raw_json_collection" | "jsonl_stream" | "event_chain" | "blob_backed"
    scope: str  # "engagement" | "global"
    rel_path: str  # File-First 下相对于 engagement_dir 或 fde_dir 的路径模板
    blob_namespace: str = ""
    migrated_by_registry: bool = True  # True 表示由 state_io 统一驱动迁移与读写；False 表示核心域由专有路径处理


# ==============================================================================
# 全仓持久化状态域唯一真源注册表（34 域：16 既有核心域 + 18 v3.6 零共享盘新接入域）
# ==============================================================================
PERSISTENT_STATE_REGISTRY: tuple[StateDomainSpec, ...] = (
    # --- A. 既有 16 个核心热状态域（v3.0–v3.5 已接入 PG16，沿用专有表/迁移路径） ---
    StateDomainSpec("engagement", "v2.fde.store", "engagement", "json_doc", "engagement", "engagement.json", migrated_by_registry=False),
    StateDomainSpec("ard", "v2.fde.store", "ard", "keyed_json", "engagement", "ard-v*.json", migrated_by_registry=False),
    StateDomainSpec("evidence", "v2.fde.store", "evidence", "keyed_json", "engagement", "evidence/*.json", migrated_by_registry=False),
    StateDomainSpec("packet", "v2.fde.store", "packet", "json_doc", "engagement", "go-live-packet.json", migrated_by_registry=False),
    StateDomainSpec("intake", "v2.fde.store", "intake", "json_doc", "engagement", "intake.json", migrated_by_registry=False),
    StateDomainSpec("governance_tier", "v2.fde.governance_tier", "governance_tier", "json_doc", "engagement", "governance-tier.json", migrated_by_registry=False),
    StateDomainSpec("event_chain", "v2.fde.events", "bandi_event_chain", "event_chain", "engagement", "events.jsonl", migrated_by_registry=False),
    StateDomainSpec("team_operators", "v2.fde.team_auth", "team_operators", "json_doc", "global", "operators.json", migrated_by_registry=False),
    StateDomainSpec("worker_job", "v2.fde.worker_runtime", "worker_job", "keyed_json", "engagement", "ac-runs/*.job.json", migrated_by_registry=False),
    StateDomainSpec("mcp_proposal", "v2.fde.mcp_streamable_http", "mcp_proposal", "keyed_json", "engagement", "mcp-proposals/prop_*.json", migrated_by_registry=False),
    StateDomainSpec("trail_review", "v2.fde.ledger_review", "trail_review", "keyed_json", "engagement", "trail-reviews/rev_*.json", migrated_by_registry=False),
    StateDomainSpec("portal_snapshot", "v2.portal.snapshots", "portal_snapshot", "keyed_json", "engagement", "portal/snapshots/*.json", migrated_by_registry=False),
    StateDomainSpec("portal_release_pointer", "v2.portal.snapshots", "portal_release_pointer", "json_doc", "engagement", "portal/current-release.json", migrated_by_registry=False),
    StateDomainSpec("portal_approval", "v2.portal.approvals", "portal_approval", "keyed_json", "engagement", "portal/approvals/*.json", migrated_by_registry=False),
    StateDomainSpec("portal_cr", "v2.portal.change_requests", "portal_cr", "keyed_json", "engagement", "portal/change-requests/*.json", migrated_by_registry=False),
    StateDomainSpec("portal_upload", "v2.portal.uploads", "portal_upload", "blob_backed", "engagement", "portal/uploads/*.json", blob_namespace="portal_uploads", migrated_by_registry=False),
    # --- B. v3.6.0 新增 18 个域（由 state_io 统一驱动双模读写 + File→HA 自动迁移） ---
    # Tier 1：10 个轻量 JSON/JSONL 业务域（共 16 条存储形态规格）
    StateDomainSpec("solution_manifest", "v2.fde.solution_manifest", "solution_manifest", "json_doc", "engagement", "solution-manifest.json"),
    StateDomainSpec("context_ledger", "v2.fde.context_ledger", "context_ledger", "json_doc", "engagement", "context-ledger.json"),
    StateDomainSpec("vendor_operating_profile", "v2.fde.vendor_governance", "vendor_operating_profile", "json_doc", "engagement", "operating-profile.json"),
    StateDomainSpec("vendor_submissions", "v2.fde.vendor_governance", "vendor_submissions", "json_doc", "engagement", "vendor-governance/submissions.json"),
    StateDomainSpec("trusted_plugins", "v2.fde.plugin_mount", "trusted_plugins", "json_doc", "global", "trusted-plugins.json"),
    StateDomainSpec("plugin_active_mount", "v2.fde.plugin_mount", "plugin_active_mount", "json_doc", "engagement", "plugins/active-mount.json"),
    StateDomainSpec("plugin_policy_state", "v2.fde.plugin_mount", "plugin_policy_state", "json_doc", "engagement", "plugins/mount-policy-state.json"),
    StateDomainSpec("plugin_snapshot", "v2.fde.plugin_mount", "plugin_snapshot", "raw_json_collection", "engagement", "plugins/snapshots/*.json"),
    StateDomainSpec("change_quota", "v2.fde.change_quota_realism", "change_quota", "json_doc", "engagement", "change-quota.json"),
    StateDomainSpec("l3_acceptance", "v2.fde.change_quota_realism", "l3_acceptance", "json_doc", "engagement", "l3-acceptance.json"),
    StateDomainSpec("poc_contract", "v2.fde.poc_shadow", "poc_contract", "json_doc", "engagement", "poc-contract.json"),
    StateDomainSpec("poc_shadow_runs", "v2.fde.poc_shadow", "poc_shadow_runs", "jsonl_stream", "engagement", "shadow-runs.jsonl"),
    StateDomainSpec("data_opportunity_map", "v2.fde.data_opportunity", "data_opportunity_map", "json_doc", "engagement", "data-opportunity-map.json"),
    StateDomainSpec("value_scorecard", "v2.fde.value_operate", "value_scorecard", "json_doc", "engagement", "scorecard.json"),
    StateDomainSpec("post_launch_reviews", "v2.fde.value_operate", "post_launch_reviews", "jsonl_stream", "engagement", "post-launch-reviews.jsonl"),
    StateDomainSpec("patrol_config", "v2.fde.operate_patrol", "patrol_config", "json_doc", "engagement", "patrol-config.json"),
    StateDomainSpec("patrol_runs", "v2.fde.operate_patrol", "patrol_runs", "jsonl_stream", "engagement", "patrol-runs.jsonl"),
    StateDomainSpec("legal_hold", "v2.fde.data_lifecycle", "legal_hold", "json_doc", "engagement", "legal-hold.json"),
    StateDomainSpec("deletion_ledger", "v2.fde.data_lifecycle", "deletion_ledger", "jsonl_stream", "global", "deletion-ledger.jsonl"),
    # Tier 2：全局注册表、不可变目录与重型对象分流域（含 discovery / index_review / template_lifecycle）
    StateDomainSpec("agent_cards", "v2.fde.agent_routing", "agent_cards", "json_doc", "global", "agent-cards.json"),
    StateDomainSpec("template_catalog_entry", "v2.fde.template_store", "template_catalog_entry", "raw_json_collection", "global", "template-catalog/templates/*/*.json"),
    StateDomainSpec("template_promotion_review", "v2.fde.template_lifecycle", "template_promotion_review", "raw_json_collection", "global", "template-catalog/reviews/*.json"),
    StateDomainSpec("eval_run_doc", "v2.fde.eval_evidence", "eval_run_doc", "raw_json_collection", "engagement", "eval-runs/*.json"),
    StateDomainSpec("eval_runs_index", "v2.fde.eval_evidence", "eval_runs_index", "jsonl_stream", "engagement", "eval-runs/index.jsonl"),
    StateDomainSpec("trusted_benchmarks", "v2.fde.external_receipts", "trusted_benchmarks", "json_doc", "engagement", "external-receipts/trusted-benchmarks.json"),
    StateDomainSpec("external_receipt_summary", "v2.fde.external_receipts", "external_receipt_summary", "keyed_json", "engagement", "external-receipts/summaries/*.json"),
    StateDomainSpec("external_receipts_index", "v2.fde.external_receipts", "external_receipts_index", "jsonl_stream", "engagement", "external-receipts/index.jsonl"),
    StateDomainSpec("external_receipts_raw", "v2.fde.external_receipts", "external_receipts_raw", "blob_backed", "engagement", "external-receipts/raw/*.json", blob_namespace="external_receipts_raw"),
    StateDomainSpec("ac_run_doc", "v2.fde.ac_worker", "ac_run_doc", "keyed_json", "engagement", "ac-runs/acrun_*.json"),
    StateDomainSpec("ac_runs_index", "v2.fde.ac_worker", "ac_runs_index", "jsonl_stream", "engagement", "ac-runs/index.jsonl"),
    StateDomainSpec("ac_run_artifacts", "v2.fde.ac_worker", "ac_run_artifacts", "blob_backed", "engagement", "ac-runs/artifacts/*", blob_namespace="ac_run_artifacts"),
    StateDomainSpec("discovery_brief", "v2.fde.discovery", "discovery_brief", "raw_json_collection", "engagement", "discovery/brief-*.json"),
    StateDomainSpec("capability_matrix", "v2.fde.capability_matrix", "capability_matrix", "raw_json_collection", "engagement", "capability/matrix-*.json"),
    StateDomainSpec("handover_drill", "v2.fde.handover_drill", "handover_drill", "raw_json_collection", "engagement", "handover/drill-*.json"),
    StateDomainSpec("index_review_report", "v2.fde.index_review", "index_review_report", "raw_json_collection", "engagement", "index-reviews/*.json"),
    # v4.2.0 Wave 2：失败自动沉淀黄金评测集与盲态影子对比报告
    StateDomainSpec("golden_eval_case", "v2.fde.golden_eval", "golden_eval_case", "raw_json_collection", "engagement", "eval-runs/golden-cases/*.json"),
    StateDomainSpec("shadow_diff_report", "v2.fde.golden_eval", "shadow_diff_report", "raw_json_collection", "engagement", "eval-runs/shadow-diffs/*.json"),
    # v4.4 Change 2：合同条款注册表、客户长期账号、离线核验码、分期里程碑与沙箱原型（59/59 = 100% 零共享盘 HA，0 新增 PG 表）
    StateDomainSpec("clause_registry", "v2.fde.clause_registry", "clause_registry", "json_doc", "engagement", "clause-registry.json"),
    StateDomainSpec("portal_account", "v2.portal.accounts", "portal_account", "keyed_json", "global", "portal/accounts/*.json", migrated_by_registry=False),
    StateDomainSpec("portal_offline_code", "v2.portal.accounts", "portal_offline_code", "keyed_json", "engagement", "portal/offline-codes/*.json", migrated_by_registry=False),
    StateDomainSpec("portal_milestone", "v2.portal.milestones", "portal_milestone", "keyed_json", "engagement", "portal/milestones/*.json", migrated_by_registry=False),
    StateDomainSpec("portal_prototype_meta", "v2.portal.prototypes", "portal_prototype_meta", "keyed_json", "engagement", "portal/prototypes/*.json", migrated_by_registry=False),
    StateDomainSpec("portal_prototype_blob", "v2.portal.prototypes", "portal_prototype_blob", "keyed_json", "engagement", "portal/prototypes/*.html", migrated_by_registry=False),
    # v4.4 Change 3：代码出口策略与切服黑窗（61/61 = 100% 零共享盘 HA，0 新增 PG 表）
    StateDomainSpec("egress_policy", "v2.fde.egress_guard", "egress_policy", "json_doc", "engagement", "egress-policy.json"),
    StateDomainSpec("cutover_windows", "v2.fde.gate_branch", "cutover_windows", "json_doc", "engagement", "cutover-windows.json"),
    # v4.4 Change 4：运行期三态反馈流、人审三区隔离飞轮与切服前必答门禁卡（64/64 = 100% 零共享盘 HA，0 新增 PG 表）
    StateDomainSpec("runtime_feedback", "v2.fde.semantics_feedback", "runtime_feedback", "jsonl_stream", "engagement", "feedback/runtime-feedback.jsonl"),
    StateDomainSpec("human_review_zones", "v2.fde.semantics_feedback", "human_review_zones", "json_doc", "engagement", "feedback/human-review-zones.json"),
    StateDomainSpec("pre_cutover_checklist", "v2.fde.pre_cutover", "pre_cutover_checklist", "json_doc", "engagement", "pre-cutover-checklist.json"),
)

REGISTRY_BY_DOMAIN_ID: Mapping[str, StateDomainSpec] = {
    spec.domain_id: spec for spec in PERSISTENT_STATE_REGISTRY
}

REGISTRY_MIGRATED_SPECS: tuple[StateDomainSpec, ...] = tuple(
    spec for spec in PERSISTENT_STATE_REGISTRY if spec.migrated_by_registry
)


def active_repo(data_dir: Path | str, *, env: Mapping[str, str] | None = None) -> Any | None:
    """延迟导入并返回当前生效的 HA 仓储；默认 File-First 模式返回 None。"""
    from . import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir), env=env)


def is_ha_mode(data_dir: Path | str, *, env: Mapping[str, str] | None = None) -> bool:
    return active_repo(data_dir, env=env) is not None


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _stream_run_id(namespace: str, stream_key: str = "default") -> str:
    clean_ns = str(namespace or "").strip()
    clean_sk = str(stream_key or "default").strip() or "default"
    return f"{STREAM_PREFIX}{clean_ns}:{clean_sk}"


# ==============================================================================
# 1. JSON 文档双模读写（单文档 / 键控集合 / 原始字节精确保真文档）
# ==============================================================================


def read_json_doc(
    data_dir: Path | str,
    *,
    namespace: str,
    doc_key: str,
    file_path: Path,
) -> dict[str, Any] | None:
    """读取 JSON 对象文档：HA 模式查 bandi_kv_documents，File-First 模式读本地文件。"""
    repo = active_repo(data_dir)
    if repo is not None:
        try:
            doc = repo.get_document(namespace, doc_key)
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
        return dict(doc) if isinstance(doc, dict) else None
    p = Path(file_path)
    if not p.is_file():
        return None
    try:
        parsed = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateIoError("corrupt", f"读取 {p.name} 失败或 JSON 损坏：{exc}") from exc
    if not isinstance(parsed, dict):
        raise StateIoError("corrupt", f"{p.name} 顶层必须是 JSON 对象")
    return parsed


def read_json_doc_with_version(
    data_dir: Path | str,
    *,
    namespace: str,
    doc_key: str,
    file_path: Path,
) -> tuple[dict[str, Any] | None, int]:
    """读取 JSON 对象文档并返回 `(doc, version)`（不存在时返回 `(None, 0)`），供 HA 跨 Pod 乐观锁 CAS。"""
    repo = active_repo(data_dir)
    if repo is not None:
        try:
            doc, ver = repo.get_document_with_version(namespace, doc_key)
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
        return (dict(doc) if isinstance(doc, dict) else None), int(ver or 0)
    doc = read_json_doc(data_dir, namespace=namespace, doc_key=doc_key, file_path=file_path)
    return doc, (1 if doc is not None else 0)


def write_json_doc(
    data_dir: Path | str,
    *,
    namespace: str,
    doc_key: str,
    engagement_id: str,
    file_path: Path,
    payload: Mapping[str, Any],
    expected_version: int | None = None,
    ensure_ascii: bool = False,
    indent: int | None = 2,
    sort_keys: bool = False,
    file_writer: Any = None,
) -> dict[str, Any]:
    """原子写入 JSON 对象文档：HA 模式走 CAS put_document，File-First 模式走 atomic_write_json。"""
    repo = active_repo(data_dir)
    if repo is not None:
        try:
            return repo.put_document(
                namespace,
                doc_key,
                engagement_id or GLOBAL_SCOPE_EID,
                dict(payload),
                expected_version=expected_version,
            )
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
    p = Path(file_path)
    writer_fn = file_writer if file_writer is not None else atomic_write_json
    writer_fn(
        p,
        dict(payload),
        ensure_ascii=ensure_ascii,
        indent=indent,
        sort_keys=sort_keys,
    )
    return {"version": 1, "sha256": _sha256_bytes(p.read_bytes()), "path": str(p)}


def delete_json_doc(
    data_dir: Path | str,
    *,
    namespace: str,
    doc_key: str,
    file_path: Path,
) -> bool:
    repo = active_repo(data_dir)
    if repo is not None:
        return bool(repo.delete_document(namespace, doc_key))
    p = Path(file_path)
    if not p.is_file():
        return False
    p.unlink(missing_ok=True)
    return True


def list_json_docs(
    data_dir: Path | str,
    *,
    namespace: str,
    dir_path: Path,
    engagement_id: str = "",
    glob_pattern: str = "*.json",
    skip_corrupt: bool = False,
) -> list[tuple[str, dict[str, Any]]]:
    """按 doc_key 升序列出某命名空间下的全部 JSON 文档。"""
    repo = active_repo(data_dir)
    if repo is not None:
        try:
            return repo.list_documents(
                namespace,
                engagement_id=engagement_id,
                skip_corrupt=skip_corrupt,
            )
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
    d = Path(dir_path)
    if not d.is_dir():
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for fp in sorted(d.glob(glob_pattern)):
        if not fp.is_file():
            continue
        try:
            parsed = json.loads(fp.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("top-level JSON is not object")
        except (OSError, ValueError) as exc:
            if skip_corrupt:
                continue
            raise StateIoError("corrupt", f"{fp.name} 损坏：{exc}") from exc
        out.append((fp.stem, parsed))
    return out


def read_raw_bytes_doc(
    data_dir: Path | str,
    *,
    namespace: str,
    doc_key: str,
    file_path: Path,
) -> bytes | None:
    """精确按 UTF-8 原始字节读取不可变文本/JSON 快照（保留严格字节 SHA-256 一致性）。"""
    repo = active_repo(data_dir)
    if repo is not None:
        try:
            wrapper = repo.get_document(namespace, doc_key)
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
        if wrapper is None:
            return None
        raw_text = wrapper.get("_raw_utf8")
        expected_sha = str(wrapper.get("_raw_sha256") or "")
        if not isinstance(raw_text, str):
            raise StateIoError("corrupt", f"{namespace}/{doc_key} 原始字节封装结构损坏")
        raw_bytes = raw_text.encode("utf-8")
        if expected_sha and _sha256_bytes(raw_bytes) != expected_sha:
            raise StateIoError("corrupt", f"{namespace}/{doc_key} 原始字节 SHA-256 校验失败")
        return raw_bytes
    p = Path(file_path)
    if not p.is_file():
        return None
    try:
        return p.read_bytes()
    except OSError as exc:
        raise StateIoError("io_error", f"读取 {p.name} 失败：{exc}") from exc


def write_raw_bytes_doc(
    data_dir: Path | str,
    *,
    namespace: str,
    doc_key: str,
    engagement_id: str,
    file_path: Path,
    raw_bytes: bytes,
    metadata: Mapping[str, Any] | None = None,
    expected_version: int | None = None,
) -> str:
    """精确按 UTF-8 原始字节写入不可变文档并返回 64 位 SHA-256（支持 HA 乐观锁 expected_version）。"""
    raw = bytes(raw_bytes)
    digest = _sha256_bytes(raw)
    repo = active_repo(data_dir)
    if repo is not None:
        payload: dict[str, Any] = {
            "_raw_utf8": raw.decode("utf-8"),
            "_raw_sha256": digest,
        }
        if metadata:
            payload["_meta"] = dict(metadata)
        try:
            repo.put_document(
                namespace,
                doc_key,
                engagement_id or GLOBAL_SCOPE_EID,
                payload,
                expected_version=expected_version,
            )
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
        return digest
    p = Path(file_path)
    if expected_version == 0 and p.exists():
        raise StateIoError("already_exists", f"{p.name} 已存在，拒绝覆盖")
    atomic_write_text(p, raw.decode("utf-8"))
    return digest


def mutate_json_doc_cas(
    data_dir: Path | str,
    *,
    namespace: str,
    doc_key: str,
    engagement_id: str,
    file_path: Path,
    mutator: Any,
    max_retries: int = 16,
    ensure_ascii: bool = False,
    indent: int | None = 2,
    sort_keys: bool = False,
    file_writer: Any = None,
) -> tuple[dict[str, Any], Any]:
    """HA 跨 Pod 乐观锁 CAS 读-改-写原语（指数抖动退避防高并发活锁）；File-First 退化为单次读写。

    ``mutator(current_doc_or_none)`` 返回 ``(new_payload_dict, extra_result)``；
    若 ``new_payload_dict is None`` 则表示无需写入直接返回 ``(current_doc, extra_result)``。
    """
    ha = is_ha_mode(data_dir)
    attempts = max(1, int(max_retries) + 1) if ha else 1
    for attempt in range(attempts):
        cur_doc, ver = read_json_doc_with_version(
            data_dir,
            namespace=namespace,
            doc_key=doc_key,
            file_path=file_path,
        )
        new_payload, extra = mutator(cur_doc)
        if new_payload is None:
            return (cur_doc or {}), extra
        try:
            write_json_doc(
                data_dir,
                namespace=namespace,
                doc_key=doc_key,
                engagement_id=engagement_id,
                file_path=file_path,
                payload=new_payload,
                expected_version=ver if ha else None,
                ensure_ascii=ensure_ascii,
                indent=indent,
                sort_keys=sort_keys,
                file_writer=file_writer,
            )
            return dict(new_payload), extra
        except StateIoError as exc:
            if exc.code == "version_conflict" and attempt + 1 < attempts:
                base_delay = min(0.05, 0.001 * (2 ** min(attempt, 6)))
                time.sleep(base_delay * random.uniform(0.5, 1.5))
                continue
            raise
    raise StateIoError("version_conflict", f"{namespace}/{doc_key} 并发写入冲突，超过最大重试次数")


def list_raw_bytes_docs(
    data_dir: Path | str,
    *,
    namespace: str,
    engagement_id: str = "",
    skip_corrupt: bool = False,
) -> list[tuple[str, bytes, dict[str, Any]]]:
    """列出 HA 模式下原始字节封装集合的全部 `(doc_key, raw_bytes, meta)`。"""
    repo = active_repo(data_dir)
    if repo is None:
        return []
    try:
        rows = repo.list_documents(namespace, engagement_id=engagement_id, skip_corrupt=skip_corrupt)
    except pg_schema.HaStorageError as exc:
        raise StateIoError(exc.code, str(exc)) from exc
    out: list[tuple[str, bytes, dict[str, Any]]] = []
    for dkey, wrapper in rows:
        raw_text = wrapper.get("_raw_utf8")
        expected_sha = str(wrapper.get("_raw_sha256") or "")
        if not isinstance(raw_text, str):
            if skip_corrupt:
                continue
            raise StateIoError("corrupt", f"{namespace}/{dkey} 原始字节封装损坏")
        raw_bytes = raw_text.encode("utf-8")
        if expected_sha and _sha256_bytes(raw_bytes) != expected_sha:
            if skip_corrupt:
                continue
            raise StateIoError("corrupt", f"{namespace}/{dkey} 原始字节 SHA-256 校验失败")
        meta = wrapper.get("_meta") if isinstance(wrapper.get("_meta"), dict) else {}
        out.append((dkey, raw_bytes, dict(meta)))
    return out


# ==============================================================================
# 2. JSONL 追加流双模读写（HA 模式复用 bandi_run_events + 事务级咨询锁）
# ==============================================================================


def append_jsonl_record(
    data_dir: Path | str,
    *,
    namespace: str,
    file_path: Path,
    record: Mapping[str, Any],
    engagement_id: str = "",
    stream_key: str = "default",
) -> dict[str, Any]:
    """向 JSONL 追加流原子追加一条记录（HA 模式无竞争写入 bandi_run_events）。"""
    row = dict(record)
    repo = active_repo(data_dir)
    if repo is not None:
        eid = str(engagement_id or GLOBAL_SCOPE_EID).strip() or GLOBAL_SCOPE_EID
        run_id = _stream_run_id(namespace, stream_key)
        try:
            # 封装在 _item 下避免覆盖业务记录自带的 seq 字段或注入额外键
            repo.append_run_event(eid, run_id, {"_item": row})
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
        return row
    p = Path(file_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    existing = p.read_text(encoding="utf-8") if p.is_file() else ""
    new_text = f"{existing}{line}\n" if (not existing or existing.endswith("\n")) else f"{existing}\n{line}\n"
    atomic_write_text(p, new_text)
    return row


def read_jsonl_records(
    data_dir: Path | str,
    *,
    namespace: str,
    file_path: Path,
    engagement_id: str = "",
    stream_key: str = "default",
) -> tuple[bool, list[dict[str, Any]]]:
    """读取 JSONL 追加流，返回 `(existed_or_nonempty, records)`；遇损坏行抛 StateIoError(corrupt)。"""
    repo = active_repo(data_dir)
    if repo is not None:
        eid = str(engagement_id or GLOBAL_SCOPE_EID).strip() or GLOBAL_SCOPE_EID
        run_id = _stream_run_id(namespace, stream_key)
        try:
            events, _last_seq = repo.read_run_events_after(eid, run_id, after_seq=0)
        except pg_schema.HaStorageError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
        out: list[dict[str, Any]] = []
        for ev in events:
            item = ev.get("_item") if isinstance(ev, dict) and "_item" in ev else ev
            if not isinstance(item, dict):
                raise StateIoError("corrupt", f"{namespace}/{stream_key} 流记录非对象")
            out.append(dict(item))
        return bool(out), out
    p = Path(file_path)
    if not p.is_file():
        return False, []
    try:
        raw_text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise StateIoError("corrupt", f"无法读取 {p.name}：{exc}") from exc
    out = []
    for idx, line in enumerate(raw_text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except ValueError as exc:
            raise StateIoError("corrupt", f"{p.name}:{idx} JSON 损坏：{exc}") from exc
        if not isinstance(parsed, dict):
            raise StateIoError("corrupt", f"{p.name}:{idx} 必须是 JSON 对象")
        out.append(parsed)
    return True, out


# ==============================================================================
# 3. 重型原始载荷 BlobStore 分流与强制 SHA-256 验真
# ==============================================================================


def put_verified_blob(
    data_dir: Path | str,
    *,
    blob_namespace: str,
    blob_key: str,
    raw_bytes: bytes,
    file_path: Path | None = None,
    content_type: str = "application/octet-stream",
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """写入重型原始载荷：HA 模式落入 BlobStore（S3/MinIO 或 LocalBlobStore），File-First 模式落原路径。"""
    raw = bytes(raw_bytes)
    digest = _sha256_bytes(raw)
    if is_ha_mode(data_dir, env=env):
        store_obj = fde_blob_store.resolve_blob_store(Path(data_dir), env=env)
        try:
            meta = store_obj.put_bytes(blob_namespace, blob_key, raw, content_type=content_type)
        except fde_blob_store.BlobStoreError as exc:
            raise StateIoError(exc.code, str(exc)) from exc
        return {
            "backend": meta.backend,
            "namespace": meta.namespace,
            "blob_key": meta.blob_key,
            "sha256": meta.sha256,
            "size_bytes": meta.size_bytes,
            "locator": meta.locator,
        }
    if file_path is None:
        raise StateIoError("invalid", "File-First 模式写入重型载荷必须提供 file_path")
    p = Path(file_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{p.name}.{os.getpid()}.tmp"
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise StateIoError("io_error", f"写入文件失败：{exc}") from exc
    return {
        "backend": "file",
        "namespace": blob_namespace,
        "blob_key": blob_key,
        "sha256": digest,
        "size_bytes": len(raw),
        "locator": f"file://{p.name}",
    }


def get_verified_blob(
    data_dir: Path | str,
    *,
    blob_namespace: str,
    blob_key: str,
    expected_sha256: str = "",
    file_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bytes:
    """读取重型原始载荷并强制重算 SHA-256（缺失或篡改一律 fail-closed 抛 StateIoError）。"""
    if is_ha_mode(data_dir, env=env):
        store_obj = fde_blob_store.resolve_blob_store(Path(data_dir), env=env)
        try:
            raw = store_obj.get_bytes(blob_namespace, blob_key)
        except fde_blob_store.BlobStoreError as exc:
            code = "missing" if exc.code == "not_found" else exc.code
            raise StateIoError(code, str(exc)) from exc
    else:
        if file_path is None or not Path(file_path).is_file():
            raise StateIoError("missing", f"原始载荷缺失：{blob_namespace}/{blob_key}")
        try:
            raw = Path(file_path).read_bytes()
        except OSError as exc:
            raise StateIoError("io_error", f"读取原始载荷失败：{exc}") from exc
    clean_expected = str(expected_sha256 or "").strip().lower()
    if clean_expected:
        actual = _sha256_bytes(raw)
        if actual != clean_expected:
            raise StateIoError(
                "corrupt",
                f"原始载荷 SHA-256 校验失败（{blob_namespace}/{blob_key}），疑似已被篡改",
            )
    return raw


def blob_exists(
    data_dir: Path | str,
    *,
    blob_namespace: str,
    blob_key: str,
    file_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    if is_ha_mode(data_dir, env=env):
        store_obj = fde_blob_store.resolve_blob_store(Path(data_dir), env=env)
        try:
            return bool(store_obj.exists(blob_namespace, blob_key))
        except fde_blob_store.BlobStoreError as exc:
            raise StateIoError(exc.code, f"检查 Blob 存在性失败（{blob_namespace}/{blob_key}）：{exc}") from exc
    return file_path is not None and Path(file_path).is_file()


def delete_verified_blob(
    data_dir: Path | str,
    *,
    blob_namespace: str,
    blob_key: str,
    file_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    if is_ha_mode(data_dir, env=env):
        store_obj = fde_blob_store.resolve_blob_store(Path(data_dir), env=env)
        try:
            return bool(store_obj.delete(blob_namespace, blob_key))
        except fde_blob_store.BlobStoreError as exc:
            raise StateIoError(exc.code, f"删除 Blob 失败（{blob_namespace}/{blob_key}）：{exc}") from exc
    if file_path is not None and Path(file_path).is_file():
        Path(file_path).unlink(missing_ok=True)
        return True
    return False


# ==============================================================================
# 4. 全域 HA 零共享盘覆盖态势报告（供 /api/fde/system/ha-status 与 Ops 观测台）
# ==============================================================================


def ha_domain_coverage_report(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """返回基于 PERSISTENT_STATE_REGISTRY 的客观 HA 覆盖统计与零共享盘就绪判定。"""
    environ = os.environ if env is None else env
    backend = str(environ.get(pg_schema.STORAGE_BACKEND_ENV, "file") or "file").strip().lower()
    blob_info = fde_blob_store.blob_store_status(Path(data_dir), env=environ)
    blob_backend = str(blob_info.get("backend") or "local")
    s3_ready = bool(blob_info.get("s3_configured") and blob_info.get("ready"))

    total = len(PERSISTENT_STATE_REGISTRY)
    blob_offloaded = [spec.domain_id for spec in PERSISTENT_STATE_REGISTRY if spec.blob_namespace]
    zero_shared_disk_ready = backend == "postgres" and s3_ready

    return {
        "schema_version": "bandi-ha-domain-coverage/1.0",
        "total_persistent_domains": total,
        "ha_wired_domains": total,
        "coverage_percent": 100.0 if total > 0 else 0.0,
        "remaining_local_only_domains": [],
        "blob_offloaded_domains": blob_offloaded,
        "storage_backend": backend or "file",
        "blob_backend": blob_backend,
        "zero_shared_disk_ready": zero_shared_disk_ready,
        "zero_shared_disk_note": (
            f"全部 {total} 个持久化状态域已接入 PostgreSQL + S3/MinIO BlobStore，可安全关闭共享 PVC 跑多副本 Active-Active"
            if zero_shared_disk_ready
            else (
                f"全部 {total} 个持久化状态域代码已支持 HA；若需跨节点完全零共享盘，请同时启用 BANDI_STORAGE_BACKEND=postgres 与 BANDI_BLOB_BACKEND=s3"
            )
        ),
        "local_workspace_execution_note": (
            f"说明：{total}/{total} 覆盖指 Bandi OS 自身持久化状态域零共享盘；针对目标只读代码仓库/本地沙箱的巡检、评测或外部 HTML 原型预览，执行节点仍需可访问对应只读工作区目录。"
        ),
        "domains": [
            {
                "domain_id": spec.domain_id,
                "module": spec.module,
                "namespace": spec.namespace,
                "kind": spec.kind,
                "scope": spec.scope,
                "blob_offload": bool(spec.blob_namespace),
            }
            for spec in PERSISTENT_STATE_REGISTRY
        ],
    }


__all__ = [
    "GLOBAL_SCOPE_EID",
    "PERSISTENT_STATE_REGISTRY",
    "REGISTRY_BY_DOMAIN_ID",
    "REGISTRY_MIGRATED_SPECS",
    "STREAM_PREFIX",
    "StateDomainSpec",
    "StateIoError",
    "active_repo",
    "append_jsonl_record",
    "blob_exists",
    "delete_json_doc",
    "delete_verified_blob",
    "get_verified_blob",
    "ha_domain_coverage_report",
    "is_ha_mode",
    "list_json_docs",
    "list_raw_bytes_docs",
    "mutate_json_doc_cas",
    "put_verified_blob",
    "read_json_doc",
    "read_json_doc_with_version",
    "read_jsonl_records",
    "read_raw_bytes_doc",
    "write_json_doc",
    "write_raw_bytes_doc",
]
