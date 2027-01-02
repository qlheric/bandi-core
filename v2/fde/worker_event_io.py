"""AC Worker 作业文件与事件流读写原语（v4.1.0 从 worker_runtime.py 拆分）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any, Mapping

from . import event_broker, store, worker_spi
from .fs_lock import atomic_write_json, process_file_lock


def read_job_unlocked(job_path: Path) -> dict[str, Any] | None:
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


def read_job_locked(job_path: Path) -> dict[str, Any] | None:
    """持同文件跨进程锁读取已存在的作业状态文件，彻底消除与 atomic_write_json 的读写竞态。"""
    if not job_path.is_file():
        return None
    with process_file_lock(store._fde_lock_path(job_path)):
        return read_job_unlocked(job_path)


def read_events_after(ev_path: Path, after_seq: int) -> tuple[list[dict[str, Any]], int]:
    """按单调 seq 增量读取 File-First 事件日志，兼容 Windows 并发写入瞬时共享冲突。"""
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


def append_run_event(
    runtime: Any,
    engagement_id: str,
    run_id: str,
    payload: Mapping[str, Any],
    *,
    now_iso: str,
    ev_path: Path,
    notify: bool = True,
) -> dict[str, Any]:
    """追加单条脱敏步骤事件（支持 HA 表与 File-First 尾部 seek O(1) 序号递增）。"""
    repo = runtime._ha_repo()
    base_event: dict[str, Any] = {
        "ts": now_iso,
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
            with runtime._cond:
                runtime._cond.notify_all()
        return event

    ev_path.parent.mkdir(parents=True, exist_ok=True)
    cache_key = (engagement_id, run_id)
    with process_file_lock(store._fde_lock_path(ev_path)):
        with runtime._lock:
            cached_seq = runtime._run_seq_cache.get(cache_key)
        if cached_seq is not None and ev_path.is_file():
            next_seq = cached_seq + 1
        else:
            next_seq = 1
            if ev_path.is_file():
                try:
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
        with runtime._lock:
            runtime._run_seq_cache[cache_key] = next_seq
    if notify:
        with runtime._cond:
            runtime._cond.notify_all()
        event_broker.publish_run_update(runtime.data_dir, engagement_id, run_id, seq=next_seq)
    return event


def update_job_doc(
    runtime: Any,
    engagement_id: str,
    run_id: str,
    updater: Any,
    *,
    now_iso: str,
    jpath: Path,
    error_cls: type[Exception],
    pre_commit_event: Any = None,
) -> dict[str, Any]:
    """原子更新作业状态文档（HA 乐观锁 + File-First 跨进程文件锁），可选先落终态事件。"""
    repo = runtime._ha_repo()
    if repo is not None:
        from .pg_repository import HaStorageError

        doc_key = runtime._job_key(engagement_id, run_id)
        for _attempt in range(8):
            job, ver = repo.get_document_with_version("worker_job", doc_key)
            if job is None:
                raise error_cls("not_found", f"异步作业不存在：{run_id}")
            updated = dict(job)
            updater(updated)
            if job.get("cancel_requested"):
                updated["cancel_requested"] = True
            updated["updated_at"] = now_iso
            ev_payload = pre_commit_event(updated) if pre_commit_event is not None else None
            try:
                repo.put_document("worker_job", doc_key, engagement_id, updated, expected_version=ver)
            except HaStorageError as exc:
                if exc.code == "version_conflict":
                    continue
                raise
            if ev_payload is not None:
                runtime._append_event(engagement_id, run_id, ev_payload, notify=False)
            with runtime._cond:
                runtime._cond.notify_all()
            return updated
        raise error_cls("conflict", f"异步作业并发更新冲突：{run_id}")
    jpath.parent.mkdir(parents=True, exist_ok=True)
    with process_file_lock(store._fde_lock_path(jpath)):
        job = runtime._read_job_unlocked(jpath)
        if job is None:
            raise error_cls("not_found", f"异步作业不存在：{run_id}")
        updater(job)
        job["updated_at"] = now_iso
        if pre_commit_event is not None:
            ev_payload = pre_commit_event(job)
            if ev_payload is not None:
                runtime._append_event(engagement_id, run_id, ev_payload, notify=False)
        atomic_write_json(jpath, job, ensure_ascii=False, indent=2)
    with runtime._cond:
        runtime._cond.notify_all()
    event_broker.publish_run_update(runtime.data_dir, engagement_id, run_id)
    return job


__all__ = [
    "read_job_unlocked",
    "read_job_locked",
    "read_events_after",
    "append_run_event",
    "update_job_doc",
]
