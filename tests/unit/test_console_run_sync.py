"""M1 run → Task 拉取同步测试。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import run_sync, tasks  # noqa: E402


def test_active_run_creates_task_and_terminal_updates(tmp_path: Path) -> None:
    out = run_sync.sync_runs(tmp_path, [{"run_id": "r1", "status": "running"}])
    assert out["created"] == 1
    task = next(t for t in tasks.list_tasks(tmp_path)[0] if t["run_id"] == "r1")
    assert task["source"] == "m1" and task["status"] == "doing"

    out2 = run_sync.sync_runs(tmp_path, [{"run_id": "r1", "status": "succeeded"}])
    assert out2["created"] == 0
    task2 = next(t for t in tasks.list_tasks(tmp_path)[0] if t["run_id"] == "r1")
    assert task2["status"] == "done"
    # 再拉一次不新增任务、不新增事件（幂等）
    before = len(task2["events"])
    run_sync.sync_runs(tmp_path, [{"run_id": "r1", "status": "succeeded"}])
    task3 = next(t for t in tasks.list_tasks(tmp_path)[0] if t["run_id"] == "r1")
    assert len(task3["events"]) == before


def test_terminal_history_without_task_is_not_created(tmp_path: Path) -> None:
    out = run_sync.sync_runs(tmp_path, [{"run_id": "old", "status": "failed"}])
    assert out["created"] == 0
    assert tasks.list_tasks(tmp_path)[0] == []


def test_existing_task_is_updated_not_duplicated(tmp_path: Path) -> None:
    made = tasks.create_task(tmp_path, title="飞书任务", source="feishu", run_id="r9")
    task_id = made["task"]["id"]
    run_sync.sync_runs(tmp_path, [{"run_id": "r9", "status": "waiting_approval"}])
    items = tasks.list_tasks(tmp_path)[0]
    assert len(items) == 1 and items[0]["id"] == task_id
    assert items[0]["status"] == "human"


def test_degraded_and_unknown_are_notes_not_failed(tmp_path: Path) -> None:
    made = tasks.create_task(tmp_path, title="非终态 run", source="m1", run_id="r-nd")
    tid = made["task"]["id"]
    tasks.append_event(tmp_path, tid, "started")
    for status in ("degraded", "outcome_unknown"):
        out = run_sync.sync_runs(tmp_path, [{"run_id": "r-nd", "status": status}])
        assert out["updated"] == 1
        task = tasks.get_task(tmp_path, tid)
        assert task["status"] == "doing"
        assert task["events"][-1]["type"] == "note"
        assert task["events"][-1]["note"].startswith("M1 " + status)


def test_unknown_run_escalates_after_reconciliation_timeout(tmp_path: Path) -> None:
    made = tasks.create_task(
        tmp_path,
        title="等待对账",
        source="m1",
        run_id="r-unknown",
        now="2026-01-01T00:00:00+00:00",
    )
    tid = made["task"]["id"]
    run_sync.sync_runs(tmp_path, [{"run_id": "r-unknown", "status": "outcome_unknown"}])
    task = tasks.get_task(tmp_path, tid)
    assert task["status"] == "human"
    assert [event["type"] for event in task["events"]][-2:] == ["note", "needs_human"]


def test_ignored_run_is_not_recreated(tmp_path: Path) -> None:
    from v2.console import run_sync, tasks
    (tmp_path / "console").mkdir(parents=True)
    (tmp_path / "console" / "ignored-runs.txt").write_text("run_old\n", encoding="utf-8")
    out = run_sync.sync_runs(tmp_path, [{"run_id": "run_old", "status": "created", "title": "old"}])
    assert out["created"] == 0
    assert tasks.list_tasks(tmp_path)[0] == []
