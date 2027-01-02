"""Client Portal HTTP 层门面（v4.3.3 拆分为 http_read / http_write 子模块，100% 向后兼容）。

接入方式（在内部 token 闸之前分流）：
    handle_get(handler)              # GET  /api/portal/*
    handle_write(handler, method)    # POST/PUT/DELETE/PATCH /api/portal/*（本模块自己读 body）
    serve_static(handler, path)      # GET  /portal/、/portal/<path>
"""

from __future__ import annotations

import os
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Mapping

from . import approvals as portal_approvals
from . import auth as portal_auth
from . import change_requests as portal_cr
from . import clamd_scanner as portal_clamd_scanner
from . import http_read as portal_http_read
from . import http_support as portal_http_support
from . import http_write as portal_http_write
from . import mailer as portal_mailer
from . import otp as portal_otp
from . import scanner as portal_scanner
from . import snapshots as portal_snapshots
from . import uploads as portal_uploads
from .http_support import (
    API_PREFIX,
    COOKIE_PATH,
    CSRF_COOKIE,
    CSRF_HEADER,
    HttpError,
    SESSION_COOKIE,
    STATIC_TYPES as _STATIC_TYPES,
    _PATH_LABEL_MAX,
    clear_session_cookies as _clear_cookies,
    client_ip as _client_ip,
    cookie_header as _cookie_header,
    decode_static_segment as _decode_static_segment,
    drain_body as _drain_body,
    env_flag as _env_flag,
    is_https as _is_https,
    path_label as _path_label,
    read_cookie as _read_cookie,
    read_json_body as _read_json_body,
    respond as _respond,
    send_error as _error,
    send_json as _json,
    str_field as _str,
    user_agent as _user_agent,
)
from .models import PortalError, Session, SessionError
from v2.fde.lifecycle import lifecycle_for  # noqa: F401 - 历史公开兼容导出

# ---------------------------------------------------------------- 常量 / 可注入点

MAX_BODY_BYTES = 1024 * 1024
MAX_UPLOAD_BODY_BYTES = 40 * 1024 * 1024
MAX_UPLOAD_DECODED_BYTES = portal_uploads.MAX_UPLOAD_BYTES
COOKIE_MAX_AGE = int(portal_auth.SESSION_ABSOLUTE_DELTA.total_seconds())

REPO_ROOT = Path(__file__).resolve().parents[2]
PORTAL_DIST: Path = REPO_ROOT / "fde-portal" / "dist"
UPLOAD_SCANNER: Callable[[Path], Any] | None = None

_RECORD_EVENT = portal_auth.append_audit
_REQUEST_SCOPE = portal_auth.audit_request_context

# 向后兼容投影 helper 重导出
_display_names = portal_http_read.display_names
_approval_view = portal_http_read.approval_view
_ac_status = portal_http_read.ac_status
_ac_statuses = portal_http_read.ac_statuses
_go_live_view = portal_http_read.go_live_view
_upload_view = portal_http_read.upload_view
safe_download_name = portal_http_read.safe_download_name


def _self_mod() -> Any:
    return sys.modules[__name__]


def _set_cookies(handler: Any, session_token: str, csrf_token: str) -> list[tuple[str, str]]:
    max_age = int(portal_auth.effective_session_absolute_delta().total_seconds())
    return portal_http_support.set_session_cookies(
        handler, session_token, csrf_token, max_age=max_age
    )


# ---------------------------------------------------------------- 环境 / 配置


def smtp_ready() -> bool:
    """SMTP 是否就绪：由 PORTAL_SMTP_* 合法配置派生，缺/坏配置返回 False 不抛。"""
    return portal_mailer.configured_from_env()


def _data_dir(handler: Any) -> Path:
    return Path(handler.app.data_dir)


def _scanner(handler: Any) -> Callable[[Path], Any] | None:
    """解析本次上传使用的扫描器（任何配置问题 fail-closed 返回 None）。"""
    injected = getattr(handler.app, "portal_upload_scanner", None)
    if injected is not None:
        return injected
    if UPLOAD_SCANNER is not None:
        return UPLOAD_SCANNER
    try:
        config = portal_scanner.ScannerConfig.from_env()
    except portal_scanner.ScannerError:
        return portal_clamd_scanner.resolve_clamd_scanner_from_env()
    except Exception:  # noqa: BLE001 - 配置解析异常按未配置 fail-closed 处理
        return None
    if not config.is_configured():
        return None
    return portal_scanner.clamav_scanner(config)


def resolve_upload_scanner_for_app(app: Any) -> Callable[[Path], Any] | None:
    """供 ASGI 流式上传复用 _scanner 解析链。"""

    class _AppCarrier:
        __slots__ = ("app",)

        def __init__(self, target_app: Any) -> None:
            self.app = target_app

    return _scanner(_AppCarrier(app))


def _record(
    handler: Any,
    action: str,
    *,
    session: Session | None = None,
    engagement_id: str = "",
    actor_email: str = "",
    actor_role: str = "",
    object_type: str = "",
    object_id: str = "",
    result: str = "ok",
    detail: Mapping[str, Any] | None = None,
    strict: bool = False,
) -> None:
    if session is not None:
        engagement_id, actor_email, actor_role = session.engagement_id, session.email, session.role
    try:
        _RECORD_EVENT(
            _data_dir(handler),
            action=action,
            engagement_id=engagement_id,
            actor_email=actor_email,
            actor_role=actor_role,
            object_type=object_type,
            object_id=object_id,
            result=result,
            detail=dict(detail or {}),
        )
    except Exception:  # noqa: BLE001
        if strict:
            raise


# ---------------------------------------------------------------- 会话 / 鉴权


def session_view(session: Session) -> dict[str, Any]:
    """会话的客户可见字段（不含任何哈希）。"""
    return {
        "session_id": session.session_id,
        "email": session.email,
        "name": session.name,
        "role": session.role,
        "engagement_id": session.engagement_id,
        "approval_role": session.approval_role,
    }


def _authenticate(handler: Any) -> Session:
    token = _read_cookie(handler, SESSION_COOKIE)
    reason = "missing"
    if token:
        try:
            return portal_auth.authenticate_session(_data_dir(handler), token)
        except SessionError as exc:
            reason = str(exc.code or "invalid")
    _record(
        handler,
        "portal_auth_failed",
        result="unauthenticated",
        object_type="session",
        detail={
            "method": str(getattr(handler, "command", "") or ""),
            "path": _path_label(handler),
            "reason": reason,
        },
    )
    raise HttpError(401, "unauthenticated", "未登录或会话已失效")


def _require_csrf(handler: Any, session: Session) -> None:
    header = handler.headers.get(CSRF_HEADER) or ""
    if not portal_auth.verify_csrf(session, header):
        _record(
            handler,
            "portal_csrf_failed",
            session=session,
            result="csrf_failed",
            object_type="session",
            object_id=session.session_id,
            detail={
                "method": str(getattr(handler, "command", "") or ""),
                "path": _path_label(handler),
                "header_present": bool(header),
            },
        )
        raise HttpError(403, "csrf_failed", "CSRF 校验失败")


def _check_engagement(session: Session, requested: Any) -> None:
    if requested is None or requested == "":
        return
    if str(requested) != session.engagement_id:
        raise HttpError(403, "engagement_forbidden", "无权访问该 Engagement")


def _query_engagement(query: Mapping[str, list[str]]) -> str:
    values = query.get("engagement_id") or []
    return values[0] if values else ""


# ---------------------------------------------------------------- 内核错误映射

_CR_STATUS = {
    "forbidden": 403,
    "self_approval_forbidden": 403,
    "not_found": 404,
    "already_decided": 409,
    "invalid_state": 409,
    "wrong_step": 409,
    "same_email": 409,
    "standard_not_preauthorized": 409,
    "invalid": 400,
    "decision_invalid": 400,
    "risk_tier_invalid": 400,
    "corrupt": 500,
}
_APPROVAL_STATUS = {
    "forbidden": 403,
    "approval_role_invalid": 403,
    "solo_signoff_forbidden": 403,
    "ac_not_found": 404,
    "ac_not_all_approved": 409,
    "wrong_step": 409,
    "already_rejected": 409,
    "already_approved": 409,
    "same_email": 409,
    "honesty_ack_required": 409,
    "invalid": 400,
    "decision_invalid": 400,
    "signature_meaning_invalid": 400,
    "comment_required": 400,
    "event_log_error": 503,
}
_UPLOAD_STATUS = {
    "not_found": 404,
    "not_clean": 409,
    "too_large": 413,
    "corrupt": 500,
}


_ACCOUNT_STATUS = {
    "not_found": 404,
    "revoked": 401,
    "reauth_required": 403,
    "self_issue_forbidden": 403,
    "dual_custody_required": 403,
    "invalid_credentials": 401,
    "totp_required": 401,
    "totp_invalid": 401,
    "totp_not_enrolled": 400,
    "locked": 429,
    "used": 409,
    "superseded": 409,
    "mismatch": 409,
    "expired": 409,
    "conflict": 409,
    "weak_password": 400,
    "invalid": 400,
}
_MILESTONE_STATUS = {
    "forbidden": 403,
    "not_found": 404,
    "already_decided": 409,
    "conflict": 409,
    "comment_required": 400,
    "decision_invalid": 400,
    "invalid": 400,
    "corrupt": 500,
}
_PROTOTYPE_STATUS = {
    "not_found": 404,
    "already_exists": 409,
    "too_large": 413,
    "unsafe_content": 400,
    "invalid": 400,
    "corrupt": 500,
}


