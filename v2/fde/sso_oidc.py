"""企业私有化 OIDC / SSO 身份映射适配器（v0.5 / v1.1 · D-045）。

安全边界（默认关闭 fail-closed，纯标准库实现）：
1. 通过环境变量 `BANDI_SSO_MODE` 控制：
   `disabled`（默认）| `oidc_rs256`（企业非对称 JWKS）| `oidc_hs256` | `trusted_proxy`；
   - 默认 `disabled` 时 `resolve_sso_actor` 恒返回 `None`，不影响任何既有本机/单测行为；
2. `oidc_rs256` 模式（v1.1.0 新增，纯标准库 RFC 7515 / RFC 7517 / RFC 8017）：
   - 仅接受 `alg == "RS256"`（严拒 `alg=none`、`HS256` 算法混淆等）；
   - 公钥来源支持离线气隙静态 JWKS 文件（`BANDI_SSO_JWKS_FILE`，绝对路径且 <= 256KB）
     或受控 HTTPS / 回环 JWKS URL（`BANDI_SSO_JWKS_URL`，TTL 缓存 + 限速 `kid` 刷新）；
   - 强制 RSA 模长 `>= 2048` 位、奇数指数 `e >= 3`，以常量时间 `hmac.compare_digest` 校验
     RFC 8017 EMSA-PKCS1-v1_5 SHA-256 块；
   - 强校验 `exp`、`nbf`、`iss`、`aud` 与角色白名单；
3. `oidc_hs256` 模式：
   - 仅接受 `alg == "HS256"`，支持 `BANDI_SSO_HS256_SECRET` / `BANDI_SSO_HS256_SECRET_FILE` /
     `BANDI_SSO_HS256_SECRET_VAULT_PATH`（最小长度 16 字节）；
4. `trusted_proxy` 模式：
   - 必须校验代理共享密钥头 `X-Bandi-Proxy-Secret`（支持 env / `_FILE` / `_VAULT_PATH`）；
5. 绝不打印或返回原始 JWT、私钥或共享密钥。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import secret_provider, security_primitives
from .team_auth import INTERNAL_ROLES, ActorContext

SSO_MODE_ENV = "BANDI_SSO_MODE"
SSO_HS256_SECRET_ENV = "BANDI_SSO_HS256_SECRET"
SSO_HS256_SECRET_FILE_ENV = "BANDI_SSO_HS256_SECRET_FILE"
SSO_HS256_SECRET_VAULT_PATH_ENV = "BANDI_SSO_HS256_SECRET_VAULT_PATH"
SSO_JWKS_FILE_ENV = "BANDI_SSO_JWKS_FILE"
SSO_JWKS_URL_ENV = "BANDI_SSO_JWKS_URL"
SSO_JWKS_TTL_ENV = "BANDI_SSO_JWKS_TTL_S"
SSO_ISSUER_ENV = "BANDI_SSO_ISSUER"
SSO_AUDIENCE_ENV = "BANDI_SSO_AUDIENCE"
SSO_ROLE_MAP_ENV = "BANDI_SSO_ROLE_MAP"
SSO_PROXY_SECRET_ENV = "BANDI_SSO_PROXY_SECRET"
SSO_PROXY_SECRET_FILE_ENV = "BANDI_SSO_PROXY_SECRET_FILE"
SSO_PROXY_SECRET_VAULT_PATH_ENV = "BANDI_SSO_PROXY_SECRET_VAULT_PATH"
SSO_CLOCK_SKEW_SECONDS = 30

MAX_JWKS_BYTES = 262144  # 256 KiB
MIN_RSA_MODULUS_BITS = 2048
DEFAULT_JWKS_TTL_S = 300.0
MIN_JWKS_REFRESH_INTERVAL_S = 10.0

# RFC 8017 §9.2 EMSA-PKCS1-v1_5 SHA-256 DigestInfo DER 前缀
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")

# v0.7 P1-3：默认角色白名单不含 tenant_admin（需显式在 BANDI_SSO_ROLE_MAP 中配置，严防默认直通管理员）
_DEFAULT_ROLE_MAPPING: dict[str, str] = {
    "fde": "fde",
    "fde_lead": "fde_lead",
    "reviewer": "reviewer",
    "auditor": "auditor",
}

_JWKS_CACHE_LOCK = threading.Lock()
# url -> (fetched_monotonic, keys_list)
_JWKS_URL_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
# (kind, norm_abs_path) -> (mtime_ns, size, keys_list)
_JWKS_FILE_CACHE: dict[tuple[str, str], tuple[int, int, list[dict[str, Any]]]] = {}
# (n, e) -> cryptography RSAPublicKey (bounded LRU)
_RSA_PUBKEY_CACHE: dict[tuple[int, int], Any] = {}
# raw_json -> parsed role_map
_ROLE_MAP_CACHE: dict[str, dict[str, str]] = {}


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


def _int_to_b64url(value: int) -> str:
    length = max(1, (value.bit_length() + 7) // 8)
    return _b64url_encode(value.to_bytes(length, "big"))


def _b64url_to_int(segment: str) -> int | None:
    raw = _b64url_decode(segment)
    if not raw:
        return None
    return int.from_bytes(raw, "big")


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
    text = str(raw_json or "").strip()
    if not text:
        return dict(_DEFAULT_ROLE_MAPPING)
    with _JWKS_CACHE_LOCK:
        cached = _ROLE_MAP_CACHE.get(text)
        if cached is not None:
            return dict(cached)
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
    with _JWKS_CACHE_LOCK:
        if len(_ROLE_MAP_CACHE) >= 64:
            _ROLE_MAP_CACHE.clear()
        _ROLE_MAP_CACHE[text] = dict(out)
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


def _validate_jwt_claims(
    claims: Mapping[str, Any],
    *,
    expected_issuer: str,
    expected_audience: str,
    now_ts: float | None,
) -> bool:
    now = float(time.time() if now_ts is None else now_ts)
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return False
    if float(exp) + SSO_CLOCK_SKEW_SECONDS < now:
        return False
    nbf = claims.get("nbf")
    if nbf is not None:
        if isinstance(nbf, bool) or not isinstance(nbf, (int, float)):
            return False
        if float(nbf) - SSO_CLOCK_SKEW_SECONDS > now:
            return False
    if expected_issuer and str(claims.get("iss") or "") != expected_issuer:
        return False
    if expected_audience:
        aud = claims.get("aud")
        if isinstance(aud, str):
            if aud != expected_audience:
                return False
        elif isinstance(aud, list):
            if expected_audience not in aud:
                return False
        else:
            return False
    return True


def _split_jwt(token: str) -> tuple[str, str, dict[str, Any], dict[str, Any], bytes] | None:
    if not isinstance(token, str):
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
    return h_b64, p_b64, header, claims, s_raw


# ---------------------------------------------------------------- HS256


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
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < 16:
        return None
    parsed = _split_jwt(token)
    if parsed is None:
        return None
    h_b64, p_b64, header, claims, s_raw = parsed
    # 硬防 alg=none 与算法混淆攻击
    if header.get("alg") != "HS256":
        return None

    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(s_raw, expected_sig):
        return None
    if not _validate_jwt_claims(
        claims,
        expected_issuer=expected_issuer,
        expected_audience=expected_audience,
        now_ts=now_ts,
    ):
        return None
    return claims


# ---------------------------------------------------------------- RS256 / JWKS（纯标准库）


def _emsa_pkcs1_v1_5_sha256(message: bytes, key_bytes: int) -> bytes | None:
    t = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(message).digest()
    ps_len = key_bytes - len(t) - 3
    if ps_len < 8:
        return None
    return b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + t


def build_rsa_jwk(n: int, e: int, *, kid: str = "") -> dict[str, str]:
    """根据 RSA 公钥 (n, e) 构造标准 RFC 7517 JWK 字典。"""
    if n.bit_length() < MIN_RSA_MODULUS_BITS:
        raise ValueError(f"RSA 模长不得小于 {MIN_RSA_MODULUS_BITS} 位")
    if e < 3 or e % 2 == 0:
        raise ValueError("RSA 公钥指数 e 必须是 >= 3 的奇数")
    doc = {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "n": _int_to_b64url(n),
        "e": _int_to_b64url(e),
    }
    if kid:
        doc["kid"] = kid
    return doc


def mint_rs256_jwt(claims: Mapping[str, Any], *, n: int, d: int, kid: str = "") -> str:
    """确定性签发 RS256 JWT（纯标准库 RFC 8017，供单测/离线集成验证使用）。"""
    if n.bit_length() < MIN_RSA_MODULUS_BITS:
        raise ValueError(f"RSA 模长不得小于 {MIN_RSA_MODULUS_BITS} 位")
    header: dict[str, Any] = {"alg": "RS256", "typ": "JWT"}
    if kid:
        header["kid"] = kid
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(dict(claims), separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    k = (n.bit_length() + 7) // 8
    em = _emsa_pkcs1_v1_5_sha256(signing_input, k)
    if em is None:
        raise ValueError("RSA 模长过小")
    sig_int = pow(int.from_bytes(em, "big"), d, n)
    sig_bytes = sig_int.to_bytes(k, "big")
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig_bytes)}"


def parse_ec_jwks(jwks_doc: Any) -> list[dict[str, Any]]:
    """解析 JWKS 文档中的合法 P-256 EC ES256 验签公钥（v2.4.0，使用 cryptography 验签）。"""
    if not isinstance(jwks_doc, Mapping):
        return []
    raw_keys = jwks_doc.get("keys")
    if not isinstance(raw_keys, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_keys:
        if not isinstance(item, Mapping):
            continue
        if str(item.get("kty") or "").upper() != "EC":
            continue
        if str(item.get("crv") or "").strip() != "P-256":
            continue
        use = str(item.get("use") or "").strip().lower()
        if use and use != "sig":
            continue
        alg = str(item.get("alg") or "").strip()
        if alg and alg != "ES256":
            continue
        x_int = _b64url_to_int(str(item.get("x") or ""))
        y_int = _b64url_to_int(str(item.get("y") or ""))
        if x_int is None or y_int is None:
            continue
        out.append(
            {
                "kty": "EC",
                "alg": "ES256",
                "crv": "P-256",
                "kid": str(item.get("kid") or "").strip(),
                "x": x_int,
                "y": y_int,
            }
        )
    return out


def parse_jwks(jwks_doc: Any) -> list[dict[str, Any]]:
    """解析 JWKS 文档中全部受信任的非对称验签公钥（RSA RS256 + EC P-256 ES256）。"""
    rsa_keys = [{"kty": "RSA", "alg": "RS256", **k} for k in parse_rsa_jwks(jwks_doc)]
    ec_keys = parse_ec_jwks(jwks_doc)
    return rsa_keys + ec_keys


def _ec_verify_es256(signing_input: bytes, signature: bytes, key: Mapping[str, Any]) -> bool:
    """使用 cryptography 校验 RFC 7518 §3.4 ES256 签名（64 字节原始 r||s → DER）。"""
    if len(signature) != 64:
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

        r = int.from_bytes(signature[:32], "big")
        s = int.from_bytes(signature[32:], "big")
        if r <= 0 or s <= 0:
            return False
        pub_numbers = ec.EllipticCurvePublicNumbers(int(key["x"]), int(key["y"]), ec.SECP256R1())
        pub_key = pub_numbers.public_key()
        der_sig = encode_dss_signature(r, s)
        pub_key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError, ImportError):
        return False


def verify_es256_jwt(
    token: str,
    *,
    jwks_keys: Sequence[Mapping[str, Any]],
    expected_issuer: str = "",
    expected_audience: str = "",
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """严格校验 ES256 (P-256) JWT（抗 alg=none / HS256 混淆、按 kid 匹配 EC 公钥）。"""
    ec_keys = [k for k in jwks_keys if str(k.get("kty") or "").upper() == "EC"]
    if not ec_keys:
        return None
    parsed = _split_jwt(token)
    if parsed is None:
        return None
    h_b64, p_b64, header, claims, s_raw = parsed
    if header.get("alg") != "ES256":
        return None
    token_kid = str(header.get("kid") or "").strip()
    if token_kid:
        candidates = [k for k in ec_keys if str(k.get("kid") or "") == token_kid]
    else:
        candidates = [k for k in ec_keys if not str(k.get("kid") or "")]
        if not candidates and len(ec_keys) == 1:
            candidates = list(ec_keys)
    if not candidates:
        return None
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    if not any(_ec_verify_es256(signing_input, s_raw, k) for k in candidates):
        return None
    if not _validate_jwt_claims(
        claims,
        expected_issuer=expected_issuer,
        expected_audience=expected_audience,
        now_ts=now_ts,
    ):
        return None
    return claims


def verify_jwks_jwt(
    token: str,
    *,
    jwks_keys: Sequence[Mapping[str, Any]],
    allowed_algs: frozenset[str] = frozenset({"RS256", "ES256"}),
    expected_issuer: str = "",
    expected_audience: str = "",
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """按白名单算法安全分派 RS256 / ES256 校验（严拒 alg=none / HS256 等算法混淆）。"""
    parsed = _split_jwt(token)
    if parsed is None:
        return None
    alg = str(parsed[2].get("alg") or "")
    if alg not in allowed_algs:
        return None
    if alg == "RS256":
        rsa_keys = [k for k in jwks_keys if str(k.get("kty") or "RSA").upper() == "RSA" and "n" in k and "e" in k]
        return verify_rs256_jwt(
            token,
            jwks_keys=rsa_keys,
            expected_issuer=expected_issuer,
            expected_audience=expected_audience,
            now_ts=now_ts,
        )
    if alg == "ES256":
        return verify_es256_jwt(
            token,
            jwks_keys=jwks_keys,
            expected_issuer=expected_issuer,
            expected_audience=expected_audience,
            now_ts=now_ts,
        )
    return None


def load_all_jwks_from_file(file_path: str | Path) -> list[dict[str, Any]]:
    """从静态 JWKS 文件加载 RSA + EC (ES256) 公钥（按 (path, mtime_ns, size) 缓存）。"""
    raw_str = str(file_path or "").strip()
    if not raw_str:
        return []
    path = Path(raw_str)
    if not path.is_absolute() or not path.is_file():
        return []
    try:
        st = path.stat()
        size = int(st.st_size)
        if size <= 0 or size > MAX_JWKS_BYTES:
            return []
        mtime_ns = int(st.st_mtime_ns)
        ckey = ("all", os.path.normcase(os.path.abspath(path)))
        with _JWKS_CACHE_LOCK:
            hit = _JWKS_FILE_CACHE.get(ckey)
            if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                return list(hit[2])
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    keys = parse_jwks(doc)
    with _JWKS_CACHE_LOCK:
        if len(_JWKS_FILE_CACHE) >= 64:
            _JWKS_FILE_CACHE.clear()
        _JWKS_FILE_CACHE[ckey] = (mtime_ns, size, list(keys))
    return keys


def load_all_jwks_from_url(
    raw_url: str,
    *,
    ttl_s: float = DEFAULT_JWKS_TTL_S,
    force_refresh: bool = False,
    timeout_s: float = 5.0,
    opener: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """从受控 JWKS URL 加载 RSA + EC (ES256) 公钥（复用独立缓存键与企业 CA）。"""
    url = validate_jwks_url(raw_url)
    if not url:
        return []
    cache_key = "all::" + url
    now_mono = time.monotonic()
    with _JWKS_CACHE_LOCK:
        cached = _JWKS_URL_CACHE.get(cache_key)
        if cached is not None:
            age = now_mono - cached[0]
            if not force_refresh and age < ttl_s:
                return list(cached[1])
            if force_refresh and age < MIN_JWKS_REFRESH_INTERVAL_S:
                return list(cached[1])
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        open_fn = opener or security_primitives.build_enterprise_opener(target_url=url)
    except security_primitives.EnterpriseSecurityError:
        return []
    try:
        with open_fn(req, timeout=timeout_s) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                return []
            raw = resp.read(MAX_JWKS_BYTES + 1)
            if len(raw) > MAX_JWKS_BYTES:
                return []
            doc = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, UnicodeDecodeError, ValueError):
        return []
    keys = parse_jwks(doc)
    if keys:
        with _JWKS_CACHE_LOCK:
            _JWKS_URL_CACHE[cache_key] = (time.monotonic(), list(keys))
    return keys


def parse_rsa_jwks(jwks_doc: Any) -> list[dict[str, Any]]:
    """解析 JWKS 文档并仅保留合法的 >=2048 位 RSA RS256 验签公钥。"""
    if not isinstance(jwks_doc, Mapping):
        return []
    raw_keys = jwks_doc.get("keys")
    if not isinstance(raw_keys, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_keys:
        if not isinstance(item, Mapping):
            continue
        if str(item.get("kty") or "").upper() != "RSA":
            continue
        use = str(item.get("use") or "").strip().lower()
        if use and use != "sig":
            continue
        alg = str(item.get("alg") or "").strip()
        if alg and alg != "RS256":
            continue
        n_int = _b64url_to_int(str(item.get("n") or ""))
        e_int = _b64url_to_int(str(item.get("e") or ""))
        if n_int is None or e_int is None:
            continue
        if n_int.bit_length() < MIN_RSA_MODULUS_BITS:
            continue
        if e_int < 3 or e_int % 2 == 0 or e_int >= n_int:
            continue
        out.append(
            {
                "kid": str(item.get("kid") or "").strip(),
                "n": n_int,
                "e": e_int,
                "key_bytes": (n_int.bit_length() + 7) // 8,
            }
        )
    return out


def validate_jwks_url(raw_url: str) -> str | None:
    """校验受控 JWKS URL：必须为 https:// 或回环 http://，严禁云元数据 IP 与内嵌凭据。"""
    text = str(raw_url or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() for ch in text):
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = parsed.hostname.strip().lower()
    if host == "metadata.google.internal":
        return None
    try:
        ip_obj = ipaddress.ip_address(host)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            return None
        is_loopback = ip_obj.is_loopback
    except ValueError:
        is_loopback = host in ("localhost", "127.0.0.1", "::1")
    if parsed.scheme == "http" and not is_loopback:
        return None
    return text


