"""FDE 交付主干写路由（Engagement / ARD / Evidence / Packet / Manifest / Handover / POC / Shadow / V0.4）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any, Mapping

from v2.fde import change_quota_realism as fde_quota_mod
from v2.fde import data_opportunity as fde_data_opp_mod
from v2.fde import eval_evidence as fde_eval_evidence_mod
from v2.fde import handover_bundle as fde_bundle_mod
from v2.fde import poc_shadow as fde_poc_shadow_mod
from v2.fde import solution_manifest as fde_manifest_mod
from v2.fde import store as fde_store_mod
from v2.fde import trace as fde_trace_mod
from v2.fde import value_operate as fde_value_op_mod
from v2.fde import writer as fde_writer_mod

from .fde_routes_common import (
    FDE_WRITE_HTTP_STATUS,
    _WRITE_LOG_MODULE,
    _actor_context,
    _effective_email,
    run_logged_write,
)


def serve_engagement_create(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements` —— 新建 Draft 态 Engagement（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    eid_raw = str(data.get("engagement_id") or "")[:120]
    run_logged_write(
        handler,
        "fde.engagement.create",
        {"engagement_id": eid_raw},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=lambda _ctx: fde_writer_mod.create_engagement(
            Path(handler.app.data_dir),
            tenant_id=data.get("tenant_id", ""),
            engagement_id=data.get("engagement_id", ""),
            customer=data.get("customer", ""),
            title=data.get("title", ""),
            data_level=data.get("data_level", "L3"),
            nda_ref=data.get("nda_ref", ""),
            sow_ref=data.get("sow_ref", ""),
            client_dri=data.get("client_dri", ""),
            compliance_path=data.get("compliance_path", ""),
        ),
        after_fn=lambda res: {
            "engagement_id": res["engagement"]["engagement_id"],
            "data_level": res["engagement"]["data_level"],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_engagement_activate(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/activate` —— D-003 准入校验并激活（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.engagement.activate",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=lambda ctx: fde_writer_mod.activate_engagement(
            Path(handler.app.data_dir),
            engagement_id,
            nda_ref=data.get("nda_ref", ""),
            sow_ref=data.get("sow_ref", ""),
            client_dri=data.get("client_dri", ""),
            compliance_path=data.get("compliance_path", ""),
            actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
        ),
        after_fn=lambda res: {
            "engagement_id": engagement_id[:120],
            "stage": res["engagement"]["stage"],
        },
        response_fn=lambda res: res,
    )


def serve_ard_create(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/ards` —— 创建下一个版本 draft ARD（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.ard.create",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=lambda _ctx: fde_writer_mod.create_ard(
            Path(handler.app.data_dir),
            engagement_id,
            problem=data.get("problem", ""),
            scope=data.get("scope", ""),
            non_goals=data.get("non_goals") or [],
            acceptance=data.get("acceptance") or [],
            assumptions=data.get("assumptions") or [],
        ),
        after_fn=lambda ard: {
            "engagement_id": engagement_id[:120],
            "version": ard.version,
            "status": ard.status,
        },
        response_fn=lambda ard: {"ard": ard.as_dict()},
        ok_status=201,
    )


def serve_ard_lock(handler: Any, engagement_id: str, version_raw: str) -> None:
    """`POST /api/fde/engagements/{eid}/ards/{version}/lock` —— 锁定 ARD（v0.2）。"""
    def _do(_ctx: Any) -> Any:
        try:
            version: int | None = None if version_raw == "latest" else int(version_raw)
        except ValueError as exc:
            raise fde_writer_mod.FdeWriteError("invalid", "version 必须是整数或 latest") from exc
        return fde_writer_mod.lock_ard(Path(handler.app.data_dir), engagement_id, version=version)

    run_logged_write(
        handler,
        "fde.ard.lock",
        {"engagement_id": engagement_id[:120], "version": version_raw[:40]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=_do,
        after_fn=lambda ard: {
            "engagement_id": engagement_id[:120],
            "version": ard.version,
            "status": ard.status,
        },
        response_fn=lambda ard: {"ard": ard.as_dict()},
    )


def serve_evidence_create(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/evidence` —— 登记内部 Evidence（默认 internal，v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.evidence.create",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=lambda ctx: fde_writer_mod.record_evidence(
            Path(handler.app.data_dir),
            engagement_id,
            evidence_id=data.get("evidence_id", ""),
            ac_ids=data.get("ac_ids") or [],
            kind=data.get("kind", ""),
            ref=data.get("ref", ""),
            sha256=data.get("sha256", ""),
            visibility="internal",  # 强制默认 internal，需在管理页显式切 client + release publish
            actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
        ),
        after_fn=lambda ev: {"engagement_id": engagement_id[:120], "evidence_id": ev.evidence_id},
        response_fn=lambda ev: {"evidence": ev.as_dict()},
        ok_status=201,
    )


def serve_ac_prepare_rework(
    handler: Any,
    engagement_id: str,
    ac_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/ac/{ac_id}/prepare-rework`（D-040）：
    作废指定 AC 下所有尚未作废的关联证据，并返回附带客户驳回原文的重修派单提示语。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}

    def _do(ctx: Any) -> dict[str, Any]:
        from v2.fde import api as fde_api_mod
        from v2.portal import readiness as portal_readiness_mod

        data_dir = Path(handler.app.data_dir)
        actor = _effective_email(ctx, data.get("actor", ""), fallback="fde@local")
        try:
            detail = fde_api_mod.engagement_detail(data_dir, engagement_id)
        except (KeyError, ValueError, TypeError) as exc:
            raise fde_writer_mod.FdeWriteError("not_found", f"Engagement 不存在：{engagement_id}") from exc
        ac_rows = [row for row in (detail.get("acceptance") or []) if str(row.get("ac_id") or "") == ac_id]
        if not ac_rows:
            raise fde_writer_mod.FdeWriteError("not_found", f"AC 不存在于当前 ARD：{ac_id}")

        fb_map = portal_readiness_mod.client_ac_feedback(data_dir, engagement_id)
        fb = fb_map.get(ac_id) or {}
        client_comment = str(data.get("reason") or fb.get("comment") or "").strip()
        approver = str(fb.get("approver") or "客户签署人").strip()
        decided_at = str(fb.get("at") or "").strip()

        inv_reason = f"客户驳回重修（{ac_id}）" + (f"：{client_comment[:200]}" if client_comment else "")
        invalidated_ids: list[str] = []
        for ev in detail.get("evidence") or []:
            if not isinstance(ev, dict) or ev.get("invalidated_by"):
                continue
            ev_acs = [str(x) for x in (ev.get("ac_ids") or []) if x]
            if ac_id not in ev_acs:
                continue
            ev_id = str(ev.get("evidence_id") or "")
            if not ev_id:
                continue
            fde_writer_mod.invalidate_evidence(
                data_dir,
                engagement_id,
                ev_id,
                invalidated_by=actor,
                reason=inv_reason,
            )
            invalidated_ids.append(ev_id)

        ac_stmt = str(ac_rows[0].get("statement") or "").strip()
        parts_txt = [f"【客户门户驳回整改 · {ac_id}】"]
        if approver or decided_at:
            parts_txt.append(f"驳回人：{approver}" + (f"（{decided_at}）" if decided_at else ""))
        if client_comment:
            parts_txt.append(f"客户驳回原因：{client_comment}")
        if ac_stmt:
            parts_txt.append(f"验收标准：{ac_stmt}")
        parts_txt.append("请先补充先红后绿回归用例复现上述问题，再完成根治修复并通过全量测试与四眼独立复核。")
        return {
            "engagement_id": engagement_id,
            "ac_id": ac_id,
            "invalidated_evidence_ids": invalidated_ids,
            "client_comment": client_comment,
            "client_approver": approver,
            "client_decided_at": decided_at,
            "suggested_instruction": "\n".join(parts_txt),
        }

    run_logged_write(
        handler,
        "fde.ac.prepare_rework",
        {"engagement_id": engagement_id[:120], "ac_id": ac_id[:64]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=_do,
        after_fn=lambda res: {
            "engagement_id": engagement_id[:120],
            "ac_id": ac_id[:64],
            "invalidated_count": len(res.get("invalidated_evidence_ids") or []),
        },
        response_fn=lambda res: {"rework": res},
    )


def serve_evidence_invalidate(
    handler: Any,
    engagement_id: str,
    evidence_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/evidence/{evidence_id}/invalidate`（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.evidence.invalidate",
        {"engagement_id": engagement_id[:120], "evidence_id": evidence_id[:120]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=lambda ctx: fde_writer_mod.invalidate_evidence(
            Path(handler.app.data_dir),
            engagement_id,
            evidence_id,
            invalidated_by=_effective_email(ctx, data.get("invalidated_by", ""), fallback="fde@local"),
            reason=data.get("reason", "invalidated"),
        ),
        after_fn=lambda ev: {"engagement_id": engagement_id[:120], "evidence_id": ev.evidence_id},
        response_fn=lambda ev: {"evidence": ev.as_dict()},
    )


def serve_packet_upsert(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/packet` —— 组装 GoLivePacket（draft/ready，v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.packet.upsert",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=lambda _ctx: fde_writer_mod.upsert_packet(
            Path(handler.app.data_dir),
            engagement_id,
            evidence_ids=data.get("evidence_ids") or [],
            status=data.get("status", "ready"),
        ),
        after_fn=lambda pkt: {
            "engagement_id": engagement_id[:120],
            "status": pkt.status,
            "count": len(pkt.evidence_ids),
        },
        response_fn=lambda pkt: {"packet": pkt.as_dict()},
    )


def serve_task_promote(
    handler: Any,
    engagement_id: str,
    task_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/tasks/{task_id}/promote` —— 将已完成任务转为内部证据（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.task.promote",
        {"engagement_id": engagement_id[:120], "task_id": task_id[:120]},
        domain_errors=(fde_writer_mod.FdeWriteError,),
        fn=lambda _ctx: fde_trace_mod.promote_task_to_evidence(
            Path(handler.app.data_dir),
            engagement_id,
            task_id,
            ac_ids=data.get("ac_ids"),
            kind=data.get("kind", "task_delivery"),
            evidence_id=data.get("evidence_id", ""),
        ),
        after_fn=lambda ev: {
            "engagement_id": engagement_id[:120],
            "task_id": task_id[:120],
            "evidence_id": ev.evidence_id,
        },
        response_fn=lambda ev: {"evidence": ev.as_dict()},
        ok_status=201,
    )


def serve_manifest_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/manifest` —— 保存 SolutionManifest（D-014/D-015/D-038）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.manifest.save",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_manifest_mod.ManifestError,),
        fn=lambda ctx: fde_manifest_mod.save_solution_manifest(
            Path(handler.app.data_dir),
            engagement_id,
            version=data.get("version", ""),
            core_version=data.get("core_version", ""),
            customization_tier=data.get("customization_tier", ""),
            deliverable_kind=data.get("deliverable_kind", "agent_app"),
            extensions=data.get("extensions") or [],
            rollback_ref=data.get("rollback_ref", ""),
            runbook_ref=data.get("runbook_ref", ""),
            notes=data.get("notes", ""),
            updated_by=_effective_email(ctx, data.get("updated_by", ""), fallback="fde@local"),
        ),
        after_fn=lambda m: {
            "engagement_id": engagement_id[:120],
            "version": m["version"],
            "tier": m["customization_tier"],
            "upgrade_supported": m["upgrade_supported"],
        },
        response_fn=lambda m: {"solution_manifest": m},
    )


def serve_handover_bundle_export(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/handover-bundle` —— 导出离线交接归档 ZIP 包（v0.2-c / v0.7 加固）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    include_internal = bool(data.get("include_internal", False))
    action = "fde.handover.bundle.export"
    write_log = handler.app.get_write_log()
    if include_internal and not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": engagement_id[:120], "include_internal": True},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="internal_export_lead_required",
        )
        handler._send_coded_error(403, "forbidden", "导出含内部证据的交接包仅允许 fde_lead / tenant_admin 操作")
        return
    safe_eid = "".join(ch for ch in engagement_id if ch.isalnum() or ch in ("-", "_", "."))[:80] or "engagement"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = "-INTERNAL" if include_internal else ""
    out_zip = Path(handler.app.data_dir) / "fde" / "exports" / safe_eid / f"{safe_eid}-handover{suffix}-{stamp}.zip"
    run_logged_write(
        handler,
        action,
        {"engagement_id": engagement_id[:120], "include_internal": include_internal},
        domain_errors=(fde_bundle_mod.BundleError,),
        fn=lambda _ctx: fde_bundle_mod.export_handover_bundle(
            Path(handler.app.data_dir),
            engagement_id,
            out_zip,
            include_internal=include_internal,
        ),
        after_fn=lambda b: {
            "engagement_id": engagement_id[:120],
            "file_count": b["file_count"],
            "bundle_sha256": b["bundle_sha256"][:16],
        },
        response_fn=lambda b: {"bundle": b},
        io_error_message="导出失败",
    )


def serve_poc_contract_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/poc-contract` —— 创建/更新 POC Contract（D-043/D-044）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.poc_contract.save",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_poc_shadow_mod.PocShadowError,),
        fn=lambda ctx: fde_poc_shadow_mod.save_poc_contract(
            Path(handler.app.data_dir),
            engagement_id,
            goal=data.get("goal", ""),
            falsification_criteria=data.get("falsification_criteria") or [],
            client_dri=data.get("client_dri", ""),
            fde_lead=_effective_email(ctx, data.get("fde_lead", ""), fallback=ctx.email),
            start_date=data.get("start_date", ""),
            duration_days=data.get("duration_days", fde_poc_shadow_mod.DEFAULT_POC_MAX_DAYS),
            extension_approved_by=data.get("extension_approved_by", ""),
            extension_reason=data.get("extension_reason", ""),
        ),
        after_fn=lambda poc: {"engagement_id": engagement_id[:120], "duration_days": poc["duration_days"]},
        response_fn=lambda poc: {"poc_contract": poc},
    )


def serve_poc_contract_decide(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/poc-contract/decide` —— 联合落定 POC Go/No-Go。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.poc_contract.decide",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_poc_shadow_mod.PocShadowError,),
        fn=lambda ctx: fde_poc_shadow_mod.decide_poc_contract(
            Path(handler.app.data_dir),
            engagement_id,
            decision=data.get("decision", ""),
            client_dri_signoff=data.get("client_dri_signoff", ""),
            fde_lead_signoff=_effective_email(ctx, data.get("fde_lead_signoff", ""), fallback=ctx.email),
            decision_note=data.get("decision_note", ""),
        ),
        after_fn=lambda poc: {"engagement_id": engagement_id[:120], "decision": poc["decision"]},
        response_fn=lambda poc: {"poc_contract": poc},
    )


def serve_shadow_run_record(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/shadow-runs` —— 追加 ShadowRun 批次记录（D-006/D-046）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.shadow_run.record",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_poc_shadow_mod.PocShadowError,),
        fn=lambda ctx: fde_poc_shadow_mod.record_shadow_run(
            Path(handler.app.data_dir),
            engagement_id,
            run_id=data.get("run_id", ""),
            stage=data.get("stage", "shadow"),
            sample_count=data.get("sample_count", 0),
            divergence_count=data.get("divergence_count", 0),
            critical_errors=data.get("critical_errors", 0),
            rollback_tested=data.get("rollback_tested", False),
            stop_triggered=data.get("stop_triggered", False),
            verdict=data.get("verdict", ""),
            evidence_ref=data.get("evidence_ref", ""),
            operator=_effective_email(ctx, data.get("operator", "")),
            canary_pct=data.get("canary_pct"),
            high_risk_irreversible=data.get("high_risk_irreversible", False),
            stop_conditions=data.get("stop_conditions"),
        ),
        after_fn=lambda rec: {
            "engagement_id": engagement_id[:120],
            "run_id": rec["run_id"],
            "verdict": rec["verdict"],
        },
        response_fn=lambda rec: {"shadow_run": rec},
        ok_status=201,
    )


def serve_data_opportunity_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/data-opportunity` —— 保存 Data Opportunity Map（D-029）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.data_opportunity.save",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_data_opp_mod.DataOpportunityError,),
        fn=lambda ctx: fde_data_opp_mod.save_data_opportunity_map(
            Path(handler.app.data_dir),
            engagement_id,
            sources=data.get("sources", []),
            summary=data.get("summary", ""),
            assessed_by=_effective_email(ctx, data.get("assessed_by", "")),
        ),
        after_fn=lambda res: {
            "engagement_id": engagement_id[:120],
            "version": res["version"],
            "ready_for_ard": res["ready_for_ard"],
        },
        response_fn=lambda res: {"data_opportunity": res},
    )


def serve_scorecard_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/scorecard` —— 保存七维记分卡与 Adoption/Operate 配置（D-035/D-033/D-037）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.scorecard.save",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_value_op_mod.ValueOperateError,),
        fn=lambda ctx: fde_value_op_mod.save_scorecard(
            Path(handler.app.data_dir),
            engagement_id,
            dimensions=data.get("dimensions", {}),
            goodhart_guardrails=data.get("goodhart_guardrails", []),
            adoption_plan=data.get("adoption_plan", {}),
            operate_config=data.get("operate_config", {}),
            updated_by=_effective_email(ctx, data.get("updated_by", "")),
        ),
        after_fn=lambda sc: {
            "engagement_id": engagement_id[:120],
            "average_score": sc["average_score"],
            "operate_readiness": sc["operate_readiness"],
        },
        response_fn=lambda sc: {"scorecard": sc},
    )


def serve_post_launch_review_record(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/post-launch-review` —— 追加 30/60/90 天运营复盘（D-035/D-037）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.post_launch_review.record",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_value_op_mod.ValueOperateError,),
        fn=lambda ctx: fde_value_op_mod.record_post_launch_review(
            Path(handler.app.data_dir),
            engagement_id,
            review_id=data.get("review_id", ""),
            window=data.get("window", ""),
            actual_adoption_rate=data.get("actual_adoption_rate", 0.0),
            value_summary=data.get("value_summary", ""),
            regression_passed=data.get("regression_passed", False),
            drift_detected=data.get("drift_detected", False),
            incidents=data.get("incidents"),
            decision=data.get("decision", ""),
            reviewer=_effective_email(ctx, data.get("reviewer", "")),
        ),
        after_fn=lambda rec: {
            "engagement_id": engagement_id[:120],
            "review_id": rec["review_id"],
            "window": rec["window"],
            "decision": rec["decision"],
        },
        response_fn=lambda rec: {"review": rec},
        ok_status=201,
    )


def serve_change_quota_renegotiate(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/change-quota/renegotiate` —— 记录 D-004 范围重谈并刷新基线。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.change_quota.renegotiate"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": engagement_id[:120]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可签认变更基线重谈")
        return

    def _do(ctx: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        cfg = fde_quota_mod.record_quota_renegotiation(
            Path(handler.app.data_dir),
            engagement_id,
            baseline_points=data.get("baseline_points", 0),
            approved_by=_effective_email(ctx, data.get("approved_by", ""), fallback=ctx.email),
            note=data.get("note", ""),
            max_change_ratio=data.get("max_change_ratio", fde_quota_mod.DEFAULT_MAX_CHANGE_RATIO),
        )
        quota = fde_quota_mod.evaluate_change_quota(
            Path(handler.app.data_dir), engagement_id, ac_total=cfg["baseline_points"],
        )
        return cfg, quota

    run_logged_write(
        handler,
        action,
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_quota_mod.QuotaRealismError,),
        fn=_do,
        after_fn=lambda pair: {"engagement_id": engagement_id[:120], "baseline_points": pair[0]["baseline_points"]},
        response_fn=lambda pair: {"change_quota": pair[1]},
    )


def serve_l3_acceptance_record(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/l3-acceptance` —— 登记带 SoD 与证据哈希绑定的 L3 独立复核签认。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.l3_acceptance.record"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": engagement_id[:120]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可登记 L3 独立复核签认")
        return

    def _do(ctx: Any) -> dict[str, Any]:
        return fde_quota_mod.record_l3_acceptance(
            Path(handler.app.data_dir),
            engagement_id,
            review_track=str(data.get("review_track") or ""),
            replay_evidence_id=str(data.get("replay_evidence_id") or ""),
            replay_evidence_sha256=str(data.get("replay_evidence_sha256") or ""),
            replay_dataset_sha256=str(data.get("replay_dataset_sha256") or ""),
            submitted_by=str(data.get("submitted_by") or ""),
            reviewer=str(data.get("reviewer") or ""),
            reviewer_role=str(data.get("reviewer_role") or ""),
            approved_by=_effective_email(ctx, data.get("approved_by", ""), fallback=ctx.email),
            approved_by_role=ctx.role,
            note=str(data.get("note") or ""),
            sanitization_verified=bool(data.get("sanitization_verified", False)),
        )

    run_logged_write(
        handler,
        action,
        {"engagement_id": engagement_id[:120], "review_track": str(data.get("review_track") or "")[:32]},
        domain_errors=(fde_quota_mod.QuotaRealismError,),
        fn=_do,
        after_fn=lambda rec: {
            "engagement_id": engagement_id[:120],
            "review_track": rec["review_track"],
            "dba_reviewed": rec["dba_reviewed"],
            "replay_evidence_id": rec["replay_evidence_id"],
        },
        response_fn=lambda rec: {"l3_acceptance": rec},
        ok_status=201,
    )


def serve_eval_runs_list(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/eval-runs` —— 列出某项目的版本化 EvalRun 与回归态势（只读）。"""
    summary = fde_eval_evidence_mod.summarize_eval_runs(Path(handler.app.data_dir), engagement_id)
    handler._send_json(200, {"engagement_id": engagement_id, "eval_summary": summary})


