"""多项目经营驾驶舱（Portfolio Operating View，v0.9 · D-011 / D-035 / D-043）。

设计边界：
1. **严格权限隔离（D-012）**：支持传入 `allowed_engagements`（来自操作员 `engagement_scopes`），
   仅汇总当前操作员有权访问的项目，绝不泄露越权项目名称、ID 或统计数字；
2. **故障隔离（fail-isolated）**：单个项目文件损坏不会拖垮全盘驾驶舱，记入
   `corrupt_engagements` 并自动进入 `P0` 优先行动队列；
3. **诚实度量（D-019 / D-035）**：真实汇总三段交付门禁（`client_approved` / `release_ready` /
   `operate_ready`）、版本化 EvalRun 回归、自动巡检告警、变更配额耗尽、紧急复盘逾期、
   ARD 修订领先已发布快照与 `l3_real_acceptance_count`（绝不伪造绿灯）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from . import api as fde_api
from . import store

PORTFOLIO_SCHEMA_VERSION = "0.9.0"

_SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _discover_engagement_ids(data_dir: Path) -> list[str]:
    root = store.engagements_root(Path(data_dir))
    if not root.is_dir():
        return []
    ids: list[str] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if child.is_dir() and (child / "engagement.json").is_file():
            ids.append(child.name)
    return ids


def build_portfolio_summary(
    data_dir: Path,
    *,
    allowed_engagements: Sequence[str] | None = None,
) -> dict[str, Any]:
    """跨授权 Engagement 聚合真实经营指标与确定性优先行动队列（只读）。"""
    allowed_set = {str(x).strip() for x in (allowed_engagements or ()) if str(x).strip()}
    candidate_ids = _discover_engagement_ids(data_dir)
    if allowed_set:
        candidate_ids = [eid for eid in candidate_ids if eid in allowed_set]

    by_phase: dict[str, int] = {
        "phase0": 0,
        "phase1": 0,
        "phase2": 0,
        "phase3": 0,
        "phase4": 0,
        "unknown": 0,
    }
    by_data_level: dict[str, int] = {"L1": 0, "L2": 0, "L3": 0}
    by_realism_level: dict[str, int] = {
        "NONE": 0,
        "L0": 0,
        "L1": 0,
        "L2": 0,
        "L3": 0,
        "L4": 0,
        "L5": 0,
        "L6": 0,
    }

    gates_health = {
        "client_approved_count": 0,
        "release_ready_count": 0,
        "operate_ready_count": 0,
    }
    risk_counters = {
        "eval_regression_count": 0,
        "patrol_alert_count": 0,
        "quota_renegotiation_count": 0,
        "emergency_overdue_count": 0,
        "stale_evidence_engagements": 0,
        "ard_ahead_of_published_count": 0,
        "drift_review_count": 0,
    }

    ac_total_all = 0
    ac_covered_all = 0
    l3_real_acceptance_count = 0
    corrupt_engagements: list[dict[str, str]] = []
    attention_queue: list[dict[str, str]] = []
    rows: list[dict[str, Any]] = []

    def add_attention(
        severity: str,
        eid: str,
        customer: str,
        code: str,
        reason: str,
        recommended_action: str,
    ) -> None:
        attention_queue.append(
            {
                "severity": severity,
                "engagement_id": eid,
                "customer": customer,
                "code": code,
                "reason": reason,
                "recommended_action": recommended_action,
            }
        )

    for eid in candidate_ids:
        try:
            detail = fde_api.engagement_detail(Path(data_dir), eid)
        except Exception as exc:  # noqa: BLE001 - 单项目损坏 fail-isolated 不拖垮全盘
            corrupt_engagements.append({"engagement_id": eid, "error": type(exc).__name__})
            add_attention(
                "P0",
                eid,
                eid,
                "engagement_corrupt",
                f"项目数据损坏无法读取（{type(exc).__name__}）",
                "排查目录完整性并运行备份恢复演练",
            )
            continue

        eng = detail["engagement"]
        customer = str(eng.get("customer") or eid)
        level = str(eng.get("data_level") or "L3")
        by_data_level[level] = by_data_level.get(level, 0) + 1

        phase_key = str(((detail.get("lifecycle") or {}).get("internal_phase") or {}).get("key") or "unknown")
        by_phase[phase_key] = by_phase.get(phase_key, 0) + 1

        ladder = detail.get("realism_ladder") or {}
        r_level = str(ladder.get("current_level") or "NONE")
        by_realism_level[r_level] = by_realism_level.get(r_level, 0) + 1
        if ladder.get("l3_acceptance") is True:
            l3_real_acceptance_count += 1

        dg = detail.get("delivery_gates") or {}
        if dg.get("client_approved"):
            gates_health["client_approved_count"] += 1
        if dg.get("release_ready"):
            gates_health["release_ready_count"] += 1
        if dg.get("operate_ready"):
            gates_health["operate_ready_count"] += 1

        acceptance = detail.get("acceptance") or []
        ac_total = len(acceptance)
        ac_covered = sum(1 for item in acceptance if item.get("covered"))
        ac_total_all += ac_total
        ac_covered_all += ac_covered

        readiness = detail.get("readiness") or {}
        if readiness.get("emergency_overdue"):
            risk_counters["emergency_overdue_count"] += 1
            add_attention(
                "P0",
                eid,
                customer,
                "emergency_post_review_overdue",
                "存在已批准紧急变更 24h 复盘逾期（阻断发布与进入 Operate）",
                "立即在管理台补登紧急 CR post-review",
            )

        patrol = detail.get("patrol_summary") or {}
        if patrol.get("alert_active") or patrol.get("status") == "corrupt":
            risk_counters["patrol_alert_count"] += 1
            add_attention(
                "P0",
                eid,
                customer,
                "operate_patrol_alert",
                "自动回归巡检检出漂移/失败或巡检账本损坏",
                "查看最新 Patrol/EvalRun 失败聚类并止血回归",
            )

        eval_sum = detail.get("eval_summary") or {}
        if eval_sum.get("regression_detected") or eval_sum.get("status") == "corrupt":
            risk_counters["eval_regression_count"] += 1
            add_attention(
                "P0",
                eid,
                customer,
                "eval_regression_detected",
                "最新确定性 EvalRun 相对基线存在回归",
                "定位新增失败用例，修复后重跑 EvalRun",
            )

        quota = detail.get("change_quota") or {}
        if quota.get("renegotiation_required"):
            risk_counters["quota_renegotiation_count"] += 1
            add_attention(
                "P1",
                eid,
                customer,
                "change_quota_renegotiation_required",
                f"D-004 变更配额已用尽/超限（{quota.get('used_count', 0)}/{quota.get('quota_limit', 0)}）",
                "由 FDE Lead 与客户 DRI 重谈范围并刷新基线",
            )

        stale_cnt = sum(
            1
            for ev in (detail.get("evidence") or [])
            if not ev.get("invalidated_by") and ev.get("stale_after_ard_revision")
        )
        if stale_cnt > 0:
            risk_counters["stale_evidence_engagements"] += 1
            add_attention(
                "P1",
                eid,
                customer,
                "stale_evidence_after_ard_revision",
                f"ARD 修订后存在 {stale_cnt} 条过时证据未复验",
                "按新 ARD 重新验证并登记有效证据",
            )

        vo = detail.get("value_operate") or {}
        latest_rev = vo.get("latest_review") if isinstance(vo, dict) else None
        if isinstance(latest_rev, dict) and (latest_rev.get("drift_detected") or latest_rev.get("regression_passed") is False):
            risk_counters["drift_review_count"] += 1
            add_attention(
                "P1",
                eid,
                customer,
                "operate_review_drift",
                f"运营复盘（{latest_rev.get('window', '')}）检出漂移或回归未通过",
                "执行 Operate 调优/回滚方案并重跑回归集",
            )

        if detail.get("ard_revision_ahead_of_published"):
            risk_counters["ard_ahead_of_published_count"] += 1
            add_attention(
                "P2",
                eid,
                customer,
                "ard_revision_ahead_of_published",
                "存在领先于客户 Portal 已发布快照的 ARD 修订版本",
                "核对变更影响并显式发布新快照供客户重新签认",
            )

        if eng.get("stage") == "draft":
            add_attention(
                "P2",
                eid,
                customer,
                "draft_pending_activation",
                "项目处于 Draft 态（D-003 准入未完成，禁止派单）",
                "补齐 NDA/SOW/客户DRI/合规路径并激活",
            )

        rows.append(
            {
                "engagement_id": eid,
                "customer": customer,
                "title": str(eng.get("title") or ""),
                "stage": str(eng.get("stage") or ""),
                "phase_key": phase_key,
                "data_level": level,
                "ac_covered": ac_covered,
                "ac_total": ac_total,
                "realism_level": r_level,
                "release_ready": bool(dg.get("release_ready")),
                "operate_ready": bool(dg.get("operate_ready")),
                "eval_regression": bool(eval_sum.get("regression_detected")),
                "patrol_status": str(patrol.get("status") or "none"),
                "quota_renegotiation_required": bool(quota.get("renegotiation_required")),
            }
        )

    attention_queue.sort(
        key=lambda item: (
            _SEVERITY_ORDER.get(item["severity"], 9),
            item["engagement_id"],
            item["code"],
        )
    )

    return {
        "schema_version": PORTFOLIO_SCHEMA_VERSION,
        "generated_at": _now_iso(),
        "scoped": bool(allowed_set),
        "total_engagements": len(candidate_ids),
        "healthy_engagements": len(rows),
        "corrupt_count": len(corrupt_engagements),
        "corrupt_engagements": corrupt_engagements,
        "ac_coverage_ratio": round(ac_covered_all / float(ac_total_all), 4) if ac_total_all > 0 else 0.0,
        "ac_covered_total": ac_covered_all,
        "ac_total": ac_total_all,
        "by_phase": by_phase,
        "by_data_level": by_data_level,
        "by_realism_level": by_realism_level,
        "gates_health": gates_health,
        "risk_counters": risk_counters,
        "l3_real_acceptance_count": l3_real_acceptance_count,
        "attention_count": len(attention_queue),
        "attention_queue": attention_queue,
        "engagements": rows,
    }


__all__ = [
    "PORTFOLIO_SCHEMA_VERSION",
    "build_portfolio_summary",
]
