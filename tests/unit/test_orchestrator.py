"""S3 编排适配器骨架测试（Fake 角色）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agent_contract as contract  # noqa: E402
from v2.console import orchestrator  # noqa: E402


def _ctx() -> contract.TaskContext:
    return contract.TaskContext(task_id="task_1", title="做一条报表", task_type="report",
                                acceptance=("有数字",))


def test_pass_path_and_stage_replay(tmp_path: Path) -> None:
    adapter = orchestrator.OrchestratorAdapter(
        orchestrator.FakePlanner(), orchestrator.FakeExecutor(),
        orchestrator.FakeReviewer("ok"), orchestrator.FakeRouter(),
    )
    result = adapter.run_task(_ctx(), tmp_path)
    assert result.ok is True and result.stop_reason == "pass"
    assert [item.stage for item in result.stage_events] == ["plan", "execute", "verify"]
    assert result.artifact_ref["artifact_hash"]
    assert (tmp_path / "artifact.txt").is_file()


def test_fail_routes_and_unknown_escalates(tmp_path: Path) -> None:
    fail = orchestrator.OrchestratorAdapter(
        orchestrator.FakePlanner(), orchestrator.FakeExecutor(),
        orchestrator.FakeReviewer("fail"), orchestrator.FakeRouter(),
    )
    result = fail.run_task(_ctx(), tmp_path)
    assert result.ok is False and result.stop_reason == "fail"
    assert result.route_action == "RETRY"
    assert [item.stage for item in result.stage_events][-1] == "route"

    unknown = orchestrator.OrchestratorAdapter(
        orchestrator.FakePlanner(), orchestrator.FakeExecutor(),
        orchestrator.FakeReviewer("unknown"), orchestrator.FakeRouter(),
    )
    result = unknown.run_task(_ctx(), tmp_path)
    assert result.ok is False and result.stop_reason == "human"
    assert result.route_action == "ESCALATE_HUMAN"


def test_unknown_retry_is_rejected(tmp_path: Path) -> None:
    adapter = orchestrator.OrchestratorAdapter(
        orchestrator.FakePlanner(), orchestrator.FakeExecutor(),
        orchestrator.FakeReviewer("unknown"), orchestrator.FakeRouter("RETRY"),
    )
    result = adapter.run_task(_ctx(), tmp_path)
    assert result.ok is False and result.stop_reason == "contract_error"
    assert "UNKNOWN" in result.error


def test_reviewer_must_be_independent() -> None:
    same = type("Same", (), {
        "actor": "executor",
        "review": lambda self, ctx, artifact: orchestrator.Verdict("ok"),
    })()
    with pytest.raises(orchestrator.OrchestratorError):
        orchestrator.OrchestratorAdapter(
            orchestrator.FakePlanner(), orchestrator.FakeExecutor(),
            same, orchestrator.FakeRouter(),
        )


def test_probe() -> None:
    adapter = orchestrator.OrchestratorAdapter(
        orchestrator.FakePlanner(), orchestrator.FakeExecutor(),
        orchestrator.FakeReviewer("ok"), orchestrator.FakeRouter(),
    )
    assert adapter.probe()["ok"] is True
