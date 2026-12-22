"""v0.2：Portal 客户动作 → 飞书脱敏通知桥接测试（fail-open + 零 PII/token 泄露）。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.portal import notifier  # noqa: E402


def test_notifier_unconfigured_is_silent_noop(monkeypatch) -> None:
    monkeypatch.setattr(notifier, "NOTIFY_SENDER", None)
    monkeypatch.delenv(notifier.WEBHOOK_ENV, raising=False)
    ok = notifier.notify_portal_action(
        engagement_id="e1",
        action="ac_signoff",
        object_id="AC-1",
        result="approved",
        actor_role="client_approver",
    )
    assert ok is False


def test_notifier_sends_sanitized_metadata_only(monkeypatch) -> None:
    captured: list[dict] = []

    def _fake_sender(event: dict) -> bool:
        captured.append(event)
        return True

    monkeypatch.setattr(notifier, "NOTIFY_SENDER", _fake_sender)
    ok = notifier.notify_portal_action(
        engagement_id="e1",
        action="cr_submitted",
        object_id="cr_123",
        result="requested",
        actor_role="client_reviewer",
    )
    assert ok is True
    assert len(captured) == 1
    assert set(captured[0].keys()) == {"engagement_id", "action", "object_id", "result", "actor_role"}
    text = notifier.format_feishu_text(captured[0])
    assert "e1" in text and "cr_submitted" in text and "cr_123" in text


def test_notifier_is_strictly_fail_open_on_sender_exception(monkeypatch) -> None:
    def _boom(_event: dict) -> bool:
        raise RuntimeError("feishu unreachable")

    monkeypatch.setattr(notifier, "NOTIFY_SENDER", _boom)
    ok = notifier.notify_portal_action(
        engagement_id="e1",
        action="go_live_business",
        object_id="apr_1",
        result="approved",
        actor_role="business",
    )
    assert ok is False
