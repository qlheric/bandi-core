"""内部 Console 的 FDE 路由模块（v0.1.1 从 v2/console/server.py 拆出）。

安全与边界口径（全部由外层 ConsoleHandler 强制前置）：
- portal-only 监听（18087）不会进入本模块（外层直接 404）；
- 内部 GET `/api/fde/*` 已过 `require_read_auth` 的 `X-Console-Token` 闸；
- 内部 POST `/api/fde/*` 已过 `_check_write_token` 闸；
- 所有写操作使用外层 `handler.app.get_write_log()` 成对记 started / ok / error，
  绝不记录 raw token / 邮箱 / 证据或模板正文。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib
import math
import os
import shutil
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Mapping

from v2.console import auth as console_auth_mod
from v2.fde import agent_routing as fde_agent_routing_mod
from v2.fde import airgap_ops as fde_airgap_mod
from v2.fde import api as fde_api_mod
from v2.fde import change_quota_realism as fde_quota_mod
from v2.fde import data_lifecycle as fde_lifecycle_ops_mod
from v2.fde import data_opportunity as fde_data_opp_mod
from v2.fde import handover_bundle as fde_bundle_mod
from v2.fde import poc_shadow as fde_poc_shadow_mod
from v2.fde import secret_provider as fde_secret_mod
from v2.fde import solution_manifest as fde_manifest_mod
from v2.fde import sso_oidc as fde_sso_mod
from v2.fde import team_auth as fde_team_auth_mod
from v2.fde import template_catalog as template_catalog_mod
from v2.fde import template_extract as fde_tpl_extract_mod
from v2.fde import template_store as template_store_mod
from v2.fde import trace as fde_trace_mod
from v2.fde import value_operate as fde_value_op_mod
from v2.fde import writer as fde_writer_mod
from v2.portal import admin as portal_admin_mod
from v2.portal import change_requests as portal_cr_mod
from v2.portal import models as portal_models_mod
from v2.portal import snapshots as portal_snapshots_mod

# 写操作流水模块按字符串加载，保持与 server.py 同一命名纪律（不触发 R2 误报）
_WRITE_LOG_MODULE = importlib.import_module("v2.console.audit")

#: TASK-114：邀请链接默认 Portal 基址（仅拼 URL 字符串，不发请求）。
FDE_DEFAULT_PORTAL_BASE_URL = "http://127.0.0.1:18087"

#: TASK-077：CR 内核错误码 → HTTP 状态（未列出按 400）。
FDE_CR_HTTP_STATUS: dict[str, int] = {
    "not_found": 404,
    "corrupt": 500,
    "forbidden": 403,
    "self_approval_forbidden": 403,
    "already_decided": 409,
    "invalid_state": 409,
    "wrong_step": 409,
    "same_email": 409,
    "standard_not_preauthorized": 409,
    "invalid": 400,
    "risk_tier_invalid": 400,
    "decision_invalid": 400,
}

#: TASK-114：FDE 管理台内核错误码 → HTTP 状态。
FDE_ADMIN_HTTP_STATUS: dict[str, int] = {
    "not_found": 404,
    "engagement_missing": 404,
    "invalid": 400,
    "role_invalid": 400,
    "approval_role_invalid": 400,
    "corrupt": 409,
    "used": 409,
    "revoked": 409,
    "expired": 409,
}

#: v0.2：FDE 生产写入内核错误码 → HTTP 状态。
FDE_WRITE_HTTP_STATUS: dict[str, int] = {
    "invalid": 400,
    "not_found": 404,
    "already_exists": 409,
    "intake_incomplete": 409,
    "invalid_state": 409,
    "event_log_corrupt": 409,
    "manifest_corrupt": 409,
    "corrupt": 409,
    "integrity_error": 409,
    "unsafe_archive": 400,
    "legal_hold_active": 409,
    "legal_hold_corrupt": 409,
    "confirm_mismatch": 400,
    "extension_approval_required": 409,
    "stage_prerequisite_unmet": 409,
    "irreversible_full_cutover_forbidden": 409,
    "invalid_transition": 409,
    "eval_evidence_required": 409,
    "cloud_data_level_forbidden": 409,
    "same_family_review_forbidden": 409,
    "pinned_agent_ineligible": 409,
    "no_eligible_agent": 409,
    "version_conflict": 409,
    "conflict": 409,
}


def _actor_context(handler: Any) -> fde_team_auth_mod.ActorContext:
    ctx = getattr(handler, "_console_actor", None)
    if isinstance(ctx, fde_team_auth_mod.ActorContext):
        return ctx
    return fde_team_auth_mod.ActorContext(
        operator_id="console-token",
        email="fde@local",
        role="fde_lead",
        auth_kind="master_token",
    )

#: TASK-117：Template Catalog 只读错误码 → HTTP 状态。
FDE_TEMPLATE_HTTP_STATUS: dict[str, tuple[int, str]] = {
    "corrupt": (409, "catalog_corrupt"),
    "not_found": (404, "not_found"),
    "invalid": (400, "invalid"),
    "io_error": (500, "catalog_read_error"),
}


def clean_portal_base_url(raw: str) -> str | None:
    """校验并规范化 portal_base_url：只接受 http/https、无凭据、无 query/fragment；非法返回 None。"""
    text = str(raw or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() for ch in text):
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.query or parsed.fragment:
        return None
    return text.rstrip("/")


# ================================================================ 路由总分派


def _check_engagement_scope(handler: Any, engagement_id: str) -> bool:
    """D-012：校验命名操作员是否被授权访问目标 Engagement；越界 fail-closed 返回 403。"""
    actor = _actor_context(handler)
    if actor.allows_engagement(engagement_id):
        return True
    handler._send_coded_error(
        403,
        "engagement_scope_forbidden",
        f"当前操作员无权访问该 Engagement：{engagement_id}",
    )
    return False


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
    if parts == ["fde", "templates"]:
        serve_templates_list(handler, query)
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
    # v0.2：FDE 主干写入口（新建项目 / D-003 激活 / ARD / Evidence / Packet / 任务转证据）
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


# ================================================================ GET 处理器


def serve_engagements(handler: Any) -> None:
    """`GET /api/fde/engagements` —— FDE 项目列表（只读，按操作员 engagement_scopes 过滤）。"""
    actor_ctx = _actor_context(handler)
    try:
        items = fde_api_mod.list_engagements(Path(handler.app.data_dir))
    except (OSError, ValueError) as exc:
        handler._send_coded_error(500, "fde_read_error", str(exc))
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
    except (OSError, ValueError) as exc:
        handler._send_coded_error(500, "fde_read_error", str(exc))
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


# ================================================================ POST 处理器


def serve_portal_publish(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{id}/portal/publish` —— FDE 显式发布客户 Portal 版本（TASK-071）。"""
    raw_by = body.get("published_by") if isinstance(body, Mapping) else None
    published_by = (raw_by.strip() if isinstance(raw_by, str) else "")[:200] or "fde"
    action = "fde.portal.publish"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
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
    actor_ctx = _actor_context(handler)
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
        actor_email = values["actor_email"].strip() or default_email
        if is_assess:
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
        actor="console-token",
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
    created_by = created_by_raw.strip() or "fde@local"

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
        actor="console-token",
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
    actor_email = actor_raw.strip() or "fde@local"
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
        actor="console-token",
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
    actor_email = actor_raw.strip() or "fde@local"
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
    payload = evidence.as_dict()
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "evidence_id": evidence_id[:120],
            "visibility": payload.get("visibility", ""),
        },
    )
    handler._send_json(200, {"evidence": payload})


