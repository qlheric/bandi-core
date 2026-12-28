"""FDE 经营驾驶舱、Operate 自动回归巡检与模板生命周期处理器（v0.9 拆分模块）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping
import urllib.parse

from v2.fde import external_receipts as fde_ext_receipts_mod
from v2.fde import handover_report as fde_handover_report_mod
from v2.fde import index_cache as fde_index_cache_mod
from v2.fde import operate_patrol as fde_patrol_mod
from v2.fde import portfolio as fde_portfolio_mod
from v2.fde import preflight as fde_preflight_mod
from v2.fde import template_lifecycle as fde_tpl_life_mod
from v2.fde import vendor_governance as fde_vendor_gov_mod

from . import fde_routes_v20 as fde_v20_routes
from . import fde_routes_v25 as fde_v25_routes
from .fde_routes_common import (
    _WRITE_LOG_MODULE,
    _actor_context,
    _check_engagement_scope,
    _effective_email,
    run_logged_write,
)


def serve_bootstrap(handler: Any, query: Mapping[str, list[str]] | None = None) -> None:
    """`GET /api/fde/bootstrap` —— 单次往返首屏初始化（与 FastAPI 原生路由同构）。"""
    from v2.fde.routes.engagements import collect_bootstrap_payload

    actor_ctx = _actor_context(handler)
    vals = (query or {}).get("engagement_id") or []
    selected_eid = (vals[0] if vals else "").strip()
    if selected_eid and not _check_engagement_scope(handler, selected_eid):
        return
    try:
        payload = collect_bootstrap_payload(
            Path(handler.app.data_dir),
            actor_ctx,
            selected_eid=selected_eid,
        )
    except (OSError, ValueError):
        handler._send_coded_error(500, "fde_read_error", "读取首屏初始化数据失败")
        return
    handler._send_json(200, payload)


def serve_engagement_authority(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{id}/authority` —— 轻量项目权威治理快照（与 FastAPI 同构）。"""
    from v2.fde.routes.engagements import collect_engagement_authority

    try:
        payload = collect_engagement_authority(Path(handler.app.data_dir), engagement_id)
    except KeyError:
        handler._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
        return
    except ValueError as exc:
        handler._send_coded_error(400, "invalid", str(exc))
        return
    except OSError:
        handler._send_coded_error(500, "fde_read_error", "读取项目权威状态失败")
        return
    handler._send_json(200, {"authority": payload})


