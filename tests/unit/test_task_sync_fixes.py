from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from v2.console import tasks as tasks_mod
from v2.touch.gateway import Gateway


def _make(data_dir: Path, title: str, source: str, run_id: str) -> str:
    result = tasks_mod.create_task(
        data_dir, title=title, source=source, run_id=run_id,
        idempotency_key=f"test:{title}",
    )
    return result["task"]["id"]


def test_find_task_by_run_prefers_feishu_over_m1(tmp_path: Path) -> None:
    _make(tmp_path, "m1 占位", "m1", "run_same")
    feishu_id = _make(tmp_path, "飞书任务", "feishu", "run_same")
    found = tasks_mod.find_task_by_run(tmp_path, "run_same")
    assert found is not None
    assert found["id"] == feishu_id
    assert found["source"] == "feishu"


def test_terminal_rejected_is_not_overwritten_by_late_failure(tmp_path: Path) -> None:
    task_id = _make(tmp_path, "失败单", "feishu", "run_fail")
    tasks_mod.append_event(tmp_path, task_id, "rejected", actor="老板", note="人工打回")
    tasks_mod.append_event(tmp_path, task_id, "failed", note="迟到的 M1 失败同步")
    task = tasks_mod.get_task(tmp_path, task_id)
    assert task is not None
    assert task["status"] == "rejected"


def test_result_survives_later_empty_events(tmp_path: Path) -> None:
    task_id = _make(tmp_path, "结果单", "feishu", "run_result")
    tasks_mod.append_event(tmp_path, task_id, "result", result={"summary": "完整结果"})
    tasks_mod.append_event(tmp_path, task_id, "signed", actor="老板")
    task = tasks_mod.get_task(tmp_path, task_id)
    assert task is not None
    assert task["status"] == "done"
    assert task["result"]["summary"] == "完整结果"


def test_find_report_path_from_m1_text(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    reports = tmp_path / "docs" / "reports"
    reports.mkdir(parents=True)
    report = reports / "bandi-full.md"
    report.write_text("# 报告\n", encoding="utf-8")
    gateway = object.__new__(Gateway)
    gateway._config = SimpleNamespace(data_dir=tmp_path / "var")
    rel, path = gateway._find_report_path("已归档到 `docs/reports/bandi-full.md`")
    assert rel == "docs/reports/bandi-full.md"
    assert path is not None and path.is_file()


def test_superseded_closes_done_placeholder(tmp_path: Path) -> None:
    task_id = _make(tmp_path, "占位单", "m1", "run_dup")
    tasks_mod.append_event(tmp_path, task_id, "completed")
    tasks_mod.append_event(
        tmp_path, task_id, "superseded", actor="repair", note="飞书任务接管"
    )
    task = tasks_mod.get_task(tmp_path, task_id)
    assert task is not None
    assert task["status"] == "superseded"