def load_jwks_from_file(file_path: str | Path) -> list[dict[str, Any]]:
    """从绝对路径静态 JWKS 文件加载 RSA 公钥（<= 256KB，按 (path, mtime_ns, size) 缓存，失败返回空列表）。"""
    raw_str = str(file_path or "").strip()
    if not raw_str:
        return []
    path = Path(raw_str)
    if not path.is_absolute() or not path.is_file():
        return []
    try:
        st = path.stat()
        size = int(st.st_size)
        if size <= 0 or size > MAX_JWKS_BYTES:
            return []
        mtime_ns = int(st.st_mtime_ns)
        ckey = ("rsa", os.path.normcase(os.path.abspath(path)))
        with _JWKS_CACHE_LOCK:
            hit = _JWKS_FILE_CACHE.get(ckey)
            if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                return list(hit[2])
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    keys = parse_rsa_jwks(doc)
    with _JWKS_CACHE_LOCK:
        if len(_JWKS_FILE_CACHE) >= 64:
            _JWKS_FILE_CACHE.clear()
        _JWKS_FILE_CACHE[ckey] = (mtime_ns, size, list(keys))
    return keys


def clear_jwks_cache() -> None:
    with _JWKS_CACHE_LOCK:
        _JWKS_URL_CACHE.clear()
        _JWKS_FILE_CACHE.clear()
        _RSA_PUBKEY_CACHE.clear()
        _ROLE_MAP_CACHE.clear()