# ================================================================ v0.2 FDE 领域写处理器


def _write_fde_error(handler: Any, exc: fde_writer_mod.FdeWriteError) -> None:
    status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
    handler._send_coded_error(status, exc.code, str(exc))


def serve_engagement_create(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements` —— 新建 Draft 态 Engagement（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.engagement.create"
    write_log = handler.app.get_write_log()
    eid_raw = str(data.get("engagement_id") or "")[:120]
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": eid_raw},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        res = fde_writer_mod.create_engagement(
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
        )
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": res["engagement"]["engagement_id"], "data_level": res["engagement"]["data_level"]},
    )
    handler._send_json(201, res)


def serve_engagement_activate(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/activate` —— D-003 准入校验并激活（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.engagement.activate"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        res = fde_writer_mod.activate_engagement(
            Path(handler.app.data_dir),
            engagement_id,
            nda_ref=data.get("nda_ref", ""),
            sow_ref=data.get("sow_ref", ""),
            client_dri=data.get("client_dri", ""),
            compliance_path=data.get("compliance_path", ""),
            actor=data.get("actor", "fde@local"),
        )
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "stage": res["engagement"]["stage"]},
    )
    handler._send_json(200, res)


def serve_ard_create(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/ards` —— 创建下一个版本 draft ARD（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.ard.create"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        ard = fde_writer_mod.create_ard(
            Path(handler.app.data_dir),
            engagement_id,
            problem=data.get("problem", ""),
            scope=data.get("scope", ""),
            non_goals=data.get("non_goals") or [],
            acceptance=data.get("acceptance") or [],
            assumptions=data.get("assumptions") or [],
        )
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "version": ard.version, "status": ard.status},
    )
    handler._send_json(201, {"ard": ard.as_dict()})


def serve_ard_lock(handler: Any, engagement_id: str, version_raw: str) -> None:
    """`POST /api/fde/engagements/{eid}/ards/{version}/lock` —— 锁定 ARD（v0.2）。"""
    action = "fde.ard.lock"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120], "version": version_raw[:40]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        version: int | None = None if version_raw == "latest" else int(version_raw)
    except ValueError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "invalid")
        handler._send_coded_error(400, "invalid", "version 必须是整数或 latest")
        return
    try:
        ard = fde_writer_mod.lock_ard(Path(handler.app.data_dir), engagement_id, version=version)
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "version": ard.version, "status": ard.status},
    )
    handler._send_json(200, {"ard": ard.as_dict()})


def serve_evidence_create(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/evidence` —— 登记内部 Evidence（默认 internal，v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.evidence.create"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        ev = fde_writer_mod.record_evidence(
            Path(handler.app.data_dir),
            engagement_id,
            evidence_id=data.get("evidence_id", ""),
            ac_ids=data.get("ac_ids") or [],
            kind=data.get("kind", ""),
            ref=data.get("ref", ""),
            sha256=data.get("sha256", ""),
            visibility="internal",  # 强制默认 internal，需在管理页显式切 client + release publish
        )
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "evidence_id": ev.evidence_id},
    )
    handler._send_json(201, {"evidence": ev.as_dict()})


