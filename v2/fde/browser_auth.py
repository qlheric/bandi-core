"""FDE 工作台浏览器安全会话、一次性回环引导与企业 OIDC Auth Code + PKCE 底座（v2.4.0）。

安全架构目标（消除浏览器 localStorage 静态明文 Token 风险，同时 100% 兼容 CLI/CI 的 X-Console-Token）：
1. **HttpOnly Cookie 会话 + 双重提交 CSRF**：
   - 会话令牌下发为 `bandi_fde_session`（`HttpOnly; SameSite=Lax; Path=/api/fde`，HTTPS 下强制 `Secure`）；
   - 磁盘仅存 `sha256(session_token)` 与 `sha256(csrf_token)`，明文令牌绝不落盘、绝不进日志；
   - 写请求（POST/PUT/PATCH/DELETE）通过 Cookie 认证时强制校验 `X-FDE-CSRF` 请求头；
2. **小微/单机零配置一键引导（Loopback Bootstrap）**：
   - 仅当 `fde_server.py` 绑定回环地址（127.0.0.1 / localhost）时签发一次性 256-bit 引导码（15 分钟有效、
     首次兑换立即销毁），打印可点击 URL `http://127.0.0.1:<port>/fde/?bootstrap=<token>`，
     浏览器打开即刻换取 HttpOnly Cookie 并清除地址栏参数，非技术人员零手工找 token 文件；
3. **企业 OIDC Authorization Code + PKCE (S256)**：
   - 支持配置 `BANDI_OIDC_AUTHORIZE_URL` / `BANDI_OIDC_TOKEN_URL` / `BANDI_OIDC_CLIENT_ID` /
     `BANDI_OIDC_REDIRECT_URI`（可选 `BANDI_OIDC_CLIENT_SECRET` 或 `_FILE`）；
   - 回调校验单次 `state` + `code_verifier` 换取 `id_token`，走 `sso_oidc.verify_jwks_jwt`（RS256/ES256）
     与企业自签 CA（`BANDI_CA_BUNDLE`），验证通过后签发 HttpOnly Cookie 会话。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from http.cookies import CookieError, SimpleCookie
import json
import os
from pathlib import Path
import secrets
import time
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from . import secret_provider, security_primitives, sso_oidc
from .fs_lock import atomic_write_json, process_file_lock
from .team_auth import ActorContext

FDE_SESSION_COOKIE = "bandi_fde_session"
FDE_CSRF_HEADER = "X-FDE-CSRF"
FDE_COOKIE_PATH = "/api/fde"
FDE_COOKIE_SECURE_ENV = "BANDI_COOKIE_SECURE"

OIDC_AUTHORIZE_URL_ENV = "BANDI_OIDC_AUTHORIZE_URL"
OIDC_TOKEN_URL_ENV = "BANDI_OIDC_TOKEN_URL"
OIDC_CLIENT_ID_ENV = "BANDI_OIDC_CLIENT_ID"
OIDC_CLIENT_SECRET_ENV = "BANDI_OIDC_CLIENT_SECRET"
OIDC_CLIENT_SECRET_FILE_ENV = "BANDI_OIDC_CLIENT_SECRET_FILE"
OIDC_REDIRECT_URI_ENV = "BANDI_OIDC_REDIRECT_URI"
OIDC_SCOPE_ENV = "BANDI_OIDC_SCOPE"

SESSION_TTL_SECONDS = 8 * 3600
BOOTSTRAP_TTL_SECONDS = 15 * 60
PKCE_STATE_TTL_SECONDS = 10 * 60


class BrowserAuthError(ValueError):
    """浏览器会话、一次性引导或 OIDC PKCE 认证错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


@dataclass(frozen=True)
class BrowserSessionMint:
    session_id: str
    session_token: str
    csrf_token: str
    expires_at: str
    actor: ActorContext


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_secret(raw: str) -> str:
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def _sessions_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / ".sessions"


def _auth_lock_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / ".locks" / "browser-auth.lock"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def _is_expired(iso_str: str, *, now: datetime | None = None) -> bool:
    if not iso_str:
        return True
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt <= (now or _now())
    except ValueError:
        return True