def load_jwks_from_url(
    raw_url: str,
    *,
    ttl_s: float = DEFAULT_JWKS_TTL_S,
    force_refresh: bool = False,
    timeout_s: float = 5.0,
    opener: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """从受控 JWKS URL 加载 RSA 公钥（带 TTL 缓存与强制刷新限速，失败 fail-closed）。"""
    url = validate_jwks_url(raw_url)
    if not url:
        return []
    now_mono = time.monotonic()
    with _JWKS_CACHE_LOCK:
        cached = _JWKS_URL_CACHE.get(url)
        if cached is not None:
            age = now_mono - cached[0]
            if not force_refresh and age < ttl_s:
                return list(cached[1])
            if force_refresh and age < MIN_JWKS_REFRESH_INTERVAL_S:
                return list(cached[1])

    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        open_fn = opener or security_primitives.build_enterprise_opener(target_url=url)
    except security_primitives.EnterpriseSecurityError:
        return []
    try:
        with open_fn(req, timeout=timeout_s) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                return []
            raw = resp.read(MAX_JWKS_BYTES + 1)
            if len(raw) > MAX_JWKS_BYTES:
                return []
            doc = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, UnicodeDecodeError, ValueError):
        return []
    keys = parse_rsa_jwks(doc)
    if keys:
        with _JWKS_CACHE_LOCK:
            _JWKS_URL_CACHE[url] = (time.monotonic(), list(keys))
    return keys


