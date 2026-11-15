from pathlib import Path

from v2.console import metrics, tasks


def test_overdue_tasks_count(tmp_path: Path) -> None:
    tasks.create_task(
        tmp_path,
        title="超时单",
        source="feishu",
        due_at="2020-01-01T00:00:00+00:00",
    )
    tasks.create_task(
        tmp_path,
        title="未来单",
        source="feishu",
        due_at="2099-01-01T00:00:00+00:00",
    )
    out = metrics.compute(tmp_path)
    assert out["overdue_tasks"] == 1
    assert out["total"] == 2
