"""轻量状态仓储接口、Active-Active 运行时解析器与态势汇总（v3.1.0）。

架构原则（严守 D-031 与红队反例 1 收敛策略）：
1. 默认 `BANDI_STORAGE_BACKEND=file`：零外部 DB 依赖，`active_ha_repository()` 返回 `None`，
   100% 走既有本地 File-First 真源，零性能损耗；
2. 启用 `BANDI_STORAGE_BACKEND=postgres`（或离线双后端测试模式 `sqlite_ha`）：
   `active_ha_repository()` 返回带缓存且已自动 `ensure_schema()` 的 `PostgresStateRepository`，
   由 6 大核心热状态入口统一收口写入关系型 Active-Active 存储，彻底消除多副本脑裂：
   - `v2.fde.store` / `v2.fde.api`（领域对象与直查列表，旁路每 Pod 本地 SQLite 索引）
   - `v2.fde.events`（`FOR UPDATE` 零分叉事件哈希链）
   - `v2.fde.browser_auth`（HttpOnly 会话、一次性引导码、OIDC PKCE state）
   - `v2.portal.store`（客户邀请、客户会话、顺序日志与补写队列）
   - `v2.fde.worker_runtime` / `v2.fde.asgi_app`（AC 作业状态与跨 Pod `bandi_run_events` SSE 追流）
   - `v2.fde.governance_tier`（双规模治理档位配置）
3. 大文件二进制（客户上传件 / 交接 ZIP）通过 `v2.fde.blob_store` 独立存储，不进入 PostgreSQL WAL。
"""

from __future__ import annotations

import atexit
import hashlib
import os
from pathlib import Path
import threading
from typing import Any, Mapping, Protocol, runtime_checkable

from . import api as fde_api
from . import blob_store as fde_blob_store
from . import event_broker as fde_event_broker
from . import index_cache as fde_index_cache
from . import otel_genai_metrics
from . import pg_repository as fde_pg_repo
from . import state_io as fde_state_io
from . import store as fde_store
from .models import ARD, Engagement, Evidence, GoLivePacket

SQLITE_HA_PATH_ENV = "BANDI_SQLITE_HA_PATH"
WIRED_HA_MODULES: tuple[str, ...] = (
    "v2.fde.store",
    "v2.fde.api",
    "v2.fde.events",
    "v2.fde.portal_events",
    "v2.fde.browser_auth",
    "v2.fde.team_auth",
    "v2.fde.governance_tier",
    "v2.fde.worker_runtime",
    "v2.fde.mcp_streamable_http",
    "v2.fde.ledger_review",
    "v2.fde.solution_manifest",
    "v2.fde.context_ledger",
    "v2.fde.vendor_governance",
    "v2.fde.plugin_mount",
    "v2.fde.change_quota_realism",
    "v2.fde.poc_shadow",
    "v2.fde.data_opportunity",
    "v2.fde.value_operate",
    "v2.fde.operate_patrol",
    "v2.fde.data_lifecycle",
    "v2.fde.agent_routing",
    "v2.fde.template_store",
    "v2.fde.template_lifecycle",
    "v2.fde.eval_evidence",
    "v2.fde.external_receipts",
    "v2.fde.ac_worker",
    "v2.fde.discovery",
    "v2.fde.capability_matrix",
    "v2.fde.handover_drill",
    "v2.fde.index_review",
    "v2.fde.clause_registry",
    "v2.fde.egress_guard",
    "v2.fde.gate_branch",
    "v2.fde.semantics_feedback",
    "v2.fde.pre_cutover",
    "v2.portal.store",
    "v2.portal.accounts",
    "v2.portal.snapshots",
    "v2.portal.approvals",
    "v2.portal.change_requests",
    "v2.portal.milestones",
    "v2.portal.prototypes",
    "v2.portal.otp",
    "v2.portal.uploads",
)
COLD_ARTIFACT_DOMAINS_SHARED_VOLUME: tuple[str, ...] = ()

_REPO_CACHE_LOCK = threading.Lock()
_REPO_CACHE: dict[tuple[str, str], fde_pg_repo.PostgresStateRepository] = {}
_DSN_HASH_CACHE: dict[str, str] = {}


