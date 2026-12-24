"""云原生健康探针与脱敏 Prometheus 指标（v1.2.0 · D-045）。

安全与隐私红线：
1. `/healthz` 与 `/readyz` 为免鉴权探针，只返回极简状态与布尔检查项，
   严禁回显绝对路径、环境变量原文、密钥、客户名或 `engagement_id`。
2. `/metrics` 必须经内部令牌或受控 OIDC 鉴权后访问，仅输出低基数聚合计数与状态，
   严禁输出客户名、`engagement_id`、邮箱、请求路径、查询串或凭据。
3. 本模块全部检查均为纯只读操作，绝不在探针或指标抓取路径中向 `data_dir` 写文件。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

from v2.console import auth as console_auth_mod
from v2.console import policy as policy_mod
from v2.console import tasks as tasks_mod
from v2.fde import api as fde_api_mod
from v2.fde import secret_provider
from v2.fde import sso_oidc

SERVICE_VERSION = "1.2.0"
PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

_PROCESS_START_MONOTONIC = time.monotonic()
_ALLOWED_METHODS: frozenset[str] = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"})
_KNOWN_STAGES: tuple[str, ...] = (
    "draft",
    "discovery",
    "poc",
    "implementation",
    "handover",
    "operate",
    "closed",
)
_KNOWN_DATA_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")
_KNOWN_TASK_STATUSES: tuple[str, ...] = (
    "todo",
    "doing",
    "review",
    "human",
    "waiting_dependency",
    "auth_required",
    "done",
    "blocked",
    "rejected",
    "dead_letter",
)


class RequestMetricsRegistry:
    """线程安全的低基数 HTTP 请求计数器（仅聚合 method + status_class，零路径/PII）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[tuple[str, str], int] = {}

    def record(self, method: str, status_code: int) -> None:
        norm_method = str(method or "OTHER").strip().upper()
        if norm_method not in _ALLOWED_METHODS:
            norm_method = "OTHER"
        try:
            code = int(status_code)
        except (TypeError, ValueError):
            code = 500
        if 200 <= code < 300:
            cls = "2xx"
        elif 300 <= code < 400:
            cls = "3xx"
        elif 400 <= code < 500:
            cls = "4xx"
        elif 500 <= code < 600:
            cls = "5xx"
        else:
            cls = "other"
        key = (norm_method, cls)
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + 1

    def snapshot(self) -> list[tuple[str, str, int]]:
        with self._lock:
            return sorted((m, c, v) for (m, c), v in self._counts.items())


def uptime_seconds() -> float:
    return round(max(0.0, time.monotonic() - _PROCESS_START_MONOTONIC), 2)


def build_healthz_payload(*, service: str = "bandi-fde-console", build: str = "") -> dict[str, Any]:
    """极简存活探针响应（零敏感信息、零磁盘 IO）。"""
    return {
        "status": "ok",
        "ok": True,
        "service": service,
        "version": SERVICE_VERSION,
        "build": str(build or ""),
        "uptime_seconds": uptime_seconds(),
    }


def _check_console_auth_readiness() -> str:
    """检查内部控制台主令牌与 SSO 静态配置的可用性（只读，不回显凭据）。"""
    token_env = os.environ.get(console_auth_mod.TOKEN_ENV, "").strip()
    token_file_env = os.environ.get(console_auth_mod.TOKEN_FILE_ENV, "").strip()
    token_vault_env = os.environ.get(console_auth_mod.TOKEN_VAULT_PATH_ENV, "").strip()
    if not token_env:
        if token_file_env:
            try:
                secret_provider.load_secret_from_file(token_file_env)
            except secret_provider.SecretProviderError:
                return "fail"
        elif token_vault_env:
            sec = secret_provider.provider_health_summary()
            if not sec.get("vault_configured"):
                return "fail"

    sso = sso_oidc.sso_status_summary()
    raw_mode = str(sso.get("mode") or "disabled").strip().lower()
    if raw_mode == "oidc_rs256" and sso.get("jwks_source") == "file":
        if int(sso.get("jwks_key_count") or 0) <= 0:
            return "fail"
    return "ok"


