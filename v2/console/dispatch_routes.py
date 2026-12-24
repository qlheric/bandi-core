"""控制台派单、调度、审批、回滚、Orca 与看板路由处理器（v1.2.0 从 server.py 抽离瘦身）。

全部处理器以无状态函数形式接收 `handler`（`ConsoleHandler` 实例），保持对既有方法、
状态码、写流水格式、数据分级闸与测试 monkeypatch 的 100% 向后兼容。
"""

from __future__ import annotations

import importlib
from pathlib import Path
import time
from typing import Any, Mapping

from v2.console import agent_adapters as agent_adapters_mod
from v2.console import approvals as approvals_mod
from v2.console import board as board_mod
from v2.console import jobs as jobs_mod
from v2.console import policy as policy_mod
from v2.console import registry as registry_mod
from v2.console import run_labels as run_labels_mod
from v2.console import run_sync as run_sync_mod
from v2.console import schedules as schedules_mod
from v2.console import tasks as tasks_mod
from v2.console import trace as trace_mod
from v2.console.runtime_probes import (
    ChainLogUnavailable,
    DEFAULT_LIMIT,
    read_chain_runs,
    summarize_snapshot,
)

_WRITE_LOG_MODULE = importlib.import_module("v2.console.audit")
MAX_LIMIT = 500
SOURCE_M1 = "m1"
SOURCE_CHAIN_LOG = "chain_log"


def serve_runs(handler: Any, query: Mapping[str, list[str]]) -> None:
    """`GET /api/runs?limit=N` —— 列表（M1 优先，chain 兜底，都不行 ⇒ 503）。"""
    limit = DEFAULT_LIMIT
    raw_limit = (query.get("limit") or [""])[0]
    if raw_limit:
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            handler._send_error(400, f"limit 不合法：{raw_limit!r}")
            return
    limit = max(1, min(limit, MAX_LIMIT))

    client = handler.app.get_client()
    m1_error = ""
    try:
        listed = client.list_runs(limit=limit)
    except Exception as exc:  # noqa: BLE001 - M1 出错退回兜底并记录原因
        listed = None
        m1_error = f"{type(exc).__name__}: {exc}"

    if listed is not None:
        runs = []
        for item in listed:
            if not isinstance(item, Mapping):
                continue
            summary = summarize_snapshot(item)
            title = run_labels_mod.title_for(item)
            if title:
                summary["title"] = title
            runs.append(summary)
        handler._send_json(
            200,
            {
                "source": SOURCE_M1,
                "runs": runs,
                "limit": limit,
                "m1_base_url": handler.app.m1_base_url,
                "m1_error": "",
            },
        )
        return

    try:
        runs = read_chain_runs(handler.app.chain_log, limit=limit)
    except ChainLogUnavailable as exc:
        handler._send_json(
            503,
            {
                "error": f"取不到 run 列表：M1 列表接口不可用，兜底也失败了（{exc}）",
                "m1_error": m1_error,
                "m1_base_url": handler.app.m1_base_url,
            },
        )
        return

    handler._send_json(
        200,
        {
            "source": SOURCE_CHAIN_LOG,
            "runs": runs,
            "limit": limit,
            "m1_base_url": handler.app.m1_base_url,
            "m1_error": m1_error,
        },
    )


def serve_schedule_toggle(handler: Any, task_id: str, status: str) -> None:
    """`POST /api/schedules/{id}/enable|disable` —— 启停一条 cron 任务。"""
    action = "schedule.enable" if status == schedules_mod.CRON_STATUS_ACTIVE else "schedule.disable"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"task_id": task_id},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        outcome = schedules_mod.set_cron_status(
            task_id,
            status,
            dsh_home=handler.app.dsh_home,
            data_dir=Path(handler.app.data_dir),
        )
    except schedules_mod.ScheduleNotFound as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(404, "not_found", str(exc))
        return
    except ValueError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "bad_request", str(exc))
        return
    except (schedules_mod.ScheduleError, OSError) as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "io_error", str(exc))
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        "ok",
        None,
        before={"status": outcome.get("old_status")},
        after={"status": outcome.get("new_status")},
    )
    handler._send_json(200, outcome)