def _map_kernel_error(exc: PortalError) -> HttpError:
    from . import accounts as portal_accounts
    from . import milestones as portal_milestones
    from . import prototypes as portal_prototypes

    code = str(exc.code or "error")
    message = str(exc)
    if isinstance(exc, portal_snapshots.SnapshotStale):
        return HttpError(409, "snapshot_stale", message)
    if isinstance(exc, portal_snapshots.SnapshotError):
        return HttpError(404 if code in ("not_found", "engagement_missing") else 500, code, message)
    if isinstance(exc, portal_otp.OtpError):
        if code == "rate_limited":
            return HttpError(429, "otp_rate_limited", message)
        return HttpError(400, f"otp_{code}", message)
    if isinstance(exc, portal_accounts.AccountError):
        return HttpError(_ACCOUNT_STATUS.get(code, 400), code, message)
    if isinstance(exc, portal_milestones.MilestoneError):
        return HttpError(_MILESTONE_STATUS.get(code, 400), code, message)
    if isinstance(exc, portal_prototypes.PrototypeError):
        return HttpError(_PROTOTYPE_STATUS.get(code, 400), code, message)
    if isinstance(exc, portal_cr.ChangeRequestError):
        return HttpError(_CR_STATUS.get(code, 400), code, message)
    if isinstance(exc, portal_approvals.ApprovalError):
        return HttpError(_APPROVAL_STATUS.get(code, 400), code, message)
    if isinstance(exc, portal_uploads.UploadError):
        return HttpError(_UPLOAD_STATUS.get(code, 400), code, message)
    return HttpError(400, code, message)


# ---------------------------------------------------------------- 公开入口（委托 http_read / http_write / http_support）


def engagement_view(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    return portal_http_read.build_engagement_view(_self_mod(), data_dir, engagement_id)


def attestation_view(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    return portal_http_read.build_attestation_view(data_dir, engagement_id)


def handle_get(handler: Any) -> None:
    """`GET /api/portal/*` 入口。"""
    parsed = urllib.parse.urlsplit(handler.path)
    parts = [p for p in parsed.path[len(API_PREFIX):].split("/") if p]
    query = urllib.parse.parse_qs(parsed.query)
    with _REQUEST_SCOPE(_client_ip(handler), _user_agent(handler)):
        try:
            portal_http_read.dispatch_get(_self_mod(), handler, parts, query)
        except HttpError as exc:
            _error(handler, exc.status, exc.code, str(exc))
        except PortalError as exc:
            err = _map_kernel_error(exc)
            _error(handler, err.status, err.code, str(err))
        except Exception as exc:  # noqa: BLE001 - 兜底：不吐栈、不泄内部细节
            from v2.fde import security_primitives as _sp

            err_id = _sp.log_sanitized_internal_error("portal.get", exc, path=parsed.path)
            _error(handler, 500, "internal_error", f"Portal 内部错误：{type(exc).__name__} ({err_id})")


def handle_write(handler: Any, method: str) -> None:
    """`POST|PUT|DELETE|PATCH /api/portal/*` 入口（自己读 body，不经过内部 token 闸）。"""
    parsed = urllib.parse.urlsplit(handler.path)
    parts = [p for p in parsed.path[len(API_PREFIX):].split("/") if p]
    with _REQUEST_SCOPE(_client_ip(handler), _user_agent(handler)):
        try:
            portal_http_write.dispatch_write(_self_mod(), handler, method, parts)
        except HttpError as exc:
            close = exc.close or exc.status in (411, 413, 429)
            if close:
                handler.close_connection = True
            _error(handler, exc.status, exc.code, str(exc), close=close, headers=exc.headers or None)
        except PortalError as exc:
            err = _map_kernel_error(exc)
            _error(handler, err.status, err.code, str(err))
        except Exception as exc:  # noqa: BLE001 - 兜底：不吐栈、不泄内部细节
            from v2.fde import security_primitives as _sp

            err_id = _sp.log_sanitized_internal_error("portal.write", exc, path=parsed.path)
            _error(handler, 500, "internal_error", f"Portal 内部错误：{type(exc).__name__} ({err_id})")


def serve_static(handler: Any, path: str) -> None:
    """`/portal/` 静态资源服务与 `/portal/healthz`、`/portal/readyz` 探针。"""
    app = getattr(handler, "app", None)
    data_dir = Path(app.data_dir) if app is not None and getattr(app, "data_dir", None) is not None else None
    portal_dist = Path(PORTAL_DIST)
    if not (portal_dist / "index.html").is_file():
        env_pdist = str(os.environ.get("BANDI_PORTAL_DIST") or "").strip()
        env_root = str(os.environ.get("BANDI_REPO_ROOT") or "").strip()
        if env_pdist:
            portal_dist = Path(env_pdist)
        elif env_root:
            portal_dist = Path(env_root) / "fde-portal" / "dist"
    portal_http_support.serve_portal_static(
        handler,
        path,
        portal_dist=portal_dist,
        data_dir=data_dir,
    )


def is_portal_api(path: str) -> bool:
    return path == API_PREFIX or path.startswith(API_PREFIX + "/")


def is_portal_static(path: str) -> bool:
    return path == "/portal" or path.startswith("/portal/")


__all__ = [
    "SESSION_COOKIE",
    "CSRF_COOKIE",
    "CSRF_HEADER",
    "COOKIE_PATH",
    "PORTAL_DIST",
    "UPLOAD_SCANNER",
    "HttpError",
    "handle_get",
    "handle_write",
    "serve_static",
    "is_portal_api",
    "is_portal_static",
    "engagement_view",
    "attestation_view",
    "session_view",
    "safe_download_name",
    "smtp_ready",
]
