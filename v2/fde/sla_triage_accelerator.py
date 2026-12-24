"""第二个内置只读诊断加速器模板：日志与 SLA 漂移只读诊断引擎（v1.3.0 · D-048 / D-049）。

定位与边界（严格对齐 `index_advisor.py` 与 `template_catalog.py`）：
1. **纯标准库、纯只读**：不连接外部服务、不执行重启/扩缩容/配置修改等任何生产写动作；
2. **输入**：脱敏采样指标/事件记录（基线窗口 `baseline` + 观测窗口 `current`，每条含
   `service` / `endpoint` / `latency_ms` / `status_code` / `error_code`）；
3. **输出**：确定性延迟分位（P50/P95/P99）漂移、5xx/错误率突增、错误码根因聚类及
   人工执行的只读止血/回滚检查清单；所有输出显式标注 `readonly_only=True`、
   `l3_acceptance=False`、`dba_reviewed=False`；
4. **模板目录诚实原则（D-048 / D-049）**：内置双只读模板（`pg-readonly-index-advisor` 与
   `readonly-log-sla-triage`）入库时强制 `level="pattern"`、`reuse_evidence=[]`，绝不伪造
   虚假客户复用证据来冒充 `accelerator` 或 `certified_solution`，升格必须经真实复用与人审。
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import template_catalog
from . import template_store

SCHEMA_VERSION = "fde-readonly-sla-triage-v1"
DEFAULT_P95_DRIFT_RATIO = 1.50
DEFAULT_ERROR_RATE_THRESHOLD = 0.02
DEFAULT_LATENCY_SLO_MS = 1000.0

NON_CLAIMS: tuple[str, ...] = (
    "本诊断引擎仅对脱敏采样记录执行只读统计与根因聚类，不自动执行任何生产重启、扩缩容或配置变更",
    "诊断结果需由现场值班 SRE / 业务 DRI 复核后按 Runbook 执行（l3_acceptance=false, dba_reviewed=false）",
)


class SlaTriageError(ValueError):
    """只读 SLA 诊断输入校验错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(float(sorted_vals[0]), 2)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return round(float(sorted_vals[lo]), 2)
    frac = rank - lo
    val = sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac
    return round(float(val), 2)


