"""Active-Active 分布式 SKIP LOCKED 作业认领、租约心跳与拉取器（v4.1.0 从 worker_runtime.py 拆分）。"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import signal
import subprocess
import threading
from typing import Any, Callable, Mapping

from . import ac_worker, event_broker, store, worker_spi
from .fs_lock import atomic_write_json, process_file_lock
from .worker_token_stream import ThrottledTokenForwarder

_LOGGER = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def terminate_process_tree(pid: int) -> None:
    """安全终止作业衍生的子进程树（Windows taskkill /T /F；POSIX 仅在子进程拥有独立 PGID 时 killpg）。"""
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return
        return
    try:
        target_pgid = os.getpgid(pid)
        self_pgid = os.getpgrp()
        if target_pgid > 1 and target_pgid != self_pgid:
            os.killpg(target_pgid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            return


def recover_orphaned_jobs(runtime: Any, engagement_id: str = "") -> list[dict[str, Any]]:
    """重启恢复：将磁盘或 HA 仓储上残留的 queued/running 孤儿作业确定性标记为 interrupted。"""
    from .pg_repository import HaStorageError
    from .worker_runtime import ACTIVE_JOB_STATES

    recovered: list[dict[str, Any]] = []
    repo = runtime._ha_repo()
    if repo is not None:
        reclaim_distributed_leases(runtime)
        target_eid = store.validate_safe_id(engagement_id, "engagement_id") if engagement_id else ""
        rows = repo.list_documents("worker_job", engagement_id=target_eid)
        for doc_key, _doc in rows:
            job, ver = repo.get_document_with_version("worker_job", doc_key)
            if not job:
                continue
            eid = str(job.get("engagement_id") or "")
            rid = str(job.get("run_id") or "")
            status = str(job.get("status") or "")
            if status not in ACTIVE_JOB_STATES or not eid or not rid:
                continue
            if job.get("distributed"):
                continue
            with runtime._lock:
                fut = runtime._live_futures.get(doc_key)
                if fut is not None and not fut.done():
                    continue
            job["status"] = "interrupted"
            job["finished_at"] = _now_iso()
            job["updated_at"] = job["finished_at"]
            job["error_code"] = "server_restarted"
            job["error_message"] = "服务重启检测到未完成孤儿作业，已标记为 interrupted，可一键重试"
            try:
                repo.put_document("worker_job", doc_key, eid, job, expected_version=ver)
            except HaStorageError as exc:
                if exc.code == "version_conflict":
                    continue
                raise
            runtime._append_event(
                eid,
                rid,
                {
                    "type": "job.interrupted",
                    "status": "interrupted",
                    "message": "服务重启检测到未完成孤儿作业，已按 R4 安全中止（未自动重试）",
                },
            )
            recovered.append(job)
        return recovered

    eng_root = runtime.data_dir / "fde" / "engagements"
    if not eng_root.is_dir():
        return recovered
    if engagement_id:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        eng_dirs = [store.engagement_dir(runtime.data_dir, eid)]
    else:
        eng_dirs = [p for p in sorted(eng_root.iterdir()) if p.is_dir()]

    for ed in eng_dirs:
        runs_dir = ed / ac_worker.AC_RUNS_DIR
        if not runs_dir.is_dir():
            continue
        eid = ed.name
        for jpath in sorted(runs_dir.glob("*.job.json")):
            with process_file_lock(store._fde_lock_path(jpath)):
                job = runtime._read_job_unlocked(jpath)
                if not job:
                    continue
                rid = str(job.get("run_id") or "")
                status = str(job.get("status") or "")
                if status not in ACTIVE_JOB_STATES or not rid:
                    continue
                key = runtime._job_key(eid, rid)
                with runtime._lock:
                    fut = runtime._live_futures.get(key)
                    if fut is not None and not fut.done():
                        continue
                job["status"] = "interrupted"
                job["finished_at"] = _now_iso()
                job["updated_at"] = job["finished_at"]
                job["error_code"] = "server_restarted"
                job["error_message"] = "服务重启检测到未完成孤儿作业，已标记为 interrupted，可一键重试"
                atomic_write_json(jpath, job, ensure_ascii=False, indent=2)
            runtime._append_event(
                eid,
                rid,
                {
                    "type": "job.interrupted",
                    "phase": "recovery",
                    "step_index": int(job.get("step_index") or 0),
                    "step_total": int(job.get("step_total") or 4),
                    "title": "作业因服务重启中断（interrupted）",
                    "detail": "孤儿作业已确定性收口，可在工作台一键重试",
                },
            )
            recovered.append(job)
    return recovered


def reclaim_distributed_leases(runtime: Any, *, now_iso: str = "") -> list[str]:
    """回收宕机 Pod 遗留的过期租约作业（标记为 interrupted，严格遵守 R4 绝不自动重跑）。"""
    from .pg_repository import HaStorageError
    from .worker_runtime import ACTIVE_JOB_STATES

    repo = runtime._ha_repo()
    if repo is None:
        return []
    expired_ids = repo.reclaim_expired_leases(now_iso=now_iso)
    if not expired_ids:
        return []
    expired_set = set(expired_ids)
    rows = repo.list_documents("worker_job")
    for doc_key, doc in rows:
        rid = str(doc.get("run_id") or "")
        eid = str(doc.get("engagement_id") or "")
        if rid not in expired_set or not eid:
            continue
        job, ver = repo.get_document_with_version("worker_job", doc_key)
        if not job or str(job.get("status") or "") not in ACTIVE_JOB_STATES:
            continue
        ts = str(now_iso or _now_iso())
        job["status"] = "interrupted"
        job["phase"] = "interrupted"
        job["finished_at"] = ts
        job["updated_at"] = ts
        job["error_code"] = "lease_expired"
        job["error_message"] = "分布式工作节点租约超时，已按 R4 安全标记为 interrupted（未自动重试）"
        try:
            repo.put_document("worker_job", doc_key, eid, job, expected_version=ver)
        except HaStorageError as exc:
            if exc.code == "version_conflict":
                continue
            raise
        runtime._append_event(
            eid,
            rid,
            {
                "type": "job.interrupted",
                "phase": "interrupted",
                "title": "分布式作业租约过期（interrupted）",
                "detail": "原执行 Pod 失联，已按 R4 禁止自动重跑，可在工作台人工重派",
            },
        )
    return expired_ids


def claim_and_execute_next_job(
    runtime: Any,
    *,
    worker_id: str = "",
    lease_seconds: int = 60,
    heartbeat_interval_s: float | None = None,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """从 Active-Active `bandi_distributed_jobs` 原子认领并执行 1 条作业（SKIP LOCKED 零双领）。"""
    repo = runtime._ha_repo()
    if repo is None:
        return None
    wid = str(worker_id or runtime._worker_id).strip() or runtime._worker_id
    claimed = repo.claim_next_job(wid, lease_seconds=lease_seconds)
    if claimed is None:
        return None
    return run_claimed_distributed_job(
        runtime,
        repo,
        claimed,
        worker_id=wid,
        lease_seconds=lease_seconds,
        heartbeat_interval_s=heartbeat_interval_s,
        env=env,
        opener=opener,
    )


def run_claimed_distributed_job(
    runtime: Any,
    repo: Any,
    claimed: Mapping[str, Any],
    *,
    worker_id: str,
    lease_seconds: int = 60,
    heartbeat_interval_s: float | None = None,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """在后台线程心跳保活下执行一条已认领的分布式作业。"""
    from .pg_repository import HaStorageError
    from .worker_runtime import WorkerRuntimeError, terminate_process_tree

    run_id = str(claimed["job_id"])
    eid = str(claimed["engagement_id"])
    payload = claimed.get("payload") if isinstance(claimed.get("payload"), Mapping) else {}
    key = runtime._job_key(eid, run_id)

    cancel_ev = threading.Event()
    with runtime._lock:
        runtime._cancel_events[key] = cancel_ev

    if claimed.get("cancel_requested") or runtime._is_cancel_requested(eid, run_id):
        cancel_ev.set()
        runtime._mark_cancelled(eid, run_id)
        try:
            repo.complete_job(run_id, worker_id, "cancelled", {"reason": "cancelled_before_start"})
        except HaStorageError as exc:
            _LOGGER.debug("分布式作业预取消收口忽略异常 run_id=%s code=%s", run_id, exc.code)
        return runtime.get_job(eid, run_id)

    try:
        runtime._update_job(eid, run_id, lambda j: j.update({"worker_id": worker_id}))
    except WorkerRuntimeError as exc:
        _LOGGER.debug("更新分布式 worker_id 失败 run_id=%s err=%s", run_id, exc)

    hb_done = threading.Event()
    hb_interval = (
        max(0.02, float(heartbeat_interval_s))
        if heartbeat_interval_s is not None
        else max(0.2, min(float(lease_seconds) / 3.0, 10.0))
    )
    broker = event_broker.get_event_broker_for_repo(repo)

    def _heartbeat_loop() -> None:
        sub = broker.subscribe_sync("jobs:cancel")
        try:
            while not hb_done.is_set() and not runtime._shutdown:
                sub.wait(timeout=hb_interval)
                if hb_done.is_set() or runtime._shutdown:
                    break
                try:
                    hb = repo.heartbeat_job(run_id, worker_id, lease_seconds=lease_seconds)
                except HaStorageError:
                    cancel_ev.set()
                    break
                if hb.get("cancel_requested"):
                    cancel_ev.set()
                    with runtime._lock:
                        pair = runtime._active_handles.get(key)
                        pids = list(runtime._active_pids.get(run_id) or [])
                    if pair is not None:
                        pair[0].cancel(pair[1])
                    for pid in pids:
                        terminate_process_tree(pid)
                    break
        finally:
            sub.close()

    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        name=f"bandi-hb-{run_id[:10]}",
        daemon=True,
    )
    hb_thread.start()

    token_forwarder: ThrottledTokenForwarder | None = None
    try:
        ac_id = str(payload.get("ac_id") or "")
        mode = str(payload.get("mode") or "deterministic_workspace_check")
        fde_role = str(payload.get("fde_role") or "builder")
        instruction = str(payload.get("instruction") or "")
        ws_raw = str(payload.get("workspace") or "").strip()
        ws_path = Path(ws_raw) if ws_raw else None
        search_query = str(payload.get("search_query") or "")
        auto_ai_review = bool(payload.get("auto_ai_review", True))
        actor = str(payload.get("actor") or "fde@local")
        max_steps = int(payload.get("max_steps") or 4)
        expected_bundle_sha = str(payload.get("expected_bundle_sha") or "")
        effective_level = str(payload.get("effective_data_level") or "L3")
        builder_agent_id = str(payload.get("builder_agent_id") or "")
        builder_family = str(payload.get("builder_model_family") or "")
        executor = str(payload.get("executor") or "")
        req_local_only = bool(payload.get("require_local_only", False))
        enable_mcp_tools = bool(payload.get("enable_mcp_readonly_tools", False))
        stream_tokens = bool(payload.get("stream_tokens", False))
        raw_patch_edits = payload.get("patch_edits")
        patch_edits_t = tuple(raw_patch_edits) if isinstance(raw_patch_edits, list) else None
        run_docker_tests = bool(payload.get("run_docker_tests", False))
        docker_runner = str(payload.get("docker_runner") or "unittest")
        raw_dt = payload.get("docker_test_targets")
        docker_targets_t = tuple(str(x) for x in raw_dt) if isinstance(raw_dt, list) else ()
        max_repair_rounds = max(0, min(int(payload.get("max_repair_rounds", 2)), 2))
        allow_test_file_edits = bool(payload.get("allow_test_file_edits", False))
        raw_tools = payload.get("allowed_local_tools")
        allowed_local_tools = tuple(str(t) for t in raw_tools) if isinstance(raw_tools, list) else None
        ext_receipt = payload.get("external_receipt") if isinstance(payload.get("external_receipt"), Mapping) else None

        ctx_pack = ac_worker.build_ac_context_bundle(runtime.data_dir, eid, ac_id, workspace=ws_path)
        adapter = (
            runtime._registry.resolve(
                mode, data_level=effective_level, require_local_only=req_local_only, env=env
            )
            if runtime._registry is not None
            else worker_spi.resolve_worker_adapter(
                mode, data_level=effective_level, require_local_only=req_local_only, env=env
            )
        )
        if stream_tokens:
            token_forwarder = ThrottledTokenForwarder(
                data_dir=runtime.data_dir,
                engagement_id=eid,
                run_id=run_id,
            )
        spec = worker_spi.WorkerTaskSpec(
            run_id=run_id,
            engagement_id=eid,
            ac_id=ac_id,
            data_level=effective_level,
            mode=mode,
            fde_role=fde_role,
            builder_agent_id=builder_agent_id,
            builder_model_family=builder_family,
            executor=executor,
            instruction=instruction,
            context_sha256=ctx_pack["context_sha256"],
            context_prompt=ctx_pack["prompt"],
            context_bundle=ctx_pack["bundle"],
            workspace=ws_path,
            search_query=search_query,
            max_steps=max_steps,
            external_receipt=ext_receipt,
            env=env,
            opener=opener,
            register_pid=lambda pid: runtime.register_child_pid(run_id, pid),
            require_local_only=req_local_only,
            allowed_local_tools=allowed_local_tools,
            data_dir=runtime.data_dir,
            enable_mcp_readonly_tools=enable_mcp_tools,
            stream_tokens=stream_tokens,
            on_token=token_forwarder,
            patch_edits=patch_edits_t,
            run_docker_tests=run_docker_tests,
            docker_runner=docker_runner,
            docker_test_targets=docker_targets_t,
            max_repair_rounds=max_repair_rounds,
            allow_test_file_edits=allow_test_file_edits,
            repo_map_sha256=str(ctx_pack.get("repo_map_sha256") or ""),
        )
        runtime._execute_job(
            eid,
            run_id,
            adapter,
            spec,
            ctx_pack,
            auto_ai_review,
            actor,
            cancel_ev,
            expected_bundle_sha,
            token_forwarder=token_forwarder,
        )
    except (ac_worker.AcWorkerError, worker_spi.WorkerSpiError, WorkerRuntimeError) as exc:
        runtime._mark_failed(eid, run_id, str(getattr(exc, "code", "worker_error")), str(exc))
    except Exception as exc:  # noqa: BLE001
        runtime._mark_failed(eid, run_id, "internal_error", f"{type(exc).__name__}: {exc}")
    finally:
        if token_forwarder is not None:
            token_forwarder.close()
        hb_done.set()
        hb_thread.join(timeout=1.5)

    final_job = runtime.get_job(eid, run_id)
    final_status = str(final_job.get("status") or "failed")
    phase_map = {
        "awaiting_review": "succeeded",
        "completed": "succeeded",
        "cancelled": "cancelled",
        "interrupted": "interrupted",
    }
    queue_phase = phase_map.get(final_status, "failed")
    try:
        repo.complete_job(
            run_id,
            worker_id,
            queue_phase,
            {"run_id": run_id, "status": final_status, "worker_id": worker_id},
        )
    except HaStorageError as exc:
        _LOGGER.debug("完成分布式队列收口忽略异常 run_id=%s code=%s", run_id, exc.code)
    return final_job


def start_distributed_poller(
    runtime: Any,
    *,
    worker_id: str = "",
    lease_seconds: int = 60,
    heartbeat_interval_s: float | None = None,
    poll_timeout_s: float = 1.0,
    env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> str:
    """启动基于 EventBroker + SKIP LOCKED 的后台分布式拉取器（跨 Pod 零双领、空闲零轮询风暴）。"""
    from .worker_runtime import WorkerRuntimeError

    repo = runtime._ha_repo()
    if repo is None:
        raise WorkerRuntimeError("ha_required", "分布式拉取器需要启用 Active-Active HA 仓储")
    wid = str(worker_id or runtime._worker_id).strip() or runtime._worker_id
    with runtime._lock:
        if runtime._poller_thread is not None and runtime._poller_thread.is_alive():
            return wid
        runtime._poller_stop.clear()
        broker = event_broker.get_event_broker_for_repo(repo)

        def _loop() -> None:
            sub = broker.subscribe_sync("jobs:queue")
            try:
                while not runtime._poller_stop.is_set() and not runtime._shutdown:
                    with runtime._lock:
                        busy_slots = len(runtime._poller_inflight)
                    if busy_slots >= runtime.max_workers:
                        runtime._poller_stop.wait(timeout=0.05)
                        continue
                    claimed = repo.claim_next_job(wid, lease_seconds=lease_seconds)
                    if claimed is None:
                        sub.wait(timeout=max(0.05, float(poll_timeout_s)))
                        continue
                    jid = str(claimed["job_id"])
                    with runtime._lock:
                        runtime._poller_inflight.add(jid)

                    def _exec_one(c_doc: dict[str, Any] = claimed, c_jid: str = jid) -> None:
                        try:
                            run_claimed_distributed_job(
                                runtime,
                                repo,
                                c_doc,
                                worker_id=wid,
                                lease_seconds=lease_seconds,
                                heartbeat_interval_s=heartbeat_interval_s,
                                env=env,
                                opener=opener,
                            )
                        finally:
                            with runtime._lock:
                                runtime._poller_inflight.discard(c_jid)

                    runtime._pool.submit(_exec_one)
            finally:
                sub.close()

        t = threading.Thread(target=_loop, name=f"bandi-dist-poller-{wid[:12]}", daemon=True)
        runtime._poller_thread = t
        t.start()
    return wid


def stop_distributed_poller(runtime: Any, *, timeout_s: float = 2.0) -> None:
    runtime._poller_stop.set()
    repo = runtime._ha_repo()
    if repo is not None:
        event_broker.publish_for_repo(repo, "jobs:queue", {"k": "stop"})
    with runtime._lock:
        t = runtime._poller_thread
        runtime._poller_thread = None
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=timeout_s)


__all__ = [
    "reclaim_distributed_leases",
    "claim_and_execute_next_job",
    "run_claimed_distributed_job",
    "start_distributed_poller",
    "stop_distributed_poller",
]
