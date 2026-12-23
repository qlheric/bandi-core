"""企业私有化 OIDC / SSO 身份映射适配器（v0.5 / D-045）。

安全边界（默认关闭 fail-closed，纯标准库实现）：
1. 通过环境变量 `BANDI_SSO_MODE` 控制：`disabled`（默认）| `oidc_hs256` | `trusted_proxy`；
   - 默认 `disabled` 时 `resolve_sso_actor` 恒返回 `None`，不影响任何既有本机/单测行为；
2. `oidc_hs256` 模式：
   - 仅接受 `Authorization: Bearer <header>.<payload>.<sig>` 三段标准 JWT；
   - 严拒 `alg=none` 及非 `HS256` 算法（防算法混淆攻击）；
   - 使用受控密钥 `BANDI_SSO_HS256_SECRET`（最小长度 16 字节）常量时间 `hmac.compare_digest` 验签；
   - 强校验 `exp`（必存在且未过期）、`nbf`（若存在则不可超前）、`iss`（须匹配 `BANDI_SSO_ISSUER`）、
     `aud`（须匹配 `BANDI_SSO_AUDIENCE`）；
   - 从 `role` 或 `groups` 声明经严格白名单映射到 D-012 内部五角色（未知角色直接拒绝返回 `None`），
     支持可选 `engagement_scopes` 数组声明显式收敛项目访问权限；
3. `trusted_proxy` 模式（仅用于企业内网受控反向代理如 oauth2-proxy / Envoy ext_authz 后置）：
   - 必须同时校验代理共享密钥头 `X-Bandi-Proxy-Secret` == `BANDI_SSO_PROXY_SECRET`（常量时间比较），
     防止客户端直接伪造 `X-Forwarded-Email` / `X-Forwarded-Role` 绕过鉴权；
4. 绝不打印或返回原始 JWT 或共享密钥。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any, Mapping, Sequence

from .team_auth import INTERNAL_ROLES, ActorContext

SSO_MODE_ENV = "BANDI_SSO_MODE"
SSO_HS256_SECRET_ENV = "BANDI_SSO_HS256_SECRET"
SSO_ISSUER_ENV = "BANDI_SSO_ISSUER"
SSO_AUDIENCE_ENV = "BANDI_SSO_AUDIENCE"
SSO_ROLE_MAP_ENV = "BANDI_SSO_ROLE_MAP"
SSO_PROXY_SECRET_ENV = "BANDI_SSO_PROXY_SECRET"
SSO_CLOCK_SKEW_SECONDS = 30

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")

# v0.7 P1-3：默认角色白名单不含 tenant_admin（需显式在 BANDI_SSO_ROLE_MAP 中配置，严防默认直通管理员）
_DEFAULT_ROLE_MAPPING: dict[str, str] = {
    "fde": "fde",
    "fde_lead": "fde_lead",
    "reviewer": "reviewer",
    "auditor": "auditor",
}


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes | None:
    if not isinstance(segment, str) or not segment:
        return None
    pad = "=" * ((4 - (len(segment) % 4)) % 4)
    try:
        return base64.urlsafe_b64decode((segment + pad).encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return None


def _header_get(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if callable(getter):
        val = getter(name)
        if val:
            return str(val).strip()
    items = getattr(headers, "items", None)
    if callable(items):
        low = name.lower()
        for k, v in items():
            if str(k).lower() == low and v:
                return str(v).strip()
    return ""


def _parse_role_map(raw_json: str) -> dict[str, str]:
    mapping = dict(_DEFAULT_ROLE_MAPPING)
    text = str(raw_json or "").strip()
    if not text:
        return mapping
    try:
        parsed = json.loads(text)
    except ValueError:
        return {}  # 配置损坏 fail-closed
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, str] = {}
    for ext_name, internal_role in parsed.items():
        if isinstance(ext_name, str) and isinstance(internal_role, str) and internal_role in INTERNAL_ROLES:
            out[ext_name.strip()] = internal_role
    return out


def _clean_scopes(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw if isinstance(p, str) and p.strip()]
    else:
        return ()
    valid: list[str] = []
    for eid in parts:
        if _SAFE_ID_RE.match(eid) and ".." not in eid and eid not in valid:
            valid.append(eid)
    return tuple(valid)


def mint_hs256_jwt(claims: Mapping[str, Any], secret: str) -> str:
    """确定性签发 HS256 JWT（供本地自测/私有化集成验证脚本使用）。"""
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < 16:
        raise ValueError("HS256 secret 至少需要 16 字节")
    header = {"alg": "HS256", "typ": "JWT"}
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(dict(claims), separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_hs256_jwt(
    token: str,
    *,
    secret: str,
    expected_issuer: str = "",
    expected_audience: str = "",
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """严格校验 HS256 JWT；任意校验不通过 fail-closed 返回 None。"""
    if not isinstance(token, str) or not isinstance(secret, str):
        return None
    if len(secret.encode("utf-8")) < 16:
        return None
    parts = token.strip().split(".")
    if len(parts) != 3 or any(not p for p in parts):
        return None
    h_b64, p_b64, s_b64 = parts
    h_raw = _b64url_decode(h_b64)
    p_raw = _b64url_decode(p_b64)
    s_raw = _b64url_decode(s_b64)
    if h_raw is None or p_raw is None or s_raw is None:
        return None
    try:
        header = json.loads(h_raw.decode("utf-8"))
        claims = json.loads(p_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        return None
    # 硬防 alg=none 与算法混淆攻击
    if header.get("alg") != "HS256":
        return None

    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(s_raw, expected_sig):
        return None

    now = float(time.time() if now_ts is None else now_ts)
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    if float(exp) + SSO_CLOCK_SKEW_SECONDS < now:
        return None
    nbf = claims.get("nbf")
    if nbf is not None:
        if isinstance(nbf, bool) or not isinstance(nbf, (int, float)):
            return None
        if float(nbf) - SSO_CLOCK_SKEW_SECONDS > now:
            return None

    if expected_issuer:
        if str(claims.get("iss") or "") != expected_issuer:
            return None
    if expected_audience:
        aud = claims.get("aud")
        if isinstance(aud, str):
            if aud != expected_audience:
                return None
        elif isinstance(aud, list):
            if expected_audience not in aud:
                return None
        else:
            return None
    return claims


def _map_role(claims: Mapping[str, Any], role_map: Mapping[str, str]) -> str | None:
    if not role_map:
        return None
    candidates: list[str] = []
    single_role = claims.get("role")
    if isinstance(single_role, str) and single_role.strip():
        candidates.append(single_role.strip())
    groups = claims.get("groups")
    if isinstance(groups, Sequence) and not isinstance(groups, (str, bytes)):
        for g in groups:
            if isinstance(g, str) and g.strip():
                candidates.append(g.strip())
    for cand in candidates:
        mapped = role_map.get(cand)
        if mapped in INTERNAL_ROLES:
            return mapped
    return None


def resolve_sso_actor(
    headers: Any,
    *,
    env: Mapping[str, str] | None = None,
    now_ts: float | None = None,
) -> ActorContext | None:
    """根据受控环境配置从请求头解析私有化 SSO 操作员上下文；默认关闭或任一异常返回 None。"""
    environ = os.environ if env is None else env
    mode = str(environ.get(SSO_MODE_ENV, "disabled") or "disabled").strip().lower()
    if mode in ("", "disabled", "off", "false", "0"):
        return None

    role_map = _parse_role_map(str(environ.get(SSO_ROLE_MAP_ENV, "")))
    if not role_map:
        return None

    if mode == "oidc_hs256":
        authz = _header_get(headers, "Authorization")
        if not authz.lower().startswith("bearer "):
            return None
        raw_jwt = authz[7:].strip()
        secret = str(environ.get(SSO_HS256_SECRET_ENV, "") or "")
        issuer = str(environ.get(SSO_ISSUER_ENV, "") or "").strip()
        audience = str(environ.get(SSO_AUDIENCE_ENV, "") or "").strip()
        # v0.7 P1-3：严格遵守 OpenSpec，oidc_hs256 必须同时配置 issuer 与 audience，缺任一项 fail-closed
        if not issuer or not audience:
            return None
        claims = verify_hs256_jwt(
            raw_jwt,
            secret=secret,
            expected_issuer=issuer,
            expected_audience=audience,
            now_ts=now_ts,
        )
        if claims is None:
            return None
        sub = str(claims.get("sub") or "").strip()
        email = str(claims.get("email") or "").strip().lower()
        if not sub or not _SAFE_ID_RE.match(sub) or not _EMAIL_RE.match(email):
            return None
        role = _map_role(claims, role_map)
        if role is None:
            return None
        scopes = _clean_scopes(claims.get("engagement_scopes"))
        return ActorContext(
            operator_id=f"sso:{sub}",
            email=email,
            role=role,
            auth_kind="sso_oidc",
            engagement_scopes=scopes,
        )

    if mode == "trusted_proxy":
        expected_proxy_secret = str(environ.get(SSO_PROXY_SECRET_ENV, "") or "")
        if len(expected_proxy_secret.encode("utf-8")) < 16:
            return None
        provided_proxy_secret = _header_get(headers, "X-Bandi-Proxy-Secret")
        if not provided_proxy_secret or not hmac.compare_digest(provided_proxy_secret, expected_proxy_secret):
            return None
        sub = _header_get(headers, "X-Forwarded-User")
        email = _header_get(headers, "X-Forwarded-Email").lower()
        raw_role = _header_get(headers, "X-Forwarded-Role")
        raw_scopes = _header_get(headers, "X-Forwarded-Scopes")
        if not sub or not _SAFE_ID_RE.match(sub) or not _EMAIL_RE.match(email):
            return None
        role = role_map.get(raw_role)
        if role not in INTERNAL_ROLES:
            return None
        return ActorContext(
            operator_id=f"proxy:{sub}",
            email=email,
            role=role,
            auth_kind="sso_proxy",
            engagement_scopes=_clean_scopes(raw_scopes),
        )

    return None


def sso_status_summary(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """返回脱敏 SSO 状态摘要（绝不含 HS256 密钥或代理共享密钥）。"""
    environ = os.environ if env is None else env
    mode = str(environ.get(SSO_MODE_ENV, "disabled") or "disabled").strip().lower()
    if mode not in ("oidc_hs256", "trusted_proxy"):
        mode = "disabled"
    configured = False
    issuer = str(environ.get(SSO_ISSUER_ENV, "") or "").strip()
    audience = str(environ.get(SSO_AUDIENCE_ENV, "") or "").strip()
    if mode == "oidc_hs256":
        configured = (
            len(str(environ.get(SSO_HS256_SECRET_ENV, "") or "").encode("utf-8")) >= 16
            and bool(issuer)
            and bool(audience)
        )
    elif mode == "trusted_proxy":
        configured = len(str(environ.get(SSO_PROXY_SECRET_ENV, "") or "").encode("utf-8")) >= 16
    return {
        "mode": mode,
        "configured": configured,
        "issuer": issuer if mode == "oidc_hs256" else "",
        "audience": audience if mode == "oidc_hs256" else "",
    }


__all__ = [
    "SSO_MODE_ENV",
    "SSO_HS256_SECRET_ENV",
    "SSO_ISSUER_ENV",
    "SSO_AUDIENCE_ENV",
    "SSO_ROLE_MAP_ENV",
    "SSO_PROXY_SECRET_ENV",
    "mint_hs256_jwt",
    "verify_hs256_jwt",
    "resolve_sso_actor",
    "sso_status_summary",
]
