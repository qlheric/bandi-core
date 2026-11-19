"""M1 run → 统一任务账的拉取同步（**best-effort**，幂等）。

## 为什么

飞书/控制台派活已经有 Task；但 M1 里的 run 也可能来自其它入口，
状态会在 M1 侧变化。看板每轮拉 run 列表时顺手同步：

* 已有 `run_id` 的 Task ⇒ 按 run 状态回写 `assigned/started/needs_human/completed/failed`；
* **活动中的 run**（created/running/waiting_approval/paused）且没有 Task ⇒ 建一条
  `source="m1"` 的 Task（标题只写短 run id，不编业务标题）；
* 终态的历史 run 若无 Task ⇒ **不追建**（避免把历史噪音灌进任务账）；
* 同 run 同状态用幂等键 ⇒ 轮询多次也只记一次；异常进 errors，不抛。

## 边界

这是“拉取同步”，不是 M1 状态机替代品；M1 仍是 run 状态的唯一真相。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

from v2.console import tasks as tasks_mod

_RUN_EVENT = {
    "created": "assigned",
    "running": "started",
    "waiting_approval": "needs_human",
    "paused": "needs_human",
    "succeeded": "completed",
    "failed": "failed",
    "cancelled": "failed",
}

#: 非终态：只留痕，不改任务状态（R4：还没结论，不许判成功也不许判失败）。
_RUN_NOTE = {
    "degraded": "M1 degraded：还没结论，等待对账",
    "outcome_unknown": "M1 outcome_unknown：等待对账，不许自动重试",
}

_ACTIVE = frozenset({"created", "running", "waiting_approval", "paused"})
_IGNORED = "ignored-runs.txt"
#: 非终态（degraded/outcome_unknown）等对账超过这个时长 ⇒ 转人工。
DEFAULT_UNKNOWN_TIMEOUT_MIN = 30.0


def ignored_runs(data_dir: Path) -> set[str]:
    """已人工清理/封存的 run id，不再回填任务账。"""
    path = Path(data_dir) / "console" / _IGNORED
    try:
        return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}
    except OSError:
        return set()


def _short(run_id: str) -> str:
    return run_id if len(run_id) <= 24 else run_id[:24] + "…"


def _age_minutes(task: Mapping[str, Any]) -> float:
    """任务创建至今的分钟数；没有/坏时间戳 ⇒ 0（不误报超时）。"""
    from datetime import datetime, timezone

    raw = str(task.get("created_at") or "").strip()
    if not raw:
        return 0.0
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - moment.astimezone(timezone.utc)).total_seconds() / 60.0)


def _unknown_timeout_minutes() -> float:
    import os

    try:
        value = float(os.environ.get("BANDI_RUN_UNKNOWN_TIMEOUT_MIN", str(DEFAULT_UNKNOWN_TIMEOUT_MIN)))
    except (TypeError, ValueError):
        return DEFAULT_UNKNOWN_TIMEOUT_MIN
    return value if value > 0 else 0.0


def sync_runs(
    data_dir: Path,
    runs: Iterable[Mapping[str, Any]],
    *,
    create_missing: bool = True,
) -> dict[str, Any]:
    """把 M1 run 状态同步进任务账；返回 `{created, updated, errors}`。"""
    created = 0
    updated = 0
    errors: list[str] = []
    try:
        existing, read_errors = tasks_mod.list_tasks(data_dir, limit=500)
        errors.extend(read_errors)
    except Exception as exc:  # noqa: BLE001 - 任务账坏了不阻塞看板
        return {"created": 0, "updated": 0, "errors": [f"读任务账失败：{type(exc).__name__}: {exc}"]}
    ignored = ignored_runs(data_dir)
    by_run = {
        str(task.get("run_id") or ""): task
        for task in existing
        if str(task.get("run_id") or "")
    }

    for run in runs:
        if not isinstance(run, Mapping):
            continue
        run_id = str(run.get("run_id") or "").strip()
        status = str(run.get("status") or "").strip()
        event_type = _RUN_EVENT.get(status)
        note_text = _RUN_NOTE.get(status)
        if not run_id or (event_type is None and note_text is None) or run_id in ignored:
            continue
        task = by_run.get(run_id)
        try:
            if task is None:
                if not (create_missing and status in _ACTIVE):
                    continue
                made = tasks_mod.create_task(
                    data_dir,
                    title=str(run.get("title") or ("run " + _short(run_id))),
                    source="m1",
                    run_id=run_id,
                    idempotency_key="run:" + run_id,
                )
                task = made["task"]
                by_run[run_id] = task
                created += 1
            if event_type is None:
                # 非终态：不覆盖状态，只留一条 note 供对账/告警。
                tasks_mod.append_event(
                    data_dir,
                    str(task["id"]),
                    "note",
                    run_id=run_id,
                    note=str(note_text),
                    idempotency_key="run:" + run_id + ":" + status,
                )
                timeout = _unknown_timeout_minutes()
                age = _age_minutes(task)
                if timeout and age >= timeout and str(task.get("status") or "") not in ("done", "verified", "blocked", "human"):
                    tasks_mod.append_event(
                        data_dir,
                        str(task["id"]),
                        "needs_human",
                        run_id=run_id,
                        note=f"{note_text}；已等待 {age:.0f} 分钟（阈值 {timeout:.0f}）",
                        idempotency_key="run:" + run_id + ":" + status + ":timeout",
                    )
                updated += 1
                continue
            tasks_mod.append_event(
                data_dir,
                str(task["id"]),
                event_type,
                run_id=run_id,
                note="M1 " + status,
                idempotency_key="run:" + run_id + ":" + status,
            )
            updated += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败进 errors
            errors.append(f"同步 run {run_id} 失败：{type(exc).__name__}: {exc}")

    return {"created": created, "updated": updated, "errors": errors}


__all__ = ["sync_runs"]
