"""M3 trace 最小实现（S4）：W3C traceparent + 本地 JSONL。

设计约束：
- 不依赖 opentelemetry/Phoenix；OTLP 后续可接。
- trace 写入失败**只 warning，不阻塞主流程**；
- 一个 task/job 一个 `<id>.jsonl`，按天轮转后续再做；
- span 只记结构/元数据，默认不记 prompt 正文。
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_SAFE = re.compile(r"[^A-Za-z0-9_.:-]+")


class TraceError(ValueError):
    """traceparent 不合法。"""


def _hex32() -> str:
    return secrets.token_hex(16)


def _hex16() -> str:
    return secrets.token_hex(8)


def new_traceparent() -> str:
    return "00-" + _hex32() + "-" + _hex16() + "-01"


def parse_traceparent(value: str) -> dict[str, str]:
    match = _TRACEPARENT.match(str(value or "").strip().lower())
    if not match:
        raise TraceError("traceparent 必须是 00-<32hex>-<16hex>-<2hex>")
    trace_id, span_id, flags = match.groups()
    if set(trace_id) == {"0"} or set(span_id) == {"0"}:
        raise TraceError("trace_id/span_id 不能全 0")
    return {"trace_id": trace_id, "parent_span_id": span_id, "flags": flags}


def child_traceparent(parent: str) -> str:
    parsed = parse_traceparent(parent)
    return "00-" + parsed["trace_id"] + "-" + _hex16() + "-" + parsed["flags"]


def trace_env(traceparent: str) -> dict[str, str]:
    parse_traceparent(traceparent)
    return {"TRACEPARENT": traceparent}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TraceWriter:
    """线程安全、fail-open 的本地 trace 写入器。"""

    def __init__(self, data_dir: Path, *, root: str = "trace") -> None:
        self.root = Path(data_dir) / root
        self._lock = threading.Lock()

    @staticmethod
    def _safe_id(value: str) -> str:
        cleaned = _SAFE.sub("_", str(value or "").strip())
        return cleaned or "unknown"

    def span(
        self,
        task_id: str,
        traceparent: str,
        name: str,
        *,
        status: str = "ok",
        attributes: Mapping[str, Any] | None = None,
        started_at: str = "",
        ended_at: str = "",
    ) -> bool:
        try:
            parsed = parse_traceparent(traceparent)
        except TraceError:
            return False
        span_id = _hex16()
        record = {
            "trace_id": parsed["trace_id"],
            "span_id": span_id,
            "parent_span_id": parsed["parent_span_id"],
            "name": str(name or "span"),
            "status": str(status or "ok"),
            "started_at": started_at or _now(),
            "ended_at": ended_at or _now(),
            "attributes": dict(attributes or {}),
        }
        path = self.root / (self._safe_id(task_id) + ".jsonl")
        try:
            with self._lock:
                self.root.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            return True
        except OSError:
            # trace 永远不阻塞业务
            return False

    def read(self, task_id: str, *, limit: int = 2000) -> list[dict[str, Any]]:
        path = self.root / (self._safe_id(task_id) + ".jsonl")
        if not path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
                    if len(rows) >= max(1, int(limit)):
                        break
        except OSError:
            return []
        return rows


__all__ = [
    "TraceError", "TraceWriter", "child_traceparent", "new_traceparent",
    "parse_traceparent", "trace_env",
]