def _get_crypto_rsa_pubkey(n: int, e: int) -> Any | None:
    ckey = (n, e)
    with _JWKS_CACHE_LOCK:
        cached = _RSA_PUBKEY_CACHE.get(ckey)
        if cached is not None:
            return cached
    try:
        from cryptography.hazmat.primitives.asymmetric import rsa

        pub = rsa.RSAPublicNumbers(e, n).public_key()
    except (ImportError, ValueError, TypeError):
        return None
    with _JWKS_CACHE_LOCK:
        if len(_RSA_PUBKEY_CACHE) >= 64:
            _RSA_PUBKEY_CACHE.clear()
        _RSA_PUBKEY_CACHE[ckey] = pub
    return pub


def _rsa_verify_pkcs1_sha256(signing_input: bytes, signature: bytes, key: Mapping[str, Any]) -> bool:
    k = int(key["key_bytes"])
    n = int(key["n"])
    e = int(key["e"])
    if len(signature) != k:
        return False
    pub = _get_crypto_rsa_pubkey(n, e)
    if pub is not None:
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric import padding

            pub.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            return True
        except InvalidSignature:
            return False
        except (ImportError, ValueError, TypeError) as exc:
            _ = exc  # 罕见无 cryptography 或特殊模数时回落纯标准库常量时间验证
    sig_int = int.from_bytes(signature, "big")
    if sig_int <= 0 or sig_int >= n:
        return False
    expected_em = _emsa_pkcs1_v1_5_sha256(signing_input, k)
    if expected_em is None:
        return False
    em_int = pow(sig_int, e, n)
    try:
        actual_em = em_int.to_bytes(k, "big")
    except OverflowError:
        return False
    return hmac.compare_digest(actual_em, expected_em)


