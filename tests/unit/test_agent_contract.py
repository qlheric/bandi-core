"""M2 编排契约（S2）测试：单 Task、reviewer 独立、artifact 冻结。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agent_contract as contract  # noqa: E402


def test_task_context_from_task() -> None:
    ctx = contract.TaskContext.from_task({
        "id": "task_1", "title": "做报表", "task_type": "report",
        "acceptance": ["有口径", "有数字"], "depends_on": ["task_0"],
        "project_id": "p1",
    }, context_pack=".bandi/context/context.md", capabilities=("role-data-analyst",),
       budget={"max_tokens": 1000}, traceparent="00-abc-def-01")
    assert ctx.task_id == "task_1" and ctx.task_type == "report"
    assert ctx.acceptance == ("有口径", "有数字")
    assert ctx.as_dict()["budget"] == {"max_tokens": 1000}
    with pytest.raises(contract.ContractError):
        contract.TaskContext.from_task({"title": "无 id"})


def test_reviewer_must_be_independent() -> None:
    events = [
        contract.StageEvent(stage="plan", actor="planner", status="ok"),
        contract.StageEvent(stage="execute", actor="exec", status="ok"),
        contract.StageEvent(stage="verify", actor="exec", status="ok"),
    ]
    with pytest.raises(contract.ContractError):
        contract.validate_stage_events(events, executor_actor="exec")


def test_unknown_must_escalate() -> None:
    bad = [
        contract.StageEvent(stage="plan", actor="planner", status="ok"),
        contract.StageEvent(stage="execute", actor="exec", status="ok"),
        contract.StageEvent(stage="verify", actor="qa", status="unknown"),
    ]
    with pytest.raises(contract.ContractError):
        contract.validate_stage_events(bad, executor_actor="exec")
    good = bad + [contract.StageEvent(stage="route", actor="router", status="ok",
                                      route_action="ESCALATE_HUMAN")]
    result = contract.validate_stage_events(good, executor_actor="exec")
    assert [item.stage for item in result] == ["plan", "execute", "verify", "route"]


def test_freeze_stage_is_deterministic_and_bounded(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "b.txt").write_text("world", encoding="utf-8")
    first = contract.freeze_stage(tmp_path, ["a.txt", "b.txt"], task_id="task_1", stage="execute")
    second = contract.freeze_stage(tmp_path, ["a.txt", "b.txt"], task_id="task_1", stage="execute")
    assert first["artifact_hash"] == second["artifact_hash"]
    assert len(first["files"]) == 2
    with pytest.raises(contract.ContractError):
        contract.freeze_stage(tmp_path, ["../outside.txt"], task_id="task_1", stage="execute")
    with pytest.raises(contract.ContractError):
        contract.freeze_stage(tmp_path, [], task_id="task_1", stage="execute")

    # 同前缀的兄弟目录（base-evil）不能靠 startswith 绕过。
    workspace = tmp_path / "base"
    workspace.mkdir()
    sibling = tmp_path / "base-evil"
    sibling.mkdir()
    (sibling / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(contract.ContractError):
        contract.freeze_stage(
            workspace, ["../base-evil/x.txt"], task_id="task_1", stage="execute"
        )
