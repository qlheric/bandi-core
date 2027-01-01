"""独立 `--portal-only` 非回环安全暴露守卫与受信代理真实 IP 解析（v4.4 Change 4 红队加固版）。

设计红线（纯 Python 标准库，严格 fail-closed，绝不放宽内部工作台回环边界）：
1. **独立非回环开关**：仅当 `--portal-only` 且显式设置 `PORTAL_ALLOW_NON_LOOPBACK=1`（或 CLI
   `--allow-portal-non-loopback`）时才允许客户门户绑定非回环地址，`BANDI_ALLOW_CONTAINER_BIND=1`
   绝不可短路或绕过门户安全前提；
2. **四项启动前置硬门禁**：启用非回环门户暴露时强制校验：
   - 原生 TLS 证书/私钥（`PORTAL_TLS_CERTFILE` + `PORTAL_TLS_KEYFILE`，真实验证 `SSLContext.load_cert_chain`）
     或受信反代 HTTPS 终结（`PORTAL_TRUST_PROXY=1` + 非空合法 `PORTAL_TRUSTED_PROXIES` CIDR/IP + `https://` `PORTAL_PUBLIC_BASE_URL`）；
   - `PORTAL_COOKIE_SECURE=1`（统一 `1/true/yes/on` 布尔口径）；
   - 非空无通配 `PORTAL_ALLOWED_HOSTS`；
   - 非空无通配 `https://` `PORTAL_ALLOWED_ORIGINS`；
3. **运行时请求头防劫持**：严格校验唯一 `Host` authority（拒绝 `?`/`#`/`/`/`@` 及重复冲突头，不匹配 `421 invalid_host`）、
   写请求 `Origin`/`Referer`（重复或越权 `403 forbidden_origin`），并在受信反代非回环模式下核查实际对端与 HTTPS 转发协议；
4. **防欺骗真实客户端 IP**：仅当 `PORTAL_TRUST_PROXY=1` 且直连 socket 对端位于 `PORTAL_TRUSTED_PROXIES`
   网段内时，才从右向左剥离 `X-Forwarded-For` 中受信代理跳取真实客户端 IP，彻底阻断伪造头绕过限流。
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import ssl
from typing import Any, Mapping, Sequence
import urllib.parse

PORTAL_ALLOW_NON_LOOPBACK_ENV = "PORTAL_ALLOW_NON_LOOPBACK"
PORTAL_TLS_CERTFILE_ENV = "PORTAL_TLS_CERTFILE"
PORTAL_TLS_KEYFILE_ENV = "PORTAL_TLS_KEYFILE"
PORTAL_TRUST_PROXY_ENV = "PORTAL_TRUST_PROXY"
PORTAL_TRUSTED_PROXIES_ENV = "PORTAL_TRUSTED_PROXIES"
PORTAL_COOKIE_SECURE_ENV = "PORTAL_COOKIE_SECURE"
PORTAL_ALLOWED_HOSTS_ENV = "PORTAL_ALLOWED_HOSTS"
PORTAL_ALLOWED_ORIGINS_ENV = "PORTAL_ALLOWED_ORIGINS"
PORTAL_PUBLIC_BASE_URL_ENV = "PORTAL_PUBLIC_BASE_URL"
BANDI_PORTAL_BASE_URL_ENV = "BANDI_PORTAL_BASE_URL"

_TRUTHY: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOOPBACK_NAMES: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def env_truthy(environ: Mapping[str, str], key: str) -> bool:
    """统一布尔环境变量口径（1/true/yes/on），确保启动校验与运行时 100% 一致。"""
    return str(environ.get(key) or "").strip().lower() in _TRUTHY


_env_truthy = env_truthy


def _normalize_ip_obj(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if "%" in text:
        text = text.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def is_loopback_host(host: str) -> bool:
    clean = str(host or "").strip().lower()
    if clean in _LOOPBACK_NAMES:
        return True
    ip_obj = _normalize_ip_obj(clean)
    return bool(ip_obj is not None and ip_obj.is_loopback)


def parse_trusted_proxy_networks(
    raw: str,
) -> tuple[list[ipaddress.IPv4Network | ipaddress.IPv6Network], list[str]]:
    """解析逗号分隔的受信反代 IP/CIDR 白名单，返回 (networks, invalid_tokens)。"""
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    invalid: list[str] = []
    for part in str(raw or "").split(","):
        tok = part.strip()
        if not tok:
            continue
        if "*" in tok:
            invalid.append(tok)
            continue
        try:
            net = ipaddress.ip_network(tok, strict=False)
        except ValueError:
            invalid.append(tok)
            continue
        # 拒绝 0.0.0.0/0 或 ::/0 全局信任通配，防全网伪造 X-Forwarded-For
        if net.prefixlen == 0:
            invalid.append(tok)
            continue
        nets.append(net)
    return nets, invalid


def _normalize_origin(raw: str) -> str:
    text = str(raw or "").strip()
    if not text or "*" in text or any(ch.isspace() or ord(ch) < 0x20 for ch in text):
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    host = parsed.hostname.lower().rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    if port is None or (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _normalize_host_entry(raw: str) -> str:
    """严格解析 RFC 3986 Host authority（拒绝 ?/#///@/控制字符/空白/userinfo）。"""
    text = str(raw or "").strip().lower()
    if (
        not text
        or "*" in text
        or any(ch.isspace() or ord(ch) < 0x20 for ch in text)
        or any(bad in text for bad in ("/", "\\", "@", "?", "#"))
    ):
        return ""
    try:
        parsed = urllib.parse.urlsplit(f"https://{text}")
        if (
            not parsed.hostname
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            return ""
        port = parsed.port
    except ValueError:
        return ""
    host = parsed.hostname.lower().rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port}" if port is not None else host


