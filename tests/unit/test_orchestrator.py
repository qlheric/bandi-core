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


def test_real_role_bridge(monkeypatch, tmp_path: Path) -> None:
    from v2.console import agent_adapters
    from v2.console import orchestrator_roles

    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    calls = []
    class Result:
        ok = True
        error = ""
        text = "PASS"
        artifacts = [{"path": "README.md"}]
    def fake_run(agent_id, prompt, **kwargs):
        calls.append((agent_id, kwargs.get("readonly"), kwargs.get("model")))
        return Result()
    monkeypatch.setattr(agent_adapters, "run_agent", fake_run)
    ctx = _ctx()
    plan = orchestrator.Plan(("改 README",))
    ex = orchestrator_roles.AgentExecutor(agent_id="codex-cli", model="llmapi@gpt-6.1-sol")
    execution = ex.execute(ctx, plan, tmp_path)
    assert execution.artifacts == ("README.md",)
    ref = {"workspace": str(tmp_path), "files": [{"path": "README.md"}]}
    verdict = orchestrator_roles.MinimaxReviewer().review(ctx, ref)
    assert verdict.status == "ok"
    assert calls[0][0] == "codex-cli" and calls[0][1] is False
    assert calls[1][0] == "minimax-code" and calls[1][1] is True
