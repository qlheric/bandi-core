"""可选 PostgreSQL Active-Active 多副本高可用仓储与 SKIP LOCKED 分布式作业队列（v3.0.0）。

架构边界（严守反证 1 结论与 R1/R2/R6 红线）：
1. **双模平滑切换**：默认仍为零数据库 `FileStateRepository`（小公司/气隙单机零负担）；
   大企业通过 `BANDI_STORAGE_BACKEND=postgres` + `BANDI_POSTGRES_DSN` 无缝启用真 Active-Active 多活；
2. **零分叉事件哈希链**：使用 `bandi_event_heads` 行级悲观锁（PostgreSQL `SELECT ... FOR UPDATE`）
   在单 ACID 事务内严格递增 `sequence` 并按 `v2.fde.events` 完全一致的规范 JSON 算法计算
   `sha256(record_without_hash)`，多 Pod 并发写入绝不分叉；
3. **跨 Pod 分布式作业队列**：使用 PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` 实现无双领、
   跨 Pod 心跳续约、跨 Pod 原子取消标志与宕机租约自动回收；
4. **纯参数化静态 SQL（零 f-string 拼接）**，支持任意标准 DB-API 2.0 PostgreSQL 驱动（`psycopg` /
   `psycopg2`）及本地零网络事务型 SQLite 协议同构后端（用于离线单测与单机验证）；
5. **双向无损迁出/迁入**：支持将 PostgreSQL 活跃项目导出回标准 File-First 目录，无缝对接离线 ALCOA+
   合规包与 `bandi-edge verify-bundle` 验真。
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import urllib.parse
import uuid
from typing import Any, Callable, Mapping, Sequence

from . import events as fde_events
from . import otel_genai_metrics
from . import store as fde_store
from .models import ARD, AcceptanceCriterion, Engagement, Evidence, GoLivePacket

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


class HaStorageError(RuntimeError):
    """高可用仓储配置、乐观锁冲突、事务或哈希链校验错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat(timespec="seconds")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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


def _try_create_pg_pool(dsn: str, *, min_size: int, max_size: int, timeout_s: float) -> Any:
    """若已安装可选 psycopg_pool，构建有界保守连接池（防多副本打爆 PG max_connections）。"""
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
    return pool_cls(
        conninfo=dsn,
        min_size=min_size,
        max_size=max_size,
        timeout=timeout_s,
        max_lifetime=1800.0,
        open=True,
    )


