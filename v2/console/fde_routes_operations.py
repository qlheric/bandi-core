"""FDE 经营驾驶舱、Operate 自动回归巡检与模板生命周期处理器（v0.9 拆分模块）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
import urllib.parse

from v2.fde import operate_patrol as fde_patrol_mod
from v2.fde import portfolio as fde_portfolio_mod
from v2.fde import preflight as fde_preflight_mod
from v2.fde import template_lifecycle as fde_tpl_life_mod

from .fde_routes_common import (
    _WRITE_LOG_MODULE,
    _actor_context,
    _effective_email,
    run_logged_write,
)


def handle_operations_get(
    handler: Any,
    parts: list[str],
    query: Mapping[str, list[str]] | None = None,
) -> bool:
    """分派 v0.9/v1.0 只读 GET 路由（`portfolio`、单项目 `patrol`、`system/preflight`）。"""
    if parts == ["fde", "portfolio"]:
        serve_portfolio_summary(handler)
        return True
    if parts == ["fde", "system", "preflight"]:
        serve_system_preflight(handler, query or {})
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "patrol":
        serve_patrol_summary(handler, urllib.parse.unquote(parts[2]))
        return True
    return False


def handle_operations_write(handler: Any, parts: list[str], body: Mapping[str, Any]) -> bool:
    """分派 v0.9 POST 写路由（批量巡检、单项目巡检配置/运行、模板生命周期演进）。"""
    if parts == ["fde", "portfolio", "patrol"]:
        serve_portfolio_patrol(handler, body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["patrol", "config"]
    ):
        serve_patrol_config_save(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["patrol", "run"]
    ):
        serve_patrol_run(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if parts == ["fde", "catalog-lifecycle", "reuse"]:
        serve_catalog_reuse_record(handler, body)
        return True
    if parts == ["fde", "catalog-lifecycle", "feedback"]:
        serve_catalog_feedback_record(handler, body)
        return True
    if parts == ["fde", "catalog-lifecycle", "promote"]:
        serve_catalog_promote(handler, body)
        return True
    return False


def serve_portfolio_summary(handler: Any) -> None:
    """`GET /api/fde/portfolio` —— 跨授权项目经营驾驶舱（只读，严格按 engagement_scopes 隔离）。"""
    actor_ctx = _actor_context(handler)
    scopes = list(actor_ctx.engagement_scopes) if actor_ctx.engagement_scopes else None
    try:
        summary = fde_portfolio_mod.build_portfolio_summary(
            Path(handler.app.data_dir),
            allowed_engagements=scopes,
        )
    except OSError:
        handler._send_coded_error(500, "fde_read_error", "读取多项目经营态势失败")
        return
    handler._send_json(200, {"portfolio": summary})


def serve_system_preflight(handler: Any, query: Mapping[str, list[str]]) -> None:
    """`GET /api/fde/system/preflight` —— 一键交付与私有化预检（仅 fde_lead/tenant_admin）。"""
    actor_ctx = _actor_context(handler)
    if not actor_ctx.can_emergency_lead:
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可运行系统交付预检")
        return
    eid = ((query.get("engagement_id") or [""])[0] or "").strip()
    if eid and not actor_ctx.allows_engagement(eid):
        handler._send_coded_error(
            403,
            "engagement_scope_forbidden",
            f"当前操作员无权预检该 Engagement：{eid}",
        )
        return
    strict_raw = ((query.get("strict") or [""])[0] or "").strip().lower()
    strict_mode = strict_raw in ("1", "true", "yes", "on")
    scopes = list(actor_ctx.engagement_scopes) if actor_ctx.engagement_scopes else None
    repo_root = Path(getattr(handler.app, "repo_root", Path(__file__).resolve().parents[2]))
    report = fde_preflight_mod.run_preflight(
        repo_root,
        Path(handler.app.data_dir),
        engagement_id=eid,
        strict_privatization=strict_mode,
        allowed_engagements=scopes,
    )
    handler._send_json(200, {"preflight": report})


def serve_portfolio_patrol(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/portfolio/patrol` —— 对授权范围内已启用项目批量执行回归巡检（仅 lead/admin）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.portfolio.patrol"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"scope": "portfolio"},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可触发全组合批量回归巡检")
        return
    notify_raw = data.get("notify")
    notify_opt = bool(notify_raw) if isinstance(notify_raw, bool) else None
    scopes = list(actor_ctx.engagement_scopes) if actor_ctx.engagement_scopes else None
    run_logged_write(
        handler,
        action,
        {"scope": "portfolio", "scoped": bool(scopes)},
        domain_errors=(fde_patrol_mod.OperatePatrolError,),
        fn=lambda ctx: fde_patrol_mod.run_portfolio_patrol(
            Path(handler.app.data_dir),
            allowed_engagements=scopes,
            actor=_effective_email(ctx, data.get("actor", ""), fallback="patrol@local"),
            notify=notify_opt,
        ),
        after_fn=lambda res: {
            "executed": res["executed_count"],
            "alerts": res["alert_count"],
            "errors": res["error_count"],
        },
        response_fn=lambda res: {"portfolio_patrol": res},
    )


def serve_patrol_summary(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/patrol` —— 查看单项目回归巡检态势（只读）。"""
    summary = fde_patrol_mod.summarize_patrol(Path(handler.app.data_dir), engagement_id)
    handler._send_json(200, {"engagement_id": engagement_id, "patrol_summary": summary})


