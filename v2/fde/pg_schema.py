"""PostgreSQL / SQLite-HA Active-Active 仓储 Schema、配置常量与脱敏连接助手（v3.6.0）。

从 `v2/fde/pg_repository.py` 抽离（100% 由 `pg_repository.py` 向后兼容回导），保持：
- 零新增核心表（稳定维持 `bandi-pg-ha/1.2` 五张核心表与 v2 逻辑备份完全兼容）；
- 纯参数化静态 DDL/迁移语句（DP-01）；
- 零凭据回显的 DSN 脱敏摘要（DP-02）。
"""

from __future__ import annotations

import importlib
import os
import urllib.parse
from typing import Any

STORAGE_BACKEND_ENV = "BANDI_STORAGE_BACKEND"
POSTGRES_DSN_ENV = "BANDI_POSTGRES_DSN"
PG_POOL_ENABLED_ENV = "BANDI_PG_POOL_ENABLED"
PG_POOL_MIN_ENV = "BANDI_PG_POOL_MIN"
PG_POOL_MAX_ENV = "BANDI_PG_POOL_MAX"
PG_POOL_TIMEOUT_ENV = "BANDI_PG_POOL_TIMEOUT_S"
PG_STATEMENT_TIMEOUT_MS_ENV = "BANDI_PG_STATEMENT_TIMEOUT_MS"
SCHEMA_VERSION = "bandi-pg-ha/1.2"

LOGICAL_BACKUP_TABLES: tuple[str, ...] = (
    "bandi_kv_documents",
    "bandi_event_chain",
    "bandi_distributed_jobs",
    "bandi_run_events",
)

# 逻辑备份严禁外带在线易失凭据/会话/邀请令牌（防离线备份包被重放窃取在线会话）
LOGICAL_BACKUP_EXCLUDED_NAMESPACES: frozenset[str] = frozenset(
    {
        "browser_auth",
        "portal_session",
        "portal_invite",
        "portal_otp",
        "mcp_session",
        "oidc_state",
    }
)

