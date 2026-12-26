"""轻量线程安全滑动窗口认证限流器（v2.4.0 · 抗令牌/邀请码暴力猜解）。

设计目标（纯 Python 标准库，零外部依赖）：
1. 按 `(scope, client_ip, data_dir_key)` 三元组独立计数，隔离多租户/多实例与测试临时目录；
2. 仅记录失败鉴权/高风险兑换尝试，避免正常高频已鉴权页面浏览误伤；
3. 超过 `BANDI_AUTH_RATE_LIMIT_PER_MIN`（默认 30 次/60s；置 `0` 可在受控压测中关闭）时返回
   `(False, retry_after_s)`，由 HTTP 层返回 `429 rate_limited` + `Retry-After` 响应头；
4. 有界桶数量上限（4096）自动淘汰最旧桶，防内存被随机伪造 IP 打爆。
"""

from __future__ import annotations

from collections import deque
import os
from pathlib import Path
import threading
import time
from typing import Callable

AUTH_RATE_LIMIT_ENV = "BANDI_AUTH_RATE_LIMIT_PER_MIN"
DEFAULT_AUTH_RATE_LIMIT_PER_MIN = 30
WINDOW_SECONDS = 60.0
MAX_TRACKED_BUCKETS = 4096


def resolve_rate_limit_per_min(explicit: int | None = None) -> int:
    """解析每分钟限流阈值；0 表示禁用，非法值回退默认值 30。"""
    raw = explicit if explicit is not None else os.environ.get(AUTH_RATE_LIMIT_ENV, "")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_AUTH_RATE_LIMIT_PER_MIN
    try:
        val = int(str(raw).strip())
    except ValueError:
        return DEFAULT_AUTH_RATE_LIMIT_PER_MIN
    return max(0, min(10_000, val))


def _scope_key(scope: str, client_ip: str, data_dir: Path | str | None) -> tuple[str, str, str]:
    clean_ip = str(client_ip or "unknown").strip()[:64] or "unknown"
    dir_key = os.path.normcase(os.path.abspath(str(data_dir))) if data_dir else ""
    return (str(scope or "default"), clean_ip, dir_key)


class SlidingWindowRateLimiter:
    """线程安全滑动窗口限流器（基于 monotonic 时钟）。"""

    def __init__(
        self,
        *,
        window_s: float = WINDOW_SECONDS,
        max_buckets: int = MAX_TRACKED_BUCKETS,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_s = max(1.0, float(window_s))
        self._max_buckets = max(64, int(max_buckets))
        self._now = now_fn
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str, str], deque[float]] = {}

    def _prune(self, bucket: deque[float], cutoff: float) -> None:
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _evict_if_full(self, cutoff: float) -> None:
        if len(self._buckets) < self._max_buckets:
            return
        empty_keys = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
        for k in empty_keys:
            self._buckets.pop(k, None)
        if len(self._buckets) >= self._max_buckets:
            oldest_key = min(self._buckets.items(), key=lambda kv: kv[1][-1] if kv[1] else 0.0)[0]
            self._buckets.pop(oldest_key, None)

    def check(
        self,
        scope: str,
        client_ip: str,
        *,
        data_dir: Path | str | None = None,
        limit: int | None = None,
    ) -> tuple[bool, int]:
        """检查当前键是否已被限流（不增加计数）。返回 `(allowed, retry_after_s)`。"""
        cap = resolve_rate_limit_per_min(limit)
        if cap <= 0:
            return True, 0
        key = _scope_key(scope, client_ip, data_dir)
        now = self._now()
        cutoff = now - self._window_s
        with self._lock:
            dq = self._buckets.get(key)
            if not dq:
                return True, 0
            self._prune(dq, cutoff)
            if len(dq) < cap:
                return True, 0
            retry_after = max(1, int(self._window_s - (now - dq[0])) + 1)
            return False, retry_after

    def record_failure(
        self,
        scope: str,
        client_ip: str,
        *,
        data_dir: Path | str | None = None,
        limit: int | None = None,
    ) -> tuple[bool, int]:
        """记录一次失败尝试并返回是否仍允许后续请求 `(still_allowed, retry_after_s)`。"""
        cap = resolve_rate_limit_per_min(limit)
        if cap <= 0:
            return True, 0
        key = _scope_key(scope, client_ip, data_dir)
        now = self._now()
        cutoff = now - self._window_s
        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                self._evict_if_full(cutoff)
                dq = deque()
                self._buckets[key] = dq
            self._prune(dq, cutoff)
            dq.append(now)
            if len(dq) < cap:
                return True, 0
            retry_after = max(1, int(self._window_s - (now - dq[0])) + 1)
            return False, retry_after

    def reset_success(
        self,
        scope: str,
        client_ip: str,
        *,
        data_dir: Path | str | None = None,
    ) -> None:
        """认证成功后可清零该来源的失败窗口。"""
        key = _scope_key(scope, client_ip, data_dir)
        with self._lock:
            self._buckets.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


_GLOBAL_AUTH_LIMITER = SlidingWindowRateLimiter()


def get_auth_limiter() -> SlidingWindowRateLimiter:
    """获取进程级共享认证限流器实例。"""
    return _GLOBAL_AUTH_LIMITER


__all__ = [
    "AUTH_RATE_LIMIT_ENV",
    "DEFAULT_AUTH_RATE_LIMIT_PER_MIN",
    "SlidingWindowRateLimiter",
    "WINDOW_SECONDS",
    "get_auth_limiter",
    "resolve_rate_limit_per_min",
]
