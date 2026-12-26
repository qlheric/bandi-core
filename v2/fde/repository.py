"""轻量状态仓储接口与 file-first 默认实现（v2.4.0 · v3.0 PostgreSQL 扩展接缝）。

架构原则（严守 D-031）：
- 当前 `FileStateRepository` 100% 委托给既有文件真源（`v2.fde.store` + `v2.fde.api` +
  可丢弃 SQLite 只读索引 `v2.fde.index_cache`），零额外状态机、零额外外部数据库依赖；
- 为 v3.0 多副本企业版（PostgreSQL `StateRepository` 实现）提前定义薄且稳定的协议契约。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import api as fde_api
from . import index_cache as fde_index_cache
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


__all__ = [
    "FileStateRepository",
    "StateRepository",
    "default_repository",
]