@runtime_checkable
class StateRepository(Protocol):
    """班底 FDE 核心领域对象读写与投影查询薄契约。"""

    def list_engagements(
        self,
        *,
        tenant_id: str = "",
        stage: str = "",
        data_level: str = "",
        customer: str = "",
        q: str = "",
    ) -> list[dict[str, Any]]: ...

    def get_engagement_detail(self, engagement_id: str) -> dict[str, Any]: ...

    def save_engagement(self, item: Engagement) -> Path: ...

    def load_engagement(self, engagement_id: str) -> Engagement: ...

    def save_ard(self, item: ARD) -> Path: ...

    def load_ard(self, engagement_id: str, version: int) -> ARD: ...

    def save_evidence(self, item: Evidence) -> Path: ...

    def load_evidence(self, engagement_id: str, evidence_id: str) -> Evidence: ...

    def save_packet(self, item: GoLivePacket) -> Path: ...

    def load_packet(self, engagement_id: str) -> GoLivePacket: ...

    def index_status(self) -> dict[str, Any]: ...


class FileStateRepository:
    """基于本地 JSON/JSONL 真源 + 可丢弃 SQLite 索引的默认仓储实现（D-031）。"""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)

    def list_engagements(
        self,
        *,
        tenant_id: str = "",
        stage: str = "",
        data_level: str = "",
        customer: str = "",
        q: str = "",
    ) -> list[dict[str, Any]]:
        return fde_api.list_engagements(
            self.data_dir,
            tenant_id=tenant_id,
            stage=stage,
            data_level=data_level,
            customer=customer,
            q=q,
        )

    def get_engagement_detail(self, engagement_id: str) -> dict[str, Any]:
        return fde_api.engagement_detail(self.data_dir, engagement_id)

    def save_engagement(self, item: Engagement) -> Path:
        return fde_store.save_engagement(self.data_dir, item)

    def load_engagement(self, engagement_id: str) -> Engagement:
        return fde_store.load_engagement(self.data_dir, engagement_id)

    def save_ard(self, item: ARD) -> Path:
        return fde_store.save_ard(self.data_dir, item)

    def load_ard(self, engagement_id: str, version: int) -> ARD:
        return fde_store.load_ard(self.data_dir, engagement_id, version)

    def save_evidence(self, item: Evidence) -> Path:
        return fde_store.save_evidence(self.data_dir, item)

    def load_evidence(self, engagement_id: str, evidence_id: str) -> Evidence:
        return fde_store.load_evidence(self.data_dir, engagement_id, evidence_id)

    def save_packet(self, item: GoLivePacket) -> Path:
        return fde_store.save_packet(self.data_dir, item)

    def load_packet(self, engagement_id: str) -> GoLivePacket:
        return fde_store.load_packet(self.data_dir, engagement_id)

    def index_status(self) -> dict[str, Any]:
        return fde_index_cache.index_status(self.data_dir)


def default_repository(data_dir: Path | str) -> FileStateRepository:
    """构造默认 file-first 仓储实例。"""
    return FileStateRepository(Path(data_dir))


def reset_active_repository_cache() -> None:
    """清空进程内 Active-Active 仓储缓存并优雅关闭连接池（供测试隔离、热切换与进程优雅退出使用）。"""
    with _REPO_CACHE_LOCK:
        repos = list(_REPO_CACHE.values())
        _REPO_CACHE.clear()
    for repo in repos:
        try:
            repo.close()
        except Exception:  # noqa: BLE001
            pass
    fde_event_broker.reset_event_brokers()


atexit.register(reset_active_repository_cache)


def active_ha_repository(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
) -> fde_pg_repo.PostgresStateRepository | None:
    """返回当前生效的关系型 HA 仓储；默认 `file` 模式返回 `None` 零开销直走文件真源。"""
    environ = os.environ if env is None else env
    backend = str(environ.get(fde_pg_repo.STORAGE_BACKEND_ENV, "file") or "file").strip().lower()
    if not backend or backend == "file":
        return None
    if backend == "postgres":
        dsn = str(environ.get(fde_pg_repo.POSTGRES_DSN_ENV, "") or "").strip()
        if not dsn:
            raise fde_pg_repo.HaStorageError("missing_dsn", f"PostgreSQL 模式必须设置 {fde_pg_repo.POSTGRES_DSN_ENV}")
        dsn_hash = _DSN_HASH_CACHE.get(dsn)
        if dsn_hash is None:
            dsn_hash = hashlib.sha256(dsn.encode("utf-8")).hexdigest()
            if len(_DSN_HASH_CACHE) >= 32:
                _DSN_HASH_CACHE.clear()
            _DSN_HASH_CACHE[dsn] = dsn_hash
        cache_key = ("postgres", dsn_hash)
        with _REPO_CACHE_LOCK:
            cached = _REPO_CACHE.get(cache_key)
            if cached is not None:
                return cached
        repo = fde_pg_repo.PostgresStateRepository(dsn=dsn, dialect="postgres")
        try:
            repo.ensure_schema()
        except Exception:
            repo.close()
            raise
        with _REPO_CACHE_LOCK:
            existing = _REPO_CACHE.get(cache_key)
            if existing is not None:
                repo.close()
                return existing
            _REPO_CACHE[cache_key] = repo
        return repo
    if backend == "sqlite_ha":
        explicit_path = str(environ.get(SQLITE_HA_PATH_ENV, "") or "").strip()
        raw_db_str = explicit_path if explicit_path else os.path.join(str(data_dir), "fde", ".ha_state.sqlite3")
        norm_db_key = os.path.normcase(os.path.abspath(raw_db_str))
        cache_key = ("sqlite_ha", norm_db_key)
        with _REPO_CACHE_LOCK:
            cached = _REPO_CACHE.get(cache_key)
            if cached is not None:
                return cached
            repo = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=Path(norm_db_key))
            try:
                repo.ensure_schema()
            except Exception:
                repo.close()
                raise
            _REPO_CACHE[cache_key] = repo
            return repo
    raise fde_pg_repo.HaStorageError(
        "invalid_backend",
        f"不支持的 {fde_pg_repo.STORAGE_BACKEND_ENV}={backend!r}（仅支持 file、postgres 或 sqlite_ha）",
    )


