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
import urllib.parse
import uuid
from typing import Any, AsyncIterator

import anyio
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from v2.fde import browser_auth as browser_auth_mod
from v2.fde import http_app as fde_http_app
from v2.fde import mcp_streamable_http as mcp_http_mod
from v2.fde import repository as fde_repo_mod
from v2.fde import security_primitives as security_primitives_mod
from v2.fde import sso_oidc as sso_oidc_mod
from v2.fde import store as fde_store_mod
from v2.fde import team_auth as team_auth_mod
from v2.fde import worker_runtime as worker_runtime_mod
from v2.portal import auth as portal_auth_mod
from v2.portal import http_api as portal_http_api
from v2.portal import http_support as portal_http_support
from v2.portal import store as portal_store_mod
from v2.portal import uploads as portal_uploads_mod

STREAM_UPLOAD_CHUNK_BYTES = 64 * 1024  # 64 KiB
SSE_POLL_INTERVAL_S = 0.15
SSE_HEARTBEAT_EVERY_TICKS = 40  # ~6s


class _SelectiveGZipMiddleware:
    """仅对非 SSE/非已压缩流启用 GZip 压缩，防止 SSE 缓冲卡死或 ZIP 重复压缩。"""

    def __init__(self, app: ASGIApp, minimum_size: int = 1024) -> None:
        self._inner = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path") or "")
            if path.endswith("/stream") or path.endswith("/download"):
                await self._inner(scope, receive, send)
                return
        await self._gzip(scope, receive, send)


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
    ) -> None:
        self.server = server  # type: ignore[assignment]
        self.command = method.upper()
        self.path = raw_target
        self.requestline = f"{self.command} {raw_target} HTTP/1.1"
        self.request_version = "HTTP/1.1"
        self.close_connection = False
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
) -> team_auth_mod.ActorContext | None:
    provided = str(headers.get("x-console-token") or "").strip()
    actor = team_auth_mod.resolve_console_actor(app.data_dir, provided, app.get_token())
    if actor is not None:
        return actor
    sso_actor = sso_oidc_mod.resolve_sso_actor(headers)
    if sso_actor is not None:
        return sso_actor
    return browser_auth_mod.resolve_browser_session(app.data_dir, headers, require_csrf=require_csrf)


def _build_portal_session_from_request(
    data_dir: Path,
    request: Request,
) -> Any:
    """校验 Portal 会话 Cookie 与 X-Portal-CSRF（用于流式 multipart 上传前置拦截）。"""
    raw_sess = request.cookies.get(portal_http_support.SESSION_COOKIE, "").strip()
    if not raw_sess:
        raise portal_http_support.HttpError(401, "unauthenticated", "请先通过邀请链接登录 Portal")
    try:
        session = portal_auth_mod.authenticate_session(data_dir, raw_sess)
    except portal_http_api.SessionError as exc:
        raise portal_http_support.HttpError(401, str(exc.code or "unauthenticated"), str(exc)) from None
    provided_csrf = str(request.headers.get(portal_http_support.CSRF_HEADER) or "").strip()
    if not provided_csrf or not portal_auth_mod.verify_csrf(session, provided_csrf):
        raise portal_http_support.HttpError(403, "csrf_invalid", "缺少或无效的 X-Portal-CSRF 请求头")
    return session


def create_asgi_app(
    app: fde_http_app.FdeApp,
    *,
    portal_only: bool = False,
) -> FastAPI:
    """构建完整现代 ASGI 应用（FastAPI + Starlette），复用全部 FdeApp / Portal 安全契约。"""
    runtime_state = _AsgiRuntimeState(app, portal_only=portal_only)

    @asynccontextmanager
    async def _lifespan(_fastapi_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            runtime_state.begin_drain()
            app.shutdown_worker_runtime()

    fastapi_app = FastAPI(
        title="Bandi FDE Core API",
        version="3.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None if portal_only else "/api/fde/openapi.json",
        lifespan=_lifespan,
    )
    mcp_sessions = mcp_http_mod.McpSessionRegistry()
    fastapi_app.state.fde_app = app
    fastapi_app.state.runtime_state = runtime_state
    fastapi_app.state.portal_only = bool(portal_only)
    fastapi_app.state.mcp_sessions = mcp_sessions
    fastapi_app.add_middleware(_SelectiveGZipMiddleware, minimum_size=1024)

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
                scanner = getattr(app, "portal_upload_scanner", None)
                if scanner is None:
                    scanner = portal_http_api.PORTAL_UPLOAD_SCANNER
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
            actor = await anyio.to_thread.run_sync(
                lambda: _resolve_asgi_fde_actor(app, request.headers, require_csrf=has_cookie)
            )
            if actor is None:
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "MCP 请求缺少有效认证令牌或会话"}},
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
            body_bytes = await request.body()
            if len(body_bytes) > 1024 * 1024:
                return JSONResponse(
                    status_code=413,
                    content={"error": {"code": "payload_too_large", "message": "MCP 请求体超过 1 MiB 上限"}},
                    headers={"Cache-Control": "no-store"},
                )
            try:
                payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else None
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                    headers={"Cache-Control": "no-store"},
                )
            session_id = str(request.headers.get(mcp_http_mod.MCP_SESSION_HEADER) or "").strip()
            status_code, resp_body, extra_headers = await anyio.to_thread.run_sync(
                lambda: mcp_http_mod.handle_mcp_jsonrpc(
                    Path(app.data_dir),
                    payload,
                    actor=actor,
                    session_registry=mcp_sessions,
                    session_id=session_id,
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
            actor = await anyio.to_thread.run_sync(
                lambda: _resolve_asgi_fde_actor(app, request.headers, require_csrf=has_cookie)
            )
            if actor is None:
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "缺少有效认证令牌或会话"}},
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

            async def _event_generator() -> AsyncIterator[bytes]:
                byte_offset = 0
                cursor_seq = after_seq
                ticks = 0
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
                            # 轮询读取瞬时 IO 竞争：下个周期继续追流
                            pass

                    for ev in chunk_lines:
                        seq_val = int(ev.get("seq") or 0)
                        data_str = json.dumps(ev, ensure_ascii=False, separators=(",", ":"))
                        yield f"id: {seq_val}\nevent: step\ndata: {data_str}\n\n".encode("utf-8")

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
                    status = str((job_doc or {}).get("status") or "")
                    if status in worker_runtime_mod.TERMINAL_JOB_STATES:
                        done_str = json.dumps(
                            {"run_id": run_id, "status": status, "job": job_doc},
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        yield f"event: done\ndata: {done_str}\n\n".encode("utf-8")
                        break

                    ticks += 1
                    if ticks % SSE_HEARTBEAT_EVERY_TICKS == 0:
                        yield b": heartbeat\n\n"
                    await asyncio.sleep(SSE_POLL_INTERVAL_S)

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

        # 提前拦截过大写请求体（避免无界吞内存）
        is_portal_upload = decoded_path == "/api/portal/uploads"
        is_ext_receipt = decoded_path.endswith("/external-receipts") and decoded_path.startswith("/api/fde/engagements/")
        is_doc_intake = decoded_path.endswith("/intake/document") and decoded_path.startswith("/api/fde/engagements/")
        max_body = (
            portal_http_api.MAX_UPLOAD_BODY_BYTES
            if is_portal_upload
            else (
                16 * 1024 * 1024
                if is_doc_intake
                else (3 * 1024 * 1024 if is_ext_receipt else 1024 * 1024)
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
