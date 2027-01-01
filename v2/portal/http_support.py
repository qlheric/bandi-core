"""Client Portal HTTP 底层支撑模块（v1.6.0 从 v2/portal/http_api.py 拆离）。

职责边界：
- 仅封装 HTTP 协议底层辅助：HttpError、统一安全响应头（nosniff / no-store / close）、
  Cookie 编解码、严格 Content-Length JSON body 读取与静态目录防穿越服务；
- 不含任何业务逻辑、不写日志、不直接调用 subprocess 或读取内部控制台令牌。
"""

from __future__ import annotations

from http.cookies import CookieError, SimpleCookie
import json
import os
from pathlib import Path
import ssl
from typing import Any, Mapping
import urllib.parse

SESSION_COOKIE = "bandi_portal_session"
CSRF_COOKIE = "bandi_portal_csrf"
CSRF_HEADER = "X-Portal-CSRF"
COOKIE_PATH = "/api/portal"
API_PREFIX = "/api/portal"

_PATH_LABEL_MAX = 200
_STATIC_DECODE_ROUNDS = 4

STATIC_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".map": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


class HttpError(Exception):
    """HTTP 层错误：直接映射成 `{"error":{"code","message"}}` + 状态码。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str = "",
        *,
        close: bool = False,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self.status = int(status)
        self.code = str(code)
        self.close = bool(close)
        self.headers = list(headers or [])
        super().__init__(message or code)


def enforce_portal_redeem_rate_limit(handler: Any, data_dir: Path) -> None:
    """检查并拦截 Portal 邀请兑换暴力尝试（429 rate_limited + Retry-After）。"""
    from v2.fde import rate_limit as _rl

    allowed, retry_after = _rl.get_auth_limiter().check("portal_redeem", client_ip(handler), data_dir=data_dir)
    if not allowed:
        raise HttpError(
            429,
            "rate_limited",
            f"邀请验证失败次数过多，请 {retry_after} 秒后再试",
            close=True,
            headers=[("Retry-After", str(retry_after))],
        )


def record_portal_redeem_result(handler: Any, data_dir: Path, *, ok: bool) -> None:
    from v2.fde import rate_limit as _rl

    if ok:
        _rl.get_auth_limiter().reset_success("portal_redeem", client_ip(handler), data_dir=data_dir)
    else:
        _rl.get_auth_limiter().record_failure("portal_redeem", client_ip(handler), data_dir=data_dir)


def env_flag(name: str) -> bool:
    """统一布尔环境变量口径（1/true/yes/on），与 exposure_guard 保持 100% 一致。"""
    return str(os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def is_https(handler: Any) -> bool:
    """原生 TLS（含 ASGI scheme=https）直接算 HTTPS；X-Forwarded-Proto 仅在 PORTAL_TRUST_PROXY=1 且命中受信代理网段时信任。"""
    if isinstance(getattr(handler, "connection", None), ssl.SSLSocket) or bool(getattr(handler, "_is_tls_scheme", False)):
        return True
    if not env_flag("PORTAL_TRUST_PROXY"):
        return False
    from . import exposure_guard as _exp_guard

    raw_proxies = str(os.environ.get(_exp_guard.PORTAL_TRUSTED_PROXIES_ENV) or "").strip()
    non_loopback_on = env_flag(_exp_guard.PORTAL_ALLOW_NON_LOOPBACK_ENV)
    if raw_proxies or non_loopback_on:
        addr = getattr(handler, "client_address", None)
        peer_ip = str(addr[0]) if addr else ""
        peer_obj = _exp_guard._normalize_ip_obj(peer_ip)
        nets, bad = _exp_guard.parse_trusted_proxy_networks(raw_proxies)
        if bad or not nets or peer_obj is None or not any(peer_obj in net for net in nets):
            return False
    proto = str(handler.headers.get("X-Forwarded-Proto") or "").strip().lower()
    return proto == "https"


def client_ip(handler: Any) -> str:
    """提取客户端 IP：仅当 PORTAL_TRUST_PROXY=1 且直连对端位于 PORTAL_TRUSTED_PROXIES 网段内时解析 X-Forwarded-For。"""
    addr = getattr(handler, "client_address", None)
    peer = str(addr[0]) if addr else ""
    if not peer:
        return ""
    headers = getattr(handler, "headers", None)
    xff = str(headers.get("X-Forwarded-For") or "") if headers is not None else ""
    from . import exposure_guard as _exp_guard

    return _exp_guard.resolve_trusted_client_ip(peer, xff)


def user_agent(handler: Any) -> str:
    headers = getattr(handler, "headers", None)
    return str(headers.get("User-Agent") or "") if headers is not None else ""


def path_label(handler: Any) -> str:
    return urllib.parse.urlsplit(str(getattr(handler, "path", "") or "")).path[:_PATH_LABEL_MAX]


def respond(
    handler: Any,
    status: int,
    body: bytes,
    content_type: str,
    headers: list[tuple[str, str]] | None = None,
    *,
    cache: bool = False,
    close: bool = False,
) -> None:
    """统一发响应：带 Content-Length / nosniff / 默认 no-store；可附加 Set-Cookie 等头。"""
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    if cache:
        handler.send_header("Cache-Control", "private, max-age=300")
    else:
        handler.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        handler.send_header("Pragma", "no-cache")
    for name, value in headers or []:
        handler.send_header(name, value)
    if close:
        handler.send_header("Connection", "close")
        handler.close_connection = True
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):  # pragma: no cover
        pass


def send_json(
    handler: Any,
    status: int,
    payload: Mapping[str, Any],
    headers: list[tuple[str, str]] | None = None,
    *,
    close: bool = False,
) -> None:
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    respond(handler, status, body, "application/json; charset=utf-8", headers, close=close)


def send_error(
    handler: Any,
    status: int,
    code: str,
    message: str = "",
    *,
    close: bool = False,
    headers: list[tuple[str, str]] | None = None,
) -> None:
    send_json(
        handler,
        status,
        {"error": {"code": str(code), "message": str(message or code)}},
        headers,
        close=close,
    )


def cookie_header(name: str, value: str, *, http_only: bool, secure: bool, max_age: int) -> str:
    parts = [f"{name}={value}", f"Path={COOKIE_PATH}", f"Max-Age={int(max_age)}", "SameSite=Lax"]
    if http_only:
        parts.append("HttpOnly")
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def set_session_cookies(
    handler: Any,
    session_token: str,
    csrf_token: str,
    *,
    max_age: int,
) -> list[tuple[str, str]]:
    secure = env_flag("PORTAL_COOKIE_SECURE") or is_https(handler)
    return [
        ("Set-Cookie", cookie_header(SESSION_COOKIE, session_token, http_only=True, secure=secure, max_age=max_age)),
        ("Set-Cookie", cookie_header(CSRF_COOKIE, csrf_token, http_only=False, secure=secure, max_age=max_age)),
    ]


def clear_session_cookies(handler: Any) -> list[tuple[str, str]]:
    secure = env_flag("PORTAL_COOKIE_SECURE") or is_https(handler)
    return [
        ("Set-Cookie", cookie_header(SESSION_COOKIE, "", http_only=True, secure=secure, max_age=0)),
        ("Set-Cookie", cookie_header(CSRF_COOKIE, "", http_only=False, secure=secure, max_age=0)),
    ]


def read_cookie(handler: Any, name: str) -> str:
    raw = handler.headers.get("Cookie") or ""
    if not raw:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except CookieError:
        return ""
    morsel = jar.get(name)
    return morsel.value if morsel is not None else ""


def read_json_body(handler: Any, limit: int) -> dict[str, Any]:
    """按上限读 JSON 对象；Transfer-Encoding → 411；超限 → 413；坏 JSON → 400。"""
    if handler.headers.get("Transfer-Encoding") is not None:
        raise HttpError(411, "length_required", "不支持 Transfer-Encoding，请使用 Content-Length", close=True)
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        raise HttpError(400, "invalid_body", "Content-Length 非法")
    if length < 0:
        raise HttpError(400, "invalid_body", "Content-Length 非法")
    if length > limit:
        raise HttpError(413, "payload_too_large", f"请求体超过 {limit} 字节上限")
    if length == 0:
        return {}
    try:
        raw = handler.rfile.read(length)
    except OSError:
        raise HttpError(400, "invalid_body", "读取请求体失败")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HttpError(400, "invalid_json", "请求体不是合法 JSON")
    if not isinstance(parsed, dict):
        raise HttpError(400, "invalid_json", "请求体必须是 JSON 对象")
    return parsed


def drain_body(handler: Any, limit: int) -> None:
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        length = 0
    if length <= 0:
        return
    if length > limit:
        handler.close_connection = True
        return
    try:
        handler.rfile.read(length)
    except OSError:
        handler.close_connection = True


def str_field(body: Mapping[str, Any], key: str) -> str:
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HttpError(400, "invalid", f"{key} 必须是字符串")
    return value


def _unsafe_segment_form(text: str) -> bool:
    return (
        text in (".", "..")
        or text.startswith(".")
        or "/" in text
        or "\\" in text
        or ":" in text
        or any(ord(ch) < 0x20 for ch in text)
    )


def decode_static_segment(raw: str) -> str | None:
    stage = raw
    once: str | None = None
    for _ in range(_STATIC_DECODE_ROUNDS):
        if _unsafe_segment_form(stage):
            return None
        decoded = urllib.parse.unquote(stage)
        if once is None:
            once = decoded
        if decoded == stage:
            return once
        stage = decoded
    return None


def serve_portal_static(handler: Any, path: str, *, portal_dist: Path, data_dir: Path) -> None:
    """`/portal/` 静态资源服务与 `/portal/healthz`、`/portal/readyz` 探针。"""
    if path == "/portal/healthz":
        from v2.console import observability as obs_mod

        send_json(handler, 200, obs_mod.build_healthz_payload(service="bandi-fde-portal"))
        return
    if path == "/portal/readyz":
        from v2.console import observability as obs_mod

        status_code, payload = obs_mod.build_readyz_payload(
            data_dir,
            portal_only=True,
            service="bandi-fde-portal",
            draining=bool(getattr(getattr(handler, "server", None), "draining", False)),
        )
        send_json(handler, status_code, payload)
        return
    try:
        root = Path(portal_dist).resolve()
        if not (root / "index.html").is_file():
            respond(
                handler,
                404,
                "Portal 前端未构建：请先在 fde-portal 下运行 npm run build".encode("utf-8"),
                "text/plain; charset=utf-8",
            )
            return
        relative = path[len("/portal") :].lstrip("/")
        decoded = [decode_static_segment(s) for s in relative.split("/") if s]
        if any(seg is None for seg in decoded):
            respond(handler, 404, b"not found", "text/plain; charset=utf-8")
            return
        segments = [seg for seg in decoded if seg]
        target = (root / "/".join(segments)).resolve() if segments else root / "index.html"
        if target != root and root not in target.parents:
            respond(handler, 404, b"not found", "text/plain; charset=utf-8")
            return
        if not target.is_file():
            target = root / "index.html"
        from v2.fde import static_assets as static_assets_mod

        req_headers = getattr(handler, "headers", None)
        resolved_resp = static_assets_mod.resolve_static_response(
            root,
            target,
            accept_encoding=str(req_headers.get("Accept-Encoding") or "") if req_headers is not None else "",
            if_none_match=str(req_headers.get("If-None-Match") or "") if req_headers is not None else "",
        )
        suffix = target.suffix.lower()
        ctype = STATIC_TYPES.get(suffix, "application/octet-stream")
        extra_headers = list(resolved_resp["headers"])
        if int(resolved_resp["status"]) == 304:
            handler.send_response(304)
            handler.send_header("Cache-Control", str(resolved_resp["cache_control"]))
            handler.send_header("X-Content-Type-Options", "nosniff")
            for hk, hv in extra_headers:
                handler.send_header(hk, hv)
            handler.end_headers()
            return
        if suffix != ".html" and "immutable" in str(resolved_resp["cache_control"]):
            body = bytes(resolved_resp["body"])
            handler.send_response(200)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Cache-Control", str(resolved_resp["cache_control"]))
            for hk, hv in extra_headers:
                handler.send_header(hk, hv)
            handler.end_headers()
            try:
                handler.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):  # pragma: no cover
                pass
            return
        respond(handler, 200, bytes(resolved_resp["body"]), ctype, headers=extra_headers, cache=suffix != ".html")
    except Exception as exc:  # noqa: BLE001
        respond(
            handler,
            500,
            f"Portal 静态资源错误：{type(exc).__name__}".encode("utf-8"),
            "text/plain; charset=utf-8",
        )


def build_attestation_view(
    data_dir: Path,
    engagement_id: str,
    *,
    portal_snapshots_mod: Any,
    fde_plugin_mount_mod: Any,
    fde_vendor_gov_mod: Any,
    fde_ext_receipts_mod: Any,
    session_email: str = "",
    smtp_ready: bool = False,
) -> dict[str, Any]:
    """客户侧只读脱敏治理、能力包、环境真伪诚实披露与交付验真证明（独立于 /engagement，不改动客户审批快照 SHA）。"""
    try:
        portal_snapshots_mod.unpublished_payload(data_dir, engagement_id)
    except portal_snapshots_mod.SnapshotError as exc:
        raise HttpError(404, "not_found", "Engagement 不存在") from exc

    pm = fde_plugin_mount_mod.summarize_plugin_mount(data_dir, engagement_id)
    profile = fde_vendor_gov_mod.load_operating_profile(data_dir, engagement_id)
    receipts = fde_ext_receipts_mod.summarize_external_receipts(data_dir, engagement_id)

    sanitized_plugins = [
        {
            "plugin_id": str(item.get("plugin_id") or ""),
            "version": str(item.get("version") or ""),
            "plugin_kind": str(item.get("plugin_kind") or ""),
            "content_sha256": str(item.get("content_sha256") or ""),
            "requires_local_only": bool(item.get("requires_local_only")),
            "rubrics_count": int(item.get("rubrics_count") or 0),
        }
        for item in (pm.get("plugins") or [])
        if isinstance(item, Mapping)
    ]
    from v2.fde import api as fde_api_mod
    from v2.fde import clause_registry as fde_clauses_mod
    from v2.fde import exec_brief as fde_exec_brief_mod
    from v2.fde import golden_eval as fde_golden_mod
    from . import accounts as portal_accounts_mod
    from . import milestones as portal_milestones_mod
    from . import prototypes as portal_prototypes_mod

    try:
        ev_items = list(fde_api_mod.engagement_detail(data_dir, engagement_id).get("evidence") or [])
    except (KeyError, OSError, ValueError):
        try:
            ev_items = fde_api_mod._evidence(data_dir, engagement_id)
        except (OSError, ValueError):
            ev_items = []
    honesty_disclosure = fde_exec_brief_mod.build_client_honesty_disclosure(ev_items)
    cur_sha = ""
    try:
        cur_sha = portal_snapshots_mod.current_snapshot_sha(data_dir, engagement_id)
    except (portal_snapshots_mod.SnapshotError, ValueError, OSError):
        cur_sha = ""
    clean_email = str(session_email or "").strip().lower()
    totp_enrolled = False
    account_activated = False
    if clean_email:
        acc = portal_accounts_mod._load_account(data_dir, engagement_id, clean_email)
        if acc is not None and not acc.revoked_at:
            account_activated = True
            totp_enrolled = bool(acc.totp_enabled)
    offline_code_avail = bool(
        cur_sha
        and portal_accounts_mod.has_active_offline_code(
            data_dir,
            engagement_id=engagement_id,
            email=clean_email,
            snapshot_sha256=cur_sha,
        )
    )

    return {
        "schema_version": "1.0",
        "engagement_id": engagement_id,
        "compliance_profile": str(profile.get("compliance_profile") or "standard"),
        "plugin_mount": {
            "status": str(pm.get("status") or "none"),
            "active_bundle_sha256": str(pm.get("active_bundle_sha256") or ""),
            "trust_tier": str(pm.get("trust_tier") or ""),
            "requires_local_only": bool(pm.get("requires_local_only")),
            "allowed_data_levels": [str(x) for x in (pm.get("allowed_data_levels") or [])],
            "rubrics_count": int(pm.get("rubrics_count") or 0),
            "redlines_count": int(pm.get("redlines_count") or 0),
            "plugins": sanitized_plugins,
        },
        "receipts_attestation": {
            "status": str(receipts.get("status") or "ok"),
            "data_quality_count": int(receipts.get("data_quality_count") or 0),
            "data_quality_blocking_count": int(receipts.get("data_quality_blocking_count") or 0),
            "tool_run_count": int(receipts.get("tool_run_count") or 0),
            "verified_tool_run_count": int(receipts.get("verified_tool_run_count") or 0),
            "tool_run_blocking_count": int(receipts.get("tool_run_blocking_count") or 0),
            "l3_acceptance": bool(receipts.get("l3_acceptance", False)),
            "dba_reviewed": bool(receipts.get("dba_reviewed", False)),
        },
        "delivery_verification_attestation": fde_golden_mod.build_portal_delivery_verification_attestation(
            data_dir,
            engagement_id,
        ),
        "honesty_disclosure": honesty_disclosure,
        "clause_registry": fde_clauses_mod.portal_clause_registry_view(data_dir, engagement_id),
        "milestones": portal_milestones_mod.list_milestones_client_view(data_dir, engagement_id),
        "prototypes": portal_prototypes_mod.list_prototypes_client_view(data_dir, engagement_id),
        "go_live_auth_capabilities": {
            "smtp_ready": bool(smtp_ready),
            "offline_code_available": offline_code_avail,
            "totp_enrolled": totp_enrolled,
            "account_activated": account_activated,
        },
    }
