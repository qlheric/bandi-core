"""有界并发 HTTP 运行时与优雅排空关停底座（v1.6.0 · 运行稳态）。

设计目标（纯 Python 3.12 标准库，零新增运行依赖）：
1. 用有界 `ThreadPoolExecutor` 替代无界 `ThreadingHTTPServer` 的每请求开线程模型，
   防止高并发或慢连接（Slowloris）耗尽线程与文件描述符；
2. 对每个接入客户端 socket 施加 `BANDI_HTTP_REQUEST_TIMEOUT_S` 读写超时；
3. 提供 K8s `preStop` / `SIGTERM` 优雅排空（Graceful Drain）：
   - `begin_drain()` 立即置位 `draining=True`，让 `/readyz` 与 `/portal/readyz` 返回 503 摘流；
   - 精确追踪在途活跃请求数（`inflight_requests`）；
   - `wait_for_drain(timeout_s)` 使用条件变量等待在途请求与文件写锁安全释放。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import signal
import socket
import sys
import threading
import time
from typing import Any, Iterator

MAX_WORKERS_ENV = "BANDI_HTTP_MAX_WORKERS"
REQUEST_TIMEOUT_ENV = "BANDI_HTTP_REQUEST_TIMEOUT_S"
DRAIN_TIMEOUT_ENV = "BANDI_HTTP_DRAIN_TIMEOUT_S"

DEFAULT_MAX_WORKERS = 32
MIN_MAX_WORKERS = 4
MAX_MAX_WORKERS = 128

DEFAULT_REQUEST_TIMEOUT_S = 30.0
MIN_REQUEST_TIMEOUT_S = 1.0
MAX_REQUEST_TIMEOUT_S = 300.0

DEFAULT_DRAIN_TIMEOUT_S = 10.0


def resolve_max_workers(explicit: int | None = None) -> int:
    raw = explicit if explicit is not None else os.environ.get(MAX_WORKERS_ENV, "")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_MAX_WORKERS
    try:
        val = int(str(raw).strip())
    except ValueError:
        return DEFAULT_MAX_WORKERS
    return max(MIN_MAX_WORKERS, min(MAX_MAX_WORKERS, val))


def resolve_request_timeout(explicit: float | None = None) -> float:
    raw = explicit if explicit is not None else os.environ.get(REQUEST_TIMEOUT_ENV, "")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_REQUEST_TIMEOUT_S
    try:
        val = float(str(raw).strip())
    except ValueError:
        return DEFAULT_REQUEST_TIMEOUT_S
    if val != val:  # NaN guard
        return DEFAULT_REQUEST_TIMEOUT_S
    return max(MIN_REQUEST_TIMEOUT_S, min(MAX_REQUEST_TIMEOUT_S, val))


def resolve_drain_timeout(explicit: float | None = None) -> float:
    raw = explicit if explicit is not None else os.environ.get(DRAIN_TIMEOUT_ENV, "")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_DRAIN_TIMEOUT_S
    try:
        val = float(str(raw).strip())
    except ValueError:
        return DEFAULT_DRAIN_TIMEOUT_S
    if val != val:
        return DEFAULT_DRAIN_TIMEOUT_S
    return max(0.2, min(120.0, val))


class BoundedConsoleHTTPServer(ThreadingHTTPServer):
    """控制台与客户 Portal 统一的有界并发 HTTP 服务器。

    与原 `ConsoleHTTPServer` 保持 100% 构造与属性兼容（`app`、`portal_only`、
    `CLIENT_DISCONNECT_ERRORS`、`allow_reuse_address`）。
    """

    allow_reuse_address = True
    request_queue_size = 64

    #: 客户端主动断开或超时类异常（静默，不向 stderr 刷堆栈）。
    CLIENT_DISCONNECT_ERRORS: tuple[type[BaseException], ...] = (
        ConnectionResetError,
        BrokenPipeError,
        ConnectionAbortedError,
        TimeoutError,
        socket.timeout,
    )

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        app: Any,
        portal_only: bool = False,
        *,
        max_workers: int | None = None,
        request_timeout_s: float | None = None,
    ) -> None:
        self.max_workers: int = resolve_max_workers(max_workers)
        self.request_timeout_s: float = resolve_request_timeout(request_timeout_s)
        self._state_cond = threading.Condition()
        self._drain_event = threading.Event()
        self._draining: bool = False
        self._inflight: int = 0
        self._active_requests: int = 0
        self._uses_active_tracking: bool = False
        self._closed: bool = False
        self._pool = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="bandi-http",
        )
        super().__init__(server_address, handler_class)
        self.app = app
        self.portal_only: bool = bool(portal_only)

    @property
    def draining(self) -> bool:
        with self._state_cond:
            return self._draining

    @property
    def inflight_requests(self) -> int:
        with self._state_cond:
            return self._active_requests if self._uses_active_tracking else self._inflight

    @contextlib.contextmanager
    def track_active_request(self) -> Iterator[None]:
        """精确追踪正在执行业务处理的 HTTP 请求（不把空闲 Keep-Alive 等候算作在途请求）。"""
        with self._state_cond:
            self._uses_active_tracking = True
            self._active_requests += 1
        try:
            yield
        finally:
            with self._state_cond:
                self._active_requests = max(0, self._active_requests - 1)
                if self._active_requests == 0:
                    self._state_cond.notify_all()

    @property
    def drain_event(self) -> threading.Event:
        """排空开始时立即置位的 Event，供有界长轮询在毫秒级中断退出。"""
        return self._drain_event

    def begin_drain(self) -> None:
        """进入优雅排空态：立即令就绪探针返回 503，等待在途请求完成。"""
        self._drain_event.set()
        with self._state_cond:
            self._draining = True
            self._state_cond.notify_all()

    def wait_for_drain(self, timeout_s: float | None = None) -> bool:
        """阻塞等待全部在途活跃请求结束（不被空闲 Keep-Alive 连接卡死）；超时返回 False，归零返回 True。"""
        wait_limit = resolve_drain_timeout(timeout_s)
        deadline = time.monotonic() + wait_limit
        with self._state_cond:
            while (self._active_requests if self._uses_active_tracking else self._inflight) > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._state_cond.wait(timeout=min(remaining, 0.1))
            return True

    def shutdown_gracefully(self, timeout_s: float | None = None) -> bool:
        """先摘流（draining=True），等待在途请求排空，再停止 accept 循环。"""
        self.begin_drain()
        drained = self.wait_for_drain(timeout_s=timeout_s)
        try:
            self.shutdown()
        except Exception:  # noqa: BLE001
            pass
        return drained

    def get_request(self) -> tuple[Any, Any]:
        conn, addr = super().get_request()
        try:
            conn.settimeout(self.request_timeout_s)
        except OSError:
            pass
        return conn, addr

    def _run_request(self, request: Any, client_address: Any) -> None:
        try:
            # 标准库原生 TLS 关闭 accept 阶段自动握手，改为在有界工作线程且已设超时后执行握手（防主线程阻塞 DoS）
            if hasattr(request, "do_handshake") and getattr(request, "_sslobj", None) is None:
                request.do_handshake()
            self.finish_request(request, client_address)
        except Exception:  # noqa: BLE001
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
            with self._state_cond:
                self._inflight = max(0, self._inflight - 1)
                if self._inflight == 0:
                    self._state_cond.notify_all()

    def process_request(self, request: Any, client_address: Any) -> None:
        with self._state_cond:
            if self._closed:
                self.shutdown_request(request)
                return
            self._inflight += 1
        try:
            self._pool.submit(self._run_request, request, client_address)
        except RuntimeError:
            # 线程池正在关闭：回收连接并回退计数
            with self._state_cond:
                self._inflight = max(0, self._inflight - 1)
                if self._inflight == 0:
                    self._state_cond.notify_all()
            self.shutdown_request(request)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """只静默客户端断连与读超时异常；真实服务端错误原样记录。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, self.CLIENT_DISCONNECT_ERRORS):
            return
        super().handle_error(request, client_address)

    def server_close(self) -> None:
        self._drain_event.set()
        with self._state_cond:
            self._draining = True
            self._closed = True
            self._state_cond.notify_all()
        try:
            super().server_close()
        finally:
            shutdown_wr = getattr(getattr(self, "app", None), "shutdown_worker_runtime", None)
            if callable(shutdown_wr):
                try:
                    shutdown_wr()
                except Exception:  # noqa: BLE001 - 关闭收尾不阻断 HTTP 线程池释放
                    pass
            try:
                self._pool.shutdown(wait=False, cancel_futures=False)
            except Exception:  # noqa: BLE001
                pass


