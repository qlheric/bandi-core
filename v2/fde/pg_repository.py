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

import contextlib
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
from pathlib import Path
import sqlite3
import threading
import uuid
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import event_broker as fde_event_broker
from . import events as fde_events
from . import otel_genai_metrics
from . import pg_schema
from . import store as fde_store
from .models import ARD, AcceptanceCriterion, Engagement, Evidence, GoLivePacket
from .pg_schema import (
    HaStorageError,
    KV_SECONDARY_INDEX_STATEMENTS,
    LOGICAL_BACKUP_EXCLUDED_NAMESPACES,
    LOGICAL_BACKUP_TABLES,
    PG_POOL_ENABLED_ENV,
    PG_POOL_MAX_ENV,
    PG_POOL_MIN_ENV,
    PG_POOL_TIMEOUT_ENV,
    PG_STATEMENT_TIMEOUT_MS_ENV,
    POSTGRES_DDL_STATEMENTS,
    POSTGRES_DSN_ENV,
    POSTGRES_V12_MIGRATION_STATEMENTS,
    SCHEMA_VERSION,
    STORAGE_BACKEND_ENV,
    _default_pg_connect,
    _env_float,
    _env_int,
    _try_create_pg_pool,
    sanitize_dsn_summary,
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat(timespec="seconds")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pg_pipeline_supported() -> bool:
    try:
        mod = importlib.import_module("psycopg")
        pipe_cls = getattr(mod, "Pipeline", None)
        if pipe_cls is not None and callable(getattr(pipe_cls, "is_supported", None)):
            return bool(pipe_cls.is_supported())
    except ImportError:
        return False
    return False


class _ReadBatchState:
    """线程局部单次请求级 3 表只读快照（覆盖全量 51 持久域，不跨请求缓存，零陈旧读风险）。"""

    __slots__ = (
        "engagement_id",
        "all_engagements",
        "kv_by_key",
        "kv_by_ns_eid",
        "kv_by_ns",
        "streams",
        "event_rows_by_eid",
    )

    def __init__(self, *, engagement_id: str, all_engagements: bool) -> None:
        self.engagement_id = engagement_id
        self.all_engagements = all_engagements
        self.kv_by_key: dict[tuple[str, str], tuple[str, int, str, str]] = {}
        self.kv_by_ns_eid: dict[tuple[str, str], list[tuple[str, str, int, str, str]]] = {}
        self.kv_by_ns: dict[str, list[tuple[str, str, int, str, str]]] = {}
        self.streams: dict[tuple[str, str], list[tuple[int, str]]] = {}
        self.event_rows_by_eid: dict[str, list[tuple[Any, ...]]] = {}

    def covers_doc(self, namespace: str, doc_key: str) -> bool:
        if namespace in LOGICAL_BACKUP_EXCLUDED_NAMESPACES:
            return False
        if self.all_engagements:
            return True
        if namespace == "team_operators":
            return False
        if namespace == "engagement":
            return doc_key == self.engagement_id
        return True

    def covers_list(self, namespace: str, engagement_id: str) -> bool:
        if namespace in LOGICAL_BACKUP_EXCLUDED_NAMESPACES:
            return False
        if self.all_engagements:
            return True
        if engagement_id in (self.engagement_id, "__global__"):
            return True
        return False

    def covers_stream(self, engagement_id: str, run_id: str) -> bool:
        if not run_id.startswith("stream:"):
            return False
        if self.all_engagements:
            return True
        return engagement_id == self.engagement_id

    def covers_events(self, engagement_id: str) -> bool:
        return self.all_engagements or engagement_id == self.engagement_id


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
        self._uses_persistent_sqlite: bool = False
        self._uses_real_postgres: bool = bool(clean_dialect == "postgres" and connect_fn is None and bool(self._dsn))
        self._sqlite_local = threading.local()
        self._sqlite_conns_lock = threading.Lock()
        self._sqlite_conns: list[sqlite3.Connection] = []
        self._batch_local = threading.local()
        self._sql_count_lock = threading.Lock()
        self._sql_exec_count: int = 0
        self._pg_immutability_verified: bool | None = None
        self._ha_event_state_lock = threading.Lock()
        # eid -> (last_sequence, last_hash, validated_state)
        self._ha_event_state_cache: dict[str, tuple[int, str, dict[str, Any]]] = {}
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
            self._uses_persistent_sqlite = True
            db_path_str = str(self._sqlite_path)

            def _open_sqlite() -> sqlite3.Connection:
                conn = sqlite3.connect(db_path_str, timeout=15.0, isolation_level=None)
                conn.execute("PRAGMA busy_timeout = 15000")
                conn.execute("PRAGMA synchronous = NORMAL")
                conn.execute("PRAGMA temp_store = MEMORY")
                conn.execute("PRAGMA cache_size = -16000")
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
                statement_timeout_ms=self._statement_timeout_ms,
            )
            self._connect_fn = lambda: _default_pg_connect(dsn_val)
        self._ph = "%s" if self.dialect == "postgres" else "?"

    def close(self) -> None:
        """关闭连接池与全部线程局部 SQLite 持久连接（幂等，防止 Windows 文件句柄残留）。"""
        pool = self._pool
        self._pool = None
        if pool is not None:
            try:
                pool.close()
            except Exception as exc:  # noqa: BLE001
                _ = exc
        with self._sqlite_conns_lock:
            conns = list(self._sqlite_conns)
            self._sqlite_conns.clear()
        self._sqlite_local = threading.local()
        for sc in conns:
            try:
                sc.close()
            except sqlite3.Error as exc:
                _ = exc

    def _bump_sql_count(self, n: int = 1) -> None:
        with self._sql_count_lock:
            self._sql_exec_count += n

    @property
    def sql_query_count(self) -> int:
        with self._sql_count_lock:
            return self._sql_exec_count

    def reset_sql_query_count(self) -> None:
        with self._sql_count_lock:
            self._sql_exec_count = 0

    def _clear_thread_batch(self) -> None:
        self._batch_local.batch = None

    def _active_batch(self) -> _ReadBatchState | None:
        return getattr(self._batch_local, "batch", None)

    @contextlib.contextmanager
    def scoped_read_batch(
        self,
        *,
        engagement_id: str = "",
        all_engagements: bool = False,
    ) -> Iterator[None]:
        """单次请求级 3 表只读批量预取（覆盖全量 51 域；嵌套调用零成本复用外层批次；退出自动销毁）。"""
        clean_eid = fde_store.validate_safe_id(engagement_id, "engagement_id") if engagement_id else ""
        existing = self._active_batch()
        if existing is not None:
            if existing.all_engagements or (clean_eid and existing.engagement_id == clean_eid):
                yield
                return

        batch = _ReadBatchState(engagement_id=clean_eid, all_engagements=bool(all_engagements or not clean_eid))
        excluded = tuple(sorted(LOGICAL_BACKUP_EXCLUDED_NAMESPACES))
        if batch.all_engagements:
            q_kv = self._sql(
                "SELECT namespace, doc_key, engagement_id, payload_json, version, sha256, updated_at "
                "FROM bandi_kv_documents "
                "WHERE namespace NOT IN (?, ?, ?, ?, ?, ?) AND doc_key NOT LIKE 'harness:%' "
                "ORDER BY namespace ASC, doc_key ASC"
            )
            p_kv: tuple[Any, ...] = excluded
            q_st = self._sql(
                "SELECT engagement_id, run_id, seq, payload_json "
                "FROM bandi_run_events WHERE run_id LIKE ? "
                "ORDER BY engagement_id ASC, run_id ASC, seq ASC"
            )
            p_st: tuple[Any, ...] = ("stream:%",)
            q_ev = self._sql(
                "SELECT engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                "payload_json, prev_hash, hash "
                "FROM bandi_event_chain ORDER BY engagement_id ASC, sequence ASC"
            )
            p_ev: tuple[Any, ...] = ()
        else:
            q_kv = self._sql(
                "SELECT namespace, doc_key, engagement_id, payload_json, version, sha256, updated_at "
                "FROM bandi_kv_documents WHERE engagement_id IN (?, ?) AND doc_key NOT LIKE 'harness:%' "
                "ORDER BY namespace ASC, doc_key ASC"
            )
            p_kv = (clean_eid, "__global__")
            q_st = self._sql(
                "SELECT engagement_id, run_id, seq, payload_json "
                "FROM bandi_run_events WHERE engagement_id = ? AND run_id LIKE ? "
                "ORDER BY run_id ASC, seq ASC"
            )
            p_st = (clean_eid, "stream:%")
            q_ev = self._sql(
                "SELECT engagement_id, sequence, event_id, event_type, actor, occurred_at, "
                "payload_json, prev_hash, hash "
                "FROM bandi_event_chain WHERE engagement_id = ? ORDER BY sequence ASC"
            )
            p_ev = (clean_eid,)

        conn = self._open_read()
        try:
            use_pipe = (
                self.dialect == "postgres"
                and callable(getattr(conn, "pipeline", None))
                and _pg_pipeline_supported()
            )
            if use_pipe:
                with conn.pipeline():
                    with conn.cursor() as c1, conn.cursor() as c2, conn.cursor() as c3:
                        c1.execute(q_kv, p_kv)
                        c2.execute(q_st, p_st)
                        c3.execute(q_ev, p_ev)
                        kv_rows = c1.fetchall()
                        st_rows = c2.fetchall()
                        ev_rows = c3.fetchall()
            else:
                cur = conn.cursor()
                cur.execute(q_kv, p_kv)
                kv_rows = cur.fetchall()
                cur.execute(q_st, p_st)
                st_rows = cur.fetchall()
                cur.execute(q_ev, p_ev)
                ev_rows = cur.fetchall()
            self._bump_sql_count(3)
        finally:
            self._close_read(conn)

        for r in kv_rows:
            ns_v = str(r[0])
            dk_v = str(r[1])
            eid_v = str(r[2])
            raw_v = str(r[3])
            ver_v = int(r[4])
            sha_v = str(r[5])
            upd_v = str(r[6])
            batch.kv_by_key[(ns_v, dk_v)] = (raw_v, ver_v, sha_v, upd_v)
            entry = (dk_v, raw_v, ver_v, sha_v, upd_v)
            batch.kv_by_ns_eid.setdefault((ns_v, eid_v), []).append(entry)
            batch.kv_by_ns.setdefault(ns_v, []).append(entry)

        for r in st_rows:
            batch.streams.setdefault((str(r[0]), str(r[1])), []).append((int(r[2]), str(r[3])))

        for r in ev_rows:
            batch.event_rows_by_eid.setdefault(str(r[0]), []).append(tuple(r))

        prev = existing
        self._batch_local.batch = batch
        try:
            yield
        finally:
            self._batch_local.batch = prev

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
            return conn
        if self._uses_persistent_sqlite:
            conn = getattr(self._sqlite_local, "conn", None)
            if conn is not None:
                return conn
            conn = self._connect_fn()
            self._sqlite_local.conn = conn
            with self._sqlite_conns_lock:
                self._sqlite_conns.append(conn)
            return conn
        return self._connect_fn()

    def _release_conn(self, conn: Any, *, rollback_if_pooled: bool = False) -> None:
        if self._pool is not None:
            try:
                if rollback_if_pooled:
                    conn.rollback()
            except Exception as exc:  # noqa: BLE001
                _ = exc
            try:
                self._pool.putconn(conn)
            except Exception as exc:  # noqa: BLE001
                _ = exc
                try:
                    conn.close()
                except Exception as close_exc:  # noqa: BLE001
                    _ = close_exc
            return
        if self._uses_persistent_sqlite:
            try:
                if getattr(conn, "in_transaction", False):
                    conn.rollback()
            except sqlite3.Error as exc:
                _ = exc
            return
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001
            _ = exc

    def _apply_local_timeouts(self, cur: Any) -> None:
        """PostgreSQL 非池化直连模式下强制事务级 statement_timeout。"""
        if self.dialect == "postgres":
            cur.execute("SELECT set_config('statement_timeout', %s, true)", (f"{self._statement_timeout_ms}ms",))

    def _open_tx(self) -> Any:
        self._clear_thread_batch()
        conn = self._acquire_conn()
        if self.dialect == "sqlite":
            conn.execute("BEGIN IMMEDIATE")
        elif self.dialect == "postgres":
            if self._pool is not None:
                try:
                    if getattr(conn, "autocommit", False):
                        conn.autocommit = False
                except Exception:
                    self._release_conn(conn, rollback_if_pooled=True)
                    raise
            else:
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
        if self.dialect == "postgres" and self._pool is None:
            try:
                with conn.cursor() as cur:
                    self._apply_local_timeouts(cur)
            except Exception:
                self._release_conn(conn, rollback_if_pooled=True)
                raise
        return conn

    def _close_read(self, conn: Any) -> None:
        if self.dialect == "postgres" and self._pool is not None and getattr(conn, "autocommit", False):
            self._release_conn(conn, rollback_if_pooled=False)
            return
        self._release_conn(conn, rollback_if_pooled=True)

    def _pg_xact_lock(self, cur: Any, lock_key: str) -> None:
        """在 PostgreSQL 事务内获取 64 位事务级咨询锁（hashtextextended 防 32 位哈希碰撞）。"""
        if self.dialect == "postgres":
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(lock_key),))

    def _pg_notify_tx(
        self,
        cur: Any,
        topic: str,
        meta: Mapping[str, Any] | None = None,
    ) -> None:
        """在真实 PostgreSQL 事务内发送轻量 <128B pg_notify（仅在 COMMIT 时投递，ROLLBACK 自动丢弃）。"""
        if not self._uses_real_postgres or not topic:
            return
        payload = fde_event_broker.build_notify_payload(topic, meta)
        cur.execute("SELECT pg_notify(%s, %s)", (fde_event_broker.EVENT_CHANNEL, payload))

    @staticmethod
    def _notify_topic_for_doc(namespace: str, doc_key: str, engagement_id: str) -> tuple[str, dict[str, Any]] | None:
        if namespace == "worker_job" and ":" in doc_key:
            eid_part, rid_part = doc_key.split(":", 1)
            if eid_part and rid_part:
                return f"run:{eid_part}:{rid_part}", {"k": "job"}
        if namespace in (
            "portal_release_pointer",
            "portal_snapshot",
            "portal_approval",
            "portal_cr",
            "portal_upload",
            "engagement",
            "packet",
        ) and engagement_id and engagement_id != "__global__":
            return f"portal:{engagement_id}", {"k": namespace}
        return None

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
                    except Exception as rb_exc:  # noqa: BLE001
                        _ = rb_exc
                    raise
            else:
                conn.rollback()
        finally:
            if self.dialect == "postgres" and self._pool is not None:
                try:
                    conn.autocommit = True
                except Exception as ac_exc:  # noqa: BLE001
                    _ = ac_exc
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

        if self.dialect == "sqlite":
            # 仅在建表阶段开启一次 WAL 模式（持久化在 DB 头），避免多线程并发建连抢库头锁
            w_conn = self._acquire_conn()
            try:
                w_conn.execute("PRAGMA journal_mode = WAL")
            finally:
                self._release_conn(w_conn)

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
            notify_info = self._notify_topic_for_doc(namespace, doc_key, engagement_id)
            if notify_info is not None:
                self._pg_notify_tx(cur, notify_info[0], notify_info[1])
            self._close_tx(conn, commit=True)
            if notify_info is not None:
                fde_event_broker.publish_for_repo(self, notify_info[0], notify_info[1])
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="put_doc", status="ok")
            return {"version": new_ver, "sha256": digest, "updated_at": now}
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="put_doc", status="error")
            raise

    def _get_doc(self, namespace: str, doc_key: str) -> tuple[dict[str, Any], int, str] | None:
        batch = self._active_batch()
        if batch is not None and batch.covers_doc(namespace, doc_key):
            hit = batch.kv_by_key.get((namespace, doc_key))
            if hit is None:
                return None
            raw_text, ver, stored_sha, _upd = hit
            if _sha256_text(raw_text) != stored_sha:
                otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="get_doc", status="error")
                raise HaStorageError("corrupt", f"{namespace}/{doc_key} 存储校验和被篡改")
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="get_doc", status="ok")
            return json.loads(raw_text), ver, stored_sha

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
            self._bump_sql_count(1)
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
        ns_str = str(namespace)
        eid_str = str(engagement_id)
        batch = self._active_batch()
        if batch is not None and batch.covers_list(ns_str, eid_str):
            raw_entries = (
                batch.kv_by_ns_eid.get((ns_str, eid_str), ())
                if eid_str
                else batch.kv_by_ns.get(ns_str, ())
            )
            rows: Sequence[tuple[Any, ...]] = [(dk, raw_s, sha_s) for dk, raw_s, _v, sha_s, _u in raw_entries]
        else:
            conn = self._open_read()
            try:
                cur = conn.cursor()
                if eid_str:
                    cur.execute(
                        self._sql(
                            "SELECT doc_key, payload_json, sha256 FROM bandi_kv_documents "
                            "WHERE namespace = ? AND engagement_id = ? ORDER BY doc_key ASC"
                        ),
                        (ns_str, eid_str),
                    )
                else:
                    cur.execute(
                        self._sql(
                            "SELECT doc_key, payload_json, sha256 FROM bandi_kv_documents "
                            "WHERE namespace = ? ORDER BY doc_key ASC"
                        ),
                        (ns_str,),
                    )
                self._bump_sql_count(1)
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

    def delete_documents_by_engagement(self, namespace: str, engagement_id: str) -> int:
        """原子删除某项目在指定命名空间下的全部文档（纯参数化静态 SQL）。"""
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            cur.execute(
                self._sql("DELETE FROM bandi_kv_documents WHERE namespace = ? AND engagement_id = ?"),
                (str(namespace), eid),
            )
            deleted = int(getattr(cur, "rowcount", 0) or 0)
            self._close_tx(conn, commit=True)
            return deleted
        except Exception:
            self._close_tx(conn, commit=False)
            raise

    def delete_all_engagement_records(self, engagement_id: str) -> dict[str, int]:
        """在单 ACID 事务内彻底清除指定项目在五张 HA 表中的全部记录（供 data_lifecycle 硬删除）。"""
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        counts: dict[str, int] = {}
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            self._pg_xact_lock(cur, f"evt_chain:{eid}")
            for tbl, sql in (
                ("bandi_kv_documents", "DELETE FROM bandi_kv_documents WHERE engagement_id = ?"),
                ("bandi_event_chain", "DELETE FROM bandi_event_chain WHERE engagement_id = ?"),
                ("bandi_event_heads", "DELETE FROM bandi_event_heads WHERE engagement_id = ?"),
                ("bandi_distributed_jobs", "DELETE FROM bandi_distributed_jobs WHERE engagement_id = ?"),
                ("bandi_run_events", "DELETE FROM bandi_run_events WHERE engagement_id = ?"),
            ):
                cur.execute(self._sql(sql), (eid,))
                counts[tbl] = int(getattr(cur, "rowcount", 0) or 0)
            self._close_tx(conn, commit=True)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="delete_engagement", status="ok")
            return counts
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="delete_engagement", status="error")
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
        batch = self._active_batch()
        if batch is not None and batch.all_engagements:
            rows: Sequence[tuple[Any, ...]] = [
                (raw_s, ver_v, sha_s, upd_s)
                for _dk, raw_s, ver_v, sha_s, upd_s in batch.kv_by_ns.get("engagement", ())
            ]
        else:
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
                self._bump_sql_count(1)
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
        if "fidelity" in data:
            from .evidence_fidelity import load_fidelity_compat

            data["fidelity"] = load_fidelity_compat(data.get("fidelity"))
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
        batch = self._active_batch()
        if batch is not None and batch.covers_events(eid):
            out_b: list[dict[str, Any]] = []
            for r in batch.event_rows_by_eid.get(eid, ()):
                # batch tuple layout: (engagement_id, sequence, event_id, event_type, actor, occurred_at, payload_json, prev_hash, hash)
                out_b.append(
                    {
                        "sequence": int(r[1]),
                        "event_id": str(r[2]),
                        "engagement_id": str(r[0]),
                        "event_type": str(r[3]),
                        "actor": str(r[4]),
                        "occurred_at": str(r[5]),
                        "payload": json.loads(str(r[6])),
                        "prev_hash": str(r[7]),
                        "hash": str(r[8]),
                    }
                )
            return out_b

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
            self._bump_sql_count(1)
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

    def probe_pg_event_chain_immutability(self, *, force_refresh: bool = False) -> bool:
        """探测 PostgreSQL `bandi_event_chain` 是否具备 BEFORE UPDATE/DELETE 不可变触发器且当前用户无改删权限。"""
        if self.dialect != "postgres":
            return False
        if not force_refresh and self._pg_immutability_verified is not None:
            return self._pg_immutability_verified
        verified = False
        conn = self._open_read()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT EXISTS ("
                "  SELECT 1 FROM pg_trigger t "
                "  JOIN pg_class c ON c.oid = t.tgrelid "
                "  JOIN pg_namespace n ON n.oid = c.relnamespace "
                "  WHERE n.nspname = current_schema() "
                "    AND c.relname = 'bandi_event_chain' "
                "    AND NOT t.tgisinternal "
                "    AND t.tgenabled <> 'D' "
                "    AND (t.tgtype & 2) <> 0 "
                "    AND ((t.tgtype & 8) <> 0 AND (t.tgtype & 16) <> 0)"
                "), "
                "NOT has_table_privilege(current_user, 'bandi_event_chain', 'UPDATE'), "
                "NOT has_table_privilege(current_user, 'bandi_event_chain', 'DELETE')"
            )
            row = cur.fetchone()
            if row is not None:
                verified = bool(row[0]) and bool(row[1]) and bool(row[2])
        except Exception as exc:  # noqa: BLE001
            _ = exc
            verified = False
        finally:
            self._close_read(conn)
        self._pg_immutability_verified = verified
        return verified

    def _can_use_o1_event_append(self) -> bool:
        mode = fde_events.event_verify_mode()
        if mode == "strict":
            return False
        if mode == "trigger_verified":
            return True
        return self.dialect == "postgres" and self.probe_pg_event_chain_immutability()

    def append_validated_event(
        self,
        engagement_id: str,
        builder_fn: Callable[..., dict[str, Any]],
    ) -> dict[str, Any]:
        """在单 ACID 行锁事务内执行领域语义校验并原子追加事件哈希链（支持门控 O(1) 检查点与全链降级）。"""
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        use_o1 = self._can_use_o1_event_append()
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
            head_seq = int(head[0]) if head is not None else 0
            head_hash = str(head[1]) if head is not None else fde_events.ZERO_HASH

            cached_state: dict[str, Any] | None = None
            if use_o1:
                if head is None or head_seq == 0:
                    cached_state = fde_events._new_state(eid)
                else:
                    with self._ha_event_state_lock:
                        hit = self._ha_event_state_cache.get(eid)
                        if hit is not None and hit[0] == head_seq and hit[1] == head_hash:
                            cached_state = fde_events._clone_state(hit[2])

            if cached_state is not None:
                record = builder_fn([], cached_state)
                final_state = cached_state
            else:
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
                final_state = fde_events._validate_events(eid, existing)
                try:
                    record = builder_fn(existing, final_state)
                except TypeError:
                    record = builder_fn(existing)
                    final_state = None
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
            if use_o1 and final_state is not None:
                with self._ha_event_state_lock:
                    if len(self._ha_event_state_cache) >= 256 and eid not in self._ha_event_state_cache:
                        self._ha_event_state_cache.clear()
                    self._ha_event_state_cache[eid] = (next_seq, rec_hash, fde_events._clone_state(final_state))
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_event", status="ok")
            return record
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_event", status="error")
            raise

    def append_validated_event_with_document(
        self,
        engagement_id: str,
        namespace: str,
        doc_key: str,
        builder_fn: Callable[
            [list[dict[str, Any]], dict[str, Any] | None, int, list[dict[str, Any]]],
            tuple[dict[str, Any], dict[str, Any]],
        ],
        *,
        load_namespace_docs: bool = False,
        expected_version: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """在单一 ACID 事务内原子校验事件链 + 追加事件 + 写入/CAS 更新 KV 文档（杜绝孤儿事件与部分提交）。"""
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        ns, key = str(namespace), str(doc_key)
        now = _now_iso()
        conn = self._open_tx()
        try:
            cur = conn.cursor()
            # 固定全局锁序防死锁：evt_chain → kv_ns → kv
            self._pg_xact_lock(cur, f"evt_chain:{eid}")
            if load_namespace_docs:
                self._pg_xact_lock(cur, f"kv_ns:{ns}:{eid}")
            self._pg_xact_lock(cur, f"kv:{ns}:{key}")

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
            existing_events: list[dict[str, Any]] = [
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
                for r in cur.fetchall()
            ]

            cur.execute(
                self._sql(
                    "SELECT payload_json, sha256, version FROM bandi_kv_documents "
                    "WHERE namespace = ? AND doc_key = ? FOR UPDATE"
                ),
                (ns, key),
            )
            doc_row = cur.fetchone()
            existing_doc: dict[str, Any] | None = None
            existing_ver = 0
            if doc_row is not None:
                raw_txt, stored_sha, ver_val = str(doc_row[0]), str(doc_row[1]), int(doc_row[2])
                if _sha256_text(raw_txt) != stored_sha:
                    raise HaStorageError("corrupt", f"{ns}/{key} 存储校验和被篡改")
                parsed_doc = json.loads(raw_txt)
                if not isinstance(parsed_doc, dict):
                    raise HaStorageError("corrupt", f"{ns}/{key} JSON 非对象")
                existing_doc = parsed_doc
                existing_ver = ver_val

            ns_docs: list[dict[str, Any]] = []
            if load_namespace_docs:
                cur.execute(
                    self._sql(
                        "SELECT doc_key, payload_json, sha256 FROM bandi_kv_documents "
                        "WHERE namespace = ? AND engagement_id = ? ORDER BY doc_key ASC"
                    ),
                    (ns, eid),
                )
                for dk_i, raw_i, sha_i in cur.fetchall():
                    raw_s = str(raw_i)
                    if _sha256_text(raw_s) != str(sha_i):
                        raise HaStorageError("corrupt", f"{ns}/{dk_i} 存储校验和被篡改")
                    p_i = json.loads(raw_s)
                    if isinstance(p_i, dict):
                        ns_docs.append(p_i)

            if expected_version is not None and existing_ver != int(expected_version):
                raise HaStorageError("version_conflict", f"{ns}/{key} 并发写入版本冲突")

            record, updated_doc = builder_fn(existing_events, existing_doc, existing_ver, ns_docs)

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

            payload_text = _canonical_json(updated_doc)
            payload_sha = _sha256_text(payload_text)
            if doc_row is None:
                cur.execute(
                    self._sql(
                        "INSERT INTO bandi_kv_documents "
                        "(namespace, doc_key, engagement_id, lookup_hash, payload_json, sha256, version, updated_at, expires_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, 1, ?, '')"
                    ),
                    (ns, key, eid, "", payload_text, payload_sha, now),
                )
            else:
                cur.execute(
                    self._sql(
                        "UPDATE bandi_kv_documents "
                        "SET engagement_id = ?, payload_json = ?, sha256 = ?, version = version + 1, updated_at = ? "
                        "WHERE namespace = ? AND doc_key = ? AND version = ?"
                    ),
                    (eid, payload_text, payload_sha, now, ns, key, existing_ver),
                )
                if int(getattr(cur, "rowcount", 0) or 0) != 1:
                    raise HaStorageError("version_conflict", f"{ns}/{key} 并发写入版本冲突")

            self._close_tx(conn, commit=True)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_event_with_doc", status="ok")
            return record, dict(updated_doc)
        except Exception:
            self._close_tx(conn, commit=False)
            otel_genai_metrics.METRICS.record_storage_op(backend=self.dialect, operation="append_event_with_doc", status="error")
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
            notify_run = not rid.startswith("stream:")
            if notify_run:
                self._pg_notify_tx(cur, f"run:{eid}:{rid}", {"s": next_seq})
            self._close_tx(conn, commit=True)
            if notify_run:
                fde_event_broker.publish_for_repo(self, f"run:{eid}:{rid}", {"s": next_seq})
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
        batch = self._active_batch()
        if batch is not None and batch.covers_stream(eid, rid):
            rows: Sequence[tuple[int, str]] = [
                (s_v, raw_j) for s_v, raw_j in batch.streams.get((eid, rid), ()) if s_v > cursor
            ]
        else:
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
                self._bump_sql_count(1)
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
            self._pg_notify_tx(cur, "jobs:queue", {"k": "enqueue"})
            self._close_tx(conn, commit=True)
            fde_event_broker.publish_for_repo(self, "jobs:queue", {"k": "enqueue"})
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
            self._pg_notify_tx(cur, "jobs:cancel", {"k": "cancel"})
            self._close_tx(conn, commit=True)
            fde_event_broker.publish_for_repo(self, "jobs:cancel", {"k": "cancel"})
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
    # 无损导出 / 流式逻辑快照 / 沙箱与真目标恢复（v3.5.0 委托至 v2.fde.pg_snapshot）
    # ------------------------------------------------------------------
    def export_engagement_to_files(self, engagement_id: str, out_data_dir: Path) -> dict[str, Any]:
        """将关系型库内指定项目及事件哈希链无损导出至 File-First 目录，供离线归档验真。"""
        from . import pg_snapshot

        return pg_snapshot.export_engagement_to_files(self, engagement_id, out_data_dir)

    def export_logical_snapshot_stream(
        self,
        on_table_page: Callable[[str, list[dict[str, Any]]], None],
        *,
        page_size: int = 500,
    ) -> dict[str, Any]:
        """在单一只读一致快照事务内按主键游标分页流式导出 4 张 HA 核心表（恒定低内存）。"""
        from . import pg_snapshot

        return pg_snapshot.export_logical_snapshot_stream(self, on_table_page, page_size=page_size)

    def restore_logical_snapshot_rows(
        self,
        table_name: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        conn: Any = None,
    ) -> int:
        """向隔离沙箱库或单事务目标库写入一页逻辑备份行（强校验表白名单与 payload_sha256）。"""
        from . import pg_snapshot

        return pg_snapshot.restore_logical_snapshot_rows(self, table_name, rows, conn=conn)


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
