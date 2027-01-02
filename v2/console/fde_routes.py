"""内部 Console 的 FDE 路由分发门面（v0.7 收敛拆分为 common / delivery / governance 子模块）。

安全与边界口径（全部由外层 ConsoleHandler 强制前置）：
- portal-only 监听（18087）不会进入本模块（外层直接 404）；
- 内部 GET `/api/fde/*` 已过 `require_read_auth` 的 `X-Console-Token` 闸；
- 内部 POST `/api/fde/*` 已过 `_check_write_token` 闸，且本模块写入口再次 fail-closed 校验 `_console_actor`；
- 所有写操作使用外层 `handler.app.get_write_log()` 成对记 started / ok / error，
  绝不记录 raw token / 邮箱 / 证据或模板正文。
"""

from __future__ import annotations

from pathlib import Path
import urllib.parse
from typing import Any, Mapping

from v2.fde import api as fde_api_mod
from v2.fde import store as fde_store_mod
from v2.fde import team_auth as fde_team_auth_mod
from v2.fde import template_catalog as template_catalog_mod
from v2.fde import template_store as template_store_mod
from v2.portal import admin as portal_admin_mod
from v2.portal import change_requests as portal_cr_mod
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
from . import fde_routes_delivery as fde_delivery_routes
from . import fde_routes_governance as fde_gov_routes
from . import fde_routes_layer2 as fde_layer2_routes
from . import fde_routes_layer3 as fde_layer3_routes
from . import fde_routes_operations as fde_ops_routes
from .fde_routes_portal_admin import (
    resolve_portal_base_url,
    serve_account_revoke,
    serve_clause_registry_save,
    serve_clause_registry_show,
    serve_cr_action,
    serve_cr_draft_for_client,
    serve_evidence_visibility,
    serve_exec_brief_html,
    serve_invite_issue,
    serve_invite_revoke,
    serve_milestone_define,
    serve_offline_code_issue,
    serve_portal_publish,
    serve_portal_receipt_import,
    serve_portal_review_pack_export,
    serve_prototype_register,
)


# ================================================================ 路由总分派


def handle_fde_get(handler: Any, parts: list[str], query: Mapping[str, list[str]]) -> bool:
    """分派 `GET /api/fde/**`（`parts` 以 `"fde"` 开头）；命中返回 True。"""
    if parts == ["fde", "engagements"]:
        serve_engagements(handler, query)
        return True
    if len(parts) >= 3 and parts[:2] == ["fde", "engagements"]:
        if not _check_engagement_scope(handler, urllib.parse.unquote(parts[2])):
            return True
    if len(parts) == 3 and parts[:2] == ["fde", "engagements"]:
        serve_engagement(handler, urllib.parse.unquote(parts[2]))
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "next":
        serve_harness_next(handler, urllib.parse.unquote(parts[2]), query)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "clause-registry":
        serve_clause_registry_show(handler, urllib.parse.unquote(parts[2]))
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "exec-brief":
        serve_exec_brief_html(handler, urllib.parse.unquote(parts[2]), query)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "preview"]
    ):
        serve_portal_preview(handler, urllib.parse.unquote(parts[2]))
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "review-pack"]
    ):
        serve_portal_review_pack_export(handler, urllib.parse.unquote(parts[2]), query)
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
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "plugins":
        serve_engagement_plugins(handler, urllib.parse.unquote(parts[2]))
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "trail-reviews":
        fde_gov_routes.serve_trail_reviews_list(handler, urllib.parse.unquote(parts[2]), query)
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
    if fde_layer2_routes.handle_layer2_get(handler, parts, query):
        return True
    if fde_layer3_routes.handle_layer3_get(handler, parts, query):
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
    if method not in ("POST", "PUT"):
        return False
    # v0.7 P0-2：写入口 fail-closed 前置校验已鉴权操作员上下文
    if not isinstance(getattr(handler, "_console_actor", None), fde_team_auth_mod.ActorContext):
        handler._send_coded_error(401, "unauthorized", "缺少已鉴权的操作员上下文")
        return True
    if len(parts) >= 3 and parts[:2] == ["fde", "engagements"]:
        if not _check_engagement_scope(handler, urllib.parse.unquote(parts[2])):
            return True
    if fde_layer2_routes.handle_layer2_write(handler, method, parts, body):
        return True
    if fde_layer3_routes.handle_layer3_write(handler, method, parts, body):
        return True
    if method != "POST":
        return False
    if parts == ["fde", "engagements"]:
        target_eid = str(body.get("engagement_id") or "").strip() if isinstance(body, Mapping) else ""
        if target_eid and not _check_engagement_scope(handler, target_eid):
            return True
        serve_engagement_create(handler, body)
        return True
    if fde_ops_routes.handle_operations_write(handler, parts, body):
        return True
    if fde_gov_routes.handle_governance_write(handler, parts, body):
        return True
    if fde_delivery_routes.handle_delivery_write(handler, parts, body):
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "publish"]
    ):
        serve_portal_publish(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "import-receipt"]
    ):
        serve_portal_receipt_import(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "offline-codes"]
    ):
        serve_offline_code_issue(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "prototypes"]
    ):
        serve_prototype_register(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 6
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "accounts", "revoke"]
    ):
        serve_account_revoke(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["portal", "milestones"]
    ):
        serve_milestone_define(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "clause-registry":
        serve_clause_registry_save(handler, urllib.parse.unquote(parts[2]), body)
        return True
    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["change-requests", "draft-for-client"]
    ):
        serve_cr_draft_for_client(handler, urllib.parse.unquote(parts[2]), body)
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