def serve_approval(
    handler: Any,
    raw_card_id: str,
    decision: str,
    body: Mapping[str, Any] | None = None,
) -> None:
    """`POST /api/approvals/{card_id}/approve|deny` —— 审批拍板。"""
    try:
        card_id = int(raw_card_id)
    except (TypeError, ValueError):
        handler._send_coded_error(400, "bad_request", f"card_id 不合法：{raw_card_id!r}")
        return

    payload = dict(body or {})
    run_id = payload.get("run_id")
    item_id = payload.get("item_id")
    run_id = str(run_id) if isinstance(run_id, str) and run_id.strip() else None
    item_id = str(item_id) if isinstance(item_id, str) and item_id.strip() else None

    action = f"approval.{decision}"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"card_id": card_id, "run_id": run_id or ""},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    try:
        outcome = approvals_mod.resolve(
            card_id,
            decision,
            data_dir=Path(handler.app.data_dir),
            m1_base_url=handler.app.m1_base_url,
            worker=handler.app.approval_worker,
            run_id=run_id,
            item_id=item_id,
            client=handler.app.get_client(),
        )
        handler.app.invalidate_approvals()
    except approvals_mod.ApprovalNotFound as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(404, "not_found", str(exc))
        return
    except approvals_mod.ApprovalAmbiguous as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(409, "ambiguous", str(exc))
        return
    except ValueError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "bad_request", str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - M1 错误原样透出
        from v2.bridge.client import M1ClientError

        status = 502
        code = "upstream_error"
        if isinstance(exc, M1ClientError):
            if exc.status in (400, 404, 409):
                status = int(exc.status)
                code = exc.error_code or f"m1_{exc.status}"
            else:
                code = exc.error_code or "m1_error"
        message = str(exc)
        handler._finish_write_log(write_log, entry_id, action, started, "error", message)
        handler._send_coded_error(status, code, message)
        return

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        "ok",
        None,
        after={"run_status": outcome.get("run_status")},
    )
    body_out = dict(outcome)
    body_out["audit_id"] = entry_id
    handler._send_json(200, body_out)


def serve_executor_settings_update(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/executors/settings` —— 修改默认执行器并写前快照。"""
    action = "executors.update"
    payload = dict(body or {})
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"fields": sorted(str(k) for k in payload)},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    try:
        outcome = registry_mod.update_settings(Path(handler.app.data_dir), payload)
    except registry_mod.RegistryError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "bad_request", str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", f"写注册表失败：{exc}")
        handler._send_coded_error(500, "io_error", f"写注册表失败：{exc}")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}")
        handler._send_coded_error(500, "internal_error", f"改默认执行器失败：{type(exc).__name__}: {exc}")
        return

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        "ok",
        None,
        before=outcome.get("before") or {},
        after=outcome.get("registry") or {},
    )
    handler._send_json(
        200,
        {
            "registry": outcome.get("registry"),
            "snapshot": outcome.get("snapshot"),
            "before": outcome.get("before"),
            "audit_id": entry_id,
        },
    )


def serve_rollback(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/rollback` —— 回滚执行器注册表到指定快照。"""
    action = "executors.rollback"
    payload = dict(body or {})
    name = str(payload.get("snapshot") or "").strip()

    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"snapshot": name},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    before_registry = registry_mod.read_registry(Path(handler.app.data_dir)) or {}

    try:
        outcome = registry_mod.rollback(Path(handler.app.data_dir), name)
    except registry_mod.RegistryError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "bad_request", str(exc))
        return
    except registry_mod.SnapshotNotFound as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(404, "not_found", str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", f"回滚失败：{exc}")
        handler._send_coded_error(500, "io_error", f"回滚失败：{exc}")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}")
        handler._send_coded_error(500, "internal_error", f"回滚失败：{type(exc).__name__}: {exc}")
        return

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        "ok",
        None,
        before=before_registry,
        after=outcome.get("registry") or {},
    )
    handler._send_json(
        200,
        {
            "snapshot": outcome.get("snapshot"),
            "guard_snapshot": outcome.get("guard_snapshot"),
            "registry": outcome.get("registry"),
            "bytes": outcome.get("bytes"),
            "audit_id": entry_id,
        },
    )


def serve_dispatch(handler: Any, body: Mapping[str, Any]) -> None:
    """`POST /api/dispatch` —— 异步派单入口（含 Engagement 数据分级权威闸与 FDE 路由桥）。"""
    payload = dict(body or {})
    prompt = payload.get("prompt")
    prompt = str(prompt) if isinstance(prompt, str) else ""
    raw_executor = payload.get("executor")
    executor = str(raw_executor).strip() if raw_executor is not None else ""
    raw_kind = payload.get("kind")
    kind = str(raw_kind).strip() if raw_kind is not None else ""

    action = "dispatch.submit"
    write_log = handler.app.get_write_log()
    dispatch_actor = getattr(handler, "_console_actor", None)
    actor_label = getattr(dispatch_actor, "actor_label", "console-token")
    entry_id = write_log.append(
        action,
        actor=actor_label,
        target={"job_id": "", "executor": executor or "（默认）"},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    runner = handler.app.get_job_runner()

    bound_adapter = None
    if str(executor or "").startswith("agent:"):
        agent_id, _agent_model = agent_adapters_mod.parse_profile(
            str(executor).split(":", 1)[1].strip()
        )
        try:
            adapter = bound_adapter = agent_adapters_mod.get_adapter(agent_id)
        except agent_adapters_mod.AgentAdapterError as exc:
            handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
            handler._send_coded_error(400, "bad_request", str(exc))
            return
        if adapter.kind == "orchestrator" and not str(body.get("task_id") or "").strip():
            handler._finish_write_log(write_log, entry_id, action, started, "error", "orchestrator needs task")
            handler._send_coded_error(400, "bad_request", "agent:orchestrator 必须绑定 task_id（要 TaskContext）。")
            return
        if not adapter.command or not adapter.headless:
            handler._finish_write_log(write_log, entry_id, action, started, "error", "no headless")
            handler._send_coded_error(
                400,
                "agent_not_headless",
                f"{adapter.name} 没有可用的 headless CLI（仅桌面/需 TTY），不能用 agent:<id> 自动派活。",
            )
            return

    bound_task_id = str(body.get("task_id") or "").strip()
    bound_task = None
    if bound_task_id:
        bound_task = tasks_mod.get_task(Path(handler.app.data_dir), bound_task_id)
        if bound_task is None:
            handler._finish_write_log(write_log, entry_id, action, started, "error", "task not found")
            handler._send_coded_error(404, "task_not_found", f"绑定任务不存在：{bound_task_id}")
            return
        if str(bound_task.get("status") or "") in ("done", "blocked", "dead_letter", "rejected"):
            handler._finish_write_log(write_log, entry_id, action, started, "error", "task terminal")
            handler._send_coded_error(400, "task_terminal", f"任务已终态，不能再派活：{bound_task.get('status')}")
            return
        if policy_mod.requires_approval(bound_task) and not bound_task.get("approved"):
            tasks_mod.append_event(
                Path(handler.app.data_dir),
                bound_task_id,
                "needs_human",
                actor="policy",
                note="高风险任务，等待人工批准",
            )
            handler._finish_write_log(write_log, entry_id, action, started, "error", "approval required")
            handler._send_coded_error(
                409,
                "approval_required",
                "高风险任务必须先批准执行；任务详情点「批准执行」后再派单。",
            )
            return
        if bound_adapter is not None:
            task_type = str(bound_task.get("task_type") or "general")
            if task_type in ("implement", "fix", "integrate") and not bound_adapter.write_supported:
                handler._finish_write_log(write_log, entry_id, action, started, "error", "agent read-only")
                handler._send_coded_error(
                    400,
                    "agent_read_only",
                    f"{bound_adapter.name} 是只读适配器，不能接 {task_type} 任务；请用 codex/opencode/worker。",
                )
                return
            if task_type == "test" and not bound_adapter.readonly_supported:
                handler._finish_write_log(write_log, entry_id, action, started, "error", "agent not readonly")
                handler._send_coded_error(
                    400,
                    "agent_not_readonly",
                    f"{bound_adapter.name} 未证明只读，不能接 test 任务；请用 claude/kimi/codex。",
                )
                return

    gate_task: dict[str, Any] = dict(bound_task or {})
    bound_eid = str((bound_task or {}).get("engagement_id") or "").strip()
    body_eid = str(body.get("engagement_id") or "").strip()
    if bound_eid and body_eid and body_eid != bound_eid:
        blocker = "请求体 engagement_id 与绑定任务不一致；不得换项目降级，拒绝派单"
        handler._finish_write_log(write_log, entry_id, action, started, "error", blocker)
        handler._send_coded_error(403, "engagement_mismatch", blocker)
        return
    engagement_id = bound_eid or body_eid
    if engagement_id and dispatch_actor is not None and not dispatch_actor.allows_engagement(engagement_id):
        handler._finish_write_log(write_log, entry_id, action, started, "error", "engagement_scope_forbidden")
        handler._send_coded_error(403, "engagement_scope_forbidden", f"当前操作员无权向 Engagement {engagement_id} 派单")
        return
    raw_fde_role = str(body.get("fde_role") or "").strip()
    if raw_fde_role and not engagement_id:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "invalid")
        handler._send_coded_error(400, "invalid", "指定 fde_role 派单时必须绑定 engagement_id")
        return

    fde_dispatch_plan: dict[str, Any] | None = None
    if raw_fde_role and engagement_id:
        from v2.fde import dispatch_bridge as fde_dispatch_mod

        inferred_builder_family = str(
            body.get("builder_model_family")
            or (bound_task or {}).get("selected_model_family")
            or (bound_task or {}).get("builder_model_family")
            or ""
        ).strip()
        try:
            fde_dispatch_plan = fde_dispatch_mod.resolve_fde_dispatch(
                Path(handler.app.data_dir),
                engagement_id=engagement_id,
                fde_role=raw_fde_role,
                task_type=str((bound_task or {}).get("task_type") or body.get("task_type") or ""),
                requested_write=bool(body.get("requested_write", False)),
                task_data_level=str((bound_task or {}).get("data_level") or body.get("data_level") or ""),
                builder_model_family=inferred_builder_family,
                exclude_families=body.get("exclude_families") if isinstance(body.get("exclude_families"), list) else None,
                pinned_agent_id=str(body.get("pinned_agent_id") or ""),
                prefer_low_cost=bool(body.get("prefer_low_cost", False)),
            )
        except fde_dispatch_mod.DispatchBridgeError as exc:
            status_map = {
                "not_found": 404,
                "invalid": 400,
                "invalid_role": 400,
                "builder_family_required": 400,
                "corrupt": 409,
                "draft_engagement_dispatch_forbidden": 403,
                "role_readonly_violation": 403,
                "data_level_blocked": 403,
                "same_family_review_forbidden": 409,
                "pinned_agent_ineligible": 409,
                "no_eligible_agent": 409,
            }
            handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
            handler._send_coded_error(status_map.get(exc.code, 400), exc.code, str(exc))
            return
        planned_executor = str(fde_dispatch_plan["executor"])
        if executor and executor != planned_executor:
            handler._finish_write_log(write_log, entry_id, action, started, "error", "executor_conflict")
            handler._send_coded_error(
                409,
                "executor_conflict",
                f"显式 executor={executor} 与 FDE 路由计划 {planned_executor} 冲突；如需指定员工请改用 pinned_agent_id",
            )
            return
        executor = planned_executor

    if engagement_id:
        if (
            fde_dispatch_plan is not None
            and fde_dispatch_plan.get("deployment") == "local"
            and str(executor).startswith("worker:local-")
        ):
            blocker = ""
        else:
            blocker = handler._engagement_level_blocker(
                engagement_id,
                (bound_task or {}).get("data_level"),
                body.get("data_level"),
            )
    else:
        for key in ("data_level", "tenant_id", "customer"):
            if body.get(key):
                gate_task[key] = str(body.get(key) or "")
        blocker = policy_mod.cloud_dispatch_blocker(gate_task)
    if blocker:
        handler._finish_write_log(write_log, entry_id, action, started, "error", blocker)
        handler._send_coded_error(403, "data_level_blocked", blocker)
        return

    extra_fde_fields: dict[str, Any] = {}
    if fde_dispatch_plan is not None:
        extra_fde_fields = {
            "fde_role": fde_dispatch_plan["fde_role"],
            "selected_agent_id": fde_dispatch_plan["selected_agent"]["agent_id"],
            "selected_model_family": fde_dispatch_plan["model_family"],
            "selected_deployment": fde_dispatch_plan["deployment"],
            "effective_data_level": fde_dispatch_plan["effective_data_level"],
            "capability_pack_sha256": fde_dispatch_plan["capability_pack"]["pack_sha256"],
        }
    try:
        job = runner.submit(
            prompt,
            executor or None,
            kind=kind or None,
            fields={
                "audit_id": entry_id,
                "capabilities": list(body.get("capabilities") or []),
                "task_id": bound_task_id,
                "project_id": str(body.get("project_id") or (bound_task or {}).get("project_id") or ""),
                "traceparent": trace_mod.new_traceparent(),
                "trigger_reason": str(body.get("trigger_reason") or "manual")[:32],
                **({"engagement_id": engagement_id} if engagement_id else {}),
                **extra_fde_fields,
            },
        )
    except jobs_mod.JobQueueFull as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(429, "queue_full", str(exc))
        return
    except jobs_mod.JobInvalid as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "bad_request", str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}")
        handler._send_coded_error(500, "internal_error", f"派活失败：{type(exc).__name__}: {exc}")
        return

    traceparent = str(job.get("traceparent") or "")
    if traceparent:
        trace_mod.TraceWriter(Path(handler.app.data_dir)).span(
            str(job.get("task_id") or job.get("job_id") or ""),
            traceparent,
            "dispatch.submit",
            attributes={
                "executor": str(job.get("executor") or ""),
                "kind": str(job.get(jobs_mod.FIELD_KIND) or ""),
            },
        )
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        "ok",
        None,
        after={"job_id": job.get("job_id"), "status": job.get("status")},
    )
    handler._send_json(
        202,
        {
            "job_id": job.get("job_id"),
            "status": jobs_mod.STATUS_QUEUED,
            "executor": job.get("executor"),
            "model": job.get("model"),
            "capability": job.get("capability"),
            "kind": job.get(jobs_mod.FIELD_KIND),
            "route": job.get(jobs_mod.FIELD_ROUTE),
            "attempt": job.get(jobs_mod.FIELD_ATTEMPT),
            "position": job.get("position"),
            "queue_limit": jobs_mod.MAX_QUEUE,
            "audit_id": entry_id,
            **(
                {
                    "fde_dispatch": {
                        "fde_role": fde_dispatch_plan["fde_role"],
                        "selected_agent_id": fde_dispatch_plan["selected_agent"]["agent_id"],
                        "executor": str(job.get("executor") or executor),
                        "deployment": fde_dispatch_plan["deployment"],
                        "model_family": fde_dispatch_plan["model_family"],
                        "effective_data_level": fde_dispatch_plan["effective_data_level"],
                        "capability_pack_sha256": fde_dispatch_plan["capability_pack"]["pack_sha256"],
                    }
                }
                if fde_dispatch_plan is not None
                else {}
            ),
        },
    )


def serve_task_orca_start(handler: Any, task_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/tasks/{id}/orca` —— 把任务派到 Orca 可见 chat worktree。"""
    action = "task.orca.start"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"task_id": task_id},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        from v2.console import orca as orca_bridge
    except ImportError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "orca_bridge_missing", str(exc))
        return
    task = tasks_mod.get_task(Path(handler.app.data_dir), task_id)
    if task is None:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "task not found")
        handler._send_coded_error(404, "not_found", f"没有这个任务：{task_id}")
        return
    engagement_id = str(task.get("engagement_id") or "").strip()
    if engagement_id:
        level_blocker = handler._engagement_level_blocker(engagement_id, task.get("data_level"))
    else:
        level_blocker = policy_mod.cloud_dispatch_blocker(task)
    if level_blocker:
        handler._finish_write_log(write_log, entry_id, action, started, "error", level_blocker)
        handler._send_coded_error(403, "data_level_blocked", level_blocker)
        return
    blocker = policy_mod.orca_dispatch_blocker(task)
    if blocker:
        if "批准" in blocker:
            try:
                tasks_mod.append_event(
                    Path(handler.app.data_dir),
                    task_id,
                    "needs_human",
                    actor="policy",
                    note=blocker,
                )
            except tasks_mod.TaskError:
                pass
        handler._finish_write_log(write_log, entry_id, action, started, "error", blocker)
        code = "approval_required" if "批准" in blocker else "orca_not_dispatchable"
        status = 409 if code == "approval_required" else 400
        handler._send_coded_error(status, code, blocker)
        return
    try:
        value = orca_bridge.start_task(
            task_id,
            console_base=handler._console_base(),
            orca=orca_bridge.resolve_orca_cli(),
            repo_path=str(body.get("repo_path") or handler.app.repo_root),
            agent=str(body.get("agent") or "claude"),
            activate=bool(body.get("activate")),
            token=handler.app.get_token(),
        )
    except orca_bridge.BridgeError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "orca_error", str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "io_error", str(exc))
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        before=None,
        after={"task_id": task_id, "workspace": value.get("workspace", {})},
    )
    handler._send_json(202, value)


def serve_task_orca_sync(handler: Any, task_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/tasks/{id}/orca/sync` —— 读/回写 Orca 结果。"""
    action = "task.orca.sync"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"task_id": task_id},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        from v2.console import orca as orca_bridge
    except ImportError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "orca_bridge_missing", str(exc))
        return
    try:
        value = orca_bridge.sync_task(
            task_id,
            console_base=handler._console_base(),
            orca=orca_bridge.resolve_orca_cli(),
            workspace_id=str(body.get("workspace") or "") or None,
            write_result=bool(body.get("write_result")),
            verdict=str(body.get("verdict") or "PASS"),
            summary=str(body.get("summary") or ""),
            tests_detail=str(body.get("tests_detail") or ""),
            token=handler.app.get_token() if body.get("write_result") else None,
        )
    except orca_bridge.BridgeError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "orca_error", str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "io_error", str(exc))
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        before=None,
        after={"task_id": task_id, "done": value.get("done")},
    )
    handler._send_json(200, value)


def serve_task_orca_cancel(handler: Any, task_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/tasks/{id}/orca/cancel` —— 取消 Orca workspace。"""
    action = "task.orca.cancel"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"task_id": task_id},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        from v2.console import orca as orca_bridge

        value = orca_bridge.cancel_task(
            task_id,
            console_base=handler._console_base(),
            orca=orca_bridge.resolve_orca_cli(),
            token=handler.app.get_token(),
        )
    except ImportError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "orca_bridge_missing", str(exc))
        return
    except orca_bridge.BridgeError as exc:
        message = str(exc)
        busy = "open in another program" in message
        handler._finish_write_log(write_log, entry_id, action, started, "error", message)
        handler._send_coded_error(
            409 if busy else 400,
            "orca_workspace_busy" if busy else "orca_error",
            message + ("；请先在 Orca 面板关闭该 workspace 再取消。" if busy else ""),
        )
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "io_error", str(exc))
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        before=None,
        after={"task_id": task_id, "cancelled": True},
    )
    handler._send_json(200, value)


def serve_board(handler: Any) -> None:
    """`GET /api/board` —— 业务看板（job/run/审批/任务聚合，只读）。"""
    errors: list[str] = []
    jobs: list[dict[str, Any]] = []
    try:
        jobs = handler.app.get_job_runner().list(limit=100)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"取派活任务失败：{type(exc).__name__}: {exc}")

    runs: list[dict[str, Any]] = []
    client = handler.app.get_client()
    try:
        listed = client.list_runs(limit=100)
        if listed is not None:
            runs = [summarize_snapshot(item) for item in listed if isinstance(item, Mapping)]
        else:
            try:
                runs = read_chain_runs(handler.app.chain_log, limit=100)
            except ChainLogUnavailable as exc:
                errors.append(f"取 M1 run 列表不可用，兜底也失败：{exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"取 M1 run 列表失败：{type(exc).__name__}: {exc}")

    approvals: list[dict[str, Any]] = []
    try:
        approvals, a_errors = handler.app.pending_approvals()
        errors.extend(a_errors)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"取待审批失败：{type(exc).__name__}: {exc}")

    try:
        sync = run_sync_mod.sync_runs(Path(handler.app.data_dir), runs)
        errors.extend(sync.get("errors") or [])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"同步 M1 run 到任务账失败：{type(exc).__name__}: {exc}")

    tasks: list[dict[str, Any]] = []
    try:
        tasks, t_errors = tasks_mod.list_tasks(Path(handler.app.data_dir), limit=100)
        errors.extend(t_errors)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"取任务账失败：{type(exc).__name__}: {exc}")

    handler._send_json(
        200,
        board_mod.build_board(jobs=jobs, runs=runs, approvals=approvals, tasks=tasks, errors=errors),
    )


def serve_job_cancel(handler: Any, job_id: str) -> None:
    """`POST /api/jobs/{job_id}/cancel` —— 取消排队中的派活任务。"""
    action = "job.cancel"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor="console-token",
        target={"job_id": job_id},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        job = handler.app.get_job_runner().cancel(job_id)
    except jobs_mod.JobNotFound as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(404, "not_found", str(exc))
        return
    except jobs_mod.JobNotCancellable as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(409, "not_cancellable", str(exc))
        return
    except jobs_mod.JobInvalid as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(400, "bad_request", str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", f"{type(exc).__name__}: {exc}")
        handler._send_coded_error(500, "internal_error", f"取消派活任务失败：{type(exc).__name__}: {exc}")
        return

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        "ok",
        None,
        after={"job_id": job.get("job_id"), "status": job.get("status")},
    )
    handler._send_json(200, {"job_id": job.get("job_id"), "status": job.get("status")})


__all__ = [
    "serve_approval",
    "serve_board",
    "serve_dispatch",
    "serve_executor_settings_update",
    "serve_job_cancel",
    "serve_rollback",
    "serve_runs",
    "serve_schedule_toggle",
    "serve_task_orca_cancel",
    "serve_task_orca_start",
    "serve_task_orca_sync",
]