def serve_evidence_invalidate(
    handler: Any,
    engagement_id: str,
    evidence_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/evidence/{evidence_id}/invalidate`（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.evidence.invalidate"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120], "evidence_id": evidence_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        ev = fde_writer_mod.invalidate_evidence(
            Path(handler.app.data_dir),
            engagement_id,
            evidence_id,
            invalidated_by=data.get("invalidated_by", "fde@local"),
            reason=data.get("reason", "invalidated"),
        )
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "evidence_id": ev.evidence_id},
    )
    handler._send_json(200, {"evidence": ev.as_dict()})


def serve_packet_upsert(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/packet` —— 组装 GoLivePacket（draft/ready，v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.packet.upsert"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        pkt = fde_writer_mod.upsert_packet(
            Path(handler.app.data_dir),
            engagement_id,
            evidence_ids=data.get("evidence_ids") or [],
            status=data.get("status", "ready"),
        )
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "status": pkt.status, "count": len(pkt.evidence_ids)},
    )
    handler._send_json(200, {"packet": pkt.as_dict()})


def serve_task_promote(
    handler: Any,
    engagement_id: str,
    task_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/tasks/{task_id}/promote` —— 将已完成任务转为内部证据（v0.2）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.task.promote"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120], "task_id": task_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        ev = fde_trace_mod.promote_task_to_evidence(
            Path(handler.app.data_dir),
            engagement_id,
            task_id,
            ac_ids=data.get("ac_ids"),
            kind=data.get("kind", "task_delivery"),
            evidence_id=data.get("evidence_id", ""),
        )
    except fde_writer_mod.FdeWriteError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        _write_fde_error(handler, exc)
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "task_id": task_id[:120], "evidence_id": ev.evidence_id},
    )
    handler._send_json(201, {"evidence": ev.as_dict()})


def serve_manifest_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/manifest` —— 保存 SolutionManifest（D-014/D-015/D-038）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.manifest.save"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        manifest = fde_manifest_mod.save_solution_manifest(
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
            updated_by=data.get("updated_by", "fde@local"),
        )
    except fde_manifest_mod.ManifestError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "version": manifest["version"],
            "tier": manifest["customization_tier"],
            "upgrade_supported": manifest["upgrade_supported"],
        },
    )
    handler._send_json(200, {"solution_manifest": manifest})


