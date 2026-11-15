import pytest

from v2.console import agent_adapters


@pytest.mark.parametrize("agent_id", ["hermes", "opencode"])
def test_unproven_readonly_agents_are_rejected_before_spawn(agent_id: str) -> None:
    """Hermes/OpenCode 未证明只读 ⇒ readonly 前置拒绝，不启动 CLI。"""
    with pytest.raises(agent_adapters.AgentAdapterError, match="未证明只读"):
        agent_adapters.run_agent(
            agent_id,
            "只读任务：只检查，不许改文件",
            readonly=True,
        )
