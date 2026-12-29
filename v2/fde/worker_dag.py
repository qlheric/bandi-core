"""AC Worker DAG 拓扑批调度与分布式队列遥测模块（v4.1.0 从 worker_runtime.py 拆分）。"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
import threading
import time
import uuid
from typing import Any, Callable, Mapping

from . import ac_worker, store
from .worker_token_stream import get_transient_token_hub

_LOGGER = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def compute_ac_dag_layers(
    ac_ids: list[str],
    depends_on: Mapping[str, Any] | None = None,
    *,
    error_cls: type[Exception] | None = None,
) -> list[list[str]]:
    """对批量 AC 执行依赖图执行 Kahn 拓扑分层；存在环或未知依赖节点时 fail-closed 报错。"""
    if error_cls is None:
        from .worker_runtime import WorkerRuntimeError

        err_cls: type[Exception] = WorkerRuntimeError
    else:
        err_cls = error_cls

    ordered: list[str] = []
    seen: set[str] = set()
    for raw in ac_ids:
        cid = str(raw or "").strip()
        if not cid:
            continue
        if cid not in seen:
            seen.add(cid)
            ordered.append(cid)
    if not ordered:
        raise err_cls("invalid", "批量派发至少需要 1 个有效 ac_id")
    if len(ordered) > 32:
        raise err_cls("invalid", "单次批量派发最多支持 32 个 AC")

    deps_map: dict[str, set[str]] = {cid: set() for cid in ordered}
    dependents: dict[str, list[str]] = {cid: [] for cid in ordered}
    if depends_on is not None:
        if not isinstance(depends_on, Mapping):
            raise err_cls("invalid", "depends_on 必须是对象映射 {ac_id: [dep_ac_id, ...]}")
        for raw_target, raw_prereqs in depends_on.items():
            target = str(raw_target or "").strip()
            if target not in seen:
                raise err_cls("invalid_dag", f"depends_on 包含不在本次批次内的目标 AC：{target}")
            if isinstance(raw_prereqs, (str, bytes)) or not isinstance(raw_prereqs, (list, tuple)):
                raise err_cls("invalid_dag", f"depends_on[{target}] 必须是字符串列表")
            for raw_dep in raw_prereqs:
                dep = str(raw_dep or "").strip()
                if not dep:
                    continue
                if dep == target:
                    raise err_cls("invalid_dag", f"AC 依赖图存在自环：{target}")
                if dep not in seen:
                    raise err_cls("invalid_dag", f"depends_on[{target}] 引用了不在批次内的前置 AC：{dep}")
                if dep not in deps_map[target]:
                    deps_map[target].add(dep)
                    dependents[dep].append(target)

    in_degree = {cid: len(deps_map[cid]) for cid in ordered}
    layers: list[list[str]] = []
    visited = 0
    ready = [cid for cid in ordered if in_degree[cid] == 0]
    order_idx = {cid: i for i, cid in enumerate(ordered)}
    while ready:
        layers.append(list(ready))
        visited += len(ready)
        next_ready: list[str] = []
        for node in ready:
            for nxt in dependents[node]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    next_ready.append(nxt)
        next_ready.sort(key=lambda c: order_idx[c])
        ready = next_ready

    if visited != len(ordered):
        raise err_cls("invalid_dag", "AC 依赖图存在循环依赖，拒绝派发")
    return layers


def start_ac_batch_dag(
    runtime: Any,
    engagement_id: str,
    *,
    ac_ids: list[str] | None = None,
    depends_on: Mapping[str, Any] | None = None,
    mode: str = "deterministic_workspace_check",
    fde_role: str = "builder",
    instruction: str = "",
    workspace: str | Path | None = None,
    search_query: str = "",
    pinned_agent_id: str = "",
    auto_ai_review: bool = True,
    actor: str = "fde@local",
    max_steps: int = 4,
    max_concurrency: int = 4,
    enable_mcp_readonly_tools: bool = False,
    stream_tokens: bool = False,
    run_docker_tests: bool = False,
    docker_runner: str = "unittest",
    docker_test_targets: list[str] | tuple[str, ...] = (),
    max_repair_rounds: int = 2,
    allow_test_file_edits: bool = False,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    distributed: bool | None = None,
) -> dict[str, Any]:
    """批量/DAG 并行派发多个 AC 作业（第 0 层并发扇出，后续层按拓扑依赖自动接力）。"""
    from .worker_runtime import WorkerRuntimeError

    eid = store.validate_safe_id(engagement_id, "engagement_id")
    target_ac_ids = list(ac_ids or [])
    if not target_ac_ids:
        ard = ac_worker._latest_ard_dict(runtime.data_dir, eid)
        if not ard:
            raise WorkerRuntimeError("ard_missing", f"Engagement {eid} 尚未创建 ARD，无法自动发现 AC 列表")
        target_ac_ids = [
            str(item.get("ac_id") or "").strip()
            for item in (ard.get("acceptance") or [])
            if isinstance(item, Mapping) and str(item.get("ac_id") or "").strip()
        ]
    layers = compute_ac_dag_layers(target_ac_ids, depends_on, error_cls=WorkerRuntimeError)
    for layer in layers:
        for cid in layer:
            try:
                ac_worker.build_ac_context_bundle(runtime.data_dir, eid, cid)
            except ac_worker.AcWorkerError as exc:
                raise WorkerRuntimeError(exc.code, str(exc)) from exc

    batch_id = f"batch_{uuid.uuid4().hex[:12]}"
    bounded_conc = max(1, min(int(max_concurrency), 8))
    batch_state: dict[str, Any] = {
        "batch_id": batch_id,
        "engagement_id": eid,
        "layers": layers,
        "count": sum(len(layer) for layer in layers),
        "max_concurrency": bounded_conc,
        "status": "running",
        "jobs_by_ac": {},
        "run_ids": [],
        "skipped_ac_ids": [],
        "created_at": _now_iso(),
        "finished_at": "",
    }
    with runtime._lock:
        runtime._batches[batch_id] = batch_state

    def _launch_layer(layer_acs: list[str]) -> list[dict[str, Any]]:
        launched: list[dict[str, Any]] = []
        for cid in layer_acs:
            job = runtime.start_ac_job(
                eid,
                ac_id=cid,
                mode=mode,
                fde_role=fde_role,
                instruction=instruction,
                workspace=workspace,
                search_query=search_query,
                pinned_agent_id=pinned_agent_id,
                auto_ai_review=auto_ai_review,
                actor=actor,
                max_steps=max_steps,
                enable_mcp_readonly_tools=bool(enable_mcp_readonly_tools),
                stream_tokens=bool(stream_tokens),
                run_docker_tests=bool(run_docker_tests),
                docker_runner=str(docker_runner or "unittest"),
                docker_test_targets=tuple(str(t) for t in docker_test_targets),
                max_repair_rounds=max(0, min(int(max_repair_rounds), 2)),
                allow_test_file_edits=bool(allow_test_file_edits),
                env=env,
                opener=opener,
                distributed=distributed,
            )
            launched.append(job)
            with runtime._lock:
                batch_state["jobs_by_ac"][cid] = job
                batch_state["run_ids"].append(job["run_id"])
        return launched

    first_jobs = _launch_layer(layers[0])
    if len(layers) == 1:
        with runtime._lock:
            batch_state["status"] = "dispatched"
            runtime._batch_cond.notify_all()
        return {
            "batch_id": batch_id,
            "engagement_id": eid,
            "count": batch_state["count"],
            "layers": layers,
            "jobs": first_jobs,
            "run_ids": [j["run_id"] for j in first_jobs],
            "pending_ac_ids": [],
        }

    def _coordinate_dag() -> None:
        current_layer_jobs = list(first_jobs)
        try:
            for layer_idx, next_layer in enumerate(layers[1:], start=1):
                layer_ok = True
                for job_item in current_layer_jobs:
                    done = runtime.wait_for_job(eid, job_item["run_id"], timeout_s=300.0)
                    with runtime._lock:
                        batch_state["jobs_by_ac"][job_item["ac_id"]] = done
                    if str(done.get("status") or "") not in ("awaiting_review", "completed"):
                        layer_ok = False
                if not layer_ok or runtime._shutdown:
                    with runtime._lock:
                        rem = [cid for ly in layers[layer_idx:] for cid in ly]
                        batch_state["skipped_ac_ids"].extend(rem)
                        batch_state["status"] = "failed"
                        batch_state["finished_at"] = _now_iso()
                        runtime._batch_cond.notify_all()
                    return
                current_layer_jobs = _launch_layer(next_layer)

            final_ok = True
            for job_item in current_layer_jobs:
                done = runtime.wait_for_job(eid, job_item["run_id"], timeout_s=300.0)
                with runtime._lock:
                    batch_state["jobs_by_ac"][job_item["ac_id"]] = done
                if str(done.get("status") or "") not in ("awaiting_review", "completed"):
                    final_ok = False
            with runtime._lock:
                batch_state["status"] = "completed" if final_ok else "failed"
                batch_state["finished_at"] = _now_iso()
                runtime._batch_cond.notify_all()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("DAG 批量协调异常 batch_id=%s err=%s", batch_id, type(exc).__name__)
            with runtime._lock:
                batch_state["status"] = "failed"
                batch_state["finished_at"] = _now_iso()
                runtime._batch_cond.notify_all()

    threading.Thread(target=_coordinate_dag, name=f"bandi-dag-{batch_id[:10]}", daemon=True).start()
    pending = [cid for ly in layers[1:] for cid in ly]
    return {
        "batch_id": batch_id,
        "engagement_id": eid,
        "count": batch_state["count"],
        "layers": layers,
        "jobs": first_jobs,
        "run_ids": [j["run_id"] for j in first_jobs],
        "pending_ac_ids": pending,
    }


def wait_for_batch_dag(runtime: Any, batch_id: str, *, timeout_s: float = 30.0) -> dict[str, Any]:
    """阻塞等待批量/DAG 作业全部进入终态（供测试与编排使用）。"""
    from .worker_runtime import WorkerRuntimeError

    deadline = time.monotonic() + max(0.1, float(timeout_s))
    with runtime._lock:
        state = runtime._batches.get(batch_id)
        if state is None:
            raise WorkerRuntimeError("not_found", f"批量作业不存在：{batch_id}")
        eid = str(state["engagement_id"])
        is_single_layer = len(state["layers"]) == 1

    if is_single_layer:
        with runtime._lock:
            run_ids = list(state["run_ids"])
        final_jobs = [runtime.wait_for_job(eid, rid, timeout_s=max(0.1, deadline - time.monotonic())) for rid in run_ids]
        all_ok = all(str(j.get("status") or "") in ("awaiting_review", "completed") for j in final_jobs)
        with runtime._lock:
            for j in final_jobs:
                state["jobs_by_ac"][j["ac_id"]] = j
            state["status"] = "completed" if all_ok else "failed"
            state["finished_at"] = _now_iso()
            return {**state, "jobs": final_jobs}

    while time.monotonic() < deadline:
        with runtime._lock:
            if state["status"] in ("completed", "failed"):
                return {**state, "jobs": list(state["jobs_by_ac"].values())}
            runtime._batch_cond.wait(timeout=0.05)
    with runtime._lock:
        return {**state, "jobs": list(state["jobs_by_ac"].values())}


def build_distributed_worker_status(
    data_dir: Path | str,
    runtime: Any | None = None,
) -> dict[str, Any]:
    """构建轻量分布式 Worker 队列与瞬时 Token 流遥测摘要（零 PII/零凭据）。"""
    from . import repository as fde_repo
    from .worker_runtime import _distributed_queue_enabled_by_env, resolve_worker_max_workers

    ha_repo = fde_repo.active_ha_repository(Path(data_dir))
    env_enabled = _distributed_queue_enabled_by_env()
    ha_active = ha_repo is not None
    poller_running = False
    poller_inflight = 0
    local_inflight = 0
    max_workers = resolve_worker_max_workers()
    worker_id = ""
    if runtime is not None:
        max_workers = int(getattr(runtime, "max_workers", max_workers))
        worker_id = str(getattr(runtime, "_worker_id", "") or "")
        with runtime._lock:
            t = getattr(runtime, "_poller_thread", None)
            poller_running = bool(t is not None and t.is_alive())
            poller_inflight = len(getattr(runtime, "_poller_inflight", ()))
            local_inflight = sum(1 for fut in getattr(runtime, "_live_futures", {}).values() if not fut.done())

    queued_jobs = 0
    running_jobs = 0
    if ha_repo is not None:
        try:
            docs = ha_repo.list_documents("worker_job")
            for _k, doc in docs:
                st = str(doc.get("status") or "")
                if st == "queued":
                    queued_jobs += 1
                elif st == "running":
                    running_jobs += 1
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("读取 HA worker_job 汇总失败 err=%s", type(exc).__name__)

    mode = (
        "skip_locked_distributed"
        if (ha_active and (env_enabled or poller_running))
        else ("ha_local_pool" if ha_active else "local_thread_pool")
    )
    return {
        "enabled": bool(ha_active and (env_enabled or poller_running)),
        "env_flag_enabled": env_enabled,
        "ha_backend_active": ha_active,
        "mode": mode,
        "max_workers": max_workers,
        "worker_id": worker_id,
        "poller_running": poller_running,
        "poller_inflight": poller_inflight,
        "local_inflight": local_inflight,
        "queued_jobs": queued_jobs,
        "running_jobs": running_jobs,
        "token_stream": get_transient_token_hub().stats(),
    }


__all__ = [
    "compute_ac_dag_layers",
    "start_ac_batch_dag",
    "wait_for_batch_dag",
    "build_distributed_worker_status",
]
