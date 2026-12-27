"""OpenTelemetry GenAI 语义规范（gen_ai.*）与 MCP / WASM / Storage 低基数指标（v3.1.0）。

架构与隐私硬红线（零外部 OTel SDK 重依赖，纯 Python 标准库）：
1. **严格低基数标签**：仅允许受控枚举或规范化短标识（`gen_ai_system`、`gen_ai_operation_name`、
   `tool_name`、`backend`、`status`、`transport`），严禁将 prompt 正文、`engagement_id`、
   客户名、文件路径、邮箱或错误堆栈注入 Prometheus 标签；
2. **默认 `NO_CONTENT` 内容零采集**：对应 OpenTelemetry `OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT=NO_CONTENT`，
   绝不记录模型输入输出原文，杜绝 PII / 涉密内容泄露至观测后端；
3. **标准 Prometheus Text 0.0.4 输出**：可直接挂接既有 `/metrics` 端点，兼容 Prometheus / VictoriaMetrics /
   OpenTelemetry Collector Prometheus Receiver。
"""

from __future__ import annotations

import re
import threading
from typing import Any

CAPTURE_CONTENT_POLICY = "NO_CONTENT"
SEMCONV_VERSION = "otel-genai/1.28"

_DURATION_BUCKETS: tuple[float, ...] = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
_SAFE_LABEL_RE = re.compile(r"[^a-z0-9_.-]+")

_ALLOWED_GENAI_OPS: frozenset[str] = frozenset(
    {"chat", "embeddings", "execute_tool", "replay", "review", "document_parse", "other"}
)
_ALLOWED_STATUSES: frozenset[str] = frozenset({"ok", "error", "blocked", "timeout"})
_ALLOWED_TRANSPORTS: frozenset[str] = frozenset({"http_rest", "mcp_streamable_http", "cli", "internal"})
_ALLOWED_BACKENDS: frozenset[str] = frozenset({"file", "postgres", "sqlite", "local_blob", "s3_blob"})
_ALLOWED_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "edge_pii_csv_scan",
        "readonly_sqlite_inspect",
        "readonly_git_inspect",
        "readonly_docling_parse",
        "wasm_sandbox_exec",
        "bandi_engagement_health_summary",
        "bandi_propose_delivery_action",
        "list_engagements",
        "get_engagement_summary",
    }
)
_ALLOWED_SIEM_STATUSES: frozenset[str] = frozenset({"enqueued", "delivered", "failed", "dropped"})
_ALLOWED_INJECTION_SOURCES: frozenset[str] = frozenset({"docling", "repo_intake", "ac_worker", "api"})
_ALLOWED_INJECTION_VERDICTS: frozenset[str] = frozenset({"clean", "warn", "blocked_sanitized"})
_ALLOWED_INJECTION_ENGINES: frozenset[str] = frozenset({"rust_bandi_edge", "python_fallback"})
_MAX_GENAI_SYSTEM_LABELS = 32


def _clean_slug(raw: str, *, default: str = "unknown", max_len: int = 32) -> str:
    val = _SAFE_LABEL_RE.sub("_", str(raw or "").strip().lower()).strip("_")
    return val[:max_len] if val else default


def _norm_enum(raw: str, allowed: frozenset[str], default: str) -> str:
    val = str(raw or "").strip().lower()
    return val if val in allowed else default


def _esc(val: str) -> str:
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class _HistogramEntry:
    __slots__ = ("buckets", "total_sum", "total_count")

    def __init__(self) -> None:
        self.buckets: list[int] = [0] * len(_DURATION_BUCKETS)
        self.total_sum: float = 0.0
        self.total_count: int = 0

    def observe(self, seconds: float) -> None:
        val = max(0.0, float(seconds))
        self.total_sum += val
        self.total_count += 1
        for idx, upper in enumerate(_DURATION_BUCKETS):
            if val <= upper:
                self.buckets[idx] += 1


