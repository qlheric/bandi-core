"""班底双产线：原链路（native/M1/DSH）与 Orca 执行层。

规则：
- lane 由任务 `agent` 前缀决定：`orca:*` ⇒ orca，其余 ⇒ native；
- 建单时选 lane，重试沿原 lane；**不做自动跨线切换**（避免副作用重复）；
- 这是展示/路由口径，不复制 M1 的 run 状态机。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

LANE_NATIVE = "native"
LANE_ORCA = "orca"

LANE_LABELS = {
    LANE_NATIVE: "原链路",
    LANE_ORCA: "Orca",
}


def lane_of(task: Mapping[str, Any]) -> str:
    agent = str(task.get("agent") or "").strip().lower()
    return LANE_ORCA if agent.startswith("orca:") else LANE_NATIVE


def lane_label(task: Mapping[str, Any]) -> str:
    return LANE_LABELS[lane_of(task)]


def summarize(
    tasks: Iterable[Mapping[str, Any]],
    jobs: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """只读产线摘要；不启动任何执行器，不改变任务。"""
    task_rows = list(tasks)
    job_rows = list(jobs)
    native_tasks = [task for task in task_rows if lane_of(task) == LANE_NATIVE]
    orca_tasks = [task for task in task_rows if lane_of(task) == LANE_ORCA]
    active_jobs = [
        job for job in job_rows
        if str(job.get("status") or "") in {"queued", "running"}
    ]
    return {
        "policy": "task-level; no automatic cross-lane fallback",
        "lanes": [
            {
                "id": LANE_NATIVE,
                "label": LANE_LABELS[LANE_NATIVE],
                "tasks": len(native_tasks),
                "active_tasks": sum(
                    1 for task in native_tasks
                    if str(task.get("status") or "") in {"doing", "review"}
                ),
                "active_jobs": len(active_jobs),
            },
            {
                "id": LANE_ORCA,
                "label": LANE_LABELS[LANE_ORCA],
                "tasks": len(orca_tasks),
                "active_tasks": sum(
                    1 for task in orca_tasks
                    if str(task.get("status") or "") in {"doing", "review"}
                ),
                "active_jobs": 0,
            },
        ],
    }
