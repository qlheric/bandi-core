"""零 DB 写放大的实时 Token 瞬时环形总线与节流器（v4.1.0 Wave 1）。

设计红线：
1. **绝不持久化到数据库或事件日志**：Token 切片仅存放在进程内有界内存环形缓冲，
   绝不写入 `bandi_run_events` 或 `<run_id>.events.jsonl`，彻底避免 PostgreSQL WAL 写放大；
2. **有界内存与自动回收**：每个 `run_id` 最多保留 `MAX_CHUNKS_PER_RUN`（256）条已聚合切片
   （单切片上限 `MAX_CHUNK_CHARS` 512 字符），全局最多保留 `MAX_ACTIVE_RUNS`（256）个作业桶，
   终态后在短 TTL 内自动淘汰；
3. **80ms 节流合并 + 强制脱敏**：在推入环形缓冲与 SSE 前统一通过
   `security_primitives.scrub_text_pii_and_secrets` 剥离宿主机路径、密钥与 PII。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable

from . import event_broker, security_primitives

MAX_CHUNKS_PER_RUN = 256
MAX_CHUNK_CHARS = 512
MAX_ACTIVE_RUNS = 256
CLOSED_RUN_TTL_S = 120.0
DEFAULT_FLUSH_INTERVAL_S = 0.08
DEFAULT_FLUSH_CHAR_THRESHOLD = 96
MAX_HOLDBACK_CHARS = 96

_LOGGER = logging.getLogger(__name__)


def _split_safe_emit_prefix(buffered: str, *, holdback_cap: int = MAX_HOLDBACK_CHARS) -> tuple[str, str]:
    """将待推送文本拆分为 (可安全脱敏发射前缀, 暂留尾部)，避免密钥/PII/路径跨分片漏脱敏。"""
    if not buffered:
        return "", ""
    # 从末尾向前扫描连续的 ASCII 非空白/常见 token 字符（可能构成未闭合密钥、邮箱、手机号、身份证、路径）
    tail_len = 0
    max_scan = min(len(buffered), holdback_cap)
    for idx in range(len(buffered) - 1, len(buffered) - max_scan - 1, -1):
        ch = buffered[idx]
        if ch.isspace() or ord(ch) > 127 or ch in ",;!?()[]{}\"'`<>":
            break
        tail_len += 1
    # 额外保护 PEM 私钥头跨空格分段（如 "BEGIN PRIVATE "）
    tail_slice = buffered[-min(len(buffered), holdback_cap) :]
    pem_idx = tail_slice.upper().rfind("BEGIN ")
    if pem_idx >= 0:
        tail_len = max(tail_len, len(tail_slice) - pem_idx)
    if tail_len <= 0:
        return buffered, ""
    if tail_len >= len(buffered):
        # 整段都是超长无空白 ASCII（超过 512+96）：必须先整段脱敏后再截留末尾 96 字符
        if len(buffered) > MAX_CHUNK_CHARS + holdback_cap:
            cut = len(buffered) - holdback_cap
            return buffered[:cut], buffered[cut:]
        return "", buffered
    cut = len(buffered) - tail_len
    return buffered[:cut], buffered[cut:]


def _norm_key(data_dir: Path | str, engagement_id: str, run_id: str) -> tuple[str, str, str]:
    return (
        os.path.normcase(os.path.abspath(str(data_dir))),
        str(engagement_id or "").strip(),
        str(run_id or "").strip(),
    )


@dataclass
class _RunTokenBucket:
    chunks: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=MAX_CHUNKS_PER_RUN))
    next_seq: int = 1
    closed_at: float = 0.0
    updated_at: float = field(default_factory=time.monotonic)


class TransientTokenHub:
    """线程安全、有界内存的 AC Worker 瞬时 Token 推送缓冲。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str, str], _RunTokenBucket] = {}

    def _evict_stale_locked(self, now: float) -> None:
        stale_keys = [
            k
            for k, b in self._buckets.items()
            if (b.closed_at > 0.0 and (now - b.closed_at) >= CLOSED_RUN_TTL_S)
            or ((now - b.updated_at) >= 1800.0)
        ]
        for k in stale_keys:
            self._buckets.pop(k, None)
        while len(self._buckets) > MAX_ACTIVE_RUNS:
            oldest_key = min(self._buckets.items(), key=lambda kv: kv[1].updated_at)[0]
            self._buckets.pop(oldest_key, None)

    def publish(
        self,
        data_dir: Path | str,
        engagement_id: str,
        run_id: str,
        text: str,
        *,
        notify_broker: bool = True,
    ) -> dict[str, Any] | None:
        raw = str(text or "")
        if not raw:
            return None
        safe_text = security_primitives.scrub_text_pii_and_secrets(raw, max_len=MAX_CHUNK_CHARS)
        if not safe_text:
            return None
        key = _norm_key(data_dir, engagement_id, run_id)
        now = time.monotonic()
        with self._lock:
            self._evict_stale_locked(now)
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _RunTokenBucket()
                self._buckets[key] = bucket
            tseq = bucket.next_seq
            bucket.next_seq += 1
            bucket.updated_at = now
            chunk = {
                "tseq": tseq,
                "run_id": key[2],
                "engagement_id": key[1],
                "text": safe_text,
            }
            bucket.chunks.append(chunk)
        if notify_broker:
            event_broker.publish_run_update(data_dir, key[1], key[2], seq=0, kind="token")
        return chunk

    def read_after(
        self,
        data_dir: Path | str,
        engagement_id: str,
        run_id: str,
        *,
        after_tseq: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        key = _norm_key(data_dir, engagement_id, run_id)
        cursor = max(0, int(after_tseq))
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                return [], cursor
            out = [dict(c) for c in bucket.chunks if int(c["tseq"]) > cursor]
            last_tseq = int(out[-1]["tseq"]) if out else cursor
            return out, last_tseq

    def mark_closed(self, data_dir: Path | str, engagement_id: str, run_id: str) -> None:
        key = _norm_key(data_dir, engagement_id, run_id)
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is not None:
                bucket.closed_at = now
                bucket.updated_at = now
            self._evict_stale_locked(now)

    def clear_run(self, data_dir: Path | str, engagement_id: str, run_id: str) -> None:
        key = _norm_key(data_dir, engagement_id, run_id)
        with self._lock:
            self._buckets.pop(key, None)

    def stats(self) -> dict[str, int]:
        with self._lock:
            total_chunks = sum(len(b.chunks) for b in self._buckets.values())
            return {
                "active_runs": len(self._buckets),
                "buffered_chunks": total_chunks,
            }


_TOKEN_HUB = TransientTokenHub()


def get_transient_token_hub() -> TransientTokenHub:
    return _TOKEN_HUB


class ThrottledTokenForwarder:
    """将高频单 token 回调按时间窗口（默认 80ms）或字符阈值聚合成批，降低锁竞争与 SSE 帧风暴。"""

    def __init__(
        self,
        *,
        data_dir: Path | str,
        engagement_id: str,
        run_id: str,
        hub: TransientTokenHub | None = None,
        extra_callback: Callable[[str], None] | None = None,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
        char_threshold: int = DEFAULT_FLUSH_CHAR_THRESHOLD,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._eid = str(engagement_id)
        self._run_id = str(run_id)
        self._hub = hub or _TOKEN_HUB
        self._extra_callback = extra_callback
        self._flush_interval_s = max(0.01, float(flush_interval_s))
        self._char_threshold = max(16, min(int(char_threshold), MAX_CHUNK_CHARS))
        self._lock = threading.Lock()
        self._buf: list[str] = []
        self._buf_len = 0
        self._last_flush = time.monotonic()

    def __call__(self, token: str) -> None:
        piece = str(token or "")
        if not piece:
            return
        if self._extra_callback is not None:
            try:
                self._extra_callback(piece)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("extra on_token callback error err=%s", type(exc).__name__)
        emit_text = ""
        now = time.monotonic()
        with self._lock:
            self._buf.append(piece)
            self._buf_len += len(piece)
            if self._buf_len >= self._char_threshold or (now - self._last_flush) >= self._flush_interval_s:
                joined = "".join(self._buf)
                safe_prefix, hold_tail = _split_safe_emit_prefix(joined)
                if safe_prefix:
                    emit_text = safe_prefix
                    self._buf = [hold_tail] if hold_tail else []
                    self._buf_len = len(hold_tail)
                    self._last_flush = now
        if emit_text:
            self._publish_scrubbed(emit_text)

    def flush(self) -> None:
        with self._lock:
            if not self._buf:
                return
            emit_text = "".join(self._buf)
            self._buf.clear()
            self._buf_len = 0
            self._last_flush = time.monotonic()
        self._publish_scrubbed(emit_text)

    def close(self) -> None:
        self.flush()
        self._hub.mark_closed(self._data_dir, self._eid, self._run_id)

    def _publish_scrubbed(self, text: str) -> None:
        # 先在完整窗口上执行跨分片脱敏，再切分 <=512 字符片推送，彻底堵死跨片切分密钥/PII 绕过
        scrubbed = security_primitives.scrub_text_pii_and_secrets(text, max_len=max(len(text) + 128, MAX_CHUNK_CHARS))
        for idx in range(0, len(scrubbed), MAX_CHUNK_CHARS):
            part = scrubbed[idx : idx + MAX_CHUNK_CHARS]
            if part:
                self._hub.publish(self._data_dir, self._eid, self._run_id, part, notify_broker=True)


__all__ = [
    "MAX_CHUNKS_PER_RUN",
    "MAX_CHUNK_CHARS",
    "MAX_ACTIVE_RUNS",
    "CLOSED_RUN_TTL_S",
    "DEFAULT_FLUSH_INTERVAL_S",
    "DEFAULT_FLUSH_CHAR_THRESHOLD",
    "TransientTokenHub",
    "ThrottledTokenForwarder",
    "get_transient_token_hub",
]
