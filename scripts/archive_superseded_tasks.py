"""把已 superseded 的历史任务物理归档：移出当前 tasks.jsonl，事件写归档文件。

不删除审计账；先备份当前任务账，再原子替换。坏行直接中止，不丢数据。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

TASKS_REL = Path("console") / "tasks.jsonl"
ARCHIVE_REL = Path("console") / "archive"


def _read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    events: list[dict] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"tasks.jsonl 第 {number} 行不是合法 JSON：{exc}") from exc
        if not isinstance(item, dict):
            raise ValueError(f"tasks.jsonl 第 {number} 行不是对象")
        events.append(item)
    return events


def archive_superseded(data_dir: Path, *, apply: bool = False) -> dict:
    """返回 {archived_tasks, archived_events, archive_path, backup_path, applied}。"""
    data_dir = Path(data_dir)
    tasks_path = data_dir / TASKS_REL
    events = _read_events(tasks_path)
    superseded_ids = {
        str(event.get("task_id") or "")
        for event in events
        if event.get("type") == "superseded"
    }
    superseded_ids.discard("")
    if not superseded_ids:
        return {"archived_tasks": 0, "archived_events": 0, "applied": False}

    archived = [event for event in events if str(event.get("task_id") or "") in superseded_ids]
    kept = [event for event in events if str(event.get("task_id") or "") not in superseded_ids]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    archive_path = data_dir / ARCHIVE_REL / f"tasks-superseded-{stamp}.jsonl"
    backup_path = tasks_path.with_name(f"tasks.jsonl.{stamp}.bak")
    result = {
        "archived_tasks": len(superseded_ids),
        "archived_events": len(archived),
        "archive_path": str(archive_path),
        "backup_path": str(backup_path),
        "applied": False,
    }
    if not apply:
        return result

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_path.write_text(
        "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in archived),
        encoding="utf-8",
    )
    shutil.copy2(tasks_path, backup_path)
    fd, tmp_name = tempfile.mkstemp(
        prefix="tasks.jsonl.", suffix=".tmp", dir=str(tasks_path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            for event in kept:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, tasks_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    result["applied"] = True
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default=str(Path(__file__).resolve().parents[1] / "var"))
    parser.add_argument("--apply", action="store_true", help="不传只预览")
    args = parser.parse_args()
    result = archive_superseded(Path(args.data_dir), apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