class PostgresStateRepository:
    """满足 StateRepository 协议的高可用关系型仓储（PostgreSQL Active-Active + 连接池 + 离线 SQLite 同构模式）。"""

    def __init__(
        self,
        *,
        dsn: str = "",
        dialect: str = "postgres",
        connect_fn: Callable[[], Any] | None = None,
        sqlite_path: Path | None = None,
        pool_min_size: int | None = None,
        pool_max_size: int | None = None,
        pool_timeout_s: float | None = None,
        statement_timeout_ms: int | None = None,
    ) -> None:
        clean_dialect = str(dialect or "postgres").strip().lower()
        if clean_dialect not in ("postgres", "sqlite"):
            raise HaStorageError("invalid_dialect", f"不支持的仓储方言：{clean_dialect}")
        self.dialect = clean_dialect
        self._dsn = str(dsn or "").strip()
        self._sqlite_path = Path(sqlite_path) if sqlite_path is not None else None
        self._pool: Any = None
        self._pool_timeouts: int = 0
        self._tx_lock = threading.Lock()
        self._active_tx_conns: set[int] = set()
        self._pool_min_size = max(1, min(16, int(pool_min_size))) if pool_min_size is not None else _env_int(PG_POOL_MIN_ENV, 1, 1, 16)
        raw_max = int(pool_max_size) if pool_max_size is not None else _env_int(PG_POOL_MAX_ENV, 8, 1, 64)
        self._pool_max_size = max(self._pool_min_size, min(64, raw_max))
        self._pool_timeout_s = max(0.2, min(60.0, float(pool_timeout_s))) if pool_timeout_s is not None else _env_float(PG_POOL_TIMEOUT_ENV, 5.0, 0.5, 60.0)
        self._statement_timeout_ms = (
            max(500, min(120000, int(statement_timeout_ms)))
            if statement_timeout_ms is not None
            else _env_int(PG_STATEMENT_TIMEOUT_MS_ENV, 10000, 500, 120000)
        )
        if connect_fn is not None:
            self._connect_fn = connect_fn
        elif clean_dialect == "sqlite":
            if self._sqlite_path is None:
                raise HaStorageError("invalid_config", "sqlite 同构模式必须提供 sqlite_path")
            self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
            db_path_str = str(self._sqlite_path)

            def _open_sqlite() -> sqlite3.Connection:
                conn = sqlite3.connect(db_path_str, timeout=15.0, isolation_level=None)
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
                return conn

            self._connect_fn = _open_sqlite
        else:
            if not self._dsn:
                raise HaStorageError("missing_dsn", f"PostgreSQL 模式必须设置 {POSTGRES_DSN_ENV}")
            dsn_val = self._dsn
            self._pool = _try_create_pg_pool(
                dsn_val,
                min_size=self._pool_min_size,
                max_size=self._pool_max_size,
                timeout_s=self._pool_timeout_s,
            )
            self._connect_fn = lambda: _default_pg_connect(dsn_val)
        self._ph = "%s" if self.dialect == "postgres" else "?"

    def close(self) -> None:
        """关闭连接池（幂等，释放 PG 连接避免进程/测试退出泄露）。"""
        pool = self._pool
        self._pool = None
        if pool is not None:
            try:
                pool.close()
            except Exception:  # noqa: BLE001
                pass

    def pool_stats(self) -> dict[str, Any]:
        """返回低基数脱敏连接池态势并同步刷新 Prometheus 指标。"""
        if self._pool is None:
            return {
                "pooled": False,
                "dialect": self.dialect,
                "min_size": 0,
                "max_size": 0,
                "pool_size": 0,
                "pool_available": 0,
                "requests_waiting": 0,
                "requests_num": 0,
                "pool_timeouts": self._pool_timeouts,
                "statement_timeout_ms": self._statement_timeout_ms,
            }
        raw_stats = self._pool.get_stats() if hasattr(self._pool, "get_stats") else {}
        pool_size = int(raw_stats.get("pool_size", 0) or 0)
        pool_avail = int(raw_stats.get("pool_available", 0) or 0)
        waiting = int(raw_stats.get("requests_waiting", 0) or 0)
        reqs = int(raw_stats.get("requests_num", 0) or 0)
        otel_genai_metrics.METRICS.record_pg_pool_snapshot(
            pool_size=pool_size,
            pool_available=pool_avail,
            requests_waiting=waiting,
            max_size=self._pool_max_size,
        )
        return {
            "pooled": True,
            "dialect": self.dialect,
            "min_size": self._pool_min_size,
            "max_size": self._pool_max_size,
            "pool_size": pool_size,
            "pool_available": pool_avail,
            "requests_waiting": waiting,
            "requests_num": reqs,
            "pool_timeouts": self._pool_timeouts,
            "statement_timeout_ms": self._statement_timeout_ms,
        }

    def _sql(self, base_sql: str) -> str:
        """将标准参数化静态 SQL 映射到目标方言（PostgreSQL 用 %s，SQLite 去行锁子句）。"""
        if self.dialect == "postgres":
            return base_sql.replace("?", "%s")
        return base_sql.replace(" FOR UPDATE SKIP LOCKED", "").replace(" FOR UPDATE", "")

    def _acquire_conn(self) -> Any:
        if self._pool is not None:
            try:
                conn = self._pool.getconn(timeout=self._pool_timeout_s)
            except Exception as exc:  # noqa: BLE001
                if "timeout" in type(exc).__name__.lower() or "timeout" in str(exc).lower():
                    self._pool_timeouts += 1
                    otel_genai_metrics.METRICS.record_pg_pool_timeout()
                    raise HaStorageError(
                        "pool_timeout",
                        f"PostgreSQL 连接池繁忙（max={self._pool_max_size}，等待超 {self._pool_timeout_s}s）",
                    ) from None
                raise
            self.pool_stats()
            return conn
        return self._connect_fn()

    def _release_conn(self, conn: Any, *, rollback_if_pooled: bool = False) -> None:
        if self._pool is not None:
            try:
                if rollback_if_pooled:
                    conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._pool.putconn(conn)
            except Exception:  # noqa: BLE001
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            return
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    def _apply_local_timeouts(self, cur: Any) -> None:
        """PostgreSQL 下强制事务级 statement_timeout（is_local=true，归还连接池绝不污染状态）。"""
        if self.dialect == "postgres":
            cur.execute("SELECT set_config('statement_timeout', %s, true)", (f"{self._statement_timeout_ms}ms",))

    def _open_tx(self) -> Any:
        conn = self._acquire_conn()
        if self.dialect == "sqlite":
            conn.execute("BEGIN IMMEDIATE")
        elif self.dialect == "postgres":
            try:
                with conn.cursor() as cur:
                    self._apply_local_timeouts(cur)
            except Exception:
                self._release_conn(conn, rollback_if_pooled=True)
                raise
        with self._tx_lock:
            self._active_tx_conns.add(id(conn))
        return conn

    def _open_read(self) -> Any:
        conn = self._acquire_conn()
        if self.dialect == "postgres":
            try:
                with conn.cursor() as cur:
                    self._apply_local_timeouts(cur)
            except Exception:
                self._release_conn(conn, rollback_if_pooled=True)
                raise
        return conn

    def _close_read(self, conn: Any) -> None:
        self._release_conn(conn, rollback_if_pooled=True)

    def _pg_xact_lock(self, cur: Any, lock_key: str) -> None:
        """在 PostgreSQL 事务内获取 64 位事务级咨询锁（hashtextextended 防 32 位哈希碰撞）。"""
        if self.dialect == "postgres":
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(lock_key),))

    def _close_tx(self, conn: Any, *, commit: bool) -> None:
        cid = id(conn)
        with self._tx_lock:
            if cid not in self._active_tx_conns:
                return
            self._active_tx_conns.discard(cid)
        try:
            if commit:
                try:
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    raise
            else:
                conn.rollback()
        finally:
            self._release_conn(conn, rollback_if_pooled=False)

    def _pg_schema_ready(self, cur: Any) -> tuple[bool, set[str], bool]:
        """纯只读探测 PostgreSQL 是否已具备全部 5 张表、v1.2 列及 fillfactor（绝不拿 AccessExclusiveLock）。"""
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name IN ("
            "'bandi_kv_documents','bandi_event_heads','bandi_event_chain',"
            "'bandi_distributed_jobs','bandi_run_events')"
        )
        tables = {str(r[0]) for r in cur.fetchall()}
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'bandi_kv_documents'"
        )
        kv_cols = {str(r[0]) for r in cur.fetchall()}
        cur.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = current_schema() AND tablename = 'bandi_kv_documents' "
            "AND indexname IN ('idx_bandi_kv_lookup', 'idx_bandi_kv_expires')"
        )
        kv_indexes = {str(r[0]) for r in cur.fetchall()}
        cur.execute(
            "SELECT COALESCE(array_to_string(c.reloptions, ','), '') "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = current_schema() AND c.relname = 'bandi_kv_documents'"
        )
        opt_row = cur.fetchone()
        has_fillfactor = bool(opt_row and "fillfactor=85" in str(opt_row[0] or ""))
        all_ready = (
            len(tables) == 5
            and {"lookup_hash", "expires_at"} <= kv_cols
            and len(kv_indexes) == 2
            and has_fillfactor
        )
        return all_ready, kv_cols, has_fillfactor

    def ensure_schema(self) -> dict[str, Any]:
        """幂等初始化 Active-Active 仓储与分布式队列全部表结构，并按需零锁升级 v1.2 混合索引列。"""
        if self.dialect == "postgres":
            # 快速只读路径：滚动升级 / 多副本扩容时若表与 v1.2 列均已就绪，零 DDL 零 AccessExclusiveLock 直接返回
            r_conn = self._open_read()
            try:
                r_cur = r_conn.cursor()
                ready, _cols, _ff = self._pg_schema_ready(r_cur)
            finally:
                self._close_read(r_conn)
            if ready:
                return {
                    "ok": True,
                    "schema_version": SCHEMA_VERSION,
                    "dialect": self.dialect,
                    "tables": [
                        "bandi_kv_documents",
                        "bandi_event_heads",
                        "bandi_event_chain",
                        "bandi_distributed_jobs",
                        "bandi_run_events",
                    ],
                }

        conn = self._open_tx()
        try:
            cur = conn.cursor()
            if self.dialect == "postgres":
                # 多 Pod 同时冷启动时串行化 DDL，并在锁内双检，避免重复 ALTER TABLE 触发 AccessExclusiveLock 死锁
                self._pg_xact_lock(cur, "schema_bootstrap:bandi_ha")
                ready, kv_cols, has_fillfactor = self._pg_schema_ready(cur)
                if not ready:
                    for stmt in POSTGRES_DDL_STATEMENTS:
                        cur.execute(self._sql(stmt))
                    _r2, kv_cols, has_fillfactor = self._pg_schema_ready(cur)
                    if "lookup_hash" not in kv_cols:
                        cur.execute(POSTGRES_V12_MIGRATION_STATEMENTS[0])
                    if "expires_at" not in kv_cols:
                        cur.execute(POSTGRES_V12_MIGRATION_STATEMENTS[1])
                    if not has_fillfactor:
                        cur.execute(POSTGRES_V12_MIGRATION_STATEMENTS[2])
                    for idx_stmt in KV_SECONDARY_INDEX_STATEMENTS:
                        cur.execute(self._sql(idx_stmt))
            else:
                for stmt in POSTGRES_DDL_STATEMENTS:
                    cur.execute(self._sql(stmt))
                cur.execute("PRAGMA table_info(bandi_kv_documents)")
                existing_cols = {str(r[1]) for r in cur.fetchall()}
                if "lookup_hash" not in existing_cols:
                    cur.execute("ALTER TABLE bandi_kv_documents ADD COLUMN lookup_hash TEXT NOT NULL DEFAULT ''")
                if "expires_at" not in existing_cols:
                    cur.execute("ALTER TABLE bandi_kv_documents ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")
                for idx_stmt in KV_SECONDARY_INDEX_STATEMENTS:
                    cur.execute(self._sql(idx_stmt))
            self._close_tx(conn, commit=True)
        except Exception:
            self._close_tx(conn, commit=False)
            raise
        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "dialect": self.dialect,
            "tables": [
                "bandi_kv_documents",
                "bandi_event_heads",
                "bandi_event_chain",
                "bandi_distributed_jobs",
                "bandi_run_events",
            ],
        }

    # ------------------------------------------------------------------
    # 通用带版本乐观锁与混合索引列的文档 KV 读写
    # ------------------------------------------------------------------
    def _put_doc(
        self,
        namespace: str,
        doc_key: str,
        engagement_id: str,
        payload: Mapping[str, Any],
        *,
        expected_version: int | None = None,
        lookup_hash: str | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        raw = _canonical_json(payload)
        digest = _sha256_text(raw)
        now = _now_iso()
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            self._pg_xact_lock(cur, f"kv:{namespace}:{doc_key}")
            cur.execute(
                self._sql(
                    "SELECT version, lookup_hash, expires_at FROM bandi_kv_documents "
                    "WHERE namespace = ? AND doc_key = ? FOR UPDATE"
                ),
                (namespace, doc_key),
            )
            row = cur.fetchone()
            if row is None:
                if expected_version is not None and expected_version != 0:
                    raise HaStorageError("version_conflict", f"{namespace}/{doc_key} 预期版本 {expected_version} 但文档不存在")
                new_ver = 1
                lh_val = "" if lookup_hash is None else str(lookup_hash)
                exp_val = "" if expires_at is None else str(expires_at)
                cur.execute(
                    self._sql(
                        "INSERT INTO bandi_kv_documents "
                        "(namespace, doc_key, engagement_id, payload_json, version, sha256, updated_at, lookup_hash, expires_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (namespace, doc_key, engagement_id, raw, new_ver, digest, now, lh_val, exp_val),
                )
            else:
                cur_ver = int(row[0])
                if expected_version is not None and cur_ver != expected_version:
                    raise HaStorageError(
                        "version_conflict",
                        f"{namespace}/{doc_key} 乐观锁冲突（当前版本 {cur_ver} != 预期 {expected_version}）",
                    )
                new_ver = cur_ver + 1
                lh_val = str(row[1] or "") if lookup_hash is None else str(lookup_hash)
                exp_val = str(row[2] or "") if expires_at is None else str(expires_at)
                cur.execute(
                    self._sql(
                        "UPDATE bandi_kv_documents "
                        "SET payload_json = ?, version = ?, sha256 = ?, updated_at = ?, lookup_hash = ?, expires_at = ? "
                        "WHERE namespace = ? AND doc_key = ?"
                    ),
                    (raw, new_ver, digest, now, lh_val, exp_val, namespace, doc_key),
                )
            self._close_tx(conn, commit=True)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="put_doc", status="ok")
            return {"version": new_ver, "sha256": digest, "updated_at": now}
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="put_doc", status="error")
            raise

    def _get_doc(self, namespace: str, doc_key: str) -> tuple[dict[str, Any], int, str] | None:
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT payload_json, version, sha256 FROM bandi_kv_documents "
                    "WHERE namespace = ? AND doc_key = ?"
                ),
                (namespace, doc_key),
            )
            row = cur.fetchone()
        finally:
            self._close_read(conn)
        if row is None:
            return None
        raw_text, ver, stored_sha = str(row[0]), int(row[1]), str(row[2])
        if _sha256_text(raw_text) != stored_sha:
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="get_doc", status="error")
            raise HaStorageError("corrupt", f"{namespace}/{doc_key} 存储校验和被篡改")
        otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="get_doc", status="ok")
        parsed = json.loads(raw_text)
        return parsed, ver, stored_sha

    def put_document(
        self,
        namespace: str,
        doc_key: str,
        engagement_id: str,
        payload: Mapping[str, Any],
        *,
        expected_version: int | None = None,
        lookup_hash: str | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        """写入带 SHA-256 完整性校验、可选乐观锁及可选二级索引列的通用 JSON 文档。"""
        return self._put_doc(
            str(namespace),
            str(doc_key),
            str(engagement_id),
            dict(payload),
            expected_version=expected_version,
            lookup_hash=lookup_hash,
            expires_at=expires_at,
        )

    def find_document_by_lookup_hash(
        self,
        namespace: str,
        lookup_hash: str,
        *,
        skip_corrupt: bool = False,
    ) -> tuple[str, dict[str, Any]] | None:
        """通过 (namespace, lookup_hash) 复合索引 O(1) 定位文档并校验 SHA-256。"""
        clean_hash = str(lookup_hash or "").strip()
        if not clean_hash:
            return None
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT doc_key, payload_json, sha256 FROM bandi_kv_documents "
                    "WHERE namespace = ? AND lookup_hash = ? LIMIT 1"
                ),
                (str(namespace), clean_hash),
            )
            row = cur.fetchone()
        finally:
            self._close_read(conn)
        if row is None:
            return None
        dkey, raw_text, stored_sha = str(row[0]), str(row[1]), str(row[2])
        if _sha256_text(raw_text) != stored_sha:
            if skip_corrupt:
                return None
            raise HaStorageError("corrupt", f"{namespace}/{dkey} 存储校验和被篡改")
        try:
            parsed = json.loads(raw_text)
        except ValueError:
            if skip_corrupt:
                return None
            raise HaStorageError("corrupt", f"{namespace}/{dkey} JSON 损坏") from None
        if not isinstance(parsed, dict):
            return None
        otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="lookup_hash", status="ok")
        return dkey, parsed

    def purge_expired_documents(
        self,
        namespace: str,
        now_iso: str = "",
        *,
        limit: int = 200,
    ) -> int:
        """有界分批清理指定命名空间内已过期文档（按 expires_at <= now_iso 限额删除，避免长事务锁表）。"""
        cutoff = str(now_iso or _now_iso())
        batch_limit = max(1, min(1000, int(limit)))
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT doc_key FROM bandi_kv_documents "
                    "WHERE namespace = ? AND expires_at <> '' AND expires_at <= ? "
                    "ORDER BY expires_at ASC LIMIT ?"
                ),
                (str(namespace), cutoff, batch_limit),
            )
            keys = [str(r[0]) for r in cur.fetchall()]
            deleted = 0
            for dkey in keys:
                cur.execute(
                    self._sql("DELETE FROM bandi_kv_documents WHERE namespace = ? AND doc_key = ?"),
                    (str(namespace), dkey),
                )
                deleted += int(getattr(cur, "rowcount", 0) or 0)
            self._close_tx(conn, commit=True)
            if deleted > 0:
                otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="purge_ttl", status="ok")
            return deleted
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    def get_document(self, namespace: str, doc_key: str) -> dict[str, Any] | None:
        """读取指定命名空间下的 JSON 文档，校验 SHA-256，缺失返回 None。"""
        found = self._get_doc(str(namespace), str(doc_key))
        return dict(found[0]) if found is not None else None

    def get_document_with_version(self, namespace: str, doc_key: str) -> tuple[dict[str, Any] | None, int]:
        """读取文档与其乐观锁版本号，缺失返回 `(None, 0)`。"""
        found = self._get_doc(str(namespace), str(doc_key))
        if found is None:
            return None, 0
        return dict(found[0]), int(found[1])

    def pop_document(self, namespace: str, doc_key: str) -> dict[str, Any] | None:
        """在单事务咨询锁内原子读取并删除一次性文档（彻底消除跨 Pod 令牌重放竞态）。"""
        ns, key = str(namespace), str(doc_key)
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            self._pg_xact_lock(cur, f"kv:{ns}:{key}")
            cur.execute(
                self._sql(
                    "SELECT payload_json, sha256 FROM bandi_kv_documents "
                    "WHERE namespace = ? AND doc_key = ? FOR UPDATE"
                ),
                (ns, key),
            )
            row = cur.fetchone()
            if row is None:
                self._close_tx(conn, commit=True)
                return None
            raw_text, stored_sha = str(row[0]), str(row[1])
            if _sha256_text(raw_text) != stored_sha:
                raise HaStorageError("corrupt", f"{ns}/{key} 存储校验和被篡改")
            cur.execute(
                self._sql("DELETE FROM bandi_kv_documents WHERE namespace = ? AND doc_key = ?"),
                (ns, key),
            )
            self._close_tx(conn, commit=True)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="pop_doc", status="ok")
            parsed = json.loads(raw_text)
            return dict(parsed) if isinstance(parsed, dict) else None
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="pop_doc", status="error")
            raise

    def list_documents(
        self,
        namespace: str,
        *,
        engagement_id: str = "",
        skip_corrupt: bool = False,
    ) -> list[tuple[str, dict[str, Any]]]:
        """按 doc_key 升序列出指定命名空间下全部已校验文档。"""
        conn = self._open_read()
        try:
            cur = conn.cursor()
            if engagement_id:
                cur.execute(
                    self._sql(
                        "SELECT doc_key, payload_json, sha256 FROM bandi_kv_documents "
                        "WHERE namespace = ? AND engagement_id = ? ORDER BY doc_key ASC"
                    ),
                    (str(namespace), str(engagement_id)),
                )
            else:
                cur.execute(
                    self._sql(
                        "SELECT doc_key, payload_json, sha256 FROM bandi_kv_documents "
                        "WHERE namespace = ? ORDER BY doc_key ASC"
                    ),
                    (str(namespace),),
                )
            rows = cur.fetchall()
        finally:
            self._close_read(conn)
        out: list[tuple[str, dict[str, Any]]] = []
        for dkey, raw_text, stored_sha in rows:
            raw_str = str(raw_text)
            if _sha256_text(raw_str) != str(stored_sha):
                if skip_corrupt:
                    continue
                raise HaStorageError("corrupt", f"{namespace}/{dkey} 存储校验和被篡改")
            try:
                parsed = json.loads(raw_str)
            except ValueError:
                if skip_corrupt:
                    continue
                raise HaStorageError("corrupt", f"{namespace}/{dkey} JSON 损坏") from None
            if isinstance(parsed, dict):
                out.append((str(dkey), parsed))
        return out

    def delete_document(self, namespace: str, doc_key: str) -> bool:
        """原子删除指定命名空间下的 JSON 文档。"""
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql("DELETE FROM bandi_kv_documents WHERE namespace = ? AND doc_key = ?"),
                (str(namespace), str(doc_key)),
            )
            deleted = int(getattr(cur, "rowcount", 0) or 0) > 0
            self._close_tx(conn, commit=True)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="delete_doc", status="ok")
            return deleted
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="delete_doc", status="error")
            raise

    # ------------------------------------------------------------------
    # StateRepository 核心领域接口实现
    # ------------------------------------------------------------------
    def save_engagement(self, item: Engagement, *, expected_version: int | None = None) -> Path:
        eid = fde_store.validate_safe_id(item.engagement_id, "engagement_id")
        self._put_doc("engagement", eid, eid, asdict(item), expected_version=expected_version)
        return Path(f"pg://engagement/{eid}")

    def load_engagement(self, engagement_id: str) -> Engagement:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        found = self._get_doc("engagement", eid)
        if found is None:
            raise KeyError(f"Engagement 不存在：{eid}")
        return Engagement(**found[0])

    def list_engagements(
        self,
        *,
        tenant_id: str = "",
        stage: str = "",
        data_level: str = "",
        customer: str = "",
        q: str = "",
    ) -> list[dict[str, Any]]:
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT payload_json, version, sha256, updated_at FROM bandi_kv_documents "
                    "WHERE namespace = ? ORDER BY doc_key ASC"
                ),
                ("engagement",),
            )
            rows = cur.fetchall()
        finally:
            self._close_read(conn)
        needle = str(q or "").strip().lower()
        out: list[dict[str, Any]] = []
        for raw_text, ver, sha, upd in rows:
            if _sha256_text(str(raw_text)) != str(sha):
                raise HaStorageError("corrupt", "engagement 存储校验和异常")
            doc = json.loads(str(raw_text))
            if tenant_id and doc.get("tenant_id") != tenant_id:
                continue
            if stage and doc.get("stage") != stage:
                continue
            if data_level and doc.get("data_level") != data_level:
                continue
            if customer and str(customer).lower() not in str(doc.get("customer") or "").lower():
                continue
            if needle:
                hay = f"{doc.get('engagement_id','')} {doc.get('customer','')} {doc.get('title','')}".lower()
                if needle not in hay:
                    continue
            out.append({**doc, "storage_version": int(ver), "updated_at": str(upd)})
        return out

    def save_ard(self, item: ARD, *, expected_version: int | None = None) -> Path:
        eid = fde_store.validate_safe_id(item.engagement_id, "engagement_id")
        key = f"{eid}:v{int(item.version)}"
        self._put_doc("ard", key, eid, asdict(item), expected_version=expected_version)
        return Path(f"pg://ard/{key}")

    def load_ard(self, engagement_id: str, version: int) -> ARD:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        found = self._get_doc("ard", f"{eid}:v{int(version)}")
        if found is None:
            raise KeyError(f"ARD 不存在：{eid} v{version}")
        data = dict(found[0])
        data["non_goals"] = tuple(data.get("non_goals") or ())
        data["assumptions"] = tuple(data.get("assumptions") or ())
        ac_fields = set(AcceptanceCriterion.__dataclass_fields__)
        data["acceptance"] = tuple(
            AcceptanceCriterion(**{k: v for k, v in row.items() if k in ac_fields})
            for row in data.get("acceptance") or ()
        )
        return ARD(**data)

    def save_evidence(self, item: Evidence, *, expected_version: int | None = None) -> Path:
        eid = fde_store.validate_safe_id(item.engagement_id, "engagement_id")
        ev_id = fde_store.validate_safe_id(item.evidence_id, "evidence_id")
        key = f"{eid}:{ev_id}"
        self._put_doc("evidence", key, eid, asdict(item), expected_version=expected_version)
        return Path(f"pg://evidence/{key}")

    def load_evidence(self, engagement_id: str, evidence_id: str) -> Evidence:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        ev_id = fde_store.validate_safe_id(evidence_id, "evidence_id")
        found = self._get_doc("evidence", f"{eid}:{ev_id}")
        if found is None:
            raise KeyError(f"Evidence 不存在：{eid}/{ev_id}")
        data = dict(found[0])
        data["ac_ids"] = tuple(data.get("ac_ids") or ())
        if "ard_version" in data:
            data["ard_version"] = int(data.get("ard_version") or 0)
        if "ac_digests" in data:
            raw_digests = data.get("ac_digests")
            data["ac_digests"] = dict(raw_digests) if isinstance(raw_digests, dict) else {}
        return Evidence(**data)

    def save_packet(self, item: GoLivePacket) -> Path:
        eid = fde_store.validate_safe_id(item.engagement_id, "engagement_id")
        self._put_doc("packet", eid, eid, asdict(item))
        return Path(f"pg://packet/{eid}")

    def load_packet(self, engagement_id: str) -> GoLivePacket:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        found = self._get_doc("packet", eid)
        if found is None:
            raise KeyError(f"GoLivePacket 不存在：{eid}")
        data = dict(found[0])
        data["evidence_ids"] = tuple(data.get("evidence_ids") or ())
        data["signoffs"] = tuple(data.get("signoffs") or ())
        return GoLivePacket(**data)

    def get_engagement_detail(self, engagement_id: str) -> dict[str, Any]:
        eng = self.load_engagement(engagement_id)
        eid = eng.engagement_id
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT namespace, payload_json FROM bandi_kv_documents "
                    "WHERE engagement_id = ? ORDER BY namespace, doc_key"
                ),
                (eid,),
            )
            docs = cur.fetchall()
            cur.execute(
                self._sql(
                    "SELECT COUNT(*) FROM bandi_event_chain WHERE engagement_id = ?"
                ),
                (eid,),
            )
            ev_count = int((cur.fetchone() or (0,))[0])
        finally:
            self._close_read(conn)
        ards = [json.loads(str(p)) for ns, p in docs if ns == "ard"]
        evidences = [json.loads(str(p)) for ns, p in docs if ns == "evidence"]
        packets = [json.loads(str(p)) for ns, p in docs if ns == "packet"]
        return {
            "engagement": asdict(eng),
            "ard": ards[-1] if ards else None,
            "evidence": evidences,
            "packet": packets[-1] if packets else None,
            "events_count": ev_count,
            "storage_backend": f"{self.dialect}_active_active",
        }

    def index_status(self) -> dict[str, Any]:
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(self._sql("SELECT COUNT(*) FROM bandi_kv_documents WHERE namespace = ?"), ("engagement",))
            eng_cnt = int((cur.fetchone() or (0,))[0])
            cur.execute(self._sql("SELECT COUNT(*) FROM bandi_event_chain"))
            evt_cnt = int((cur.fetchone() or (0,))[0])
            cur.execute(self._sql("SELECT COUNT(*) FROM bandi_distributed_jobs"))
            job_cnt = int((cur.fetchone() or (0,))[0])
        finally:
            self._close_read(conn)
        return {
            "backend": f"{self.dialect}_active_active",
            "schema_version": SCHEMA_VERSION,
            "engagements_count": eng_cnt,
            "events_count": evt_cnt,
            "distributed_jobs_count": job_cnt,
            "active_active_ready": self.dialect == "postgres",
        }

    # ------------------------------------------------------------------
    # Active-Active 严序事件哈希链（SELECT ... FOR UPDATE 零分叉）
    # ------------------------------------------------------------------
    def append_event_chain(
        self,
        engagement_id: str,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        actor: str = "fde@local",
        occurred_at: str = "",
    ) -> dict[str, Any]:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        if event_type not in fde_events.EVENT_TYPES:
            raise HaStorageError("invalid_event_type", f"未知事件类型：{event_type}")
        ts = str(occurred_at or _now_iso())
        event_id = f"evt_{uuid.uuid4().hex[:16]}"
        clean_actor = str(actor or "fde@local").strip() or "fde@local"
        payload_dict = dict(payload)

        conn = self._open_tx()
        try:
            cur = conn.cursor()
            self._pg_xact_lock(cur, f"evt_chain:{eid}")
            cur.execute(
                self._sql(
                    "SELECT last_sequence, last_hash FROM bandi_event_heads "
                    "WHERE engagement_id = ? FOR UPDATE"
                ),
                (eid,),
            )
            head = cur.fetchone()
            if head is None:
                prev_seq = 0
                prev_hash = fde_events.ZERO_HASH
            else:
                prev_seq = int(head[0])
                prev_hash = str(head[1])

            next_seq = prev_seq + 1
            body = {
                "sequence": next_seq,
                "event_id": event_id,
                "engagement_id": eid,
                "event_type": event_type,
                "actor": clean_actor,
                "occurred_at": ts,
                "payload": payload_dict,
                "prev_hash": prev_hash,
            }
            rec_hash = _sha256_text(_canonical_json(body))
            record = {**body, "hash": rec_hash}

            cur.execute(
                self._sql(
                    "INSERT INTO bandi_event_chain "
                    "(engagement_id, sequence, event_id, event_type, actor, occurred_at, payload_json, prev_hash, hash) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    eid,
                    next_seq,
                    event_id,
                    event_type,
                    clean_actor,
                    ts,
                    _canonical_json(payload_dict),
                    prev_hash,
                    rec_hash,
                ),
            )
            if head is None:
                cur.execute(
                    self._sql(
                        "INSERT INTO bandi_event_heads (engagement_id, last_sequence, last_hash) "
                        "VALUES (?, ?, ?)"
                    ),
                    (eid, next_seq, rec_hash),
                )
            else:
                cur.execute(
                    self._sql(
                        "UPDATE bandi_event_heads SET last_sequence = ?, last_hash = ? "
                        "WHERE engagement_id = ?"
                    ),
                    (next_seq, rec_hash, eid),
                )
            self._close_tx(conn, commit=True)
            return record
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    def load_event_chain(self, engagement_id: str) -> list[dict[str, Any]]:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT sequence, event_id, engagement_id, event_type, actor, occurred_at, "
                    "payload_json, prev_hash, hash "
                    "FROM bandi_event_chain WHERE engagement_id = ? ORDER BY sequence ASC"
                ),
                (eid,),
            )
            rows = cur.fetchall()
        finally:
            self._close_read(conn)
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "sequence": int(r[0]),
                    "event_id": str(r[1]),
                    "engagement_id": str(r[2]),
                    "event_type": str(r[3]),
                    "actor": str(r[4]),
                    "occurred_at": str(r[5]),
                    "payload": json.loads(str(r[6])),
                    "prev_hash": str(r[7]),
                    "hash": str(r[8]),
                }
            )
        return out

    def append_validated_event(
        self,
        engagement_id: str,
        builder_fn: Callable[[list[dict[str, Any]]], dict[str, Any]],
    ) -> dict[str, Any]:
        """在单 ACID 行锁事务内执行领域语义校验并原子追加事件哈希链（与 events.py 单一真相源）。"""
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            self._pg_xact_lock(cur, f"evt_chain:{eid}")
            cur.execute(
                self._sql(
                    "SELECT last_sequence, last_hash FROM bandi_event_heads "
                    "WHERE engagement_id = ? FOR UPDATE"
                ),
                (eid,),
            )
            head = cur.fetchone()
            cur.execute(
                self._sql(
                    "SELECT sequence, event_id, engagement_id, event_type, actor, occurred_at, "
                    "payload_json, prev_hash, hash "
                    "FROM bandi_event_chain WHERE engagement_id = ? ORDER BY sequence ASC"
                ),
                (eid,),
            )
            rows = cur.fetchall()
            existing: list[dict[str, Any]] = [
                {
                    "sequence": int(r[0]),
                    "event_id": str(r[1]),
                    "engagement_id": str(r[2]),
                    "event_type": str(r[3]),
                    "actor": str(r[4]),
                    "occurred_at": str(r[5]),
                    "payload": json.loads(str(r[6])),
                    "prev_hash": str(r[7]),
                    "hash": str(r[8]),
                }
                for r in rows
            ]
            record = builder_fn(existing)
            next_seq = int(record["sequence"])
            rec_hash = str(record["hash"])
            cur.execute(
                self._sql(
                    "INSERT INTO bandi_event_chain "
                    "(engagement_id, sequence, event_id, event_type, actor, occurred_at, payload_json, prev_hash, hash) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    eid,
                    next_seq,
                    str(record["event_id"]),
                    str(record["event_type"]),
                    str(record["actor"]),
                    str(record["occurred_at"]),
                    _canonical_json(record["payload"]),
                    str(record["prev_hash"]),
                    rec_hash,
                ),
            )
            if head is None:
                cur.execute(
                    self._sql(
                        "INSERT INTO bandi_event_heads (engagement_id, last_sequence, last_hash) "
                        "VALUES (?, ?, ?)"
                    ),
                    (eid, next_seq, rec_hash),
                )
            else:
                cur.execute(
                    self._sql(
                        "UPDATE bandi_event_heads SET last_sequence = ?, last_hash = ? "
                        "WHERE engagement_id = ?"
                    ),
                    (next_seq, rec_hash, eid),
                )
            self._close_tx(conn, commit=True)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_event", status="ok")
            return record
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_event", status="error")
            raise

    # ------------------------------------------------------------------
    # Active-Active 跨 Pod 实时事件流（bandi_run_events：Pod A 写，Pod B SSE 追流）
    # ------------------------------------------------------------------
    def append_run_event(
        self,
        engagement_id: str,
        run_id: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        """原子递增 seq 写入分布式步进事件流（同时支撑 AC Worker 跨 Pod SSE 与 Portal 顺序日志）。"""
        eid = str(engagement_id or "").strip()
        rid = str(run_id or "").strip()
        if not eid or not rid:
            raise HaStorageError("invalid", "engagement_id 与 run_id 不能为空")
        now = _now_iso()
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            self._pg_xact_lock(cur, f"run_evt:{eid}:{rid}")
            cur.execute(
                self._sql(
                    "SELECT seq FROM bandi_run_events "
                    "WHERE engagement_id = ? AND run_id = ? ORDER BY seq DESC LIMIT 1 FOR UPDATE"
                ),
                (eid, rid),
            )
            last_row = cur.fetchone()
            next_seq = (int(last_row[0]) if last_row is not None else 0) + 1
            event_doc = dict(payload)
            if "seq" not in event_doc or int(event_doc.get("seq") or 0) <= 0:
                event_doc["seq"] = next_seq
            else:
                next_seq = max(next_seq, int(event_doc["seq"]))
                event_doc["seq"] = next_seq
            cur.execute(
                self._sql(
                    "INSERT INTO bandi_run_events (engagement_id, run_id, seq, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?)"
                ),
                (eid, rid, next_seq, _canonical_json(event_doc), now),
            )
            self._close_tx(conn, commit=True)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_stream", status="ok")
            return event_doc
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_stream", status="error")
            raise

    def read_run_events_after(
        self,
        engagement_id: str,
        run_id: str,
        *,
        after_seq: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """按 seq > after_seq 顺序拉取跨 Pod 分布式事件切片，返回 `(events, last_seq)`。"""
        eid = str(engagement_id or "").strip()
        rid = str(run_id or "").strip()
        cursor = max(0, int(after_seq))
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT seq, payload_json FROM bandi_run_events "
                    "WHERE engagement_id = ? AND run_id = ? AND seq > ? ORDER BY seq ASC"
                ),
                (eid, rid, cursor),
            )
            rows = cur.fetchall()
        finally:
            self._close_read(conn)
        out: list[dict[str, Any]] = []
        last_seq = cursor
        for seq_val, raw_json in rows:
            s_int = int(seq_val)
            if s_int > last_seq:
                last_seq = s_int
            parsed = json.loads(str(raw_json))
            if isinstance(parsed, dict):
                out.append(parsed)
        return out, last_seq

    def read_recent_run_events(
        self,
        engagement_id: str,
        run_id: str,
        *,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """按 seq 倒序有界分页读取最近事件（SQL LIMIT，杜绝全表扫入内存）。"""
        eid = str(engagement_id or "").strip()
        rid = str(run_id or "").strip()
        cap = max(1, min(2000, int(limit)))
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT payload_json FROM bandi_run_events "
                    "WHERE engagement_id = ? AND run_id = ? "
                    "ORDER BY seq DESC LIMIT ?"
                ),
                (eid, rid, cap),
            )
            rows = cur.fetchall()
        finally:
            self._close_read(conn)
        out: list[dict[str, Any]] = []
        for (raw_json,) in rows:
            parsed = json.loads(str(raw_json))
            if isinstance(parsed, dict):
                out.append(parsed)
        return out

    def verify_event_chain(self, engagement_id: str) -> dict[str, Any]:
        """全链逐条重算 SHA-256 与 prev_hash 连续性校验（与 v2/fde/events.py 100% 同构）。"""
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        records = self.load_event_chain(eid)
        prev = fde_events.ZERO_HASH
        for idx, rec in enumerate(records, start=1):
            if int(rec["sequence"]) != idx or rec["prev_hash"] != prev:
                return {"valid": False, "count": len(records), "broken_at_sequence": idx}
            body = {k: v for k, v in rec.items() if k != "hash"}
            if _sha256_text(_canonical_json(body)) != rec["hash"]:
                return {"valid": False, "count": len(records), "broken_at_sequence": idx}
            prev = str(rec["hash"])
        return {"valid": True, "count": len(records), "tail_hash": prev}

    # ------------------------------------------------------------------
    # Active-Active SKIP LOCKED 分布式作业队列（跨 Pod 无双领 + 跨 Pod 取消 + 租约回收）
    # ------------------------------------------------------------------
    def enqueue_job(
        self,
        engagement_id: str,
        kind: str,
        payload: Mapping[str, Any],
        *,
        job_id: str = "",
    ) -> dict[str, Any]:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        jid = str(job_id or f"job_{uuid.uuid4().hex[:16]}").strip()
        now = _now_iso()
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "INSERT INTO bandi_distributed_jobs "
                    "(job_id, engagement_id, kind, payload_json, job_phase, worker_id, "
                    "lease_expires_at, cancel_requested, result_json, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (jid, eid, str(kind), _canonical_json(dict(payload)), "queued", "", "", 0, "", now, now),
            )
            self._close_tx(conn, commit=True)
        except Exception:
            self._close_tx(conn, commit=False)
            raise
        return {"job_id": jid, "engagement_id": eid, "kind": str(kind), "job_phase": "queued", "created_at": now}

    def claim_next_job(self, worker_id: str, *, lease_seconds: int = 60) -> dict[str, Any] | None:
        """原子认领下一个待执行作业（PostgreSQL 使用 FOR UPDATE SKIP LOCKED 避免多 Pod 冲突）。"""
        wid = str(worker_id or "").strip()
        if not wid:
            raise HaStorageError("invalid", "worker_id 不能为空")
        now_dt = _now_utc()
        now = now_dt.isoformat(timespec="seconds")
        lease_until = (now_dt + timedelta(seconds=max(5, int(lease_seconds)))).isoformat(timespec="seconds")
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT job_id, engagement_id, kind, payload_json, cancel_requested "
                    "FROM bandi_distributed_jobs WHERE job_phase = ? "
                    "ORDER BY created_at ASC, job_id ASC LIMIT 1 FOR UPDATE SKIP LOCKED"
                ),
                ("queued",),
            )
            row = cur.fetchone()
            if row is None:
                self._close_tx(conn, commit=True)
                return None
            jid, eid, kind, pjson, cancel_req = str(row[0]), str(row[1]), str(row[2]), str(row[3]), int(row[4])
            cur.execute(
                self._sql(
                    "UPDATE bandi_distributed_jobs "
                    "SET job_phase = ?, worker_id = ?, lease_expires_at = ?, updated_at = ? "
                    "WHERE job_id = ?"
                ),
                ("running", wid, lease_until, now, jid),
            )
            self._close_tx(conn, commit=True)
            return {
                "job_id": jid,
                "engagement_id": eid,
                "kind": kind,
                "payload": json.loads(pjson),
                "job_phase": "running",
                "worker_id": wid,
                "lease_expires_at": lease_until,
                "cancel_requested": bool(cancel_req),
            }
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    def request_cancel_job(self, job_id: str) -> dict[str, Any]:
        """跨 Pod 原子设置取消标志（若仍在 queued 则直接置 cancelled）。"""
        now = _now_iso()
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql("SELECT job_phase FROM bandi_distributed_jobs WHERE job_id = ? FOR UPDATE"),
                (job_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HaStorageError("not_found", f"作业不存在：{job_id}")
            phase = str(row[0])
            new_phase = "cancelled" if phase == "queued" else phase
            cur.execute(
                self._sql(
                    "UPDATE bandi_distributed_jobs "
                    "SET cancel_requested = ?, job_phase = ?, updated_at = ? WHERE job_id = ?"
                ),
                (1, new_phase, now, job_id),
            )
            self._close_tx(conn, commit=True)
            return {"job_id": job_id, "job_phase": new_phase, "cancel_requested": True}
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    def heartbeat_job(self, job_id: str, worker_id: str, *, lease_seconds: int = 60) -> dict[str, Any]:
        """续约正在运行作业的租约并返回跨 Pod 取消信号。"""
        now_dt = _now_utc()
        now = now_dt.isoformat(timespec="seconds")
        lease_until = (now_dt + timedelta(seconds=max(5, int(lease_seconds)))).isoformat(timespec="seconds")
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT worker_id, job_phase, cancel_requested FROM bandi_distributed_jobs "
                    "WHERE job_id = ? FOR UPDATE"
                ),
                (job_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HaStorageError("not_found", f"作业不存在：{job_id}")
            if str(row[0]) != worker_id or str(row[1]) != "running":
                raise HaStorageError("lease_lost", "作业租约已丢失或不再属于当前工作节点")
            cur.execute(
                self._sql(
                    "UPDATE bandi_distributed_jobs SET lease_expires_at = ?, updated_at = ? WHERE job_id = ?"
                ),
                (lease_until, now, job_id),
            )
            self._close_tx(conn, commit=True)
            return {"job_id": job_id, "lease_expires_at": lease_until, "cancel_requested": bool(int(row[2]))}
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    def complete_job(
        self,
        job_id: str,
        worker_id: str,
        final_phase: str,
        result: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if final_phase not in ("succeeded", "failed", "cancelled", "interrupted"):
            raise HaStorageError("invalid", f"非法终态：{final_phase}")
        now = _now_iso()
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT worker_id, job_phase FROM bandi_distributed_jobs WHERE job_id = ? FOR UPDATE"
                ),
                (job_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HaStorageError("not_found", f"作业不存在：{job_id}")
            if str(row[0]) != worker_id:
                raise HaStorageError("lease_lost", "仅持租约节点可写终态")
            cur.execute(
                self._sql(
                    "UPDATE bandi_distributed_jobs "
                    "SET job_phase = ?, result_json = ?, updated_at = ? WHERE job_id = ?"
                ),
                (final_phase, _canonical_json(dict(result or {})), now, job_id),
            )
            self._close_tx(conn, commit=True)
            return {"job_id": job_id, "job_phase": final_phase, "updated_at": now}
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    def reclaim_expired_leases(self, *, now_iso: str = "") -> list[str]:
        """回收宕机 Pod 遗留的过期租约作业（标记为 interrupted，绝不悄悄重跑破坏 R4）。"""
        cutoff = str(now_iso or _now_iso())
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql(
                    "SELECT job_id FROM bandi_distributed_jobs "
                    "WHERE job_phase = ? AND lease_expires_at <> ? AND lease_expires_at < ? "
                    "FOR UPDATE SKIP LOCKED"
                ),
                ("running", "", cutoff),
            )
            expired_ids = [str(r[0]) for r in cur.fetchall()]
            for jid in expired_ids:
                cur.execute(
                    self._sql(
                        "UPDATE bandi_distributed_jobs "
                        "SET job_phase = ?, updated_at = ? WHERE job_id = ?"
                    ),
                    ("interrupted", cutoff, jid),
                )
            self._close_tx(conn, commit=True)
            return expired_ids
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    # ------------------------------------------------------------------
    # 无损导出到标准 File-First 目录（对接离线 ALCOA+ 归档与 bandi-edge 验真）
    # ------------------------------------------------------------------
    def export_engagement_to_files(self, engagement_id: str, out_data_dir: Path) -> dict[str, Any]:
        """将关系型库内指定项目及事件哈希链无损导出至 File-First 目录，供离线归档验真。"""
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        eng = self.load_engagement(eid)
        target_root = Path(out_data_dir)
        fde_store.save_engagement(target_root, eng)

        detail = self.get_engagement_detail(eid)
        if isinstance(detail.get("ard"), dict):
            fde_store.save_ard(target_root, ARD(**detail["ard"]))
        for ev_dict in detail.get("evidence") or []:
            fde_store.save_evidence(target_root, Evidence(**ev_dict))
        if isinstance(detail.get("packet"), dict):
            fde_store.save_packet(target_root, GoLivePacket(**detail["packet"]))

        chain = self.load_event_chain(eid)
        if chain:
            log_path = fde_events.event_log_path(target_root, eid)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            lines = [_canonical_json(rec) for rec in chain]
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {
            "ok": True,
            "engagement_id": eid,
            "events_exported": len(chain),
            "evidence_exported": len(detail.get("evidence") or []),
        }

    # ------------------------------------------------------------------
    # v3.4.0：流式一致性逻辑快照导出 & 隔离沙箱恢复（防 1Gi K8s Pod OOM）
    # ------------------------------------------------------------------
    def export_logical_snapshot_stream(
        self,
        on_table_page: Callable[[str, list[dict[str, Any]]], None],
        *,
        page_size: int = 500,
    ) -> dict[str, Any]:
        """在单一只读一致快照事务内按主键游标分页流式导出 4 张 HA 核心表（恒定低内存）。"""
        limit = max(50, min(2000, int(page_size)))
        counts: dict[str, int] = {t: 0 for t in LOGICAL_BACKUP_TABLES}
        conn = self._acquire_conn()
        try:
            cur = conn.cursor()
            if self.dialect == "postgres":
                # 必须作为事务首条语句设置快照隔离级，确保 4 张表跨表时间点严格一致
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                export_timeout_ms = max(self._statement_timeout_ms, 60000)
                cur.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (f"{export_timeout_ms}ms",),
                )
            else:
                conn.execute("BEGIN")

            # 1) bandi_kv_documents（keyset 分页，跳过在线易失会话命名空间）
            last_ns = ""
            last_key = ""
            first_page = True
            while True:
                if first_page:
                    cur.execute(
                        self._sql(
                            "SELECT namespace, doc_key, engagement_id, version, payload_json, "
                            "sha256, updated_at, lookup_hash, expires_at "
                            "FROM bandi_kv_documents ORDER BY namespace, doc_key LIMIT ?"
                        ),
                        (limit,),
                    )
                    first_page = False
                else:
                    cur.execute(
                        self._sql(
                            "SELECT namespace, doc_key, engagement_id, version, payload_json, "
                            "sha256, updated_at, lookup_hash, expires_at "
                            "FROM bandi_kv_documents "
                            "WHERE (namespace > ?) OR (namespace = ? AND doc_key > ?) "
                            "ORDER BY namespace, doc_key LIMIT ?"
                        ),
                        (last_ns, last_ns, last_key, limit),
                    )
                raw_rows = cur.fetchall()
                if not raw_rows:
                    break
                page_items: list[dict[str, Any]] = []
                for row in raw_rows:
                    ns = str(row[0])
                    dk = str(row[1])
                    last_ns, last_key = ns, dk
                    if ns in LOGICAL_BACKUP_EXCLUDED_NAMESPACES:
                        continue
                    page_items.append(
                        {
                            "namespace": ns,
                            "doc_key": dk,
                            "engagement_id": str(row[2] or ""),
                            "version": int(row[3] or 1),
                            "payload_json": str(row[4]),
                            "payload_sha256": str(row[5]),
                            "updated_at": str(row[6] or ""),
                            "lookup_hash": str(row[7] or ""),
                            "expires_at": str(row[8] or ""),
                        }
                    )
                if page_items:
                    counts["bandi_kv_documents"] += len(page_items)
                    on_table_page("bandi_kv_documents", page_items)
                if len(raw_rows) < limit:
                    break

            # 2) bandi_event_chain（按 engagement_id, sequence 严序导出，含完整规范记录供离线哈希链验真）
            last_eid = ""
            last_seq = -1
            first_page = True
            while True:
                if first_page:
                    cur.execute(
                        self._sql(
                            "SELECT engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                            "payload_json, prev_hash, hash "
                            "FROM bandi_event_chain ORDER BY engagement_id, sequence LIMIT ?"
                        ),
                        (limit,),
                    )
                    first_page = False
                else:
                    cur.execute(
                        self._sql(
                            "SELECT engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                            "payload_json, prev_hash, hash "
                            "FROM bandi_event_chain "
                            "WHERE (engagement_id > ?) OR (engagement_id = ? AND sequence > ?) "
                            "ORDER BY engagement_id, sequence LIMIT ?"
                        ),
                        (last_eid, last_eid, last_seq, limit),
                    )
                raw_rows = cur.fetchall()
                if not raw_rows:
                    break
                page_items = []
                for row in raw_rows:
                    eid = str(row[0])
                    seq = int(row[1])
                    ev_id = str(row[2])
                    ev_type = str(row[3])
                    ev_actor = str(row[4])
                    occurred_at = str(row[5])
                    raw_ev_payload = str(row[6])
                    prev_h = str(row[7])
                    ev_h = str(row[8])
                    last_eid, last_seq = eid, seq
                    full_rec = {
                        "sequence": seq,
                        "event_id": ev_id,
                        "engagement_id": eid,
                        "event_type": ev_type,
                        "actor": ev_actor,
                        "occurred_at": occurred_at,
                        "payload": json.loads(raw_ev_payload),
                        "prev_hash": prev_h,
                        "hash": ev_h,
                    }
                    page_items.append(
                        {
                            "engagement_id": eid,
                            "seq": seq,
                            "event_id": ev_id,
                            "event_type": ev_type,
                            "actor": ev_actor,
                            "occurred_at": occurred_at,
                            "event_payload_json": raw_ev_payload,
                            "prev_hash": prev_h,
                            "event_hash": ev_h,
                            "payload_json": _canonical_json(full_rec),
                        }
                    )
                counts["bandi_event_chain"] += len(page_items)
                on_table_page("bandi_event_chain", page_items)
                if len(raw_rows) < limit:
                    break

            # 3) bandi_distributed_jobs（按 job_id 游标导出）
            last_jid = ""
            first_page = True
            while True:
                if first_page:
                    cur.execute(
                        self._sql(
                            "SELECT job_id, engagement_id, kind, job_phase, worker_id, lease_expires_at, "
                            "cancel_requested, payload_json, result_json, created_at, updated_at "
                            "FROM bandi_distributed_jobs ORDER BY job_id LIMIT ?"
                        ),
                        (limit,),
                    )
                    first_page = False
                else:
                    cur.execute(
                        self._sql(
                            "SELECT job_id, engagement_id, kind, job_phase, worker_id, lease_expires_at, "
                            "cancel_requested, payload_json, result_json, created_at, updated_at "
                            "FROM bandi_distributed_jobs WHERE job_id > ? ORDER BY job_id LIMIT ?"
                        ),
                        (last_jid, limit),
                    )
                raw_rows = cur.fetchall()
                if not raw_rows:
                    break
                page_items = []
                for row in raw_rows:
                    jid = str(row[0])
                    last_jid = jid
                    page_items.append(
                        {
                            "job_id": jid,
                            "engagement_id": str(row[1] or ""),
                            "kind": str(row[2] or ""),
                            "job_phase": str(row[3] or ""),
                            "worker_id": str(row[4] or ""),
                            "lease_expires_at": str(row[5] or ""),
                            "cancel_requested": int(row[6] or 0),
                            "payload_json": str(row[7] or "{}"),
                            "result_json": str(row[8] or ""),
                            "created_at": str(row[9] or ""),
                            "updated_at": str(row[10] or ""),
                        }
                    )
                counts["bandi_distributed_jobs"] += len(page_items)
                on_table_page("bandi_distributed_jobs", page_items)
                if len(raw_rows) < limit:
                    break

            # 4) bandi_run_events（按 engagement_id, run_id, seq 游标导出）
            last_reid = ""
            last_rid = ""
            last_rseq = -1
            first_page = True
            while True:
                if first_page:
                    cur.execute(
                        self._sql(
                            "SELECT engagement_id, run_id, seq, payload_json, created_at "
                            "FROM bandi_run_events ORDER BY engagement_id, run_id, seq LIMIT ?"
                        ),
                        (limit,),
                    )
                    first_page = False
                else:
                    cur.execute(
                        self._sql(
                            "SELECT engagement_id, run_id, seq, payload_json, created_at "
                            "FROM bandi_run_events "
                            "WHERE (engagement_id > ?) OR (engagement_id = ? AND run_id > ?) "
                            "OR (engagement_id = ? AND run_id = ? AND seq > ?) "
                            "ORDER BY engagement_id, run_id, seq LIMIT ?"
                        ),
                        (last_reid, last_reid, last_rid, last_reid, last_rid, last_rseq, limit),
                    )
                raw_rows = cur.fetchall()
                if not raw_rows:
                    break
                page_items = []
                for row in raw_rows:
                    reid = str(row[0])
                    rid = str(row[1])
                    rseq = int(row[2])
                    last_reid, last_rid, last_rseq = reid, rid, rseq
                    page_items.append(
                        {
                            "engagement_id": reid,
                            "run_id": rid,
                            "seq": rseq,
                            "payload_json": str(row[3] or "{}"),
                            "created_at": str(row[4] or ""),
                        }
                    )
                counts["bandi_run_events"] += len(page_items)
                on_table_page("bandi_run_events", page_items)
                if len(raw_rows) < limit:
                    break

            return {
                "dialect": self.dialect,
                "schema_version": SCHEMA_VERSION,
                "table_counts": counts,
                "excluded_namespaces": sorted(LOGICAL_BACKUP_EXCLUDED_NAMESPACES),
            }
        finally:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            self._release_conn(conn, rollback_if_pooled=False)

    def restore_logical_snapshot_rows(self, table_name: str, rows: Sequence[Mapping[str, Any]]) -> int:
        """向隔离沙箱库写入一页逻辑备份行（强校验表白名单与 payload_sha256，防篡改恢复）。"""
        if table_name not in LOGICAL_BACKUP_TABLES:
            raise HaStorageError("invalid_table", f"非法备份表名：{table_name}")
        if not rows:
            return 0
        conn = self._open_tx()
        inserted = 0
        try:
            cur = conn.cursor()
            if table_name == "bandi_kv_documents":
                for row in rows:
                    ns = str(row.get("namespace") or "")
                    dk = str(row.get("doc_key") or "")
                    if not ns or not dk:
                        raise HaStorageError("corrupt", "bandi_kv_documents 缺少主键")
                    if ns in LOGICAL_BACKUP_EXCLUDED_NAMESPACES:
                        continue
                    payload_json = str(row.get("payload_json") or "")
                    expected_sha = str(row.get("payload_sha256") or "")
                    if _sha256_text(payload_json) != expected_sha:
                        raise HaStorageError("corrupt", f"逻辑备份行摘要校验失败：{ns}/{dk}")
                    try:
                        json.loads(payload_json)
                    except ValueError as exc:
                        raise HaStorageError("corrupt", f"逻辑备份 JSON 损坏：{ns}/{dk}") from exc
                    cur.execute(
                        self._sql(
                            "INSERT INTO bandi_kv_documents "
                            "(namespace, doc_key, engagement_id, version, payload_json, "
                            "sha256, updated_at, lookup_hash, expires_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                        ),
                        (
                            ns,
                            dk,
                            str(row.get("engagement_id") or ""),
                            int(row.get("version") or 1),
                            payload_json,
                            expected_sha,
                            str(row.get("updated_at") or _now_iso()),
                            str(row.get("lookup_hash") or ""),
                            str(row.get("expires_at") or ""),
                        ),
                    )
                    inserted += 1
            elif table_name == "bandi_event_chain":
                heads: dict[str, tuple[int, str]] = {}
                for row in rows:
                    eid = str(row.get("engagement_id") or "")
                    raw_seq = row.get("seq")
                    if isinstance(raw_seq, bool):
                        raise HaStorageError("corrupt", f"bandi_event_chain seq 类型非法：{eid}")
                    seq = int(raw_seq or 0)
                    prev_h = str(row.get("prev_hash") or "")
                    ev_h = str(row.get("event_hash") or "")
                    ev_id = str(row.get("event_id") or "")
                    ev_type = str(row.get("event_type") or "")
                    ev_actor = str(row.get("actor") or "")
                    occurred_at = str(row.get("occurred_at") or _now_iso())
                    ev_payload_json = str(row.get("event_payload_json") or "{}")
                    if not eid or seq <= 0 or not ev_h or not ev_id:
                        raise HaStorageError("corrupt", f"bandi_event_chain 行非法：{eid}#{seq}")
                    cur.execute(
                        self._sql(
                            "INSERT INTO bandi_event_chain "
                            "(engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                            "payload_json, prev_hash, hash) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                        ),
                        (eid, seq, ev_id, ev_type, ev_actor, occurred_at, ev_payload_json, prev_h, ev_h),
                    )
                    prev_head = heads.get(eid)
                    if prev_head is None or seq > prev_head[0]:
                        heads[eid] = (seq, ev_h)
                    inserted += 1
                for eid, (h_seq, h_hash) in heads.items():
                    cur.execute(
                        self._sql(
                            "INSERT INTO bandi_event_heads (engagement_id, last_sequence, last_hash) "
                            "VALUES (?, ?, ?) "
                            "ON CONFLICT (engagement_id) DO UPDATE SET "
                            "last_sequence = CASE WHEN excluded.last_sequence > bandi_event_heads.last_sequence "
                            "THEN excluded.last_sequence ELSE bandi_event_heads.last_sequence END, "
                            "last_hash = CASE WHEN excluded.last_sequence > bandi_event_heads.last_sequence "
                            "THEN excluded.last_hash ELSE bandi_event_heads.last_hash END"
                        ),
                        (eid, h_seq, h_hash),
                    )
            elif table_name == "bandi_distributed_jobs":
                for row in rows:
                    jid = str(row.get("job_id") or "")
                    if not jid:
                        raise HaStorageError("corrupt", "bandi_distributed_jobs 缺少 job_id")
                    cur.execute(
                        self._sql(
                            "INSERT INTO bandi_distributed_jobs "
                            "(job_id, engagement_id, kind, job_phase, worker_id, lease_expires_at, "
                            "cancel_requested, payload_json, result_json, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                        ),
                        (
                            jid,
                            str(row.get("engagement_id") or ""),
                            str(row.get("kind") or row.get("task_id") or ""),
                            str(row.get("job_phase") or "queued"),
                            str(row.get("worker_id") or ""),
                            str(row.get("lease_expires_at") or ""),
                            int(row.get("cancel_requested") or 0),
                            str(row.get("payload_json") or "{}"),
                            str(row.get("result_json") or ""),
                            str(row.get("created_at") or _now_iso()),
                            str(row.get("updated_at") or _now_iso()),
                        ),
                    )
                    inserted += 1
            elif table_name == "bandi_run_events":
                for row in rows:
                    eid = str(row.get("engagement_id") or "")
                    rid = str(row.get("run_id") or "")
                    raw_rseq = row.get("seq")
                    if isinstance(raw_rseq, bool):
                        raise HaStorageError("corrupt", "bandi_run_events seq 类型非法")
                    seq = int(raw_rseq or 0)
                    if not eid or not rid or seq <= 0:
                        raise HaStorageError("corrupt", "bandi_run_events 行非法")
                    cur.execute(
                        self._sql(
                            "INSERT INTO bandi_run_events "
                            "(engagement_id, run_id, seq, payload_json, created_at) "
                            "VALUES (?, ?, ?, ?, ?)"
                        ),
                        (eid, rid, seq, str(row.get("payload_json") or "{}"), str(row.get("created_at") or _now_iso())),
                    )
                    inserted += 1
            self._close_tx(conn, commit=True)
            return inserted
        except (TypeError, ValueError, OverflowError, sqlite3.IntegrityError) as exc:
            self._close_tx(conn, commit=False)
            raise HaStorageError("corrupt", f"逻辑备份行数据非法：{exc}") from exc
        except Exception:
            self._close_tx(conn, commit=False)
            raise


__all__ = [
    "LOGICAL_BACKUP_EXCLUDED_NAMESPACES",
    "LOGICAL_BACKUP_TABLES",
    "POSTGRES_DDL_STATEMENTS",
    "POSTGRES_DSN_ENV",
    "SCHEMA_VERSION",
    "STORAGE_BACKEND_ENV",
    "HaStorageError",
    "PostgresStateRepository",
    "sanitize_dsn_summary",
]