def serve_eval_run_execute(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/eval-runs` —— 执行版本化确定性 EvalRun（工作区严格囚禁在项目目录内）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    data_dir = Path(handler.app.data_dir)
    try:
        eng_dir = fde_store_mod.engagement_dir(data_dir, engagement_id).resolve()
    except ValueError as exc:
        handler._send_coded_error(400, "invalid", str(exc))
        return
    # 安全边界：HTTP 入口绝不接受任意宿主机绝对路径，仅允许项目目录本身或其安全相对子目录
    raw_subdir = str(data.get("workspace_subdir") or "").strip()
    if raw_subdir:
        if ":" in raw_subdir or raw_subdir.startswith(("/", "\\")) or ".." in raw_subdir.replace("\\", "/").split("/"):
            handler._send_coded_error(400, "invalid_workspace", "workspace_subdir 必须是项目目录内的安全相对路径")
            return
        workspace = (eng_dir / raw_subdir).resolve()
        if not workspace.is_relative_to(eng_dir):
            handler._send_coded_error(400, "invalid_workspace", "workspace_subdir 路径越界")
            return
    else:
        workspace = eng_dir

    run_logged_write(
        handler,
        "fde.eval_run.execute",
        {"engagement_id": engagement_id[:120], "run_id": str(data.get("run_id") or "")[:64]},
        domain_errors=(fde_eval_evidence_mod.EvalEvidenceError,),
        fn=lambda ctx: fde_eval_evidence_mod.execute_eval_run(
            data_dir,
            engagement_id,
            run_id=data.get("run_id", ""),
            suite_name=data.get("suite_name", ""),
            suite_version=data.get("suite_version", "1.0.0"),
            workspace=workspace,
            cases=data.get("cases") or [],
            baseline_run_id=data.get("baseline_run_id", ""),
            target_agent_id=data.get("target_agent_id", ""),
            ac_ids=data.get("ac_ids") or [],
            actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            auto_record_evidence=bool(data.get("auto_record_evidence", False)),
        ),
        after_fn=lambda res: {
            "engagement_id": engagement_id[:120],
            "run_id": res["eval_run"]["run_id"],
            "verdict": res["eval_run"]["verdict"],
            "pass_rate": res["eval_run"]["pass_rate"],
            "artifact_sha256": res["eval_run"]["artifact_sha256"][:16],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_eval_run_promote_agent(
    handler: Any,
    engagement_id: str,
    run_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/eval-runs/{run_id}/promote-agent` —— 凭验真 EvalRun 晋级员工至 verified。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.eval_run.promote_agent"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": engagement_id[:120], "run_id": run_id[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可凭 EvalRun 晋级 AI 员工")
        return
    run_logged_write(
        handler,
        action,
        {"engagement_id": engagement_id[:120], "run_id": run_id[:64], "agent_id": str(data.get("agent_id") or "")[:64]},
        domain_errors=(fde_eval_evidence_mod.EvalEvidenceError,),
        fn=lambda ctx: fde_eval_evidence_mod.promote_agent_with_eval_run(
            Path(handler.app.data_dir),
            engagement_id,
            run_id,
            agent_id=data.get("agent_id", ""),
            actor=ctx.email,
            reviewed_by=data.get("reviewed_by", ""),
            reason=data.get("reason", ""),
        ),
        after_fn=lambda res: {
            "engagement_id": engagement_id[:120],
            "run_id": run_id[:64],
            "agent_id": res["agent"]["agent_id"],
            "status": res["agent"]["status"],
        },
        response_fn=lambda res: res,
    )


def serve_eval_run_record_evidence(
    handler: Any,
    engagement_id: str,
    run_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/eval-runs/{run_id}/record-evidence` —— 凭已验真全通 EvalRun 补登记内部 AC 证据。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.eval_run.record_evidence",
        {"engagement_id": engagement_id[:120], "run_id": run_id[:64]},
        domain_errors=(fde_eval_evidence_mod.EvalEvidenceError,),
        fn=lambda ctx: fde_eval_evidence_mod.record_evidence_from_eval_run(
            Path(handler.app.data_dir),
            engagement_id,
            run_id,
            ac_ids=data.get("ac_ids") if "ac_ids" in data else [],
            actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
        ),
        after_fn=lambda ev: {
            "engagement_id": engagement_id[:120],
            "run_id": run_id[:64],
            "evidence_id": ev["evidence_id"],
        },
        response_fn=lambda ev: {"evidence": ev},
        ok_status=201,
    )


def handle_delivery_write(handler: Any, parts: list[str], body: Mapping[str, Any]) -> bool:
    """分派 Engagement 交付域 POST 写路由（v1.2.0 从 fde_routes.py 下沉瘦身）。"""
    import urllib.parse

    if len(parts) < 4 or parts[:2] != ["fde", "engagements"]:
        return False
    eid = urllib.parse.unquote(parts[2])
    if len(parts) == 4:
        action_map = {
            "activate": serve_engagement_activate,
            "ards": serve_ard_create,
            "evidence": serve_evidence_create,
            "packet": serve_packet_upsert,
            "manifest": serve_manifest_save,
            "handover-bundle": serve_handover_bundle_export,
            "poc-contract": serve_poc_contract_save,
            "shadow-runs": serve_shadow_run_record,
            "data-opportunity": serve_data_opportunity_save,
            "scorecard": serve_scorecard_save,
            "post-launch-review": serve_post_launch_review_record,
            "eval-runs": serve_eval_run_execute,
            "l3-acceptance": serve_l3_acceptance_record,
        }
        fn = action_map.get(parts[3])
        if fn is not None:
            fn(handler, eid, body)
            return True
        return False
    if len(parts) == 5:
        if parts[3:] == ["poc-contract", "decide"]:
            serve_poc_contract_decide(handler, eid, body)
            return True
        if parts[3:] == ["change-quota", "renegotiate"]:
            serve_change_quota_renegotiate(handler, eid, body)
            return True
        return False
    if len(parts) == 6:
        sub_id = urllib.parse.unquote(parts[4])
        if parts[3] == "ards" and parts[5] == "lock":
            serve_ard_lock(handler, eid, sub_id)
            return True
        if parts[3] == "evidence" and parts[5] == "invalidate":
            serve_evidence_invalidate(handler, eid, sub_id, body)
            return True
        if parts[3] == "ac" and parts[5] == "prepare-rework":
            serve_ac_prepare_rework(handler, eid, sub_id, body)
            return True
        if parts[3] == "tasks" and parts[5] == "promote":
            serve_task_promote(handler, eid, sub_id, body)
            return True
        if parts[3] == "eval-runs" and parts[5] == "promote-agent":
            serve_eval_run_promote_agent(handler, eid, sub_id, body)
            return True
    return False
