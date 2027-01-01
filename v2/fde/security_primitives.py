"""班底 FDE 统一安全原语（v2.4.0 · 统一 PII/密钥脱敏 + 企业 PKI CA / 代理控制 + 脱敏错误日志）。

安全边界（纯 Python 标准库，严格 fail-closed）：
1. **统一脱敏与扫描正则**：消除 `worker_spi` / `ac_worker` / `external_receipts` / `plugin_mount`
   四处正则漂移，采用 CJK 紧贴安全的 `(?<!\\d)...(?!\\d)` 手机号正则、无 `^` 锚点路径扫描与统一密钥正则；
2. **企业自签 CA 与显式代理隔离**：
   - 支持 `BANDI_CA_BUNDLE` 指向企业根证书 PEM 文件（文件缺失或损坏立即 fail-closed 报错）；
   - 回环与私网端点默认显式绕过 `HTTP_PROXY` / `HTTPS_PROXY`（`ProxyHandler({})`），防止企业代理劫持
     私有化本地 vLLM / Vault / 内网 OIDC 流量；
3. **脱敏服务端内部错误日志**：
   - 生成不透明 `err_<8hex>` 错误编号供 HTTP 500 关联排查；
   - 向 `sys.stderr` 输出单行脱敏结构化记录，绝不暴露明文密钥、邮箱、手机号或宿主机绝对路径。
"""

from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import ssl
import sys
import threading
from typing import Any, Callable, Mapping
import unicodedata
import urllib.parse
import urllib.request
import uuid

CA_BUNDLE_ENV = "BANDI_CA_BUNDLE"
ALLOW_HTTP_PROXY_ENV = "BANDI_ALLOW_HTTP_PROXY"

MAX_SCAN_DEPTH = 24

# 统一硬化脱敏与安全扫描正则：无 ^ 锚点（命中任意位置路径）、支持中文紧贴手机号；
# 邮箱采用有界字符类与量词，杜绝无 @ 长行上的 O(N²) ReDoS 回溯。
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}")
CN_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
CN_ID_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
ABS_PATH_ANYWHERE_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>|]{1,180}"
    r"|\\\\[A-Za-z0-9_.-]+\\[^\s\"'<>|]{1,180}"
    r"|(?<![A-Za-z0-9_./])/(?:Users|home|etc|var|opt|root|tmp|mnt|srv)/[^\s\"'<>|]{1,180})",
    re.IGNORECASE,
)
SECRET_PATTERN_RE = re.compile(
    r"(?:BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY"
    r"|sk-[A-Za-z0-9_-]{16,}"
    r"|ghp_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AIza[0-9A-Za-z_-]{20,})",
    re.IGNORECASE,
)
FENCE_TAG_RE = re.compile(
    r"</?\s*(?:rubric_checklist|untrusted_artifact|system_policy|bandi_guard)\b",
    re.IGNORECASE,
)
HASH_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "sha256",
        "hash",
        "prev_hash",
        "content_sha256",
        "package_sha256",
        "bundle_sha256",
        "active_bundle_sha256",
        "source_sha256",
        "input_sha256",
        "artifact_sha256",
        "command_digest",
        "fixture_sha256",
        "eval_attestation_sha256",
        "receipt_sha256",
        "context_sha256",
        "mounted_plugins_sha256",
    }
)
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_TRUTHY_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})