def parse_allowed_hosts(raw: str) -> tuple[list[str], list[str]]:
    hosts: list[str] = []
    invalid: list[str] = []
    for part in str(raw or "").split(","):
        tok = part.strip()
        if not tok:
            continue
        norm = _normalize_host_entry(tok)
        if not norm:
            invalid.append(tok)
        elif norm not in hosts:
            hosts.append(norm)
    return hosts, invalid


def parse_allowed_origins(raw: str, *, require_https: bool = False) -> tuple[list[str], list[str]]:
    origins: list[str] = []
    invalid: list[str] = []
    for part in str(raw or "").split(","):
        tok = part.strip()
        if not tok:
            continue
        norm = _normalize_origin(tok)
        if not norm or (require_https and not norm.startswith("https://")):
            invalid.append(tok)
        elif norm not in origins:
            origins.append(norm)
    return origins, invalid


def _verify_tls_cert_key_pair(cert_path: Path, key_path: Path) -> str:
    """实际通过 SSLContext.load_cert_chain 校验 TLS 证书与私钥可加载且匹配；成功返回空串，失败返回原因。"""
    if not cert_path.is_file() or not key_path.is_file():
        return "TLS 证书或私钥文件不存在或不可读"
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    except (ssl.SSLError, OSError, ValueError) as exc:
        return f"TLS 证书或私钥加载校验失败：{type(exc).__name__}"
    return ""