class OTelGenAIMetricsRegistry:
    """线程安全的 OTel GenAI + MCP + WASM + Storage 指标注册器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._genai_ops: dict[tuple[str, str, str], int] = {}
        self._genai_dur: dict[tuple[str, str], _HistogramEntry] = {}
        self._genai_tokens: dict[tuple[str, str, str], int] = {}
        self._mcp_calls: dict[tuple[str, str, str], int] = {}
        self._mcp_dur: dict[tuple[str, str], _HistogramEntry] = {}
        self._wasm_execs: dict[str, int] = {}
        self._wasm_fuel_total: int = 0
        self._wasm_dur: _HistogramEntry = _HistogramEntry()
        self._storage_ops: dict[tuple[str, str, str], int] = {}
        self._pg_pool_gauges: dict[str, int] = {
            "pool_size": 0,
            "pool_available": 0,
            "requests_waiting": 0,
            "max_size": 0,
        }
        self._pg_pool_timeouts: int = 0
        self._siem_events: dict[str, int] = {}
        self._siem_queue_depth: int = 0
        self._injection_scans: dict[tuple[str, str, str], int] = {}

    def reset(self) -> None:
        with self._lock:
            self._genai_ops.clear()
            self._genai_dur.clear()
            self._genai_tokens.clear()
            self._mcp_calls.clear()
            self._mcp_dur.clear()
            self._wasm_execs.clear()
            self._wasm_fuel_total = 0
            self._wasm_dur = _HistogramEntry()
            self._storage_ops.clear()
            self._pg_pool_gauges = {
                "pool_size": 0,
                "pool_available": 0,
                "requests_waiting": 0,
                "max_size": 0,
            }
            self._pg_pool_timeouts = 0
            self._siem_events.clear()
            self._siem_queue_depth = 0
            self._injection_scans.clear()

    def record_genai_operation(
        self,
        *,
        system: str,
        operation: str,
        status: str = "ok",
        duration_s: float = 0.0,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        sys_lbl = _clean_slug(system, default="unknown", max_len=24)
        op_lbl = _norm_enum(operation, _ALLOWED_GENAI_OPS, "other")
        st_lbl = _norm_enum(status, _ALLOWED_STATUSES, "error")
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))
        with self._lock:
            key = (sys_lbl, op_lbl, st_lbl)
            self._genai_ops[key] = self._genai_ops.get(key, 0) + 1
            hist = self._genai_dur.get((sys_lbl, op_lbl))
            if hist is None:
                hist = _HistogramEntry()
                self._genai_dur[(sys_lbl, op_lbl)] = hist
            hist.observe(duration_s)
            if in_tok > 0:
                tk = (sys_lbl, op_lbl, "input")
                self._genai_tokens[tk] = self._genai_tokens.get(tk, 0) + in_tok
            if out_tok > 0:
                tk = (sys_lbl, op_lbl, "output")
                self._genai_tokens[tk] = self._genai_tokens.get(tk, 0) + out_tok

    def record_mcp_tool(
        self,
        *,
        tool_name: str,
        status: str,
        duration_s: float = 0.0,
        transport: str = "http_rest",
    ) -> None:
        raw_slug = _clean_slug(tool_name, default="unknown_tool", max_len=40)
        # 严格白名单归一化，杜绝任意未知工具名导致 Prometheus 标签高基数/内存膨胀 DoS
        tool_lbl = raw_slug if raw_slug in _ALLOWED_MCP_TOOLS else "unknown_tool"
        st_lbl = _norm_enum(status, _ALLOWED_STATUSES, "error")
        tr_lbl = _norm_enum(transport, _ALLOWED_TRANSPORTS, "http_rest")
        with self._lock:
            key = (tool_lbl, st_lbl, tr_lbl)
            self._mcp_calls[key] = self._mcp_calls.get(key, 0) + 1
            hist = self._mcp_dur.get((tool_lbl, tr_lbl))
            if hist is None:
                hist = _HistogramEntry()
                self._mcp_dur[(tool_lbl, tr_lbl)] = hist
            hist.observe(duration_s)

    def record_wasm_execution(
        self,
        *,
        status: str,
        fuel_consumed: int = 0,
        duration_s: float = 0.0,
    ) -> None:
        st_lbl = _norm_enum(status, _ALLOWED_STATUSES, "error")
        fuel = max(0, int(fuel_consumed or 0))
        with self._lock:
            self._wasm_execs[st_lbl] = self._wasm_execs.get(st_lbl, 0) + 1
            self._wasm_fuel_total += fuel
            self._wasm_dur.observe(duration_s)

    def record_storage_op(
        self,
        *,
        backend: str,
        operation: str,
        status: str = "ok",
    ) -> None:
        bk_lbl = _norm_enum(backend, _ALLOWED_BACKENDS, "file")
        op_lbl = _clean_slug(operation, default="op", max_len=24)
        st_lbl = _norm_enum(status, _ALLOWED_STATUSES, "error")
        with self._lock:
            key = (bk_lbl, op_lbl, st_lbl)
            self._storage_ops[key] = self._storage_ops.get(key, 0) + 1

    def record_pg_pool_snapshot(
        self,
        *,
        pool_size: int = 0,
        pool_available: int = 0,
        requests_waiting: int = 0,
        max_size: int = 0,
    ) -> None:
        with self._lock:
            self._pg_pool_gauges["pool_size"] = max(0, int(pool_size))
            self._pg_pool_gauges["pool_available"] = max(0, int(pool_available))
            self._pg_pool_gauges["requests_waiting"] = max(0, int(requests_waiting))
            self._pg_pool_gauges["max_size"] = max(0, int(max_size))

    def record_pg_pool_timeout(self) -> None:
        with self._lock:
            self._pg_pool_timeouts += 1

    def record_siem_webhook_event(self, *, status: str, queue_depth: int = 0) -> None:
        st_lbl = _norm_enum(status, _ALLOWED_SIEM_STATUSES, "failed")
        with self._lock:
            self._siem_events[st_lbl] = self._siem_events.get(st_lbl, 0) + 1
            self._siem_queue_depth = max(0, int(queue_depth))

    def record_injection_scan(
        self,
        *,
        source: str,
        verdict: str,
        engine: str,
    ) -> None:
        src_lbl = _norm_enum(source, _ALLOWED_INJECTION_SOURCES, "api")
        ver_lbl = _norm_enum(verdict, _ALLOWED_INJECTION_VERDICTS, "clean")
        eng_lbl = _norm_enum(engine, _ALLOWED_INJECTION_ENGINES, "python_fallback")
        with self._lock:
            key = (src_lbl, ver_lbl, eng_lbl)
            self._injection_scans[key] = self._injection_scans.get(key, 0) + 1

    def injection_guard_summary(self) -> dict[str, Any]:
        with self._lock:
            total = sum(self._injection_scans.values())
            blocked = sum(v for (_s, verd, _e), v in self._injection_scans.items() if verd == "blocked_sanitized")
            warned = sum(v for (_s, verd, _e), v in self._injection_scans.items() if verd == "warn")
            clean = sum(v for (_s, verd, _e), v in self._injection_scans.items() if verd == "clean")
            by_source: dict[str, int] = {}
            by_engine: dict[str, int] = {}
            for (src, _verd, eng), cnt in self._injection_scans.items():
                by_source[src] = by_source.get(src, 0) + cnt
                by_engine[eng] = by_engine.get(eng, 0) + cnt
            return {
                "scans_total": total,
                "clean_total": clean,
                "warn_total": warned,
                "blocked_sanitized_total": blocked,
                "by_source": dict(sorted(by_source.items())),
                "by_engine": dict(sorted(by_engine.items())),
                "policy": "two_tier_structural_zero_false_positive",
            }

    def snapshot_summary(self) -> dict[str, Any]:
        inj = self.injection_guard_summary()
        with self._lock:
            return {
                "semconv_version": SEMCONV_VERSION,
                "capture_content_policy": CAPTURE_CONTENT_POLICY,
                "genai_operations_total": sum(self._genai_ops.values()),
                "genai_tokens_total": sum(self._genai_tokens.values()),
                "mcp_tool_invocations_total": sum(self._mcp_calls.values()),
                "wasm_executions_total": sum(self._wasm_execs.values()),
                "wasm_fuel_consumed_total": self._wasm_fuel_total,
                "storage_operations_total": sum(self._storage_ops.values()),
                "pg_pool_timeouts_total": self._pg_pool_timeouts,
                "siem_webhook_events_total": sum(self._siem_events.values()),
                "siem_webhook_queue_depth": self._siem_queue_depth,
                "injection_scans_total": inj["scans_total"],
                "injection_blocked_sanitized_total": inj["blocked_sanitized_total"],
                "injection_warn_total": inj["warn_total"],
            }

    def render_prometheus(self) -> str:
        lines: list[str] = [
            "# HELP bandi_otel_genai_info OpenTelemetry GenAI semantic conventions telemetry policy.",
            "# TYPE bandi_otel_genai_info gauge",
            (
                f'bandi_otel_genai_info{{semconv="{_esc(SEMCONV_VERSION)}",'
                f'capture_content="{_esc(CAPTURE_CONTENT_POLICY)}"}} 1'
            ),
        ]
        with self._lock:
            lines.extend([
                "# HELP gen_ai_client_operations_total Total GenAI client operations grouped by system, operation, and status.",
                "# TYPE gen_ai_client_operations_total counter",
            ])
            for (sys_lbl, op_lbl, st_lbl), cnt in sorted(self._genai_ops.items()):
                lines.append(
                    f'gen_ai_client_operations_total{{gen_ai_system="{_esc(sys_lbl)}",'
                    f'gen_ai_operation_name="{_esc(op_lbl)}",status="{_esc(st_lbl)}"}} {cnt}'
                )

            lines.extend([
                "# HELP gen_ai_client_token_usage_total Total GenAI tokens consumed (input/output).",
                "# TYPE gen_ai_client_token_usage_total counter",
            ])
            for (sys_lbl, op_lbl, tok_type), cnt in sorted(self._genai_tokens.items()):
                lines.append(
                    f'gen_ai_client_token_usage_total{{gen_ai_system="{_esc(sys_lbl)}",'
                    f'gen_ai_operation_name="{_esc(op_lbl)}",gen_ai_token_type="{_esc(tok_type)}"}} {cnt}'
                )

            lines.extend([
                "# HELP gen_ai_client_operation_duration_seconds GenAI client operation latency histogram.",
                "# TYPE gen_ai_client_operation_duration_seconds histogram",
            ])
            for (sys_lbl, op_lbl), hist in sorted(self._genai_dur.items()):
                base_lbl = f'gen_ai_system="{_esc(sys_lbl)}",gen_ai_operation_name="{_esc(op_lbl)}"'
                for upper, bcnt in zip(_DURATION_BUCKETS, hist.buckets):
                    lines.append(
                        f'gen_ai_client_operation_duration_seconds_bucket{{{base_lbl},le="{upper}"}} {bcnt}'
                    )
                lines.append(
                    f'gen_ai_client_operation_duration_seconds_bucket{{{base_lbl},le="+Inf"}} {hist.total_count}'
                )
                lines.append(f"gen_ai_client_operation_duration_seconds_sum{{{base_lbl}}} {hist.total_sum:.6f}")
                lines.append(f"gen_ai_client_operation_duration_seconds_count{{{base_lbl}}} {hist.total_count}")

            lines.extend([
                "# HELP bandi_mcp_tool_invocations_total Total read-only MCP tool invocations.",
                "# TYPE bandi_mcp_tool_invocations_total counter",
            ])
            for (tool_lbl, st_lbl, tr_lbl), cnt in sorted(self._mcp_calls.items()):
                lines.append(
                    f'bandi_mcp_tool_invocations_total{{tool_name="{_esc(tool_lbl)}",'
                    f'status="{_esc(st_lbl)}",transport="{_esc(tr_lbl)}"}} {cnt}'
                )

            lines.extend([
                "# HELP bandi_mcp_tool_duration_seconds Read-only MCP tool latency histogram.",
                "# TYPE bandi_mcp_tool_duration_seconds histogram",
            ])
            for (tool_lbl, tr_lbl), hist in sorted(self._mcp_dur.items()):
                base_lbl = f'tool_name="{_esc(tool_lbl)}",transport="{_esc(tr_lbl)}"'
                for upper, bcnt in zip(_DURATION_BUCKETS, hist.buckets):
                    lines.append(f'bandi_mcp_tool_duration_seconds_bucket{{{base_lbl},le="{upper}"}} {bcnt}')
                lines.append(f'bandi_mcp_tool_duration_seconds_bucket{{{base_lbl},le="+Inf"}} {hist.total_count}')
                lines.append(f"bandi_mcp_tool_duration_seconds_sum{{{base_lbl}}} {hist.total_sum:.6f}")
                lines.append(f"bandi_mcp_tool_duration_seconds_count{{{base_lbl}}} {hist.total_count}")

            lines.extend([
                "# HELP bandi_wasm_sandbox_executions_total Total Rust WASM sandbox executions.",
                "# TYPE bandi_wasm_sandbox_executions_total counter",
            ])
            for st_lbl, cnt in sorted(self._wasm_execs.items()):
                lines.append(f'bandi_wasm_sandbox_executions_total{{status="{_esc(st_lbl)}"}} {cnt}')

            lines.extend([
                "# HELP bandi_wasm_sandbox_fuel_consumed_total Total deterministic WASM instruction fuel consumed.",
                "# TYPE bandi_wasm_sandbox_fuel_consumed_total counter",
                f"bandi_wasm_sandbox_fuel_consumed_total {self._wasm_fuel_total}",
                "# HELP bandi_wasm_sandbox_duration_seconds Rust WASM sandbox execution latency histogram.",
                "# TYPE bandi_wasm_sandbox_duration_seconds histogram",
            ])
            for upper, bcnt in zip(_DURATION_BUCKETS, self._wasm_dur.buckets):
                lines.append(f'bandi_wasm_sandbox_duration_seconds_bucket{{le="{upper}"}} {bcnt}')
            lines.append(f'bandi_wasm_sandbox_duration_seconds_bucket{{le="+Inf"}} {self._wasm_dur.total_count}')
            lines.append(f"bandi_wasm_sandbox_duration_seconds_sum {self._wasm_dur.total_sum:.6f}")
            lines.append(f"bandi_wasm_sandbox_duration_seconds_count {self._wasm_dur.total_count}")

            lines.extend([
                "# HELP bandi_storage_operations_total Total state repository and blob storage operations.",
                "# TYPE bandi_storage_operations_total counter",
            ])
            for (bk_lbl, op_lbl, st_lbl), cnt in sorted(self._storage_ops.items()):
                lines.append(
                    f'bandi_storage_operations_total{{backend="{_esc(bk_lbl)}",'
                    f'operation="{_esc(op_lbl)}",status="{_esc(st_lbl)}"}} {cnt}'
                )

            lines.extend([
                "# HELP bandi_pg_pool_connections Current PostgreSQL connection pool state gauges.",
                "# TYPE bandi_pg_pool_connections gauge",
                f'bandi_pg_pool_connections{{state="size"}} {self._pg_pool_gauges["pool_size"]}',
                f'bandi_pg_pool_connections{{state="available"}} {self._pg_pool_gauges["pool_available"]}',
                f'bandi_pg_pool_connections{{state="waiting"}} {self._pg_pool_gauges["requests_waiting"]}',
                f'bandi_pg_pool_connections{{state="max"}} {self._pg_pool_gauges["max_size"]}',
                "# HELP bandi_pg_pool_timeouts_total Total PostgreSQL connection pool acquisition timeouts.",
                "# TYPE bandi_pg_pool_timeouts_total counter",
                f"bandi_pg_pool_timeouts_total {self._pg_pool_timeouts}",
                "# HELP bandi_siem_webhook_events_total Total async SIEM webhook pipeline events by status.",
                "# TYPE bandi_siem_webhook_events_total counter",
            ])
            for st_lbl, cnt in sorted(self._siem_events.items()):
                lines.append(f'bandi_siem_webhook_events_total{{status="{_esc(st_lbl)}"}} {cnt}')
            lines.extend([
                "# HELP bandi_siem_webhook_queue_depth Current pending async SIEM webhook queue depth.",
                "# TYPE bandi_siem_webhook_queue_depth gauge",
                f"bandi_siem_webhook_queue_depth {self._siem_queue_depth}",
                "# HELP bandi_injection_scans_total Total execution-layer indirect prompt injection scans by source, verdict, and engine.",
                "# TYPE bandi_injection_scans_total counter",
            ])
            for (src_lbl, ver_lbl, eng_lbl), cnt in sorted(self._injection_scans.items()):
                lines.append(
                    f'bandi_injection_scans_total{{source="{_esc(src_lbl)}",'
                    f'verdict="{_esc(ver_lbl)}",engine="{_esc(eng_lbl)}"}} {cnt}'
                )
        return "\n".join(lines) + "\n"


METRICS = OTelGenAIMetricsRegistry()

__all__ = [
    "CAPTURE_CONTENT_POLICY",
    "METRICS",
    "OTelGenAIMetricsRegistry",
    "SEMCONV_VERSION",
]
