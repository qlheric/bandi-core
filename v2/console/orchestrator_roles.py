"""M2 真实角色桥（S3 实链的最小切片）。

- Executor：真实 Agent CLI 在 worktree 里干活（默认 Codex）。
- Reviewer：另一个 Agent 独立评审（默认 MiniMax 只读文本）。
- 仍不碰 git/merge；artifact 冻结由 OrchestratorAdapter/契约层负责。
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from v2.console import agent_adapters
from v2.console import orchestrator


class RoleError(RuntimeError):
    """真实角色执行失败。"""


@dataclass
class AgentExecutor:
    """用真实 Agent CLI 执行 plan；返回改动文件清单。"""

    agent_id: str = "codex-cli"
    model: str = ""
    actor: str = "executor"

    def execute(self, ctx: Any, plan: orchestrator.Plan, workspace: Path) -> orchestrator.Execution:
        prompt = (
            "你是执行者。按以下计划在当前工作区完成工作，改文件；不要 commit。\n"
            f"任务: {ctx.title}\n验收: {'; '.join(ctx.acceptance) or '—'}\n"
            "计划:\n" + "\n".join(f"- {item}" for item in plan.subgoals)
        )
        result = agent_adapters.run_agent(
            self.agent_id, prompt, model=self.model, cwd=Path(workspace),
            timeout_s=300.0, readonly=False,
        )
        if not result.ok:
            raise RoleError(f"executor 失败：{result.error}")
        files = tuple(
            str(item.get("path")) for item in (result.artifacts or [])
            if isinstance(item, Mapping) and item.get("path") and not str(item.get("path")).startswith(".bandi")
        )
        return orchestrator.Execution(artifacts=files, text=result.text)


@dataclass
class MinimaxReviewer:
    """用 MiniMax 对冻结 artifact 做独立评审（只读）。"""

    model: str = "MiniMax-M3"
    actor: str = "reviewer"

    def review(self, ctx: Any, artifact_ref: Mapping[str, Any]) -> orchestrator.Verdict:
        workspace = Path(str(artifact_ref.get("workspace") or ""))
        files = artifact_ref.get("files") or []
        snippets = []
        for item in files[:3]:
            relative = str(item.get("path") or "")
            path = (workspace / relative).resolve() if workspace else Path(relative)
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            snippets.append(f"--- {relative} ---\n{text[:6000]}")
        diff = ""
        if workspace:
            try:
                diff = subprocess.run(
                    ["git", "-C", str(workspace), "diff", "--"] +
                    [str(item.get("path")) for item in files if item.get("path")],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=15, stdin=subprocess.DEVNULL,
                ).stdout
            except (OSError, subprocess.SubprocessError):
                diff = ""
        prompt = (
            "你是独立评审。只输出一行：PASS / FAIL / UNKNOWN。\n"
            "只有验收明确满足才 PASS；没看到证据/不确定输出 UNKNOWN。\n"
            f"任务: {ctx.title}\n验收: {'; '.join(ctx.acceptance) or '—'}\n"
            "diff:\n" + (diff[:8000] if diff else "（无 diff）") + "\n"
            "artifact:\n" + ("\n".join(snippets) if snippets else "（没有可读 artifact）")
        )
        result = agent_adapters.run_agent(
            "minimax-code", prompt, model=self.model, cwd=workspace if workspace else None,
            timeout_s=120.0, readonly=True,
        )
        if not result.ok:
            return orchestrator.Verdict(status="unknown", detail=f"reviewer 不可用：{result.error}")
        first = (result.text or "").strip().upper()
        status = "ok" if first.startswith("PASS") else ("fail" if first.startswith("FAIL") else "unknown")
        return orchestrator.Verdict(status=status, detail=result.text)


__all__ = ["AgentExecutor", "MinimaxReviewer", "RoleError"]
