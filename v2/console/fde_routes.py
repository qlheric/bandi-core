"""内部 Console 的 FDE 路由分发门面（v0.7 收敛拆分为 common / delivery / governance 子模块）。

安全与边界口径（全部由外层 ConsoleHandler 强制前置）：
- portal-only 监听（18087）不会进入本模块（外层直接 404）；
- 内部 GET `/api/fde/*` 已过 `require_read_auth` 的 `X-Console-Token` 闸；
- 内部 POST `/api/fde/*` 已过 `_check_write_token` 闸，且本模块写入口再次 fail-closed 校验 `_console_actor`；
- 所有写操作使用外层 `handler.app.get_write_log()` 成对记 started / ok / error，
  绝不记录 raw token / 邮箱 / 证据或模板正文。
"""

from __future__ import annotations

import math
from pathlib import Path
import time
import urllib.parse
from typing import Any, Mapping

from v2.fde import api as fde_api_mod
from v2.fde import team_auth as fde_team_auth_mod
from v2.fde import template_catalog as template_catalog_mod
from v2.fde import template_store as template_store_mod
from v2.portal import admin as portal_admin_mod
from v2.portal import change_requests as portal_cr_mod
from v2.portal import models as portal_models_mod
from v2.portal import snapshots as portal_snapshots_mod

from .fde_routes_common import (
    FDE_ADMIN_HTTP_STATUS,
    FDE_CR_HTTP_STATUS,
    FDE_DEFAULT_PORTAL_BASE_URL,
    FDE_TEMPLATE_HTTP_STATUS,
    FDE_WRITE_HTTP_STATUS,
    _WRITE_LOG_MODULE,
    _actor_context,
    _check_engagement_scope,
    _effective_email,
    _mask_email,
    _write_fde_error,
    clean_portal_base_url,
)
from .fde_routes_delivery import (
    serve_ard_create,
    serve_ard_lock,
    serve_change_quota_renegotiate,
    serve_data_opportunity_save,
    serve_engagement_activate,
    serve_engagement_create,
    serve_eval_run_execute,
    serve_eval_run_promote_agent,
    serve_eval_runs_list,
    serve_evidence_create,
    serve_evidence_invalidate,
    serve_handover_bundle_export,
    serve_manifest_save,
    serve_packet_upsert,
    serve_poc_contract_decide,
    serve_poc_contract_save,
    serve_post_launch_review_record,
    serve_scorecard_save,
    serve_shadow_run_record,
    serve_task_promote,
)
from .fde_routes_governance import (
    serve_agent_register,
    serve_agent_route,
    serve_agent_transition,
    serve_agents_list,
    serve_capability_packs_list,
    serve_engagement_dispatch_plan,
    serve_legal_hold_update,
    serve_operator_create,
    serve_operator_revoke,
    serve_operators_list,
    serve_security_status,
    serve_system_backup_drill,
    serve_template_extract,
)
from . import fde_routes_operations as fde_ops_routes


# ================================================================ 路由总分派


def handle_fde_get(handler: Any, parts: list[str], query: Mapping[str, list[str]]) -> bool:
    """分派 `GET /api/fde/**`（`parts` 以 `"fde"` 开头）；命中返回 True。"""
    if parts == ["fde", "engagements"]:
        serve_engagements(handler)
        return True
    if len(parts) >= 3 and parts[:2] == ["fde", "engagements"]:
        if not _check_engagement_scope(handler, urllib.parse.unquote(parts[2])):
            return True
    if len(parts) == 3 and parts[:2] == ["fde", "engagements"]:
        serve_engagement(handler, urllib.parse.unquote(parts[2]))
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "preview"]
    ):
        serve_portal_preview(handler, urllib.parse.unquote(parts[2]))
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "invites":
        serve_invites_list(handler, urllib.parse.unquote(parts[2]))
        return True
    if (
        len(parts) == 4
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "change-requests"
    ):
        serve_change_requests_list(handler, urllib.parse.unquote(parts[2]))
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "eval-runs":
        serve_eval_runs_list(handler, urllib.parse.unquote(parts[2]))
        return True
    if parts == ["fde", "templates"]:
        serve_templates_list(handler, query)
        return True
    if parts == ["fde", "capability-packs"]:
        serve_capability_packs_list(handler, query)
        return True
    if parts == ["fde", "operators"]:
        serve_operators_list(handler)
        return True
    if parts == ["fde", "system", "security-status"]:
        serve_security_status(handler)
        return True
    if parts == ["fde", "agents"]:
        serve_agents_list(handler)
        return True
    if fde_ops_routes.handle_operations_get(handler, parts, query):
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "templates"]:
        serve_template_detail(
            handler,
            urllib.parse.unquote(parts[2]),
            urllib.parse.unquote(parts[3]),
        )
        return True
    return False


