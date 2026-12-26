"""班底 FDE 独立 HTTP 运行时（v1.11.0 · D-041 零旧依赖解耦）。

职责边界：
- 仅承载 FDE 工作台（`/fde/`、`/api/fde/*`）、客户验收 Portal（`/portal/`、`/api/portal/*`）、
  令牌校验（`POST /api/auth/check`）与云原生探针（`/healthz`、`/readyz`、`/metrics`）；
- **严禁导入前 FDE 1.0 遗留模块**：绝不触碰 `v2.console.server`、`v2.console.orca`、
  `v2.touch`（飞书）、`v2.bridge`（M1）、`v2.chain`、`v2.console.schedules`、
  `v2.console.executors_adapters`、`v2.console.jobs` 或旧版 3D 剧院静态页；
- 复用既有安全与运行时原语：`BoundedConsoleHTTPServer`（有界线程池 + 优雅排空）、
  `v2.console.auth`、`v2.console.fde_routes`、`v2.portal.http_api`、`v2.console.observability`、
  `v2.fde.team_auth`、`v2.fde.sso_oidc`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
import importlib
import json
import os
from pathlib import Path
import threading
import time
import urllib.parse
from typing import Any, Mapping

from v2.console import auth as auth_mod
from v2.console import fde_routes as fde_routes_mod
from v2.console import http_runtime as http_runtime_mod
from v2.fde import browser_auth as browser_auth_mod
from v2.fde import observability_lite as observability_mod
from v2.fde import rate_limit as rate_limit_mod
from v2.fde import security_primitives as security_primitives_mod
from v2.fde import sso_oidc as sso_oidc_mod
from v2.fde import team_auth as team_auth_mod
from v2.fde import worker_runtime as worker_runtime_mod
from v2.portal import http_api as portal_http_mod

# 写操作流水模块按字符串加载，保持与既有 R2 命名纪律一致
_WRITE_LOG_MODULE = importlib.import_module("v2.console.audit")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = REPO_ROOT / "var"
FDE_UI_DIST = REPO_ROOT / "fde-ui" / "dist"
BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 18086
FORBIDDEN_PORTS = frozenset({18080, 18085})
CONSOLE_DIR = "console"
FDE_SERVER_BUILD = "2026-12-26-v2.4-fde-enterprise"


def validate_port(port: int) -> int:
    """校验监听端口（拒绝 18080/18085 M1 保留端口及越界端口）。"""
    if isinstance(port, bool) or not isinstance(port, int):
        raise ValueError(f"端口必须是整数：{port!r}")
    if port < 0 or port > 65535:
        raise ValueError(f"端口越界：{port}")
    if port in FORBIDDEN_PORTS:
        raise ValueError(f"端口 {port} 属于 M1 保留端口，严禁占用")
    return port


@dataclass
class FdeApp:
    """独立 FDE + Portal 运行时应用状态（零旧控制台/飞书/M1 依赖）。"""

    data_dir: Path = field(default_factory=lambda: DEFAULT_DATA_DIR)
    token_path: Path | None = None
    require_read_auth: bool = True
    write_log: Any = None
    portal_upload_scanner: Any = None
    fde_ui_dist: Path = field(default_factory=lambda: FDE_UI_DIST)

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        if self.token_path is None:
            self.token_path = self.data_dir / CONSOLE_DIR / "token"
        else:
            self.token_path = Path(self.token_path)
        self.fde_ui_dist = Path(self.fde_ui_dist)
        self._token: str | None = None
        self._token_file_sig: tuple[str, int, int] | None = None
        self._token_lock = threading.Lock()
        self.metrics_registry = observability_mod.RequestMetricsRegistry()
        self._worker_runtime: worker_runtime_mod.WorkerRuntime | None = None
        self._worker_runtime_lock = threading.Lock()

    def get_worker_runtime(self) -> worker_runtime_mod.WorkerRuntime:
        """懒加载与 HTTP 池完全隔离的有界异步 Worker 运行时，并自动执行一次孤儿作业恢复。"""
        with self._worker_runtime_lock:
            if self._worker_runtime is None:
                rt = worker_runtime_mod.WorkerRuntime(self.data_dir)
                rt.recover_orphaned_jobs()
                self._worker_runtime = rt
            return self._worker_runtime

    def shutdown_worker_runtime(self) -> None:
        with self._worker_runtime_lock:
            rt = self._worker_runtime
            self._worker_runtime = None
        if rt is not None:
            rt.shutdown(wait=False)

    def _active_token_file(self) -> Path | None:
        if os.environ.get(auth_mod.TOKEN_ENV, "").strip():
            return None
        if os.environ.get(auth_mod.TOKEN_VAULT_PATH_ENV, "").strip():
            return None
        file_env = os.environ.get(auth_mod.TOKEN_FILE_ENV, "").strip()
        if file_env:
            return Path(file_env)
        return Path(self.token_path) if self.token_path is not None else None

    def get_token(self) -> str:
        """加载或生成主令牌（支持文件 mtime 变化时零停机热重载；保留测试注入 _token 兼容）。"""
        with self._token_lock:
            if self._token is not None and self._token_file_sig is None:
                # 环境变量托管、Vault 或单测显式注入的内存令牌直接返回
                env_tok = os.environ.get(auth_mod.TOKEN_ENV, "").strip()
                if env_tok:
                    return env_tok
                return self._token
            tfile = self._active_token_file()
            if tfile is not None and self._token is not None and self._token_file_sig is not None:
                try:
                    st = tfile.stat()
                    sig = (str(tfile), int(st.st_mtime_ns), int(st.st_size))
                    if sig == self._token_file_sig:
                        return self._token
                except OSError:
                    pass
            loaded = auth_mod.load_or_create_token(Path(self.token_path))
            self._token = loaded
            if tfile is not None:
                try:
                    st = tfile.stat()
                    self._token_file_sig = (str(tfile), int(st.st_mtime_ns), int(st.st_size))
                except OSError:
                    self._token_file_sig = None
            else:
                self._token_file_sig = None
            return self._token

    def get_write_log(self) -> Any:
        """获取操作流水实例（复用既有 console/audit.jsonl 路径，零迁库成本）。"""
        if self.write_log is None:
            self.write_log = _WRITE_LOG_MODULE.WriteLog(
                Path(self.data_dir) / CONSOLE_DIR / "audit.jsonl"
            )
        return self.write_log


class FdeHandler(BaseHTTPRequestHandler):
    """独立 FDE + Client Portal HTTP 请求处理器。"""

    server_version = "BandiFDE/2.4"
    protocol_version = "HTTP/1.1"
    _FDE_CR_HTTP_STATUS = fde_routes_mod.FDE_CR_HTTP_STATUS
    _FDE_ADMIN_HTTP_STATUS = fde_routes_mod.FDE_ADMIN_HTTP_STATUS

    @property
    def app(self) -> FdeApp:
        return getattr(self.server, "app")

    def _is_canonical_target(self, parsed: urllib.parse.SplitResult) -> bool:
        """强制规范 origin-form 目标路径，防止 `api/...`、`//...` 或反斜杠绕过鉴权。"""
        raw_target = self.path
        requestline = getattr(self, "requestline", "") or ""
        words = requestline.split()
        if len(words) >= 2:
            raw_target = words[1]
        raw = urllib.parse.urlsplit(raw_target)
        path = raw.path
        if not raw_target.startswith("/") or raw_target.startswith("//"):
            return False
        if raw.scheme or raw.netloc:
            return False
        if not path.startswith("/") or path.startswith("//") or path == "":
            return False
        if "\\" in path or "\\" in raw_target:
            return False
        return True

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        cache: bool = False,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if cache:
            self.send_header("Cache-Control", "private, max-age=300")
        else:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        if getattr(self.server, "draining", False):
            self.close_connection = True
            self.send_header("Connection", "close")
        for hdr_name, hdr_val in extra_headers or []:
            self.send_header(hdr_name, hdr_val)
        self.send_header("X-FDE-Server-Build", FDE_SERVER_BUILD)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        app_ref = getattr(getattr(self, "server", None), "app", None)
        reg = getattr(app_ref, "metrics_registry", None)
        if reg is not None:
            reg.record(getattr(self, "command", "GET"), status)
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):  # pragma: no cover - 客户端提前断开
            pass

    def _send_json(
        self,
        status: int,
        payload: Mapping[str, Any],
        *,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra_headers=extra_headers)

    def _send_error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _send_coded_error(
        self,
        status: int,
        code: str,
        message: str,
        *,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self._send_json(
            status,
            {"error": {"code": str(code), "message": str(message)}},
            extra_headers=extra_headers,
        )

    def _client_ip_label(self) -> str:
        addr = getattr(self, "client_address", None)
        return str(addr[0]) if addr else "unknown"

    def _check_auth_rate_limit(self, scope: str) -> bool:
        allowed, retry_after = rate_limit_mod.get_auth_limiter().check(
            scope,
            self._client_ip_label(),
            data_dir=self.app.data_dir,
        )
        if not allowed:
            self._send_coded_error(
                429,
                "rate_limited",
                f"认证失败次数过多，请 {retry_after} 秒后再试。",
                extra_headers=[("Retry-After", str(retry_after))],
            )
            return False
        return True

    def log_message(self, *args: Any) -> None:  # noqa: A003 - 静音访问日志，防止泄露路径/污染终端
        return

    def _read_body(self, *, max_bytes: int = 1024 * 1024) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return {}
        if length <= 0:
            return {}
        length = min(length, max_bytes)
        try:
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
        except OSError:
            return {}
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}

    def _extract_console_token(self) -> str:
        return str(self.headers.get(auth_mod.TOKEN_HEADER) or "").strip()

    def _is_secure_cookie_request(self) -> bool:
        if os.environ.get(browser_auth_mod.FDE_COOKIE_SECURE_ENV, "").strip() == "1":
            return True
        proto = str(self.headers.get("X-Forwarded-Proto") or "").strip().lower()
        return proto == "https" and os.environ.get("PORTAL_TRUST_PROXY", "").strip() == "1"

    def _resolve_request_actor(self, *, require_csrf: bool = False) -> team_auth_mod.ActorContext | None:
        token = self.app.get_token()
        provided = self._extract_console_token()
        actor = team_auth_mod.resolve_console_actor(self.app.data_dir, provided, token)
        if actor is not None:
            return actor
        sso_actor = sso_oidc_mod.resolve_sso_actor(self.headers)
        if sso_actor is not None:
            return sso_actor
        return browser_auth_mod.resolve_browser_session(
            self.app.data_dir,
            self.headers,
            require_csrf=require_csrf,
        )

    def _check_write_token(self, *, method: str, parts: list[str]) -> bool:
        if not self._check_auth_rate_limit("fde_auth"):
            return False
        actor = self._resolve_request_actor(require_csrf=True)
        if actor is not None:
            is_ac_review_route = (
                method == "POST"
                and len(parts) == 7
                and parts[:3] == ["api", "fde", "engagements"]
                and parts[4] == "ac-runs"
                and parts[6] == "review"
            )
            is_readonly_diagnostic_post = (
                method == "POST"
                and len(parts) == 6
                and parts[:3] == ["api", "fde", "engagements"]
                and parts[4:] in (["copilot", "ask"], ["tools", "run"])
            )
            if not actor.can_write and not (
                (is_ac_review_route and actor.role == "reviewer")
                or is_readonly_diagnostic_post
            ):
                self.app.get_write_log().append(
                    "write.denied",
                    actor=actor.actor_label,
                    target={"method": method, "path": "/" + "/".join(parts)},
                    result=_WRITE_LOG_MODULE.RESULT_DENIED,
                    error="role_forbidden",
                )
                self._send_coded_error(
                    403,
                    "forbidden",
                    f"当前角色 {actor.role} 仅允许只读访问，禁止写操作。",
                )
                return False
            self._console_actor = actor
            return True
        rate_limit_mod.get_auth_limiter().record_failure(
            "fde_auth", self._client_ip_label(), data_dir=self.app.data_dir
        )
        self.app.get_write_log().append(
            "write.denied",
            actor="anonymous",
            target={"method": method, "path": "/" + "/".join(parts)},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="token 缺失或不对",
        )
        self._send_coded_error(401, "unauthorized", "缺少或错误的 X-Console-Token。")
        return False

    def _check_read_token(self, path: str) -> bool:
        if not self._check_auth_rate_limit("fde_auth"):
            return False
        actor = self._resolve_request_actor()
        if actor is not None:
            self._console_actor = actor
            return True
        rate_limit_mod.get_auth_limiter().record_failure(
            "fde_auth", self._client_ip_label(), data_dir=self.app.data_dir
        )
        self.app.get_write_log().append(
            "read.denied",
            actor="anonymous",
            target={"method": "GET", "path": path},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="token 缺失或不对",
        )
        self._send_coded_error(401, "unauthorized", "缺少或错误的 X-Console-Token。")
        return False

    def _check_metrics_token(self, path: str) -> bool:
        actor = self._resolve_request_actor()
        if actor is None:
            auth_header = str(self.headers.get("Authorization") or "").strip()
            if auth_header.lower().startswith("bearer "):
                bearer = auth_header[7:].strip()
                if bearer:
                    actor = team_auth_mod.resolve_console_actor(
                        self.app.data_dir, bearer, self.app.get_token()
                    )
        if actor is not None:
            self._console_actor = actor
            return True
        self.app.get_write_log().append(
            "read.denied",
            actor="anonymous",
            target={"method": "GET", "path": path},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="metrics token 缺失或不对",
        )
        self._send_coded_error(401, "unauthorized", "缺少或错误的内部指标访问令牌。")
        return False

    def _finish_write_log(
        self,
        write_log: Any,
        entry_id: str,
        action: str,
        started: float,
        result: str,
        error: str | None,
        *,
        before: Mapping[str, Any] | None = None,
        after: Mapping[str, Any] | None = None,
    ) -> None:
        duration_ms = int((time.monotonic() - started) * 1000)
        actor_ctx = getattr(self, "_console_actor", None)
        actor_label = (
            str(actor_ctx.actor_label)
            if isinstance(actor_ctx, team_auth_mod.ActorContext) and actor_ctx.actor_label
            else "console-token"
        )
        write_log.append(
            action,
            actor=actor_label,
            target={},
            before=before,
            after=after,
            result=result,
            error=error,
            duration_ms=duration_ms,
            entry_id=entry_id,
        )

    def _serve_fde_ui(self, relative: str = "") -> None:
        root = self.app.fde_ui_dist.resolve()
        target = (root / (relative or "index.html")).resolve()
        if root not in target.parents and target != root:
            self._send_error(404, "not found")
            return
        if not target.is_file():
            target = root / "index.html"
        try:
            body = target.read_bytes()
        except OSError:
            self._send_error(404, "FDE UI 未构建：先运行 fde-ui/npm run build")
            return
        suffix = target.suffix.lower()
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".json": "application/json; charset=utf-8",
        }.get(suffix, "application/octet-stream")
        self._send(200, body, content_type, cache=suffix != ".html")

    def _serve_browser_auth_get(self, parts: list[str], query: Mapping[str, list[str]]) -> bool:
        """处理无需前置令牌的浏览器会话与 OIDC PKCE GET 路由（`/api/fde/auth/*`）。"""
        if len(parts) < 4 or parts[:3] != ["api", "fde", "auth"]:
            return False
        sub = parts[3:]
        if sub == ["config"]:
            self._send_json(
                200,
                {
                    "cookie_auth": True,
                    "csrf_header": browser_auth_mod.FDE_CSRF_HEADER,
                    "oidc_pkce": browser_auth_mod.oidc_pkce_config(),
                },
            )
            return True
        if sub == ["session"]:
            rotated = browser_auth_mod.rotate_browser_csrf(self.app.data_dir, self.headers)
            if rotated is None:
                self._send_json(200, {"authenticated": False})
                return True
            actor, new_csrf, expires_at = rotated
            self._send_json(
                200,
                {
                    "authenticated": True,
                    "role": actor.role,
                    "email": actor.email,
                    "can_write": actor.can_write,
                    "auth_kind": actor.auth_kind,
                    "csrf_token": new_csrf,
                    "expires_at": expires_at,
                },
            )
            return True
        if sub == ["oidc", "login"]:
            try:
                started = browser_auth_mod.start_oidc_pkce_login(self.app.data_dir)
            except browser_auth_mod.BrowserAuthError as exc:
                self._send_coded_error(400 if exc.code == "oidc_not_configured" else 500, exc.code, str(exc))
                return True
            fmt = ((query.get("format") or [""])[0] or "").strip().lower()
            if fmt == "json":
                self._send_json(200, {"authorize_url": started["authorize_url"]})
            else:
                self.send_response(302)
                self.send_header("Location", started["authorize_url"])
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            return True
        if sub == ["oidc", "callback"]:
            code = ((query.get("code") or [""])[0] or "").strip()
            state = ((query.get("state") or [""])[0] or "").strip()
            try:
                mint = browser_auth_mod.complete_oidc_pkce_callback(
                    self.app.data_dir,
                    code=code,
                    state=state,
                )
            except browser_auth_mod.BrowserAuthError as exc:
                self._send_coded_error(401, exc.code, str(exc))
                return True
            cookie_val = browser_auth_mod.build_session_cookie_header(
                mint.session_token,
                secure=self._is_secure_cookie_request(),
            )
            self.send_response(302)
            self.send_header("Location", "/fde/")
            self.send_header("Set-Cookie", cookie_val)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return True
        return False

    def _serve_browser_auth_post(self, parts: list[str], body: Mapping[str, Any]) -> bool:
        """处理浏览器 HttpOnly 会话登录、一次性回环引导核销与注销（`/api/fde/auth/*`）。"""
        if len(parts) < 4 or parts[:3] != ["api", "fde", "auth"]:
            return False
        sub = parts[3:]
        if sub == ["session-login"]:
            if not self._check_auth_rate_limit("fde_auth"):
                return True
            provided = self._extract_console_token() or str(body.get("token") or "").strip()
            actor = team_auth_mod.resolve_console_actor(self.app.data_dir, provided, self.app.get_token())
            if actor is None:
                actor = sso_oidc_mod.resolve_sso_actor(self.headers)
            if actor is None:
                rate_limit_mod.get_auth_limiter().record_failure(
                    "fde_auth", self._client_ip_label(), data_dir=self.app.data_dir
                )
                self._send_coded_error(401, "unauthorized", "令牌无效或已撤销。")
                return True
            rate_limit_mod.get_auth_limiter().reset_success(
                "fde_auth", self._client_ip_label(), data_dir=self.app.data_dir
            )
            mint = browser_auth_mod.mint_browser_session(self.app.data_dir, actor)
            cookie_val = browser_auth_mod.build_session_cookie_header(
                mint.session_token,
                secure=self._is_secure_cookie_request(),
            )
            self._send_json(
                200,
                {
                    "ok": True,
                    "role": actor.role,
                    "email": actor.email,
                    "can_write": actor.can_write,
                    "auth_kind": actor.auth_kind,
                    "csrf_token": mint.csrf_token,
                    "expires_at": mint.expires_at,
                },
                extra_headers=[("Set-Cookie", cookie_val)],
            )
            return True
        if sub == ["bootstrap-redeem"]:
            if not self._check_auth_rate_limit("fde_bootstrap"):
                return True
            raw_token = str(body.get("token") or "").strip()
            try:
                mint = browser_auth_mod.redeem_loopback_bootstrap_token(self.app.data_dir, raw_token)
            except browser_auth_mod.BrowserAuthError as exc:
                rate_limit_mod.get_auth_limiter().record_failure(
                    "fde_bootstrap", self._client_ip_label(), data_dir=self.app.data_dir
                )
                self._send_coded_error(401, exc.code, str(exc))
                return True
            rate_limit_mod.get_auth_limiter().reset_success(
                "fde_bootstrap", self._client_ip_label(), data_dir=self.app.data_dir
            )
            cookie_val = browser_auth_mod.build_session_cookie_header(
                mint.session_token,
                secure=self._is_secure_cookie_request(),
            )
            self._send_json(
                200,
                {
                    "ok": True,
                    "role": mint.actor.role,
                    "email": mint.actor.email,
                    "can_write": mint.actor.can_write,
                    "auth_kind": mint.actor.auth_kind,
                    "csrf_token": mint.csrf_token,
                    "expires_at": mint.expires_at,
                },
                extra_headers=[("Set-Cookie", cookie_val)],
            )
            return True
        if sub == ["logout"]:
            # 若携带浏览器 Cookie 会话，需满足 CSRF 或显式撤销后清 Cookie
            if browser_auth_mod.resolve_browser_session(self.app.data_dir, self.headers, require_csrf=True) is not None:
                browser_auth_mod.revoke_browser_session(self.app.data_dir, self.headers)
            clear_hdr = browser_auth_mod.build_clear_cookie_header(secure=self._is_secure_cookie_request())
            self._send_json(200, {"ok": True}, extra_headers=[("Set-Cookie", clear_hdr)])
            return True
        return False

    def _serve_handover_bundle_download(self, engagement_id: str, body: Mapping[str, Any]) -> None:
        """浏览器一键导出并下载脱敏/内部交付归档 ZIP（v2.4.0，强制权限隔离 + Cache-Control: no-store）。"""
        import tempfile
        from v2.fde import handover_bundle as hb_mod
        from v2.fde import store as fde_store_mod

        actor = getattr(self, "_console_actor", None)
        include_internal = bool(body.get("include_internal", False))
        if include_internal and (
            not isinstance(actor, team_auth_mod.ActorContext)
            or actor.role not in ("fde_lead", "tenant_admin")
        ):
            self._send_coded_error(403, "forbidden", "仅 fde_lead / tenant_admin 可导出包含内部材料（include_internal）的归档包。")
            return
        try:
            eid = fde_store_mod.validate_safe_id(engagement_id, "engagement_id")
            with tempfile.TemporaryDirectory(prefix="bandi-hb-dl-") as tmp_dir:
                out_zip = Path(tmp_dir) / f"bandi-handover-{eid}.zip"
                hb_mod.export_handover_bundle(
                    Path(self.app.data_dir),
                    eid,
                    out_zip,
                    include_internal=include_internal,
                )
                zip_bytes = out_zip.read_bytes()
        except (ValueError, KeyError, hb_mod.HandoverBundleError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            status = 404 if code == "not_found" else 400
            self._send_coded_error(status, code, str(exc))
            return
        safe_name = f"bandi-handover-{eid}.zip"
        self._send(
            200,
            zip_bytes,
            "application/zip",
            cache=False,
            extra_headers=[("Content-Disposition", f'attachment; filename="{safe_name}"')],
        )

    def _serve_auth_check(self, body: Mapping[str, Any]) -> None:
        if not self._check_auth_rate_limit("fde_auth"):
            return
        provided = self._extract_console_token() or str(body.get("token") or "").strip()
        actor = team_auth_mod.resolve_console_actor(self.app.data_dir, provided, self.app.get_token())
        if actor is None:
            actor = sso_oidc_mod.resolve_sso_actor(self.headers)
        if actor is None:
            rate_limit_mod.get_auth_limiter().record_failure(
                "fde_auth", self._client_ip_label(), data_dir=self.app.data_dir
            )
            self._send_coded_error(401, "unauthorized", "令牌无效或已撤销。")
            return
        rate_limit_mod.get_auth_limiter().reset_success(
            "fde_auth", self._client_ip_label(), data_dir=self.app.data_dir
        )
        self._send_json(
            200,
            {
                "ok": True,
                "role": actor.role,
                "can_write": actor.can_write,
                "auth_kind": actor.auth_kind,
            },
        )

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        tracker = getattr(self.server, "track_active_request", None)
        if callable(tracker):
            with tracker():
                self._do_get_inner()
        else:
            self._do_get_inner()

    def _do_get_inner(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if not self._is_canonical_target(parsed):
            self.close_connection = True
            self._send_coded_error(400, "bad_request", "非规范请求目标")
            return
        parts = [part for part in parsed.path.split("/") if part != ""]

        try:
            if portal_http_mod.is_portal_api(parsed.path):
                portal_http_mod.handle_get(self)
                return
            if portal_http_mod.is_portal_static(parsed.path):
                portal_http_mod.serve_static(self, parsed.path)
                return
            if getattr(self.server, "portal_only", False):
                self._send_coded_error(404, "not_found", "没有这个路由")
                return
            if parts == ["healthz"]:
                self._send_json(
                    200,
                    observability_mod.build_healthz_payload(
                        service="bandi-fde-server",
                        build=FDE_SERVER_BUILD,
                    ),
                )
                return
            if parts == ["readyz"]:
                code, payload = observability_mod.build_readyz_payload(
                    Path(self.app.data_dir),
                    portal_only=False,
                    service="bandi-fde-server",
                    draining=bool(getattr(self.server, "draining", False)),
                )
                self._send_json(code, payload)
                return
            if parts == ["metrics"]:
                if not self._check_metrics_token(parsed.path):
                    return
                body = observability_mod.render_prometheus_metrics(
                    Path(self.app.data_dir),
                    app=self.app,
                    registry=getattr(self.app, "metrics_registry", None),
                    build=FDE_SERVER_BUILD,
                    server=self.server,
                ).encode("utf-8")
                self._send(200, body, observability_mod.PROMETHEUS_CONTENT_TYPE)
                return
            if parts == [] or parts == ["index.html"]:
                self.send_response(302)
                self.send_header("Location", "/fde/")
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if parsed.path in ("/fde", "/fde/"):
                self._serve_fde_ui()
                return
            if parsed.path.startswith("/fde/"):
                self._serve_fde_ui(parsed.path[len("/fde/"):])
                return
            if parts[:1] == ["api"]:
                if self._serve_browser_auth_get(parts, urllib.parse.parse_qs(parsed.query)):
                    return
                if self.app.require_read_auth and not self._check_read_token(parsed.path):
                    return
                if parts[1:2] == ["fde"] and fde_routes_mod.handle_fde_get(
                    self, parts[1:], urllib.parse.parse_qs(parsed.query)
                ):
                    return
                self._send_coded_error(404, "not_found", f"没有这个 API 路由：{parsed.path}")
                return
        except Exception as exc:  # noqa: BLE001 - 兜底返回安全 JSON，脱敏记错误 ID，不泄露堆栈
            err_id = security_primitives_mod.log_sanitized_internal_error("fde.get", exc, path=parsed.path)
            self._send_json(
                500,
                {
                    "error": f"FDE 服务内部错误：{type(exc).__name__}",
                    "error_id": err_id,
                },
            )
            return
        self._send_coded_error(404, "not_found", f"没有这个路由：{parsed.path}")

    def do_POST(self) -> None:  # noqa: N802
        self._handle_write("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_write("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle_write("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle_write("PATCH")

    def _handle_write(self, method: str) -> None:
        tracker = getattr(self.server, "track_active_request", None)
        if callable(tracker):
            with tracker():
                self._handle_write_inner(method)
        else:
            self._handle_write_inner(method)

    def _handle_write_inner(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if not self._is_canonical_target(parsed):
            self.close_connection = True
            self._send_coded_error(400, "bad_request", "非规范请求目标")
            return
        parts = [part for part in parsed.path.split("/") if part != ""]
        if portal_http_mod.is_portal_api(parsed.path):
            portal_http_mod.handle_write(self, method)
            return
        if getattr(self.server, "portal_only", False):
            # 读掉小请求体避免 Windows TCP 在未读体直接关连接时偶发 RST（WinError 10053）
            try:
                small_len = int(self.headers.get("Content-Length") or 0)
                if 0 < small_len <= 4096:
                    self.rfile.read(small_len)
            except (TypeError, ValueError, OSError):
                # 忽略客户端提前断开或非法长度头，直接返回 404
                pass
            self.close_connection = True
            self._send_coded_error(404, "not_found", "没有这个路由")
            return

        is_ext_receipt_post = (
            method == "POST"
            and len(parts) == 5
            and parts[0] == "api"
            and parts[1] == "fde"
            and parts[2] == "engagements"
            and parts[4] == "external-receipts"
        )
        is_doc_intake_post = (
            method == "POST"
            and len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "fde"
            and parts[2] == "engagements"
            and parts[4:] == ["intake", "document"]
        )
        body_limit = (
            16 * 1024 * 1024
            if is_doc_intake_post
            else (3 * 1024 * 1024 if is_ext_receipt_post else 1024 * 1024)
        )
        try:
            declared_len = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            declared_len = 0
        if declared_len > body_limit:
            self.close_connection = True
            self._send_coded_error(413, "payload_too_large", f"请求体超过上限 {body_limit} 字节")
            return
        body = self._read_body(max_bytes=body_limit)

        try:
            if parts[:1] != ["api"]:
                self._send_coded_error(404, "not_found", f"没有这个路由：{parsed.path}")
                return
            if parts[1:] == ["auth", "check"] and method == "POST":
                self._serve_auth_check(body)
                return
            if method == "POST" and self._serve_browser_auth_post(parts, body):
                return
            if not self._check_write_token(method=method, parts=parts):
                return
            if (
                method == "POST"
                and len(parts) == 6
                and parts[:3] == ["api", "fde", "engagements"]
                and parts[4:] == ["handover-bundle", "download"]
            ):
                self._serve_handover_bundle_download(urllib.parse.unquote(parts[3]), body)
                return
            if parts[1:2] == ["fde"] and fde_routes_mod.handle_fde_write(
                self, method, parts[1:], body
            ):
                return
            self._send_coded_error(
                501,
                "not_implemented",
                f"FDE 独立运行时不支持该写端点（{method} /api/{'/'.join(parts[1:])}）。",
            )
        except Exception as exc:  # noqa: BLE001 - 兜底返回安全 JSON，脱敏记错误 ID，不泄露堆栈
            err_id = security_primitives_mod.log_sanitized_internal_error("fde.write", exc, path=parsed.path)
            self._send_json(
                500,
                {
                    "error": f"FDE 服务内部错误：{type(exc).__name__}",
                    "error_id": err_id,
                },
            )


def make_fde_server(
    app: FdeApp,
    *,
    host: str = BIND_HOST,
    port: int = DEFAULT_PORT,
    portal_only: bool = False,
    allow_non_loopback: bool = False,
    max_workers: int | None = None,
    request_timeout_s: float | None = None,
) -> http_runtime_mod.BoundedConsoleHTTPServer:
    """构造独立 FDE + Portal 服务器（不自动启动）。"""
    allowed_hosts = (
        ("127.0.0.1", "localhost", "::1", "0.0.0.0")
        if allow_non_loopback
        else ("127.0.0.1", "localhost", "::1")
    )
    if host not in allowed_hosts:
        raise ValueError(f"FDE 服务仅允许绑定回环地址，收到：{host!r}")
    checked = validate_port(port)
    return http_runtime_mod.BoundedConsoleHTTPServer(
        (host, checked),
        FdeHandler,
        app,
        portal_only=portal_only,
        max_workers=max_workers,
        request_timeout_s=request_timeout_s,
    )


__all__ = [
    "BIND_HOST",
    "DEFAULT_DATA_DIR",
    "DEFAULT_PORT",
    "FDE_SERVER_BUILD",
    "FDE_UI_DIST",
    "FORBIDDEN_PORTS",
    "FdeApp",
    "FdeHandler",
    "make_fde_server",
    "validate_port",
]
