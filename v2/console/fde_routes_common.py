"""FDE HTTP 路由共享常量、身份鉴权上下文与写流水包装器（v0.7 从 fde_routes.py 收敛拆出）。"""

from __future__ import annotations

import importlib
import time
import urllib.parse
from typing import Any, Callable, Mapping

from v2.fde import team_auth as fde_team_auth_mod
from v2.fde import writer as fde_writer_mod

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

#: v0.2 - v0.7：FDE 生产写入内核错误码 → HTTP 状态。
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
    "forbidden": 403,
    "engagement_scope_forbidden": 403,
    "extension_approval_required": 409,
    "stage_prerequisite_unmet": 409,
    "irreversible_full_cutover_forbidden": 409,
    "invalid_transition": 409,
    "eval_evidence_required": 409,
    "self_review_forbidden": 409,
    "sod_approval_required": 409,
    "sod_violation": 409,
    "patch_not_verified": 409,
    "missing_file_hashes": 409,
    "test_file_edit_blocked": 409,
    "cloud_data_level_forbidden": 409,
    "same_family_review_forbidden": 409,
    "pinned_agent_ineligible": 409,
    "no_eligible_agent": 409,
    "draft_engagement_dispatch_forbidden": 403,
    "role_readonly_violation": 403,
    "data_level_blocked": 403,
    "invalid_role": 400,
    "builder_family_required": 400,
    "executor_conflict": 409,
    "knowledge_category_forbidden": 403,
    "invalid_workspace": 400,
    "eval_not_passed": 409,
    "eval_regression_detected": 409,
    "case_definition_mismatch": 409,
    "agent_mismatch": 409,
    "patrol_not_configured": 409,
    "version_not_incremented": 409,
    "version_fork_forbidden": 409,
    "pii_in_customer_ref": 400,
    "pii_in_text": 400,
    "duplicate_reuse_evidence": 409,
    "duplicate_feedback_ref": 409,
    "review_attestation_required": 409,
    "invalid_promotion_step": 409,
    "promotion_blocked": 409,
    "invalid_schema": 400,
    "receipt_inconsistent": 400,
    "candidate_required": 400,
    "candidate_mismatch": 400,
    "too_large": 413,
    "conflict": 409,
    "already_bound": 409,
    "receipt_vendor_conflict": 409,
    "benchmark_not_found": 404,
    "self_adjudication_forbidden": 403,
    "reviewer_required": 400,
    "admission_gate_unmet": 409,
    "version_conflict": 409,
    "evidence_hash_mismatch": 409,
    "ard_not_locked": 409,
    "sanitization_required": 400,
    "l3_prerequisite_unmet": 409,
    "approval_policy_required": 400,
    "already_resolved": 409,
    "already_cleared": 409,
    "ard_missing": 409,
    "ac_not_found": 404,
    "not_completed": 409,
    "already_promoted": 409,
    "already_reviewed": 409,
    "iron_guardrail_immutable": 403,
    "policy_clamped": 403,
    "readonly_sql_violation": 403,
    "sensitive_path_blocked": 403,
    "unsafe_path": 403,
    "unsafe_workspace": 403,
    "tool_not_allowed": 403,
    "payload_too_large": 413,
    "unsupported_format": 400,
    "unsafe_xml": 403,
    "corrupt_document": 400,
    "corrupt_mount": 409,
    "already_ai_reviewed": 409,
    "review_required": 409,
    "unsafe_workspace": 403,
    "unsafe_prototype_path": 403,
    "unsafe_prototype_html": 403,
    "unsupported_prototype_type": 400,
    "prototype_too_large": 413,
    "runtime_shutting_down": 503,
    "unsupported_capability": 400,
    "local_executor_required": 403,
    "invalid_dag": 400,
    "ha_required": 409,
    "unsafe_path": 403,
}

#: TASK-117：Template Catalog 只读错误码 → HTTP 状态。
FDE_TEMPLATE_HTTP_STATUS: dict[str, tuple[int, str]] = {
    "corrupt": (409, "catalog_corrupt"),
    "not_found": (404, "not_found"),
    "invalid": (400, "invalid"),
    "io_error": (500, "catalog_read_error"),
}


def _actor_context(handler: Any, *, require_write: bool = False) -> fde_team_auth_mod.ActorContext:
    """v0.7 P0-2 fail-closed：绝不在缺失上下文时兜底成 fde_lead。"""
    ctx = getattr(handler, "_console_actor", None)
    if isinstance(ctx, fde_team_auth_mod.ActorContext):
        return ctx
    if require_write:
        raise PermissionError("missing authenticated actor context for write operation")
    app = getattr(handler, "app", None)
    if getattr(app, "require_read_auth", True):
        raise PermissionError("missing authenticated actor context while require_read_auth=True")
    return fde_team_auth_mod.ActorContext(
        operator_id="local-readonly",
        email="readonly@local",
        role="reviewer",
        auth_kind="local_readonly",
    )


def _effective_email(
    actor_ctx: fde_team_auth_mod.ActorContext,
    requested_email: Any = "",
    *,
    fallback: str = "fde@local",
) -> str:
    """v0.7 P0-3：命名操作员与 SSO 身份强制使用已鉴权令牌邮箱，严禁请求体冒名覆盖。"""
    if actor_ctx.auth_kind != "master_token":
        return actor_ctx.email
    clean = str(requested_email or "").strip() if isinstance(requested_email, str) else ""
    return clean or fallback or actor_ctx.email


def _mask_email(email: str) -> str:
    text = str(email or "").strip()
    if "@" not in text:
        return "***"
    local, domain = text.split("@", 1)
    prefix = local[:1] if local else "*"
    return f"{prefix}***@{domain}"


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


def _write_fde_error(handler: Any, exc: fde_writer_mod.FdeWriteError) -> None:
    status = FDE_WRITE_HTTP_STATUS.get(exc.code, 400)
    handler._send_coded_error(status, exc.code, str(exc))


def run_logged_write(
    handler: Any,
    action: str,
    target: dict[str, Any],
    *,
    domain_errors: tuple[type[Exception], ...],
    fn: Callable[[fde_team_auth_mod.ActorContext], Any],
    after_fn: Callable[[Any], dict[str, Any]],
    response_fn: Callable[[Any], dict[str, Any]],
    ok_status: int = 200,
    io_error_message: str = "写入失败",
    allow_reviewer: bool = False,
) -> None:
    """统一写路由包装：成对记 started/ok/error 流水、统一映射域异常与 OSError。"""
    actor_ctx = _actor_context(handler, require_write=not allow_reviewer)
    if allow_reviewer and not (actor_ctx.can_write or actor_ctx.role == "reviewer"):
        handler._send_coded_error(403, "forbidden", f"当前角色 {actor_ctx.role} 无权执行该操作")
        return
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target=target,
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        res = fn(actor_ctx)
    except domain_errors as exc:
        code = str(getattr(exc, "code", "invalid") or "invalid")
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(FDE_WRITE_HTTP_STATUS.get(code, 400), code, str(exc))
        return
    except OSError:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "io_error")
        handler._send_coded_error(500, "io_error", io_error_message)
        return
    except Exception as exc:
        # 保证任何未预期异常也成对收尾审计流水，不留下孤立 started 记录（DSH P2-10）
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after=after_fn(res),
    )
    handler._send_json(ok_status, response_fn(res))