def serve_patrol_config_save(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/patrol/config` —— 保存自动回归巡检配置（工作区囚禁在项目目录内）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.patrol.config",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_patrol_mod.OperatePatrolError,),
        fn=lambda ctx: fde_patrol_mod.save_patrol_config(
            Path(handler.app.data_dir),
            engagement_id,
            suite_name=data.get("suite_name", ""),
            cases=data.get("cases") or [],
            workspace_subdir=data.get("workspace_subdir", ""),
            schedule=data.get("schedule", "daily"),
            min_pass_rate=data.get("min_pass_rate", 1.0),
            enabled=bool(data.get("enabled", True)),
            notify_on_alert=bool(data.get("notify_on_alert", True)),
            owner=data.get("owner", "") or _effective_email(ctx, "", fallback="fde@local"),
            updated_by=_effective_email(ctx, data.get("updated_by", ""), fallback="fde@local"),
        ),
        after_fn=lambda cfg: {
            "engagement_id": engagement_id[:120],
            "suite_name": cfg["suite_name"],
            "schedule": cfg["schedule"],
            "enabled": cfg["enabled"],
        },
        response_fn=lambda cfg: {"patrol_config": cfg},
    )


def serve_patrol_run(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/patrol/run` —— 执行单项目确定性回归巡检。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    notify_raw = data.get("notify")
    notify_opt = bool(notify_raw) if isinstance(notify_raw, bool) else None
    run_logged_write(
        handler,
        "fde.patrol.run",
        {"engagement_id": engagement_id[:120]},
        domain_errors=(fde_patrol_mod.OperatePatrolError,),
        fn=lambda ctx: fde_patrol_mod.run_engagement_patrol(
            Path(handler.app.data_dir),
            engagement_id,
            patrol_id=data.get("patrol_id", ""),
            actor=_effective_email(ctx, data.get("actor", ""), fallback="patrol@local"),
            notify=notify_opt,
        ),
        after_fn=lambda res: {
            "engagement_id": engagement_id[:120],
            "patrol_id": res["patrol_run"]["patrol_id"],
            "status": res["patrol_run"]["status"],
            "pass_rate": res["patrol_run"]["pass_rate"],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_catalog_reuse_record(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/catalog-lifecycle/reuse` —— 为模板派生新不可变版本并登记脱敏复用证据（不改 level）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    target_eid = str(data.get("engagement_id") or "").strip()
    if target_eid and not actor_ctx.allows_engagement(target_eid):
        handler._send_coded_error(
            403,
            "engagement_scope_forbidden",
            f"当前操作员无权为 Engagement {target_eid} 登记模板复用证据",
        )
        return
    run_logged_write(
        handler,
        "fde.catalog_lifecycle.reuse",
        {"template_id": str(data.get("template_id") or "")[:120], "new_version": str(data.get("new_version") or "")[:40]},
        domain_errors=(fde_tpl_life_mod.TemplateLifecycleError,),
        fn=lambda ctx: fde_tpl_life_mod.record_reuse_evidence(
            Path(handler.app.data_dir),
            template_id=data.get("template_id", ""),
            base_version=data.get("base_version", ""),
            new_version=data.get("new_version", ""),
            engagement_id=target_eid,
            customer_ref=data.get("customer_ref", ""),
            success=data.get("success", True),
            evidence_ref=data.get("evidence_ref", ""),
            verified_by=_effective_email(ctx, data.get("verified_by", ""), fallback="fde@local"),
            notes=data.get("notes", ""),
        ),
        after_fn=lambda res: {
            "template_id": res["saved"]["template_id"],
            "version": res["saved"]["version"],
            "level": res["template"]["level"],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_catalog_feedback_record(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/catalog-lifecycle/feedback` —— 为模板派生新不可变版本并追加产品回流引用（不改 level）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.catalog_lifecycle.feedback",
        {"template_id": str(data.get("template_id") or "")[:120], "new_version": str(data.get("new_version") or "")[:40]},
        domain_errors=(fde_tpl_life_mod.TemplateLifecycleError,),
        fn=lambda _ctx: fde_tpl_life_mod.record_product_feedback(
            Path(handler.app.data_dir),
            template_id=data.get("template_id", ""),
            base_version=data.get("base_version", ""),
            new_version=data.get("new_version", ""),
            knowledge_refs=data.get("knowledge_refs") or [],
            component_refs=data.get("component_refs") or [],
            lesson_refs=data.get("lesson_refs") or [],
        ),
        after_fn=lambda res: {
            "template_id": res["saved"]["template_id"],
            "version": res["saved"]["version"],
            "feedback_ref_count": res["report"]["feedback_ref_count"],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_catalog_promote(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/catalog-lifecycle/promote` —— 仅 lead/admin 可执行的人审单步模板升格（强禁自审）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.catalog_lifecycle.promote"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"template_id": str(data.get("template_id") or "")[:120]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可审批升格模板等级")
        return
    run_logged_write(
        handler,
        action,
        {"template_id": str(data.get("template_id") or "")[:120], "target_level": str(data.get("target_level") or "")[:40]},
        domain_errors=(fde_tpl_life_mod.TemplateLifecycleError,),
        fn=lambda ctx: fde_tpl_life_mod.promote_template_level(
            Path(handler.app.data_dir),
            template_id=data.get("template_id", ""),
            base_version=data.get("base_version", ""),
            new_version=data.get("new_version", ""),
            target_level=data.get("target_level", ""),
            actor=ctx.email,
            reviewed_by=data.get("reviewed_by", ""),
            reason=data.get("reason", ""),
        ),
        after_fn=lambda res: {
            "template_id": res["saved"]["template_id"],
            "version": res["saved"]["version"],
            "level": res["template"]["level"],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )
