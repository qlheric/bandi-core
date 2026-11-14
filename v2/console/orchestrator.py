"""M2 编排适配器骨架（S3）——role pipeline 关在适配器内部。

P0 只接 Fake 角色，不接 LLM、不碰 git/worktree/merge/审批。
真实适配器只需实现 Planner/Executor/Reviewer/Router 四个 Protocol。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

from v2.console import agent_contract as contract


class OrchestratorError(RuntimeError):
    """编排流程不满足契约。"""


@dataclass(frozen=True)
class Plan:
    subgoals: tuple[str, ...]
    acceptance: tuple[str, ...] = ()

    def validate(self) -> None:
        if not self.subgoals:
            raise OrchestratorError("plan 至少一个 subgoal")
        if len(self.subgoals) > 7:
            raise OrchestratorError("plan 子目标超过 7 个")
        if any(not str(item).strip() for item in self.subgoals):
            raise OrchestratorError("subgoal 不能为空")


@dataclass(frozen=True)
class Execution:
    artifacts: tuple[str, ...] = ()
    text: str = ""


@dataclass(frozen=True)
class Verdict:
    status: str  # ok | fail | unknown
    detail: str = ""


@dataclass(frozen=True)
class Route:
    action: str
    detail: str = ""


class Planner(Protocol):
    actor: str

    def plan(self, ctx: contract.TaskContext) -> Plan: ...


class Executor(Protocol):
    actor: str

    def execute(self, ctx: contract.TaskContext, plan: Plan, workspace: Path) -> Execution: ...


class Reviewer(Protocol):
    actor: str

    def review(self, ctx: contract.TaskContext, artifact_ref: Mapping[str, Any]) -> Verdict: ...


class Router(Protocol):
    actor: str

    def route(self, ctx: contract.TaskContext, verdict: Verdict, attempt: int) -> Route: ...


@dataclass(frozen=True)
class OrchestrationResult:
    ok: bool
    stop_reason: str
    text: str
    stage_events: tuple[contract.StageEvent, ...] = ()
    artifact_ref: Mapping[str, Any] = field(default_factory=dict)
    route_action: str = ""
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "stop_reason": self.stop_reason,
            "text": self.text,
            "stage_events": [item.as_dict() for item in self.stage_events],
            "artifact_ref": dict(self.artifact_ref),
            "route_action": self.route_action,
            "error": self.error,
        }


class OrchestratorAdapter:
    """一个 Task 内部跑 plan→execute→verify→route；对外只返回一份结果。"""

    id = "orchestrator-fake"
    readonly_supported = True
    write_supported = True

    def __init__(self, planner: Planner, executor: Executor, reviewer: Reviewer,
                 router: Router, *, max_stages: int = 7) -> None:
        if reviewer.actor == executor.actor:
            raise OrchestratorError("reviewer 必须独立于 executor（四权分离）")
        self.planner = planner
        self.executor = executor
        self.reviewer = reviewer
        self.router = router
        self.max_stages = max(1, int(max_stages))

    def probe(self) -> dict[str, Any]:
        return {"id": self.id, "ok": True, "version": "0.1.0",
                "capabilities": ["orchestrate", "plan", "verify"]}

    def run_task(self, ctx: contract.TaskContext, workspace: Path) -> OrchestrationResult:
        ctx.validate()
        try:
            plan = self.planner.plan(ctx)
            plan.validate()
            if len(plan.subgoals) > self.max_stages:
                raise OrchestratorError("subgoals 超过 max_stages")

            events: list[contract.StageEvent] = [
                contract.StageEvent(stage="plan", actor=self.planner.actor, status="ok",
                                    detail=f"{len(plan.subgoals)} subgoals"),
            ]
            execution = self.executor.execute(ctx, plan, Path(workspace))
            artifact_ref: dict[str, Any] = {}
            if execution.artifacts:
                artifact_ref = contract.freeze_stage(
                    workspace, execution.artifacts, task_id=ctx.task_id, stage="execute",
                )
                artifact_ref["workspace"] = str(Path(workspace).resolve())
            events.append(contract.StageEvent(
                stage="execute", actor=self.executor.actor, status="ok",
                detail=execution.text[:500],
                artifacts=(artifact_ref,) if artifact_ref else (),
            ))

            verdict = self.reviewer.review(ctx, artifact_ref)
            events.append(contract.StageEvent(
                stage="verify", actor=self.reviewer.actor, status=verdict.status,
                detail=verdict.detail[:500],
                artifacts=(artifact_ref,) if artifact_ref else (),
            ))
            if verdict.status == "ok":
                contract.validate_stage_events(events, executor_actor=self.executor.actor)
                return OrchestrationResult(
                    ok=True, stop_reason="pass", text=execution.text,
                    stage_events=tuple(events), artifact_ref=artifact_ref,
                )

            route = self.router.route(ctx, verdict, 1)
            events.append(contract.StageEvent(
                stage="route", actor=self.router.actor, status="ok",
                detail=route.detail[:500], route_action=route.action,
            ))
            contract.validate_stage_events(events, executor_actor=self.executor.actor)
            stop = "unknown" if verdict.status == "unknown" else "fail"
            if route.action == "ESCALATE_HUMAN":
                stop = "human"
            return OrchestrationResult(
                ok=False, stop_reason=stop, text=execution.text,
                stage_events=tuple(events), artifact_ref=artifact_ref,
                route_action=route.action,
                error=f"reviewer={verdict.status}: {verdict.detail[:300]}",
            )
        except (contract.ContractError, OrchestratorError) as exc:
            return OrchestrationResult(ok=False, stop_reason="contract_error", text="", error=str(exc))


class FakePlanner:
    actor = "planner"

    def plan(self, ctx: contract.TaskContext) -> Plan:
        return Plan(subgoals=(ctx.title or "task",), acceptance=ctx.acceptance)


class FakeExecutor:
    actor = "executor"

    def __init__(self, filename: str = "artifact.txt") -> None:
        self.filename = filename

    def execute(self, ctx: contract.TaskContext, plan: Plan, workspace: Path) -> Execution:
        target = Path(workspace) / self.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"fake artifact for {ctx.task_id}\n", encoding="utf-8")
        return Execution(artifacts=(self.filename,), text=f"executed {len(plan.subgoals)} subgoal(s)")


class FakeReviewer:
    actor = "reviewer"

    def __init__(self, status: str = "ok") -> None:
        if status not in ("ok", "fail", "unknown"):
            raise OrchestratorError("reviewer status 不合法")
        self.status = status

    def review(self, ctx: contract.TaskContext, artifact_ref: Mapping[str, Any]) -> Verdict:
        if self.status == "ok" and not artifact_ref:
            return Verdict(status="fail", detail="没有 artifact")
        return Verdict(status=self.status, detail="fake verdict")


class FakeRouter:
    actor = "router"

    def __init__(self, action: str = "") -> None:
        self.action = action

    def route(self, ctx: contract.TaskContext, verdict: Verdict, attempt: int) -> Route:
        if self.action:
            return Route(action=self.action, detail="fake route")
        return Route(action="RETRY" if verdict.status == "fail" else "ESCALATE_HUMAN",
                     detail="fake route")


__all__ = [
    "Execution", "FakeExecutor", "FakePlanner", "FakeReviewer", "FakeRouter",
    "OrchestrationResult", "OrchestratorAdapter", "OrchestratorError",
    "Plan", "Route", "Verdict",
]
