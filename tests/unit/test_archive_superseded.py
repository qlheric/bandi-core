from __future__ import annotations

import json
from pathlib import Path

from scripts.archive_superseded_tasks import archive_superseded
from v2.console import tasks as tasks_mod


def test_archive_superseded_moves_only_superseded(tmp_path: Path) -> None:
    keep = tasks_mod.create_task(tmp_path, title="保留", source="feishu")["task"]["id"]
    drop = tasks_mod.create_task(tmp_path, title="占位", source="m1")["task"]["id"]
    tasks_mod.append_event(tmp_path, drop, "superseded", actor="repair", note="飞书接管")

    result = archive_superseded(tmp_path, apply=True)
    assert result["archived_tasks"] == 1
    assert result["archived_events"] >= 2
    assert result["applied"] is True

    current = [
        json.loads(line)
        for line in (tmp_path / "console" / "tasks.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert all(event.get("task_id") != drop for event in current)
    assert any(event.get("task_id") == keep for event in current)

    archive = Path(result["archive_path"])
    archived = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()]
    assert archived and all(event.get("task_id") == drop for event in archived)
    assert Path(result["backup_path"]).exists()


def test_archive_noop_without_superseded(tmp_path: Path) -> None:
    tasks_mod.create_task(tmp_path, title="普通", source="feishu")
    result = archive_superseded(tmp_path, apply=False)
    assert result["applied"] is False
    assert result["archived_tasks"] == 0
