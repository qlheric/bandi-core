"""原生 FastAPI 路由共享依赖（鉴权、速率限制、RBAC、Scope 隔离、写审计与安全响应头）。"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
import time
from typing import Any, Callable, Mapping

import anyio
from fastapi import Request
from fastapi.responses import JSONResponse

from v2.console import auth as auth_mod
from v2.fde import browser_auth as browser_auth_mod
from v2.fde import http_app as fde_http_app
from v2.fde import rate_limit as rate_limit_mod
from v2.fde import sso_oidc as sso_oidc_mod
from v2.fde import team_auth as team_auth_mod

# 按既有 R2 命名纪律动态加载写流水模块
_WRITE_LOG_MODULE = importlib.import_module("v2.console.audit")


class NativeHttpError(Exception):
    """原生 FastAPI 路由结构化错误（统一输出 `{"error": {"code": ..., "message": ...}}`）。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.extra_headers = dict(extra_headers or {})
        super().__init__(message)


def get_fde_app(request: Request) -> fde_http_app.FdeApp:
    return request.app.state.fde_app


def get_runtime_state(request: Request) -> Any:
    return request.app.state.runtime_state


def client_ip_of(request: Request) -> str:
    return str(request.client.host) if request.client and request.client.host else "unknown"


def security_headers(
    request: Request,
    *,
    extra_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
        "X-FDE-Server-Build": fde_http_app.FDE_SERVER_BUILD,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    rt = getattr(request.app.state, "runtime_state", None)
    if getattr(rt, "draining", False):
        headers["Connection"] = "close"
    if extra_headers:
        headers.update(extra_headers)
    return headers


def record_http_metric(request: Request, status_code: int) -> None:
    app_ref = getattr(request.app.state, "fde_app", None)
    reg = getattr(app_ref, "metrics_registry", None)
    if reg is not None:
        reg.record(request.method, int(status_code))


def fde_json_response(
    request: Request,
    status_code: int,
    payload: Mapping[str, Any],
    *,
    extra_headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    record_http_metric(request, status_code)
    return JSONResponse(
        status_code=int(status_code),
        content=dict(payload),
        headers=security_headers(request, extra_headers=extra_headers),
    )


def fde_error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    extra_headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    return fde_json_response(
        request,
        status_code,
        {"error": {"code": str(code), "message": str(message)}},
        extra_headers=extra_headers,
    )


def _resolve_actor_sync(
    app: fde_http_app.FdeApp,
    headers: Any,
    *,
    require_csrf: bool = False,
) -> team_auth_mod.ActorContext | None:
    provided = str(headers.get(auth_mod.TOKEN_HEADER) or "").strip()
    actor = team_auth_mod.resolve_console_actor(app.data_dir, provided, app.get_token())
    if actor is not None:
        return actor
    sso_actor = sso_oidc_mod.resolve_sso_actor(headers)
    if sso_actor is not None:
        return sso_actor
    return browser_auth_mod.resolve_browser_session(
        app.data_dir,
        headers,
        require_csrf=require_csrf,
    )


def _check_auth_rate_limit_sync(app: fde_http_app.FdeApp, ip_label: str, scope: str = "fde_auth") -> tuple[bool, int]:
    return rate_limit_mod.get_auth_limiter().check(scope, ip_label, data_dir=app.data_dir)


async def resolve_read_actor(request: Request) -> team_auth_mod.ActorContext:
    """FastAPI 读鉴权依赖（与 FdeHandler._check_read_token + _actor_context 100% 对齐）。"""
    app = get_fde_app(request)
    if not app.require_read_auth:
        actor = await anyio.to_thread.run_sync(
            lambda: _resolve_actor_sync(app, request.headers, require_csrf=False)
        )
        if actor is not None:
            return actor
        return team_auth_mod.ActorContext(
            operator_id="local-readonly",
            email="readonly@local",
            role="reviewer",
            auth_kind="local_readonly",
        )

    ip_label = client_ip_of(request)
    allowed, retry_after = await anyio.to_thread.run_sync(
        lambda: _check_auth_rate_limit_sync(app, ip_label, "fde_auth")
    )
    if not allowed:
        raise NativeHttpError(
            429,
            "rate_limited",
            f"认证失败次数过多，请 {retry_after} 秒后再试。",
            extra_headers={"Retry-After": str(retry_after)},
        )

    actor = await anyio.to_thread.run_sync(
        lambda: _resolve_actor_sync(app, request.headers, require_csrf=False)
    )
    if actor is not None:
        return actor

    def _record_denied() -> None:
        rate_limit_mod.get_auth_limiter().record_failure("fde_auth", ip_label, data_dir=app.data_dir)
        app.get_write_log().append(
            "read.denied",
            actor="anonymous",
            target={"method": request.method, "path": str(request.url.path)},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="token 缺失或不对",
        )

    await anyio.to_thread.run_sync(_record_denied)
    raise NativeHttpError(401, "unauthorized", "缺少或错误的 X-Console-Token。")


async def resolve_write_actor(
    request: Request,
    *,
    require_lead: bool = False,
) -> team_auth_mod.ActorContext:
    """FastAPI 写鉴权依赖（含 CSRF、速率限制、角色 RBAC 与审计记账）。"""
    app = get_fde_app(request)
    ip_label = client_ip_of(request)
    allowed, retry_after = await anyio.to_thread.run_sync(
        lambda: _check_auth_rate_limit_sync(app, ip_label, "fde_auth")
    )
    if not allowed:
        raise NativeHttpError(
            429,
            "rate_limited",
            f"认证失败次数过多，请 {retry_after} 秒后再试。",
            extra_headers={"Retry-After": str(retry_after)},
        )

    actor = await anyio.to_thread.run_sync(
        lambda: _resolve_actor_sync(app, request.headers, require_csrf=True)
    )
    if actor is None:
        def _record_unauth() -> None:
            rate_limit_mod.get_auth_limiter().record_failure("fde_auth", ip_label, data_dir=app.data_dir)
            app.get_write_log().append(
                "write.denied",
                actor="anonymous",
                target={"method": request.method, "path": str(request.url.path)},
                result=_WRITE_LOG_MODULE.RESULT_DENIED,
                error="token 缺失或不对",
            )

        await anyio.to_thread.run_sync(_record_unauth)
        raise NativeHttpError(401, "unauthorized", "缺少或错误的 X-Console-Token。")

    if not actor.can_write:
        await anyio.to_thread.run_sync(
            lambda: app.get_write_log().append(
                "write.denied",
                actor=actor.actor_label,
                target={"method": request.method, "path": str(request.url.path)},
                result=_WRITE_LOG_MODULE.RESULT_DENIED,
                error="role_forbidden",
            )
        )
        raise NativeHttpError(
            403,
            "forbidden",
            f"当前角色 {actor.role} 仅允许只读访问，禁止写操作。",
        )

    if require_lead and not actor.can_emergency_lead:
        await anyio.to_thread.run_sync(
            lambda: app.get_write_log().append(
                "write.denied",
                actor=actor.actor_label,
                target={"method": request.method, "path": str(request.url.path)},
                result=_WRITE_LOG_MODULE.RESULT_DENIED,
                error="lead_role_required",
            )
        )
        raise NativeHttpError(403, "forbidden", "仅 fde_lead / tenant_admin 可执行该操作")

    return actor


def check_engagement_scope(actor: team_auth_mod.ActorContext, engagement_id: str) -> None:
    if not actor.allows_engagement(engagement_id):
        raise NativeHttpError(
            403,
            "engagement_scope_forbidden",
            f"当前操作员无权访问该 Engagement：{engagement_id}",
        )


def authenticated_actor_identity(actor: team_auth_mod.ActorContext) -> str:
    email = str(getattr(actor, "email", "") or "").strip()
    if email:
        return email
    return str(getattr(actor, "actor_label", "") or "master-token").strip() or "master-token"


async def read_json_body_bounded(request: Request, *, max_bytes: int = 1024 * 1024) -> dict[str, Any]:
    raw_cl = str(request.headers.get("content-length") or "").strip()
    if raw_cl:
        try:
            if int(raw_cl) > max_bytes:
                raise NativeHttpError(413, "payload_too_large", f"请求体超过上限 {max_bytes} 字节")
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise NativeHttpError(413, "payload_too_large", f"请求体超过上限 {max_bytes} 字节")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def finish_write_log_sync(
    app: fde_http_app.FdeApp,
    entry_id: str,
    action: str,
    actor: team_auth_mod.ActorContext,
    started: float,
    result: str,
    error: str | None,
    *,
    after: Mapping[str, Any] | None = None,
) -> None:
    duration_ms = int((time.monotonic() - started) * 1000)
    app.get_write_log().append(
        action,
        actor=actor.actor_label or "console-token",
        target={},
        after=after,
        result=result,
        error=error,
        duration_ms=duration_ms,
        entry_id=entry_id,
    )


def run_sync_handler(
    fn: Callable[[], Any],
) -> Any:
    return anyio.to_thread.run_sync(fn)


__all__ = [
    "_WRITE_LOG_MODULE",
    "NativeHttpError",
    "authenticated_actor_identity",
    "check_engagement_scope",
    "client_ip_of",
    "fde_error_response",
    "fde_json_response",
    "finish_write_log_sync",
    "get_fde_app",
    "get_runtime_state",
    "read_json_body_bounded",
    "record_http_metric",
    "resolve_read_actor",
    "resolve_write_actor",
    "run_sync_handler",
    "security_headers",
]