def handle_fde_write(
    handler: Any,
    method: str,
    parts: list[str],
    body: Mapping[str, Any],
) -> bool:
    """分派写 `/api/fde/**`（`parts` 以 `"fde"` 开头）；命中返回 True。"""
    if method != "POST":
        return False
    # v0.7 P0-2：写入口 fail-closed 前置校验已鉴权操作员上下文
    if not isinstance(getattr(handler, "_console_actor", None), fde_team_auth_mod.ActorContext):
        handler._send_coded_error(401, "unauthorized", "缺少已鉴权的操作员上下文")
        return True
    if parts == ["fde", "operators"]:
        serve_operator_create(handler, body)
        return True
    if parts == ["fde", "system", "backup"]:
        serve_system_backup_drill(handler)
        return True
    if parts == ["fde", "agents"]:
        serve_agent_register(handler, body)
        return True
    if parts == ["fde", "agents", "route"]:
        serve_agent_route(handler, body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "agents"] and parts[3] == "transition":
        serve_agent_transition(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "operators"] and parts[3] == "revoke":
        serve_operator_revoke(handler, urllib.parse.unquote(parts[2]))
        return True
    if parts == ["fde", "engagements"]:
        target_eid = str(body.get("engagement_id") or "").strip() if isinstance(body, Mapping) else ""
        if target_eid and not _check_engagement_scope(handler, target_eid):
            return True
        serve_engagement_create(handler, body)
        return True
    if len(parts) >= 3 and parts[:2] == ["fde", "engagements"]:
        if not _check_engagement_scope(handler, urllib.parse.unquote(parts[2])):
            return True
    if fde_ops_routes.handle_operations_write(handler, parts, body):
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "activate":
        serve_engagement_activate(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "ards":
        serve_ard_create(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "ards"
        and parts[5] == "lock"
    ):
        serve_ard_lock(handler, urllib.parse.unquote(parts[2]), urllib.parse.unquote(parts[4]))
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "evidence":
        serve_evidence_create(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "evidence"
        and parts[5] == "invalidate"
    ):
        serve_evidence_invalidate(
            handler, urllib.parse.unquote(parts[2]), urllib.parse.unquote(parts[4]), body,
        )
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "packet":
        serve_packet_upsert(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "manifest":
        serve_manifest_save(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "handover-bundle":
        serve_handover_bundle_export(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "legal-hold":
        serve_legal_hold_update(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "extract-template":
        serve_template_extract(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "poc-contract":
        serve_poc_contract_save(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["poc-contract", "decide"]
    ):
        serve_poc_contract_decide(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "shadow-runs":
        serve_shadow_run_record(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "data-opportunity":
        serve_data_opportunity_save(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "scorecard":
        serve_scorecard_save(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "post-launch-review":
        serve_post_launch_review_record(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["change-quota", "renegotiate"]
    ):
        serve_change_quota_renegotiate(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "tasks"
        and parts[5] == "promote"
    ):
        serve_task_promote(
            handler, urllib.parse.unquote(parts[2]), urllib.parse.unquote(parts[4]), body,
        )
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "dispatch-plan":
        serve_engagement_dispatch_plan(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "eval-runs":
        serve_eval_run_execute(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "eval-runs"
        and parts[5] == "promote-agent"
    ):
        serve_eval_run_promote_agent(
            handler, urllib.parse.unquote(parts[2]), urllib.parse.unquote(parts[4]), body,
        )
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "publish"]
    ):
        serve_portal_publish(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "change-requests"
        and parts[5] in ("assess", "emergency-lead", "post-review")
    ):
        serve_cr_action(
            handler,
            urllib.parse.unquote(parts[2]),
            urllib.parse.unquote(parts[4]),
            parts[5],
            body,
        )
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "invites":
        serve_invite_issue(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "invites"
        and parts[5] == "revoke"
    ):
        serve_invite_revoke(
            handler,
            urllib.parse.unquote(parts[2]),
            urllib.parse.unquote(parts[4]),
            body,
        )
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3] == "evidence"
        and parts[5] == "visibility"
    ):
        serve_evidence_visibility(
            handler,
            urllib.parse.unquote(parts[2]),
            urllib.parse.unquote(parts[4]),
            body,
        )
        return True
    return False


# ================================================================ GET 处理器（含核心投影、Portal Admin 与模板只读）


def serve_engagements(handler: Any) -> None:
    """`GET /api/fde/engagements` —— FDE 项目列表（只读，按操作员 engagement_scopes 过滤）。"""
    actor_ctx = _actor_context(handler)
    try:
        items = fde_api_mod.list_engagements(Path(handler.app.data_dir))
    except (OSError, ValueError):
        handler._send_coded_error(500, "fde_read_error", "读取 Engagement 列表失败")
        return
    if actor_ctx.engagement_scopes:
        items = [row for row in items if actor_ctx.allows_engagement(str(row.get("engagement_id") or ""))]
    handler._send_json(200, {"items": items, "count": len(items)})


def serve_engagement(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{id}` —— 单项目投影（只读）。"""
    try:
        payload = fde_api_mod.engagement_detail(Path(handler.app.data_dir), engagement_id)
    except KeyError:
        handler._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
        return
    except ValueError as exc:
        handler._send_coded_error(400, "invalid", str(exc))
        return
    except OSError:
        handler._send_coded_error(500, "fde_read_error", "读取 Engagement 失败")
        return
    handler._send_json(200, payload)


def serve_portal_preview(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/portal/preview` —— 发布预览（只读，TASK-114）。"""
    try:
        result = portal_admin_mod.release_preview(Path(handler.app.data_dir), engagement_id)
    except portal_snapshots_mod.SnapshotError as exc:
        code = str(exc.code or "error")
        if code in ("engagement_missing", "not_found"):
            handler._send_coded_error(404, "not_found", "没有这个 Engagement")
        elif code == "corrupt":
            handler._send_coded_error(409, "snapshot_corrupt", "已封存快照或发布指针损坏")
        else:
            handler._send_coded_error(500, "preview_error", "发布预览失败")
        return
    except (ValueError, TypeError):
        handler._send_coded_error(404, "not_found", "没有这个 Engagement")
        return
    except OSError:
        handler._send_coded_error(500, "io_error", "读取失败")
        return
    handler._send_json(200, result)


def serve_invites_list(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/invites` —— 邀请列表（只读，仅 metadata，TASK-114）。"""
    try:
        rows = portal_admin_mod.list_invites(Path(handler.app.data_dir), engagement_id)
    except portal_snapshots_mod.SnapshotError:
        handler._send_coded_error(404, "not_found", "没有这个 Engagement")
        return
    except (ValueError, TypeError):
        handler._send_coded_error(404, "not_found", "没有这个 Engagement")
        return
    except OSError:
        handler._send_coded_error(500, "io_error", "读取失败")
        return
    handler._send_json(200, {"engagement_id": engagement_id, "invites": rows})


def serve_change_requests_list(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/change-requests` —— CR 列表（只读，TASK-115）。"""
    try:
        rows = portal_admin_mod.list_change_requests(Path(handler.app.data_dir), engagement_id)
    except portal_snapshots_mod.SnapshotError:
        handler._send_coded_error(404, "not_found", "没有这个 Engagement")
        return
    except portal_cr_mod.ChangeRequestError as exc:
        code = str(exc.code or "error")
        if code in ("invalid", "not_found"):
            handler._send_coded_error(404, "not_found", "没有这个 Engagement")
        elif code == "corrupt":
            handler._send_coded_error(500, "cr_corrupt", "读取 CR 失败")
        else:
            handler._send_coded_error(500, "cr_read_error", "读取 CR 失败")
        return
    except (ValueError, TypeError):
        handler._send_coded_error(404, "not_found", "没有这个 Engagement")
        return
    except OSError:
        handler._send_coded_error(500, "io_error", "读取失败")
        return
    handler._send_json(200, {"engagement_id": engagement_id, "change_requests": rows})


def _send_template_error(handler: Any, code: str) -> None:
    status, err_code = FDE_TEMPLATE_HTTP_STATUS.get(str(code), (500, "catalog_read_error"))
    messages = {
        "catalog_corrupt": "模板目录文件损坏，拒绝读取",
        "not_found": "没有这个模板版本",
        "invalid": "模板参数不合法",
        "catalog_read_error": "读取模板目录失败",
    }
    handler._send_coded_error(status, err_code, messages[err_code])


def serve_templates_list(handler: Any, query: Mapping[str, list[str]]) -> None:
    """`GET /api/fde/templates` —— 模板目录列表（只读，TASK-117）。"""
    def _first(name: str) -> str:
        values = query.get(name) or []
        raw = values[0] if values else ""
        return raw.strip() if isinstance(raw, str) else ""

    level = _first("level")
    owner = _first("owner")
    customer = _first("customer")
    eligible_raw = _first("eligible_only").lower()
    if eligible_raw in ("", "0", "false", "no", "off"):
        eligible_only = False
    elif eligible_raw in ("1", "true", "yes", "on"):
        eligible_only = True
    else:
        handler._send_coded_error(400, "invalid", "eligible_only 必须是 1/true 或 0/false")
        return
    try:
        items = template_store_mod.list_templates(
            Path(handler.app.data_dir),
            level=level,
            owner=owner,
            customer=customer,
            eligible_only=eligible_only,
        )
    except template_store_mod.TemplateStoreError as exc:
        _send_template_error(handler, exc.code)
        return
    except OSError:
        _send_template_error(handler, "io_error")
        return
    handler._send_json(200, {"items": items, "count": len(items)})


def serve_template_detail(handler: Any, template_id: str, version: str) -> None:
    """`GET /api/fde/templates/{template_id}/{version}` —— 单模板版本详情（只读，TASK-117）。"""
    try:
        payload = template_store_mod.get_template(
            Path(handler.app.data_dir), template_id, version,
        )
    except template_store_mod.TemplateStoreError as exc:
        _send_template_error(handler, exc.code)
        return
    except OSError:
        _send_template_error(handler, "io_error")
        return
    try:
        report = template_catalog_mod.evaluate_template(payload)
    except template_catalog_mod.TemplateCatalogError:
        _send_template_error(handler, "corrupt")
        return
    handler._send_json(200, {"template": payload, "report": report})


# ================================================================ Portal Admin & CR 写处理器（TASK-071 / 077 / 114 / 115）


def serve_portal_publish(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{id}/portal/publish` —— FDE 显式发布客户 Portal 版本（TASK-071）。"""
    actor_ctx = _actor_context(handler, require_write=True)
    raw_by = body.get("published_by") if isinstance(body, Mapping) else None
    published_by = _effective_email(actor_ctx, raw_by, fallback="fde")[:200]
    action = "fde.portal.publish"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        snap = portal_snapshots_mod.publish_release(
            Path(handler.app.data_dir), engagement_id, published_by=published_by, now=None,
        )
    except portal_snapshots_mod.SnapshotError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        if exc.code in ("engagement_missing", "not_found"):
            handler._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
        elif exc.code == "corrupt":
            handler._send_coded_error(409, "snapshot_corrupt", "已封存快照文件损坏，拒绝覆盖")
        elif exc.code == "emergency_post_review_overdue":
            handler._send_coded_error(409, "emergency_post_review_overdue", str(exc))
        else:
            handler._send_coded_error(500, f"publish_{exc.code}", str(exc))
        return
    except ValueError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "io_error", str(exc))
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id, "snapshot_sha256": snap.sha256},
    )
    handler._send_json(200, {"ok": True, "snapshot_sha256": snap.sha256, "captured_at": snap.captured_at})


def serve_cr_action(
    handler: Any,
    engagement_id: str,
    cr_id: str,
    verb: str,
    body: Mapping[str, Any],
) -> None:
    """TASK-077/088：CR 内部评估 / 紧急 Lead 首签 / 紧急复盘登记（actor_role 由路由固定）。"""
    is_assess = verb == "assess"
    is_post_review = verb == "post-review"
    action = (
        "fde.cr.assess"
        if is_assess
        else "fde.cr.post_review" if is_post_review else "fde.cr.emergency_lead"
    )
    actor_ctx = _actor_context(handler, require_write=True)
    write_log = handler.app.get_write_log()
    if verb == "emergency-lead" and not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": engagement_id[:120], "cr_id": cr_id[:120]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="emergency_lead_role_required",
        )
        handler._send_coded_error(
            403,
            "forbidden",
            f"当前操作员角色 {actor_ctx.role} 无权执行紧急变更 Lead 首签（仅 fde_lead / tenant_admin 可签）",
        )
        return
    # v0.7 P1-6：预授权 standard 通道（免客户双签）仅允许 fde_lead / tenant_admin 评定，防普通 fde 降档绕过审批
    if is_assess and isinstance(body, Mapping) and str(body.get("risk_tier") or "").strip() == "standard":
        if not actor_ctx.can_emergency_lead:
            write_log.append(
                action,
                actor=actor_ctx.actor_label,
                target={"engagement_id": engagement_id[:120], "cr_id": cr_id[:120]},
                result=_WRITE_LOG_MODULE.RESULT_DENIED,
                error="standard_assess_lead_required",
            )
            handler._send_coded_error(
                403,
                "forbidden",
                "将变更定级为预授权 standard 档仅允许 fde_lead / tenant_admin 操作",
            )
            return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120], "cr_id": cr_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    if is_assess:
        keys = ("actor_email", "risk_tier", "impact_analysis", "catalog_ref", "catalog_version")
    elif is_post_review:
        keys = ("actor_email", "summary")
    else:
        keys = ("actor_email", "decision", "comment")
    try:
        values: dict[str, str] = {}
        for key in keys:
            raw = body.get(key) if isinstance(body, Mapping) else None
            if raw is None:
                values[key] = ""
            elif isinstance(raw, str):
                values[key] = raw
            else:
                raise portal_cr_mod.ChangeRequestError("invalid", f"{key} 必须是字符串")
        default_email = "fde-lead@local" if verb == "emergency-lead" else "fde@local"
        actor_email = _effective_email(actor_ctx, values["actor_email"], fallback=default_email)
        if is_assess:
            # 严禁将已定级为 emergency 的 CR 降档为低风险
            try:
                existing_cr = portal_cr_mod.load_change_request(Path(handler.app.data_dir), engagement_id, cr_id)
            except (portal_cr_mod.ChangeRequestError, ValueError):
                existing_cr = None
            if existing_cr is not None and existing_cr.risk_tier == "emergency" and values["risk_tier"] != "emergency":
                raise portal_cr_mod.ChangeRequestError("forbidden", "已定级为 emergency 的变更单禁止降档")
            cr = portal_cr_mod.assess_change_request(
                Path(handler.app.data_dir),
                engagement_id=engagement_id,
                cr_id=cr_id,
                actor_email=actor_email,
                actor_role="fde",
                risk_tier=values["risk_tier"],
                impact_analysis=values["impact_analysis"],
                catalog_ref=values["catalog_ref"],
                catalog_version=values["catalog_version"],
                now=None,
            )
        elif is_post_review:
            raw_refs = body.get("evidence_refs") if isinstance(body, Mapping) else None
            if raw_refs is None:
                evidence_refs: Any = []
            elif isinstance(raw_refs, str):
                evidence_refs = [raw_refs]
            elif isinstance(raw_refs, list) and all(isinstance(x, str) for x in raw_refs):
                evidence_refs = raw_refs
            else:
                raise portal_cr_mod.ChangeRequestError(
                    "invalid", "evidence_refs 必须是字符串列表或单个字符串",
                )
            cr = portal_cr_mod.record_post_review(
                Path(handler.app.data_dir),
                engagement_id=engagement_id,
                cr_id=cr_id,
                actor_email=actor_email,
                actor_role="fde",
                summary=values["summary"],
                evidence_refs=evidence_refs,
                now=None,
            )
        else:
            cr = portal_cr_mod.decide_change_request(
                Path(handler.app.data_dir),
                engagement_id=engagement_id,
                cr_id=cr_id,
                actor_email=actor_email,
                actor_role="fde_lead",
                approval_role="",
                decision=values["decision"] or "approved",
                comment=values["comment"],
                now=None,
            )
    except portal_cr_mod.ChangeRequestError as exc:
        code = str(exc.code or "invalid")
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(FDE_CR_HTTP_STATUS.get(code, 400), code, str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 先闭环流水，再交外层兜底回 500 JSON
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": cr.engagement_id,
            "cr_id": cr.cr_id,
            "status": cr.status,
            "risk_tier": cr.risk_tier,
        },
    )
    handler._send_json(200, {"change_request": cr.as_dict()})


def serve_invite_issue(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/invites` —— 签发客户邀请（TASK-114）。"""
    action = "fde.invite.issue"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=_actor_context(handler, require_write=True).actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    def fail(status: int, code: str, message: str) -> None:
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(status, code, message)

    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    email_raw = data.get("email")
    name_raw = data.get("name")
    role_raw = data.get("role")
    approval_raw = data.get("approval_role", "")
    if approval_raw is None:
        approval_raw = ""
    ttl_raw = data.get("ttl_hours", 24)
    if ttl_raw is None:
        ttl_raw = 24
    created_by_raw = data.get("created_by", "fde@local")
    if created_by_raw is None:
        created_by_raw = "fde@local"
    base_raw = data.get("portal_base_url", FDE_DEFAULT_PORTAL_BASE_URL)
    if base_raw is None:
        base_raw = FDE_DEFAULT_PORTAL_BASE_URL

    if not isinstance(email_raw, str) or not email_raw.strip() or len(email_raw) > 320:
        fail(400, "invalid", "email 必填且必须是字符串")
        return
    if not isinstance(name_raw, str) or not name_raw.strip() or len(name_raw) > 200:
        fail(400, "invalid", "name 必填且必须是字符串")
        return
    if not isinstance(role_raw, str) or role_raw not in ("client_reviewer", "client_approver"):
        fail(400, "role_invalid", "role 必须是 client_reviewer 或 client_approver")
        return
    if not isinstance(approval_raw, str) or len(approval_raw) > 40:
        fail(400, "invalid", "approval_role 必须是字符串")
        return
    if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (int, float)):
        fail(400, "invalid", "ttl_hours 必须是数值")
        return
    ttl = float(ttl_raw)
    if not math.isfinite(ttl) or ttl <= 0:
        fail(400, "invalid", "ttl_hours 必须大于 0")
        return
    if not isinstance(created_by_raw, str) or len(created_by_raw) > 200:
        fail(400, "invalid", "created_by 必须是字符串")
        return
    if not isinstance(base_raw, str):
        fail(400, "invalid", "portal_base_url 必须是字符串")
        return
    base_url = clean_portal_base_url(base_raw)
    if base_url is None:
        fail(400, "invalid", "portal_base_url 必须是 http/https 地址且不含凭据/query")
        return
    created_by = _effective_email(_actor_context(handler, require_write=True), created_by_raw, fallback="fde@local")

    try:
        issued = portal_admin_mod.issue_client_invite(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            email=email_raw.strip(),
            name=name_raw.strip(),
            role=role_raw,
            created_by=created_by,
            approval_role=approval_raw.strip(),
            ttl_hours=ttl,
        )
    except portal_models_mod.PortalError as exc:
        code = str(exc.code or "invalid")
        status = FDE_ADMIN_HTTP_STATUS.get(code, 400)
        message = str(exc) if status < 500 else "签发失败"
        fail(status, code, message)
        return
    except OSError:
        fail(500, "io_error", "写入失败")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    meta = portal_admin_mod.invite_meta(issued.invite)
    invite_url = f"{base_url}/portal/?{urllib.parse.urlencode({'token': issued.token})}"
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "invite_id": str(meta.get("invite_id") or ""),
            "role": str(meta.get("role") or ""),
        },
    )
    handler._send_json(200, {**meta, "invite_url": invite_url})


def serve_invite_revoke(
    handler: Any,
    engagement_id: str,
    invite_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/invites/{invite_id}/revoke` —— 撤销邀请（TASK-114）。"""
    action = "fde.invite.revoke"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=_actor_context(handler, require_write=True).actor_label,
        target={"engagement_id": engagement_id[:120], "invite_id": invite_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    def fail(status: int, code: str, message: str) -> None:
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(status, code, message)

    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_raw = data.get("actor_email", "fde@local")
    if actor_raw is None:
        actor_raw = "fde@local"
    reason_raw = data.get("reason", "")
    if reason_raw is None:
        reason_raw = ""
    if not isinstance(actor_raw, str) or len(actor_raw) > 200:
        fail(400, "invalid", "actor_email 必须是字符串")
        return
    if not isinstance(reason_raw, str) or len(reason_raw) > 500:
        fail(400, "invalid", "reason 必须是字符串")
        return
    actor_email = _effective_email(_actor_context(handler, require_write=True), actor_raw, fallback="fde@local")
    try:
        rows = portal_admin_mod.list_invites(Path(handler.app.data_dir), engagement_id)
    except (portal_snapshots_mod.SnapshotError, ValueError, TypeError):
        fail(404, "not_found", "没有这个 Engagement")
        return
    except OSError:
        fail(500, "io_error", "读取失败")
        return
    if not any(str(row.get("invite_id") or "") == invite_id for row in rows):
        fail(404, "not_found", "没有这个邀请")
        return
    try:
        invite = portal_admin_mod.revoke_client_invite(
            Path(handler.app.data_dir),
            invite_id,
            actor_email=actor_email,
            reason=reason_raw.strip(),
        )
    except portal_models_mod.PortalError as exc:
        code = str(exc.code or "invalid")
        status = FDE_ADMIN_HTTP_STATUS.get(code, 400)
        message = str(exc) if status < 500 else "撤销失败"
        fail(status, code, message)
        return
    except OSError:
        fail(500, "io_error", "写入失败")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    meta = portal_admin_mod.invite_meta(invite)
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "invite_id": str(meta.get("invite_id") or ""),
            "revoked": bool(meta.get("revoked_at")),
        },
    )
    handler._send_json(200, meta)


def serve_evidence_visibility(
    handler: Any,
    engagement_id: str,
    evidence_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/evidence/{evidence_id}/visibility`（TASK-114）。"""
    action = "fde.evidence.visibility"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=_actor_context(handler, require_write=True).actor_label,
        target={"engagement_id": engagement_id[:120], "evidence_id": evidence_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    def fail(status: int, code: str, message: str) -> None:
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(status, code, message)

    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    visibility = data.get("visibility")
    actor_raw = data.get("actor_email", "fde@local")
    if actor_raw is None:
        actor_raw = "fde@local"
    if not isinstance(visibility, str) or visibility not in ("client", "internal"):
        fail(400, "invalid", "visibility 必须是 client 或 internal")
        return
    if (
        not evidence_id.strip()
        or len(evidence_id) > 200
        or any(bad in evidence_id for bad in ("/", "\\", ".."))
    ):
        fail(400, "invalid", "evidence_id 非法")
        return
    if not isinstance(actor_raw, str) or len(actor_raw) > 200:
        fail(400, "invalid", "actor_email 必须是字符串")
        return
    actor_email = _effective_email(_actor_context(handler, require_write=True), actor_raw, fallback="fde@local")
    try:
        detail = fde_api_mod.engagement_detail(Path(handler.app.data_dir), engagement_id)
    except (KeyError, ValueError, TypeError):
        fail(404, "not_found", "没有这个 Engagement")
        return
    except OSError:
        fail(500, "io_error", "读取失败")
        return
    known_ids = {str(row.get("evidence_id") or "") for row in (detail.get("evidence") or [])}
    if evidence_id not in known_ids:
        fail(404, "not_found", "没有这个证据")
        return
    try:
        evidence = portal_admin_mod.set_evidence_visibility(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            evidence_id=evidence_id,
            visibility=visibility,
            actor_email=actor_email,
        )
    except ValueError:
        fail(400, "invalid", "可见性修改失败：参数非法或证据不存在")
        return
    except OSError:
        fail(500, "io_error", "写入失败")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "evidence_id": evidence.evidence_id,
            "visibility": evidence.visibility,
        },
    )
    handler._send_json(200, {"evidence": evidence.as_dict()})


__all__ = [
    "FDE_DEFAULT_PORTAL_BASE_URL",
    "FDE_CR_HTTP_STATUS",
    "FDE_ADMIN_HTTP_STATUS",
    "FDE_WRITE_HTTP_STATUS",
    "FDE_TEMPLATE_HTTP_STATUS",
    "_actor_context",
    "_effective_email",
    "_mask_email",
    "_write_fde_error",
    "clean_portal_base_url",
    "handle_fde_get",
    "handle_fde_write",
]