def verify_rs256_jwt(
    token: str,
    *,
    jwks_keys: Sequence[Mapping[str, Any]],
    expected_issuer: str = "",
    expected_audience: str = "",
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """严格校验 RS256 JWT（抗 alg=none / HS256 混淆、校验 kid 与 >=2048 位 RSA 签名）。"""
    if not jwks_keys:
        return None
    parsed = _split_jwt(token)
    if parsed is None:
        return None
    h_b64, p_b64, header, claims, s_raw = parsed
    if header.get("alg") != "RS256":
        return None

    token_kid = str(header.get("kid") or "").strip()
    if token_kid:
        candidates = [k for k in jwks_keys if str(k.get("kid") or "") == token_kid]
    else:
        candidates = [k for k in jwks_keys if not str(k.get("kid") or "")]
        if not candidates and len(jwks_keys) == 1:
            candidates = list(jwks_keys)
    if not candidates:
        return None

    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    if not any(_rsa_verify_pkcs1_sha256(signing_input, s_raw, k) for k in candidates):
        return None
    if not _validate_jwt_claims(
        claims,
        expected_issuer=expected_issuer,
        expected_audience=expected_audience,
        now_ts=now_ts,
    ):
        return None
    return claims


# ---------------------------------------------------------------- 角色映射与身份解析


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


def _claims_to_actor(claims: Mapping[str, Any], role_map: Mapping[str, str]) -> ActorContext | None:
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


def _resolve_hs256_secret(environ: Mapping[str, str], opener: Callable[..., Any] | None = None) -> str:
    try:
        _src, val = secret_provider.resolve_managed_secret(
            env_var=SSO_HS256_SECRET_ENV,
            file_env_var=SSO_HS256_SECRET_FILE_ENV,
            vault_path_env_var=SSO_HS256_SECRET_VAULT_PATH_ENV,
            default_vault_field="hs256_secret",
            env=environ,
            opener=opener,
        )
        return val
    except secret_provider.SecretProviderError:
        return ""


def _resolve_proxy_secret(environ: Mapping[str, str], opener: Callable[..., Any] | None = None) -> str:
    try:
        _src, val = secret_provider.resolve_managed_secret(
            env_var=SSO_PROXY_SECRET_ENV,
            file_env_var=SSO_PROXY_SECRET_FILE_ENV,
            vault_path_env_var=SSO_PROXY_SECRET_VAULT_PATH_ENV,
            default_vault_field="proxy_secret",
            env=environ,
            opener=opener,
        )
        return val
    except secret_provider.SecretProviderError:
        return ""


def resolve_sso_actor(
    headers: Any,
    *,
    env: Mapping[str, str] | None = None,
    now_ts: float | None = None,
    opener: Callable[..., Any] | None = None,
    audience_override: str = "",
) -> ActorContext | None:
    """根据受控环境配置从请求头解析私有化 SSO 操作员上下文；默认关闭或任一异常返回 None。"""
    environ = os.environ if env is None else env
    mode = str(environ.get(SSO_MODE_ENV, "disabled") or "disabled").strip().lower()
    if mode in ("", "disabled", "off", "false", "0"):
        return None

    role_map = _parse_role_map(str(environ.get(SSO_ROLE_MAP_ENV, "")))
    if not role_map:
        return None

    if mode in ("oidc_rs256", "oidc_es256", "oidc_jwks"):
        authz = _header_get(headers, "Authorization")
        if not authz.lower().startswith("bearer "):
            return None
        raw_jwt = authz[7:].strip()
        issuer = str(environ.get(SSO_ISSUER_ENV, "") or "").strip()
        audience = str(audience_override or environ.get(SSO_AUDIENCE_ENV, "") or "").strip()
        if not issuer or not audience:
            return None

        allowed_algs = (
            frozenset({"RS256"})
            if mode == "oidc_rs256"
            else (frozenset({"ES256"}) if mode == "oidc_es256" else frozenset({"RS256", "ES256"}))
        )
        jwks_file = str(environ.get(SSO_JWKS_FILE_ENV, "") or "").strip()
        jwks_url = str(environ.get(SSO_JWKS_URL_ENV, "") or "").strip()
        keys: list[dict[str, Any]] = []
        used_url = False
        if jwks_file:
            keys = load_jwks_from_file(jwks_file) if mode == "oidc_rs256" else load_all_jwks_from_file(jwks_file)
        elif jwks_url:
            used_url = True
            try:
                ttl_s = float(environ.get(SSO_JWKS_TTL_ENV, DEFAULT_JWKS_TTL_S) or DEFAULT_JWKS_TTL_S)
            except (TypeError, ValueError):
                ttl_s = DEFAULT_JWKS_TTL_S
            keys = (
                load_jwks_from_url(jwks_url, ttl_s=ttl_s, opener=opener)
                if mode == "oidc_rs256"
                else load_all_jwks_from_url(jwks_url, ttl_s=ttl_s, opener=opener)
            )
        if not keys:
            return None

        claims = verify_jwks_jwt(
            raw_jwt,
            jwks_keys=keys,
            allowed_algs=allowed_algs,
            expected_issuer=issuer,
            expected_audience=audience,
            now_ts=now_ts,
        )
        # 若使用 JWKS URL 且可能发生 kid 密钥轮换，限速强制刷新一次重试
        if claims is None and used_url:
            refreshed = (
                load_jwks_from_url(jwks_url, force_refresh=True, opener=opener)
                if mode == "oidc_rs256"
                else load_all_jwks_from_url(jwks_url, force_refresh=True, opener=opener)
            )
            if refreshed:
                claims = verify_jwks_jwt(
                    raw_jwt,
                    jwks_keys=refreshed,
                    allowed_algs=allowed_algs,
                    expected_issuer=issuer,
                    expected_audience=audience,
                    now_ts=now_ts,
                )
        if claims is None:
            return None
        return _claims_to_actor(claims, role_map)

    if mode == "oidc_hs256":
        authz = _header_get(headers, "Authorization")
        if not authz.lower().startswith("bearer "):
            return None
        raw_jwt = authz[7:].strip()
        secret = _resolve_hs256_secret(environ, opener=opener)
        issuer = str(environ.get(SSO_ISSUER_ENV, "") or "").strip()
        audience = str(audience_override or environ.get(SSO_AUDIENCE_ENV, "") or "").strip()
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
        return _claims_to_actor(claims, role_map)

    if mode == "trusted_proxy":
        expected_proxy_secret = _resolve_proxy_secret(environ, opener=opener)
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
    """返回脱敏 SSO 状态摘要（绝不含私钥、HS256 密钥或代理共享密钥）。"""
    environ = os.environ if env is None else env
    mode = str(environ.get(SSO_MODE_ENV, "disabled") or "disabled").strip().lower()
    if mode not in ("oidc_rs256", "oidc_hs256", "trusted_proxy"):
        mode = "disabled"
    configured = False
    issuer = str(environ.get(SSO_ISSUER_ENV, "") or "").strip()
    audience = str(environ.get(SSO_AUDIENCE_ENV, "") or "").strip()
    jwks_source = "none"
    jwks_key_count = 0

    if mode == "oidc_rs256":
        jwks_file = str(environ.get(SSO_JWKS_FILE_ENV, "") or "").strip()
        jwks_url = str(environ.get(SSO_JWKS_URL_ENV, "") or "").strip()
        if jwks_file:
            jwks_source = "file"
            jwks_key_count = len(load_jwks_from_file(jwks_file))
            configured = jwks_key_count > 0 and bool(issuer) and bool(audience)
        elif jwks_url:
            jwks_source = "url"
            configured = bool(validate_jwks_url(jwks_url)) and bool(issuer) and bool(audience)
    elif mode == "oidc_hs256":
        has_secret = False
        direct = str(environ.get(SSO_HS256_SECRET_ENV, "") or "")
        file_p = str(environ.get(SSO_HS256_SECRET_FILE_ENV, "") or "").strip()
        vault_p = str(environ.get(SSO_HS256_SECRET_VAULT_PATH_ENV, "") or "").strip()
        if len(direct.encode("utf-8")) >= 16:
            has_secret = True
        elif file_p:
            try:
                has_secret = len(secret_provider.load_secret_from_file(file_p).encode("utf-8")) >= 16
            except secret_provider.SecretProviderError:
                has_secret = False
        elif vault_p:
            has_secret = bool(secret_provider.provider_health_summary(env=environ).get("vault_configured"))
        configured = has_secret and bool(issuer) and bool(audience)
    elif mode == "trusted_proxy":
        direct = str(environ.get(SSO_PROXY_SECRET_ENV, "") or "")
        file_p = str(environ.get(SSO_PROXY_SECRET_FILE_ENV, "") or "").strip()
        vault_p = str(environ.get(SSO_PROXY_SECRET_VAULT_PATH_ENV, "") or "").strip()
        if len(direct.encode("utf-8")) >= 16:
            configured = True
        elif file_p:
            try:
                configured = len(secret_provider.load_secret_from_file(file_p).encode("utf-8")) >= 16
            except secret_provider.SecretProviderError:
                configured = False
        elif vault_p:
            configured = bool(secret_provider.provider_health_summary(env=environ).get("vault_configured"))

    return {
        "mode": mode,
        "configured": configured,
        "issuer": issuer if mode in ("oidc_rs256", "oidc_hs256") else "",
        "audience": audience if mode in ("oidc_rs256", "oidc_hs256") else "",
        "jwks_source": jwks_source if mode == "oidc_rs256" else "none",
        "jwks_key_count": jwks_key_count if mode == "oidc_rs256" else 0,
    }


__all__ = [
    "SSO_MODE_ENV",
    "SSO_HS256_SECRET_ENV",
    "SSO_HS256_SECRET_FILE_ENV",
    "SSO_HS256_SECRET_VAULT_PATH_ENV",
    "SSO_JWKS_FILE_ENV",
    "SSO_JWKS_URL_ENV",
    "SSO_JWKS_TTL_ENV",
    "SSO_ISSUER_ENV",
    "SSO_AUDIENCE_ENV",
    "SSO_ROLE_MAP_ENV",
    "SSO_PROXY_SECRET_ENV",
    "SSO_PROXY_SECRET_FILE_ENV",
    "SSO_PROXY_SECRET_VAULT_PATH_ENV",
    "MIN_RSA_MODULUS_BITS",
    "mint_hs256_jwt",
    "verify_hs256_jwt",
    "build_rsa_jwk",
    "mint_rs256_jwt",
    "parse_rsa_jwks",
    "validate_jwks_url",
    "load_jwks_from_file",
    "load_jwks_from_url",
    "clear_jwks_cache",
    "verify_rs256_jwt",
    "resolve_sso_actor",
    "sso_status_summary",
]