def serve_engagements(handler: Any, query: Mapping[str, list[str]] | None = None) -> None:
    """`GET /api/fde/engagements` —— FDE 项目列表（只读，按操作员 engagement_scopes 与可选条件过滤）。"""
    actor_ctx = _actor_context(handler)
    qmap = query or {}
    def _q(name: str) -> str:
        vals = qmap.get(name) or []
        raw = vals[0] if vals else ""
        return raw.strip() if isinstance(raw, str) else ""
    try:
        items = fde_api_mod.list_engagements(
            Path(handler.app.data_dir),
            tenant_id=_q("tenant_id"),
            stage=_q("stage"),
            data_level=_q("data_level"),
            customer=_q("customer"),
            q=_q("q"),
        )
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


def serve_engagement_plugins(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/plugins` —— 只读查询项目已挂载 Agent Plugin 摘要（v2.2）。"""
    from v2.fde import plugin_mount as fde_plugin_mount_mod

    try:
        eid = fde_store_mod.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        handler._send_coded_error(400, "invalid", str(exc))
        return
    eng_file = fde_store_mod.engagement_dir(Path(handler.app.data_dir), eid) / "engagement.json"
    if not eng_file.is_file():
        handler._send_coded_error(404, "not_found", f"没有这个 Engagement：{eid}")
        return
    summary = fde_plugin_mount_mod.summarize_plugin_mount(Path(handler.app.data_dir), eid)
    handler._send_json(200, {"engagement_id": eid, "plugin_mount": summary})


def serve_harness_next(handler: Any, engagement_id: str, query: Mapping[str, list[str]]) -> None:
    """`GET /api/fde/engagements/{eid}/next` —— 主动式交付状态机只读下一步计划（v4.4）。"""
    from v2.fde import harness_driver as fde_harness_mod

    ws = str((query.get("workspace") or [""])[0] or "").strip()
    try:
        plan = fde_harness_mod.derive_next_action(Path(handler.app.data_dir), engagement_id, workspace=ws)
    except fde_harness_mod.HarnessDriverError as exc:
        status = 404 if exc.code == "not_found" else 400
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._send_coded_error(500, "io_error", "读取交付状态失败")
        return
    handler._send_json(200, {"next": plan})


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
    "resolve_portal_base_url",
    "handle_fde_get",
    "handle_fde_write",
    "serve_portal_publish",
    "serve_cr_action",
    "serve_invite_issue",
    "serve_invite_revoke",
    "serve_evidence_visibility",
]