# PostgreSQL 生产 DDL（Active-Active：FOR UPDATE 哈希链序列化 + FOR UPDATE SKIP LOCKED 分布式队列 + 混合索引列）
POSTGRES_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS bandi_kv_documents (
        namespace TEXT NOT NULL,
        doc_key TEXT NOT NULL,
        engagement_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        version BIGINT NOT NULL DEFAULT 1,
        sha256 TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        lookup_hash TEXT NOT NULL DEFAULT '',
        expires_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (namespace, doc_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bandi_kv_eng
    ON bandi_kv_documents (engagement_id, namespace)
    """,
    """
    CREATE TABLE IF NOT EXISTS bandi_event_heads (
        engagement_id TEXT PRIMARY KEY,
        last_sequence BIGINT NOT NULL DEFAULT 0,
        last_hash TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bandi_event_chain (
        engagement_id TEXT NOT NULL,
        sequence BIGINT NOT NULL,
        event_id TEXT NOT NULL UNIQUE,
        event_type TEXT NOT NULL,
        actor TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        prev_hash TEXT NOT NULL,
        hash TEXT NOT NULL,
        PRIMARY KEY (engagement_id, sequence)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bandi_distributed_jobs (
        job_id TEXT PRIMARY KEY,
        engagement_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        job_phase TEXT NOT NULL,
        worker_id TEXT NOT NULL DEFAULT '',
        lease_expires_at TEXT NOT NULL DEFAULT '',
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        result_json TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bandi_jobs_claim
    ON bandi_distributed_jobs (job_phase, created_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS bandi_run_events (
        engagement_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        seq BIGINT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (engagement_id, run_id, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bandi_run_events_lookup
    ON bandi_run_events (engagement_id, run_id, seq)
    """,
)

# 向后兼容幂等 Schema 升级（旧库补列 + HOT fillfactor + 复合索引）
POSTGRES_V12_MIGRATION_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE bandi_kv_documents ADD COLUMN IF NOT EXISTS lookup_hash TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE bandi_kv_documents ADD COLUMN IF NOT EXISTS expires_at TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE bandi_kv_documents SET (fillfactor = 85)",
)

KV_SECONDARY_INDEX_STATEMENTS: tuple[str, ...] = (
    """
    CREATE INDEX IF NOT EXISTS idx_bandi_kv_lookup
    ON bandi_kv_documents (namespace, lookup_hash)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_bandi_kv_expires
    ON bandi_kv_documents (namespace, expires_at)
    """,
)

# 可选企业级 PostgreSQL 事件链不可变触发器 DDL（启用后 BANDI_EVENT_VERIFY_MODE=auto 可安全解锁 O(1) 追加）
POSTGRES_IMMUTABILITY_TRIGGER_DDL: tuple[str, ...] = (
    """
    CREATE OR REPLACE FUNCTION bandi_prevent_event_chain_mutation()
    RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'bandi_event_chain is append-only (ALCOA+ immutability enforced)';
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    DROP TRIGGER IF EXISTS trg_bandi_event_chain_immutable ON bandi_event_chain
    """,
    """
    CREATE TRIGGER trg_bandi_event_chain_immutable
    BEFORE UPDATE OR DELETE ON bandi_event_chain
    FOR EACH ROW EXECUTE FUNCTION bandi_prevent_event_chain_mutation()
    """,
)


class HaStorageError(RuntimeError):
    """高可用仓储配置、乐观锁冲突、事务或哈希链校验错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def sanitize_dsn_summary(dsn: str) -> dict[str, Any]:
    """脱敏提取 PostgreSQL DSN 主机/端口/库名摘要（严禁回显用户名或密码）。"""
    raw = str(dsn or "").strip()
    if not raw:
        return {"configured": False, "host": "", "port": 0, "database": "", "sslmode": ""}
    try:
        parsed = urllib.parse.urlsplit(raw)
        qs = urllib.parse.parse_qs(parsed.query)
        return {
            "configured": True,
            "host": str(parsed.hostname or ""),
            "port": int(parsed.port or 5432),
            "database": parsed.path.lstrip("/"),
            "sslmode": str((qs.get("sslmode") or [""])[0]),
        }
    except ValueError:
        return {"configured": True, "host": "redacted", "port": 0, "database": "", "sslmode": ""}


def _default_pg_connect(dsn: str) -> Any:
    """优先使用 psycopg v3，其次 psycopg2（均不强绑主仓核心依赖）。"""
    for mod_name in ("psycopg", "psycopg2"):
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        return mod.connect(dsn)
    raise HaStorageError(
        "postgres_driver_missing",
        "未安装 PostgreSQL 驱动（请安装可选扩展：uv pip install 'bandi-core[postgres]' 或 psycopg）",
    )


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        return max(lo, min(hi, int(raw)))
    except ValueError:
        return default


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        return max(lo, min(hi, float(raw)))
    except ValueError:
        return default


def _try_create_pg_pool(
    dsn: str,
    *,
    min_size: int,
    max_size: int,
    timeout_s: float,
    statement_timeout_ms: int = 10000,
) -> Any:
    """若已安装可选 psycopg_pool，构建有界保守连接池（建连时一次配置 autocommit+statement_timeout，省 2 次 RTT）。"""
    enabled = str(os.environ.get(PG_POOL_ENABLED_ENV, "1") or "1").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        return None
    try:
        pool_mod = importlib.import_module("psycopg_pool")
    except ImportError:
        return None
    pool_cls = getattr(pool_mod, "ConnectionPool", None)
    if pool_cls is None:
        return None
    timeout_arg = f"{max(500, min(120000, int(statement_timeout_ms)))}ms"

    def _configure_conn(conn: Any) -> None:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('statement_timeout', %s, false)", (timeout_arg,))

    return pool_cls(
        conninfo=dsn,
        min_size=min_size,
        max_size=max_size,
        timeout=timeout_s,
        max_lifetime=1800.0,
        configure=_configure_conn,
        open=True,
    )


__all__ = [
    "HaStorageError",
    "KV_SECONDARY_INDEX_STATEMENTS",
    "LOGICAL_BACKUP_EXCLUDED_NAMESPACES",
    "LOGICAL_BACKUP_TABLES",
    "PG_POOL_ENABLED_ENV",
    "PG_POOL_MAX_ENV",
    "PG_POOL_MIN_ENV",
    "PG_POOL_TIMEOUT_ENV",
    "PG_STATEMENT_TIMEOUT_MS_ENV",
    "POSTGRES_DDL_STATEMENTS",
    "POSTGRES_DSN_ENV",
    "POSTGRES_IMMUTABILITY_TRIGGER_DDL",
    "POSTGRES_V12_MIGRATION_STATEMENTS",
    "SCHEMA_VERSION",
    "STORAGE_BACKEND_ENV",
    "_default_pg_connect",
    "_env_float",
    "_env_int",
    "_try_create_pg_pool",
    "sanitize_dsn_summary",
]