def _prune_stale_files(folder: Path, *, max_keep: int = 256) -> None:
    if not folder.is_dir():
        return
    now = _now()
    files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0.0)
    for fpath in files:
        doc = _read_json(fpath)
        if doc is None or _is_expired(str(doc.get("expires_at") or ""), now=now) or doc.get("revoked_at"):
            fpath.unlink(missing_ok=True)
    remaining = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0.0)
    if len(remaining) > max_keep:
        for old in remaining[: len(remaining) - max_keep]:
            old.unlink(missing_ok=True)


def _ha_repo(data_dir: Path) -> Any:
    from . import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir))


def _put_auth_doc(data_dir: Path, doc_key: str, payload: dict[str, Any]) -> None:
    repo = _ha_repo(data_dir)
    if repo is not None:
        repo.put_document(
            "browser_auth",
            doc_key,
            "__auth__",
            payload,
            lookup_hash=str(payload.get("token_hash") or ""),
            expires_at=str(payload.get("expires_at") or ""),
        )
        try:
            repo.purge_expired_documents("browser_auth", limit=16)
        except Exception:  # noqa: BLE001 - 惰性批量清理失败绝不阻断登录
            pass
        return
    folder = _sessions_dir(data_dir)
    with process_file_lock(_auth_lock_path(data_dir)):
        folder.mkdir(parents=True, exist_ok=True)
        _prune_stale_files(folder)
        atomic_write_json(folder / f"{doc_key}.json", payload)


def _get_auth_doc(data_dir: Path, doc_key: str) -> dict[str, Any] | None:
    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.get_document("browser_auth", doc_key)
    path = _sessions_dir(data_dir) / f"{doc_key}.json"
    if not path.is_file():
        return None
    return _read_json(path)


def _pop_auth_doc(data_dir: Path, doc_key: str) -> dict[str, Any] | None:
    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.pop_document("browser_auth", doc_key)
    path = _sessions_dir(data_dir) / f"{doc_key}.json"
    with process_file_lock(_auth_lock_path(data_dir)):
        if not path.is_file():
            return None
        doc = _read_json(path)
        path.unlink(missing_ok=True)
        return doc


def mint_browser_session(
    data_dir: Path,
    actor: ActorContext,
    *,
    ttl_seconds: int = SESSION_TTL_SECONDS,
) -> BrowserSessionMint:
    """签发持久化 HttpOnly 浏览器会话（磁盘/PG 仅存令牌 SHA-256，不存明文）。"""
    now = _now()
    expires_at = (now + timedelta(seconds=max(60, int(ttl_seconds)))).isoformat(timespec="seconds")
    raw_session = secrets.token_urlsafe(32)
    raw_csrf = secrets.token_urlsafe(32)
    sid_hash = _hash_secret(raw_session)
    sid = f"bs_{sid_hash[:24]}"
    record = {
        "session_id": sid,
        "token_hash": sid_hash,
        "csrf_hash": _hash_secret(raw_csrf),
        "operator_id": actor.operator_id,
        "email": actor.email,
        "role": actor.role,
        "auth_kind": actor.auth_kind,
        "engagement_scopes": list(actor.engagement_scopes),
        "created_at": now.isoformat(timespec="seconds"),
        "expires_at": expires_at,
        "revoked_at": "",
    }
    _put_auth_doc(data_dir, sid, record)
    return BrowserSessionMint(
        session_id=sid,
        session_token=raw_session,
        csrf_token=raw_csrf,
        expires_at=expires_at,
        actor=actor,
    )


def _extract_cookie(headers: Any, name: str) -> str:
    raw = ""
    if headers is not None:
        getter = getattr(headers, "get", None)
        if callable(getter):
            raw = str(getter("Cookie") or getter("cookie") or "").strip()
    if not raw:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except CookieError:
        return ""
    morsel = jar.get(name)
    return str(morsel.value).strip() if morsel is not None else ""


