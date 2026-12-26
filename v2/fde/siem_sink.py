"""企业 SIEM 脱敏事件导出器（v2.4.0 · 可选 JSONL 文件 + Webhook，严格 fail-open）。

安全与架构边界（纯 Python 标准库）：
1. 默认静默关闭：仅当配置了 `BANDI_SIEM_AUDIT_PATH` 或 `BANDI_SIEM_WEBHOOK_URL` 时启用；
2. 强制前置脱敏：所有字符串字段经 `security_primitives.scrub_text_pii_and_secrets` 清洗，
   凭据类键名整键剔除，绝不把明文令牌、密码、身份证号或宿主机路径发往外部 SIEM；
3. 强制 fail-open：SIEM 文件写入或 Webhook 发送失败（超时/断网/5xx）绝不拖垮或阻塞核心业务写接口；
4. Webhook 请求经 `security_primitives.build_enterprise_opener` 走企业自定义 CA（`BANDI_CA_BUNDLE`）
   并遵循私网代理隔离策略，且仅允许 `https://` 或回环 `http://`。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from . import security_primitives

SIEM_FILE_PATH_ENV = "BANDI_SIEM_AUDIT_PATH"
SIEM_WEBHOOK_URL_ENV = "BANDI_SIEM_WEBHOOK_URL"
SIEM_WEBHOOK_TIMEOUT_S = 2.0

_FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "console_token",
        "x-console-token",
        "authorization",
        "secret",
        "password",
        "api_key",
        "apikey",
        "csrf_token",
        "session_token",
    }
)
_FILE_LOCK = threading.Lock()


def sanitize_siem_payload(value: Any, *, depth: int = 0) -> Any:
    """递归脱敏 SIEM 载荷：移除凭据键并对所有字符串剥离 PII/密钥/绝对路径。"""
    if depth > 12:
        return "[DEPTH_LIMIT]"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in _FORBIDDEN_KEYS:
                continue
            out[key_str] = sanitize_siem_payload(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_siem_payload(item, depth=depth + 1) for item in value[:64]]
    if isinstance(value, str):
        return security_primitives.scrub_text_pii_and_secrets(value, max_len=300)
    return value


def _is_safe_webhook_url(raw_url: str) -> bool:
    text = str(raw_url or "").strip()
    if not text or len(text) > 500:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = parsed.hostname.strip().lower()
    if parsed.scheme == "http" and host not in ("127.0.0.1", "localhost", "::1"):
        return False
    return True


def emit_siem_event(
    event: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> bool:
    """向已配置的 SIEM 落盘路径或 Webhook 投递脱敏事件；未配置或失败时静默返回 False（fail-open）。"""
    environ = os.environ if env is None else env
    file_path = str(environ.get(SIEM_FILE_PATH_ENV, "") or "").strip()
    webhook_url = str(environ.get(SIEM_WEBHOOK_URL_ENV, "") or "").strip()
    if not file_path and not webhook_url:
        return False

    clean_event = sanitize_siem_payload(event)
    encoded = json.dumps(clean_event, ensure_ascii=False, separators=(",", ":"))
    emitted = False

    if file_path:
        try:
            target = Path(file_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            with _FILE_LOCK:
                with target.open("a", encoding="utf-8") as fh:
                    fh.write(encoded + "\n")
                    fh.flush()
            emitted = True
        except OSError:
            pass

    if webhook_url and _is_safe_webhook_url(webhook_url):
        try:
            open_fn = opener or security_primitives.build_enterprise_opener(
                target_url=webhook_url,
                env=environ,
            )
            req = urllib.request.Request(
                webhook_url,
                data=encoded.encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            with open_fn(req, timeout=SIEM_WEBHOOK_TIMEOUT_S) as resp:
                resp.read(256)
            emitted = True
        except (
            urllib.error.URLError,
            urllib.error.HTTPError,
            TimeoutError,
            OSError,
            security_primitives.EnterpriseSecurityError,
        ):
            pass

    return emitted


__all__ = [
    "SIEM_FILE_PATH_ENV",
    "SIEM_WEBHOOK_TIMEOUT_S",
    "SIEM_WEBHOOK_URL_ENV",
    "emit_siem_event",
    "sanitize_siem_payload",
]