def serve_portfolio_copilot_ask(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/portfolio/copilot/ask` —— 跨项目只读组合级 FDE 副驾诊断（R3 零直写）。"""
    from v2.fde import copilot_engine as fde_copilot_mod

    actor_ctx = _actor_context(handler)
    question = str(body.get("question") or "").strip() if isinstance(body, Mapping) else ""
    use_local_llm = bool(body.get("use_local_llm", False)) if isinstance(body, Mapping) else False
    scopes = list(actor_ctx.engagement_scopes) if actor_ctx.engagement_scopes else None
    try:
        res = fde_copilot_mod.ask_portfolio_copilot(
            Path(handler.app.data_dir),
            question,
            allowed_engagements=scopes,
            actor=_effective_email(handler),
            use_local_llm=use_local_llm,
        )
    except fde_copilot_mod.CopilotError as exc:
        status = 404 if exc.code == "not_found" else 400
        handler._send_coded_error(status, exc.code, str(exc))
        return
    handler._send_json(200, {"copilot": res})


def _parse_optional_bool(raw: Any) -> bool | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return None


def _is_safe_segment(eid: str) -> bool:
    text = str(eid or "").strip()
    return bool(text) and len(text) <= 128 and not any(bad in text for bad in ("/", "\\", "..", ":"))


def handle_operations_get(
    handler: Any,
    parts: list[str],
    query: Mapping[str, list[str]] | None = None,
) -> bool:
    """分派 v0.9/v1.0/v4.0 只读 GET 路由（`bootstrap`、`authority`、`portfolio`、单项目 `patrol`、`system/preflight`）。"""
    if parts == ["fde", "bootstrap"]:
        serve_bootstrap(handler, query or {})
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "authority":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_engagement_authority(handler, eid)
        return True
    if parts == ["fde", "portfolio"]:
        serve_portfolio_summary(handler)
        return True
    if parts == ["fde", "system", "preflight"]:
        serve_system_preflight(handler, query or {})
        return True
    if parts == ["fde", "system", "index"]:
        serve_system_index_status(handler)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "patrol":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        serve_patrol_summary(handler, eid)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "handover-report":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_handover_report(handler, eid, query or {})
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "vendor-governance":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_vendor_governance_get(handler, eid)
        return True
    if fde_v20_routes.handle_v20_get(handler, parts, query):
        return True
    if fde_v25_routes.handle_v25_get(handler, parts, query):
        return True
    return False


def handle_operations_write(handler: Any, parts: list[str], body: Mapping[str, Any]) -> bool:
    """分派 v0.9/v1.0/v4.0 POST 路由（组合副驾、批量巡检、单项目巡检配置/运行、模板生命周期演进与两阶段复核）。"""
    if parts == ["fde", "portfolio", "copilot", "ask"]:
        serve_portfolio_copilot_ask(handler, body)
        return True
    if parts == ["fde", "portfolio", "patrol"]:
        serve_portfolio_patrol(handler, body)
        return True
    if parts == ["fde", "system", "index", "rebuild"]:
        serve_system_index_rebuild(handler)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "field-discovery":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_field_discovery(handler, eid, body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["patrol", "config"]
    ):
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        serve_patrol_config_save(handler, eid, body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["patrol", "run"]
    ):
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        serve_patrol_run(handler, eid, body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "eval-runs"
        and parts[5] == "record-evidence"
    ):
        eid = urllib.parse.unquote(parts[2])
        rid = urllib.parse.unquote(parts[4])
        if not _is_safe_segment(eid) or not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "engagement_id 或 run_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        from .fde_routes_delivery import serve_eval_run_record_evidence
        serve_eval_run_record_evidence(handler, eid, rid, body)
        return True
    if parts == ["fde", "catalog-lifecycle", "reuse"]:
        serve_catalog_reuse_record(handler, body)
        return True
    if parts == ["fde", "catalog-lifecycle", "feedback"]:
        serve_catalog_feedback_record(handler, body)
        return True
    if parts == ["fde", "catalog-lifecycle", "review"]:
        serve_catalog_review_record(handler, body)
        return True
    if parts == ["fde", "catalog-lifecycle", "promote"]:
        serve_catalog_promote(handler, body)
        return True
    # v1.8.0：双视角配置、冻结基准登记、外部只读回执导入、供应商提交/绑定/裁决（全部强制 engagement 前缀 + scope）
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "operating-profile":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_operating_profile_save(handler, eid, body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "vendor-benchmarks":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_vendor_benchmark_register(handler, eid, body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "external-receipts":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_external_receipt_import(handler, eid, body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "vendor-submissions":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_vendor_submission_create(handler, eid, body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "vendor-submissions"
        and parts[5] == "bind-receipt"
    ):
        eid = urllib.parse.unquote(parts[2])
        sid = urllib.parse.unquote(parts[4])
        if not _is_safe_segment(eid) or not _is_safe_segment(sid):
            handler._send_coded_error(400, "invalid", "engagement_id 或 submission_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_vendor_submission_bind(handler, eid, sid, body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "vendor-submissions"
        and parts[5] == "adjudicate"
    ):
        eid = urllib.parse.unquote(parts[2])
        sid = urllib.parse.unquote(parts[4])
        if not _is_safe_segment(eid) or not _is_safe_segment(sid):
            handler._send_coded_error(400, "invalid", "engagement_id 或 submission_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        serve_vendor_submission_adjudicate(handler, eid, sid, body)
        return True
    if fde_v20_routes.handle_v20_write(handler, parts, body):
        return True
    if fde_v25_routes.handle_v25_write(handler, parts, body):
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
    probe_raw = ((query.get("probe_local") or [""])[0] or "").strip().lower()
    probe_local = probe_raw in ("1", "true", "yes", "on")
    scopes = list(actor_ctx.engagement_scopes) if actor_ctx.engagement_scopes else None
    repo_root = Path(getattr(handler.app, "repo_root", Path(__file__).resolve().parents[2]))
    report = fde_preflight_mod.run_preflight(
        repo_root,
        Path(handler.app.data_dir),
        engagement_id=eid,
        strict_privatization=strict_mode,
        allowed_engagements=scopes,
        probe_local_llm=probe_local,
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
    notify_opt = _parse_optional_bool(data.get("notify"))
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
    """`GET /api/fde/engagements/{eid}/patrol` —— 查看单项目回归巡检态势（只读，纵深复核 scope）。"""
    if not _check_engagement_scope(handler, engagement_id):
        return
    summary = fde_patrol_mod.summarize_patrol(Path(handler.app.data_dir), engagement_id)
    handler._send_json(200, {"engagement_id": engagement_id, "patrol_summary": summary})


def serve_patrol_config_save(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/patrol/config` —— 保存自动回归巡检配置（纵深复核 scope）。"""
    if not _check_engagement_scope(handler, engagement_id):
        return
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    enabled_opt = _parse_optional_bool(data.get("enabled"))
    notify_opt = _parse_optional_bool(data.get("notify_on_alert"))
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
            enabled=True if enabled_opt is None else enabled_opt,
            notify_on_alert=True if notify_opt is None else notify_opt,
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
    """`POST /api/fde/engagements/{eid}/patrol/run` —— 执行单项目确定性回归巡检（纵深复核 scope）。"""
    if not _check_engagement_scope(handler, engagement_id):
        return
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    notify_opt = _parse_optional_bool(data.get("notify"))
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
    if not target_eid:
        handler._send_coded_error(400, "invalid", "engagement_id 不能为空")
        return
    if not actor_ctx.allows_engagement(target_eid):
        handler._send_coded_error(
            403,
            "engagement_scope_forbidden",
            f"当前操作员无权为 Engagement {target_eid} 登记模板复用证据",
        )
        return
    run_logged_write(
        handler,
        "fde.catalog_lifecycle.reuse",
        {
            "template_id": str(data.get("template_id") or "")[:120],
            "new_version": str(data.get("new_version") or "")[:40],
            "engagement_id": target_eid[:120],
        },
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
    actor_ctx = _actor_context(handler, require_write=True)
    target_eid = str(data.get("engagement_id") or "").strip()
    if target_eid and not actor_ctx.allows_engagement(target_eid):
        handler._send_coded_error(
            403,
            "engagement_scope_forbidden",
            f"当前操作员无权关联 Engagement {target_eid} 登记模板回流",
        )
        return
    target_meta: dict[str, Any] = {
        "template_id": str(data.get("template_id") or "")[:120],
        "new_version": str(data.get("new_version") or "")[:40],
    }
    if target_eid:
        target_meta["engagement_id"] = target_eid[:120]
    run_logged_write(
        handler,
        "fde.catalog_lifecycle.feedback",
        target_meta,
        domain_errors=(fde_tpl_life_mod.TemplateLifecycleError,),
        fn=lambda _ctx: fde_tpl_life_mod.record_product_feedback(
            Path(handler.app.data_dir),
            template_id=data.get("template_id", ""),
            base_version=data.get("base_version", ""),
            new_version=data.get("new_version", ""),
            knowledge_refs=data.get("knowledge_refs") if "knowledge_refs" in data else [],
            component_refs=data.get("component_refs") if "component_refs" in data else [],
            lesson_refs=data.get("lesson_refs") if "lesson_refs" in data else [],
        ),
        after_fn=lambda res: {
            "template_id": res["saved"]["template_id"],
            "version": res["saved"]["version"],
            "feedback_ref_count": res["report"]["feedback_ref_count"],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )



def serve_catalog_review_record(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/catalog-lifecycle/review` —— 独立复核人凭自身已鉴权身份签认模板升格凭证（D-049 两阶段）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.catalog_lifecycle.review"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"template_id": str(data.get("template_id") or "")[:120]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可签认模板升格独立复核凭证")
        return
    run_logged_write(
        handler,
        action,
        {
            "template_id": str(data.get("template_id") or "")[:120],
            "base_version": str(data.get("base_version") or "")[:40],
            "target_level": str(data.get("target_level") or "")[:40],
        },
        domain_errors=(fde_tpl_life_mod.TemplateLifecycleError,),
        fn=lambda ctx: fde_tpl_life_mod.record_promotion_review(
            Path(handler.app.data_dir),
            template_id=data.get("template_id", ""),
            base_version=data.get("base_version", ""),
            target_level=data.get("target_level", ""),
            reviewer=_effective_email(ctx, data.get("reviewer", ""), fallback=ctx.email),
            decision=data.get("decision", "approved"),
            note=data.get("note", ""),
        ),
        after_fn=lambda res: {
            "template_id": res["template_id"],
            "base_version": res["base_version"],
            "target_level": res["target_level"],
            "decision": res["decision"],
        },
        response_fn=lambda res: {"review": res},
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
    require_verified = bool(_parse_optional_bool(data.get("require_verified_review")))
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
            require_verified_review=require_verified,
        ),
        after_fn=lambda res: {
            "template_id": res["saved"]["template_id"],
            "version": res["saved"]["version"],
            "level": res["template"]["level"],
        },
        response_fn=lambda res: res,
        ok_status=201,
    )


def serve_system_index_status(handler: Any) -> None:
    """`GET /api/fde/system/index` —— 只读查看 D-031 可丢弃 SQLite 索引状态（零写盘）。"""
    data_dir = Path(handler.app.data_dir)
    status = fde_index_cache_mod.index_status(data_dir)
    parity = fde_index_cache_mod.verify_index_parity(data_dir)
    handler._send_json(200, {"index_status": status, "parity": parity})


def serve_handover_report(handler: Any, engagement_id: str, query: Mapping[str, list[str]]) -> None:
    """`GET /api/fde/engagements/{eid}/handover-report` —— 只读生成脱敏单文件离线 HTML 交付验收报告。"""
    fmt = ((query.get("format") or [""])[0] or "").strip().lower()
    try:
        rendered = fde_handover_report_mod.render_handover_report_html(
            Path(handler.app.data_dir), engagement_id,
        )
    except fde_handover_report_mod.HandoverReportError as exc:
        status = 404 if exc.code == "not_found" else (409 if "corrupt" in exc.code else 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    if fmt == "html":
        handler._send(200, rendered["html"].encode("utf-8"), "text/html; charset=utf-8")
        return
    handler._send_json(200, {"handover_report": rendered})


def serve_system_index_rebuild(handler: Any) -> None:
    """`POST /api/fde/system/index/rebuild` —— 从文件真源原子重建 D-031 可丢弃只读索引。"""
    actor_ctx = _actor_context(handler)
    if actor_ctx.role not in ("fde", "fde_lead", "tenant_admin"):
        handler._send_coded_error(403, "forbidden", "当前角色无权触发索引重建")
        return
    run_logged_write(
        handler,
        "fde.system.index_rebuild",
        {"target": "fde_index"},
        domain_errors=(fde_index_cache_mod.IndexCacheError,),
        fn=lambda _ctx: fde_index_cache_mod.rebuild_index(Path(handler.app.data_dir)),
        after_fn=lambda res: {
            "engagement_count": res["engagement_count"],
            "source_fingerprint": res["source_fingerprint"][:16],
        },
        response_fn=lambda res: {
            "index_rebuild": {
                "schema_version": res["schema_version"],
                "source_fingerprint": res["source_fingerprint"],
                "engagement_count": res["engagement_count"],
                "rebuilt_at": res["rebuilt_at"],
                "disposable": True,
            }
        },
        ok_status=200,
    )


# ================================================================ v1.8.0 双视角与供应商治理路由


def serve_vendor_governance_get(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/vendor-governance` —— 只读返回双视角配置、外部回执摘要与供应商治理视图。"""
    data_dir = Path(handler.app.data_dir)
    if not (data_dir / "fde" / "engagements" / engagement_id / "engagement.json").is_file():
        handler._send_coded_error(404, "not_found", f"Engagement 不存在：{engagement_id}")
        return
    vg = fde_vendor_gov_mod.summarize_vendor_governance(data_dir, engagement_id)
    er = fde_ext_receipts_mod.summarize_external_receipts(data_dir, engagement_id)
    handler._send_json(
        200,
        {
            "operating_profile": vg["operating_profile"],
            "vendor_governance": vg,
            "external_receipts_summary": er,
        },
    )


def serve_operating_profile_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/operating-profile` —— 仅 lead/admin 可配置双视角与 vendor_gate_required。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    if not actor_ctx.can_emergency_lead:
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可变更双视角配置与门禁开关")
        return
    run_logged_write(
        handler,
        "fde.operating_profile.save",
        {"engagement_id": engagement_id, "operating_mode": str(data.get("operating_mode") or "")[:32]},
        domain_errors=(fde_vendor_gov_mod.VendorGovernanceError,),
        fn=lambda ctx: fde_vendor_gov_mod.save_operating_profile(
            Path(handler.app.data_dir),
            engagement_id,
            operating_mode=str(data.get("operating_mode") or "delivery"),
            compliance_profile=str(data.get("compliance_profile") or "standard"),
            vendor_gate_required=bool(_parse_optional_bool(data.get("vendor_gate_required")) or False),
            actor=_effective_email(ctx, data.get("actor", ""), fallback=ctx.email),
            note=str(data.get("note") or ""),
        ),
        after_fn=lambda res: {
            "operating_mode": res["operating_mode"],
            "compliance_profile": res["compliance_profile"],
            "vendor_gate_required": res["vendor_gate_required"],
        },
        response_fn=lambda res: {"operating_profile": res},
        ok_status=200,
    )


def serve_vendor_benchmark_register(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/vendor-benchmarks` —— 仅 lead/admin 可登记买方冻结评测基准。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    if not actor_ctx.can_emergency_lead:
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可登记买方冻结评测基准")
        return
    run_logged_write(
        handler,
        "fde.vendor_benchmark.register",
        {"engagement_id": engagement_id, "benchmark_id": str(data.get("benchmark_id") or "")[:80]},
        domain_errors=(fde_ext_receipts_mod.ExternalReceiptError,),
        fn=lambda ctx: fde_ext_receipts_mod.register_trusted_benchmark(
            Path(handler.app.data_dir),
            engagement_id,
            benchmark_id=str(data.get("benchmark_id") or ""),
            scenario=str(data.get("scenario") or ""),
            split=str(data.get("split") or ""),
            dataset_sha256=str(data.get("dataset_sha256") or ""),
            manifest_sha256=str(data.get("manifest_sha256") or ""),
            task_count=data.get("task_count", 0),
            registered_by=_effective_email(ctx, data.get("registered_by", ""), fallback=ctx.email),
            gate_policy=data.get("gate_policy") if isinstance(data.get("gate_policy"), Mapping) else None,
            benchmark_name=str(data.get("benchmark_name") or "zh-agent-bench"),
            note=str(data.get("note") or ""),
        ),
        after_fn=lambda res: {"benchmark_id": res["benchmark_id"], "split": res["split"]},
        response_fn=lambda res: {"benchmark": res},
        ok_status=201,
    )


def serve_external_receipt_import(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/external-receipts` —— 仅收受限 JSON 请求体（严禁宿主机任意路径）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    if data.get("file_path") or data.get("path"):
        handler._send_coded_error(400, "invalid", "HTTP 接口禁止传入宿主机文件路径，请通过 receipt_json 或 receipt 传入回执内容")
        return
    kind = str(data.get("receipt_kind") or "").strip().lower()
    raw_str = data.get("receipt_json")
    raw_obj = data.get("receipt")
    if isinstance(raw_str, str) and raw_str.strip():
        raw_bytes = raw_str.encode("utf-8")
    elif isinstance(raw_obj, Mapping):
        raw_bytes = json.dumps(raw_obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    else:
        handler._send_coded_error(400, "invalid", "必须提供 receipt_json（原始 JSON 字符串）或 receipt 对象")
        return

    def _run(ctx: Any) -> dict[str, Any]:
        importer = _effective_email(ctx, data.get("imported_by", ""), fallback=ctx.email)
        if kind == fde_ext_receipts_mod.RECEIPT_KIND_DATA_QUALITY:
            return fde_ext_receipts_mod.import_data_quality_receipt(
                Path(handler.app.data_dir),
                engagement_id,
                raw_bytes,
                imported_by=importer,
                source_id=str(data.get("source_id") or ""),
                producer=str(data.get("producer") or ""),
            )
        if kind == fde_ext_receipts_mod.RECEIPT_KIND_VENDOR_EVAL:
            return fde_ext_receipts_mod.import_vendor_eval_receipt(
                Path(handler.app.data_dir),
                engagement_id,
                raw_bytes,
                imported_by=importer,
                candidate_id=str(data.get("candidate_id") or ""),
                benchmark_id=str(data.get("benchmark_id") or ""),
                producer=str(data.get("producer") or ""),
            )
        if kind == fde_ext_receipts_mod.RECEIPT_KIND_TOOL_RUN:
            return fde_ext_receipts_mod.import_tool_run_receipt(
                Path(handler.app.data_dir),
                engagement_id,
                raw_bytes,
                imported_by=importer,
                producer=str(data.get("producer") or ""),
                run_scope=str(data.get("run_scope") or ""),
            )
        raise fde_ext_receipts_mod.ExternalReceiptError(
            "invalid", f"receipt_kind 必须是 {fde_ext_receipts_mod.VALID_RECEIPT_KINDS}"
        )

    run_logged_write(
        handler,
        "fde.external_receipt.import",
        {"engagement_id": engagement_id, "receipt_kind": kind[:40]},
        domain_errors=(fde_ext_receipts_mod.ExternalReceiptError,),
        fn=_run,
        after_fn=lambda res: {
            "receipt_sha256": res["receipt_sha256"][:16],
            "verification_status": res["verification_status"],
            "verdict": res["verdict"],
        },
        response_fn=lambda res: {"receipt": res},
        ok_status=201,
    )


def serve_vendor_submission_create(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/vendor-submissions` —— 登记外部供应商/候选提交与制品哈希。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.vendor_submission.create",
        {"engagement_id": engagement_id, "submission_id": str(data.get("submission_id") or "")[:80]},
        domain_errors=(fde_vendor_gov_mod.VendorGovernanceError,),
        fn=lambda ctx: fde_vendor_gov_mod.create_vendor_submission(
            Path(handler.app.data_dir),
            engagement_id,
            submission_id=str(data.get("submission_id") or ""),
            vendor_id=str(data.get("vendor_id") or ""),
            vendor_name=str(data.get("vendor_name") or ""),
            candidate_id=str(data.get("candidate_id") or ""),
            artifact_sha256=str(data.get("artifact_sha256") or ""),
            benchmark_id=str(data.get("benchmark_id") or ""),
            artifact_label=str(data.get("artifact_label") or ""),
            submitted_by=_effective_email(ctx, data.get("submitted_by", ""), fallback=ctx.email),
        ),
        after_fn=lambda res: {
            "submission_id": res["submission_id"],
            "vendor_id": res["vendor_id"],
            "candidate_id": res["candidate_id"],
        },
        response_fn=lambda res: {"submission": res},
        ok_status=201,
    )


def serve_vendor_submission_bind(
    handler: Any, engagement_id: str, submission_id: str, body: Mapping[str, Any]
) -> None:
    """`POST /api/fde/engagements/{eid}/vendor-submissions/{sid}/bind-receipt` —— 不可改绑绑定评测回执。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.vendor_submission.bind_receipt",
        {"engagement_id": engagement_id, "submission_id": submission_id},
        domain_errors=(fde_vendor_gov_mod.VendorGovernanceError,),
        fn=lambda ctx: fde_vendor_gov_mod.bind_submission_receipt(
            Path(handler.app.data_dir),
            engagement_id,
            submission_id,
            receipt_sha256=str(data.get("receipt_sha256") or ""),
            actor=_effective_email(ctx, data.get("actor", ""), fallback=ctx.email),
        ),
        after_fn=lambda res: {
            "submission_id": res["submission_id"],
            "receipt_sha256": str(res.get("linked_receipt_sha256") or "")[:16],
        },
        response_fn=lambda res: {"submission": res},
        ok_status=200,
    )


def serve_vendor_submission_adjudicate(
    handler: Any, engagement_id: str, submission_id: str, body: Mapping[str, Any]
) -> None:
    """`POST /api/fde/engagements/{eid}/vendor-submissions/{sid}/adjudicate` —— 仅 lead/admin + SoD 独立复核裁决。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler, require_write=True)
    if not actor_ctx.can_emergency_lead:
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可执行供应商准入裁决")
        return
    run_logged_write(
        handler,
        "fde.vendor_submission.adjudicate",
        {"engagement_id": engagement_id, "submission_id": submission_id, "decision": str(data.get("decision") or "")[:24]},
        domain_errors=(fde_vendor_gov_mod.VendorGovernanceError,),
        fn=lambda ctx: fde_vendor_gov_mod.adjudicate_submission(
            Path(handler.app.data_dir),
            engagement_id,
            submission_id,
            decision=str(data.get("decision") or ""),
            reason=str(data.get("reason") or ""),
            adjudicator=_effective_email(ctx, data.get("adjudicator", ""), fallback=ctx.email),
            adjudicator_role=ctx.role,
            reviewed_by=str(data.get("reviewed_by") or ""),
            conditions=list(data.get("conditions") or []) if isinstance(data.get("conditions"), list) else None,
            return_reasons=list(data.get("return_reasons") or []) if isinstance(data.get("return_reasons"), list) else None,
        ),
        after_fn=lambda res: {
            "submission_id": res["submission_id"],
            "status": res["status"],
        },
        response_fn=lambda res: {"submission": res},
        ok_status=200,
    )