def _normalize_samples(rows: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise SlaTriageError("invalid", f"{label} 必须是采样记录列表")
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise SlaTriageError("invalid", f"{label}[{idx}] 必须是对象")
        service = str(row.get("service") or "unknown-service").strip()[:80]
        endpoint = str(row.get("endpoint") or "/unknown").strip()[:120]
        try:
            latency_ms = float(row.get("latency_ms"))
        except (TypeError, ValueError):
            raise SlaTriageError("invalid", f"{label}[{idx}].latency_ms 必须是数字") from None
        if not math.isfinite(latency_ms) or latency_ms < 0:
            raise SlaTriageError("invalid", f"{label}[{idx}].latency_ms 必须为非负有限数")
        try:
            status_code = int(row.get("status_code", 200))
        except (TypeError, ValueError):
            raise SlaTriageError("invalid", f"{label}[{idx}].status_code 必须是整数") from None
        error_code = str(row.get("error_code") or "").strip()[:80]
        out.append(
            {
                "service": service,
                "endpoint": endpoint,
                "latency_ms": latency_ms,
                "status_code": status_code,
                "error_code": error_code,
            }
        )
    return out


def _window_stats(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    total = len(samples)
    if total == 0:
        return {
            "count": 0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "p99_ms": 0.0,
            "error_count": 0,
            "error_rate": 0.0,
        }
    lats = sorted(s["latency_ms"] for s in samples)
    errs = sum(1 for s in samples if s["status_code"] >= 500 or bool(s["error_code"]))
    return {
        "count": total,
        "p50_ms": _percentile(lats, 50),
        "p95_ms": _percentile(lats, 95),
        "p99_ms": _percentile(lats, 99),
        "error_count": errs,
        "error_rate": round(errs / total, 4),
    }


def analyze_sla_logs(
    *,
    baseline_samples: Sequence[Mapping[str, Any]],
    current_samples: Sequence[Mapping[str, Any]],
    latency_slo_ms: float = DEFAULT_LATENCY_SLO_MS,
    p95_drift_ratio: float = DEFAULT_P95_DRIFT_RATIO,
    error_rate_threshold: float = DEFAULT_ERROR_RATE_THRESHOLD,
) -> dict[str, Any]:
    """对脱敏基线/当前日志采样执行确定性只读 SLA 漂移诊断与错误聚类。"""
    base = _normalize_samples(baseline_samples, "baseline_samples")
    curr = _normalize_samples(current_samples, "current_samples")
    if not curr:
        raise SlaTriageError("invalid", "current_samples 不能为空")

    base_stats = _window_stats(base)
    curr_stats = _window_stats(curr)

    p95_ratio = (
        round(curr_stats["p95_ms"] / base_stats["p95_ms"], 3)
        if base_stats["p95_ms"] > 0
        else (None if curr_stats["p95_ms"] == 0 else 999.0)
    )
    latency_slo_breached = curr_stats["p95_ms"] > float(latency_slo_ms)
    latency_drift_detected = bool(
        (p95_ratio is not None and p95_ratio >= float(p95_drift_ratio)) or latency_slo_breached
    )
    error_spike_detected = curr_stats["error_rate"] >= float(error_rate_threshold)

    # 按 (service, endpoint, error_code/status) 聚类 Top 故障源
    clusters: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in curr:
        is_err = row["status_code"] >= 500 or bool(row["error_code"])
        is_slow = row["latency_ms"] > float(latency_slo_ms)
        if not is_err and not is_slow:
            continue
        reason = row["error_code"] or (f"HTTP_{row['status_code']}" if is_err else "LATENCY_SLO_BREACH")
        key = (row["service"], row["endpoint"], reason)
        entry = clusters.get(key)
        if entry is None:
            entry = {
                "service": row["service"],
                "endpoint": row["endpoint"],
                "signature": reason,
                "hits": 0,
                "max_latency_ms": 0.0,
            }
            clusters[key] = entry
        entry["hits"] += 1
        if row["latency_ms"] > entry["max_latency_ms"]:
            entry["max_latency_ms"] = round(row["latency_ms"], 2)

    top_clusters = sorted(
        clusters.values(),
        key=lambda item: (-item["hits"], -item["max_latency_ms"], item["service"], item["endpoint"]),
    )[:10]

    severity = "healthy"
    if error_spike_detected and latency_drift_detected:
        severity = "critical"
    elif error_spike_detected or latency_drift_detected:
        severity = "degraded"

    checklist: list[str] = []
    if error_spike_detected:
        checklist.append("【只读核查】对照最近 24h 变更单与发布快照，定位 Top 错误签名所属服务版本")
    if latency_drift_detected:
        checklist.append("【只读核查】检查热点接口下游数据库/依赖连接池等待与慢查询指标，不直接执行线上 DDL")
    if severity != "healthy":
        checklist.append("【人工拍板】如触发预设止血条件，按 SolutionManifest.rollback_ref 由值班 SRE 手动回滚")
    else:
        checklist.append("【稳态观测】当前 P95 延迟与错误率均在基线/SLO 阈值内，继续按日常巡检节奏观测")

    return {
        "schema_version": SCHEMA_VERSION,
        "readonly_only": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
        "severity": severity,
        "drift_detected": severity != "healthy",
        "latency_drift_detected": latency_drift_detected,
        "latency_slo_breached": latency_slo_breached,
        "error_spike_detected": error_spike_detected,
        "p95_drift_ratio": p95_ratio,
        "thresholds": {
            "latency_slo_ms": float(latency_slo_ms),
            "p95_drift_ratio": float(p95_drift_ratio),
            "error_rate_threshold": float(error_rate_threshold),
        },
        "baseline": base_stats,
        "current": curr_stats,
        "failure_clusters": top_clusters,
        "readonly_triage_checklist": checklist,
        "non_claims": list(NON_CLAIMS),
    }


def builtin_readonly_templates(*, measured_at: str | None = None) -> list[dict[str, Any]]:
    """返回两份内置只读交付模板草案（严格遵守 D-048/D-049：初始 level='pattern' 且 reuse_evidence=[]）。"""
    ts = measured_at or _now_iso()
    return [
        {
            "format_version": 1,
            "template_id": "pg-readonly-index-advisor",
            "name": "只读 PostgreSQL 索引顾问模板（D-026 / D-028）",
            "level": "pattern",
            "owner": "bandi-fde-core",
            "version": "1.0.0",
            "measured_at": ts,
            "evaluation_ref": "scripts/smoke_v06_counterfactual_pg_docker.py",
            "upgrade_policy": "minor-semver-immutable",
            "deprecation_policy": "90d-notice-with-migration-guide",
            "limitations": [
                "仅限只读采样与隔离沙箱反事实 EXPLAIN，严禁自动向客户生产库执行 DDL/DML",
                "未经客户 DBA 独立签认的脱敏 L3 回放前，l3_acceptance 保持 false",
            ],
            "product_feedback": {
                "knowledge_refs": ["docs/fde-index-advisor-experiment.md", "docs/fde-l3-replay-intake.md"],
                "component_refs": ["v2/fde/index_advisor.py", "v2/fde/counterfactual_pg.py"],
                "lesson_refs": ["D-026", "D-028"],
            },
            "reuse_evidence": [],
        },
        {
            "format_version": 1,
            "template_id": "readonly-log-sla-triage",
            "name": "只读日志与 SLA 漂移诊断模板（D-037 / D-048）",
            "level": "pattern",
            "owner": "bandi-fde-core",
            "version": "1.0.0",
            "measured_at": ts,
            "evaluation_ref": "v2/fde/sla_triage_accelerator.py",
            "upgrade_policy": "minor-semver-immutable",
            "deprecation_policy": "90d-notice-with-migration-guide",
            "limitations": [
                "仅消费脱敏后的延迟与错误码采样，禁止采集原始业务载荷或 PII",
                "仅输出只读根因聚类与人工回滚检查清单，严禁自动执行生产重启或配置改写",
            ],
            "product_feedback": {
                "knowledge_refs": ["docs/fde-privatization-operations-handbook.md"],
                "component_refs": ["v2/fde/sla_triage_accelerator.py", "v2/fde/operate_patrol.py"],
                "lesson_refs": ["D-037", "D-048", "D-049"],
            },
            "reuse_evidence": [],
        },
    ]


def seed_builtin_templates(data_dir: Path, *, measured_at: str | None = None) -> dict[str, Any]:
    """将内置两份只读 pattern 模板幂等写入 Template Catalog（绝不伪造复用证据或跳过人审升格）。"""
    templates = builtin_readonly_templates(measured_at=measured_at)
    saved_items: list[dict[str, Any]] = []
    for tpl in templates:
        template_catalog.validate_template(tpl)
        report = template_catalog.evaluate_template(tpl)
        saved = template_store.save_template(Path(data_dir), tpl)
        saved_items.append(
            {
                "template_id": tpl["template_id"],
                "version": tpl["version"],
                "level": tpl["level"],
                "idempotent": bool(saved.get("idempotent", False)),
                "eligible": bool(report["eligible"]),
                "feedback_ref_count": int(report["feedback_ref_count"]),
            }
        )
    return {
        "seeded_count": len(saved_items),
        "templates": saved_items,
    }


__all__ = [
    "DEFAULT_ERROR_RATE_THRESHOLD",
    "DEFAULT_LATENCY_SLO_MS",
    "DEFAULT_P95_DRIFT_RATIO",
    "NON_CLAIMS",
    "SCHEMA_VERSION",
    "SlaTriageError",
    "analyze_sla_logs",
    "builtin_readonly_templates",
    "seed_builtin_templates",
]