def resolve_repository(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
) -> StateRepository:
    """按环境变量选择 FileStateRepository（默认）或可选关系型 Active-Active 仓储。"""
    ha = active_ha_repository(data_dir, env=env)
    if ha is not None:
        return ha
    return FileStateRepository(Path(data_dir))


def storage_backend_status(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """返回当前存储后端、BlobStore 与 Active-Active 高可用态势（严禁泄露 DSN 或 S3 密钥）。"""
    environ = os.environ if env is None else env
    backend = str(environ.get(fde_pg_repo.STORAGE_BACKEND_ENV, "file") or "file").strip().lower()
    dsn_raw = str(environ.get(fde_pg_repo.POSTGRES_DSN_ENV, "") or "").strip()
    dsn_info = fde_pg_repo.sanitize_dsn_summary(dsn_raw)
    blob_info = fde_blob_store.blob_store_status(data_dir, env=environ)
    otel_info = otel_genai_metrics.METRICS.snapshot_summary()
    coverage_info = fde_state_io.ha_domain_coverage_report(data_dir, env=environ)
    if backend in ("postgres", "sqlite_ha"):
        pool_info: dict[str, Any] = {"pooled": False}
        with _REPO_CACHE_LOCK:
            for (b_name, _key), cached_repo in _REPO_CACHE.items():
                if b_name == backend:
                    pool_info = cached_repo.pool_stats()
                    break
        return {
            "active_backend": backend,
            "ha_mode": "active_active_multi_replica" if backend == "postgres" else "sqlite_ha_emulation",
            "active_active_wiring": "zero_shared_disk_full_domain",
            "wired_modules": list(WIRED_HA_MODULES),
            "shared_volume_required_for_cold_artifacts": list(COLD_ARTIFACT_DOMAINS_SHARED_VOLUME),
            "ha_domain_coverage": coverage_info,
            "supports_multi_replica_console": backend == "postgres",
            "supports_multi_replica_portal": True,
            "postgres": dsn_info,
            "pg_pool": pool_info,
            "schema_version": fde_pg_repo.SCHEMA_VERSION,
            "blob_store": blob_info,
            "otel_genai": otel_info,
            "ddl_tables": [
                "bandi_kv_documents",
                "bandi_event_heads",
                "bandi_event_chain",
                "bandi_distributed_jobs",
                "bandi_run_events",
            ],
        }
    return {
        "active_backend": "file",
        "ha_mode": "single_writer_console_plus_stateless_portal_ha",
        "active_active_wiring": "file_first_default",
        "wired_modules": list(WIRED_HA_MODULES),
        "shared_volume_required_for_cold_artifacts": list(COLD_ARTIFACT_DOMAINS_SHARED_VOLUME),
        "ha_domain_coverage": coverage_info,
        "supports_multi_replica_console": False,
        "supports_multi_replica_portal": True,
        "postgres": dsn_info,
        "blob_store": blob_info,
        "otel_genai": otel_info,
        "index_status": fde_index_cache.index_status(Path(data_dir)),
    }


__all__ = [
    "FileStateRepository",
    "SQLITE_HA_PATH_ENV",
    "StateRepository",
    "WIRED_HA_MODULES",
    "active_ha_repository",
    "default_repository",
    "reset_active_repository_cache",
    "resolve_repository",
    "storage_backend_status",
]
