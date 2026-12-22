"""Task ↔ AC ↔ Commit SHA ↔ Evidence 追溯链（v0.2）。

把班底任务账（``v2/console/tasks.py``）与 FDE 交付对象（``v2/fde/``）连接起来：
- 只读查询某 Engagement 关联的任务摘要（含 status / ac_ids / artifact_hash / verdict / verified_by）；
- 按 AC 汇总关联任务与未转证据的已完成任务；
- ``promote_task_to_evidence``：将 ``done`` 或 ``verified`` 的已绑定任务显式转为
  ``visibility="internal"`` 的 Evidence（绝不自动公开给客户、绝不自动发布）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from v2.console import tasks as tasks_mod

from . import writer
from .models import Evidence

PROMOTABLE_TASK_STATUSES: frozenset[str] = frozenset({"done", "verified"})


def engagement_tasks(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """只读返回绑定到该 Engagement 的任务摘要列表（无任务账时返回 []）。"""
    eid = str(engagement_id or "").strip()
    if not eid:
        return []
    try:
        rows, _errors = tasks_mod.list_tasks(Path(data_dir), limit=500)
    except (OSError, ValueError):
        return []
    out: list[dict[str, Any]] = []
    for task in rows or []:
        if not isinstance(task, dict):
            continue
        if str(task.get("engagement_id") or "").strip() != eid:
            continue
        result = task.get("result") if isinstance(task.get("result"), dict) else {}
        out.append(
            {
                "task_id": str(task.get("id") or task.get("task_id") or ""),
                "title": str(task.get("title") or ""),
                "status": str(task.get("status") or ""),
                "task_type": str(task.get("task_type") or ""),
                "agent": str(task.get("agent") or ""),
                "ac_ids": [str(a) for a in (task.get("ac_ids") or []) if str(a).strip()],
                "artifact_hash": str(task.get("artifact_hash") or ""),
                "verdict": str(result.get("verdict") or ""),
                "verified_by": str(task.get("verified_by") or ""),
                "signed_by": str(task.get("signed_by") or ""),
                "updated_at": str(task.get("updated_at") or ""),
            }
        )
    return out


def build_ac_trace(
    acceptance: Sequence[dict[str, Any]],
    evidence: Sequence[dict[str, Any]],
    linked_tasks: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按 AC 汇总 Evidence 与关联 Task 追溯状态（纯函数）。"""
    promoted_task_refs: set[str] = set()
    for ev in evidence:
        if ev.get("invalidated_by"):
            continue
        ref = str(ev.get("ref") or "")
        if ref.startswith("task:"):
            promoted_task_refs.add(ref.split(":", 1)[1].split("#", 1)[0])

    trace: list[dict[str, Any]] = []
    for ac in acceptance:
        ac_id = str(ac.get("ac_id") or "")
        if not ac_id:
            continue
        tasks_for_ac = [t for t in linked_tasks if ac_id in (t.get("ac_ids") or [])]
        done_ids = [
            t["task_id"] for t in tasks_for_ac if t.get("status") in PROMOTABLE_TASK_STATUSES
        ]
        unpromoted = [tid for tid in done_ids if tid not in promoted_task_refs]
        trace.append(
            {
                "ac_id": ac_id,
                "covered": bool(ac.get("covered")),
                "evidence_ids": list(ac.get("evidence_ids") or []),
                "task_ids": [t["task_id"] for t in tasks_for_ac],
                "completed_task_ids": done_ids,
                "unpromoted_task_ids": unpromoted,
            }
        )
    return trace


def promote_task_to_evidence(
    data_dir: Path,
    engagement_id: str,
    task_id: str,
    *,
    ac_ids: Sequence[str] | None = None,
    kind: str = "task_delivery",
    evidence_id: str = "",
) -> Evidence:
    """将已完成/已验证的班底任务转为内部 Evidence（visibility=internal，不自动发布）。"""
    eid = writer._check_safe_id(engagement_id, "engagement_id")
    tid = writer._check_safe_id(task_id, "task_id")
    try:
        task = tasks_mod.get_task(Path(data_dir), tid)
    except tasks_mod.TaskNotFound as exc:
        raise writer.FdeWriteError("not_found", f"任务不存在：{tid}") from exc
    if str(task.get("engagement_id") or "").strip() != eid:
        raise writer.FdeWriteError("invalid", f"任务 {tid} 未绑定到 Engagement {eid}")
    status = str(task.get("status") or "")
    if status not in PROMOTABLE_TASK_STATUSES:
        raise writer.FdeWriteError(
            "invalid_state",
            f"仅 done/verified 任务可转证据，当前状态={status}",
        )
    resolved_acs = (
        list(ac_ids)
        if ac_ids is not None
        else [str(a) for a in (task.get("ac_ids") or []) if str(a).strip()]
    )
    if not resolved_acs:
        raise writer.FdeWriteError("invalid", "任务未关联 ac_ids，且未显式提供 ac_ids")
    sha = str(task.get("artifact_hash") or "").strip()
    ev_id = evidence_id.strip() if isinstance(evidence_id, str) and evidence_id.strip() else f"ev-{tid}"
    ref = f"task:{tid}" + (f"#{sha[:12]}" if sha else "")
    return writer.record_evidence(
        Path(data_dir),
        eid,
        evidence_id=ev_id,
        ac_ids=resolved_acs,
        kind=kind,
        ref=ref,
        sha256=sha,
        visibility="internal",
    )


__all__ = [
    "PROMOTABLE_TASK_STATUSES",
    "engagement_tasks",
    "build_ac_trace",
    "promote_task_to_evidence",
]
