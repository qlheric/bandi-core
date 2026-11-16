from __future__ import annotations

from pathlib import Path

from v2.touch.inbox import Inbox


def _record(inbox: Inbox, event_id: str, text: str, ts: float) -> None:
    class Msg:
        pass

    msg = Msg()
    msg.event_id = event_id
    msg.message_id = f"m-{event_id}"
    msg.chat_id = "chat"
    msg.open_id = "ou"
    msg.text = text
    msg.is_p2p = False
    inbox.record(msg, ts=ts)


def test_inbox_pending_until_done(tmp_path: Path) -> None:
    inbox = Inbox(tmp_path / "inbox.jsonl")
    _record(inbox, "e1", "原文一", 100.0)
    assert [r.event_id for r in inbox.pending(min_age_s=0, now=200)] == ["e1"]
    inbox.mark_done("e1")
    assert inbox.pending(min_age_s=0, now=200) == []


def test_inbox_min_age_filters(tmp_path: Path) -> None:
    inbox = Inbox(tmp_path / "inbox.jsonl")
    _record(inbox, "e1", "刚收到", 950.0)
    assert inbox.pending(min_age_s=100, now=1000) == []
    assert [r.event_id for r in inbox.pending(min_age_s=100, now=1100)] == ["e1"]
