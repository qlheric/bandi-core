"""持久化 FDE 通用派单作业队列（v4.5.1 从 http_app.py 抽离并消除未登记幽灵池）。

设计边界：
- 严守 64 域 `PERSISTENT_STATE_REGISTRY` 单源登记：使用已登记的 `worker_job` 命名空间
  （`doc_key = f"dispatch:{job_id}"`）进行 File-First + PG16 HA 双模持久化，彻底废除
  `http_app.py` 进程内未登记 `_dispatch_jobs` 幽灵字典与未登记 `"dispatch_job"` 命名空间；
- 保留有界 8 线程 `ThreadPoolExecutor` 与并发上限背压（满载返回 `None` 触发 HTTP 429）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from . import state_io

_LOGGER = logging.getLogger(__name__)
DISPATCH_JOBS_SUBDIR = "dispatch-jobs"


class FdeDispatchQueue:
    """持久化有界 FDE 派单队列（File-First + HA `worker_job` 命名空间）。"""

    def __init__(self, data_dir: Path, *, max_jobs: int = 64, max_workers: int = 8) -> None:
        self._data_dir = Path(data_dir)
        self._max_jobs = max(1, int(max_jobs))
        self._max_workers = max(1, int(max_workers))
        self._lock = threading.Lock()
        self._active_ids: set[str] = set()
        self._pool: ThreadPoolExecutor | None = None

    @property
    def pool(self) -> ThreadPoolExecutor | None:
        with self._lock:
            return self._pool

    def _job_file(self, job_id: str) -> Path:
        return self._data_dir / "fde" / DISPATCH_JOBS_SUBDIR / f"{job_id}.json"

    def _save(self, record: Mapping[str, Any]) -> None:
        job_id = str(record["job_id"])
        eid = str(record.get("engagement_id") or "__global__")
        try:
            state_io.write_json_doc(
                self._data_dir,
                namespace="worker_job",
                doc_key=f"dispatch:{job_id}",
                engagement_id=eid,
                file_path=self._job_file(job_id),
                payload=dict(record),
            )
        except Exception as exc:  # noqa: BLE001 - 持久化失败必须留痕告警
            _LOGGER.warning("worker_job(dispatch) 持久化失败 job_id=%s err=%s", job_id, type(exc).__name__)

    def get(self, job_id: str) -> dict[str, Any] | None:
        clean_id = str(job_id or "").strip()
        if not clean_id or "/" in clean_id or "\\" in clean_id or ".." in clean_id:
            return None
        from . import pg_schema as fde_pg_schema_mod

        try:
            doc = state_io.read_json_doc(
                self._data_dir,
                namespace="worker_job",
                doc_key=f"dispatch:{clean_id}",
                file_path=self._job_file(clean_id),
            )
            return dict(doc) if isinstance(doc, dict) else None
        except fde_pg_schema_mod.HaStorageError:
            _LOGGER.warning("worker_job(dispatch) HA 查询异常 job_id=%s", clean_id)
            raise
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("worker_job(dispatch) 查询失败 job_id=%s err=%s", clean_id, type(exc).__name__)
            return None

    def submit(
        self,
        job_spec: Mapping[str, Any],
        *,
        blocker_fn: Callable[[Mapping[str, Any]], str],
        worker_fn_factory: Callable[[str, str | None], Callable[[str], Any]],
        workspace_fn: Callable[[Mapping[str, Any]], Any] | None = None,
    ) -> dict[str, Any] | None:
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        record: dict[str, Any] = {
            **dict(job_spec),
            "job_id": job_id,
            "status": "queued",
            "created_at": time.time(),
            "finished_at": None,
            "output": "",
            "error": "",
        }
        max_active = max(1, min(self._max_jobs, 16))
        with self._lock:
            if len(self._active_ids) >= max_active:
                return None
            self._active_ids.add(job_id)
            if self._pool is None:
                self._pool = ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix="fde-dispatch",
                )
            pool = self._pool
        self._save(record)

        def _run_job() -> None:
            rec = dict(record)
            rec["status"] = "running"
            self._save(rec)
            try:
                blocker = blocker_fn(rec)
                if blocker:
                    rec["status"] = "failed"
                    rec["error"] = blocker
                    rec["finished_at"] = time.time()
                    self._save(rec)
                    return
                ws_path: str | None = None
                if callable(workspace_fn):
                    ws_info = workspace_fn(rec)
                    if isinstance(ws_info, Mapping):
                        ws_path = str(ws_info.get("path") or "") or None
                    elif isinstance(ws_info, (str, Path)):
                        ws_path = str(ws_info) or None
                worker_fn = worker_fn_factory(str(rec.get("executor") or ""), ws_path)
                res = worker_fn(str(rec.get("prompt") or ""))
                if isinstance(res, Mapping):
                    reason_kind = str(res.get("reason_kind") or "")
                    ok = reason_kind in ("ok", "completed") or (reason_kind == "" and bool(res.get("ok", True)))
                    text = str(res.get("text") or res.get("output") or "")
                    err = "" if ok else str(res.get("error") or reason_kind or "worker_failed")
                else:
                    ok = True
                    text = str(res or "")
                    err = ""
                rec["status"] = "ok" if ok else "failed"
                rec["output"] = text
                rec["error"] = err
                rec["finished_at"] = time.time()
                self._save(rec)
            except Exception as exc:  # noqa: BLE001
                rec["status"] = "failed"
                rec["error"] = f"{type(exc).__name__}: {exc}"
                rec["finished_at"] = time.time()
                self._save(rec)
            finally:
                with self._lock:
                    self._active_ids.discard(job_id)

        pool.submit(_run_job)
        return dict(record)

    def shutdown(self) -> None:
        with self._lock:
            pool = self._pool
            self._pool = None
            self._active_ids.clear()
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=False)