def serve_handover_bundle_export(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/handover-bundle` —— 导出离线交接归档 ZIP 包（v0.2-c）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    include_internal = bool(data.get("include_internal", False))
    action = "fde.handover.bundle.export"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    safe_eid = "".join(ch for ch in engagement_id if ch.isalnum() or ch in ("-", "_", "."))[:80] or "engagement"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_zip = Path(handler.app.data_dir) / "fde" / "exports" / safe_eid / f"{safe_eid}-handover-{stamp}.zip"
    try:
        bundle = fde_bundle_mod.export_handover_bundle(
            Path(handler.app.data_dir),
            engagement_id,
            out_zip,
            include_internal=include_internal,
        )
    except fde_bundle_mod.BundleError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "导出失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "file_count": bundle["file_count"],
            "bundle_sha256": bundle["bundle_sha256"][:16],
        },
    )
    handler._send_json(200, {"bundle": bundle})


def serve_legal_hold_update(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/legal-hold` —— 设置法务保全状态（D-047）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.lifecycle.legal_hold"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        hold = fde_lifecycle_ops_mod.set_legal_hold(
            Path(handler.app.data_dir),
            engagement_id,
            enabled=data.get("enabled"),
            reason=data.get("reason", ""),
            actor=data.get("actor", "fde@local"),
        )
    except fde_lifecycle_ops_mod.LifecycleError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "enabled": hold["enabled"]},
    )
    handler._send_json(200, {"legal_hold": hold})


def serve_template_extract(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/extract-template` —— 一键脱敏提取 pattern 模板（D-048/D-049）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    action = "fde.template.extract"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        res = fde_tpl_extract_mod.extract_and_save_pattern_template(
            Path(handler.app.data_dir),
            engagement_id,
            template_id=data.get("template_id", ""),
            name=data.get("name", ""),
            owner=data.get("owner", ""),
            version=data.get("version", "0.1.0"),
            verified_by=data.get("verified_by", "fde@local"),
        )
    except fde_tpl_extract_mod.TemplateExtractError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "template_id": res["saved"]["template_id"],
            "version": res["saved"]["version"],
            "level": "pattern",
        },
    )
    handler._send_json(201, res)


def serve_poc_contract_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/poc-contract` —— 创建/更新 POC Contract（D-043/D-044）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.poc_contract.save"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        poc = fde_poc_shadow_mod.save_poc_contract(
            Path(handler.app.data_dir),
            engagement_id,
            goal=data.get("goal", ""),
            falsification_criteria=data.get("falsification_criteria") or [],
            client_dri=data.get("client_dri", ""),
            fde_lead=data.get("fde_lead", "") or actor_ctx.email,
            start_date=data.get("start_date", ""),
            duration_days=data.get("duration_days", fde_poc_shadow_mod.DEFAULT_POC_MAX_DAYS),
            extension_approved_by=data.get("extension_approved_by", ""),
            extension_reason=data.get("extension_reason", ""),
        )
    except fde_poc_shadow_mod.PocShadowError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "duration_days": poc["duration_days"]},
    )
    handler._send_json(200, {"poc_contract": poc})


