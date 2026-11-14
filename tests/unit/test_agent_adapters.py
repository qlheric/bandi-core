"""Agent 适配器协议测试（不真跑 LLM）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agent_adapters  # noqa: E402


def test_adapters_registered() -> None:
    ids = {item["id"] for item in agent_adapters.list_adapters()}
    assert {"claude-code", "kimi-code", "codex-cli", "hermes", "opencode",
            "cursor-agent", "minimax-code", "dsh-lead"} <= ids
    by_id = {item["id"]: item for item in agent_adapters.list_adapters()}
    assert by_id["codex-cli"]["headless"] is True
    assert by_id["cursor-agent"]["headless"] is False


def test_readonly_requires_capable_adapter() -> None:
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.run_agent("hermes", "test", readonly=True)
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.run_agent("opencode", "test", readonly=True)


def test_unknown_agent_rejected() -> None:
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.get_adapter("nope")


def test_unsupported_agent_fails_cleanly() -> None:
    probe = agent_adapters.probe_agent("cursor-agent")
    assert probe["ok"] is False and "人机协同" in probe["error"]
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.run_agent("cursor-agent", "test")
