"""企业 SIEM 脱敏事件导出器（v3.4.0 · 本地 JSONL + 异步非阻塞 Webhook 队列，严格 fail-open）。

安全与架构边界（纯 Python 标准库）：
1. 默认静默关闭：仅当配置了 `BANDI_SIEM_AUDIT_PATH` 或 `BANDI_SIEM_WEBHOOK_URL` 时启用；
2. 强制前置脱敏：所有字符串字段经 `security_primitives.scrub_text_pii_and_secrets` 清洗，
   凭据类键名整键剔除，绝不把明文令牌、密码、身份证号或宿主机路径发往外部 SIEM；
3. 强制 fail-open 且业务写零阻塞：本地文件写保持同步原子追加，Webhook 走有界内存队列 + 单后台
   守护线程异步投递（含 1 次退避重试；队满显式丢弃计数），绝不拖垮或阻塞核心业务写接口；
4. Webhook 请求经 `security_primitives.build_enterprise_opener` 走企业自定义 CA（`BANDI_CA_BUNDLE`）
   并遵循私网代理隔离策略，且仅允许 `https://` 或回环 `http://`。
"""

from __future__ import annotations

import atexit
import json
import os
from pathlib import Path
import queue
import threading
import time
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from . import otel_genai_metrics
from . import security_primitives

SIEM_FILE_PATH_ENV = "BANDI_SIEM_AUDIT_PATH"
SIEM_WEBHOOK_URL_ENV = "BANDI_SIEM_WEBHOOK_URL"
SIEM_ASYNC_ENV = "BANDI_SIEM_ASYNC"
SIEM_QUEUE_MAX_ENV = "BANDI_SIEM_QUEUE_MAX"
SIEM_WEBHOOK_TIMEOUT_S = 2.0
SIEM_DEFAULT_QUEUE_MAX = 256

_FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "console_token",
        "x-console-token",
        "authorization",
        "secret",
        "password",
        "api_key",
        "apikey",
        "csrf_token",
        "session_token",
    }
)
_FILE_LOCK = threading.Lock()


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁止 SIEM Webhook 跟随 301/302/307/308 重定向，彻底封堵重定向跳向内网/云元数据 SSRF。"""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(req.full_url, code, "siem_redirect_blocked", headers, fp)


class _AsyncWebhookDispatcher:
    """有界后台 Webhook 异步投递器（单守护线程 + 失败短退避重试 + 满队显式计数丢弃）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[tuple[str, bytes, dict[str, str], Callable[..., Any] | None]] | None = None
        self._worker: threading.Thread | None = None
        self._max_size = SIEM_DEFAULT_QUEUE_MAX
        self._stats: dict[str, int] = {
            "enqueued": 0,
            "delivered": 0,
            "failed": 0,
            "dropped": 0,
        }

    def _ensure_started(self, max_size: int) -> queue.Queue[tuple[str, bytes, dict[str, str], Callable[..., Any] | None]]:
        with self._lock:
            if self._queue is None:
                self._max_size = max(16, min(4096, int(max_size)))
                self._queue = queue.Queue(maxsize=self._max_size)
            if self._worker is None or not self._worker.is_alive():
                q_ref = self._queue
                self._worker = threading.Thread(
                    target=self._run_loop,
                    args=(q_ref,),
                    name="bandi-siem-webhook",
                    daemon=True,
                )
                self._worker.start()
            return self._queue

    def _deliver_one(
        self,
        webhook_url: str,
        payload_bytes: bytes,
        env_copy: Mapping[str, str],
        opener: Callable[..., Any] | None,
    ) -> bool:
        for attempt in range(2):
            try:
                if opener is not None:
                    open_fn = opener
                else:
                    # 复用企业 CA / 私网代理策略，但强制叠加禁止重定向处理器（防 SSRF 重定向绕过）
                    base_open = security_primitives.build_enterprise_opener(
                        target_url=webhook_url,
                        env=env_copy,
                    )
                    base_self = getattr(base_open, "__self__", None)
                    if isinstance(base_self, urllib.request.OpenerDirector):
                        filtered_handlers = [
                            h for h in base_self.handlers if not isinstance(h, urllib.request.HTTPRedirectHandler)
                        ]
                        filtered_handlers.append(_NoRedirectHandler())
                        safe_dir = urllib.request.OpenerDirector()
                        for h in filtered_handlers:
                            safe_dir.add_handler(h)
                        open_fn = safe_dir.open
                    else:
                        open_fn = base_open
                req = urllib.request.Request(
                    webhook_url,
                    data=payload_bytes,
                    method="POST",
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
                with open_fn(req, timeout=SIEM_WEBHOOK_TIMEOUT_S) as resp:
                    resp.read(256)
                return True
            except (
                urllib.error.URLError,
                urllib.error.HTTPError,
                TimeoutError,
                OSError,
                security_primitives.EnterpriseSecurityError,
            ):
                if attempt == 0:
                    time.sleep(0.05)
        return False

    def _run_loop(
        self,
        q_ref: queue.Queue[tuple[str, bytes, dict[str, str], Callable[..., Any] | None]],
    ) -> None:
        while True:
            item = q_ref.get()
            try:
                ok = False
                try:
                    url, body, env_copy, opener = item
                    ok = self._deliver_one(url, body, env_copy, opener)
                except Exception:  # noqa: BLE001 - 单后台线程严禁因意外异常退出导致队列永久停滞
                    ok = False
                with self._lock:
                    key = "delivered" if ok else "failed"
                    self._stats[key] += 1
                    depth = q_ref.qsize()
                otel_genai_metrics.METRICS.record_siem_webhook_event(status=key, queue_depth=depth)
            finally:
                q_ref.task_done()

    def enqueue(
        self,
        webhook_url: str,
        payload_bytes: bytes,
        env_copy: Mapping[str, str],
        opener: Callable[..., Any] | None,
        *,
        max_size: int = SIEM_DEFAULT_QUEUE_MAX,
    ) -> bool:
        q_ref = self._ensure_started(max_size)
        try:
            q_ref.put_nowait((webhook_url, payload_bytes, dict(env_copy), opener))
        except queue.Full:
            with self._lock:
                self._stats["dropped"] += 1
                depth = q_ref.qsize()
            otel_genai_metrics.METRICS.record_siem_webhook_event(status="dropped", queue_depth=depth)
            return False
        with self._lock:
            self._stats["enqueued"] += 1
            depth = q_ref.qsize()
        otel_genai_metrics.METRICS.record_siem_webhook_event(status="enqueued", queue_depth=depth)
        return True

    def flush(self, timeout_s: float = 2.0) -> bool:
        with self._lock:
            q_ref = self._queue
        if q_ref is None:
            return True
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        while q_ref.unfinished_tasks > 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        return q_ref.unfinished_tasks == 0

    def metrics(self) -> dict[str, int]:
        with self._lock:
            depth = self._queue.qsize() if self._queue is not None else 0
            return {
                **self._stats,
                "queue_depth": depth,
                "queue_max": self._max_size,
            }

    def reset_for_tests(self) -> None:
        self.flush(timeout_s=0.5)
        with self._lock:
            self._stats = {"enqueued": 0, "delivered": 0, "failed": 0, "dropped": 0}


_DISPATCHER = _AsyncWebhookDispatcher()
atexit.register(lambda: _DISPATCHER.flush(timeout_s=0.5))


def sanitize_siem_payload(value: Any, *, depth: int = 0) -> Any:
    """递归脱敏 SIEM 载荷：移除凭据键并对所有字符串剥离 PII/密钥/绝对路径。"""
    if depth > 12:
        return "[DEPTH_LIMIT]"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in _FORBIDDEN_KEYS:
                continue
            out[key_str] = sanitize_siem_payload(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_siem_payload(item, depth=depth + 1) for item in value[:64]]
    if isinstance(value, str):
        return security_primitives.scrub_text_pii_and_secrets(value, max_len=300)
    return value


def _is_safe_webhook_url(raw_url: str) -> bool:
    text = str(raw_url or "").strip()
    if not text or len(text) > 500:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = parsed.hostname.strip().lower()
    if parsed.scheme == "http" and host not in ("127.0.0.1", "localhost", "::1"):
        return False
    return True


def _resolve_queue_max(environ: Mapping[str, str]) -> int:
    raw = str(environ.get(SIEM_QUEUE_MAX_ENV, "") or "").strip()
    if not raw:
        return SIEM_DEFAULT_QUEUE_MAX
    try:
        return max(16, min(4096, int(raw)))
    except ValueError:
        return SIEM_DEFAULT_QUEUE_MAX


def emit_siem_event(
    event: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> bool:
    """向已配置的 SIEM 落盘路径或 Webhook 投递脱敏事件；Webhook 默认异步非阻塞（fail-open）。"""
    environ = os.environ if env is None else env
    file_path = str(environ.get(SIEM_FILE_PATH_ENV, "") or "").strip()
    webhook_url = str(environ.get(SIEM_WEBHOOK_URL_ENV, "") or "").strip()
    if not file_path and not webhook_url:
        return False

    clean_event = sanitize_siem_payload(event)
    encoded = json.dumps(clean_event, ensure_ascii=False, separators=(",", ":"))
    emitted = False

    if file_path:
        try:
            target = Path(file_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            with _FILE_LOCK:
                with target.open("a", encoding="utf-8") as fh:
                    fh.write(encoded + "\n")
                    fh.flush()
            emitted = True
        except OSError:
            pass

    if webhook_url and _is_safe_webhook_url(webhook_url):
        async_flag = str(environ.get(SIEM_ASYNC_ENV, "1") or "1").strip().lower()
        use_async = async_flag not in ("0", "false", "no", "off")
        payload_bytes = encoded.encode("utf-8")
        if use_async:
            queued = _DISPATCHER.enqueue(
                webhook_url,
                payload_bytes,
                environ,
                opener,
                max_size=_resolve_queue_max(environ),
            )
            emitted = emitted or queued
        else:
            ok = _DISPATCHER._deliver_one(webhook_url, payload_bytes, environ, opener)
            otel_genai_metrics.METRICS.record_siem_webhook_event(
                status="delivered" if ok else "failed",
                queue_depth=0,
            )
            emitted = emitted or ok

    return emitted


def flush_siem_queue(timeout_s: float = 2.0) -> bool:
    """等待后台异步 SIEM Webhook 队列排空（用于优雅停机与测试断言）。"""
    return _DISPATCHER.flush(timeout_s=timeout_s)


def siem_queue_metrics() -> dict[str, int]:
    """返回脱敏 SIEM 异步投递队列计数与当前深度。"""
    return _DISPATCHER.metrics()


__all__ = [
    "SIEM_ASYNC_ENV",
    "SIEM_DEFAULT_QUEUE_MAX",
    "SIEM_FILE_PATH_ENV",
    "SIEM_QUEUE_MAX_ENV",
    "SIEM_WEBHOOK_TIMEOUT_S",
    "SIEM_WEBHOOK_URL_ENV",
    "emit_siem_event",
    "flush_siem_queue",
    "sanitize_siem_payload",
    "siem_queue_metrics",
]