class EnterpriseSecurityError(RuntimeError):
    """企业 PKI CA / 网络代理隔离 / 安全原语配置失败（fail-closed，绝不含明文凭据）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def normalize_identity(raw: str) -> str:
    """NFKC 规范化并去除所有空白、统一小写，防止全角或空格绕过双人四眼校验。"""
    nfkc = unicodedata.normalize("NFKC", str(raw or ""))
    return "".join(ch for ch in nfkc if not ch.isspace()).lower()


def same_actor_identity(actor: str, reviewer: str) -> bool:
    """判断两个操作人标识是否指向同一自然人（支持邮箱本地部分与纯用户名比对）。"""
    norm_a = normalize_identity(actor)
    norm_r = normalize_identity(reviewer)
    if not norm_a or not norm_r or norm_a == norm_r:
        return True
    a_local = norm_a.split("@", 1)[0]
    r_local = norm_r.split("@", 1)[0]
    if ("@" in norm_a) != ("@" in norm_r) and a_local == r_local:
        return True
    return False


def scan_string_for_pii_or_secret(text: str, *, field_name: str = "") -> list[str]:
    """检测单个字符串中的密钥、邮箱、手机号（含中文紧贴）、身份证号或宿主机绝对路径。"""
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", str(text))
    hits: list[str] = []
    fld = field_name.lower()
    is_hash_field = fld in HASH_FIELD_NAMES or fld.endswith(("_sha256", "_digest"))
    if not is_hash_field and SECRET_PATTERN_RE.search(norm):
        hits.append("secret_token")
    if "@" in norm and EMAIL_RE.search(norm):
        hits.append("email")
    if CN_PHONE_RE.search(norm):
        hits.append("cn_phone")
    if CN_ID_RE.search(norm):
        hits.append("cn_id")
    if ABS_PATH_ANYWHERE_RE.search(norm):
        hits.append("abs_path")
    return hits


def scan_payload_for_pii_or_secret(
    payload: Any,
    *,
    allow_email_fields: frozenset[str] = frozenset(),
    max_depth: int = MAX_SCAN_DEPTH,
) -> list[dict[str, str]]:
    """递归扫描任意 JSON 结构的全部键名与字符串值，返回脱敏命中列表（绝不回显敏感原文）。"""
    findings: list[dict[str, str]] = []

    def _walk(node: Any, path: str, field_name: str, depth: int) -> None:
        if depth > max_depth:
            raise ValueError(f"JSON 嵌套深度超过上限 {max_depth}：{path}")
        if isinstance(node, Mapping):
            for k, v in node.items():
                key_str = str(k)
                for h in scan_string_for_pii_or_secret(key_str, field_name=""):
                    findings.append({"path": f"{path}.<key>", "kind": h})
                _walk(v, f"{path}.{key_str}" if path else key_str, key_str, depth + 1)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]", field_name, depth + 1)
        elif isinstance(node, str):
            for h in scan_string_for_pii_or_secret(node, field_name=field_name):
                if h == "email" and field_name in allow_email_fields:
                    continue
                findings.append({"path": path or "<root>", "kind": h})
        elif isinstance(node, float) and not math.isfinite(node):
            raise ValueError(f"{path} 包含非有限浮点数")

    _walk(payload, "", "", 0)
    return findings


_GENERIC_BEARER_SECRET_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._~+/=-]{8,}"
    r"|Authorization\s*:\s*(?:Bearer|Basic|Token)\s+[^\s,;\"']{6,}"
    r"|\b(?:password|passwd|api_key|access_token|auth_token|client_secret)\s*[=:]\s*[^\s,;\"']{6,})",
    re.IGNORECASE,
)


def scrub_text_pii_and_secrets(
    text: str,
    *,
    max_len: int | None = None,
    mask_email: bool = True,
) -> str:
    """统一脱敏文本中的密钥、Bearer/Authorization 凭据、宿主机绝对路径、邮箱、手机号（含中文紧贴）与身份证号。"""
    cleaned = unicodedata.normalize("NFKC", str(text or ""))
    cleaned = SECRET_PATTERN_RE.sub("[SECRET_REDACTED]", cleaned)
    cleaned = _GENERIC_BEARER_SECRET_RE.sub("[SECRET_REDACTED]", cleaned)
    cleaned = ABS_PATH_ANYWHERE_RE.sub("[REDACTED]", cleaned)
    if mask_email and "@" in cleaned:
        cleaned = EMAIL_RE.sub("[REDACTED]", cleaned)
    cleaned = CN_PHONE_RE.sub("[REDACTED]", cleaned)
    cleaned = CN_ID_RE.sub("[REDACTED]", cleaned)
    if max_len is not None and len(cleaned) > max_len:
        return cleaned[:max_len] + "…"
    return cleaned


def is_loopback_or_private_url(raw_url: str) -> bool:
    """判断 URL 主机是否属于回环地址或 RFC1918/ULA 私网地址。"""
    text = str(raw_url or "").strip()
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        ip_obj = ipaddress.ip_address(host)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        return bool(ip_obj.is_loopback or ip_obj.is_private)
    except ValueError:
        return host.endswith(".local") or host.endswith(".internal")


_SSL_CTX_CACHE_LOCK = threading.Lock()
_SSL_CTX_CACHE: dict[tuple[str, int, int], ssl.SSLContext] = {}


def resolve_ssl_context(
    *,
    ca_bundle: str = "",
    env: Mapping[str, str] | None = None,
) -> ssl.SSLContext | None:
    """根据 `BANDI_CA_BUNDLE` 构造企业自定义信任库 SSLContext；按 (path, mtime_ns, size) 缓存，路径无效时 fail-closed 报错。"""
    environ = os.environ if env is None else env
    raw_ca = str(ca_bundle or environ.get(CA_BUNDLE_ENV, "") or "").strip()
    if not raw_ca:
        return None
    ca_path = Path(raw_ca)
    try:
        st = ca_path.stat()
    except OSError:
        raise EnterpriseSecurityError(
            "ca_bundle_missing",
            f"企业自定义 CA 证书包文件不存在或不可读（{CA_BUNDLE_ENV}）",
        ) from None
    if not ca_path.is_file():
        raise EnterpriseSecurityError(
            "ca_bundle_missing",
            f"企业自定义 CA 证书包文件不存在或不可读（{CA_BUNDLE_ENV}）",
        )
    cache_key = (str(ca_path.resolve()), int(st.st_mtime_ns), int(st.st_size))
    with _SSL_CTX_CACHE_LOCK:
        cached = _SSL_CTX_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        ctx = ssl.create_default_context(cafile=str(ca_path))
    except (OSError, ssl.SSLError, ValueError) as exc:
        raise EnterpriseSecurityError(
            "ca_bundle_invalid",
            f"加载企业自定义 CA 证书包失败：{type(exc).__name__}",
        ) from None
    with _SSL_CTX_CACHE_LOCK:
        if len(_SSL_CTX_CACHE) >= 32:
            _SSL_CTX_CACHE.clear()
        _SSL_CTX_CACHE[cache_key] = ctx
    return ctx


def build_enterprise_opener(
    *,
    target_url: str = "",
    allow_proxy: bool | None = None,
    ca_bundle: str = "",
    env: Mapping[str, str] | None = None,
) -> Callable[..., Any]:
    """构造带企业 CA 证书与显式代理隔离策略的 urllib opener.open 可调用对象。

    策略：
    - 若显式传入 `allow_proxy=False`，或 `allow_proxy is None` 且目标为回环/私网地址且未开启
      `BANDI_ALLOW_HTTP_PROXY=1`，则强制注入 `ProxyHandler({})` 绕过宿主机 `HTTP_PROXY`/`HTTPS_PROXY`；
    - 若配置了 `BANDI_CA_BUNDLE`，则强制使用该 PEM 证书束验证 HTTPS 服务端证书（无效则 fail-closed）。
    """
    environ = os.environ if env is None else env
    ssl_ctx = resolve_ssl_context(ca_bundle=ca_bundle, env=environ)
    env_allow_proxy = str(environ.get(ALLOW_HTTP_PROXY_ENV, "") or "").strip().lower() in _TRUTHY_VALUES

    handlers: list[Any] = []
    if allow_proxy is False or (allow_proxy is None and is_loopback_or_private_url(target_url) and not env_allow_proxy):
        handlers.append(urllib.request.ProxyHandler({}))
    if ssl_ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))

    if not handlers:
        return urllib.request.urlopen
    opener = urllib.request.build_opener(*handlers)
    return opener.open


def log_sanitized_internal_error(
    scope: str,
    exc: BaseException,
    *,
    path: str = "",
) -> str:
    """记录脱敏单行服务端内部错误到 stderr，返回不透明 `err_<8hex>` 供 500 响应关联排障。"""
    error_id = f"err_{uuid.uuid4().hex[:8]}"
    clean_scope = re.sub(r"[^A-Za-z0-9._-]", "_", str(scope or "fde"))[:40]
    clean_path = scrub_text_pii_and_secrets(str(path or ""), max_len=160)
    clean_detail = scrub_text_pii_and_secrets(str(exc), max_len=200)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "level": "ERROR",
        "scope": clean_scope,
        "error_id": error_id,
        "exc_type": type(exc).__name__,
        "path": clean_path,
        "detail": clean_detail,
    }
    try:
        sys.stderr.write(json.dumps(record, ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except OSError:
        pass
    return error_id


__all__ = [
    "ABS_PATH_ANYWHERE_RE",
    "ALLOW_HTTP_PROXY_ENV",
    "CA_BUNDLE_ENV",
    "CN_ID_RE",
    "CN_PHONE_RE",
    "EMAIL_RE",
    "EnterpriseSecurityError",
    "FENCE_TAG_RE",
    "HASH_FIELD_NAMES",
    "MAX_SCAN_DEPTH",
    "SECRET_PATTERN_RE",
    "build_enterprise_opener",
    "is_loopback_or_private_url",
    "log_sanitized_internal_error",
    "normalize_identity",
    "resolve_ssl_context",
    "same_actor_identity",
    "scan_payload_for_pii_or_secret",
    "scan_string_for_pii_or_secret",
    "scrub_text_pii_and_secrets",
]
