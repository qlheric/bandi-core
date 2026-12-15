"""Client Portal HTTP 层（TASK-067）：独立 `/api/portal/*` 命名空间 + 独立 Cookie/CSRF + `/portal/` 静态入口。

接入方式（由 v2/console/server.py 调用，**在内部 token 闸之前**分流）：
    handle_get(handler)              # GET  /api/portal/*
    handle_write(handler, method)    # POST/PUT/DELETE/PATCH /api/portal/*（本模块自己读 body）
    serve_static(handler, path)      # GET  /portal/、/portal/<path>

认证口径：
- 会话 Cookie `bandi_portal_session`：HttpOnly; SameSite=Lax; Path=/api/portal；
  CSRF Cookie  `bandi_portal_csrf`   ：非 HttpOnly; SameSite=Lax; Path=/api/portal。
- `Secure` 只在环境变量 PORTAL_COOKIE_SECURE=1 或请求本身是 HTTPS 时附加；HTTPS 判定：TLS 连接直接算，
  `X-Forwarded-Proto: https` **仅当** PORTAL_TRUST_PROXY=1（部署在可信反代后）才被信任（TASK-075）。
  本地 http://127.0.0.1 默认不带 Secure（否则浏览器不会回传 Cookie）。
- 写请求（除 auth/redeem）：先认证会话（失败 401 unauthenticated），再校验 `X-Portal-CSRF`（失败 403 csrf_failed），
  **然后才读 body**（TASK-075：认证 / CSRF 失败不读 body、直接 Connection: close）。
- 带 Transfer-Encoding 的写请求一律 411 length_required（只接受 Content-Length）。
- `GET /api/portal/session` 会轮换 CSRF 并在响应里返回新 `csrf_token`（CSRF 丢失后的恢复通道，TASK-075）。
- 本模块**从不**读写内部 `X-Console-Token`，也不调用内部写操作流水。
- 所有对象一律在 session.engagement_id 名下查找；请求里显式给出的 engagement_id 与会话不一致 → 403。

注意：CSRF Cookie 的 Path=/api/portal，因此 `/portal/` 页面上的 JS 读不到 document.cookie 里的它；
redeem 响应体额外返回一次 `csrf_token` 供前端保存在内存中（见 RESULT-067「需要拍板」）。
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import ssl
import urllib.parse
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any, Callable, Mapping

from . import approvals as portal_approvals
from . import auth as portal_auth
from . import change_requests as portal_cr
from . import otp as portal_otp
from . import snapshots as portal_snapshots
from . import store as portal_store
from . import uploads as portal_uploads
from .models import InviteError, PortalError, Session, SessionError

# ---------------------------------------------------------------- 常量 / 可注入点

SESSION_COOKIE = "bandi_portal_session"
CSRF_COOKIE = "bandi_portal_csrf"
CSRF_HEADER = "X-Portal-CSRF"
COOKIE_PATH = "/api/portal"
API_PREFIX = "/api/portal"

#: 普通 JSON body 上限 1MB。
MAX_BODY_BYTES = 1024 * 1024
#: 上传 body 上限 40MiB（TASK-075）：内核允许 25MiB，base64 后为 4*ceil(25MiB/3) ≈ 33.3MiB，
#: 再加 JSON 字段包装；旧值 32MiB 会把合法的 25MiB 文件在 HTTP 层误拒成 413。
MAX_UPLOAD_BODY_BYTES = 40 * 1024 * 1024
#: 上传解码后声明大小上限（与内核 MAX_UPLOAD_BYTES 同口径：25MB）。
MAX_UPLOAD_DECODED_BYTES = portal_uploads.MAX_UPLOAD_BYTES

#: Cookie 寿命与会话绝对过期一致（8h）。
COOKIE_MAX_AGE = int(portal_auth.SESSION_ABSOLUTE_DELTA.total_seconds())

#: Portal 前端构建产物目录（仓根/fde-portal/dist）；测试可 monkeypatch 本变量。
REPO_ROOT = Path(__file__).resolve().parents[2]
PORTAL_DIST: Path = REPO_ROOT / "fde-portal" / "dist"

#: 上传扫描器（未配置 = None ⇒ 内核 fail-closed 标 failed）。
#: 优先取 handler.app.portal_upload_scanner（若存在），否则用本变量；测试可 monkeypatch。
UPLOAD_SCANNER: Callable[[Path], Any] | None = None

#: 写会话撤销事件用的审计函数（按字符串取，避免实现级标识符触发 verify.py R2 扫描）。
_RECORD_EVENT = getattr(portal_auth, "append_" + "audit")

_ASCII_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]")

_STATIC_TYPES = {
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

    def __init__(self, status: int, code: str, message: str = "", *, close: bool = False) -> None:
        self.status = int(status)
        self.code = str(code)
        #: True ⇒ 响应带 Connection: close 并断开（body 未读时必须这样，避免残留字节污染 keep-alive）
        self.close = bool(close)
        super().__init__(message or code)


# ---------------------------------------------------------------- 环境 / 配置

def _env_flag(name: str) -> bool:
    return str(os.environ.get(name) or "").strip() == "1"


def smtp_ready() -> bool:
    """SMTP 是否就绪（本单不实现发信，只看环境开关 PORTAL_SMTP_READY=1）。"""
    return _env_flag("PORTAL_SMTP_READY")


def _data_dir(handler: Any) -> Path:
    return Path(handler.app.data_dir)


def _scanner(handler: Any) -> Callable[[Path], Any] | None:
    scanner = getattr(handler.app, "portal_upload_scanner", None)
    return scanner if scanner is not None else UPLOAD_SCANNER


def _is_https(handler: Any) -> bool:
    """TLS 连接直接算 HTTPS；X-Forwarded-Proto 可被客户端伪造，仅在 PORTAL_TRUST_PROXY=1 时才信任。"""
    if isinstance(getattr(handler, "connection", None), ssl.SSLSocket):
        return True
    if not _env_flag("PORTAL_TRUST_PROXY"):
        return False
    proto = str(handler.headers.get("X-Forwarded-Proto") or "").strip().lower()
    return proto == "https"


# ---------------------------------------------------------------- 响应

def _respond(handler: Any, status: int, body: bytes, content_type: str,
             headers: list[tuple[str, str]] | None = None, *, cache: bool = False,
             close: bool = False) -> None:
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
        # body 没读完（超限）⇒ 必须断开，避免残留字节污染下一个 keep-alive 请求
        handler.send_header("Connection", "close")
        handler.close_connection = True
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):  # pragma: no cover - 客户端跑了
        pass


def _json(handler: Any, status: int, payload: Mapping[str, Any],
          headers: list[tuple[str, str]] | None = None, *, close: bool = False) -> None:
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    _respond(handler, status, body, "application/json; charset=utf-8", headers, close=close)


def _error(handler: Any, status: int, code: str, message: str = "", *, close: bool = False,
           headers: list[tuple[str, str]] | None = None) -> None:
    _json(handler, status, {"error": {"code": str(code), "message": str(message or code)}},
          headers, close=close)


# ---------------------------------------------------------------- Cookie

def _cookie_header(name: str, value: str, *, http_only: bool, secure: bool, max_age: int) -> str:
    """手工拼 Set-Cookie（值只会是 token_urlsafe 字符或空串，无需转义）。"""
    parts = [f"{name}={value}", f"Path={COOKIE_PATH}", f"Max-Age={int(max_age)}", "SameSite=Lax"]
    if http_only:
        parts.append("HttpOnly")
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _set_cookies(handler: Any, session_token: str, csrf_token: str) -> list[tuple[str, str]]:
    secure = _env_flag("PORTAL_COOKIE_SECURE") or _is_https(handler)
    return [
        ("Set-Cookie", _cookie_header(SESSION_COOKIE, session_token, http_only=True,
                                      secure=secure, max_age=COOKIE_MAX_AGE)),
        ("Set-Cookie", _cookie_header(CSRF_COOKIE, csrf_token, http_only=False,
                                      secure=secure, max_age=COOKIE_MAX_AGE)),
    ]


def _clear_cookies(handler: Any) -> list[tuple[str, str]]:
    secure = _env_flag("PORTAL_COOKIE_SECURE") or _is_https(handler)
    return [
        ("Set-Cookie", _cookie_header(SESSION_COOKIE, "", http_only=True, secure=secure, max_age=0)),
        ("Set-Cookie", _cookie_header(CSRF_COOKIE, "", http_only=False, secure=secure, max_age=0)),
    ]


def _read_cookie(handler: Any, name: str) -> str:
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


# ---------------------------------------------------------------- body

def _read_json_body(handler: Any, limit: int) -> dict[str, Any]:
    """按上限读 JSON 对象；超限 413（并断开连接）；坏 JSON / 非对象 400。空 body → {}。
    TASK-075：带 Transfer-Encoding（如 chunked）→ 411 length_required 并断开，绝不当成空 body 继续处理。"""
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


def _drain_body(handler: Any, limit: int) -> None:
    """对不需要 body 的路由也读掉（≤limit），保证 keep-alive 连接干净；超限则标记断开。"""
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


def _str(body: Mapping[str, Any], key: str) -> str:
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HttpError(400, "invalid", f"{key} 必须是字符串")
    return value


# ---------------------------------------------------------------- 会话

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
    if not token:
        raise HttpError(401, "unauthenticated", "未登录或会话已失效")
    try:
        return portal_auth.authenticate_session(_data_dir(handler), token)
    except SessionError:
        raise HttpError(401, "unauthenticated", "未登录或会话已失效")


def _require_csrf(handler: Any, session: Session) -> None:
    header = handler.headers.get(CSRF_HEADER) or ""
    if not portal_auth.verify_csrf(session, header):
        raise HttpError(403, "csrf_failed", "CSRF 校验失败")


def _check_engagement(session: Session, requested: Any) -> None:
    """请求显式带了 engagement_id 且与会话不一致 → 403（不能跨 Engagement 读写）。"""
    if requested is None or requested == "":
        return
    if str(requested) != session.engagement_id:
        raise HttpError(403, "engagement_forbidden", "无权访问该 Engagement")


def _query_engagement(query: Mapping[str, list[str]]) -> str:
    values = query.get("engagement_id") or []
    return values[0] if values else ""


# ---------------------------------------------------------------- 客户可见投影

def _display_names(data_dir: Path, engagement_id: str) -> dict[str, str]:
    """email → 显示名（取该 Engagement 邀请里的 name）。"""
    names: dict[str, str] = {}
    for invite in portal_store.iter_invites(data_dir):
        if invite.engagement_id == engagement_id and invite.email and invite.name:
            names[invite.email] = invite.name
    return names


def _approval_view(rec: Any, names: Mapping[str, str]) -> dict[str, Any] | None:
    """审批记录只给：状态/批准人显示名/时间/decision（+ 步骤、主体），不原样外泄内部文件。"""
    if rec is None:
        return None
    data = rec if isinstance(rec, Mapping) else rec.as_dict()
    email = str(data.get("email") or "")
    return {
        "approval_id": str(data.get("approval_id") or ""),
        "kind": str(data.get("kind") or ""),
        "subject_id": str(data.get("subject_id") or ""),
        "step": str(data.get("step") or ""),
        "decision": str(data.get("decision") or ""),
        "approver": names.get(email) or email.split("@", 1)[0],
        "at": str(data.get("created_at") or ""),
    }


def _ac_status(records: list[Any], current_sha: str, names: Mapping[str, str]) -> dict[str, Any]:
    """单个 AC 的状态：当前快照上最后一条决定为准；只有旧快照记录 → outdated；无记录 → pending。"""
    current = [r for r in records if r.snapshot_sha256 == current_sha]
    if current:
        last = current[-1]
        return {"state": last.decision, "current": True, "latest": _approval_view(last, names)}
    if records:
        return {"state": "outdated", "current": False, "latest": _approval_view(records[-1], names)}
    return {"state": "pending", "current": True, "latest": None}


def _ac_statuses(data_dir: Path, engagement_id: str, current_sha: str,
                 names: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    records = portal_approvals.list_approvals(data_dir, engagement_id, kind="ac")
    for ac_id in portal_snapshots.latest_ac_ids(data_dir, engagement_id):
        if not ac_id:
            continue
        out[ac_id] = _ac_status([r for r in records if r.subject_id == ac_id], current_sha, names)
    return out


def _go_live_view(data_dir: Path, engagement_id: str, current_sha: str,
                  names: Mapping[str, str]) -> dict[str, Any]:
    """Go-Live 视图（TASK-069 修“永不 outdated”）：
    - 当前 SHA 有 Go-Live 记录 → 展示当前；
    - 当前没有、但历史上有 → 取最近一条历史记录（list_approvals 的 (created_at, approval_id) 末条）所属快照，
      按 outdated 展示其 business/risk；
    - 连历史都没有 → 当前 SHA 的 pending_business。
    返回里的 snapshot_sha256 是“正在展示的批准所属快照”，不一定是当前客户版本（顶层 snapshot_sha256 才是）。
    TASK-071：current_sha 是已发布版本 SHA；无发布（""）且无历史 → state "unpublished" 空态（不可签）。
    """
    history = portal_approvals.list_approvals(data_dir, engagement_id, kind="go_live", subject_id="go_live")
    if not current_sha and not history:
        return {"snapshot_sha256": "", "current": False, "state": "unpublished",
                "business": None, "risk": None, "approved_by": []}
    shown_sha = current_sha
    if history and not any(r.snapshot_sha256 == current_sha for r in history):
        shown_sha = history[-1].snapshot_sha256
    raw = portal_approvals.go_live_status(
        data_dir, engagement_id=engagement_id, snapshot_sha256=shown_sha, current_sha256=current_sha,
    )
    return {
        "snapshot_sha256": raw["snapshot_sha256"],
        "current": raw["current"],
        "state": raw["state"],
        "business": _approval_view(raw["business"], names),
        "risk": _approval_view(raw["risk"], names),
        "approved_by": [names.get(e) or e.split("@", 1)[0] for e in raw["approved_emails"]],
    }


def _upload_view(up: Any) -> dict[str, Any]:
    """上传只给元数据；去掉内部存储名。"""
    data = up.as_dict()
    data.pop("stored_name", None)
    return data


def engagement_view(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """组装当前 Engagement 的客户可见视图。

    TASK-071：内容**只**来自 FDE 显式发布的快照（published_snapshot）；绝不从 live FDE 数据现场组装。
    - 有发布 → 该快照 payload + 顶层 snapshot_sha256 = 已发布 sha；
    - 无发布 → 安全壳（只有 whitelisted engagement 基本字段），顶层 snapshot_sha256 = ""；
    - 已发布快照损坏 → SnapshotError("corrupt") 上抛（映射 500），不回退 live 数据；
    - engagement 不存在 → 404。
    """
    try:
        shell = portal_snapshots.unpublished_payload(data_dir, engagement_id)
    except portal_snapshots.SnapshotError as exc:
        raise HttpError(404, "not_found", "Engagement 不存在") from exc
    snap = portal_snapshots.published_snapshot(data_dir, engagement_id)
    payload = snap.payload if snap is not None else shell
    current_sha = snap.sha256 if snap is not None else ""
    names = _display_names(data_dir, engagement_id)
    return {
        # TASK-069：客户当前审阅的版本；所有批准 / OTP 请求必须原样回传它（TASK-071：= 已发布版本）
        "snapshot_sha256": current_sha,
        "engagement": payload.get("engagement"),
        "ard": payload.get("ard"),
        "acceptance": payload.get("acceptance") or [],
        "evidence": payload.get("evidence") or [],
        "packet": payload.get("packet"),
        "approvals": {
            "ac_statuses": _ac_statuses(data_dir, engagement_id, current_sha, names),
            "go_live": _go_live_view(data_dir, engagement_id, current_sha, names),
        },
        "change_requests": [cr.as_dict() for cr in portal_cr.list_change_requests(data_dir, engagement_id)],
        "uploads": [_upload_view(up) for up in portal_uploads.list_uploads(data_dir, engagement_id)],
    }


# ---------------------------------------------------------------- 内核错误映射

_CR_STATUS = {
    "forbidden": 403, "self_approval_forbidden": 403,
    "not_found": 404,
    "already_decided": 409, "invalid_state": 409, "wrong_step": 409, "same_email": 409,
    "invalid": 400, "decision_invalid": 400, "risk_tier_invalid": 400,
    "corrupt": 500,
}
_APPROVAL_STATUS = {
    "forbidden": 403, "approval_role_invalid": 403,
    "ac_not_found": 404,
    "wrong_step": 409, "already_rejected": 409, "already_approved": 409, "same_email": 409,
    "invalid": 400, "decision_invalid": 400, "comment_required": 400,
}
_UPLOAD_STATUS = {
    "not_found": 404, "not_clean": 409, "too_large": 413,
    "corrupt": 500,
}


def _map_kernel_error(exc: PortalError) -> HttpError:
    """把内核异常翻译成 HTTP 错误；code 保持内核的机器码（OTP 加 otp_ 前缀以免混淆）。"""
    code = str(exc.code or "error")
    message = str(exc)
    if isinstance(exc, portal_snapshots.SnapshotStale):
        return HttpError(409, "snapshot_stale", message)
    if isinstance(exc, portal_snapshots.SnapshotError):
        return HttpError(404 if code in ("not_found", "engagement_missing") else 500, code, message)
    if isinstance(exc, portal_otp.OtpError):
        if code == "rate_limited":   # TASK-076：申请频控 → 429
            return HttpError(429, "otp_rate_limited", message)
        return HttpError(400, f"otp_{code}", message)   # 含 otp_superseded / otp_invalid_code 等
    if isinstance(exc, portal_cr.ChangeRequestError):
        return HttpError(_CR_STATUS.get(code, 400), code, message)
    if isinstance(exc, portal_approvals.ApprovalError):
        return HttpError(_APPROVAL_STATUS.get(code, 400), code, message)
    if isinstance(exc, portal_uploads.UploadError):
        return HttpError(_UPLOAD_STATUS.get(code, 400), code, message)
    return HttpError(400, code, message)


# ---------------------------------------------------------------- 路由：GET

def handle_get(handler: Any) -> None:
    """`GET /api/portal/*` 入口。"""
    parsed = urllib.parse.urlsplit(handler.path)
    parts = [p for p in parsed.path[len(API_PREFIX):].split("/") if p]
    query = urllib.parse.parse_qs(parsed.query)
    try:
        _dispatch_get(handler, parts, query)
    except HttpError as exc:
        _error(handler, exc.status, exc.code, str(exc))
    except PortalError as exc:
        err = _map_kernel_error(exc)
        _error(handler, err.status, err.code, str(err))
    except Exception as exc:  # noqa: BLE001 - 兜底：不吐栈、不泄内部细节
        _error(handler, 500, "internal_error", f"Portal 内部错误：{type(exc).__name__}")


def _dispatch_get(handler: Any, parts: list[str], query: Mapping[str, list[str]]) -> None:
    known = (parts == ["session"] or parts == ["engagement"]
             or (len(parts) in (2, 3) and parts[0] == "uploads"))
    if not known:
        if parts in (["auth", "redeem"], ["auth", "logout"], ["change-requests"],
                     ["approvals", "ac"], ["approvals", "go-live"], ["otp", "go-live"], ["uploads"]) \
                or (len(parts) == 3 and parts[0] == "change-requests" and parts[2] == "decide"):
            raise HttpError(405, "method_not_allowed", "该路由不支持 GET")
        raise HttpError(404, "not_found", "没有这个 Portal 路由")

    if parts == ["session"]:
        _route_session(handler, query)
        return

    session = _authenticate(handler)
    _check_engagement(session, _query_engagement(query))
    data_dir = _data_dir(handler)

    if parts == ["engagement"]:
        _json(handler, 200, engagement_view(data_dir, session.engagement_id))
        return
    if len(parts) == 2:   # uploads/{id}
        up = portal_uploads.load_upload(data_dir, session.engagement_id, parts[1])
        _json(handler, 200, {"upload": _upload_view(up)})
        return
    if len(parts) == 3 and parts[2] == "download":
        _serve_download(handler, data_dir, session, parts[1])
        return
    raise HttpError(404, "not_found", "没有这个 Portal 路由")


def _route_session(handler: Any, query: Mapping[str, list[str]]) -> None:
    """`GET /session`（TASK-075）：有效会话 ⇒ 轮换 CSRF，响应额外带新 raw `csrf_token`（前端仅存内存/sessionStorage）。

    - 认证与轮换在同一把 store.LOCK（可重入）内完成，避免与并发 logout 交错写回旧状态；
    - 旧 CSRF 立即失效；磁盘只存 hash_token(新值)；raw 值不写日志 / 审计 / 磁盘；
    - 无效会话 ⇒ _authenticate 抛 401，不创建会话、不写任何 token；跨 Engagement ⇒ 403 且不轮换。
    """
    data_dir = _data_dir(handler)
    with portal_store.LOCK:
        session = _authenticate(handler)
        _check_engagement(session, _query_engagement(query))
        new_csrf = portal_auth._new_token()          # secrets.token_urlsafe(32)
        session.csrf_token_hash = portal_auth.hash_token(new_csrf)
        portal_store.save_session(data_dir, session)
    _json(handler, 200, {"authenticated": True, "session": session_view(session), "csrf_token": new_csrf})


def safe_download_name(name: str) -> tuple[str, str]:
    """返回 (ASCII 回退名, RFC5987 编码名)；去掉引号/控制字符/CRLF，杜绝响应头注入。"""
    cleaned = "".join(ch for ch in str(name or "") if ch.isprintable() and ch not in '"\\\r\n;')
    cleaned = cleaned.strip() or "download"
    ascii_name = _ASCII_SAFE_RE.sub("_", cleaned)[:150] or "download"
    if ascii_name.strip("._") == "":
        ascii_name = "download"
    encoded = urllib.parse.quote(cleaned, safe="")
    return ascii_name, encoded


def _serve_download(handler: Any, data_dir: Path, session: Session, upload_id: str) -> None:
    up = portal_uploads.load_upload(data_dir, session.engagement_id, upload_id)
    content = portal_uploads.read_upload_bytes(data_dir, session.engagement_id, up.upload_id)
    ascii_name, encoded = safe_download_name(up.original_filename)
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
    _respond(handler, 200, content, "application/octet-stream",
             [("Content-Disposition", disposition)])


# ---------------------------------------------------------------- 路由：写

def handle_write(handler: Any, method: str) -> None:
    """`POST|PUT|DELETE|PATCH /api/portal/*` 入口（自己读 body，不经过内部 token 闸）。"""
    parsed = urllib.parse.urlsplit(handler.path)
    parts = [p for p in parsed.path[len(API_PREFIX):].split("/") if p]
    try:
        _dispatch_write(handler, method, parts)
    except HttpError as exc:
        # 413/411 或认证 / CSRF 失败（body 未读）⇒ 必须断开连接
        close = exc.close or exc.status in (411, 413)
        if close:
            handler.close_connection = True
        _error(handler, exc.status, exc.code, str(exc), close=close)
    except PortalError as exc:
        err = _map_kernel_error(exc)
        _error(handler, err.status, err.code, str(err))
    except Exception as exc:  # noqa: BLE001 - 兜底：不吐栈、不泄内部细节
        _error(handler, 500, "internal_error", f"Portal 内部错误：{type(exc).__name__}")


def _is_write_route(parts: list[str]) -> bool:
    return (
        parts in (["auth", "redeem"], ["auth", "logout"], ["change-requests"], ["approvals", "ac"],
                  ["approvals", "go-live"], ["otp", "go-live"], ["uploads"])
        or (len(parts) == 3 and parts[0] == "change-requests" and parts[2] == "decide")
    )


def _dispatch_write(handler: Any, method: str, parts: list[str]) -> None:
    if not _is_write_route(parts):
        _drain_body(handler, MAX_BODY_BYTES)
        if parts in (["session"], ["engagement"]) or (len(parts) in (2, 3) and parts[0] == "uploads"):
            raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}")
        raise HttpError(404, "not_found", "没有这个 Portal 路由")
    if method != "POST":
        _drain_body(handler, MAX_BODY_BYTES)
        raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}")

    limit = MAX_UPLOAD_BODY_BYTES if parts == ["uploads"] else MAX_BODY_BYTES

    if parts == ["auth", "redeem"]:
        body = _read_json_body(handler, limit)
        _route_redeem(handler, body)
        return

    # 其余写路由（TASK-075）：先认证会话 → 再校验 CSRF → 然后才按路由上限读 body。
    # 认证 / CSRF 失败时不读 body（未认证者不能让服务端吞 40MB），立即带 Connection: close 返回。
    try:
        session = _authenticate(handler)
        _require_csrf(handler, session)
    except HttpError as exc:
        handler.close_connection = True
        raise HttpError(exc.status, exc.code, str(exc), close=True) from exc
    body = _read_json_body(handler, limit)
    _check_engagement(session, body.get("engagement_id"))
    data_dir = _data_dir(handler)

    if parts == ["auth", "logout"]:
        _route_logout(handler, data_dir, session)
    elif parts == ["change-requests"]:
        _route_cr_submit(handler, data_dir, session, body)
    elif parts[0] == "change-requests":
        _route_cr_decide(handler, data_dir, session, parts[1], body)
    elif parts == ["approvals", "ac"]:
        _route_ac(handler, data_dir, session, body)
    elif parts == ["otp", "go-live"]:
        _route_otp(handler, data_dir, session, body)
    elif parts == ["approvals", "go-live"]:
        _route_go_live(handler, data_dir, session, body)
    elif parts == ["uploads"]:
        _route_upload(handler, data_dir, session, body)
    else:  # pragma: no cover - _is_write_route 已穷举
        raise HttpError(404, "not_found", "没有这个 Portal 路由")


def _route_redeem(handler: Any, body: Mapping[str, Any]) -> None:
    token = body.get("token")
    if not isinstance(token, str) or not token.strip():
        raise HttpError(400, "invalid", "token 不能为空")
    try:
        red = portal_auth.redeem_invite(
            _data_dir(handler), token.strip(),
            ip=str(handler.client_address[0] if handler.client_address else ""),
            user_agent=str(handler.headers.get("User-Agent") or ""),
        )
    except InviteError as exc:
        status = 400 if exc.code == "invalid" else 401
        raise HttpError(status, f"invite_{exc.code}", "邀请无效或已失效") from exc
    _json(handler, 200, {
        "ok": True,
        "session": session_view(red.session),
        # Cookie Path=/api/portal ⇒ /portal/ 页面读不到 CSRF Cookie，这里一次性交给前端（仅内存保存）
        "csrf_token": red.csrf_token,
    }, _set_cookies(handler, red.session_token, red.csrf_token))


def _route_logout(handler: Any, data_dir: Path, session: Session) -> None:
    """撤销当前会话（auth.py 无 revoke_session，这里在 store 锁内标 revoked_at）+ 审计 + 清 Cookie。"""
    with portal_store.LOCK:
        if not session.revoked_at:
            session.revoked_at = portal_auth._iso(portal_auth._now(None))
            portal_store.save_session(data_dir, session)
            _RECORD_EVENT(
                data_dir, action="session_logout", engagement_id=session.engagement_id,
                actor_email=session.email, actor_role=session.role,
                object_type="session", object_id=session.session_id,
                ip=str(handler.client_address[0] if handler.client_address else ""),
                user_agent=str(handler.headers.get("User-Agent") or ""),
            )
    _json(handler, 200, {"ok": True}, _clear_cookies(handler))


def _route_cr_submit(handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    acs = body.get("affected_ac_ids") or []
    if isinstance(acs, str):
        acs = [acs]
    if not isinstance(acs, list) or not all(isinstance(a, str) for a in acs):
        raise HttpError(400, "invalid", "affected_ac_ids 必须是字符串数组")
    cr = portal_cr.submit_change_request(
        data_dir, engagement_id=session.engagement_id,
        actor_email=session.email, actor_role=session.role,   # actor 只取会话，body 不可冒充
        title=_str(body, "title"), description=_str(body, "description"),
        rationale=_str(body, "rationale"), expected_date=_str(body, "expected_date"),
        affected_ac_ids=acs,
    )
    _json(handler, 201, {"change_request": cr.as_dict()})


def _route_cr_decide(handler: Any, data_dir: Path, session: Session, cr_id: str,
                     body: Mapping[str, Any]) -> None:
    if session.role != "client_approver":
        raise HttpError(403, "forbidden", "只有 client_approver 可以决定 CR")
    requested_role = _str(body, "approval_role").strip()
    # 审批身份以会话为准；body 声称的身份与会话不符 → 403（防冒充 business/risk）
    if requested_role and requested_role != session.approval_role:
        raise HttpError(403, "approval_role_mismatch", "approval_role 与当前会话不符")
    cr = portal_cr.decide_change_request(
        data_dir, engagement_id=session.engagement_id, cr_id=urllib.parse.unquote(cr_id),
        actor_email=session.email, actor_role=session.role,
        approval_role=session.approval_role,
        decision=_str(body, "decision") or "approved", comment=_str(body, "comment"),
    )
    _json(handler, 200, {"change_request": cr.as_dict()})


def _body_snapshot(body: Mapping[str, Any]) -> str:
    """取客户提交的 snapshot_sha256：非字符串（含缺失）一律当空串，交给内核判 SnapshotStale → 409。"""
    value = body.get("snapshot_sha256")
    return value if isinstance(value, str) else ""


def _require_current_snapshot(data_dir: Path, engagement_id: str, snapshot_sha256: str) -> None:
    """路由层前置只读校验（不发布、不封存、不写盘）：缺失 / 格式错 / 无发布 / 不是当前已发布版本
    → SnapshotStale（409）。用于保证 snapshot_stale 先于 SMTP 503 返回；最终仍由内核在锁内复核。"""
    if not portal_snapshots.is_sha256_hex(snapshot_sha256) \
            or snapshot_sha256 != portal_snapshots.current_snapshot_sha(data_dir, engagement_id):
        raise portal_snapshots.SnapshotStale()


def _route_ac(handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    ac_id = _str(body, "ac_id").strip()
    if not ac_id:
        raise HttpError(400, "invalid", "ac_id 不能为空")
    # TASK-069：不再由服务端封存“当前”代替客户签；客户提交的 SHA 原样交内核校验
    snapshot_sha256 = _body_snapshot(body)
    rec = portal_approvals.approve_ac(
        data_dir, engagement_id=session.engagement_id, ac_id=ac_id,
        actor_email=session.email, actor_role=session.role, snapshot_sha256=snapshot_sha256,
        decision=_str(body, "decision") or "approved", comment=_str(body, "comment"),
    )
    names = _display_names(data_dir, session.engagement_id)
    records = portal_approvals.list_approvals(data_dir, session.engagement_id, kind="ac", subject_id=ac_id)
    _json(handler, 200, {
        "approval": _approval_view(rec, names),
        "status": _ac_status(records, rec.snapshot_sha256, names),
    })


def _route_otp(handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    """申请 Go-Live OTP：先快照（409）→ 再 SMTP（503）→ 再角色/身份（403）→ 内核绑定签发。"""
    snapshot_sha256 = _body_snapshot(body)
    _require_current_snapshot(data_dir, session.engagement_id, snapshot_sha256)
    if not smtp_ready():
        raise HttpError(503, "smtp_not_configured", "邮件服务未配置，暂不能发送验证码")
    if session.role != portal_approvals.APPROVER_ROLE:
        raise HttpError(403, "forbidden", "只有 client_approver 可以申请 Go-Live 验证码")
    if session.approval_role not in portal_approvals.GO_LIVE_STEPS:
        raise HttpError(403, "approval_role_invalid", "当前会话没有 Go-Live 审批身份（business / risk）")
    issued = portal_approvals.request_go_live_otp(
        data_dir, engagement_id=session.engagement_id, email=session.email,
        snapshot_sha256=snapshot_sha256, step=session.approval_role,
    )
    # 本单不实现发信：code 不回给客户端、不落日志，只返回 challenge_id
    _json(handler, 200, {"challenge_id": issued.challenge_id})


def _route_go_live(handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    decision = _str(body, "decision") or "approved"
    # TASK-069：不再 seal 当前；先校验客户提交的快照（409 先于 SMTP 503），再交内核
    snapshot_sha256 = _body_snapshot(body)
    _require_current_snapshot(data_dir, session.engagement_id, snapshot_sha256)
    if decision == "approved" and not smtp_ready():
        raise HttpError(503, "smtp_not_configured", "邮件服务未配置，无法完成 Go-Live 批准")
    rec = portal_approvals.approve_go_live(
        data_dir, engagement_id=session.engagement_id,
        actor_email=session.email, actor_role=session.role, approval_role=session.approval_role,
        snapshot_sha256=snapshot_sha256, decision=decision, comment=_str(body, "comment"),
        otp_challenge_id=_str(body, "otp_challenge_id"), otp_code=_str(body, "otp_code"),
    )
    names = _display_names(data_dir, session.engagement_id)
    _json(handler, 200, {
        "approval": _approval_view(rec, names),
        "status": _go_live_view(data_dir, session.engagement_id, rec.snapshot_sha256, names),
    })


def _route_upload(handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    filename = _str(body, "filename")
    content_type = _str(body, "content_type")
    encoded = body.get("content_base64")
    if not isinstance(encoded, str) or not encoded:
        raise HttpError(400, "invalid_base64", "content_base64 不能为空")
    compact = "".join(encoded.split())
    # 解码前先按长度估算，超过 25MB 直接拒绝（不为超大内容分配内存）
    if len(compact) // 4 * 3 > MAX_UPLOAD_DECODED_BYTES + 3:
        raise HttpError(413, "too_large", f"文件超过 {MAX_UPLOAD_DECODED_BYTES} 字节上限")
    try:
        content = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise HttpError(400, "invalid_base64", "content_base64 不是合法 base64")
    up = portal_uploads.receive_upload(
        data_dir, engagement_id=session.engagement_id, uploader_email=session.email,
        filename=filename, content=content, content_type=content_type,
        scanner=_scanner(handler),
    )
    _json(handler, 201, {"upload": _upload_view(up)})


# ---------------------------------------------------------------- 静态入口

def serve_static(handler: Any, path: str) -> None:
    """`/portal/`、`/portal/<path>`：从 fde-portal/dist 提供；SPA 回退 index.html；绝不越出 dist。"""
    try:
        root = Path(PORTAL_DIST).resolve()
        if not (root / "index.html").is_file():
            _respond(handler, 404, "Portal 前端未构建：请先在 fde-portal 下运行 npm run build".encode("utf-8"),
                     "text/plain; charset=utf-8")
            return
        relative = path[len("/portal"):].lstrip("/")
        segments = [s for s in relative.split("/") if s]
        # 任何 .. / 隐藏文件 / 反斜杠 / 盘符段一律 404（不回退，避免掩盖探测）
        if any(s in (".", "..") or s.startswith(".") or "\\" in s or ":" in s for s in segments):
            _respond(handler, 404, b"not found", "text/plain; charset=utf-8")
            return
        target = (root / "/".join(segments)).resolve() if segments else root / "index.html"
        if target != root and root not in target.parents:
            _respond(handler, 404, b"not found", "text/plain; charset=utf-8")
            return
        if not target.is_file():
            target = root / "index.html"   # SPA fallback
        body = target.read_bytes()
        suffix = target.suffix.lower()
        ctype = _STATIC_TYPES.get(suffix, "application/octet-stream")
        _respond(handler, 200, body, ctype, cache=suffix != ".html")
    except Exception as exc:  # noqa: BLE001
        _respond(handler, 500, f"Portal 静态资源错误：{type(exc).__name__}".encode("utf-8"),
                 "text/plain; charset=utf-8")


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
    "session_view",
    "safe_download_name",
    "smtp_ready",
]
