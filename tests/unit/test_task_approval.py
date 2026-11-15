from pathlib import Path

from v2.console import tasks


def test_approve_task_sets_approved_flag(tmp_path: Path) -> None:
    task_id = tasks.create_task(
        tmp_path, title="高风险单", source="console", risk="high"
    )["task"]["id"]
    assert tasks.get_task(tmp_path, task_id)["approved"] is False

    approved = tasks.approve_task(tmp_path, task_id, actor="owner")
    assert approved["approved"] is True
    assert approved["status"] == "human"
