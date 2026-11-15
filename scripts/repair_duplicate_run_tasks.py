"""清理历史同 run 的 M1 占位任务：只标记 superseded，不删审计账。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import tasks as tasks_mod  # noqa: E402


def main() -> int:
    data_dir = REPO_ROOT / "var"
    items, errors = tasks_mod.list_tasks(data_dir, limit=500)
    by_run: dict[str, list[dict]] = {}
    for task in items:
        run_id = str(task.get("run_id") or "")
        if run_id:
            by_run.setdefault(run_id, []).append(task)

    changed = 0
    for run_id, group in by_run.items():
        feishu = [t for t in group if t.get("source") == "feishu"]
        m1 = [
            t for t in group
            if t.get("source") == "m1" and t.get("status") != "superseded"
        ]
        if not feishu or not m1:
            continue
        target = feishu[0]
        for task in m1:
            try:
                tasks_mod.append_event(
                    data_dir, task["id"], "superseded",
                    actor="repair",
                    note=f"同 run 已由飞书任务 {target['id']} 接管，历史占位单关闭",
                )
                changed += 1
                print(f"superseded {task['id']} -> {target['id']}")
            except Exception as exc:  # noqa: BLE001
                print(f"skip {task['id']}: {type(exc).__name__}: {exc}")
    print(f"changed={changed} errors={errors}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
