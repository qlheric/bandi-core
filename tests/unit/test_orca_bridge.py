"""Orca 桥的纯单元测试：命令安全、事件顺序、结果回写开关。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import orca as bridge  # noqa: E402


def _proc(stdout: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["orca"], returncode=code, stdout=stdout, stderr=""
    )


def _launch_payload(kind: str = "structured") -> dict[str, Any]:
    return {
        "result": {
            "worktree": {
                "id": "repo-1::C:/tmp/bandi-task_x-chat",
                "displayName": "bandi-task_x-chat",
                "path": "C:/tmp/bandi-task_x-chat",
                "branch": "refs/heads/bandi-task_x-chat",
            },
            "launch": {
                "outcome": {"kind": kind, "handle": "structured-handle"},
                "prompt": {"outcome": "journaled"},
                "operationId": "op-1",
            },
        }
    }


def _task(status: str = "todo", run_id: str = "") -> dict[str, Any]:
    return {
        "id": "task_x",
        "title": "只读报告",
        "prompt_preview": "读 README 并汇报",
        "task_type": "report",
        "acceptance": ["给出 3 条事实"],
        "status": status,
        "run_id": run_id,
    }


def test_build_prompt_contains_task_id_and_readonly_constraint() -> None:
    prompt = bridge.build_prompt(_task())
    assert "task_x" in prompt
    assert "只读" in prompt
    assert "给出 3 条事实" in prompt


def test_worktree_command_is_chat_and_never_bypass() -> None:
    cmd = bridge.build_worktree_command(
        orca="orca",
        repo_id="repo-1",
        name="bandi-task_x-chat",
        prompt="do it",
        agent="claude",
        activate=True,
    )
    assert cmd[:3] == ["orca", "worktree", "create"]
    assert "--surface" in cmd
    assert cmd[cmd.index("--surface") + 1] == "chat"
    assert "--activate" in cmd
    joined = " ".join(cmd)
    assert "dangerously-skip-permissions" not in joined
    assert "--surface terminal" not in joined


def test_parse_launch_accepts_chat() -> None:
    parsed = bridge.parse_worktree_launch(_launch_payload())
    assert parsed["worktree_id"].endswith("bandi-task_x-chat")
    assert parsed["launch_kind"] == "structured"
    assert parsed["handle"] == "structured-handle"


def test_parse_launch_rejects_terminal_bypass() -> None:
    with pytest.raises(bridge.BridgeError, match="拒绝 terminal"):
        bridge.parse_worktree_launch(_launch_payload("terminal"))


def test_resolve_repo_id_uses_existing_repo_without_registering() -> None:
    calls: list[list[str]] = []
    repo_path = str(REPO_ROOT)

    def runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _proc(json.dumps({"result": {"repos": [{"id": "repo-1", "path": repo_path}]}}))

    assert bridge.resolve_repo_id("orca", repo_path=repo_path, runner=runner) == "repo-1"
    assert len(calls) == 1
    assert "add" not in calls[0]


def test_resolve_repo_id_registers_when_missing() -> None:
    calls: list[list[str]] = []

    def runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "list" in cmd:
            return _proc(json.dumps({"result": {"repos": []}}))
        return _proc(json.dumps({"result": {"repo": {"id": "repo-new"}}}))

    assert bridge.resolve_repo_id("orca", repo_path=REPO_ROOT, runner=runner) == "repo-new"
    assert len(calls) == 2
    assert "add" in calls[1]


def test_start_task_writes_assigned_then_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, str, str]] = []

    def fake_append(task_id: str, event_type: str, **kwargs: Any) -> dict[str, Any]:
        events.append((task_id, event_type, kwargs.get("run_id", "")))
        return {"ok": True}

    monkeypatch.setattr(bridge, "get_task", lambda task_id, console_base: _task())
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [])
    monkeypatch.setattr(bridge, "append_event", fake_append)

    def runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        if "list" in cmd:
            return _proc(json.dumps({"result": {"repos": [{"id": "repo-1", "path": str(REPO_ROOT)}]}}))
        return _proc(json.dumps(_launch_payload()))

    result = bridge.start_task(
        "task_x",
        console_base="http://127.0.0.1:18086",
        orca="orca",
        repo_path=REPO_ROOT,
        token="test-token",
        runner=runner,
    )
    assert result["task_status"] == "doing"
    assert result["workspace"]["launch_kind"] == "structured"
    assert [item[1] for item in events] == ["assigned", "started"]
    assert all(item[2] == result["workspace"]["worktree_id"] for item in events)


def test_start_task_rolls_back_workspace_when_event_write_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_append(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("任务账写失败")

    monkeypatch.setattr(bridge, "get_task", lambda task_id, console_base: _task())
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [])
    monkeypatch.setattr(bridge, "append_event", fake_append)

    def runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "list" in cmd:
            return _proc(json.dumps({"result": {"repos": [{"id": "repo-1", "path": str(REPO_ROOT)}]}}))
        return _proc(json.dumps(_launch_payload()))

    with pytest.raises(RuntimeError):
        bridge.start_task(
            "task_x",
            console_base="http://127.0.0.1:18086",
            orca="orca",
            repo_path=REPO_ROOT,
            token="test-token",
            runner=runner,
        )
    assert any("rm" in cmd for cmd in calls), "事件写失败必须删除刚建的 worktree"


def test_start_task_blocks_high_risk_unapproved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = _task()
    task["risk"] = "high"
    task["approved"] = False
    monkeypatch.setattr(bridge, "get_task", lambda task_id, console_base: task)
    with pytest.raises(bridge.BridgeError, match="批准"):
        bridge.start_task(
            "task_x",
            console_base="http://127.0.0.1:18086",
            orca="orca",
            repo_path=REPO_ROOT,
            token="test-token",
            runner=lambda cmd: _proc(),
        )


def test_start_task_blocks_when_orca_active_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bridge, "get_task", lambda task_id, console_base: _task())
    monkeypatch.setattr(
        bridge,
        "list_tasks",
        lambda console_base: [
            {"agent": "orca:claude", "status": "doing"},
            {"agent": "orca:claude", "status": "doing"},
        ],
    )
    monkeypatch.setenv("BANDI_ORCA_MAX_ACTIVE", "2")
    with pytest.raises(bridge.BridgeError, match="并发已满"):
        bridge.start_task(
            "task_x",
            console_base="http://127.0.0.1:18086",
            orca="orca",
            repo_path=REPO_ROOT,
            token="test-token",
            runner=lambda cmd: _proc(),
        )


def test_start_task_refuses_terminal_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bridge, "get_task", lambda task_id, console_base: _task())
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [])

    def runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        if "list" in cmd:
            return _proc(json.dumps({"result": {"repos": [{"id": "repo-1", "path": str(REPO_ROOT)}]}}))
        return _proc(json.dumps(_launch_payload("terminal")))

    with pytest.raises(bridge.BridgeError, match="拒绝 terminal"):
        bridge.start_task(
            "task_x",
            console_base="http://127.0.0.1:18086",
            orca="orca",
            repo_path=REPO_ROOT,
            token="test-token",
            runner=runner,
        )


def test_sync_task_does_not_write_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bridge, "get_task", lambda task_id, console_base: _task("doing", "repo-1::wt")
    )
    monkeypatch.setattr(
        bridge,
        "_find_worktree",
        lambda orca, workspace_id, runner: {
            "status": "inactive",
            "agents": [{"state": "done", "lastAssistantMessage": "done"}],
        },
    )
    called: list[str] = []
    monkeypatch.setattr(bridge, "record_result", lambda *a, **k: called.append("record"))

    result = bridge.sync_task(
        "task_x",
        console_base="http://127.0.0.1:18086",
        orca="orca",
        runner=lambda cmd: _proc(),
    )
    assert result["done"] is True
    assert result["last_message"] == "done"
    assert called == []


def test_cancel_task_removes_workspace_and_returns_human(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bridge, "get_task", lambda task_id, console_base: _task("doing", "repo-1::wt")
    )
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(
        bridge,
        "append_event",
        lambda task_id, event_type, **kwargs: events.append(
            {"task_id": task_id, "type": event_type, **kwargs}
        ),
    )
    result = bridge.cancel_task(
        "task_x",
        console_base="http://127.0.0.1:18086",
        orca="orca",
        token="test-token",
        runner=lambda cmd: _proc('{"ok": true}'),
    )
    assert result["cancelled"] is True
    assert events[0]["type"] == "needs_human"
    assert events[0]["run_id"] == "repo-1::wt"


def _old_task(now: float, *, minutes: float = 30) -> dict[str, Any]:
    from datetime import datetime, timezone, timedelta

    task = _task("doing", "repo-1::wt")
    task["agent"] = "orca:claude"
    task["created_at"] = (datetime.fromtimestamp(now, timezone.utc) - timedelta(minutes=minutes)).isoformat()
    return task


def test_active_tasks_only_returns_orca_inflight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = _task("doing", "repo-1::wt")
    running["agent"] = "orca:claude"
    done = _task("done", "")
    other = _task("doing", "")
    other["agent"] = "worker:default"
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [running, done, other])
    monkeypatch.setattr(
        bridge,
        "sync_task",
        lambda task_id, console_base, orca, runner: {
            "task_id": task_id,
            "workspace_id": "repo-1::wt",
            "orca_status": "in-progress",
            "agent_state": "working",
            "done": False,
            "last_message": "",
        },
    )
    payload = bridge.active_tasks(
        console_base="http://127.0.0.1:18086",
        orca="orca",
        runner=lambda cmd: _proc(),
    )
    assert payload["count"] == 1
    assert payload["items"][0]["agent"] == "orca:claude"
    assert payload["items"][0]["agent_state"] == "working"


def test_watch_once_marks_timeout_as_needs_human(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1_800_000_000.0
    task = _old_task(now, minutes=30)
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [task])
    monkeypatch.setattr(
        bridge,
        "sync_task",
        lambda task_id, console_base, orca, runner: {
            "task_id": task_id,
            "workspace_id": "repo-1::wt",
            "agent_state": "working",
            "done": False,
            "last_message": "",
        },
    )
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(
        bridge, "append_event",
        lambda task_id, event_type, **kwargs: events.append({"type": event_type, **kwargs}),
    )
    result = bridge.watch_once(
        console_base="http://127.0.0.1:18086",
        orca="orca",
        token="test-token",
        runner=lambda cmd: _proc(),
        now=now,
        timeout_min=10,
        start_grace_min=5,
    )
    assert result["count"] == 1
    assert events[0]["type"] == "needs_human"
    assert "超过" in events[0]["message"]


def test_watch_once_marks_lost_workspace_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1_800_000_000.0
    task = _old_task(now, minutes=10)
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [task])

    def lost(task_id, **kwargs):
        raise bridge.BridgeError("Orca 找不到 workspace：repo-1::wt")

    monkeypatch.setattr(bridge, "sync_task", lost)
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(
        bridge, "append_event",
        lambda task_id, event_type, **kwargs: events.append({"type": event_type, **kwargs}),
    )
    result = bridge.watch_once(
        console_base="http://127.0.0.1:18086",
        orca="orca",
        token="test-token",
        runner=lambda cmd: _proc(),
        now=now,
        timeout_min=10,
        start_grace_min=5,
    )
    assert result["count"] == 1
    assert events[0]["type"] == "failed"


def test_watch_once_survives_non_bridge_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = _task("doing", "repo-1::wt")
    task["agent"] = "orca:claude"
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [task])

    def boom(task_id, **kwargs):
        raise OSError("orca cli disappeared")

    monkeypatch.setattr(bridge, "sync_task", boom)
    result = bridge.watch_once(
        console_base="http://127.0.0.1:18086",
        orca="orca",
        token="test-token",
        runner=lambda cmd: _proc(),
    )
    assert result["count"] == 1
    assert result["changed"][0]["ok"] is False
    assert "OSError" in result["changed"][0]["error"]


def test_watch_once_marks_done_as_review_not_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = _task("doing", "repo-1::wt")
    task["agent"] = "orca:claude"
    monkeypatch.setattr(bridge, "list_tasks", lambda console_base: [task])
    monkeypatch.setattr(
        bridge,
        "sync_task",
        lambda task_id, console_base, orca, runner: {
            "task_id": task_id,
            "workspace_id": "repo-1::wt",
            "agent_state": "done",
            "done": True,
            "last_message": "finished",
        },
    )
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(
        bridge,
        "append_event",
        lambda task_id, event_type, **kwargs: events.append(
            {"task_id": task_id, "type": event_type, **kwargs}
        ),
    )
    result = bridge.watch_once(
        console_base="http://127.0.0.1:18086",
        orca="orca",
        token="test-token",
        runner=lambda cmd: _proc(),
    )
    assert result["count"] == 1
    assert events[0]["type"] == "submitted"
    assert events[0]["idempotency_key"] == "orca-watch:task_x:repo-1::wt"


def test_sync_task_writes_result_only_when_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bridge, "get_task", lambda task_id, console_base: _task("doing", "repo-1::wt")
    )
    monkeypatch.setattr(
        bridge,
        "_find_worktree",
        lambda orca, workspace_id, runner: {
            "status": "inactive",
            "path": "C:/tmp/wt",
            "agents": [
                {"state": "done", "lastAssistantMessage": "report", "agentType": "claude"}
            ],
        },
    )
    monkeypatch.setattr(
        bridge,
        "check_workspace_evidence",
        lambda **kwargs: {"clean": True, "changed_files": 0, "task_type": "report"},
    )
    seen: list[dict[str, Any]] = []

    def fake_record(task_id: str, **kwargs: Any) -> dict[str, Any]:
        seen.append({"task_id": task_id, **kwargs})
        return {"task": {"status": "done"}}

    monkeypatch.setattr(bridge, "record_result", fake_record)
    result = bridge.sync_task(
        "task_x",
        console_base="http://127.0.0.1:18086",
        orca="orca",
        write_result=True,
        verdict="PASS",
        summary="ok",
        tests_detail="node --test: 3 passed",
        token="test-token",
        runner=lambda cmd: _proc(),
    )
    assert result["bandi_result"] == "done"
    assert result["evidence"]["clean"] is True
    assert seen[0]["verdict"] == "PASS"
    assert seen[0]["summary"] == "ok"


def test_sync_task_requires_evidence_for_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bridge, "get_task", lambda task_id, console_base: _task("doing", "repo-1::wt")
    )
    monkeypatch.setattr(
        bridge,
        "_find_worktree",
        lambda orca, workspace_id, runner: {
            "status": "inactive",
            "path": "C:/tmp/wt",
            "agents": [{"state": "done", "lastAssistantMessage": "done"}],
        },
    )
    with pytest.raises(bridge.BridgeError, match="tests-detail"):
        bridge.sync_task(
            "task_x",
            console_base="http://127.0.0.1:18086",
            orca="orca",
            write_result=True,
            verdict="PASS",
            token="test-token",
            runner=lambda cmd: _proc(),
        )


def test_workspace_evidence_matches_task_type() -> None:
    def status(output: str):
        return lambda cmd: _proc(output)

    clean = bridge.check_workspace_evidence(
        workspace_path=REPO_ROOT,
        task_type="report",
        runner=status(""),
    )
    assert clean["clean"] is True
    with pytest.raises(bridge.BridgeError, match="report/test"):
        bridge.check_workspace_evidence(
            workspace_path=REPO_ROOT,
            task_type="report",
            runner=status(" M file.py\n"),
        )
    with pytest.raises(bridge.BridgeError, match="没有任何文件改动"):
        bridge.check_workspace_evidence(
            workspace_path=REPO_ROOT,
            task_type="implement",
            runner=status(""),
        )
    dirty = bridge.check_workspace_evidence(
        workspace_path=REPO_ROOT,
        task_type="implement",
        runner=status(" M file.py\n"),
    )
    assert dirty["changed_files"] == 1

