"""Agent Hub —— Agent 注册表（**只读**，先链接实体，不派活）。

## 为什么需要

控制台过去只认 `executor:model` 字符串（“哪条线路”），不认 **Agent 实体**：
同一个 Claude Code 能干什么、健康吗、并发多少、装了什么能力，都无处可查。
本模块给每个 Agent 一张 **AgentCard**（参考 A2A / agenthub 的注册表思路）：

* `runtime` —— 真实运行时（dsh / claude-code / kimi-code / hermes / minimax-code）；
* `capabilities` —— 它能接的活（能力标签，供 Router 选人）；
* `models` —— 这条运行时下允许的模型（模型仍是可选项，不是 Agent 本身）；
* `permissions` —— 写/网络/命令边界；
* `verified` —— 本机是否亲验过（**未验证不假装可用**）。

## 铁律

* **只读** —— 本模块不启动进程、不改配置、不探活（探活是下一步的显式动作）；
* **不编** —— 没验证过的 Agent 标 `verified=False`，字段缺就写 null；
* **模型 ≠ Agent** —— 模型是 AgentCard 的一个字段，不是注册表的键。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AgentCard:
    """一张 Agent 卡（**只读**）。"""

    id: str
    name: str
    runtime: str
    transport: str
    capabilities: tuple[str, ...]
    models: tuple[str, ...] = ()
    permissions: dict[str, Any] = field(default_factory=dict)
    concurrency: int = 1
    verified: bool = False
    health: str = "unknown"
    notes: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "runtime": self.runtime,
            "transport": self.transport,
            "capabilities": list(self.capabilities),
            "models": list(self.models),
            "permissions": dict(self.permissions),
            "concurrency": self.concurrency,
            "verified": self.verified,
            "health": self.health,
            "notes": self.notes,
        }


#: 本机已接入/计划接入的 Agent（**不是模型清单**）。
AGENTS: tuple[AgentCard, ...] = (
    AgentCard(
        id="dsh-lead",
        name="DSH（脑）",
        runtime="dsh",
        transport="session",
        capabilities=("task.plan", "task.accept", "code.review", "gate.run", "package"),
        models=("deepseek-flash",),
        permissions={"write": True, "network": "loopback+allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="ok",
        notes="拆单/验收/跨仓编排；不替手写业务码（紧急修复除外）",
    ),
    AgentCard(
        id="claude-code",
        name="Claude Code",
        runtime="claude-code",
        transport="cli",
        capabilities=("code.edit", "test.run", "git.diff", "review.readonly"),
        models=("claude-opus-5-5", "claude-fable-5-2"),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="ok",
        notes="隔离 CLAUDE_CONFIG_DIR；临时 settings 禁写/禁 Bash 的只读模式已验证",
    ),
    AgentCard(
        id="claude-code-write",
        name="Claude Code（写）",
        runtime="claude-code",
        transport="cli",
        capabilities=("code.edit", "test.run", "git.diff"),
        models=("claude-opus-5-5", "claude-sonnet-5"),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="ok",
        notes="独立临时 settings 允许 Write/Edit/Bash + acceptEdits；真写冒烟已验证，不改全局配置",
    ),
    AgentCard(
        id="zai",
        name="Z.AI GLM",
        runtime="zai-api",
        transport="http",
        capabilities=("chat", "review.readonly"),
        models=("GLM-5.3",),
        permissions={"write": False, "network": "z.ai", "shell": False},
        concurrency=4,
        verified=True,
        health="ok",
        notes="Z.AI 原生 API（Anthropic 兼容）；只读文本，不改文件",
    ),
    AgentCard(
        id="zcode",
        name="ZCode",
        runtime="zcode",
        transport="cli",
        capabilities=("code.edit", "test.run", "review.readonly"),
        models=("GLM-5.3",),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=False,
        health="degraded",
        notes="headless CLI 已接（plan/edit）；需先 zcode login 才能真跑",
    ),
    AgentCard(
        id="kimi-code",
        name="Kimi Code",
        runtime="kimi-code",
        transport="cli",
        capabilities=("code.edit", "design.ui", "long.context", "review.readonly"),
        models=("kimi-k3.1-pro",),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="ok",
        notes="只读 agent（Read/Glob/Grep）已验证；可做前端/长文并行手",
    ),
    AgentCard(
        id="hermes",
        name="Hermes",
        runtime="hermes",
        transport="cli",
        capabilities=("code.edit", "automation", "skill.use"),
        models=(),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="degraded",
        notes="已装 v0.23.1：主认证失败，走 minimax-cn/MiniMax-M3 fallback；要当代码手需先修主认证",
    ),
    AgentCard(
        id="minimax-code",
        name="MiniMax Code",
        runtime="minimax-code",
        transport="cli",
        capabilities=("code.review", "text.analysis", "report.write"),
        models=("MiniMax-M3", "MiniMax-M3.1-Flash[1m]"),
        permissions={"write": False, "network": "allowlist", "shell": False},
        concurrency=1,
        verified=True,
        health="ok",
        notes="mmx TokenPlan 已认证；只读文本/评审，不能改文件；走 agent:minimax-code|<model>",
    ),
    AgentCard(
        id="codex-cli",
        name="Codex CLI",
        runtime="codex",
        transport="cli",
        capabilities=("code.edit", "code.review", "test.run"),
        models=("gpt-6.1-sol", "gpt-6.3-astra"),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="ok",
        notes="Codex CLI 0.175；官方订阅；默认 gpt-6.1-sol（CLI 实跑 OK）。桌面端可用 gpt-6.3-astra；CLI 的 ChatGPT 模型目录不含 6.3，需单独桥接/授权",
    ),
    AgentCard(
        id="antigravity",
        name="Antigravity（Gemini）",
        runtime="antigravity",
        transport="cli",
        capabilities=("code.review", "long.context", "review.readonly"),
        models=("gemini-4-neon-high",),
        permissions={"write": False, "network": "allowlist", "shell": False},
        concurrency=1,
        verified=False,
        health="unknown",
        notes="candidate：agy CLI 已安装；先跑 probe/readonly 评审，未验证不进主链",
    ),
    AgentCard(
        id="opencode",
        name="OpenCode",
        runtime="opencode",
        transport="cli",
        capabilities=("code.edit", "code.review", "mcp.use"),
        models=("opencode/deepseek-v4.1-flash-free",),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="ok",
        notes="2.2.1 亲验可用（deepseek free）；beam 等模型地区被拒，需模型白名单",
    ),
    AgentCard(
        id="cursor-agent",
        name="Cursor Agent",
        runtime="cursor-agent",
        transport="cli",
        capabilities=("code.edit", "mcp.use"),
        models=(),
        permissions={"write": True, "network": "allowlist", "shell": True},
        concurrency=1,
        verified=True,
        health="ok",
        notes="扩展内 CLI 2026.11.13 已登录；支持 --print/--mode plan，模型目录可探",
    ),
)

def list_agents() -> list[dict[str, Any]]:
    """所有 AgentCard（**只读，新的在前不适用；按注册顺序**）。"""
    return [card.as_dict() for card in AGENTS]


def get_agent(agent_id: str) -> dict[str, Any] | None:
    """按 id 取一张卡；未知 ⇒ `None`（调用方回 404）。"""
    wanted = str(agent_id or "").strip()
    for card in AGENTS:
        if card.id == wanted:
            return card.as_dict()
    return None


__all__ = ["AgentCard", "AGENTS", "get_agent", "list_agents"]




