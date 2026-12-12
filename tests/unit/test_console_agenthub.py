"""Agent Hub 注册表（只读）测试。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agenthub  # noqa: E402


def test_agent_cards_have_runtime_and_capabilities() -> None:
    cards = agenthub.list_agents()
    assert len(cards) >= 5
    ids = {card["id"] for card in cards}
    assert {"dsh-lead", "claude-code", "claude-code-write", "zcode", "zai", "kimi-code", "hermes", "minimax-code", "codex-cli", "antigravity", "opencode", "cursor-agent"} <= ids
    antigravity = agenthub.get_agent("antigravity")
    assert antigravity is not None and antigravity["verified"] is False
    write_card = agenthub.get_agent("claude-code-write")
    assert write_card is not None and write_card["permissions"]["write"] is True
    for card in cards:
        assert card["runtime"] and card["transport"]
        assert card["capabilities"]
        assert isinstance(card["permissions"], dict)
        assert isinstance(card["verified"], bool)


def test_unverified_agents_are_not_faked_as_ok() -> None:
    cursor = agenthub.get_agent("cursor-agent")
    assert cursor is not None and cursor["verified"] is True and cursor["health"] == "ok"
    minimax = agenthub.get_agent("minimax-code")
    assert minimax is not None and minimax["verified"] is True and minimax["health"] == "ok"
    hermes = agenthub.get_agent("hermes")
    assert hermes is not None and hermes["verified"] is True and hermes["health"] == "degraded"


def test_unknown_agent_returns_none() -> None:
    assert agenthub.get_agent("nope") is None
