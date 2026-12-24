"""FDE 经营驾驶舱、Operate 自动回归巡检与模板生命周期处理器（v0.9 拆分模块）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
import urllib.parse

from v2.fde import handover_report as fde_handover_report_mod
from v2.fde import index_cache as fde_index_cache_mod
from v2.fde import operate_patrol as fde_patrol_mod
from v2.fde import portfolio as fde_portfolio_mod
from v2.fde import preflight as fde_preflight_mod
from v2.fde import template_lifecycle as fde_tpl_life_mod

from .fde_routes_common import (
    _WRITE_LOG_MODULE,
    _actor_context,
    _check_engagement_scope,
    _effective_email,
    run_logged_write,
)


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
    """分派 v0.9/v1.0 只读 GET 路由（`portfolio`、单项目 `patrol`、`system/preflight`）。"""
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
    return False


def handle_operations_write(handler: Any, parts: list[str], body: Mapping[str, Any]) -> bool:
    """分派 v0.9/v1.0 POST 写路由（批量巡检、单项目巡检配置/运行、模板生命周期演进与两阶段复核）。"""
    if parts == ["fde", "portfolio", "patrol"]:
        serve_portfolio_patrol(handler, body)
        return True
    if parts == ["fde", "system", "index", "rebuild"]:
        serve_system_index_rebuild(handler)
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

