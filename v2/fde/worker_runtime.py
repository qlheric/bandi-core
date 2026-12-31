"""有界异步 AI Worker 作业运行时（Phase 3 · 与 HTTP 线程池完全隔离）。

架构与运行稳态硬红线（零新增第三方依赖，纯 Python 标准库）：
1. **有界独立后台池**：专用 `ThreadPoolExecutor`（默认 4 线程，环境 `BANDI_WORKER_MAX_WORKERS` 可配
   范围 `[1, 16]`），与 `BoundedConsoleHTTPServer` 的 HTTP 池完全物理隔离；
2. **落盘状态机**：`queued → running → awaiting_review → completed / failed / cancelled / interrupted`，
   落盘至 `<engagement>/ac-runs/<run_id>.job.json`；执行成功并生成产物后同步写防篡改
   `<run_id>.json`（含 `execution_sha256`、`artifact_sha256` 及可选跨家族 AI 实审 `ai_review`）；
3. **Append-Only 折叠事件流**：单调递增 `seq`（从 1 起）写入 `<engagement>/ac-runs/<run_id>.events.jsonl`，
   记录步骤进度、折叠工具调用、脱敏输出切片与终态通知；
4. **幂等取消与进程树清理**：`cancel_job` 落盘 `cancel_requested=True`、置位内存取消事件并安全
   终止关联子进程树；重复取消返回幂等结果，绝不重复写终态；
5. **有界游标短长轮询 + `server.draining` 秒退**：`poll_job_events` 硬限 `wait_ms ∈ [0, 4000]`，
   监听 `drain_event` / `draining_fn`，排空触发时 **≤ 50ms 内立即返回**已落盘批次，绝不阻塞 K8s `preStop`；
6. **重启孤儿作业恢复**：`recover_orphaned_jobs` 将磁盘残留 `queued`/`running` 孤儿作业确定性标记为
   `interrupted`（可一键重跑），杜绝假“运行中”僵尸任务。
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import (
    ac_worker,
    dispatch_bridge,
    event_broker,
    plugin_mount,
    state_io,
    store,
    worker_dag,
    worker_distributed,
    worker_event_io,
    worker_spi,
    worker_token_stream,
)
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock

WORKER_MAX_WORKERS_ENV = "BANDI_WORKER_MAX_WORKERS"
WORKER_DISTRIBUTED_ENV = "BANDI_WORKER_DISTRIBUTED_QUEUE"
DEFAULT_WORKER_MAX_WORKERS = 4
MIN_WORKER_MAX_WORKERS = 1
MAX_WORKER_MAX_WORKERS = 16
MAX_POLL_WAIT_MS = 4000
DEFAULT_LEASE_SECONDS = 60
TERMINAL_JOB_STATES: frozenset[str] = frozenset({"awaiting_review", "completed", "failed", "cancelled", "interrupted"})
ACTIVE_JOB_STATES: frozenset[str] = frozenset({"queued", "running"})
_LOGGER = logging.getLogger(__name__)


def _distributed_queue_enabled_by_env() -> bool:
    return str(os.environ.get(WORKER_DISTRIBUTED_ENV, "") or "").strip().lower() in ("1", "true", "yes", "on")


def compute_ac_dag_layers(
    ac_ids: list[str],
    depends_on: Mapping[str, Any] | None = None,
) -> list[list[str]]:
    """对批量 AC 执行依赖图执行 Kahn 拓扑分层（向后兼容导出自 worker_dag）。"""
    return worker_dag.compute_ac_dag_layers(ac_ids, depends_on, error_cls=WorkerRuntimeError)


class WorkerRuntimeError(ValueError):
    """异步 Worker 作业调度、取消或事件流查询错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def resolve_worker_max_workers(explicit: int | None = None) -> int:
    raw = explicit if explicit is not None else os.environ.get(WORKER_MAX_WORKERS_ENV, "")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_WORKER_MAX_WORKERS
    try:
        val = int(str(raw).strip())
    except ValueError:
        return DEFAULT_WORKER_MAX_WORKERS
    return max(MIN_WORKER_MAX_WORKERS, min(MAX_WORKER_MAX_WORKERS, val))


def _job_file(data_dir: Path, engagement_id: str, run_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    rid = ac_worker._clean_str(run_id, "run_id", required=True, max_len=64)
    if not ac_worker._SAFE_RUN_ID_RE.match(rid) or ".." in rid:
        raise WorkerRuntimeError("invalid", f"run_id 非法：{rid}")
    return ac_worker._ac_runs_dir(Path(data_dir), eid) / f"{rid}.job.json"


def _events_file(data_dir: Path, engagement_id: str, run_id: str) -> Path:
    eid = store.validate_safe_id(engagement_id, "engagement_id")
    rid = ac_worker._clean_str(run_id, "run_id", required=True, max_len=64)
    if not ac_worker._SAFE_RUN_ID_RE.match(rid) or ".." in rid:
        raise WorkerRuntimeError("invalid", f"run_id 非法：{rid}")
    return ac_worker._ac_runs_dir(Path(data_dir), eid) / f"{rid}.events.jsonl"


def terminate_process_tree(pid: int) -> None:
    """安全终止作业衍生的子进程树（委托 worker_distributed）。"""
    worker_distributed.terminate_process_tree(pid)


class WorkerRuntime:
    """有界异步 AC Worker 作业执行与游标事件流管理器。"""

    def __init__(
        self,
        data_dir: Path,
        *,
        max_workers: int | None = None,
        registry: worker_spi.WorkerAdapterRegistry | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.max_workers = resolve_worker_max_workers(max_workers)
        self._registry = registry
        self._pool = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="bandi-worker",
        )
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        # File-First 运行事件单调序号缓存，避免每次追加都整文件重读 events.jsonl（O(M²)）
        self._run_seq_cache: dict[tuple[str, str], int] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._active_handles: dict[str, tuple[worker_spi.WorkerAdapter, worker_spi.WorkerHandle]] = {}
        self._active_pids: dict[str, list[int]] = {}
        self._live_futures: dict[str, Future[Any]] = {}
        self._worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._poller_stop = threading.Event()
        self._poller_thread: threading.Thread | None = None
        self._poller_inflight: set[str] = set()
        self._batches: dict[str, dict[str, Any]] = {}
        self._batch_cond = threading.Condition(self._lock)
        self._shutdown = False

    def register_child_pid(self, run_id: str, pid: int) -> None:
        with self._lock:
            self._active_pids.setdefault(run_id, []).append(int(pid))

    def _ha_repo(self) -> Any:
        from . import repository as fde_repo

        return fde_repo.active_ha_repository(self.data_dir)

    def _job_key(self, engagement_id: str, run_id: str) -> str:
        return f"{engagement_id}:{run_id}"

    def _read_job_unlocked(self, job_path: Path) -> dict[str, Any] | None:
        return worker_event_io.read_job_unlocked(job_path)

    def _read_job_locked(self, job_path: Path) -> dict[str, Any] | None:
        return worker_event_io.read_job_locked(job_path)

    def _read_events_after(self, ev_path: Path, after_seq: int) -> tuple[list[dict[str, Any]], int]:
        return worker_event_io.read_events_after(ev_path, after_seq)

    def _append_event(
        self,
        engagement_id: str,
        run_id: str,
        payload: Mapping[str, Any],
        *,
        notify: bool = True,
    ) -> dict[str, Any]:
        return worker_event_io.append_run_event(
            self,
            engagement_id,
            run_id,
            payload,
            now_iso=_now_iso(),
            ev_path=_events_file(self.data_dir, engagement_id, run_id),
            notify=notify,
        )

    def _update_job(
        self,
        engagement_id: str,
        run_id: str,
        updater: Callable[[dict[str, Any]], None],
        *,
        pre_commit_event: Callable[[dict[str, Any]], Mapping[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        """更新作业状态文件；可选在落盘终态前先写终态事件，消除状态/事件可见性竞态。"""
        repo = self._ha_repo()
        if repo is not None:
            from .pg_repository import HaStorageError

            doc_key = self._job_key(engagement_id, run_id)
            for _attempt in range(8):
                job, ver = repo.get_document_with_version("worker_job", doc_key)
                if job is None:
                    raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")
                updated = dict(job)
                updater(updated)
                # 防止并发进度更新覆盖掉另一 Pod 已写入的 cancel_requested=True
                if job.get("cancel_requested"):
                    updated["cancel_requested"] = True
                updated["updated_at"] = _now_iso()
                if pre_commit_event is not None:
                    ev_payload = pre_commit_event(updated)
                else:
                    ev_payload = None
                try:
                    repo.put_document("worker_job", doc_key, engagement_id, updated, expected_version=ver)
                except HaStorageError as exc:
                    if exc.code == "version_conflict":
                        continue
                    raise
                if ev_payload is not None:
                    self._append_event(engagement_id, run_id, ev_payload, notify=False)
                with self._cond:
                    self._cond.notify_all()
                return updated
            raise WorkerRuntimeError("conflict", f"异步作业并发更新冲突：{run_id}")
        jpath = _job_file(self.data_dir, engagement_id, run_id)
        jpath.parent.mkdir(parents=True, exist_ok=True)
        with process_file_lock(store._fde_lock_path(jpath)):
            job = self._read_job_unlocked(jpath)
            if job is None:
                raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")
            updater(job)
            job["updated_at"] = _now_iso()
            if pre_commit_event is not None:
                ev_payload = pre_commit_event(job)
                if ev_payload is not None:
                    self._append_event(engagement_id, run_id, ev_payload, notify=False)
            atomic_write_json(jpath, job, ensure_ascii=False, indent=2)
        with self._cond:
            self._cond.notify_all()
        event_broker.publish_run_update(self.data_dir, engagement_id, run_id)
        return job

    def _is_cancel_requested(self, engagement_id: str, run_id: str) -> bool:
        key = self._job_key(engagement_id, run_id)
        with self._lock:
            ev = self._cancel_events.get(key)
            if ev is not None and ev.is_set():
                return True
        repo = self._ha_repo()
        if repo is not None:
            job = repo.get_document("worker_job", key)
            return bool(job and job.get("cancel_requested"))
        job = self._read_job_unlocked(_job_file(self.data_dir, engagement_id, run_id))
        return bool(job and job.get("cancel_requested"))

    def recover_orphaned_jobs(self, engagement_id: str = "") -> list[dict[str, Any]]:
        """重启恢复：将磁盘或 HA 仓储上残留的 queued/running 孤儿作业确定性标记为 interrupted。"""
        return worker_distributed.recover_orphaned_jobs(self, engagement_id=engagement_id)

    def start_ac_job(
        self,
        engagement_id: str,
        *,
        ac_id: str,
        mode: str = "deterministic_workspace_check",
        fde_role: str = "builder",
        instruction: str = "",
        workspace: str | Path | None = None,
        search_query: str = "",
        pinned_agent_id: str = "",
        external_receipt: Mapping[str, Any] | None = None,
        auto_ai_review: bool = True,
        actor: str = "fde@local",
        max_steps: int = 4,
        enable_mcp_readonly_tools: bool = False,
        stream_tokens: bool = False,
        patch_edits: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...] | None = None,
        run_docker_tests: bool = False,
        docker_runner: str = "unittest",
        docker_test_targets: list[str] | tuple[str, ...] = (),
        max_repair_rounds: int = 2,
        allow_test_file_edits: bool = False,
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
        distributed: bool | None = None,
    ) -> dict[str, Any]:
        """校验红线与 SPI 门禁后异步投递作业，立即返回 queued 作业摘要。"""
        with self._lock:
            if self._shutdown:
                raise WorkerRuntimeError("runtime_shutting_down", "Worker 运行时正在优雅排空关闭，暂停接收新作业")

        clean_mode = ac_worker._clean_str(mode, "mode", required=True, max_len=48)
        clean_role = ac_worker._clean_str(fde_role, "fde_role", required=False, max_len=48) or "builder"
        if clean_role == "independent_reviewer":
            raise WorkerRuntimeError("invalid", "派发 AC 作业请使用 builder / discovery_ard / ops_handover，复核请走 review 接口")
        clean_instr = ac_worker._clean_str(instruction, "instruction", required=False, max_len=2000)
        clean_actor = ac_worker._clean_str(actor, "actor", required=False, max_len=160) or "fde@local"

        ws_path: Path | None = None
        if workspace is not None and str(workspace).strip():
            ws_path = Path(workspace)
            if not ws_path.is_dir():
                raise WorkerRuntimeError("not_found", f"workspace 目录不存在：{ws_path.name}")
        elif clean_mode in ("local_readonly_loop", "local_patch_proposal"):
            raise WorkerRuntimeError("invalid", f"{clean_mode} 必须提供合法只读 workspace 目录")

        try:
            ctx_pack = ac_worker.build_ac_context_bundle(
                self.data_dir,
                engagement_id,
                ac_id,
                workspace=ws_path,
            )
        except ac_worker.AcWorkerError as exc:
            raise WorkerRuntimeError(exc.code, str(exc)) from exc
        eid = str(ctx_pack["bundle"]["engagement_id"])
        clean_ac = str(ctx_pack["bundle"]["target_ac"]["ac_id"])

        try:
            plan = dispatch_bridge.resolve_fde_dispatch(
                self.data_dir,
                engagement_id=eid,
                fde_role=clean_role,
                task_type="analyze" if clean_mode != "external_cli_receipt" else "verify",
                requested_write=False,
                pinned_agent_id=pinned_agent_id,
            )
        except dispatch_bridge.DispatchBridgeError as exc:
            raise WorkerRuntimeError(exc.code, str(exc)) from exc

        effective_level = str(plan.get("effective_data_level") or "L3")
        selected = plan.get("selected_agent") or {}
        builder_agent_id = str(selected.get("agent_id") or "")
        builder_family = str(plan.get("model_family") or selected.get("model_family") or "")
        executor = str(plan.get("executor") or "")
        pm_info = plan.get("plugin_mount") if isinstance(plan.get("plugin_mount"), Mapping) else {}
        req_local_only = bool(pm_info.get("requires_local_only", False))
        expected_bundle_sha = str(pm_info.get("active_bundle_sha256") or "")
        allowed_local_tools = (
            tuple(str(t) for t in (pm_info.get("allowed_local_tools") or []))
            if pm_info.get("allowed_local_tools")
            else None
        )

        if (effective_level in ("L2", "L3") or req_local_only) and not dispatch_bridge.is_local_executor(executor):
            raise WorkerRuntimeError(
                "data_level_blocked",
                f"D-007 红线：密级 {effective_level} / requires_local_only={req_local_only} 仅允许 worker:local-* 执行器",
            )

        # SPI 入口强校验（L2/L3 与 requires_local_only 越界请求在投递前直接 fail-closed 拒单！）
        try:
            adapter = (
                self._registry.resolve(
                    clean_mode, data_level=effective_level, require_local_only=req_local_only, env=env
                )
                if self._registry is not None
                else worker_spi.resolve_worker_adapter(
                    clean_mode, data_level=effective_level, require_local_only=req_local_only, env=env
                )
            )
        except worker_spi.WorkerSpiError as exc:
            raise WorkerRuntimeError(exc.code, str(exc)) from exc

        repo = self._ha_repo()
        use_distributed = (
            bool(distributed)
            if distributed is not None
            else (repo is not None and _distributed_queue_enabled_by_env())
        )
        if use_distributed and repo is None:
            raise WorkerRuntimeError("ha_required", "分布式 SKIP LOCKED 队列模式需要启用 Active-Active HA 仓储")

        run_id = f"acrun_{uuid.uuid4().hex[:12]}"
        now = _now_iso()
        job_doc: dict[str, Any] = {
            "schema_version": ac_worker.SCHEMA_VERSION,
            "run_id": run_id,
            "engagement_id": eid,
            "ac_id": clean_ac,
            "mode": clean_mode,
            "adapter_id": adapter.capabilities.adapter_id,
            "effective_data_level": effective_level,
            "fde_role": clean_role,
            "builder_agent_id": builder_agent_id,
            "builder_model_family": builder_family,
            "executor": executor,
            "dispatched_by": clean_actor,
            "instruction": clean_instr,
            "context_sha256": ctx_pack["context_sha256"],
            "auto_ai_review": bool(auto_ai_review),
            "enable_mcp_readonly_tools": bool(enable_mcp_readonly_tools),
            "stream_tokens": bool(stream_tokens),
            "run_docker_tests": bool(run_docker_tests),
            "distributed": bool(use_distributed),
            "worker_id": "",
            "status": "queued",
            "phase": "queued",
            "step_index": 0,
            "step_total": 4,
            "cancel_requested": False,
            "cancel_requested_at": "",
            "cancel_requested_by": "",
            "created_at": now,
            "started_at": "",
            "finished_at": "",
            "updated_at": now,
            "summary": "",
            "error_code": "",
            "error_message": "",
            "ai_review_verdict": "",
            "ai_review_summary": "",
            "review_artifact_sha256": "",
        }
        if repo is not None:
            repo.put_document("worker_job", self._job_key(eid, run_id), eid, job_doc)
        else:
            jpath = _job_file(self.data_dir, eid, run_id)
            jpath.parent.mkdir(parents=True, exist_ok=True)
            with process_file_lock(store._fde_lock_path(jpath)):
                atomic_write_json(jpath, job_doc, ensure_ascii=False, indent=2)

        self._append_event(
            eid,
            run_id,
            {
                "type": "job.queued",
                "phase": "queued",
                "step_index": 0,
                "step_total": 4,
                "title": f"作业已入队（{adapter.capabilities.adapter_id} · 密级 {effective_level}）",
                "detail": f"AC={clean_ac} · 构建员工={builder_agent_id} ({builder_family})",
            },
        )

        validated_patch_edits: list[dict[str, Any]] | None = None
        if patch_edits is not None:
            if isinstance(patch_edits, (str, bytes)) or not isinstance(patch_edits, Sequence):
                raise WorkerRuntimeError("invalid", "patch_edits 必须是编辑对象列表")
            validated_patch_edits = []
            for idx, item in enumerate(patch_edits):
                if not isinstance(item, Mapping):
                    raise WorkerRuntimeError("invalid", f"patch_edits[{idx}] 必须是 JSON 对象")
                validated_patch_edits.append(dict(item))

        if use_distributed and repo is not None:
            if stream_tokens:
                job_doc["stream_tokens"] = False
                job_doc["stream_tokens_note"] = "distributed 跨进程模式下不启用进程内瞬时 Token 流（step/done 经数据库事件表正常推送）"
                self._write_job(eid, run_id, job_doc)
            queue_payload: dict[str, Any] = {
                "run_id": run_id,
                "engagement_id": eid,
                "ac_id": clean_ac,
                "mode": clean_mode,
                "fde_role": clean_role,
                "instruction": clean_instr,
                "workspace": str(ws_path) if ws_path is not None else "",
                "search_query": str(search_query or ""),
                "pinned_agent_id": str(pinned_agent_id or ""),
                "external_receipt": dict(external_receipt) if isinstance(external_receipt, Mapping) else None,
                "auto_ai_review": bool(auto_ai_review),
                "enable_mcp_readonly_tools": bool(enable_mcp_readonly_tools),
                "stream_tokens": False,
                "patch_edits": validated_patch_edits,
                "run_docker_tests": bool(run_docker_tests),
                "docker_runner": str(docker_runner or "unittest"),
                "docker_test_targets": [str(t) for t in docker_test_targets],
                "max_repair_rounds": max(0, min(int(max_repair_rounds), 2)),
                "allow_test_file_edits": bool(allow_test_file_edits),
                "actor": clean_actor,
                "max_steps": int(max_steps),
                "expected_bundle_sha": expected_bundle_sha,
                "effective_data_level": effective_level,
                "builder_agent_id": builder_agent_id,
                "builder_model_family": builder_family,
                "executor": executor,
                "require_local_only": req_local_only,
                "allowed_local_tools": list(allowed_local_tools) if allowed_local_tools is not None else None,
            }
            repo.enqueue_job(eid, "ac_worker", queue_payload, job_id=run_id)
            return job_doc

        token_forwarder: worker_token_stream.ThrottledTokenForwarder | None = None
        if stream_tokens:
            token_forwarder = worker_token_stream.ThrottledTokenForwarder(
                data_dir=self.data_dir,
                engagement_id=eid,
                run_id=run_id,
            )

        spec = worker_spi.WorkerTaskSpec(
            run_id=run_id,
            engagement_id=eid,
            ac_id=clean_ac,
            data_level=effective_level,
            mode=clean_mode,
            fde_role=clean_role,
            builder_agent_id=builder_agent_id,
            builder_model_family=builder_family,
            executor=executor,
            instruction=clean_instr,
            context_sha256=ctx_pack["context_sha256"],
            context_prompt=ctx_pack["prompt"],
            context_bundle=ctx_pack["bundle"],
            workspace=ws_path,
            search_query=search_query,
            max_steps=max_steps,
            external_receipt=external_receipt,
            env=env,
            opener=opener,
            register_pid=lambda pid: self.register_child_pid(run_id, pid),
            require_local_only=req_local_only,
            allowed_local_tools=allowed_local_tools,
            data_dir=self.data_dir,
            enable_mcp_readonly_tools=bool(enable_mcp_readonly_tools),
            stream_tokens=bool(stream_tokens),
            on_token=token_forwarder,
            patch_edits=tuple(patch_edits) if patch_edits else None,
            run_docker_tests=bool(run_docker_tests),
            docker_runner=str(docker_runner or "unittest"),
            docker_test_targets=tuple(str(t) for t in docker_test_targets),
            max_repair_rounds=max(0, min(int(max_repair_rounds), 2)),
            allow_test_file_edits=bool(allow_test_file_edits),
            repo_map_sha256=str(ctx_pack.get("repo_map_sha256") or ""),
        )

        key = self._job_key(eid, run_id)
        cancel_ev = threading.Event()
        with self._lock:
            self._cancel_events[key] = cancel_ev
            fut = self._pool.submit(
                self._execute_job,
                eid,
                run_id,
                adapter,
                spec,
                ctx_pack,
                bool(auto_ai_review),
                clean_actor,
                cancel_ev,
                expected_bundle_sha,
                token_forwarder,
            )
            self._live_futures[key] = fut

        return job_doc

    def _execute_job(
        self,
        eid: str,
        run_id: str,
        adapter: worker_spi.WorkerAdapter,
        spec: worker_spi.WorkerTaskSpec,
        ctx_pack: Mapping[str, Any],
        auto_ai_review: bool,
        actor: str,
        cancel_ev: threading.Event,
        expected_bundle_sha: str = "",
        token_forwarder: worker_token_stream.ThrottledTokenForwarder | None = None,
    ) -> None:
        key = self._job_key(eid, run_id)

        def is_cancelled() -> bool:
            return cancel_ev.is_set() or self._is_cancel_requested(eid, run_id)

        def emit_event(ev: dict[str, Any]) -> None:
            saved = self._append_event(eid, run_id, ev)
            self._update_job(
                eid,
                run_id,
                lambda j: j.update(
                    {
                        "phase": saved.get("phase") or j.get("phase") or "running",
                        "step_index": int(saved.get("step_index") or j.get("step_index") or 0),
                        "step_total": int(saved.get("step_total") or j.get("step_total") or 4),
                    }
                ),
            )

        try:
            if is_cancelled():
                self._mark_cancelled(eid, run_id)
                return

            self._update_job(
                eid,
                run_id,
                lambda j: j.update({"status": "running", "phase": "running", "started_at": _now_iso()}),
            )
            self._append_event(
                eid,
                run_id,
                {
                    "type": "job.started",
                    "phase": "running",
                    "step_index": 1,
                    "step_total": 4,
                    "title": f"开始执行 {spec.ac_id}（{adapter.capabilities.adapter_id}）",
                    "detail": f"执行器={spec.executor}",
                },
            )

            # 排队后启动前二次复核插件挂载版本与 requires_local_only（防排队期间换包/卸包绕过）
            try:
                live_mount = plugin_mount.load_active_mount(self.data_dir, eid)
            except plugin_mount.PluginMountError as exc:
                self._mark_failed(eid, run_id, exc.code, f"启动前复核插件挂载失败：{exc}")
                return
            live_sha = str((live_mount or {}).get("active_bundle_sha256") or "")
            live_req_local = bool(((live_mount or {}).get("snapshot") or {}).get("effective_requires_local_only", False))
            if expected_bundle_sha and live_sha != expected_bundle_sha:
                self._mark_failed(
                    eid,
                    run_id,
                    "plugin_mount_changed",
                    f"排队期间插件挂载快照发生变更（预期 {expected_bundle_sha[:12]} 实际 {live_sha[:12] or 'unmounted'}），已中止执行",
                )
                return
            if live_req_local and adapter.capabilities.adapter_kind == "external_l1":
                self._mark_failed(
                    eid,
                    run_id,
                    "data_level_blocked",
                    "启动前复核命中 requires_local_only=True，拒绝执行 ExternalL1Adapter",
                )
                return

            handle = adapter.start(spec, emit_event=emit_event, is_cancelled=is_cancelled)
            with self._lock:
                self._active_handles[key] = (adapter, handle)

            if handle.status == "cancelled" or is_cancelled():
                self._mark_cancelled(eid, run_id)
                return

            receipt = adapter.collect_receipt(handle)
            rec_status = str(receipt.get("status") or handle.status or "completed")
            if rec_status == "cancelled" or is_cancelled():
                self._mark_cancelled(eid, run_id)
                return

            # 原子门禁（Claude #1）：落盘产物与 ac_run 前在作业锁内确认未被取消，防取消后遗留可晋升产物
            cancelled_before_commit = False

            def _check_before_commit(j: dict[str, Any]) -> None:
                nonlocal cancelled_before_commit
                if j.get("cancel_requested") or cancel_ev.is_set() or j.get("status") in TERMINAL_JOB_STATES:
                    cancelled_before_commit = True
                    if j.get("status") not in TERMINAL_JOB_STATES:
                        j["status"] = "cancelled"
                        j["phase"] = "cancelled"
                        j["cancel_requested"] = True
                        j["finished_at"] = _now_iso()
                    return
                j["phase"] = "committing_artifact"

            self._update_job(
                eid,
                run_id,
                _check_before_commit,
                pre_commit_event=lambda j: (
                    {
                        "type": "job.cancelled",
                        "phase": "cancelled",
                        "title": "作业已按请求取消",
                        "detail": "未写入可晋升 Evidence 产物，可一键重试",
                    }
                    if cancelled_before_commit and j.get("status") == "cancelled"
                    else None
                ),
            )
            if cancelled_before_commit:
                return

            eng_dir = store.engagement_dir(self.data_dir, eid)
            raw_summary_text = str(receipt.get("summary") or "")
            if spec.mode == "local_readonly_loop":
                findings = ac_worker._parse_three_state_from_text(str(receipt.get("raw_output") or ""))
            else:
                findings = receipt.get("findings") or {"facts_cited": [], "assumptions": [], "open_questions": []}
            facts_list = [str(x) for x in list(findings.get("facts_cited") or [])[:20]]
            assump_list = [str(x) for x in list(findings.get("assumptions") or [])[:20]]
            open_q_list = [str(x) for x in list(findings.get("open_questions") or [])[:20]]

            # v3.6.0（DSH 红队 #5）：异步作业主入口与同步派单对齐，对 external_cli_receipt 与 local_readonly_loop 产出统一过执行层防注入
            from . import edge_bridge as fde_edge_bridge

            if spec.mode == "external_cli_receipt":
                combined_ext = "\n".join([raw_summary_text, *facts_list, *assump_list, *open_q_list])
                ext_guard = fde_edge_bridge.scan_and_neutralize_text(combined_ext, source="ac_worker", record_metric=True)
                if ext_guard["injection_guard"].get("verdict") == "blocked_sanitized":
                    raw_summary_text = fde_edge_bridge.neutralize_high_risk_text(raw_summary_text)
                    facts_list = [fde_edge_bridge.neutralize_high_risk_text(x) for x in facts_list]
                    assump_list = [fde_edge_bridge.neutralize_high_risk_text(x) for x in assump_list]
                    open_q_list = [fde_edge_bridge.neutralize_high_risk_text(x) for x in open_q_list]
                artifact_ref = str(receipt.get("artifact_ref") or "")
                artifact_sha = str(receipt.get("artifact_sha256") or "")
                artifact_verification = str(receipt.get("artifact_verification") or "declared_external_unverified")
            else:
                artifact_ref = f"{ac_worker.AC_RUNS_DIR}/{run_id}.artifact.md"
                artifact_content = str(receipt.get("artifact_content") or "")
                if spec.mode in ("local_readonly_loop", "local_patch_proposal"):
                    art_guard = fde_edge_bridge.scan_and_neutralize_text(
                        artifact_content,
                        source="ac_worker",
                        record_metric=True,
                    )
                    if art_guard["injection_guard"].get("verdict") == "blocked_sanitized":
                        artifact_content = str(art_guard["text"])
                        raw_summary_text = fde_edge_bridge.neutralize_high_risk_text(raw_summary_text)
                        facts_list = [fde_edge_bridge.neutralize_high_risk_text(x) for x in facts_list]
                        assump_list = [fde_edge_bridge.neutralize_high_risk_text(x) for x in assump_list]
                        open_q_list = [fde_edge_bridge.neutralize_high_risk_text(x) for x in open_q_list]
                blob_meta = state_io.put_verified_blob(
                    self.data_dir,
                    blob_namespace=ac_worker.AC_ARTIFACT_BLOB_NS,
                    blob_key=ac_worker._artifact_blob_key(eid, artifact_ref),
                    raw_bytes=artifact_content.encode("utf-8"),
                    file_path=eng_dir / artifact_ref,
                    content_type="text/markdown; charset=utf-8",
                )
                artifact_sha = str(blob_meta["sha256"])
                artifact_verification = str(receipt.get("artifact_verification") or "local_disk_hashed")

            patch_proposal_meta: dict[str, Any] | None = None
            raw_patch_meta = receipt.get("patch_proposal")
            raw_patch_diff = str(receipt.get("patch_diff") or "")
            if isinstance(raw_patch_meta, Mapping) and raw_patch_diff:
                p_rel = str(raw_patch_meta.get("patch_ref") or f"{ac_worker.AC_RUNS_DIR}/{run_id}.patch.diff")
                p_blob = state_io.put_verified_blob(
                    self.data_dir,
                    blob_namespace=ac_worker.AC_ARTIFACT_BLOB_NS,
                    blob_key=ac_worker._artifact_blob_key(eid, p_rel),
                    raw_bytes=raw_patch_diff.encode("utf-8"),
                    file_path=eng_dir / p_rel,
                    content_type="text/x-diff; charset=utf-8",
                )
                patch_proposal_meta = dict(raw_patch_meta)
                patch_proposal_meta["patch_ref"] = p_rel
                patch_proposal_meta["patch_sha256"] = str(p_blob["sha256"])

            context_seeded = {
                "facts_count": len(ctx_pack["bundle"].get("active_business_facts") or []),
                "assumptions_count": len(ctx_pack["bundle"].get("open_assumptions") or []),
                "open_questions_count": len(ctx_pack["bundle"].get("open_questions") or []),
            }
            record: dict[str, Any] = {
                "schema_version": ac_worker.SCHEMA_VERSION,
                "run_id": run_id,
                "engagement_id": eid,
                "ac_id": spec.ac_id,
                "mode": spec.mode,
                "effective_data_level": spec.data_level,
                "fde_role": spec.fde_role,
                "builder_agent_id": spec.builder_agent_id,
                "builder_model_family": spec.builder_model_family,
                "executor": spec.executor,
                "dispatched_by": actor,
                "dispatched_at": _now_iso(),
                "instruction": spec.instruction,
                "context_sha256": spec.context_sha256,
                "context_seeded": context_seeded,
                "status": "completed" if rec_status == "completed" else "failed",
                "summary": raw_summary_text,
                "artifact_ref": artifact_ref,
                "artifact_sha256": artifact_sha,
                "artifact_verification": artifact_verification,
                "findings": {
                    "facts_cited": facts_list,
                    "assumptions": assump_list,
                    "open_questions": open_q_list,
                },
                "tool_trace": list(receipt.get("tool_trace") or [])[:30],
                "review": None,
                "promoted_evidence_id": "",
            }
            if expected_bundle_sha:
                record["binding_schema_version"] = "2.2"
                record["execution_bundle_sha256"] = expected_bundle_sha
            if patch_proposal_meta is not None:
                record["patch_proposal"] = patch_proposal_meta
            ac_worker.persist_ac_run_record(self.data_dir, eid, record)

            if record["status"] != "completed":
                self._mark_failed(eid, run_id, "execution_failed", record["summary"] or "AI 员工执行失败")
                return

            ai_verdict = ""
            ai_summary = ""
            ai_sha = ""
            if auto_ai_review and not is_cancelled():
                self._append_event(
                    eid,
                    run_id,
                    {
                        "type": "review.ai_started",
                        "phase": "cross_family_ai_review",
                        "step_index": 4,
                        "step_total": 4,
                        "title": "启动跨模型家族只读 AI 实审",
                        "detail": f"回避构建家族 {spec.builder_model_family}",
                    },
                )
                try:
                    ai_res = ac_worker.run_cross_family_ai_review(
                        self.data_dir,
                        eid,
                        run_id,
                        actor=actor,
                        env=spec.env,
                        opener=spec.opener,
                    )
                    ai_rev = ai_res["ai_review"]
                    ai_verdict = str(ai_rev.get("verdict") or "")
                    ai_summary = str(ai_rev.get("summary") or "")
                    ai_sha = str(ai_rev.get("review_artifact_sha256") or "")
                    self._append_event(
                        eid,
                        run_id,
                        {
                            "type": "review.ai_completed",
                            "phase": "cross_family_ai_review",
                            "step_index": 4,
                            "step_total": 4,
                            "title": f"跨家族 AI 实审完成（{ai_verdict}）",
                            "detail": ai_summary,
                            "output_slice": f"review_artifact_sha256={ai_sha[:12]}…",
                        },
                    )
                except ac_worker.AcWorkerError as exc:
                    self._append_event(
                        eid,
                        run_id,
                        {
                            "type": "review.ai_skipped",
                            "phase": "cross_family_ai_review",
                            "step_index": 4,
                            "step_total": 4,
                            "title": f"自动跨家族 AI 实审未通过或未就绪（{exc.code}）",
                            "detail": str(exc),
                        },
                    )

            if is_cancelled():
                self._mark_cancelled(eid, run_id)
                return

            # 原子终态判定（Claude #1）：在作业文件锁内最后复核 cancel_requested，杜绝 awaiting_review + cancel_requested=true 分裂
            final_cancelled = False

            def _commit_final(j: dict[str, Any]) -> None:
                nonlocal final_cancelled
                if j.get("cancel_requested") or cancel_ev.is_set() or j.get("status") in TERMINAL_JOB_STATES:
                    final_cancelled = True
                    if j.get("status") not in TERMINAL_JOB_STATES:
                        j["status"] = "cancelled"
                        j["phase"] = "cancelled"
                        j["cancel_requested"] = True
                        j["finished_at"] = _now_iso()
                    return
                j.update(
                    {
                        "status": "awaiting_review",
                        "phase": "awaiting_review",
                        "step_index": 4,
                        "step_total": 4,
                        "finished_at": _now_iso(),
                        "summary": record["summary"],
                        "ai_review_verdict": ai_verdict,
                        "ai_review_summary": ai_summary,
                        "review_artifact_sha256": ai_sha,
                    }
                )

            self._update_job(
                eid,
                run_id,
                _commit_final,
                pre_commit_event=lambda _j: (
                    {
                        "type": "job.cancelled",
                        "phase": "cancelled",
                        "title": "作业已按请求取消",
                        "detail": "未写入可晋升 Evidence 产物，可一键重试",
                    }
                    if final_cancelled
                    else {
                        "type": "job.awaiting_review",
                        "phase": "awaiting_review",
                        "step_index": 4,
                        "step_total": 4,
                        "title": "执行完成，等待独立人类复核人拍板",
                        "detail": record["summary"],
                    }
                ),
            )
            if final_cancelled:
                self._mark_ac_run_cancelled(eid, run_id)
        except (worker_spi.WorkerSpiError, ac_worker.AcWorkerError, WorkerRuntimeError) as exc:
            ac_worker.persist_failed_patch_run(self.data_dir, eid, run_id, spec, exc, actor=actor)
            code = getattr(exc, "code", "worker_error")
            self._mark_failed(eid, run_id, str(code), str(exc))
        except Exception as exc:  # noqa: BLE001 - 后台线程兜底，绝不让异常静默消失
            self._mark_failed(eid, run_id, "internal_error", f"{type(exc).__name__}: {exc}")
        finally:
            if token_forwarder is not None:
                token_forwarder.close()
            with self._lock:
                self._active_handles.pop(key, None)
                self._active_pids.pop(run_id, None)
                self._live_futures.pop(key, None)
            with self._cond:
                self._cond.notify_all()

    def _mark_ac_run_cancelled(self, eid: str, run_id: str) -> None:
        """若取消落在产物已落盘之后，强制将未复核的 ac_run 记录降级为 cancelled，阻断复核与晋升。"""
        run_file = ac_worker._run_path(self.data_dir, eid, run_id)
        try:
            with process_file_lock(store._fde_lock_path(run_file)):
                record = state_io.read_json_doc(
                    self.data_dir,
                    namespace="ac_run_doc",
                    doc_key=f"{eid}:{run_id}",
                    file_path=run_file,
                )
                if not isinstance(record, dict):
                    return
                if record.get("review") or record.get("promoted_evidence_id"):
                    return
                if record.get("status") == "cancelled":
                    return
                record["status"] = "cancelled"
                record["execution_sha256"] = ac_worker._canonical_sha256(ac_worker._execution_core(record))
                state_io.write_json_doc(
                    self.data_dir,
                    namespace="ac_run_doc",
                    doc_key=f"{eid}:{run_id}",
                    engagement_id=eid,
                    file_path=run_file,
                    payload=record,
                    ensure_ascii=False,
                    indent=2,
                )
        except (OSError, ValueError, state_io.StateIoError) as exc:
            _LOGGER.warning(
                "取消作业同步更新 ac_run 失败 eid=%s run_id=%s err=%s",
                eid,
                run_id,
                type(exc).__name__,
            )

    def _mark_cancelled(self, eid: str, run_id: str) -> None:
        already_terminal = False

        def _apply(j: dict[str, Any]) -> None:
            nonlocal already_terminal
            if j.get("status") in TERMINAL_JOB_STATES:
                already_terminal = True
                return
            j["status"] = "cancelled"
            j["phase"] = "cancelled"
            j["cancel_requested"] = True
            j["finished_at"] = _now_iso()

        self._update_job(
            eid,
            run_id,
            _apply,
            pre_commit_event=lambda _j: (
                None
                if already_terminal
                else {
                    "type": "job.cancelled",
                    "phase": "cancelled",
                    "title": "作业已按请求取消",
                    "detail": "未写入可晋升 Evidence 产物，可一键重试",
                }
            ),
        )
        self._mark_ac_run_cancelled(eid, run_id)

    def _mark_failed(self, eid: str, run_id: str, code: str, message: str) -> None:
        safe_msg = worker_spi.sanitize_slice(message, max_len=500)
        self._update_job(
            eid,
            run_id,
            lambda j: j.update(
                {
                    "status": "failed",
                    "phase": "failed",
                    "finished_at": _now_iso(),
                    "error_code": str(code)[:64],
                    "error_message": safe_msg,
                }
            ),
            pre_commit_event=lambda _j: {
                "type": "job.failed",
                "phase": "failed",
                "title": f"作业执行失败（{code}）",
                "detail": safe_msg,
            },
        )

    def cancel_job(
        self,
        engagement_id: str,
        run_id: str,
        *,
        actor: str = "fde@local",
    ) -> dict[str, Any]:
        """幂等取消异步作业（持久化 cancel_requested + 触发取消事件 + 终止派生进程树）。"""
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        repo = self._ha_repo()
        if repo is not None:
            if repo.get_document("worker_job", self._job_key(eid, run_id)) is None:
                raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")
        else:
            jpath = _job_file(self.data_dir, eid, run_id)
            if not jpath.is_file():
                raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")

        clean_actor = ac_worker._clean_str(actor, "actor", required=False, max_len=160) or "fde@local"
        already_cancelled = False
        transitioned_now = False

        def _apply(j: dict[str, Any]) -> None:
            nonlocal already_cancelled, transitioned_now
            cur_status = str(j.get("status") or "")
            if cur_status in TERMINAL_JOB_STATES or j.get("cancel_requested"):
                already_cancelled = True
                return
            j["cancel_requested"] = True
            j["cancel_requested_at"] = _now_iso()
            j["cancel_requested_by"] = clean_actor
            if cur_status == "queued":
                j["status"] = "cancelled"
                j["phase"] = "cancelled"
                j["finished_at"] = j["cancel_requested_at"]
                transitioned_now = True

        def _cancel_event(j: dict[str, Any]) -> Mapping[str, Any] | None:
            if transitioned_now:
                return {
                    "type": "job.cancelled",
                    "phase": "cancelled",
                    "title": "排队作业已取消",
                    "detail": f"操作人：{clean_actor}",
                }
            if not already_cancelled:
                return {
                    "type": "job.cancel_requested",
                    "phase": str(j.get("phase") or "running"),
                    "title": "已收到取消指令，正在安全收口",
                    "detail": f"操作人：{clean_actor}",
                }
            return None

        job = self._update_job(eid, run_id, _apply, pre_commit_event=_cancel_event)
        # Active-Active 跨 Pod 取消：同步置位 bandi_distributed_jobs.cancel_requested 并唤醒远端 Pod
        if repo is not None:
            from .pg_repository import HaStorageError

            try:
                repo.request_cancel_job(run_id)
            except HaStorageError as exc:
                if exc.code != "not_found":
                    _LOGGER.warning("分布式队列取消同步异常 run_id=%s code=%s", run_id, exc.code)
        key = self._job_key(eid, run_id)
        with self._lock:
            ev = self._cancel_events.get(key)
            if ev is not None:
                ev.set()
            pair = self._active_handles.get(key)
            pids = list(self._active_pids.get(run_id) or [])
        if pair is not None:
            adapter, handle = pair
            adapter.cancel(handle)
        for pid in pids:
            terminate_process_tree(pid)

        return {"job": job, "idempotent": already_cancelled}

    def get_job(self, engagement_id: str, run_id: str) -> dict[str, Any]:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        repo = self._ha_repo()
        if repo is not None:
            job = repo.get_document("worker_job", self._job_key(eid, run_id))
            if job is None:
                raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")
            return job
        jpath = _job_file(self.data_dir, eid, run_id)
        job = self._read_job_locked(jpath)
        if job is None:
            raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")
        return job

    def list_jobs(self, engagement_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        repo = self._ha_repo()
        if repo is not None:
            jobs = [doc for _k, doc in repo.list_documents("worker_job", engagement_id=eid)]
            jobs.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
            return jobs[: max(1, min(limit, 100))]
        runs_dir = ac_worker._ac_runs_dir(self.data_dir, eid)
        if not runs_dir.is_dir():
            return []
        jobs = []
        for jpath in sorted(runs_dir.glob("*.job.json")):
            job = self._read_job_locked(jpath)
            if job is not None:
                jobs.append(job)
        jobs.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return jobs[: max(1, min(limit, 100))]

    def poll_job_events(
        self,
        engagement_id: str,
        run_id: str,
        *,
        after_seq: int = 0,
        wait_ms: int = 0,
        draining_fn: Callable[[], bool] | None = None,
        drain_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """有界游标短长轮询（wait_ms 硬上限 4000ms；server.draining 触发时 ≤50ms 立刻返回）。"""
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        repo = self._ha_repo()
        jpath = _job_file(self.data_dir, eid, run_id)
        ev_path = _events_file(self.data_dir, eid, run_id)
        if repo is not None:
            if repo.get_document("worker_job", self._job_key(eid, run_id)) is None:
                raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")
        elif not jpath.is_file():
            raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")

        cursor = max(0, int(after_seq))
        bounded_wait_ms = max(0, min(int(wait_ms), MAX_POLL_WAIT_MS))
        deadline = time.monotonic() + (bounded_wait_ms / 1000.0)

        def is_draining() -> bool:
            if drain_event is not None and drain_event.is_set():
                return True
            if draining_fn is not None and draining_fn():
                return True
            return self._shutdown

        while True:
            if repo is not None:
                job = repo.get_document("worker_job", self._job_key(eid, run_id))
                events, next_seq = repo.read_run_events_after(eid, run_id, after_seq=cursor)
            else:
                job = self._read_job_locked(jpath)
                events, next_seq = self._read_events_after(ev_path, cursor)
            if job is None:
                raise WorkerRuntimeError("not_found", f"异步作业不存在：{run_id}")
            draining = is_draining()
            terminal = str(job.get("status") or "") in TERMINAL_JOB_STATES
            remaining = deadline - time.monotonic()
            if events or terminal or draining or remaining <= 0:
                return {
                    "job": job,
                    "events": events,
                    "after_seq": cursor,
                    "next_seq": next_seq,
                    "terminal": terminal,
                    "draining": draining,
                }
            # 短时间切片等待（≤ 25ms），保证收到 drain 信号时 50ms 内秒退
            slice_s = min(remaining, 0.025)
            with self._cond:
                self._cond.wait(timeout=slice_s)

    def wait_for_job(self, engagement_id: str, run_id: str, *, timeout_s: float = 15.0) -> dict[str, Any]:
        """测试与 CLI 辅助：阻塞等待指定作业进入终态（有超时上限）。"""
        deadline = time.monotonic() + max(0.1, float(timeout_s))
        while time.monotonic() < deadline:
            job = self.get_job(engagement_id, run_id)
            if str(job.get("status") or "") in TERMINAL_JOB_STATES:
                return job
            with self._cond:
                self._cond.wait(timeout=0.05)
        return self.get_job(engagement_id, run_id)

    def distributed_queue_status(self) -> dict[str, Any]:
        """返回分布式队列与瞬时 Token 推送缓冲遥测摘要（供 /api/fde/system/ha-status 消费）。"""
        return worker_dag.build_distributed_worker_status(self.data_dir, self)

    def reclaim_distributed_leases(self, *, now_iso: str = "") -> list[str]:
        """回收宕机 Pod 遗留的过期租约作业（标记为 interrupted，严格遵守 R4 绝不自动重跑）。"""
        return worker_distributed.reclaim_distributed_leases(self, now_iso=now_iso)

    def claim_and_execute_next_job(
        self,
        *,
        worker_id: str = "",
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_interval_s: float | None = None,
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
    ) -> dict[str, Any] | None:
        """从 Active-Active `bandi_distributed_jobs` 原子认领并执行 1 条作业（SKIP LOCKED 零双领）。"""
        return worker_distributed.claim_and_execute_next_job(
            self,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            heartbeat_interval_s=heartbeat_interval_s,
            env=env,
            opener=opener,
        )

    def _run_claimed_distributed_job(
        self,
        repo: Any,
        claimed: Mapping[str, Any],
        *,
        worker_id: str,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_interval_s: float | None = None,
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
    ) -> dict[str, Any]:
        return worker_distributed.run_claimed_distributed_job(
            self,
            repo,
            claimed,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            heartbeat_interval_s=heartbeat_interval_s,
            env=env,
            opener=opener,
        )

    def start_distributed_poller(
        self,
        *,
        worker_id: str = "",
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_interval_s: float | None = None,
        poll_timeout_s: float = 1.0,
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
    ) -> str:
        """启动基于 EventBroker + SKIP LOCKED 的后台分布式拉取器（跨 Pod 零双领、空闲零轮询风暴）。"""
        return worker_distributed.start_distributed_poller(
            self,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            heartbeat_interval_s=heartbeat_interval_s,
            poll_timeout_s=poll_timeout_s,
            env=env,
            opener=opener,
        )

    def stop_distributed_poller(self, *, timeout_s: float = 2.0) -> None:
        worker_distributed.stop_distributed_poller(self, timeout_s=timeout_s)

    def start_ac_batch_jobs(
        self,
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
        """批量/DAG 并行派发多个 AC 作业（委托 worker_dag 拓扑调度）。"""
        return worker_dag.start_ac_batch_dag(
            self,
            engagement_id,
            ac_ids=ac_ids,
            depends_on=depends_on,
            mode=mode,
            fde_role=fde_role,
            instruction=instruction,
            workspace=workspace,
            search_query=search_query,
            pinned_agent_id=pinned_agent_id,
            auto_ai_review=auto_ai_review,
            actor=actor,
            max_steps=max_steps,
            max_concurrency=max_concurrency,
            enable_mcp_readonly_tools=enable_mcp_readonly_tools,
            stream_tokens=stream_tokens,
            run_docker_tests=run_docker_tests,
            docker_runner=docker_runner,
            docker_test_targets=docker_test_targets,
            max_repair_rounds=max_repair_rounds,
            allow_test_file_edits=allow_test_file_edits,
            env=env,
            opener=opener,
            distributed=distributed,
        )

    def wait_for_batch(self, batch_id: str, *, timeout_s: float = 30.0) -> dict[str, Any]:
        """阻塞等待批量/DAG 作业全部进入终态（供测试与编排使用）。"""
        return worker_dag.wait_for_batch_dag(self, batch_id, timeout_s=timeout_s)

    def shutdown(self, *, wait: bool = False) -> None:
        self._poller_stop.set()
        with self._lock:
            self._shutdown = True
            for ev in self._cancel_events.values():
                ev.set()
        with self._cond:
            self._cond.notify_all()
        with self._batch_cond:
            self._batch_cond.notify_all()
        self.stop_distributed_poller(timeout_s=1.0)
        self._pool.shutdown(wait=wait, cancel_futures=False)


__all__ = [
    "WORKER_MAX_WORKERS_ENV",
    "WORKER_DISTRIBUTED_ENV",
    "DEFAULT_WORKER_MAX_WORKERS",
    "DEFAULT_LEASE_SECONDS",
    "MAX_POLL_WAIT_MS",
    "TERMINAL_JOB_STATES",
    "ACTIVE_JOB_STATES",
    "WorkerRuntimeError",
    "WorkerRuntime",
    "compute_ac_dag_layers",
    "resolve_worker_max_workers",
    "terminate_process_tree",
]
