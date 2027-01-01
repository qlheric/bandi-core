"""Portal 客户动作与运维巡检 → 多渠道企业群脱敏通知桥接（v0.2 → v1.7.0，fail-open，纯标准库）。

设计纪律：
- 仅发脱敏元数据（engagement_id / action / object_id / result / actor_role），
  绝不发送客户邮箱、评论正文、CR 描述、OTP 验证码、raw token 或文件内容，并对字段二次擦除邮箱与 Bearer 令牌；
- 支持 4 条原生通道（均可选，未配置静默跳过）：
  - 飞书：``PORTAL_FEISHU_WEBHOOK_URL``（100% 向后兼容）
  - 企业微信（WeCom）：``PORTAL_WECOM_WEBHOOK_URL``
  - 钉钉（DingTalk）：``PORTAL_DINGTALK_WEBHOOK_URL``
  - 通用脱敏 JSON Webhook：``PORTAL_GENERIC_WEBHOOK_URL``
- SSRF / 链路安全防护：公网默认强制 ``https://``（回环地址允许 ``http://``，或显式置
  ``PORTAL_WEBHOOK_ALLOW_INSECURE_HTTP=1``），永久拦截内嵌凭据、``169.254.0.0/16`` / ``fe80::/10``
  链路本地与云元数据主机；
- 支持测试注入 ``NOTIFY_SENDER``（接收 ``dict`` 事件，无需外网）；
- 任何通道发送失败/超时一律 fail-open 返回 ``False``，绝不阻断或回滚 Portal 审批/CR 主写入。
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping

WEBHOOK_ENV = "PORTAL_FEISHU_WEBHOOK_URL"
FEISHU_WEBHOOK_ENV = WEBHOOK_ENV
WECOM_WEBHOOK_ENV = "PORTAL_WECOM_WEBHOOK_URL"
DINGTALK_WEBHOOK_ENV = "PORTAL_DINGTALK_WEBHOOK_URL"
GENERIC_WEBHOOK_ENV = "PORTAL_GENERIC_WEBHOOK_URL"
ALLOW_INSECURE_HTTP_ENV = "PORTAL_WEBHOOK_ALLOW_INSECURE_HTTP"

CHANNEL_ENV_MAP: tuple[tuple[str, str], ...] = (
    ("feishu", FEISHU_WEBHOOK_ENV),
    ("wecom", WECOM_WEBHOOK_ENV),
    ("dingtalk", DINGTALK_WEBHOOK_ENV),
    ("generic", GENERIC_WEBHOOK_ENV),
)

DEFAULT_TIMEOUT_SECONDS = 3.0

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_FORBIDDEN_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "instance-data",
    }
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BEARER_RE = re.compile(r"(?i)\b(?:bearer|token|secret)\s*[=:]?\s*[A-Za-z0-9._-]{8,}")

#: 测试可 monkeypatch 此可调用对象：`sender(event_dict) -> bool`
NOTIFY_SENDER: Callable[[dict[str, Any]], bool] | None = None


def _is_truthy(raw: str) -> bool:
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _clean_webhook_url(raw: str, *, allow_insecure_http: bool = False) -> str:
    """校验 Webhook URL：拒绝元数据/链路本地 IP、内嵌凭据，公网默认要求 https。"""
    text = str(raw or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() for ch in text):
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""

    host = parsed.hostname.strip().lower().rstrip(".")
    if host in _FORBIDDEN_METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        return ""

    is_loopback = host in _LOOPBACK_HOSTS
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            return ""
        is_loopback = ip_obj.is_loopback

    if parsed.scheme == "http" and not is_loopback and not allow_insecure_http:
        return ""
    return text


def _scrub_field(value: str, limit: int) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return ""
    text = _EMAIL_RE.sub("<redacted-email>", text)
    text = _BEARER_RE.sub("<redacted-token>", text)
    return text[:limit]


def build_sanitized_event(
    *,
    engagement_id: str,
    action: str,
    object_id: str,
    result: str,
    actor_role: str = "",
) -> dict[str, str]:
    """构造脱敏后的最小通知载荷（严格白名单字段，无 PII/正文/凭据）。"""
    return {
        "engagement_id": _scrub_field(engagement_id, 120),
        "action": _scrub_field(action, 80),
        "object_id": _scrub_field(object_id, 120),
        "result": _scrub_field(result, 80),
        "actor_role": _scrub_field(actor_role, 60),
    }


def format_feishu_text(event: dict[str, str]) -> str:
    return (
        f"[班底 Portal] 项目 {event['engagement_id']} | "
        f"动作 {event['action']} | 对象 {event['object_id']} | "
        f"结果 {event['result']}"
        + (f" | 角色 {event['actor_role']}" if event.get("actor_role") else "")
    )


def format_channel_payload(channel: str, event: dict[str, str]) -> dict[str, Any]:
    """按目标企业通知渠道构造标准化脱敏 JSON 请求体。"""
    text = format_feishu_text(event)
    ch = str(channel or "").strip().lower()
    if ch == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if ch in ("wecom", "dingtalk"):
        return {"msgtype": "text", "text": {"content": text}}
    if ch == "generic":
        return {
            "source": "bandi-fde",
            "schema_version": "bandi-desensitized-alert-v1",
            "event": dict(event),
            "summary": text,
        }
    raise ValueError(f"unsupported notification channel: {channel!r}")


def dispatch_desensitized_notification(
    event: dict[str, str],
    *,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """向所有已配置的企业渠道并行/逐一发送脱敏通知（严格 fail-open，绝不回显 Webhook URL）。"""
    environ = os.environ if env is None else env
    allow_http = _is_truthy(str(environ.get(ALLOW_INSECURE_HTTP_ENV, "")))
    open_fn = opener or urllib.request.urlopen

    attempted: list[str] = []
    succeeded: list[str] = []
    failed: list[str] = []
    skipped_invalid: list[str] = []
    skipped_egress_blocked: list[str] = []

    from v2.fde import egress_guard as _egress_guard

    for channel, env_key in CHANNEL_ENV_MAP:
        raw_url = str(environ.get(env_key, "") or "").strip()
        if not raw_url:
            continue
        url = _clean_webhook_url(raw_url, allow_insecure_http=allow_http)
        if not url:
            skipped_invalid.append(channel)
            continue
        try:
            _egress_guard.enforce_egress(
                None,
                "",
                channel="webhook_notification",
                target_url=url,
                env=environ,
            )
        except _egress_guard.EgressGuardError:
            skipped_egress_blocked.append(channel)
            continue
        attempted.append(channel)
        try:
            body = json.dumps(format_channel_payload(channel, event), ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            with open_fn(req, timeout=float(timeout_seconds)) as resp:
                ok = 200 <= int(getattr(resp, "status", 0)) < 300
            if ok:
                succeeded.append(channel)
            else:
                failed.append(channel)
        except Exception:  # noqa: BLE001 - 单渠道失败不阻断其余渠道与主业务
            failed.append(channel)

    return {
        "delivered": bool(succeeded),
        "channels_attempted": attempted,
        "channels_succeeded": succeeded,
        "channels_failed": failed,
        "channels_skipped_invalid": skipped_invalid,
        "channels_skipped_egress_blocked": skipped_egress_blocked,
    }


def notify_portal_action(
    *,
    engagement_id: str,
    action: str,
    object_id: str,
    result: str,
    actor_role: str = "",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> bool:
    """fail-open 推送一条脱敏 Portal 动作到已配置渠道（未配置或出错均返回 False，不抛异常）。"""
    event = build_sanitized_event(
        engagement_id=engagement_id,
        action=action,
        object_id=object_id,
        result=result,
        actor_role=actor_role,
    )
    try:
        if NOTIFY_SENDER is not None:
            return bool(NOTIFY_SENDER(event))
        report = dispatch_desensitized_notification(
            event,
            env=env,
            timeout_seconds=timeout_seconds,
            opener=opener,
        )
        return bool(report["delivered"])
    except Exception:  # noqa: BLE001 - fail-open：通知失败绝不阻断 Portal 审批/CR 主流程
        return False


def notify_ops_alert(
    *,
    engagement_id: str,
    category: str,
    object_id: str,
    severity: str,
    summary_code: str,
    actor_role: str = "ops_patrol",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> bool:
    """fail-open 推送一条脱敏运维/超时审批/巡检告警（复用严格零 PII 白名单与多渠道分发）。"""
    clean_cat = _scrub_field(category, 40) or "alert"
    clean_sev = _scrub_field(severity, 24) or "warn"
    clean_code = _scrub_field(summary_code, 48) or "attention_required"
    return notify_portal_action(
        engagement_id=engagement_id,
        action=f"ops_{clean_cat}",
        object_id=object_id,
        result=f"{clean_sev}:{clean_code}",
        actor_role=actor_role,
        timeout_seconds=timeout_seconds,
        env=env,
        opener=opener,
    )


__all__ = [
    "WEBHOOK_ENV",
    "FEISHU_WEBHOOK_ENV",
    "WECOM_WEBHOOK_ENV",
    "DINGTALK_WEBHOOK_ENV",
    "GENERIC_WEBHOOK_ENV",
    "ALLOW_INSECURE_HTTP_ENV",
    "CHANNEL_ENV_MAP",
    "NOTIFY_SENDER",
    "build_sanitized_event",
    "format_feishu_text",
    "format_channel_payload",
    "dispatch_desensitized_notification",
    "notify_portal_action",
    "notify_ops_alert",
]