def serve_poc_contract_decide(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/poc-contract/decide` —— 联合落定 POC Go/No-Go。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.poc_contract.decide"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        poc = fde_poc_shadow_mod.decide_poc_contract(
            Path(handler.app.data_dir),
            engagement_id,
            decision=data.get("decision", ""),
            client_dri_signoff=data.get("client_dri_signoff", ""),
            fde_lead_signoff=data.get("fde_lead_signoff", "") or actor_ctx.email,
            decision_note=data.get("decision_note", ""),
        )
    except fde_poc_shadow_mod.PocShadowError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "decision": poc["decision"]},
    )
    handler._send_json(200, {"poc_contract": poc})


def serve_shadow_run_record(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/shadow-runs` —— 追加 ShadowRun 批次记录（D-006/D-046）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.shadow_run.record"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        rec = fde_poc_shadow_mod.record_shadow_run(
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
            operator=data.get("operator", "") or actor_ctx.email,
            canary_pct=data.get("canary_pct"),
            high_risk_irreversible=data.get("high_risk_irreversible", False),
            stop_conditions=data.get("stop_conditions"),
        )
    except fde_poc_shadow_mod.PocShadowError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "run_id": rec["run_id"], "verdict": rec["verdict"]},
    )
    handler._send_json(201, {"shadow_run": rec})


def serve_operators_list(handler: Any) -> None:
    """`GET /api/fde/operators` —— 只读返回团队命名操作员脱敏元数据（绝不含 token_hash）。"""
    rows = fde_team_auth_mod.list_operators(Path(handler.app.data_dir))
    handler._send_json(200, {"operators": rows})


def serve_operator_create(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/operators` —— 新增团队命名操作员（仅 fde_lead / tenant_admin 可操作）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.operator.create"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"operator_id": str(data.get("operator_id") or "")[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可管理团队操作员")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"operator_id": str(data.get("operator_id") or "")[:64]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        res = fde_team_auth_mod.create_operator(
            Path(handler.app.data_dir),
            operator_id=data.get("operator_id", ""),
            email=data.get("email", ""),
            name=data.get("name", ""),
            role=data.get("role", ""),
            engagement_scopes=data.get("engagement_scopes"),
        )
    except fde_team_auth_mod.TeamAuthError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    # 流水绝不记录明文 token，仅记录 operator_id 与 role
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"operator_id": res["operator"]["operator_id"], "role": res["operator"]["role"]},
    )
    handler._send_json(201, res)


def serve_operator_revoke(handler: Any, operator_id: str) -> None:
    """`POST /api/fde/operators/{operator_id}/revoke` —— 撤销团队操作员令牌（仅 fde_lead / tenant_admin）。"""
    actor_ctx = _actor_context(handler)
    action = "fde.operator.revoke"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"operator_id": operator_id[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可撤销团队操作员")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"operator_id": operator_id[:64]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        op = fde_team_auth_mod.revoke_operator(Path(handler.app.data_dir), operator_id)
    except fde_team_auth_mod.TeamAuthError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"operator_id": op["operator_id"], "revoked": bool(op["revoked_at"])},
    )
    handler._send_json(200, {"operator": op})


def serve_data_opportunity_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/data-opportunity` —— 保存 Data Opportunity Map（D-029）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.data_opportunity.save"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        res = fde_data_opp_mod.save_data_opportunity_map(
            Path(handler.app.data_dir),
            engagement_id,
            sources=data.get("sources", []),
            summary=data.get("summary", ""),
            assessed_by=data.get("assessed_by", "") or actor_ctx.email,
        )
    except fde_data_opp_mod.DataOpportunityError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "version": res["version"], "ready_for_ard": res["ready_for_ard"]},
    )
    handler._send_json(200, {"data_opportunity": res})


def serve_scorecard_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/scorecard` —— 保存七维记分卡与 Adoption/Operate 配置（D-035/D-033/D-037）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.scorecard.save"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        sc = fde_value_op_mod.save_scorecard(
            Path(handler.app.data_dir),
            engagement_id,
            dimensions=data.get("dimensions", {}),
            goodhart_guardrails=data.get("goodhart_guardrails", []),
            adoption_plan=data.get("adoption_plan", {}),
            operate_config=data.get("operate_config", {}),
            updated_by=data.get("updated_by", "") or actor_ctx.email,
        )
    except fde_value_op_mod.ValueOperateError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "average_score": sc["average_score"],
            "operate_readiness": sc["operate_readiness"],
        },
    )
    handler._send_json(200, {"scorecard": sc})


def serve_post_launch_review_record(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/post-launch-review` —— 追加 30/60/90 天运营复盘（D-035/D-037）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.post_launch_review.record"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        rec = fde_value_op_mod.record_post_launch_review(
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
            reviewer=data.get("reviewer", "") or actor_ctx.email,
        )
    except fde_value_op_mod.ValueOperateError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "review_id": rec["review_id"],
            "window": rec["window"],
            "decision": rec["decision"],
        },
    )
    handler._send_json(201, {"review": rec})


