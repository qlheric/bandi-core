"""统一任务账（Task/Event）测试。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from v2.console import tasks  # noqa: E402


def test_create_and_fold_status(tmp_path: Path) -> None:
    made = tasks.create_task(
        tmp_path,
        title="给飞书做一张周报",
        source="feishu",
        prompt_preview="把本周数据做成周报",
        required_capabilities=["code.edit"],
        now="2026-11-14T01:00:00+0800",
    )
    task_id = made["task"]["id"]
    assert made["created"] is True
    assert made["task"]["status"] == "todo"

    started = tasks.append_event(tmp_path, task_id, "started", agent="claude-code", now="2026-11-14T01:01:00+0800")
    assert started["status"] == "doing"
    human = tasks.append_event(tmp_path, task_id, "needs_human", note="要确认口径")
    assert human["status"] == "human"
    done = tasks.append_event(tmp_path, task_id, "completed")
    assert done["status"] == "done"
    assert len(done["events"]) == 4


def test_idempotency_and_unknown(tmp_path: Path) -> None:
    first = tasks.create_task(tmp_path, title="幂等任务", idempotency_key="k1")
    second = tasks.create_task(tmp_path, title="另一标题", idempotency_key="k1")
    assert second["created"] is False
    assert second["task"]["id"] == first["task"]["id"]

    with pytest.raises(tasks.TaskNotFound):
        tasks.append_event(tmp_path, "nope", "started")
    with pytest.raises(tasks.TaskError):
        tasks.create_task(tmp_path, title="  ")
    with pytest.raises(tasks.TaskError):
        tasks.append_event(tmp_path, first["task"]["id"], "created")
