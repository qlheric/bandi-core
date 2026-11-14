"""M2 编排契约（S2）——只定边界，不实现具体编排库。

核心约束：
- 一个 Task 只对应一个 M1 run；stage 是 Task 内部事件，不新增 run。
- 适配器拿 `TaskContext`（含 acceptance/预算/context pack/traceparent），不再只拿 prompt。
- executor 不 commit；冻结 artifact 由 Task Kernel/契约层负责（本模块提供纯函数）。
- reviewer 必须独立于 executor；同 actor 的 verify 直接拒绝。
- UNKNOWN 不得自动放行，必须 route 到 escalate_human。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

STAGES = ("plan", "execute", "verify", "route")
STAGE_STATUSES = ("ok", "fail", "unknown")
ROUTE_ACTIONS = ("RETRY", "REASSIGN", "ESCALATE_HUMAN", "ABORT")
WRITE_TASK_TYPES = ("implement", "fix", "integrate")


class ContractError(RuntimeError):
    """契约不满足（调用方应拒绝，而不是继续跑）。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class TaskContext:
    task_id: str
    title: str
    task_type: str = "general"
    acceptance: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    project_id: str = ""
    context_pack: str = ""
    capabilities: tuple[str, ...] = ()
    budget: Mapping[str, Any] = field(default_factory=dict)
    traceparent: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "task_type": self.task_type,
            "acceptance": list(self.acceptance),
            "depends_on": list(self.depends_on),
            "project_id": self.project_id,
            "context_pack": self.context_pack,
            "capabilities": list(self.capabilities),
            "budget": dict(self.budget),
            "traceparent": self.traceparent,
        }

    @classmethod
    def from_task(cls, task: Mapping[str, Any], *, context_pack: str = "", capabilities: Iterable[str] = (),
                  budget: Mapping[str, Any] | None = None, traceparent: str = "") -> "TaskContext":
        ctx = cls(
            task_id=str(task.get("id") or task.get("task_id") or ""),
            title=str(task.get("title") or ""),
            task_type=str(task.get("task_type") or "general"),
            acceptance=tuple(str(item) for item in (task.get("acceptance") or [])),
            depends_on=tuple(str(item) for item in (task.get("depends_on") or [])),
            project_id=str(task.get("project_id") or ""),
            context_pack=str(context_pack or ""),
            capabilities=tuple(str(item) for item in capabilities),
            budget=dict(budget or {}),
            traceparent=str(traceparent or ""),
        )
        ctx.validate()
        return ctx

    def validate(self) -> None:
        if not self.task_id.strip():
            raise ContractError("task_id 不能为空")
        if not self.title.strip():
            raise ContractError("title 不能为空")
        if self.task_type in WRITE_TASK_TYPES and not self.capabilities:
            # 不是硬拒绝，但必须显式知道写能力来自哪里；空能力清单由上层补。
            return


@dataclass(frozen=True)
class StageEvent:
    stage: str
    actor: str
    status: str
    detail: str = ""
    artifacts: tuple[Mapping[str, Any], ...] = ()
    route_action: str = ""
    trace_id: str = ""
    at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "actor": self.actor,
            "status": self.status,
            "detail": self.detail,
            "artifacts": [dict(item) for item in self.artifacts],
            "route_action": self.route_action,
            "trace_id": self.trace_id,
            "at": self.at or _now(),
        }

    def validate(self) -> None:
        if self.stage not in STAGES:
            raise ContractError(f"stage 不合法：{self.stage!r}")
        if not self.actor.strip():
            raise ContractError("stage actor 不能为空")
        if self.status not in STAGE_STATUSES:
            raise ContractError(f"stage status 不合法：{self.status!r}")
        if self.stage == "route" and self.route_action not in ROUTE_ACTIONS:
            raise ContractError(f"route_action 不合法：{self.route_action!r}")


def validate_stage_events(events: Iterable[StageEvent | Mapping[str, Any]], *, executor_actor: str) -> list[StageEvent]:
    """校验编排序列；返回规范化事件。**同 actor 自审直接拒绝。**"""
    normalized: list[StageEvent] = []
    for raw in events:
        event = raw if isinstance(raw, StageEvent) else StageEvent(
            stage=str(raw.get("stage") or ""),
            actor=str(raw.get("actor") or ""),
            status=str(raw.get("status") or ""),
            detail=str(raw.get("detail") or ""),
            artifacts=tuple(raw.get("artifacts") or ()),
            route_action=str(raw.get("route_action") or ""),
            trace_id=str(raw.get("trace_id") or ""),
            at=str(raw.get("at") or ""),
        )
        event.validate()
        if event.stage == "verify" and event.actor == executor_actor:
            raise ContractError("reviewer 必须独立于 executor（四权分离）")
        normalized.append(event)

    seen = [item.stage for item in normalized]
    if "plan" not in seen:
        raise ContractError("缺少 plan")
    if "execute" not in seen:
        raise ContractError("缺少 execute")
    if seen.index("plan") > seen.index("execute"):
        raise ContractError("plan 必须在 execute 之前")
    verify = next((item for item in normalized if item.stage == "verify"), None)
    if verify is not None and verify.status == "unknown":
        route = next((item for item in normalized if item.stage == "route"), None)
        if route is None or route.route_action != "ESCALATE_HUMAN":
            raise ContractError("UNKNOWN 必须 escalate_human，不得自动放行")
    return normalized


def freeze_stage(workspace: Path, files: Iterable[str], *, task_id: str, stage: str) -> dict[str, Any]:
    """冻结选定文件的 artifact 引用（只读哈希，不 commit、不写 git）。"""
    if stage not in STAGES:
        raise ContractError(f"stage 不合法：{stage!r}")
    base = Path(workspace).resolve()
    frozen: list[dict[str, Any]] = []
    digest = hashlib.sha256()
    for relative in files:
        path = (base / str(relative)).resolve()
        if not str(path).startswith(str(base)):
            raise ContractError(f"artifact 路径越界：{relative}")
        if not path.is_file():
            raise ContractError(f"artifact 不存在：{relative}")
        data = path.read_bytes()
        item_hash = hashlib.sha256(data).hexdigest()
        digest.update(str(relative).encode("utf-8"))
        digest.update(b"\0")
        digest.update(item_hash.encode("ascii"))
        frozen.append({"path": str(relative), "sha256": item_hash, "bytes": len(data)})
    if not frozen:
        raise ContractError("没有可冻结的 artifact")
    return {
        "task_id": str(task_id),
        "stage": stage,
        "artifact_hash": digest.hexdigest(),
        "files": frozen,
    }


__all__ = [
    "ContractError", "ROUTE_ACTIONS", "STAGES", "STAGE_STATUSES", "StageEvent",
    "TaskContext", "WRITE_TASK_TYPES", "freeze_stage", "validate_stage_events",
]