def _header_get(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if callable(getter):
        val = getter(name)
        if val:
            return str(val).strip()
        val_low = getter(name.lower())
        if val_low:
            return str(val_low).strip()
    return ""


def resolve_browser_session(
    data_dir: Path,
    headers: Any,
    *,
    require_csrf: bool = False,
) -> ActorContext | None:
    """从 `Cookie: bandi_fde_session=...` 解析浏览器操作员会话；写请求强制校验 `X-FDE-CSRF`。"""
    raw_session = _extract_cookie(headers, FDE_SESSION_COOKIE)
    if not raw_session or len(raw_session) < 16:
        return None
    token_hash = _hash_secret(raw_session)
    sid = f"bs_{token_hash[:24]}"
    doc = _get_auth_doc(data_dir, sid)
    if not doc:
        return None
    if not hmac.compare_digest(str(doc.get("token_hash") or ""), token_hash):
        return None
    if doc.get("revoked_at") or _is_expired(str(doc.get("expires_at") or "")):
        return None
    if require_csrf:
        provided_csrf = _header_get(headers, FDE_CSRF_HEADER)
        if not provided_csrf or not hmac.compare_digest(
            str(doc.get("csrf_hash") or ""), _hash_secret(provided_csrf)
        ):
            return None
    scopes = tuple(str(x) for x in (doc.get("engagement_scopes") or []) if isinstance(x, str) and x.strip())
    return ActorContext(
        operator_id=str(doc.get("operator_id") or "browser-session"),
        email=str(doc.get("email") or "local-operator@bandi.local"),
        role=str(doc.get("role") or "fde_lead"),
        auth_kind=str(doc.get("auth_kind") or "browser_cookie"),
        engagement_scopes=scopes,
    )


def rotate_browser_csrf(data_dir: Path, headers: Any) -> tuple[ActorContext, str, str] | None:
    """检查当前 Cookie 会话有效并轮换 CSRF 令牌，返回 `(actor, new_csrf_token, expires_at)`。"""
    raw_session = _extract_cookie(headers, FDE_SESSION_COOKIE)
    if not raw_session or len(raw_session) < 16:
        return None
    token_hash = _hash_secret(raw_session)
    sid = f"bs_{token_hash[:24]}"
    repo = _ha_repo(data_dir)
    if repo is not None:
        from .pg_repository import HaStorageError

        for _attempt in range(5):
            doc, ver = repo.get_document_with_version("browser_auth", sid)
            if not doc or not hmac.compare_digest(str(doc.get("token_hash") or ""), token_hash):
                return None
            if doc.get("revoked_at") or _is_expired(str(doc.get("expires_at") or "")):
                return None
            new_csrf = secrets.token_urlsafe(32)
            doc["csrf_hash"] = _hash_secret(new_csrf)
            try:
                repo.put_document("browser_auth", sid, "__auth__", doc, expected_version=ver)
                break
            except HaStorageError as exc:
                if exc.code != "version_conflict":
                    raise
        else:
            return None
    else:
        path = _sessions_dir(data_dir) / f"{sid}.json"
        with process_file_lock(_auth_lock_path(data_dir)):
            if not path.is_file():
                return None
            doc = _read_json(path)
            if not doc or not hmac.compare_digest(str(doc.get("token_hash") or ""), token_hash):
                return None
            if doc.get("revoked_at") or _is_expired(str(doc.get("expires_at") or "")):
                return None
            new_csrf = secrets.token_urlsafe(32)
            doc["csrf_hash"] = _hash_secret(new_csrf)
            atomic_write_json(path, doc)
    scopes = tuple(str(x) for x in (doc.get("engagement_scopes") or []) if isinstance(x, str) and x.strip())
    actor = ActorContext(
        operator_id=str(doc.get("operator_id") or "browser-session"),
        email=str(doc.get("email") or "local-operator@bandi.local"),
        role=str(doc.get("role") or "fde_lead"),
        auth_kind=str(doc.get("auth_kind") or "browser_cookie"),
        engagement_scopes=scopes,
    )
    return actor, new_csrf, str(doc.get("expires_at") or "")


def revoke_browser_session(data_dir: Path, headers: Any) -> bool:
    """撤销当前 Cookie 对应的浏览器会话。"""
    raw_session = _extract_cookie(headers, FDE_SESSION_COOKIE)
    if not raw_session or len(raw_session) < 16:
        return False
    token_hash = _hash_secret(raw_session)
    sid = f"bs_{token_hash[:24]}"
    repo = _ha_repo(data_dir)
    if repo is not None:
        from .pg_repository import HaStorageError

        for _attempt in range(5):
            doc, ver = repo.get_document_with_version("browser_auth", sid)
            if not doc or not hmac.compare_digest(str(doc.get("token_hash") or ""), token_hash):
                return False
            if doc.get("revoked_at"):
                return True
            doc["revoked_at"] = _now().isoformat(timespec="seconds")
            try:
                repo.put_document("browser_auth", sid, "__auth__", doc, expected_version=ver)
                return True
            except HaStorageError as exc:
                if exc.code != "version_conflict":
                    raise
        return False
    path = _sessions_dir(data_dir) / f"{sid}.json"
    with process_file_lock(_auth_lock_path(data_dir)):
        if not path.is_file():
            return False
        doc = _read_json(path)
        if not doc or not hmac.compare_digest(str(doc.get("token_hash") or ""), token_hash):
            return False
        doc["revoked_at"] = _now().isoformat(timespec="seconds")
        atomic_write_json(path, doc)
        return True


def build_session_cookie_header(session_token: str, *, secure: bool = False, max_age: int = SESSION_TTL_SECONDS) -> str:
    parts = [
        f"{FDE_SESSION_COOKIE}={session_token}",
        f"Path={FDE_COOKIE_PATH}",
        f"Max-Age={int(max_age)}",
        "SameSite=Lax",
        "HttpOnly",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def build_clear_cookie_header(*, secure: bool = False) -> str:
    return build_session_cookie_header("", secure=secure, max_age=0)


# ---------------------------------------------------------------- SMB 回环一次性引导


def issue_loopback_bootstrap_token(
    data_dir: Path,
    *,
    ttl_seconds: int = BOOTSTRAP_TTL_SECONDS,
) -> str:
    """签发单次使用、15 分钟过期的本机回环引导令牌（仅存哈希，兑换一次立即销毁）。"""
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_secret(raw_token)
    expires_at = (_now() + timedelta(seconds=max(30, int(ttl_seconds)))).isoformat(timespec="seconds")
    _put_auth_doc(
        data_dir,
        f"boot_{token_hash[:24]}",
        {
            "kind": "loopback_bootstrap",
            "token_hash": token_hash,
            "created_at": _now().isoformat(timespec="seconds"),
            "expires_at": expires_at,
            "used": False,
        },
    )
    return raw_token


def redeem_loopback_bootstrap_token(data_dir: Path, raw_token: str) -> BrowserSessionMint:
    """单次核销回环引导令牌并签发 HttpOnly Cookie 会话（核销后立即销毁）。"""
    cleaned = str(raw_token or "").strip()
    if len(cleaned) < 20:
        raise BrowserAuthError("invalid_bootstrap", "一次性引导令牌格式无效")
    token_hash = _hash_secret(cleaned)
    doc = _pop_auth_doc(data_dir, f"boot_{token_hash[:24]}")
    if not doc or doc.get("used"):
        raise BrowserAuthError("invalid_bootstrap", "一次性引导令牌不存在或已被使用")
    if not hmac.compare_digest(str(doc.get("token_hash") or ""), token_hash):
        raise BrowserAuthError("invalid_bootstrap", "一次性引导令牌不匹配")
    if _is_expired(str(doc.get("expires_at") or "")):
        raise BrowserAuthError("expired_bootstrap", "一次性引导令牌已过期，请重启服务或使用控制台令牌登录")
    actor = ActorContext(
        operator_id="local-bootstrap",
        email="local-lead@bandi.local",
        role="fde_lead",
        auth_kind="loopback_bootstrap",
        engagement_scopes=(),
    )
    return mint_browser_session(data_dir, actor)


# ---------------------------------------------------------------- 企业 OIDC Auth Code + PKCE (S256)


def oidc_pkce_config(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """返回安全的 OIDC PKCE 公开配置摘要（绝不含 client_secret）。"""
    environ = os.environ if env is None else env
    auth_url = str(environ.get(OIDC_AUTHORIZE_URL_ENV, "") or "").strip()
    token_url = str(environ.get(OIDC_TOKEN_URL_ENV, "") or "").strip()
    client_id = str(environ.get(OIDC_CLIENT_ID_ENV, "") or "").strip()
    redirect_uri = str(environ.get(OIDC_REDIRECT_URI_ENV, "") or "").strip()
    scope = str(environ.get(OIDC_SCOPE_ENV, "openid email profile") or "openid email profile").strip()
    enabled = bool(auth_url and token_url and client_id and redirect_uri)
    return {
        "enabled": enabled,
        "authorize_url_configured": bool(auth_url),
        "token_url_configured": bool(token_url),
        "client_id": client_id if enabled else "",
        "redirect_uri": redirect_uri if enabled else "",
        "scope": scope,
        "pkce_method": "S256",
    }


def _pkce_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start_oidc_pkce_login(
    data_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """发起 OIDC Authorization Code + PKCE (S256) 登录，持久化 state 与 verifier（10 分钟有效）。"""
    environ = os.environ if env is None else env
    auth_url = str(environ.get(OIDC_AUTHORIZE_URL_ENV, "") or "").strip()
    token_url = str(environ.get(OIDC_TOKEN_URL_ENV, "") or "").strip()
    client_id = str(environ.get(OIDC_CLIENT_ID_ENV, "") or "").strip()
    redirect_uri = str(environ.get(OIDC_REDIRECT_URI_ENV, "") or "").strip()
    scope = str(environ.get(OIDC_SCOPE_ENV, "openid email profile") or "openid email profile").strip()
    if not (auth_url and token_url and client_id and redirect_uri):
        raise BrowserAuthError("oidc_not_configured", "企业 OIDC PKCE 登录尚未配置")
    if not sso_oidc.validate_jwks_url(auth_url) or not sso_oidc.validate_jwks_url(token_url):
        raise BrowserAuthError("oidc_invalid_url", "OIDC authorize/token URL 必须为合法 HTTPS 或回环地址")

    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = _pkce_challenge_s256(verifier)
    state_hash = _hash_secret(state)
    expires_at = (_now() + timedelta(seconds=PKCE_STATE_TTL_SECONDS)).isoformat(timespec="seconds")

    _put_auth_doc(
        data_dir,
        f"pkce_{state_hash[:24]}",
        {
            "kind": "oidc_pkce_state",
            "state_hash": state_hash,
            "code_verifier": verifier,
            "nonce": nonce,
            "expires_at": expires_at,
        },
    )
    params = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    sep = "&" if "?" in auth_url else "?"
    return {"authorize_url": f"{auth_url}{sep}{params}", "state": state}


def _resolve_oidc_client_secret(environ: Mapping[str, str]) -> str:
    raw = str(environ.get(OIDC_CLIENT_SECRET_ENV, "") or "").strip()
    if raw:
        return raw
    fpath = str(environ.get(OIDC_CLIENT_SECRET_FILE_ENV, "") or "").strip()
    if fpath:
        return secret_provider.load_secret_from_file(fpath)
    return ""


def complete_oidc_pkce_callback(
    data_dir: Path,
    *,
    code: str,
    state: str,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    now_ts: float | None = None,
) -> BrowserSessionMint:
    """完成 OIDC Auth Code + PKCE 回调：核销 state、换取 id_token、验证 RS256/ES256 并签发 HttpOnly 会话。"""
    environ = os.environ if env is None else env
    clean_code = str(code or "").strip()
    clean_state = str(state or "").strip()
    if not clean_code or not clean_state:
        raise BrowserAuthError("invalid_callback", "缺少 code 或 state 参数")

    state_hash = _hash_secret(clean_state)
    st_doc = _pop_auth_doc(data_dir, f"pkce_{state_hash[:24]}")
    if not st_doc or not hmac.compare_digest(str(st_doc.get("state_hash") or ""), state_hash):
        raise BrowserAuthError("invalid_state", "OIDC 登录状态无效或已过期")
    if _is_expired(str(st_doc.get("expires_at") or "")):
        raise BrowserAuthError("expired_state", "OIDC 登录已超时，请重新发起")

    token_url = str(environ.get(OIDC_TOKEN_URL_ENV, "") or "").strip()
    client_id = str(environ.get(OIDC_CLIENT_ID_ENV, "") or "").strip()
    redirect_uri = str(environ.get(OIDC_REDIRECT_URI_ENV, "") or "").strip()
    if not (token_url and client_id and redirect_uri) or not sso_oidc.validate_jwks_url(token_url):
        raise BrowserAuthError("oidc_not_configured", "OIDC Token 端点配置不完整")

    form_data = {
        "grant_type": "authorization_code",
        "code": clean_code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": str(st_doc.get("code_verifier") or ""),
    }
    try:
        client_secret = _resolve_oidc_client_secret(environ)
    except secret_provider.SecretProviderError as exc:
        raise BrowserAuthError("oidc_secret_error", f"加载 OIDC client_secret 失败（{exc.code}）") from None
    if client_secret:
        form_data["client_secret"] = client_secret

    req = urllib.request.Request(
        token_url,
        data=urllib.parse.urlencode(form_data).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    try:
        open_fn = opener or security_primitives.build_enterprise_opener(target_url=token_url, env=environ)
        with open_fn(req, timeout=8.0) as resp:
            raw = resp.read(262144)
            token_payload = json.loads(raw.decode("utf-8"))
    except security_primitives.EnterpriseSecurityError as exc:
        raise BrowserAuthError(exc.code, str(exc)) from None
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        raise BrowserAuthError("oidc_token_exchange_failed", "向企业 OIDC IdP 换取令牌失败") from None

    id_token = str((token_payload or {}).get("id_token") or "").strip()
    if not id_token:
        raise BrowserAuthError("oidc_missing_id_token", "OIDC Token 响应缺少 id_token")

    # 校验 id_token（复用 sso_oidc 的 RS256 / ES256 / JWKS 校验与角色白名单映射）
    issuer = str(environ.get(sso_oidc.SSO_ISSUER_ENV, "") or "").strip()
    audience = str(environ.get(sso_oidc.SSO_AUDIENCE_ENV, "") or client_id).strip()
    jwks_file = str(environ.get(sso_oidc.SSO_JWKS_FILE_ENV, "") or "").strip()
    jwks_url = str(environ.get(sso_oidc.SSO_JWKS_URL_ENV, "") or "").strip()
    keys = (
        sso_oidc.load_all_jwks_from_file(jwks_file)
        if jwks_file
        else (sso_oidc.load_all_jwks_from_url(jwks_url, opener=opener) if jwks_url else [])
    )
    claims = sso_oidc.verify_jwks_jwt(
        id_token,
        jwks_keys=keys,
        allowed_algs=frozenset({"RS256", "ES256"}),
        expected_issuer=issuer,
        expected_audience=audience,
        now_ts=now_ts,
    )
    if claims is None:
        raise BrowserAuthError("oidc_invalid_id_token", "id_token 签名或声明校验失败（fail-closed）")
    expected_nonce = str(st_doc.get("nonce") or "")
    if expected_nonce and str(claims.get("nonce") or "") != expected_nonce:
        raise BrowserAuthError("oidc_nonce_mismatch", "id_token nonce 不匹配")

    role_map = sso_oidc._parse_role_map(str(environ.get(sso_oidc.SSO_ROLE_MAP_ENV, "")))
    actor = sso_oidc._claims_to_actor(claims, role_map)
    if actor is None:
        raise BrowserAuthError("oidc_role_unmapped", "OIDC 用户未映射到受信任的内部 FDE 角色")
    return mint_browser_session(data_dir, actor)


__all__ = [
    "BOOTSTRAP_TTL_SECONDS",
    "BrowserAuthError",
    "BrowserSessionMint",
    "FDE_COOKIE_PATH",
    "FDE_COOKIE_SECURE_ENV",
    "FDE_CSRF_HEADER",
    "FDE_SESSION_COOKIE",
    "OIDC_AUTHORIZE_URL_ENV",
    "OIDC_CLIENT_ID_ENV",
    "OIDC_CLIENT_SECRET_ENV",
    "OIDC_CLIENT_SECRET_FILE_ENV",
    "OIDC_REDIRECT_URI_ENV",
    "OIDC_SCOPE_ENV",
    "OIDC_TOKEN_URL_ENV",
    "PKCE_STATE_TTL_SECONDS",
    "SESSION_TTL_SECONDS",
    "build_clear_cookie_header",
    "build_session_cookie_header",
    "complete_oidc_pkce_callback",
    "issue_loopback_bootstrap_token",
    "mint_browser_session",
    "oidc_pkce_config",
    "redeem_loopback_bootstrap_token",
    "resolve_browser_session",
    "revoke_browser_session",
    "rotate_browser_csrf",
    "start_oidc_pkce_login",
]