def validate_portal_exposure_config(
    host: str,
    *,
    portal_only: bool,
    allow_portal_non_loopback_flag: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """校验客户门户非回环安全暴露前提（fail-closed；绝不放宽非 portal_only 内部工作台）。"""
    environ = os.environ if env is None else env
    clean_host = str(host or "127.0.0.1").strip()
    non_loopback = not is_loopback_host(clean_host)
    portal_switch = bool(allow_portal_non_loopback_flag) or env_truthy(environ, PORTAL_ALLOW_NON_LOOPBACK_ENV)

    cert_raw = str(environ.get(PORTAL_TLS_CERTFILE_ENV) or "").strip()
    key_raw = str(environ.get(PORTAL_TLS_KEYFILE_ENV) or "").strip()
    trust_proxy = env_truthy(environ, PORTAL_TRUST_PROXY_ENV)
    proxies_raw = str(environ.get(PORTAL_TRUSTED_PROXIES_ENV) or "").strip()
    proxy_nets, bad_proxies = parse_trusted_proxy_networks(proxies_raw)
    public_url_raw = (
        str(environ.get(PORTAL_PUBLIC_BASE_URL_ENV) or "").strip()
        or str(environ.get(BANDI_PORTAL_BASE_URL_ENV) or "").strip()
    )
    public_origin = _normalize_origin(public_url_raw) if public_url_raw else ""
    cookie_secure = env_truthy(environ, PORTAL_COOKIE_SECURE_ENV)
    allowed_hosts, bad_hosts = parse_allowed_hosts(str(environ.get(PORTAL_ALLOWED_HOSTS_ENV) or ""))
    allowed_origins, bad_origins = parse_allowed_origins(
        str(environ.get(PORTAL_ALLOWED_ORIGINS_ENV) or ""),
        require_https=(non_loopback or portal_switch),
    )

    if not portal_only:
        if non_loopback:
            return {
                "ok": False,
                "mode": "internal_console_blocked",
                "non_loopback": True,
                "portal_only": False,
                "tls_mode": "none",
                "certfile": "",
                "keyfile": "",
                "allowed_hosts": [],
                "allowed_origins": [],
                "errors": [
                    "内部 FDE 工作台禁止通过 PORTAL_ALLOW_NON_LOOPBACK 暴露至非回环地址，仅允许回环或容器专用隔离模式"
                ],
            }
        return {
            "ok": True,
            "mode": "loopback",
            "non_loopback": False,
            "portal_only": False,
            "tls_mode": "none",
            "certfile": "",
            "keyfile": "",
            "allowed_hosts": allowed_hosts,
            "allowed_origins": allowed_origins,
            "errors": [],
        }

    # portal_only 且回环监听且未显式开启非回环门户开关
    if not non_loopback and not portal_switch:
        errors: list[str] = []
        if bad_hosts:
            errors.append(f"{PORTAL_ALLOWED_HOSTS_ENV} 含非法主机条目：{', '.join(bad_hosts)}")
        if bad_origins:
            errors.append(f"{PORTAL_ALLOWED_ORIGINS_ENV} 含非法来源条目：{', '.join(bad_origins)}")
        if trust_proxy and bad_proxies:
            errors.append(f"{PORTAL_TRUSTED_PROXIES_ENV} 含非法代理网段：{', '.join(bad_proxies)}")
        tls_mode = "none"
        resolved_cert = ""
        resolved_key = ""
        if bool(cert_raw) != bool(key_raw):
            errors.append(f"{PORTAL_TLS_CERTFILE_ENV} 与 {PORTAL_TLS_KEYFILE_ENV} 必须同时配置")
        elif cert_raw and key_raw:
            tls_err = _verify_tls_cert_key_pair(Path(cert_raw), Path(key_raw))
            if tls_err:
                errors.append(tls_err)
            else:
                tls_mode = "native_tls"
                resolved_cert = str(Path(cert_raw).resolve())
                resolved_key = str(Path(key_raw).resolve())
        return {
            "ok": not errors,
            "mode": "loopback",
            "non_loopback": False,
            "portal_only": True,
            "tls_mode": tls_mode,
            "certfile": resolved_cert,
            "keyfile": resolved_key,
            "allowed_hosts": allowed_hosts,
            "allowed_origins": allowed_origins,
            "errors": errors,
        }

    # 非回环或显式开启 PORTAL_ALLOW_NON_LOOPBACK=1 / --allow-portal-non-loopback：无条件强制四项安全门禁
    errors = []
    if non_loopback and not portal_switch:
        errors.append(
            f"--portal-only 绑定非回环地址 {clean_host!r} 需要显式启用 {PORTAL_ALLOW_NON_LOOPBACK_ENV}=1 或 --allow-portal-non-loopback（BANDI_ALLOW_CONTAINER_BIND 不可绕过门户安全前提）"
        )

    # 1) TLS 强制（原生 TLS 证书真实验证，或受信反代 HTTPS 终结）
    tls_mode = "none"
    resolved_cert = ""
    resolved_key = ""
    if cert_raw or key_raw:
        if not (cert_raw and key_raw):
            errors.append(f"原生 TLS 模式须同时配置 {PORTAL_TLS_CERTFILE_ENV} 与 {PORTAL_TLS_KEYFILE_ENV}")
        else:
            cp = Path(cert_raw)
            kp = Path(key_raw)
            tls_err = _verify_tls_cert_key_pair(cp, kp)
            if tls_err:
                errors.append(tls_err)
            else:
                tls_mode = "native_tls"
                resolved_cert = str(cp.resolve())
                resolved_key = str(kp.resolve())
    elif trust_proxy:
        proxy_ok = True
        if bad_proxies:
            errors.append(f"{PORTAL_TRUSTED_PROXIES_ENV} 含非法或通配代理网段：{', '.join(bad_proxies)}")
            proxy_ok = False
        if not proxy_nets:
            errors.append(f"受信代理模式必须配置非空 {PORTAL_TRUSTED_PROXIES_ENV}（如 127.0.0.1/32,10.0.0.0/8）")
            proxy_ok = False
        if not public_origin.startswith("https://"):
            errors.append(f"受信代理 TLS 终结模式必须将 {PORTAL_PUBLIC_BASE_URL_ENV} 设为 https:// 公开基址")
            proxy_ok = False
        if proxy_ok:
            tls_mode = "trusted_proxy_https"
    else:
        errors.append(
            f"非回环门户暴露必须启用原生 TLS（{PORTAL_TLS_CERTFILE_ENV}/{PORTAL_TLS_KEYFILE_ENV}）"
            f"或受信反代 HTTPS 终结（{PORTAL_TRUST_PROXY_ENV}=1 + {PORTAL_TRUSTED_PROXIES_ENV} + https:// {PORTAL_PUBLIC_BASE_URL_ENV}）"
        )

    # 2) Secure Cookie 强制
    if not cookie_secure:
        errors.append(f"非回环门户暴露必须设置 {PORTAL_COOKIE_SECURE_ENV}=1 强制 Secure Cookie")

    # 3) Host 白名单强制（禁止通配）
    if bad_hosts:
        errors.append(f"{PORTAL_ALLOWED_HOSTS_ENV} 含非法或通配主机名：{', '.join(bad_hosts)}")
    if not allowed_hosts:
        errors.append(f"非回环门户暴露必须配置非空 {PORTAL_ALLOWED_HOSTS_ENV}（防 Host 头注入）")

    # 4) Origin 白名单强制（仅允许 https://，禁止通配）
    if bad_origins:
        errors.append(f"{PORTAL_ALLOWED_ORIGINS_ENV} 含非法/非 https/通配来源：{', '.join(bad_origins)}")
    if not allowed_origins:
        errors.append(f"非回环门户暴露必须配置非空 https:// {PORTAL_ALLOWED_ORIGINS_ENV}（防跨站写请求）")

    return {
        "ok": not errors,
        "mode": "portal_non_loopback_hardened",
        "non_loopback": non_loopback,
        "portal_only": True,
        "tls_mode": tls_mode,
        "certfile": resolved_cert,
        "keyfile": resolved_key,
        "allowed_hosts": allowed_hosts,
        "allowed_origins": allowed_origins,
        "trusted_proxy_count": len(proxy_nets),
        "errors": errors,
    }


def resolve_trusted_client_ip(
    peer_ip: str,
    x_forwarded_for: str = "",
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """仅当直连对端位于 PORTAL_TRUSTED_PROXIES 且 PORTAL_TRUST_PROXY=1 时解析 X-Forwarded-For 真实客户端 IP。"""
    environ = os.environ if env is None else env
    peer_clean = str(peer_ip or "").strip()
    peer_obj = _normalize_ip_obj(peer_clean)
    if peer_obj is None:
        return peer_clean
    peer_norm = str(peer_obj)
    if not env_truthy(environ, PORTAL_TRUST_PROXY_ENV):
        return peer_norm
    raw_xff = str(x_forwarded_for or "").strip()
    if not raw_xff:
        return peer_norm
    nets, bad = parse_trusted_proxy_networks(str(environ.get(PORTAL_TRUSTED_PROXIES_ENV) or ""))
    if bad or not nets:
        return peer_norm
    if not any(peer_obj in net for net in nets):
        return peer_norm

    hops: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for part in raw_xff.split(","):
        hop_obj = _normalize_ip_obj(part)
        if hop_obj is None:
            return peer_norm
        hops.append(hop_obj)
    if not hops:
        return peer_norm
    for hop in reversed(hops):
        if not any(hop in net for net in nets):
            return str(hop)
    return str(hops[0])


def _host_matches_allowlist(host_header: str, allowed_hosts: list[str]) -> bool:
    norm = _normalize_host_entry(host_header)
    if not norm:
        return False
    if norm in allowed_hosts:
        return True
    parsed = urllib.parse.urlsplit(f"https://{norm}")
    hostname_only = (parsed.hostname or "").lower().rstrip(".")
    if ":" in hostname_only:
        hostname_only = f"[{hostname_only}]"
    return hostname_only in allowed_hosts


def _pick_unique_header(single: str, multi: Sequence[str] | None) -> tuple[bool, str]:
    """若存在多个同名请求头且非单一唯一值，立即返回 (False, '') 防头走私/冲突绕过。"""
    if multi is None:
        return True, str(single or "").strip()
    cleaned = [str(v or "").strip() for v in multi if str(v or "").strip()]
    if len(cleaned) > 1:
        return False, ""
    return True, (cleaned[0] if cleaned else "")


def validate_portal_request_headers(
    method: str,
    host_header: str,
    origin_header: str = "",
    referer_header: str = "",
    *,
    portal_only: bool = False,
    force_non_loopback: bool = False,
    host_headers: Sequence[str] | None = None,
    origin_headers: Sequence[str] | None = None,
    referer_headers: Sequence[str] | None = None,
    peer_ip: str = "",
    x_forwarded_proto: str = "",
    is_native_tls: bool = False,
    path: str = "",
    env: Mapping[str, str] | None = None,
) -> tuple[bool, int, str, str]:
    """运行时门户 Host、写请求 Origin/Referer 与受信代理 HTTPS 守卫（CLI flag 与 env 100% 一致）。"""
    if not portal_only:
        return True, 200, "", ""
    environ = os.environ if env is None else env
    non_loopback_on = bool(force_non_loopback) or env_truthy(environ, PORTAL_ALLOW_NON_LOOPBACK_ENV)
    raw_hosts = str(environ.get(PORTAL_ALLOWED_HOSTS_ENV) or "").strip()
    raw_origins = str(environ.get(PORTAL_ALLOWED_ORIGINS_ENV) or "").strip()
    if not non_loopback_on and not raw_hosts and not raw_origins:
        return True, 200, "", ""

    # 1) 拒绝重复 Host 头并严格校验 Host authority
    ok_host_uniq, eff_host = _pick_unique_header(host_header, host_headers)
    if not ok_host_uniq:
        return False, 400, "invalid_host", "检测到重复 Host 请求头，已拒绝"

    allowed_hosts, bad_hosts = parse_allowed_hosts(raw_hosts)
    if non_loopback_on or raw_hosts:
        if bad_hosts or not allowed_hosts:
            return False, 421, "invalid_host", "门户 Host 白名单配置非法或为空"
        if not _host_matches_allowlist(eff_host, allowed_hosts):
            return False, 421, "invalid_host", "Host 请求头不在门户允许白名单内"

    # 2) 非回环受信反代 HTTPS 模式下，非探针业务请求须来自受信代理且携带 X-Forwarded-Proto=https（防直连明文绕过反代）
    clean_path = str(path or "").strip()
    is_health_probe = clean_path in ("/portal/healthz", "/portal/readyz")
    if (
        non_loopback_on
        and not is_native_tls
        and not is_health_probe
        and env_truthy(environ, PORTAL_TRUST_PROXY_ENV)
        and peer_ip
    ):
        nets, bad_nets = parse_trusted_proxy_networks(str(environ.get(PORTAL_TRUSTED_PROXIES_ENV) or ""))
        peer_obj = _normalize_ip_obj(peer_ip)
        if bad_nets or not nets or peer_obj is None or not any(peer_obj in net for net in nets):
            return False, 403, "untrusted_proxy", "非回环反代门户仅允许经受信代理网段访问"
        if str(x_forwarded_proto or "").strip().lower() != "https":
            return False, 403, "https_required", "非回环反代门户要求经 HTTPS 终结访问（缺少 X-Forwarded-Proto: https）"

    # 3) 写请求 Origin / Referer 校验（拒绝重复头、null Origin、非白名单与非回环缺头）
    clean_method = str(method or "GET").strip().upper()
    if clean_method in _MUTATING_METHODS and (non_loopback_on or raw_origins):
        ok_orig_uniq, eff_origin = _pick_unique_header(origin_header, origin_headers)
        if not ok_orig_uniq:
            return False, 403, "forbidden_origin", "检测到重复 Origin 请求头，已拒绝"
        ok_ref_uniq, eff_ref = _pick_unique_header(referer_header, referer_headers)
        if not ok_ref_uniq:
            return False, 403, "forbidden_origin", "检测到重复 Referer 请求头，已拒绝"

        allowed_origins, bad_origins = parse_allowed_origins(raw_origins, require_https=non_loopback_on)
        if bad_origins or not allowed_origins:
            return False, 403, "forbidden_origin", "门户 Origin 白名单配置非法或为空"
        if eff_origin:
            if eff_origin.lower() == "null":
                return False, 403, "forbidden_origin", "拒绝 null Origin 跨站写请求"
            norm_origin = _normalize_origin(eff_origin)
            if not norm_origin or norm_origin not in allowed_origins:
                return False, 403, "forbidden_origin", "Origin 不在门户允许白名单内"
        elif eff_ref:
            try:
                rp = urllib.parse.urlsplit(eff_ref)
                ref_base = f"{rp.scheme}://{rp.netloc}" if rp.scheme and rp.netloc else ""
            except ValueError:
                ref_base = ""
            norm_ref = _normalize_origin(ref_base)
            if not norm_ref or norm_ref not in allowed_origins:
                return False, 403, "forbidden_origin", "Referer 来源不在门户允许白名单内"
        elif non_loopback_on:
            return False, 403, "forbidden_origin", "非回环门户写请求缺少合法 Origin 或 Referer 头"

    return True, 200, "", ""


__all__ = [
    "PORTAL_ALLOW_NON_LOOPBACK_ENV",
    "PORTAL_TLS_CERTFILE_ENV",
    "PORTAL_TLS_KEYFILE_ENV",
    "PORTAL_TRUST_PROXY_ENV",
    "PORTAL_TRUSTED_PROXIES_ENV",
    "PORTAL_COOKIE_SECURE_ENV",
    "PORTAL_ALLOWED_HOSTS_ENV",
    "PORTAL_ALLOWED_ORIGINS_ENV",
    "PORTAL_PUBLIC_BASE_URL_ENV",
    "BANDI_PORTAL_BASE_URL_ENV",
    "env_truthy",
    "is_loopback_host",
    "parse_trusted_proxy_networks",
    "parse_allowed_hosts",
    "parse_allowed_origins",
    "validate_portal_exposure_config",
    "resolve_trusted_client_ip",
    "validate_portal_request_headers",
]
