"""轻量状态仓储接口与 file-first 默认实现（v2.4.0 · v3.0 PostgreSQL 扩展接缝）。

架构原则（严守 D-031）：
- 当前 `FileStateRepository` 100% 委托给既有文件真源（`v2.fde.store` + `v2.fde.api` +
  可丢弃 SQLite 只读索引 `v2.fde.index_cache`），零额外状态机、零额外外部数据库依赖；
- 为 v3.0 多副本企业版（PostgreSQL `StateRepository` 实现）提前定义薄且稳定的协议契约。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping, Protocol, runtime_checkable

from . import api as fde_api
from . import index_cache as fde_index_cache
from . import pg_repository as fde_pg_repo
from . import store as fde_store
from .models import ARD, Engagement, Evidence, GoLivePacket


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


def resolve_repository(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
) -> StateRepository:
    """按环境变量选择 FileStateRepository（默认）或可选 PostgreSQL Active-Active 仓储。"""
    environ = os.environ if env is None else env
    backend = str(environ.get(fde_pg_repo.STORAGE_BACKEND_ENV, "file") or "file").strip().lower()
    if backend == "postgres":
        dsn = str(environ.get(fde_pg_repo.POSTGRES_DSN_ENV, "") or "").strip()
        return fde_pg_repo.PostgresStateRepository(dsn=dsn, dialect="postgres")
    if backend != "file":
        raise fde_pg_repo.HaStorageError(
            "invalid_backend",
            f"不支持的 {fde_pg_repo.STORAGE_BACKEND_ENV}={backend!r}（仅支持 file 或 postgres）",
        )
    return FileStateRepository(Path(data_dir))


def storage_backend_status(
    data_dir: Path | str,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """返回当前存储后端与 Active-Active 高可用态势（严禁泄露 DSN 密钥）。"""
    environ = os.environ if env is None else env
    backend = str(environ.get(fde_pg_repo.STORAGE_BACKEND_ENV, "file") or "file").strip().lower()
    dsn_raw = str(environ.get(fde_pg_repo.POSTGRES_DSN_ENV, "") or "").strip()
    dsn_info = fde_pg_repo.sanitize_dsn_summary(dsn_raw)
    if backend == "postgres":
        return {
            "active_backend": "postgres",
            "ha_mode": "active_active_multi_replica",
            "supports_multi_replica_console": True,
            "supports_multi_replica_portal": True,
            "postgres": dsn_info,
            "ddl_tables": [
                "bandi_kv_documents",
                "bandi_event_heads",
                "bandi_event_chain",
                "bandi_distributed_jobs",
            ],
        }
    return {
        "active_backend": "file",
        "ha_mode": "single_writer_console_plus_stateless_portal_ha",
        "supports_multi_replica_console": False,
        "supports_multi_replica_portal": True,
        "postgres": dsn_info,
        "index_status": fde_index_cache.index_status(Path(data_dir)),
    }


__all__ = [
    "FileStateRepository",
    "StateRepository",
    "default_repository",
    "resolve_repository",
    "storage_backend_status",
]