def serve_field_discovery(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/field-discovery` —— Day-1 多源混合现场摸底（与 FastAPI 同构）。"""
    from v2.fde import field_discovery as fde_field_disc_mod

    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    apply_flag = fde_v20_routes._parse_bool(data.get("apply"), default=False)

    def _run(ctx: Any) -> dict[str, Any]:
        ws = fde_v20_routes._resolve_http_jailed_dir(
            Path(handler.app.data_dir),
            engagement_id,
            data.get("workspace") or data.get("repo_path") or ".",
            allow_empty=False,
            err_cls=fde_field_disc_mod.FieldDiscoveryError,
        )
        max_files = fde_v20_routes._parse_int(
            data.get("max_files"),
            "max_files",
            default=fde_field_disc_mod.MAX_DISCOVERY_FILES,
            low=10,
            high=10_000,
            err_cls=fde_field_disc_mod.FieldDiscoveryError,
        )
        return fde_field_disc_mod.run_field_discovery(
            ws,
            data_dir=Path(handler.app.data_dir),
            engagement_id=engagement_id,
            apply=apply_flag,
            include_sqlite_schema=fde_v20_routes._parse_bool(data.get("include_sqlite_schema"), default=True),
            max_files=max_files,
            actor=fde_v20_routes._authenticated_actor(ctx),
        )

    run_logged_write(
        handler,
        "fde.field_discovery.run",
        {"engagement_id": engagement_id[:120], "apply": apply_flag},
        domain_errors=(fde_field_disc_mod.FieldDiscoveryError,),
        fn=_run,
        after_fn=lambda res: {
            "discovery_sha256": res["discovery_sha256"][:16],
            "sop_conflicts": len(res["sop_conflicts"]),
            "injection_alerts": len(res["injection_alerts"]),
            "applied": bool(res["applied"]),
        },
        response_fn=lambda res: {"discovery": res},
        ok_status=200,
    )