def build_readyz_payload(
    data_dir: Path,
    *,
    portal_only: bool = False,
    service: str | None = None,
    draining: bool = False,
) -> tuple[int, dict[str, Any]]:
    """就绪探针响应（只读校验 data_dir 与关键安全配置，绝不泄露绝对路径或凭据）。

    v1.6.0：当服务进入优雅排空态（`draining=True`）时立即返回 503，通知 K8s/反代摘流。
    """
    svc = service or ("bandi-fde-portal" if portal_only else "bandi-fde-console")
    root = Path(data_dir)
    dir_ok = root.is_dir() and os.access(root, os.R_OK) and os.access(root, os.W_OK)
    checks: dict[str, str] = {
        "data_dir": "ok" if dir_ok else "fail",
    }
    if not portal_only:
        checks["auth_config"] = _check_console_auth_readiness()
    if draining:
        checks["draining"] = "draining"
    ready = (not draining) and all(val == "ok" for val in checks.values())
    status_code = 200 if ready else 503
    status_text = "draining" if draining else ("ready" if ready else "not_ready")
    payload = {
        "status": status_text,
        "ready": ready,
        "service": svc,
        "version": SERVICE_VERSION,
        "checks": checks,
    }
    return status_code, payload


def _esc_label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _index_cache_flags(data_dir: Path) -> tuple[int, int]:
    try:
        from v2.fde import index_cache as index_cache_mod

        status = index_cache_mod.index_status(Path(data_dir))
        present = 1 if status.get("exists") else 0
        fresh = 1 if status.get("fresh") else 0
        return present, fresh
    except Exception:  # noqa: BLE001 - 索引状态异常不拖垮指标抓取
        return 0, 0


def _job_queue_counts(app: Any) -> tuple[int, int]:
    if app is None:
        return 0, 0
    try:
        runner = getattr(app, "job_runner", None)
        if runner is None and hasattr(app, "get_job_runner"):
            runner = app.get_job_runner()
        if runner is None:
            return 0, 0
        if hasattr(runner, "list"):
            jobs = runner.list(limit=200)
        elif hasattr(runner, "list_jobs"):
            jobs = runner.list_jobs()
        else:
            jobs = []
        active = sum(1 for j in jobs if str(j.get("status") or "") == "running")
        queued = sum(1 for j in jobs if str(j.get("status") or "") == "queued")
        return active, queued
    except Exception:  # noqa: BLE001
        return 0, 0


def render_prometheus_metrics(
    data_dir: Path,
    *,
    app: Any = None,
    registry: RequestMetricsRegistry | None = None,
    build: str = "",
    server: Any = None,
) -> str:
    """生成严格脱敏的 Prometheus Text Exposition 0.0.4 文本（零 PII/高基数/凭据）。"""
    root = Path(data_dir)
    draining_flag = bool(getattr(server, "draining", False)) if server is not None else False
    inflight_val = int(getattr(server, "inflight_requests", 0)) if server is not None else 0
    max_workers_val = int(getattr(server, "max_workers", 0)) if server is not None else 0
    ready_code, _ready_payload = build_readyz_payload(root, portal_only=False, draining=draining_flag)
    ready_val = 1 if ready_code == 200 else 0
    strict_policy_val = 1 if policy_mod.is_strict_cloud_policy_enabled() else 0

    stage_counts: dict[str, int] = {st: 0 for st in _KNOWN_STAGES}
    level_counts: dict[str, int] = {lv: 0 for lv in _KNOWN_DATA_LEVELS}
    eng_total = 0
    release_ready_total = 0
    operate_ready_total = 0
    try:
        engagements = fde_api_mod.list_engagements(root)
        eng_total = len(engagements)
        for item in engagements:
            stage = str(item.get("stage") or "unknown").strip().lower()
            if stage not in stage_counts:
                stage = "other"
            stage_counts[stage] = stage_counts.get(stage, 0) + 1
            lvl = str(item.get("data_level") or "L3").strip().upper()
            if lvl not in level_counts:
                lvl = "L3"
            level_counts[lvl] = level_counts.get(lvl, 0) + 1
            dg = item.get("delivery_gates") if isinstance(item.get("delivery_gates"), dict) else {}
            if dg.get("release_ready"):
                release_ready_total += 1
            if dg.get("operate_ready"):
                operate_ready_total += 1
    except Exception:  # noqa: BLE001 - 读盘失败不令 /metrics 500
        pass

    task_counts: dict[str, int] = {st: 0 for st in _KNOWN_TASK_STATUSES}
    try:
        task_items, _task_errs = tasks_mod.list_tasks(root, limit=500)
        for task in task_items:
            st = str(task.get("status") or "unknown").strip().lower()
            if st == "superseded":
                continue
            if st not in task_counts:
                st = "other"
            task_counts[st] = task_counts.get(st, 0) + 1
    except Exception:  # noqa: BLE001
        pass

    active_jobs, queued_jobs = _job_queue_counts(app)
    idx_present, idx_fresh = _index_cache_flags(root)

    lines: list[str] = [
        "# HELP bandi_build_info Bandi FDE console build metadata.",
        "# TYPE bandi_build_info gauge",
        f'bandi_build_info{{version="{_esc_label(SERVICE_VERSION)}",service="console",build="{_esc_label(build)}"}} 1',
        "# HELP bandi_uptime_seconds Process uptime in seconds.",
        "# TYPE bandi_uptime_seconds gauge",
        f"bandi_uptime_seconds {uptime_seconds()}",
        "# HELP bandi_ready Whether the console process passed readiness checks (1=ready, 0=not_ready).",
        "# TYPE bandi_ready gauge",
        f"bandi_ready {ready_val}",
        "# HELP bandi_strict_cloud_policy_enabled Whether BANDI_STRICT_CLOUD_DATA_LEVEL fail-closed policy is active.",
        "# TYPE bandi_strict_cloud_policy_enabled gauge",
        f"bandi_strict_cloud_policy_enabled {strict_policy_val}",
        "# HELP bandi_engagements_total Total FDE engagements in data_dir.",
        "# TYPE bandi_engagements_total gauge",
        f"bandi_engagements_total {eng_total}",
        "# HELP bandi_engagements_by_stage FDE engagement count grouped by lifecycle stage.",
        "# TYPE bandi_engagements_by_stage gauge",
    ]
    for st in sorted(stage_counts.keys()):
        lines.append(f'bandi_engagements_by_stage{{stage="{_esc_label(st)}"}} {stage_counts[st]}')

    lines.extend([
        "# HELP bandi_engagements_by_data_level FDE engagement count grouped by data classification level.",
        "# TYPE bandi_engagements_by_data_level gauge",
    ])
    for lv in _KNOWN_DATA_LEVELS:
        lines.append(f'bandi_engagements_by_data_level{{data_level="{lv}"}} {level_counts.get(lv, 0)}')

    lines.extend([
        "# HELP bandi_engagements_release_ready_total Number of engagements passing release_ready gate.",
        "# TYPE bandi_engagements_release_ready_total gauge",
        f"bandi_engagements_release_ready_total {release_ready_total}",
        "# HELP bandi_engagements_operate_ready_total Number of engagements passing operate_ready gate.",
        "# TYPE bandi_engagements_operate_ready_total gauge",
        f"bandi_engagements_operate_ready_total {operate_ready_total}",
        "# HELP bandi_tasks_by_status Console task count grouped by status.",
        "# TYPE bandi_tasks_by_status gauge",
    ])
    for st in sorted(task_counts.keys()):
        lines.append(f'bandi_tasks_by_status{{status="{_esc_label(st)}"}} {task_counts[st]}')

    lines.extend([
        "# HELP bandi_jobs_active Currently executing async dispatch jobs.",
        "# TYPE bandi_jobs_active gauge",
        f"bandi_jobs_active {active_jobs}",
        "# HELP bandi_jobs_queued Queued async dispatch jobs waiting for execution.",
        "# TYPE bandi_jobs_queued gauge",
        f"bandi_jobs_queued {queued_jobs}",
        "# HELP bandi_index_cache_present Whether disposable D-031 SQLite read-only index file exists (1=yes, 0=no).",
        "# TYPE bandi_index_cache_present gauge",
        f"bandi_index_cache_present {idx_present}",
        "# HELP bandi_index_cache_fresh Whether disposable D-031 SQLite index matches current file-truth fingerprint.",
        "# TYPE bandi_index_cache_fresh gauge",
        f"bandi_index_cache_fresh {idx_fresh}",
        "# HELP bandi_http_draining Whether HTTP server is currently draining for graceful shutdown (1=yes, 0=no).",
        "# TYPE bandi_http_draining gauge",
        f"bandi_http_draining {1 if draining_flag else 0}",
        "# HELP bandi_http_inflight_requests Currently active HTTP requests handled by bounded thread pool.",
        "# TYPE bandi_http_inflight_requests gauge",
        f"bandi_http_inflight_requests {inflight_val}",
        "# HELP bandi_http_max_workers Configured bounded thread pool size for HTTP requests.",
        "# TYPE bandi_http_max_workers gauge",
        f"bandi_http_max_workers {max_workers_val}",
        "# HELP bandi_http_requests_total Total HTTP responses grouped by method and status class.",
        "# TYPE bandi_http_requests_total counter",
    ])
    if registry is not None:
        for method, status_cls, count in registry.snapshot():
            lines.append(
                f'bandi_http_requests_total{{method="{_esc_label(method)}",status_class="{_esc_label(status_cls)}"}} {count}'
            )
    return "\n".join(lines) + "\n"


__all__ = [
    "PROMETHEUS_CONTENT_TYPE",
    "RequestMetricsRegistry",
    "SERVICE_VERSION",
    "build_healthz_payload",
    "build_readyz_payload",
    "render_prometheus_metrics",
    "uptime_seconds",
]