def serve_change_quota_renegotiate(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/change-quota/renegotiate` —— 记录 D-004 范围重谈并刷新基线。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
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
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        cfg = fde_quota_mod.record_quota_renegotiation(
            Path(handler.app.data_dir),
            engagement_id,
            baseline_points=data.get("baseline_points", 0),
            approved_by=data.get("approved_by", "") or actor_ctx.email,
            note=data.get("note", ""),
            max_change_ratio=data.get("max_change_ratio", fde_quota_mod.DEFAULT_MAX_CHANGE_RATIO),
        )
        quota = fde_quota_mod.evaluate_change_quota(
            Path(handler.app.data_dir), engagement_id, ac_total=cfg["baseline_points"],
        )
    except fde_quota_mod.QuotaRealismError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "baseline_points": cfg["baseline_points"]},
    )
    handler._send_json(200, {"change_quota": quota})


def serve_security_status(handler: Any) -> None:
    """`GET /api/fde/system/security-status` —— 脱敏私有化安全态势诊断（绝不回显任何秘密）。"""
    actor_ctx = _actor_context(handler)
    if os.environ.get(console_auth_mod.TOKEN_ENV, "").strip():
        token_source = "env"
    elif os.environ.get(console_auth_mod.TOKEN_FILE_ENV, "").strip():
        token_source = "secret_file"
    else:
        token_source = "local_file"

    schema_path = Path(__file__).resolve().parents[2] / "openspec" / "contracts" / "fde-api-v0.5.schema.json"
    schema_present = schema_path.is_file()
    schema_sha12 = ""
    if schema_present:
        try:
            schema_sha12 = hashlib.sha256(schema_path.read_bytes()).hexdigest()[:12]
        except OSError:
            schema_present = False

    handler._send_json(
        200,
        {
            "sso": fde_sso_mod.sso_status_summary(),
            "secret_provider": fde_secret_mod.provider_health_summary(),
            "token_source": token_source,
            "contract_schema": {
                "version": "v0.5",
                "present": schema_present,
                "sha256_prefix": schema_sha12,
            },
            "actor": {
                "operator_id": actor_ctx.operator_id,
                "role": actor_ctx.role,
                "auth_kind": actor_ctx.auth_kind,
                "engagement_scopes": list(actor_ctx.engagement_scopes),
            },
        },
    )


def serve_system_backup_drill(handler: Any) -> None:
    """`POST /api/fde/system/backup` —— 一致性备份并执行独立沙箱恢复演练（仅 fde_lead/tenant_admin）。"""
    actor_ctx = _actor_context(handler)
    action = "fde.system.backup_drill"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"scope": "system"},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可执行系统备份与恢复演练")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"scope": "system"},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data_dir = Path(handler.app.data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_zip = data_dir / "fde" / "backups" / f"bandi-backup-{stamp}.zip"
    sandbox = Path(tempfile.mkdtemp(prefix="bandi-drill-"))
    try:
        # 跳过已有的 backups 目录以免自递归嵌套：create_data_backup 只含 fde/portal，故先落到临时再挪入
        tmp_zip = sandbox.parent / f"bandi-backup-{stamp}-{os.getpid()}.zip"
        try:
            bk = fde_airgap_mod.create_data_backup(data_dir, tmp_zip)
            drill = fde_airgap_mod.verify_and_restore_drill(tmp_zip, sandbox / "restored")
            out_zip.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp_zip), str(out_zip))
        finally:
            if tmp_zip.exists():
                try:
                    tmp_zip.unlink()
                except OSError:
                    pass
    except fde_airgap_mod.AirgapOpsError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "备份或演练执行失败")
        return
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"filename": out_zip.name, "drill_passed": drill["drill_passed"], "files": bk["file_count"]},
    )
    handler._send_json(
        200,
        {
            "backup": {
                "filename": out_zip.name,
                "file_count": bk["file_count"],
                "bundle_sha256": bk["bundle_sha256"],
                "bytes": out_zip.stat().st_size,
            },
            "drill": {
                "drill_passed": drill["drill_passed"],
                "restored_engagements": drill["restored_engagements"],
                "corrupt_items": drill["corrupt_items"],
            },
        },
    )


def serve_agents_list(handler: Any) -> None:
    """`GET /api/fde/agents` —— 列出 D-022/D-024 五岗位 AI 员工卡与生命周期状态（只读）。"""
    payload = fde_agent_routing_mod.list_agent_cards(Path(handler.app.data_dir))
    handler._send_json(200, payload)


def serve_agent_register(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/agents` —— 注册新员工卡（仅 fde_lead/tenant_admin；初始强制 candidate）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.agent.register"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"agent_id": str(data.get("agent_id") or "")[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可注册 AI 员工卡")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"agent_id": str(data.get("agent_id") or "")[:64]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        card = fde_agent_routing_mod.register_agent_card(
            Path(handler.app.data_dir),
            agent_id=data.get("agent_id", ""),
            display_name=data.get("display_name", ""),
            model_family=data.get("model_family", ""),
            deployment=data.get("deployment", "cloud"),
            max_data_level=data.get("max_data_level", "L1"),
            capabilities=data.get("capabilities") or [],
            readonly_only=bool(data.get("readonly_only", False)),
            cost_tier=data.get("cost_tier", "medium"),
        )
    except fde_agent_routing_mod.AgentRoutingError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"agent_id": card["agent_id"], "status": card["status"]},
    )
    handler._send_json(201, {"agent": card})