def install_graceful_signal_handlers(
    httpd: BoundedConsoleHTTPServer,
    *,
    drain_timeout_s: float | None = None,
) -> list[int]:
    """注册 SIGTERM / SIGINT 优雅排空处理器（仅主线程生效，返回已注册信号列表）。"""
    if threading.current_thread() is not threading.main_thread():
        return []
    if not hasattr(httpd, "begin_drain") or not hasattr(httpd, "shutdown_gracefully"):
        return []
    registered: list[int] = []
    triggered = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        if triggered.is_set():
            return
        triggered.set()
        httpd.begin_drain()
        # 在独立守护线程执行排空与 shutdown，避免在信号处理器内直接死锁主循环
        threading.Thread(
            target=httpd.shutdown_gracefully,
            kwargs={"timeout_s": drain_timeout_s},
            name="bandi-graceful-drain",
            daemon=True,
        ).start()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_signal)
            registered.append(int(sig))
        except (OSError, ValueError):
            continue
    return registered


__all__ = [
    "BoundedConsoleHTTPServer",
    "DEFAULT_DRAIN_TIMEOUT_S",
    "DEFAULT_MAX_WORKERS",
    "DEFAULT_REQUEST_TIMEOUT_S",
    "DRAIN_TIMEOUT_ENV",
    "MAX_WORKERS_ENV",
    "REQUEST_TIMEOUT_ENV",
    "install_graceful_signal_handlers",
    "resolve_drain_timeout",
    "resolve_max_workers",
    "resolve_request_timeout",
]
