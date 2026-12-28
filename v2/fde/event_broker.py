"""PgBouncer 安全实时事件总线（v4.0 Wave 2 · LISTEN/NOTIFY + 单共享退避降级轮询 + 本地瞬时推送）。

架构与容错硬契约：
1. **三态透明切换**：
   - `local_memory`：File-First 模式或 `sqlite_ha` 同构模式，进程内线程安全发布/订阅，写操作 `< 2ms` 唤醒全部异步 SSE 与同步等待者，空闲 **0 次 DB 查询**；
   - `pg_listen`：PostgreSQL Active-Active 模式，使用**单条独立非池化 `autocommit=True` 连接**执行 `LISTEN bandi_events`（绝不从 `psycopg_pool` 借连接，绝不占用事务池槽位），跨 Pod 写入经事务内 `pg_notify` 在 `COMMIT` 后毫秒级送达，空闲 **0 次 PG 轮询查询**；
   - `adaptive_poller_fallback`：当 PgBouncer Transaction Pooling 拦截 `LISTEN` 或监听连接断开时自动无损降级为**全进程单共享指数退避合并心跳**（默认 `0.5s → 1s → 2s → 4s`），避免 N 条 SSE 连接制造 N 倍 DB 轮询风暴；同时后台以指数退避重试 `LISTEN`，重连成功后立即广播 `resync` 令所有 SSE 按 `after_seq`/指纹零丢失追齐。
2. **零丢唤醒（Zero Lost Wakeup）**：每个 topic 维护单调递增版本号 `version` 与全局 `resync_gen`，订阅者在两次读取之间若发生发布，下一次 `wait()` 会立即返回而不进入休眠。
3. **零 PII / 零密钥**：`NOTIFY` 负载硬限 `< 128 B` 低基数 JSON（仅含 `t` topic 与轻量序号/命名空间标记），状态遥测 `status()` 绝不回显 DSN 或任何凭据。
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import logging
import os
from pathlib import Path
import select
import threading
import time
from typing import Any, Callable, Mapping

EVENT_CHANNEL = "bandi_events"
_LISTEN_BANDI_EVENTS_SQL = "LISTEN bandi_events"
FORCE_FALLBACK_ENV = "BANDI_EVENT_BROKER_FORCE_FALLBACK"
RETRY_BASE_S_ENV = "BANDI_EVENT_BROKER_RETRY_S"
FALLBACK_MIN_S_ENV = "BANDI_EVENT_BROKER_FALLBACK_MIN_S"
FALLBACK_MAX_S_ENV = "BANDI_EVENT_BROKER_FALLBACK_MAX_S"
MAX_NOTIFY_PAYLOAD_BYTES = 128

_LOGGER = logging.getLogger(__name__)


def _env_truthy(name: str) -> bool:
    return str(os.environ.get(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float, low: float, high: float) -> float:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return max(low, min(high, val))


def build_notify_payload(topic: str, meta: Mapping[str, Any] | None = None) -> str:
    """构造 < 128 B 脱敏低基数 JSON 通知载荷（不含客户名、邮箱、路径或凭据）。"""
    doc: dict[str, Any] = {"t": str(topic)[:80]}
    if isinstance(meta, Mapping):
        if "s" in meta:
            try:
                doc["s"] = int(meta["s"])
            except (TypeError, ValueError):
                pass
        if "k" in meta:
            doc["k"] = str(meta["k"])[:24]
    raw = json.dumps(doc, ensure_ascii=True, separators=(",", ":"))
    if len(raw.encode("utf-8")) > MAX_NOTIFY_PAYLOAD_BYTES:
        raw = json.dumps({"t": str(topic)[:80]}, ensure_ascii=True, separators=(",", ":"))
    return raw


class AsyncSubscription:
    """asyncio 协程使用的单 topic 零丢唤醒订阅句柄。"""

    def __init__(
        self,
        broker: "EventBroker",
        topic: str,
        loop: asyncio.AbstractEventLoop,
        initial_version: int,
        initial_resync: int,
        initial_fallback_tick: int,
    ) -> None:
        self._broker = broker
        self.topic = topic
        self._loop = loop
        self._event = asyncio.Event()
        self._seen_version = initial_version
        self._seen_resync = initial_resync
        self._seen_fallback_tick = initial_fallback_tick
        self._closed = False

    def _signal_threadsafe(self) -> None:
        if self._closed:
            return
        try:
            if not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._event.set)
        except RuntimeError:
            # 事件循环已关闭，忽略尾波唤醒
            return

    async def wait(self, timeout: float = 5.0) -> str:
        """等待新事件、重连同步或降级合并心跳；返回 'event' | 'resync' | 'fallback_tick' | 'timeout'。"""
        reason = self._consume_pending()
        if reason is not None:
            return reason
        self._event.clear()
        reason = self._consume_pending()
        if reason is not None:
            return reason
        wait_s = max(0.01, float(timeout))
        try:
            await asyncio.wait_for(self._event.wait(), timeout=wait_s)
        except asyncio.TimeoutError:
            reason = self._consume_pending()
            return reason if reason is not None else "timeout"
        reason = self._consume_pending()
        return reason if reason is not None else "event"

    def _consume_pending(self) -> str | None:
        ver, resync_gen, fb_tick = self._broker._snapshot_cursors(self.topic)
        if resync_gen > self._seen_resync:
            self._seen_resync = resync_gen
            self._seen_version = ver
            self._seen_fallback_tick = fb_tick
            return "resync"
        if ver > self._seen_version:
            self._seen_version = ver
            self._seen_fallback_tick = fb_tick
            return "event"
        if fb_tick > self._seen_fallback_tick:
            self._seen_fallback_tick = fb_tick
            return "fallback_tick"
        return None

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._broker._unsubscribe_async(self)

    async def __aenter__(self) -> "AsyncSubscription":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        self.close()


class SyncSubscription:
    """同步线程（WorkerRuntime / 分布式轮询器）使用的零丢唤醒订阅句柄。"""

    def __init__(
        self,
        broker: "EventBroker",
        topic: str,
        initial_version: int,
        initial_resync: int,
        initial_fallback_tick: int,
    ) -> None:
        self._broker = broker
        self.topic = topic
        self._event = threading.Event()
        self._seen_version = initial_version
        self._seen_resync = initial_resync
        self._seen_fallback_tick = initial_fallback_tick
        self._closed = False

    def _signal(self) -> None:
        if not self._closed:
            self._event.set()

    def wait(self, timeout: float = 1.0) -> str:
        reason = self._consume_pending()
        if reason is not None:
            return reason
        self._event.clear()
        reason = self._consume_pending()
        if reason is not None:
            return reason
        self._event.wait(timeout=max(0.005, float(timeout)))
        reason = self._consume_pending()
        return reason if reason is not None else "timeout"

    def _consume_pending(self) -> str | None:
        ver, resync_gen, fb_tick = self._broker._snapshot_cursors(self.topic)
        if resync_gen > self._seen_resync:
            self._seen_resync = resync_gen
            self._seen_version = ver
            self._seen_fallback_tick = fb_tick
            return "resync"
        if ver > self._seen_version:
            self._seen_version = ver
            self._seen_fallback_tick = fb_tick
            return "event"
        if fb_tick > self._seen_fallback_tick:
            self._seen_fallback_tick = fb_tick
            return "fallback_tick"
        return None

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._broker._unsubscribe_sync(self)

    def __enter__(self) -> "SyncSubscription":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


class EventBroker:
    """单进程实时事件总线（支持本地内存、PG LISTEN/NOTIFY 与 PgBouncer 自适应降级）。"""

    def __init__(
        self,
        *,
        broker_key: str,
        pg_dsn: str = "",
        pg_connect_fn: Callable[[], Any] | None = None,
    ) -> None:
        self.broker_key = str(broker_key)
        self._pg_dsn = str(pg_dsn or "").strip()
        self._pg_connect_fn = pg_connect_fn
        self._pg_enabled = bool(self._pg_dsn or self._pg_connect_fn is not None)
        self._lock = threading.Lock()
        self._topic_versions: dict[str, int] = {}
        self._resync_gen: int = 0
        self._fallback_tick_gen: int = 0
        self._async_subs: dict[str, set[AsyncSubscription]] = {}
        self._sync_subs: dict[str, set[SyncSubscription]] = {}
        self._mode: str = "local_memory"
        self._local_publishes: int = 0
        self._pg_notifications: int = 0
        self._fallback_activations: int = 0
        self._reconnects: int = 0
        self._last_error: str = ""
        self._stop_event = threading.Event()
        self._listener_thread: threading.Thread | None = None
        self._listener_ready = threading.Event()
        self._fallback_thread: threading.Thread | None = None

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def status(self) -> dict[str, Any]:
        with self._lock:
            sub_count = sum(len(s) for s in self._async_subs.values()) + sum(len(s) for s in self._sync_subs.values())
            return {
                "mode": self._mode,
                "channel": EVENT_CHANNEL,
                "pg_enabled": self._pg_enabled,
                "active_subscribers": sub_count,
                "local_publishes": self._local_publishes,
                "pg_notifications_received": self._pg_notifications,
                "fallback_activations": self._fallback_activations,
                "reconnects": self._reconnects,
                "last_error": self._last_error,
            }

    def _snapshot_cursors(self, topic: str) -> tuple[int, int, int]:
        with self._lock:
            return (
                int(self._topic_versions.get(topic, 0)),
                self._resync_gen,
                self._fallback_tick_gen,
            )

    def _ensure_pg_listener_started(self) -> None:
        if not self._pg_enabled or self._stop_event.is_set():
            return
        with self._lock:
            if self._listener_thread is not None and self._listener_thread.is_alive():
                return
            t = threading.Thread(
                target=self._pg_listener_loop,
                name="bandi-pg-listen",
                daemon=True,
            )
            self._listener_thread = t
        t.start()

    def _ensure_fallback_ticker_started(self) -> None:
        if self._stop_event.is_set():
            return
        with self._lock:
            if self._fallback_thread is not None and self._fallback_thread.is_alive():
                return
            t = threading.Thread(
                target=self._fallback_ticker_loop,
                name="bandi-event-fallback",
                daemon=True,
            )
            self._fallback_thread = t
        t.start()

    def _open_listen_conn(self) -> Any:
        if _env_truthy(FORCE_FALLBACK_ENV):
            raise RuntimeError("forced_pgbouncer_fallback")
        if self._pg_connect_fn is not None:
            conn = self._pg_connect_fn()
        else:
            from . import pg_schema

            conn = pg_schema._default_pg_connect(self._pg_dsn)
        try:
            conn.autocommit = True
        except Exception as exc:  # noqa: BLE001
            # 某些自定义测试连接对象不支持 autocommit 属性，后续 LISTEN 若失败则走降级
            _LOGGER.debug("设置 LISTEN 连接 autocommit 失败 err=%s", type(exc).__name__)
        return conn

    def _pg_listener_loop(self) -> None:
        retry_base = _env_float(RETRY_BASE_S_ENV, 1.0, 0.05, 30.0)
        backoff = retry_base
        had_prior_state = False
        while not self._stop_event.is_set():
            conn: Any = None
            try:
                conn = self._open_listen_conn()
                with conn.cursor() as cur:
                    cur.execute(_LISTEN_BANDI_EVENTS_SQL)
                with self._lock:
                    prev_mode = self._mode
                    self._mode = "pg_listen"
                    self._last_error = ""
                    if had_prior_state and prev_mode == "adaptive_poller_fallback":
                        self._reconnects += 1
                self._listener_ready.set()
                backoff = retry_base
                if had_prior_state:
                    # 重连后广播 resync，确保降级/断线窗口内的所有事件按 after_seq 零丢失补齐
                    self.broadcast_resync()
                had_prior_state = True
                self._consume_pg_notifies(conn)
            except Exception as exc:  # noqa: BLE001
                err_name = f"{type(exc).__name__}: {str(exc)[:120]}"
                with self._lock:
                    was_fallback = self._mode == "adaptive_poller_fallback"
                    self._mode = "adaptive_poller_fallback"
                    self._last_error = err_name
                    if not was_fallback:
                        self._fallback_activations += 1
                self._listener_ready.set()
                had_prior_state = True
                _LOGGER.debug("PG LISTEN 降级至共享退避轮询 err=%s", err_name)
                self._ensure_fallback_ticker_started()
                self._stop_event.wait(timeout=backoff)
                backoff = min(30.0, backoff * 2.0)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception as close_exc:  # noqa: BLE001
                        _ = close_exc

    def _consume_pg_notifies(self, conn: Any) -> None:
        """消费 PostgreSQL 监听通道通知（兼容 psycopg v3 `notifies(timeout=...)` 与 psycopg2 `select`）。"""
        notifies_attr = getattr(conn, "notifies", None)
        if callable(notifies_attr):
            while not self._stop_event.is_set():
                # psycopg v3: notifies(timeout=0.5) 阻塞等待直到收到通知或超时返回空迭代器
                for note in notifies_attr(timeout=0.5):
                    if self._stop_event.is_set():
                        return
                    payload_str = str(getattr(note, "payload", "") or "")
                    self._handle_raw_pg_payload(payload_str)
                # 探活：若连接已关闭或断开则主动抛异常触发重连降级
                if bool(getattr(conn, "closed", False)) or bool(getattr(conn, "broken", False)):
                    raise ConnectionError("pg_listen_connection_closed")
            return

        # psycopg2 兼容路径
        while not self._stop_event.is_set():
            readable, _, _ = select.select([conn], [], [], 0.5)
            if readable:
                conn.poll()
                raw_notes = getattr(conn, "notifies", None)
                while isinstance(raw_notes, list) and raw_notes:
                    note = raw_notes.pop(0)
                    payload_str = str(getattr(note, "payload", "") or "")
                    self._handle_raw_pg_payload(payload_str)
            if bool(getattr(conn, "closed", False)):
                raise ConnectionError("pg_listen_connection_closed")

    def _handle_raw_pg_payload(self, payload_str: str) -> None:
        topic = ""
        meta: dict[str, Any] = {}
        try:
            parsed = json.loads(payload_str)
            if isinstance(parsed, dict):
                topic = str(parsed.get("t") or "").strip()
                meta = parsed
        except ValueError:
            topic = payload_str.strip()
        if not topic:
            return
        with self._lock:
            self._pg_notifications += 1
        self.publish_local(topic, meta, count_as_local=False)

    def _fallback_ticker_loop(self) -> None:
        """PgBouncer 降级模式下的全进程单共享自适应退避脉冲（0.5s → 1s → 2s → 4s）。"""
        min_s = _env_float(FALLBACK_MIN_S_ENV, 0.5, 0.05, 5.0)
        max_s = _env_float(FALLBACK_MAX_S_ENV, 4.0, min_s, 30.0)
        interval = min_s
        while not self._stop_event.is_set():
            with self._lock:
                cur_mode = self._mode
                has_subs = any(self._async_subs.values()) or any(self._sync_subs.values())
            if cur_mode != "adaptive_poller_fallback":
                return
            if not has_subs:
                self._stop_event.wait(timeout=min_s)
                interval = min_s
                continue
            self._stop_event.wait(timeout=interval)
            if self._stop_event.is_set():
                return
            with self._lock:
                if self._mode != "adaptive_poller_fallback":
                    return
                self._fallback_tick_gen += 1
                async_targets = [sub for subs in self._async_subs.values() for sub in subs]
                sync_targets = [sub for subs in self._sync_subs.values() for sub in subs]
            for sub in async_targets:
                sub._signal_threadsafe()
            for sub in sync_targets:
                sub._signal()
            interval = min(max_s, interval * 2.0)

    def subscribe_async(self, topic: str) -> AsyncSubscription:
        """在当前 asyncio 事件循环内订阅指定 topic。"""
        clean_topic = str(topic or "").strip()
        loop = asyncio.get_running_loop()
        if self._pg_enabled:
            self._ensure_pg_listener_started()
        with self._lock:
            ver = int(self._topic_versions.get(clean_topic, 0))
            resync = self._resync_gen
            fb_tick = self._fallback_tick_gen
            sub = AsyncSubscription(self, clean_topic, loop, ver, resync, fb_tick)
            self._async_subs.setdefault(clean_topic, set()).add(sub)
        return sub

    def subscribe_sync(self, topic: str) -> SyncSubscription:
        """在同步线程内订阅指定 topic。"""
        clean_topic = str(topic or "").strip()
        if self._pg_enabled:
            self._ensure_pg_listener_started()
        with self._lock:
            ver = int(self._topic_versions.get(clean_topic, 0))
            resync = self._resync_gen
            fb_tick = self._fallback_tick_gen
            sub = SyncSubscription(self, clean_topic, ver, resync, fb_tick)
            self._sync_subs.setdefault(clean_topic, set()).add(sub)
        return sub

    def _unsubscribe_async(self, sub: AsyncSubscription) -> None:
        with self._lock:
            bucket = self._async_subs.get(sub.topic)
            if bucket is not None:
                bucket.discard(sub)
                if not bucket:
                    self._async_subs.pop(sub.topic, None)

    def _unsubscribe_sync(self, sub: SyncSubscription) -> None:
        with self._lock:
            bucket = self._sync_subs.get(sub.topic)
            if bucket is not None:
                bucket.discard(sub)
                if not bucket:
                    self._sync_subs.pop(sub.topic, None)

    def publish_local(
        self,
        topic: str,
        meta: Mapping[str, Any] | None = None,
        *,
        count_as_local: bool = True,
    ) -> int:
        """在进程内立即递增 topic 版本并唤醒全部异步/同步订阅者。"""
        _ = meta
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            return 0
        with self._lock:
            next_ver = int(self._topic_versions.get(clean_topic, 0)) + 1
            if len(self._topic_versions) > 4096 and clean_topic not in self._topic_versions:
                # 防止长跑进程无限增长：仅清理当前无活跃订阅者的陈旧 topic 版本
                active_topics = set(self._async_subs.keys()) | set(self._sync_subs.keys())
                for stale in list(self._topic_versions.keys()):
                    if stale not in active_topics:
                        self._topic_versions.pop(stale, None)
            self._topic_versions[clean_topic] = next_ver
            if count_as_local:
                self._local_publishes += 1
            async_targets = list(self._async_subs.get(clean_topic) or ())
            sync_targets = list(self._sync_subs.get(clean_topic) or ())
        for sub in async_targets:
            sub._signal_threadsafe()
        for sub in sync_targets:
            sub._signal()
        return next_ver

    def broadcast_resync(self) -> int:
        """向全部活跃订阅者广播 resync（LISTEN 重连或强制同步时触发，保障 0 丢事件）。"""
        with self._lock:
            self._resync_gen += 1
            gen = self._resync_gen
            async_targets = [sub for subs in self._async_subs.values() for sub in subs]
            sync_targets = [sub for subs in self._sync_subs.values() for sub in subs]
        for sub in async_targets:
            sub._signal_threadsafe()
        for sub in sync_targets:
            sub._signal()
        return gen

    def wait_until_listener_initialized(self, timeout: float = 2.0) -> str:
        """等待 PG LISTEN 线程完成首次建连或降级判定（测试与健康探针用）。"""
        if not self._pg_enabled:
            return self.mode
        self._ensure_pg_listener_started()
        self._listener_ready.wait(timeout=max(0.05, float(timeout)))
        return self.mode

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            async_targets = [sub for subs in self._async_subs.values() for sub in subs]
            sync_targets = [sub for subs in self._sync_subs.values() for sub in subs]
            lt = self._listener_thread
            ft = self._fallback_thread
            self._listener_thread = None
            self._fallback_thread = None
        for sub in async_targets:
            sub._signal_threadsafe()
        for sub in sync_targets:
            sub._signal()
        if lt is not None and lt.is_alive() and lt is not threading.current_thread():
            lt.join(timeout=1.5)
        if ft is not None and ft.is_alive() and ft is not threading.current_thread():
            ft.join(timeout=1.5)


_REGISTRY_LOCK = threading.Lock()
_BROKERS: dict[str, EventBroker] = {}


def _broker_key_for_data_dir(data_dir: Path | str) -> tuple[str, str]:
    """解析 data_dir 对应的事件总线键与可选 PostgreSQL DSN（零磁盘 syscall 快速路径）。"""
    from . import pg_schema

    backend = str(os.environ.get(pg_schema.STORAGE_BACKEND_ENV, "file") or "file").strip().lower()
    if backend == "postgres":
        dsn = str(os.environ.get(pg_schema.POSTGRES_DSN_ENV, "") or "").strip()
        if dsn:
            dsn_hash = hashlib.sha256(dsn.encode("utf-8")).hexdigest()[:16]
            return f"pg:{dsn_hash}", dsn
    if backend == "sqlite_ha":
        explicit = str(os.environ.get("BANDI_SQLITE_HA_PATH", "") or "").strip()
        key_path = os.path.abspath(explicit) if explicit else os.path.abspath(str(Path(data_dir) / "bandi-ha.sqlite3"))
        return f"sqlite:{os.path.normcase(key_path)}", ""
    abs_dir = os.path.normcase(os.path.abspath(str(data_dir)))
    return f"file:{abs_dir}", ""


def get_event_broker(data_dir: Path | str) -> EventBroker:
    """获取指定 data_dir / 当前 HA 后端对应的进程内单例 EventBroker。"""
    key, dsn = _broker_key_for_data_dir(data_dir)
    with _REGISTRY_LOCK:
        broker = _BROKERS.get(key)
        if broker is None:
            broker = EventBroker(broker_key=key, pg_dsn=dsn)
            _BROKERS[key] = broker
        return broker


def get_event_broker_for_repo(repo: Any) -> EventBroker:
    """根据已初始化的 PostgresStateRepository 实例获取或创建匹配的 EventBroker。"""
    dialect = str(getattr(repo, "dialect", "") or "")
    dsn = str(getattr(repo, "_dsn", "") or "").strip()
    sqlite_path = getattr(repo, "_sqlite_path", None)
    if dialect == "postgres" and dsn:
        dsn_hash = hashlib.sha256(dsn.encode("utf-8")).hexdigest()[:16]
        key = f"pg:{dsn_hash}"
    elif dialect == "sqlite" and sqlite_path is not None:
        key = f"sqlite:{os.path.normcase(os.path.abspath(str(sqlite_path)))}"
        dsn = ""
    else:
        key = f"repo:{id(repo)}"
        dsn = ""
    with _REGISTRY_LOCK:
        broker = _BROKERS.get(key)
        if broker is None:
            broker = EventBroker(broker_key=key, pg_dsn=dsn)
            _BROKERS[key] = broker
        return broker


def publish_run_update(
    data_dir: Path | str,
    engagement_id: str,
    run_id: str,
    *,
    seq: int = 0,
    kind: str = "job",
) -> None:
    """本地发布 AC 作业步进、状态变更或瞬时 Token 唤醒事件（零异常外泄，不写入数据库）。"""
    try:
        broker = get_event_broker(data_dir)
        meta = {"s": int(seq)} if seq else {"k": str(kind or "job")[:24]}
        broker.publish_local(f"run:{engagement_id}:{run_id}", meta)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("publish_run_update 失败 err=%s", type(exc).__name__)


def publish_portal_update(data_dir: Path | str, engagement_id: str, *, kind: str = "portal") -> None:
    """本地发布客户门户视图变更事件（零异常外泄）。"""
    try:
        broker = get_event_broker(data_dir)
        broker.publish_local(f"portal:{engagement_id}", {"k": str(kind)[:24]})
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("publish_portal_update 失败 err=%s", type(exc).__name__)


def publish_for_repo(repo: Any, topic: str, meta: Mapping[str, Any] | None = None) -> None:
    """在 HA 仓储事务提交后立即执行本 Pod 瞬时唤醒（补充跨 Pod pg_notify）。"""
    try:
        broker = get_event_broker_for_repo(repo)
        broker.publish_local(topic, meta)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("publish_for_repo 失败 err=%s", type(exc).__name__)


def reset_event_brokers() -> None:
    """关闭并清空全部进程内事件总线（供测试隔离、仓储重置与进程优雅退出调用）。"""
    with _REGISTRY_LOCK:
        brokers = list(_BROKERS.values())
        _BROKERS.clear()
    for broker in brokers:
        try:
            broker.shutdown()
        except Exception as exc:  # noqa: BLE001
            _ = exc


atexit.register(reset_event_brokers)


__all__ = [
    "EVENT_CHANNEL",
    "FORCE_FALLBACK_ENV",
    "RETRY_BASE_S_ENV",
    "FALLBACK_MIN_S_ENV",
    "FALLBACK_MAX_S_ENV",
    "AsyncSubscription",
    "SyncSubscription",
    "EventBroker",
    "build_notify_payload",
    "get_event_broker",
    "get_event_broker_for_repo",
    "publish_run_update",
    "publish_portal_update",
    "publish_for_repo",
    "reset_event_brokers",
]