def serve_agent_transition(handler: Any, agent_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/agents/{agent_id}/transition` —— 员工卡状态评测晋级/降级/退役（仅 lead/admin）。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_ctx = _actor_context(handler)
    action = "fde.agent.transition"
    write_log = handler.app.get_write_log()
    if not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"agent_id": agent_id[:64]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="lead_role_required",
        )
        handler._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可变更 AI 员工生命周期状态")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"agent_id": agent_id[:64]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        card = fde_agent_routing_mod.transition_agent_status(
            Path(handler.app.data_dir),
            agent_id,
            target_status=data.get("target_status", ""),
            actor=actor_ctx.email,
            reason=data.get("reason", ""),
            eval_suite_ref=data.get("eval_suite_ref", ""),
            pass_rate=data.get("pass_rate"),
            reviewed_by=data.get("reviewed_by", "") or actor_ctx.email,
        )
    except fde_agent_routing_mod.AgentRoutingError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", "写入失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"agent_id": card["agent_id"], "status": card["status"]},
    )
    handler._send_json(200, {"agent": card})


def serve_agent_route(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/agents/route` —— 按岗位、数据分级与跨家族硬门只读试算路由。"""
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    try:
        res = fde_agent_routing_mod.select_agent_for_role(
            Path(handler.app.data_dir),
            role=data.get("role", ""),
            data_level=data.get("data_level", "L3"),
            builder_model_family=data.get("builder_model_family", ""),
            exclude_families=data.get("exclude_families"),
            pinned_agent_id=data.get("pinned_agent_id", ""),
            prefer_low_cost=bool(data.get("prefer_low_cost", False)),
        )
    except fde_agent_routing_mod.AgentRoutingError as exc:
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(exc.code, 400), exc.code, str(exc))
        return
    handler._send_json(200, {"routing": res})


__all__ = [
    "FDE_DEFAULT_PORTAL_BASE_URL",
    "FDE_CR_HTTP_STATUS",
    "FDE_ADMIN_HTTP_STATUS",
    "FDE_WRITE_HTTP_STATUS",
    "FDE_TEMPLATE_HTTP_STATUS",
    "clean_portal_base_url",
    "handle_fde_get",
    "handle_fde_write",
]
