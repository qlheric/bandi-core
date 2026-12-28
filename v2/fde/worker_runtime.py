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

from . import ac_worker, dispatch_bridge, plugin_mount, state_io, store, worker_spi
from .fs_lock import atomic_write_json, atomic_write_text, process_file_lock

WORKER_MAX_WORKERS_ENV = "BANDI_WORKER_MAX_WORKERS"
DEFAULT_WORKER_MAX_WORKERS = 4
MIN_WORKER_MAX_WORKERS = 1
MAX_WORKER_MAX_WORKERS = 16
MAX_POLL_WAIT_MS = 4000
TERMINAL_JOB_STATES: frozenset[str] = frozenset({"awaiting_review", "completed", "failed", "cancelled", "interrupted"})
ACTIVE_JOB_STATES: frozenset[str] = frozenset({"queued", "running"})
_LOGGER = logging.getLogger(__name__)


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
    """安全终止作业衍生的子进程树（Windows taskkill /T /F；POSIX 仅在子进程拥有独立 PGID 时 killpg，严禁误杀本进程组）。"""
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
            # 目标进程可能已先行退出
            return
        return
    try:
        target_pgid = os.getpgid(pid)
        self_pgid = os.getpgrp()
        # 若子进程未独立建组（target_pgid == self_pgid），严禁 killpg 误杀当前服务/CI Runner 整个进程组！
        if target_pgid > 1 and target_pgid != self_pgid:
            os.killpg(target_pgid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            # 进程已结束，忽略清理竞态
            return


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
        """读取作业状态文件；对 Windows NTFS 下 os.replace 瞬时共享冲突做有界退避重试，避免误判 404。"""
        for attempt in range(8):
            try:
                parsed = json.loads(job_path.read_text(encoding="utf-8"))
                return parsed if isinstance(parsed, dict) else None
            except FileNotFoundError:
                return None
            except PermissionError:
                if attempt < 7:
                    time.sleep(0.005 * (attempt + 1))
                    continue
                return None
            except (OSError, ValueError):
                if attempt < 3 and job_path.is_file():
                    time.sleep(0.005)
                    continue
                return None
        return None

    def _read_job_locked(self, job_path: Path) -> dict[str, Any] | None:
        """持同文件跨进程锁读取已存在的作业状态文件，彻底消除与 atomic_write_json 的读写竞态。"""
        if not job_path.is_file():
            return None
        with process_file_lock(store._fde_lock_path(job_path)):
            return self._read_job_unlocked(job_path)

    def _read_events_after(self, ev_path: Path, after_seq: int) -> tuple[list[dict[str, Any]], int]:
        if not ev_path.is_file():
            return [], after_seq
        events_out: list[dict[str, Any]] = []
        last_seq = after_seq
        lines: list[str] = []
        for attempt in range(6):
            try:
                lines = ev_path.read_text(encoding="utf-8").splitlines()
                break
            except FileNotFoundError:
                return [], after_seq
            except PermissionError:
                if attempt < 5:
                    time.sleep(0.005 * (attempt + 1))
                    continue
                return [], after_seq
            except OSError:
                return [], after_seq
        for raw in lines:
            text = raw.strip()
            if not text:
                continue
            try:
                item = json.loads(text)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            seq = int(item.get("seq") or 0)
            if seq > last_seq:
                last_seq = seq
            if seq > after_seq:
                events_out.append(item)
        return events_out, last_seq

    def _append_event(
        self,
        engagement_id: str,
        run_id: str,
        payload: Mapping[str, Any],
        *,
        notify: bool = True,
    ) -> dict[str, Any]:
        repo = self._ha_repo()
        base_event: dict[str, Any] = {
            "ts": _now_iso(),
            "run_id": run_id,
            "engagement_id": engagement_id,
            "type": str(payload.get("type") or "step.progress"),
            "phase": str(payload.get("phase") or ""),
            "step_index": int(payload.get("step_index") or 0),
            "step_total": int(payload.get("step_total") or 4),
            "title": worker_spi.sanitize_slice(str(payload.get("title") or ""), max_len=240),
            "detail": worker_spi.sanitize_slice(str(payload.get("detail") or ""), max_len=400),
        }
        if payload.get("tool"):
            base_event["tool"] = str(payload.get("tool"))[:64]
        if payload.get("output_slice"):
            base_event["output_slice"] = worker_spi.sanitize_slice(str(payload.get("output_slice")), max_len=600)

        if repo is not None:
            event = repo.append_run_event(engagement_id, run_id, base_event)
            if notify:
                with self._cond:
                    self._cond.notify_all()
            return event

        ev_path = _events_file(self.data_dir, engagement_id, run_id)
        ev_path.parent.mkdir(parents=True, exist_ok=True)
        cache_key = (engagement_id, run_id)
        with process_file_lock(store._fde_lock_path(ev_path)):
            with self._lock:
                cached_seq = self._run_seq_cache.get(cache_key)
            if cached_seq is not None and ev_path.is_file():
                next_seq = cached_seq + 1
            else:
                next_seq = 1
                if ev_path.is_file():
                    try:
                        # 仅读取文件尾部窗口恢复末行 seq，消除 O(M²) 整文件重读
                        with ev_path.open("rb") as rfh:
                            rfh.seek(0, os.SEEK_END)
                            size = rfh.tell()
                            tail_bytes = min(size, 4096)
                            if tail_bytes > 0:
                                rfh.seek(size - tail_bytes, os.SEEK_SET)
                                tail = rfh.read(tail_bytes).decode("utf-8", errors="ignore")
                                lines = [ln for ln in tail.splitlines() if ln.strip()]
                                if lines:
                                    last = json.loads(lines[-1])
                                    if isinstance(last, dict) and last.get("seq") is not None:
                                        next_seq = int(last["seq"]) + 1
                    except (OSError, ValueError):
                        try:
                            existing = [ln for ln in ev_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
                            if existing:
                                last = json.loads(existing[-1])
                                next_seq = int(last.get("seq") or len(existing)) + 1
                        except (OSError, ValueError):
                            next_seq = 1
            event = {"seq": next_seq, **base_event}
            with ev_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
            with self._lock:
                self._run_seq_cache[cache_key] = next_seq
        if notify:
            with self._cond:
                self._cond.notify_all()
        return event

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
        recovered: list[dict[str, Any]] = []
        repo = self._ha_repo()
        if repo is not None:
            from .pg_repository import HaStorageError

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
                with self._lock:
                    fut = self._live_futures.get(doc_key)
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
                self._append_event(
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
        eng_root = self.data_dir / "fde" / "engagements"
        if not eng_root.is_dir():
            return recovered
        if engagement_id:
            eid = store.validate_safe_id(engagement_id, "engagement_id")
            eng_dirs = [store.engagement_dir(self.data_dir, eid)]
        else:
            eng_dirs = [p for p in sorted(eng_root.iterdir()) if p.is_dir()]

        for ed in eng_dirs:
            runs_dir = ed / ac_worker.AC_RUNS_DIR
            if not runs_dir.is_dir():
                continue
            eid = ed.name
            for jpath in sorted(runs_dir.glob("*.job.json")):
                with process_file_lock(store._fde_lock_path(jpath)):
                    job = self._read_job_unlocked(jpath)
                    if not job:
                        continue
                    rid = str(job.get("run_id") or "")
                    status = str(job.get("status") or "")
                    if status not in ACTIVE_JOB_STATES or not rid:
                        continue
                    key = self._job_key(eid, rid)
                    with self._lock:
                        fut = self._live_futures.get(key)
                        if fut is not None and not fut.done():
                            continue
                    job["status"] = "interrupted"
                    job["finished_at"] = _now_iso()
                    job["updated_at"] = job["finished_at"]
                    job["error_code"] = "server_restarted"
                    job["error_message"] = "服务重启检测到未完成孤儿作业，已标记为 interrupted，可一键重试"
                    atomic_write_json(jpath, job, ensure_ascii=False, indent=2)
                self._append_event(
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
        env: Mapping[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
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

        try:
            ctx_pack = ac_worker.build_ac_context_bundle(self.data_dir, engagement_id, ac_id)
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

        ws_path: Path | None = None
        if workspace is not None and str(workspace).strip():
            ws_path = Path(workspace)
            if not ws_path.is_dir():
                raise WorkerRuntimeError("not_found", f"workspace 目录不存在：{ws_path.name}")
        elif clean_mode == "local_readonly_loop":
            raise WorkerRuntimeError("invalid", "local_readonly_loop 必须提供合法只读 workspace 目录")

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
        repo = self._ha_repo()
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
                if spec.mode == "local_readonly_loop":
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
            code = getattr(exc, "code", "worker_error")
            self._mark_failed(eid, run_id, str(code), str(exc))
        except Exception as exc:  # noqa: BLE001 - 后台线程兜底，绝不让异常静默消失
            self._mark_failed(eid, run_id, "internal_error", f"{type(exc).__name__}: {exc}")
        finally:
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

    def shutdown(self, *, wait: bool = False) -> None:
        with self._lock:
            self._shutdown = True
            for ev in self._cancel_events.values():
                ev.set()
        with self._cond:
            self._cond.notify_all()
        self._pool.shutdown(wait=wait, cancel_futures=False)


__all__ = [
    "WORKER_MAX_WORKERS_ENV",
    "DEFAULT_WORKER_MAX_WORKERS",
    "MAX_POLL_WAIT_MS",
    "TERMINAL_JOB_STATES",
    "ACTIVE_JOB_STATES",
    "WorkerRuntimeError",
    "WorkerRuntime",
    "resolve_worker_max_workers",
    "terminate_process_tree",
]
