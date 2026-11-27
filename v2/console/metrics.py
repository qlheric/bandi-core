"""任务/协作指标（T7）——从任务账 + 审计流水算，可复算、不拍脑袋。

指标口径：
- `acceptance_rate` = done / terminal（终态）
- `first_pass_rate` = done 且没有 fix 子任务 / done
- `rework_rate` = fix 任务数 / 全部任务
- `dead_letter_rate` = dead_letter / terminal
- `human_rate` = 出现过 needs_human 的任务 / 全部任务
- `unverified_done` = done 但没有 verified_by 的任务（四权缺口）
- `four_way_conflicts` = 审计流水里被四权规则拒绝的 task.event 次数

只读；坏行/坏文件进 errors，不 500。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from v2.console import tasks as tasks_mod
from v2.touch import retry_log


def _rate(value: int, total: int) -> float:
    return round(value / total, 4) if total else 0.0


def _read_audit(data_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    path = Path(data_dir) / "console" / "audit.jsonl"
    if not path.exists():
        return [], []
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return [], [f"读审计流水失败：{exc}"]
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"audit 第 {number} 行坏 JSON：{exc.msg}")
            continue
        if isinstance(item, dict):
            items.append(item)
        else:
            errors.append(f"audit 第 {number} 行不是对象")
    return items, errors


STALL_AFTER_SECONDS = 2 * 60 * 60
_STALL_STATUSES = frozenset({"todo", "doing", "human", "review", "waiting_dependency", "auth_required"})


def _stalled(items: list[dict[str, Any]], now: datetime) -> list[str]:
    """超过 2 小时没有任何状态更新的非终态任务。"""
    stalled: list[str] = []
    for task in items:
        if str(task.get("status") or "") not in _STALL_STATUSES:
            continue
        raw = str(task.get("updated_at") or "").strip()
        if not raw:
            continue
        try:
            updated = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        if (now - updated).total_seconds() > STALL_AFTER_SECONDS:
            stalled.append(str(task.get("id") or ""))
    return stalled


def _overdue(items: list[dict[str, Any]]) -> int:
    now = datetime.now(timezone.utc)
    terminal = {"done", "rejected", "dead_letter", "superseded"}
    count = 0
    for task in items:
        if str(task.get("status") or "") in terminal:
            continue
        raw = str(task.get("due_at") or "").strip()
        if not raw:
            continue
        try:
            due = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        if due < now:
            count += 1
    return count


def compute(data_dir: Path) -> dict[str, Any]:
    """计算任务指标（只读）。"""
    errors: list[str] = []
    try:
        items, task_errors = tasks_mod.list_tasks(Path(data_dir), limit=500)
        errors.extend(task_errors)
        items = [task for task in items if str(task.get("status") or "") != "superseded"]
    except Exception as exc:  # noqa: BLE001
        return {"errors": [f"读任务账失败：{type(exc).__name__}: {exc}"], "total": 0}

    total = len(items)
    by_status: dict[str, int] = {}
    fix_ids = {task["id"] for task in items if task.get("task_type") == "fix"}
    fix_parents = {str(task.get("parent_id") or "") for task in items if task.get("task_type") == "fix"}
    done = [task for task in items if task.get("status") == "done"]
    terminal = [task for task in items if task.get("status") in ("done", "blocked", "dead_letter", "rejected")]
    human = [task for task in items if any(e.get("type") == "needs_human" for e in task.get("events") or [])]
    unverified = [task for task in done if not task.get("verified_by")]
    first_pass = [task for task in done if task["id"] not in fix_parents]
    for task in items:
        status = str(task.get("status") or "unknown")
        by_status[status] = by_status.get(status, 0) + 1

    stalled_ids = _stalled(items, datetime.now(timezone.utc))
    audit, audit_errors = _read_audit(Path(data_dir))
    errors.extend(audit_errors)
    conflicts = 0
    for entry in audit:
        if entry.get("action") != "task.event" or entry.get("result") != "error":
            continue
        if "四权分离" in str(entry.get("error") or ""):
            conflicts += 1

    return {
        "total": total,
        "by_status": by_status,
        "fix_tasks": len(fix_ids),
        "acceptance_rate": _rate(len(done), len(terminal)),
        "first_pass_rate": _rate(len(first_pass), len(done)),
        "rework_rate": _rate(len(fix_ids), total),
        "dead_letter_rate": _rate(by_status.get("dead_letter", 0), len(terminal)),
        "human_rate": _rate(len(human), total),
        "unverified_done": len(unverified),
        "four_way_conflicts": conflicts,
        "overdue_tasks": _overdue(items),
        "stalled_tasks": len(stalled_ids),
        "stalled_task_ids": stalled_ids[:20],
        **{k: v for k, v in retry_log.summarize(Path(data_dir)).items() if k != "errors"},
        "errors": errors + list(retry_log.summarize(Path(data_dir)).get("errors") or []),
    }


__all__ = ["compute"]
