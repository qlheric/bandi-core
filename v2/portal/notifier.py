"""Portal 客户动作 → 飞书脱敏通知桥接（v0.2，fail-open，纯标准库）。

设计纪律：
- 仅发脱敏元数据（engagement_id / action / object_id / result / actor_role），
  绝不发送客户邮箱、评论正文、CR 描述、OTP 验证码、raw token 或文件内容；
- 配置来自环境变量 ``PORTAL_FEISHU_WEBHOOK_URL``（http/https），未配置时静默跳过；
- 支持测试注入 ``NOTIFY_SENDER``（接收 ``dict`` 事件，无需外网）；
- 任何发送失败/超时一律 fail-open 返回 ``False``，绝不阻断或回滚 Portal 主业务写入。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

WEBHOOK_ENV = "PORTAL_FEISHU_WEBHOOK_URL"
DEFAULT_TIMEOUT_SECONDS = 3.0

#: 测试可 monkeypatch 此可调用对象：`sender(event_dict) -> bool`
NOTIFY_SENDER: Callable[[dict[str, Any]], bool] | None = None


def _clean_webhook_url(raw: str) -> str:
    text = str(raw or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() for ch in text):
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return text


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
        "engagement_id": str(engagement_id or "")[:120],
        "action": str(action or "")[:80],
        "object_id": str(object_id or "")[:120],
        "result": str(result or "")[:80],
        "actor_role": str(actor_role or "")[:60],
    }


def format_feishu_text(event: dict[str, str]) -> str:
    return (
        f"[班底 Portal] 项目 {event['engagement_id']} | "
        f"动作 {event['action']} | 对象 {event['object_id']} | "
        f"结果 {event['result']}"
        + (f" | 角色 {event['actor_role']}" if event.get("actor_role") else "")
    )


def notify_portal_action(
    *,
    engagement_id: str,
    action: str,
    object_id: str,
    result: str,
    actor_role: str = "",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> bool:
    """fail-open 推送一条脱敏 Portal 客户动作到飞书（未配置或出错均返回 False，不抛异常）。"""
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
        url = _clean_webhook_url(os.environ.get(WEBHOOK_ENV, ""))
        if not url:
            return False
        body = json.dumps(
            {"msg_type": "text", "content": {"text": format_feishu_text(event)}},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=float(timeout_seconds)) as resp:
            return 200 <= int(getattr(resp, "status", 0)) < 300
    except Exception:  # noqa: BLE001 - fail-open：通知失败绝不阻断 Portal 审批/CR 主流程
        return False


__all__ = [
    "WEBHOOK_ENV",
    "NOTIFY_SENDER",
    "build_sanitized_event",
    "format_feishu_text",
    "notify_portal_action",
]
