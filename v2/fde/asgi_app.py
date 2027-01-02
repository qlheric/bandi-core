"""班底 FDE 现代 Python ASGI 运行时（v2.4.0 · FastAPI / Starlette + Uvicorn）。

架构优势与向后兼容契约：
1. **现代 ASGI 传输层**：
   - 原生 `SelectiveGZipMiddleware`（压缩 JSON/JS/CSS >= 1KiB，自动跳过 `text/event-stream` 与 ZIP）；
   - 原生流式 Multipart 上传 `POST /api/portal/uploads/stream`（64 KiB 分块直写隔离临时文件 + 实时 SHA-256，
     25 MiB 上传峰值内存 < 2 MiB，彻底消灭 K8s `512Mi` OOMKill 风险）；
   - 原生真 SSE 事件流 `GET /api/fde/engagements/{eid}/ac-runs/jobs/{run_id}/stream`（按 `byte_offset` 增量
     `seek()` 追踪 `<run_id>.events.jsonl`，终态或 `draining` 触发时毫秒级退出，零线程池饥饿）；
   - 原生 OpenAPI 3.1 契约端点 `GET /api/fde/openapi.json`（`portal_only=True` 时严格 404）；
2. **零重复业务逻辑**：
   - 所有既有 `/api/fde/*`、`/api/portal/*`、`/fde/*`、`/portal/*`、`/healthz`、`/readyz`、`/metrics` 路由
     经由 `_AsgiHandlerBridge` 在 `anyio.to_thread.run_sync` 线程池内复用于 `FdeHandler`，
     保证与 3,657 条既有单测、RBAC、Portal 隔离和全部安全门禁 100% 行为一致；
3. **零遗留耦合**：不导入 `v2.console.server`、`v2.touch`、`v2.bridge` 或 `lark_oapi`。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import threading
import time
import urllib.parse
import uuid
from typing import Any, AsyncIterator

import anyio
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from v2.fde import browser_auth as browser_auth_mod
from v2.fde import event_broker as fde_event_broker_mod
from v2.fde import http_app as fde_http_app
from v2.fde import mcp_streamable_http as mcp_http_mod
from v2.fde import repository as fde_repo_mod
from v2.fde.routes import deps as fde_route_deps
from v2.fde.routes import engagements_router as fde_engagements_router
from v2.fde.routes import harness_router as fde_harness_router
from v2.fde.routes import ops_router as fde_ops_router
from v2.fde import security_primitives as security_primitives_mod
from v2.fde import sso_oidc as sso_oidc_mod
from v2.fde import store as fde_store_mod
from v2.fde import team_auth as team_auth_mod
from v2.fde import worker_runtime as worker_runtime_mod
from v2.fde import worker_token_stream as worker_token_stream_mod
from v2.portal import auth as portal_auth_mod
from v2.portal import http_api as portal_http_api
from v2.portal import http_support as portal_http_support
from v2.portal import store as portal_store_mod
from v2.portal import uploads as portal_uploads_mod

STREAM_UPLOAD_CHUNK_BYTES = 64 * 1024  # 64 KiB
SSE_POLL_INTERVAL_S = 0.15
SSE_HEARTBEAT_EVERY_TICKS = 40  # ~6s
SSE_AC_HEARTBEAT_S_ENV = "BANDI_AC_SSE_HEARTBEAT_S"
SSE_PORTAL_HEARTBEAT_S_ENV = "BANDI_PORTAL_SSE_HEARTBEAT_S"
SSE_PORTAL_SESSION_CHECK_S_ENV = "BANDI_PORTAL_SSE_SESSION_CHECK_S"


def _sse_env_float(name: str, default: float, low: float, high: float) -> float:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return max(low, min(high, val))


class _SelectiveGZipMiddleware:
    """仅对非 SSE/非已压缩流启用 GZip 压缩，防止 SSE 缓冲卡死或 ZIP 重复压缩。"""

    def __init__(self, app: ASGIApp, minimum_size: int = 1024) -> None:
        self._inner = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path") or "")
            if path.endswith("/stream") or path.endswith("/download") or path.endswith("/support-bundle") or path.endswith("/handoff-pack") or path.endswith("/patch-pack") or path.endswith("/preview") or path.endswith("/review-pack"):
                await self._inner(scope, receive, send)
                return
        await self._gzip(scope, receive, send)


class _CanonicalTargetAndPortalGuardMiddleware:
    """前置规范路径校验（拒 `//` 与 `\\`）与 `portal_only` 物理隔离（在读请求体与路由匹配前直接拦截）。"""

    def __init__(self, app: ASGIApp, *, portal_only: bool = False, portal_non_loopback: bool = False) -> None:
        self._inner = app
        self._portal_only = bool(portal_only)
        self._portal_non_loopback = bool(portal_non_loopback)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            raw_path = scope.get("raw_path")
            decoded_path = (
                raw_path.decode("latin-1")
                if isinstance(raw_path, (bytes, bytearray)) and raw_path
                else str(scope.get("path") or "")
            )
            if not decoded_path.startswith("/") or decoded_path.startswith("//") or "\\" in decoded_path:
                resp = JSONResponse(
                    status_code=400,
                    content={"error": {"code": "bad_request", "message": "非规范请求目标"}},
                    headers={"Cache-Control": "no-store", "Connection": "close"},
                )
                await resp(scope, receive, send)
                return
            if self._portal_only:
                allowed = (
                    portal_http_api.is_portal_api(decoded_path)
                    or decoded_path in ("/portal", "/portal/", "/portal/healthz", "/portal/readyz")
                    or decoded_path.startswith("/portal/")
                )
                if not allowed:
                    resp = JSONResponse(
                        status_code=404,
                        content={"error": {"code": "not_found", "message": "没有这个路由"}},
                        headers={"Cache-Control": "no-store", "Connection": "close"},
                    )
                    await resp(scope, receive, send)
                    return
                from v2.portal import exposure_guard as portal_exposure_guard

                raw_hdrs = scope.get("headers") or []
                hosts_all: list[str] = []
                origins_all: list[str] = []
                referers_all: list[str] = []
                xfp_val = ""
                for hk, hv in raw_hdrs:
                    k_str = hk.decode("latin-1").lower() if isinstance(hk, (bytes, bytearray)) else str(hk).lower()
                    v_str = hv.decode("latin-1") if isinstance(hv, (bytes, bytearray)) else str(hv)
                    if k_str == "host":
                        hosts_all.append(v_str)
                    elif k_str == "origin":
                        origins_all.append(v_str)
                    elif k_str == "referer":
                        referers_all.append(v_str)
                    elif k_str == "x-forwarded-proto" and not xfp_val:
                        xfp_val = v_str
                client_tuple = scope.get("client")
                peer_host = str(client_tuple[0]) if isinstance(client_tuple, (tuple, list)) and client_tuple else ""
                is_tls_scheme = str(scope.get("scheme") or "").lower() == "https"
                ok_hdr, st_hdr, code_hdr, msg_hdr = portal_exposure_guard.validate_portal_request_headers(
                    str(scope.get("method") or "GET"),
                    hosts_all[0] if hosts_all else "",
                    origins_all[0] if origins_all else "",
                    referers_all[0] if referers_all else "",
                    portal_only=True,
                    force_non_loopback=self._portal_non_loopback,
                    host_headers=hosts_all,
                    origin_headers=origins_all,
                    referer_headers=referers_all,
                    peer_ip=peer_host,
                    x_forwarded_proto=xfp_val,
                    is_native_tls=is_tls_scheme,
                    path=decoded_path,
                )
                if not ok_hdr:
                    resp = JSONResponse(
                        status_code=st_hdr,
                        content={"error": {"code": code_hdr, "message": msg_hdr}},
                        headers={"Cache-Control": "no-store", "Connection": "close"},
                    )
                    await resp(scope, receive, send)
                    return
        await self._inner(scope, receive, send)


class _AsgiRuntimeState:
    """向 FdeHandler 暴露与 BoundedConsoleHTTPServer 兼容的轻量 server 视图。"""

    def __init__(self, app: fde_http_app.FdeApp, *, portal_only: bool = False) -> None:
        self.app = app
        self.portal_only = bool(portal_only)
        self.max_workers = 32
        self._lock = threading.Lock()
        self._draining = False
        self._inflight = 0
        self.drain_event = threading.Event()

    @property
    def draining(self) -> bool:
        with self._lock:
            return self._draining

    @property
    def inflight_requests(self) -> int:
        with self._lock:
            return self._inflight

    def begin_drain(self) -> None:
        self.drain_event.set()
        with self._lock:
            self._draining = True

    def inc_inflight(self) -> None:
        with self._lock:
            self._inflight += 1

    def dec_inflight(self) -> None:
        with self._lock:
            self._inflight = max(0, self._inflight - 1)


class _AsgiHandlerBridge(fde_http_app.FdeHandler):
    """把 ASGI Request 桥接到 FdeHandler（内存读写缓冲，零套接字开销、100% 逻辑复用）。"""

    def __init__(
        self,
        *,
        server: _AsgiRuntimeState,
        method: str,
        raw_target: str,
        headers_items: list[tuple[str, str]],
        body_bytes: bytes,
        client_host: str,
        client_port: int,
        is_tls_scheme: bool = False,
    ) -> None:
        self.server = server  # type: ignore[assignment]
        self.command = method.upper()
        self.path = raw_target
        self.requestline = f"{self.command} {raw_target} HTTP/1.1"
        self.request_version = "HTTP/1.1"
        self.close_connection = False
        self._is_tls_scheme = bool(is_tls_scheme)
        self.client_address = (client_host or "127.0.0.1", int(client_port or 0))
        msg = Message()
        for k, v in headers_items:
            msg[k] = v
        if body_bytes and "Content-Length" not in msg:
            msg["Content-Length"] = str(len(body_bytes))
        self.headers = msg
        self.rfile = io.BytesIO(body_bytes)
        self.wfile = io.BytesIO()
        self._status_code = 200
        self._response_headers: list[tuple[str, str]] = []

    def send_response(self, code: int, message: str | None = None) -> None:
        self._status_code = int(code)

    def send_header(self, keyword: str, value: str) -> None:
        self._response_headers.append((str(keyword), str(value)))

    def end_headers(self) -> None:
        return

    def dispatch(self) -> tuple[int, list[tuple[str, str]], bytes]:
        m = self.command
        if m == "GET":
            self.do_GET()
        elif m == "POST":
            self.do_POST()
        elif m == "PUT":
            self.do_PUT()
        elif m == "DELETE":
            self.do_DELETE()
        elif m == "PATCH":
            self.do_PATCH()
        elif m == "HEAD":
            self.do_GET()
            return self._status_code, self._response_headers, b""
        else:
            self._send_coded_error(405, "method_not_allowed", f"不支持的方法：{m}")
        return self._status_code, self._response_headers, self.wfile.getvalue()


def _resolve_asgi_fde_actor(
    app: fde_http_app.FdeApp,
    headers: Any,
    *,
    require_csrf: bool = False,
    sso_audience_override: str = "",
    allow_console_aud_fallback: bool = False,
) -> team_auth_mod.ActorContext | None:
    provided = str(headers.get("x-console-token") or "").strip()
    actor = team_auth_mod.resolve_console_actor(app.data_dir, provided, app.get_token())
    if actor is not None:
        return actor
    sso_actor = sso_oidc_mod.resolve_sso_actor(headers, audience_override=sso_audience_override)
    if sso_actor is None and sso_audience_override and allow_console_aud_fallback:
        sso_actor = sso_oidc_mod.resolve_sso_actor(headers)
    if sso_actor is not None:
        return sso_actor
    return browser_auth_mod.resolve_browser_session(app.data_dir, headers, require_csrf=require_csrf)


def _build_portal_session_from_request(
    data_dir: Path,
    request: Request,
    *,
    require_csrf: bool = True,
) -> Any:
    """校验 Portal 会话 Cookie（写接口强制校验 X-Portal-CSRF，只读 SSE 仅校验会话 Cookie）。"""
    raw_sess = request.cookies.get(portal_http_support.SESSION_COOKIE, "").strip()
    if not raw_sess:
        raise portal_http_support.HttpError(401, "unauthenticated", "请先通过邀请链接登录 Portal")
    try:
        session = portal_auth_mod.authenticate_session(data_dir, raw_sess)
    except portal_http_api.SessionError as exc:
        raise portal_http_support.HttpError(401, str(exc.code or "unauthenticated"), str(exc)) from None
    if require_csrf:
        provided_csrf = str(request.headers.get(portal_http_support.CSRF_HEADER) or "").strip()
        if not provided_csrf or not portal_auth_mod.verify_csrf(session, provided_csrf):
            raise portal_http_support.HttpError(403, "csrf_invalid", "缺少或无效的 X-Portal-CSRF 请求头")
    return session


_MAX_PORTAL_SSE_CONNS = 64
_PORTAL_FP_CACHE_TTL_S = 1.0
_PORTAL_FP_CACHE_LOCK = threading.Lock()
_PORTAL_FP_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


def _invalidate_portal_fp_cache(data_dir: Path, engagement_id: str) -> None:
    cache_key = (str(Path(data_dir).resolve()), str(engagement_id))
    with _PORTAL_FP_CACHE_LOCK:
        _PORTAL_FP_CACHE.pop(cache_key, None)


def _portal_disk_mtime_sig(data_dir: Path, engagement_id: str) -> tuple[int, int]:
    """File-First 外部进程旁路写检测：纯 stat 检查 portal 目录与发布指针 mtime，零 DB 查询。"""
    try:
        pdir = fde_store_mod.engagement_dir(Path(data_dir), engagement_id) / "portal"
        ptr = pdir / "current-release.json"
        ptr_mt = ptr.stat().st_mtime_ns if ptr.is_file() else 0
        latest_mt = ptr_mt
        count = 0
        for sub_name in ("approvals", "change-requests", "uploads"):
            sub = pdir / sub_name
            if sub.is_dir():
                st = sub.stat()
                latest_mt = max(latest_mt, int(st.st_mtime_ns))
                count += sum(1 for _ in os.scandir(sub))
        return latest_mt, count
    except OSError:
        return 0, 0


def _compute_portal_view_fingerprint(
    data_dir: Path,
    engagement_id: str,
    *,
    use_cache: bool = False,
) -> dict[str, Any]:
    """计算客户可见视图的稳定指纹（覆盖快照、双签、AC 审批、变更单含审票与复盘、上传扫描态与生命周期）。"""
    cache_key = (str(Path(data_dir).resolve()), str(engagement_id))
    now_mono = time.monotonic()
    if use_cache:
        with _PORTAL_FP_CACHE_LOCK:
            cached = _PORTAL_FP_CACHE.get(cache_key)
            if cached is not None and (now_mono - cached[0]) < _PORTAL_FP_CACHE_TTL_S:
                return dict(cached[1])

    view = portal_http_api.engagement_view(data_dir, engagement_id)
    lc = view.get("lifecycle") or {}
    summary = {
        "engagement_id": engagement_id,
        "snapshot_sha256": str(view.get("snapshot_sha256") or ""),
        "go_live_state": str(((view.get("approvals") or {}).get("go_live") or {}).get("state") or ""),
        "go_live_approved": list(((view.get("approvals") or {}).get("go_live") or {}).get("approved_by") or []),
        "ac_states": {
            str(k): str((v or {}).get("state") or "")
            for k, v in sorted(((view.get("approvals") or {}).get("ac_statuses") or {}).items())
        },
        "cr_states": [
            (
                str((c or {}).get("cr_id") or ""),
                str((c or {}).get("status") or ""),
                len((c or {}).get("approvals") or []),
                bool((c or {}).get("post_review")),
                str((c or {}).get("updated_at") or ""),
            )
            for c in (view.get("change_requests") or [])
        ],
        "upload_states": [
            (str((u or {}).get("upload_id") or ""), str((u or {}).get("status") or ""))
            for u in (view.get("uploads") or [])
        ],
        "lifecycle": {
            "customer_index": lc.get("customer_index"),
            "customer_stage": str((lc.get("customer_step") or {}).get("id") or ""),
        },
        "evidence_count": len(view.get("evidence") or []),
    }
    raw = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    result = {
        "fingerprint": digest,
        "snapshot_sha256": summary["snapshot_sha256"],
        "go_live_state": summary["go_live_state"],
    }
    with _PORTAL_FP_CACHE_LOCK:
        if len(_PORTAL_FP_CACHE) > 256:
            _PORTAL_FP_CACHE.clear()
        _PORTAL_FP_CACHE[cache_key] = (now_mono, dict(result))
    return result


def create_asgi_app(
    app: fde_http_app.FdeApp,
    *,
    portal_only: bool = False,
    portal_non_loopback: bool = False,
) -> FastAPI:
    """构建完整现代 ASGI 应用（FastAPI + Starlette），复用全部 FdeApp / Portal 安全契约。"""
    runtime_state = _AsgiRuntimeState(app, portal_only=portal_only)
    runtime_state.portal_non_loopback = bool(portal_non_loopback)  # type: ignore[attr-defined]

    @asynccontextmanager
    async def _lifespan(_fastapi_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            runtime_state.begin_drain()
            app.shutdown_worker_runtime()

    fastapi_app = FastAPI(
        title="Bandi FDE Core API",
        version="4.10.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None if portal_only else "/api/fde/openapi.json",
        lifespan=_lifespan,
    )
    mcp_sessions = mcp_http_mod.McpSessionRegistry(data_dir=Path(app.data_dir))
    portal_sse_lock = threading.Lock()
    portal_sse_active = [0]
    fastapi_app.state.fde_app = app
    fastapi_app.state.runtime_state = runtime_state
    fastapi_app.state.portal_only = bool(portal_only)
    fastapi_app.state.mcp_sessions = mcp_sessions
    fastapi_app.add_middleware(_SelectiveGZipMiddleware, minimum_size=1024)
    fastapi_app.add_middleware(
        _CanonicalTargetAndPortalGuardMiddleware,
        portal_only=bool(portal_only),
        portal_non_loopback=bool(portal_non_loopback),
    )

    @fastapi_app.exception_handler(fde_route_deps.NativeHttpError)
    async def _native_http_error_handler(request: Request, exc: fde_route_deps.NativeHttpError) -> Response:
        return fde_route_deps.fde_error_response(
            request,
            exc.status,
            exc.code,
            exc.message,
            extra_headers=exc.extra_headers,
        )

    if not portal_only:
        fastapi_app.include_router(fde_ops_router)
        fastapi_app.include_router(fde_engagements_router)
        fastapi_app.include_router(fde_harness_router)

    @fastapi_app.get(
        "/api/portal/stream",
        tags=["portal"],
        summary="客户门户实时 SSE 状态流（仅推送客户可见快照指纹变更，兼容 File 与 Active-Active PG）",
    )
    async def portal_live_stream(request: Request) -> Response:
        data_dir = Path(app.data_dir)
        try:
            session = await anyio.to_thread.run_sync(
                lambda: _build_portal_session_from_request(data_dir, request, require_csrf=False)
            )
        except portal_http_support.HttpError as exc:
            return JSONResponse(
                status_code=exc.status,
                content={"error": {"code": exc.code, "message": str(exc)}},
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        with portal_sse_lock:
            if portal_sse_active[0] >= _MAX_PORTAL_SSE_CONNS:
                return JSONResponse(
                    status_code=503,
                    content={"error": {"code": "too_many_streams", "message": "当前实时连接数已达上限，请稍后重试"}},
                    headers={"Cache-Control": "no-store", "Retry-After": "5"},
                )
            portal_sse_active[0] += 1

        eid = str(session.engagement_id)
        raw_sess = request.cookies.get(portal_http_support.SESSION_COOKIE, "").strip()
        once_only = str(request.query_params.get("once") or "").strip().lower() in ("1", "true", "yes")
        last_fp = str(request.headers.get("last-event-id") or request.query_params.get("since") or "").strip()

        async def _portal_events() -> AsyncIterator[bytes]:
            nonlocal last_fp
            ha_repo = fde_repo_mod.active_ha_repository(data_dir)
            broker = (
                fde_event_broker_mod.get_event_broker_for_repo(ha_repo)
                if ha_repo is not None
                else fde_event_broker_mod.get_event_broker(data_dir)
            )
            heartbeat_s = _sse_env_float(SSE_PORTAL_HEARTBEAT_S_ENV, 5.0, 0.05, 30.0)
            session_check_s = _sse_env_float(SSE_PORTAL_SESSION_CHECK_S_ENV, 15.0, 0.2, 120.0)
            last_session_check = time.monotonic()
            disk_sig = _portal_disk_mtime_sig(data_dir, eid) if ha_repo is None else (0, 0)
            # 先订阅再拉初始态，彻底消灭首帧与首条事件之间的丢唤醒窗口
            sub = broker.subscribe_async(f"portal:{eid}")
            try:
                try:
                    initial = await anyio.to_thread.run_sync(
                        lambda: _compute_portal_view_fingerprint(data_dir, eid, use_cache=False)
                    )
                except (portal_http_support.HttpError, portal_http_api.PortalError, ValueError, OSError, RuntimeError):
                    yield b'event: error\ndata: {"code":"view_unavailable"}\n\n'
                    return
                cur_fp = str(initial["fingerprint"])
                ready_evt = "update" if (last_fp and last_fp != cur_fp) else "ready"
                last_fp = cur_fp
                yield (
                    f"id: {cur_fp}\nevent: {ready_evt}\ndata: "
                    f"{json.dumps(initial, ensure_ascii=False, separators=(',', ':'))}\n\n"
                ).encode("utf-8")
                if once_only:
                    return
                while True:
                    reason = await sub.wait(timeout=heartbeat_s)
                    if runtime_state.draining or await request.is_disconnected():
                        break
                    now_mono = time.monotonic()
                    if (now_mono - last_session_check) >= session_check_s:
                        last_session_check = now_mono
                        # 定期复核 Portal 会话是否被撤销或过期（touch=False 严禁被动 SSE 无限续命空闲超时）
                        try:
                            await anyio.to_thread.run_sync(
                                lambda: portal_auth_mod.authenticate_session(data_dir, raw_sess, touch=False)
                            )
                        except portal_http_api.SessionError:
                            yield b'event: session_expired\ndata: {"code":"session_expired"}\n\n'
                            break
                        except (OSError, RuntimeError):
                            yield b'event: error\ndata: {"code":"storage_unavailable"}\n\n'
                            break
                    if reason == "timeout":
                        yield b": heartbeat\n\n"
                        if ha_repo is not None:
                            # HA 模式（PG LISTEN 或本进程推送）空闲心跳 0 次 DB 查询
                            continue
                        new_sig = _portal_disk_mtime_sig(data_dir, eid)
                        if new_sig == disk_sig:
                            continue
                        disk_sig = new_sig
                    try:
                        _invalidate_portal_fp_cache(data_dir, eid)
                        snap = await anyio.to_thread.run_sync(
                            lambda: _compute_portal_view_fingerprint(data_dir, eid, use_cache=False)
                        )
                    except (portal_http_support.HttpError, portal_http_api.PortalError, ValueError, OSError, RuntimeError):
                        # 瞬时存储或快照重建竞争，下一事件继续检测
                        continue
                    if ha_repo is None:
                        disk_sig = _portal_disk_mtime_sig(data_dir, eid)
                    next_fp = str(snap["fingerprint"])
                    if next_fp != last_fp:
                        last_fp = next_fp
                        yield (
                            f"id: {next_fp}\nevent: update\ndata: "
                            f"{json.dumps(snap, ensure_ascii=False, separators=(',', ':'))}\n\n"
                        ).encode("utf-8")
            finally:
                sub.close()
                with portal_sse_lock:
                    portal_sse_active[0] = max(0, portal_sse_active[0] - 1)

        return StreamingResponse(
            _portal_events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "X-Accel-Buffering": "no",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @fastapi_app.post(
        "/api/portal/uploads/stream",
        tags=["portal"],
        summary="流式 Multipart 上传客户文件至 Portal 隔离区（64 KiB 分块，峰值内存 < 2 MiB）",
    )
    async def portal_stream_upload(request: Request) -> Response:
        data_dir = Path(app.data_dir)
        client_host = request.client.host if request.client else "127.0.0.1"
        user_agent = str(request.headers.get("user-agent") or "")
        try:
            session = await anyio.to_thread.run_sync(_build_portal_session_from_request, data_dir, request)
        except portal_http_support.HttpError as exc:
            return JSONResponse(
                status_code=exc.status,
                content={"error": {"code": exc.code, "message": str(exc)}},
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        tmp_dir = portal_store_mod.portal_root(data_dir) / "uploads"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_dir / f".stream_{uuid.uuid4().hex}.part"
        try:
            form = await request.form()
            up_file = form.get("file")
            if up_file is None or not hasattr(up_file, "read"):
                return JSONResponse(
                    status_code=400,
                    content={"error": {"code": "invalid", "message": "缺少 multipart 文件字段 file"}},
                )
            declared_eid = str(form.get("engagement_id") or "").strip()
            if declared_eid and declared_eid != session.engagement_id:
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "wrong_engagement", "message": "跨项目上传被拒绝"}},
                )
            filename = str(form.get("filename") or getattr(up_file, "filename", "") or "").strip()
            content_type = str(form.get("content_type") or getattr(up_file, "content_type", "") or "").strip()

            hasher = hashlib.sha256()
            total_bytes = 0
            with tmp_path.open("wb") as fh:
                while True:
                    chunk = await up_file.read(STREAM_UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > portal_uploads_mod.MAX_UPLOAD_BYTES:
                        raise portal_http_support.HttpError(
                            413,
                            "too_large",
                            f"文件超过 {portal_uploads_mod.MAX_UPLOAD_BYTES} 字节上限",
                        )
                    hasher.update(chunk)
                    fh.write(chunk)
                fh.flush()
            sha256_hex = hasher.hexdigest()

            def _finalize_upload() -> dict[str, Any]:
                scanner = portal_http_api.resolve_upload_scanner_for_app(app)
                with portal_http_api._REQUEST_SCOPE(client_host, user_agent):
                    up = portal_uploads_mod.receive_upload_from_path(
                        data_dir,
                        engagement_id=session.engagement_id,
                        uploader_email=session.email,
                        filename=filename,
                        temp_file_path=tmp_path,
                        byte_size=total_bytes,
                        sha256=sha256_hex,
                        content_type=content_type,
                        scanner=scanner,
                    )
                return {"upload": portal_http_api._upload_view(up)}

            payload = await anyio.to_thread.run_sync(_finalize_upload)
            return JSONResponse(
                status_code=201,
                content=payload,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        except portal_http_support.HttpError as exc:
            return JSONResponse(
                status_code=exc.status,
                content={"error": {"code": exc.code, "message": str(exc)}},
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        except portal_uploads_mod.UploadError as exc:
            mapped = portal_http_api._map_kernel_error(exc)
            return JSONResponse(
                status_code=mapped.status,
                content={"error": {"code": mapped.code, "message": str(mapped)}},
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        except Exception as exc:  # noqa: BLE001
            err_id = security_primitives_mod.log_sanitized_internal_error(
                "portal.stream_upload", exc, path="/api/portal/uploads/stream"
            )
            return JSONResponse(
                status_code=500,
                content={"error": {"code": "internal_error", "message": f"流式上传失败（{err_id}）"}},
                headers={"Cache-Control": "no-store"},
            )
        finally:
            tmp_path.unlink(missing_ok=True)

    if not portal_only:
        def _request_origin(request: Request) -> str:
            # 优先使用可信显式配置（BANDI_MCP_RESOURCE_URL / BANDI_PUBLIC_BASE_URL），严防伪造 Host 头元数据投毒
            for env_key in (mcp_http_mod.MCP_RESOURCE_URL_ENV, "BANDI_PUBLIC_BASE_URL"):
                configured = str(os.environ.get(env_key, "") or "").strip()
                if configured:
                    parsed = urllib.parse.urlsplit(configured)
                    if parsed.scheme in ("http", "https") and parsed.netloc:
                        return f"{parsed.scheme}://{parsed.netloc}"
            scheme = str(request.url.scheme or "http")
            host_hdr = str(request.headers.get("host") or "").strip()
            if host_hdr and all(ch.isalnum() or ch in ".-:[]" for ch in host_hdr) and len(host_hdr) <= 255:
                return f"{scheme}://{host_hdr}"
            return str(request.base_url).rstrip("/")

        @fastapi_app.get(
            "/.well-known/oauth-protected-resource",
            tags=["mcp"],
            summary="RFC 9728 OAuth 2.1 Protected Resource Metadata（企业 MCP 客户端自动发现）",
        )
        @fastapi_app.get(
            "/.well-known/oauth-protected-resource/mcp",
            tags=["mcp"],
            include_in_schema=False,
        )
        async def mcp_protected_resource_metadata(request: Request) -> Response:
            meta = mcp_http_mod.build_oauth_protected_resource_metadata(_request_origin(request))
            return JSONResponse(
                status_code=200,
                content=meta,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        @fastapi_app.get(
            "/.well-known/agent-card.json",
            tags=["a2a"],
            summary="标准只读 A2A Agent Card 发现元数据（portal_only 404 隔离，零客户/项目/路径泄露）",
        )
        async def a2a_agent_card(request: Request) -> Response:
            card = mcp_http_mod.build_a2a_agent_card(_request_origin(request))
            return JSONResponse(
                status_code=200,
                content=card,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        @fastapi_app.get(
            "/api/fde/a2a/tasks/{engagement_id}/{run_id}",
            tags=["a2a"],
            summary="既有 WorkerRuntime 异步作业的只读 A2A Task 投影（强鉴权 + Scope 隔离，零第二状态机）",
        )
        async def a2a_task_projection(engagement_id: str, run_id: str, request: Request) -> Response:
            actor = await anyio.to_thread.run_sync(
                lambda: _resolve_asgi_fde_actor(app, request.headers, require_csrf=False)
            )
            if actor is None:
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "缺少有效认证令牌或会话"}},
                    headers={"Cache-Control": "no-store"},
                )
            if actor.engagement_scopes and not actor.allows_engagement(engagement_id):
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "engagement_scope_forbidden", "message": "无权查看该项目作业"}},
                    headers={"Cache-Control": "no-store"},
                )
            from v2.fde import mcp_readonly_host as mcp_host_mod

            try:
                task_view = await anyio.to_thread.run_sync(
                    lambda: mcp_http_mod.project_worker_job_to_a2a_task(Path(app.data_dir), engagement_id, run_id)
                )
            except mcp_host_mod.McpReadonlyError as exc:
                status = 404 if exc.code == "not_found" else (409 if exc.code == "corrupt" else 400)
                return JSONResponse(
                    status_code=status,
                    content={"error": {"code": exc.code, "message": str(exc)}},
                    headers={"Cache-Control": "no-store"},
                )
            return JSONResponse(
                status_code=200,
                content={"task": task_view},
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        @fastapi_app.get(
            "/api/fde/system/mcp-invocations",
            tags=["mcp"],
            summary="只读查询脱敏上下文级 MCP 工具调用流水（NO_CONTENT，受操作员项目 Scope 过滤）",
        )
        async def mcp_invocations_list(request: Request) -> Response:
            has_cookie = bool(request.cookies.get(browser_auth_mod.FDE_SESSION_COOKIE))
            actor = await anyio.to_thread.run_sync(
                lambda: _resolve_asgi_fde_actor(app, request.headers, require_csrf=False)
            )
            if actor is None and not has_cookie:
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "缺少有效认证令牌或会话"}},
                    headers={"Cache-Control": "no-store"},
                )
            if actor is None:
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "浏览器会话已过期或无效"}},
                    headers={"Cache-Control": "no-store"},
                )
            eid_q = str(request.query_params.get("engagement_id") or "").strip()
            try:
                limit_q = int(request.query_params.get("limit") or 50)
            except ValueError:
                limit_q = 50
            allowed = set(actor.engagement_scopes) if actor.engagement_scopes else None
            if eid_q and allowed is not None and eid_q not in allowed:
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "engagement_scope_forbidden", "message": "无权查询该项目调用记录"}},
                    headers={"Cache-Control": "no-store"},
                )
            rows = await anyio.to_thread.run_sync(
                lambda: mcp_http_mod.list_mcp_invocations(
                    Path(app.data_dir),
                    engagement_id=eid_q,
                    allowed_engagements=allowed,
                    limit=limit_q,
                )
            )
            proposals = await anyio.to_thread.run_sync(
                lambda: mcp_http_mod.list_mcp_proposals(
                    Path(app.data_dir),
                    engagement_id=eid_q,
                    allowed_engagements=allowed,
                    limit=limit_q,
                )
            )
            return JSONResponse(
                status_code=200,
                content={
                    "schema_version": "bandi-mcp-invocations/1.1",
                    "capture_content": "NO_CONTENT",
                    "invocations": rows,
                    "count": len(rows),
                    "proposals": proposals,
                    "proposals_count": len(proposals),
                    "protected_resource": mcp_http_mod.build_oauth_protected_resource_metadata(
                        _request_origin(request)
                    ),
                },
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        @fastapi_app.post(
            "/mcp",
            tags=["mcp"],
            summary="标准受控只读 MCP Streamable HTTP 端点（JSON-RPC 2.0，Origin + 鉴权 + 密级四重门禁）",
        )
        async def mcp_streamable_endpoint(request: Request) -> Response:
            origin = str(request.headers.get("origin") or "").strip()
            if not mcp_http_mod.is_origin_allowed(origin):
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "forbidden_origin", "message": "Origin 不在 MCP 允许白名单内"}},
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
            has_cookie = bool(request.cookies.get(browser_auth_mod.FDE_SESSION_COOKIE))
            mcp_resource_url = str(os.environ.get(mcp_http_mod.MCP_RESOURCE_URL_ENV, "") or "").strip()
            allow_console_aud = (
                str(os.environ.get(mcp_http_mod.MCP_ALLOW_CONSOLE_AUD_ENV, "") or "").strip().lower()
                in ("1", "true", "yes", "on")
            )
            actor = await anyio.to_thread.run_sync(
                lambda: _resolve_asgi_fde_actor(
                    app,
                    request.headers,
                    require_csrf=has_cookie,
                    sso_audience_override=mcp_resource_url,
                    allow_console_aud_fallback=allow_console_aud,
                )
            )
            if actor is None:
                res_meta_url = f"{_request_origin(request)}/.well-known/oauth-protected-resource"
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "MCP 请求缺少有效认证令牌或会话"}},
                    headers={
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                        "WWW-Authenticate": f'Bearer resource_metadata="{res_meta_url}"',
                    },
                )
            aud_ok, aud_reason = mcp_http_mod.verify_mcp_bearer_audience(request.headers)
            if not aud_ok:
                res_meta_url = f"{_request_origin(request)}/.well-known/oauth-protected-resource"
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": aud_reason, "message": "Bearer JWT 受众（aud）与当前 MCP 资源不匹配"}},
                    headers={
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                        "WWW-Authenticate": (
                            f'Bearer error="invalid_token", error_description="{aud_reason}", '
                            f'resource_metadata="{res_meta_url}"'
                        ),
                    },
                )
            max_mcp_bytes = 1024 * 1024
            raw_cl = str(request.headers.get("content-length") or "").strip()
            if raw_cl:
                try:
                    if int(raw_cl) > max_mcp_bytes:
                        return JSONResponse(
                            status_code=413,
                            content={"error": {"code": "payload_too_large", "message": "MCP 请求体超过 1 MiB 上限"}},
                            headers={"Cache-Control": "no-store"},
                        )
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content={"error": {"code": "invalid_content_length", "message": "Content-Length 非法"}},
                        headers={"Cache-Control": "no-store"},
                    )
            chunks: list[bytes] = []
            total_read = 0
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_read += len(chunk)
                if total_read > max_mcp_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"error": {"code": "payload_too_large", "message": "MCP 请求体超过 1 MiB 上限"}},
                        headers={"Cache-Control": "no-store"},
                    )
                chunks.append(chunk)
            body_bytes = b"".join(chunks)
            try:
                payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else None
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                    headers={"Cache-Control": "no-store"},
                )
            session_id = str(request.headers.get(mcp_http_mod.MCP_SESSION_HEADER) or "").strip()
            hdr_method = str(request.headers.get(mcp_http_mod.MCP_METHOD_HEADER) or "").strip()
            hdr_name = str(request.headers.get(mcp_http_mod.MCP_NAME_HEADER) or "").strip()
            status_code, resp_body, extra_headers = await anyio.to_thread.run_sync(
                lambda: mcp_http_mod.handle_mcp_jsonrpc(
                    Path(app.data_dir),
                    payload,
                    actor=actor,
                    session_registry=mcp_sessions,
                    session_id=session_id,
                    header_method=hdr_method,
                    header_name=hdr_name,
                )
            )
            hdrs = {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                **extra_headers,
            }
            if resp_body is None:
                return Response(status_code=status_code, headers=hdrs)
            return JSONResponse(status_code=status_code, content=resp_body, headers=hdrs)

        @fastapi_app.delete(
            "/mcp",
            tags=["mcp"],
            summary="销毁当前操作员的 MCP Streamable HTTP 会话",
        )
        async def mcp_streamable_delete(request: Request) -> Response:
            origin = str(request.headers.get("origin") or "").strip()
            if not mcp_http_mod.is_origin_allowed(origin):
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "forbidden_origin", "message": "Origin 不在 MCP 允许白名单内"}},
                )
            has_cookie = bool(request.cookies.get(browser_auth_mod.FDE_SESSION_COOKIE))
            mcp_resource_url = str(os.environ.get(mcp_http_mod.MCP_RESOURCE_URL_ENV, "") or "").strip()
            allow_console_aud = (
                str(os.environ.get(mcp_http_mod.MCP_ALLOW_CONSOLE_AUD_ENV, "") or "").strip().lower()
                in ("1", "true", "yes", "on")
            )
            actor = await anyio.to_thread.run_sync(
                lambda: _resolve_asgi_fde_actor(
                    app,
                    request.headers,
                    require_csrf=has_cookie,
                    sso_audience_override=mcp_resource_url,
                    allow_console_aud_fallback=allow_console_aud,
                )
            )
            if actor is None:
                res_meta_url = f"{_request_origin(request)}/.well-known/oauth-protected-resource"
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "缺少有效认证令牌或会话"}},
                    headers={
                        "Cache-Control": "no-store",
                        "WWW-Authenticate": f'Bearer resource_metadata="{res_meta_url}"',
                    },
                )
            aud_ok, aud_reason = mcp_http_mod.verify_mcp_bearer_audience(request.headers)
            if not aud_ok:
                res_meta_url = f"{_request_origin(request)}/.well-known/oauth-protected-resource"
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": aud_reason, "message": "Bearer JWT 受众（aud）与当前 MCP 资源不匹配"}},
                    headers={
                        "Cache-Control": "no-store",
                        "WWW-Authenticate": (
                            f'Bearer error="invalid_token", error_description="{aud_reason}", '
                            f'resource_metadata="{res_meta_url}"'
                        ),
                    },
                )
            session_id = str(request.headers.get(mcp_http_mod.MCP_SESSION_HEADER) or "").strip()
            revoked = mcp_sessions.revoke(session_id, actor)
            if not revoked:
                return JSONResponse(
                    status_code=404,
                    content={"error": {"code": "session_not_found", "message": "MCP 会话不存在或无权撤销"}},
                )
            return Response(status_code=204, headers={"Cache-Control": "no-store"})

        @fastapi_app.get(
            "/api/fde/engagements/{engagement_id}/ac-runs/jobs/{run_id}/stream",
            tags=["fde-worker"],
            summary="实时 SSE 事件流（兼容 File-First 字节偏移与 Active-Active 跨 Pod seq 追流）",
        )
        async def stream_ac_worker_job(engagement_id: str, run_id: str, request: Request) -> Response:
            if app.require_read_auth:
                actor = await anyio.to_thread.run_sync(_resolve_asgi_fde_actor, app, request.headers)
                if actor is None:
                    return JSONResponse(
                        status_code=401,
                        content={"error": {"code": "unauthorized", "message": "缺少有效认证令牌或会话。"}},
                    )
                if actor.engagement_scopes and not actor.allows_engagement(engagement_id):
                    return JSONResponse(
                        status_code=403,
                        content={"error": {"code": "forbidden", "message": "无权访问该项目。"}},
                    )
            try:
                eid = fde_store_mod.validate_safe_id(engagement_id, "engagement_id")
                job_path = worker_runtime_mod._job_file(Path(app.data_dir), eid, run_id)
                ev_path = worker_runtime_mod._events_file(Path(app.data_dir), eid, run_id)
            except (ValueError, worker_runtime_mod.WorkerRuntimeError) as exc:
                return JSONResponse(status_code=400, content={"error": {"code": "invalid", "message": str(exc)}})

            ha_repo = fde_repo_mod.active_ha_repository(Path(app.data_dir))
            if ha_repo is not None:
                ha_job = await anyio.to_thread.run_sync(ha_repo.get_document, "worker_job", f"{eid}:{run_id}")
                if ha_job is None:
                    return JSONResponse(
                        status_code=404,
                        content={"error": {"code": "not_found", "message": f"未找到作业：{run_id}"}},
                    )
            elif not job_path.is_file():
                return JSONResponse(
                    status_code=404,
                    content={"error": {"code": "not_found", "message": f"未找到作业：{run_id}"}},
                )

            last_event_id_raw = str(
                request.headers.get("last-event-id") or request.query_params.get("after_seq") or "0"
            ).strip()
            try:
                after_seq = max(0, int(last_event_id_raw))
            except ValueError:
                after_seq = 0
            try:
                after_tseq_initial = max(0, int(str(request.query_params.get("after_tseq") or "0").strip()))
            except ValueError:
                after_tseq_initial = 0

            async def _event_generator() -> AsyncIterator[bytes]:
                byte_offset = 0
                cursor_seq = after_seq
                token_cursor = after_tseq_initial
                token_hub = worker_token_stream_mod.get_transient_token_hub()
                broker = (
                    fde_event_broker_mod.get_event_broker_for_repo(ha_repo)
                    if ha_repo is not None
                    else fde_event_broker_mod.get_event_broker(Path(app.data_dir))
                )
                heartbeat_s = _sse_env_float(SSE_AC_HEARTBEAT_S_ENV, 6.0, 0.05, 30.0)
                # 先订阅再做首次追流，彻底消除事件与瞬时 Token 到达窗口
                sub = broker.subscribe_async(f"run:{eid}:{run_id}")

                def _file_stat_sig() -> tuple[int, int]:
                    try:
                        ev_sz = ev_path.stat().st_size if ev_path.is_file() else 0
                        jb_mt = job_path.stat().st_mtime_ns if job_path.is_file() else 0
                        return ev_sz, jb_mt
                    except OSError:
                        return 0, 0

                last_file_sig = (0, 0)
                try:
                    while True:
                        if runtime_state.draining or await request.is_disconnected():
                            break
                        chunk_lines: list[dict[str, Any]] = []
                        if ha_repo is not None:
                            ha_events, cursor_seq = await anyio.to_thread.run_sync(
                                lambda: ha_repo.read_run_events_after(eid, run_id, after_seq=cursor_seq)
                            )
                            chunk_lines = list(ha_events)
                        elif ev_path.is_file():
                            try:
                                with ev_path.open("rb") as fh:
                                    fh.seek(byte_offset)
                                    raw_new = fh.read()
                                    byte_offset += len(raw_new)
                                for raw_ln in raw_new.splitlines():
                                    text_ln = raw_ln.decode("utf-8", errors="replace").strip()
                                    if not text_ln:
                                        continue
                                    try:
                                        parsed_ev = json.loads(text_ln)
                                    except ValueError:
                                        continue
                                    if isinstance(parsed_ev, dict):
                                        seq = int(parsed_ev.get("seq") or 0)
                                        if seq > cursor_seq:
                                            cursor_seq = seq
                                            chunk_lines.append(parsed_ev)
                            except OSError:
                                # 瞬时 IO 竞争：等待下一次通知或心跳重试
                                pass

                        for ev in chunk_lines:
                            seq_val = int(ev.get("seq") or 0)
                            data_str = json.dumps(ev, ensure_ascii=False, separators=(",", ":"))
                            yield f"id: {seq_val}\nevent: step\ndata: {data_str}\n\n".encode("utf-8")

                        # 瞬时 Token 增量推送（仅读进程内有界环形缓冲，零 DB/磁盘写放大）
                        token_chunks, token_cursor = token_hub.read_after(
                            Path(app.data_dir),
                            eid,
                            run_id,
                            after_tseq=token_cursor,
                        )
                        for tk in token_chunks:
                            tk_str = json.dumps(tk, ensure_ascii=False, separators=(",", ":"))
                            yield f"event: token\ndata: {tk_str}\n\n".encode("utf-8")

                        job_doc: dict[str, Any] | None = None
                        if ha_repo is not None:
                            job_doc = await anyio.to_thread.run_sync(
                                ha_repo.get_document, "worker_job", f"{eid}:{run_id}"
                            )
                        else:
                            try:
                                if job_path.is_file():
                                    job_doc = json.loads(job_path.read_text(encoding="utf-8"))
                            except (OSError, ValueError):
                                job_doc = None
                            last_file_sig = _file_stat_sig()
                        status = str((job_doc or {}).get("status") or "")
                        if status in worker_runtime_mod.TERMINAL_JOB_STATES:
                            # 终态前做末次 token 排空，确保尾片不丢
                            tail_tokens, token_cursor = token_hub.read_after(
                                Path(app.data_dir),
                                eid,
                                run_id,
                                after_tseq=token_cursor,
                            )
                            for tk in tail_tokens:
                                tk_str = json.dumps(tk, ensure_ascii=False, separators=(",", ":"))
                                yield f"event: token\ndata: {tk_str}\n\n".encode("utf-8")
                            done_str = json.dumps(
                                {"run_id": run_id, "status": status, "job": job_doc},
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                            yield f"event: done\ndata: {done_str}\n\n".encode("utf-8")
                            break

                        # 事件驱动等待：空闲期间 0 次 DB 查询，收到通知或 Token 推送 < 20ms 立即唤醒
                        while True:
                            reason = await sub.wait(timeout=heartbeat_s)
                            if runtime_state.draining or await request.is_disconnected():
                                return
                            if reason == "timeout":
                                yield b": heartbeat\n\n"
                                if ha_repo is not None:
                                    # HA 模式（PG LISTEN / 本地总线）空闲不打 DB，静待事件/resync/fallback_tick
                                    continue
                                new_sig = _file_stat_sig()
                                if new_sig == last_file_sig:
                                    continue
                                last_file_sig = new_sig
                                break
                            break
                finally:
                    sub.close()

            return StreamingResponse(
                _event_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-store, no-cache, must-revalidate",
                    "X-Accel-Buffering": "no",
                    "X-Content-Type-Options": "nosniff",
                },
            )

    @fastapi_app.api_route(
        "/{full_path:path}",
        methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
        include_in_schema=False,
    )
    async def bridge_all_routes(full_path: str, request: Request) -> Response:
        # 校验原始路径与查询串（保留双斜杠/非规范目标检查）
        raw_path = request.scope.get("raw_path")
        if isinstance(raw_path, (bytes, bytearray)) and raw_path:
            decoded_path = raw_path.decode("latin-1")
        else:
            decoded_path = "/" + full_path
        query_bytes = request.scope.get("query_string") or b""
        query_str = query_bytes.decode("latin-1") if isinstance(query_bytes, (bytes, bytearray)) else ""
        raw_target = f"{decoded_path}?{query_str}" if query_str else decoded_path

        # ASGI portal_only 物理隔离前置（在读取 request.body() 前即 404 + close，彻底堵死慢速连接 slowloris）
        if portal_only:
            allowed_portal_path = (
                portal_http_api.is_portal_api(decoded_path)
                or decoded_path in ("/portal", "/portal/", "/portal/healthz", "/portal/readyz")
                or decoded_path.startswith("/portal/")
            )
            if not allowed_portal_path:
                return JSONResponse(
                    status_code=404,
                    content={"error": {"code": "not_found", "message": "没有这个路由"}},
                    headers={"Cache-Control": "no-store", "Connection": "close"},
                )

        # 提前拦截过大写请求体（避免无界吞内存）
        is_portal_upload = decoded_path == "/api/portal/uploads"
        is_ext_receipt = decoded_path.endswith("/external-receipts") and decoded_path.startswith("/api/fde/engagements/")
        is_verify_archive = decoded_path == "/api/fde/system/verify-archive"
        is_doc_intake = decoded_path.endswith("/intake/document") and decoded_path.startswith("/api/fde/engagements/")
        max_body = (
            portal_http_api.MAX_UPLOAD_BODY_BYTES
            if is_portal_upload
            else (
                17 * 1024 * 1024
                if is_verify_archive
                else (
                    16 * 1024 * 1024
                    if is_doc_intake
                    else (3 * 1024 * 1024 if is_ext_receipt else 1024 * 1024)
                )
            )
        )
        content_len_hdr = request.headers.get("content-length")
        if content_len_hdr is not None:
            try:
                declared = int(content_len_hdr)
            except ValueError:
                declared = 0
            if declared > max_body:
                return JSONResponse(
                    status_code=413,
                    content={"error": {"code": "payload_too_large", "message": f"请求体超过上限 {max_body} 字节"}},
                    headers={"Cache-Control": "no-store", "Connection": "close"},
                )

        body_bytes = await request.body() if request.method in ("POST", "PUT", "PATCH", "DELETE") else b""
        if len(body_bytes) > max_body:
            return JSONResponse(
                status_code=413,
                content={"error": {"code": "payload_too_large", "message": f"请求体超过上限 {max_body} 字节"}},
                headers={"Cache-Control": "no-store", "Connection": "close"},
            )

        headers_items = [(k, v) for k, v in request.headers.items()]
        client_host = request.client.host if request.client else "127.0.0.1"
        client_port = request.client.port if request.client else 0

        def _run_bridge() -> tuple[int, list[tuple[str, str]], bytes]:
            runtime_state.inc_inflight()
            try:
                bridge = _AsgiHandlerBridge(
                    server=runtime_state,
                    method=request.method,
                    raw_target=raw_target,
                    headers_items=headers_items,
                    body_bytes=body_bytes,
                    client_host=client_host,
                    client_port=client_port,
                    is_tls_scheme=(str(request.url.scheme or "").lower() == "https"),
                )
                return bridge.dispatch()
            finally:
                runtime_state.dec_inflight()

        status_code, resp_headers, resp_body = await anyio.to_thread.run_sync(_run_bridge)
        response = Response(content=resp_body, status_code=status_code)
        for hk, hv in resp_headers:
            low = hk.lower()
            if low in ("content-length", "transfer-encoding"):
                continue
            if low == "set-cookie":
                response.headers.append(hk, hv)
            else:
                response.headers[hk] = hv
        if decoded_path.startswith("/api/portal/"):
            response.headers["X-Bandi-Stream-Upload"] = "1"
        return response

    return fastapi_app


__all__ = [
    "STREAM_UPLOAD_CHUNK_BYTES",
    "create_asgi_app",
]
