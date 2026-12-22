"""统一任务账本（Task/Event，**追加式**）。

## 为什么要有

看板只能“看见” job/run/审批的当前状态，但一条业务从飞书下达到交付，
需要一条**可回放的时间线**：谁建的、派给谁、什么时候开始、什么时候等人、
什么时候完成/失败。本模块就是这条账本的唯一写入口。

## 存储

`<data_dir>/console/tasks.jsonl`，一行一个事件；**只追加，不改写**。
读取时按 `task_id` 折叠成当前状态。坏行跳过并计入 `errors`（不崩、不静默）。

## 事件类型

`created / assigned / acknowledged / started / needs_human / answered / submitted / verified / signed / completed / failed / dead_letter / note`

* `created` 只由 `create_task` 写；
* 其余由 `append_event` 写；状态由事件类型映射，也可显式给 `status`；
* 幂等键：同一 `idempotency_key` 只生效一次。

**边界**：这是控制台自己的任务账，不是 M1 状态机；M1 仍是 run 状态的唯一真相。
任务账只记录“业务视角”的进度，不篡改 M1。
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator, Mapping

if os.name == "nt":  # pragma: no cover - 平台分支
    import msvcrt
else:  # pragma: no cover - 平台分支
    import fcntl

_APPEND_LOCK = threading.Lock()
_TXN_LOCK = threading.Lock()

TASKS_FILENAME = "tasks.jsonl"

STATUS_TODO = "todo"
STATUS_DOING = "doing"
STATUS_HUMAN = "human"
STATUS_REVIEW = "review"
STATUS_VERIFIED = "verified"
STATUS_DONE = "done"
STATUS_BLOCKED = "blocked"
STATUS_DEAD_LETTER = "dead_letter"
STATUS_AUTH_REQUIRED = "auth_required"
STATUS_REJECTED = "rejected"
STATUS_WAITING_DEPENDENCY = "waiting_dependency"
STATUS_SUPERSEDED = "superseded"

STATUSES = (
    STATUS_TODO, STATUS_DOING, STATUS_HUMAN, STATUS_REVIEW,
    STATUS_VERIFIED, STATUS_DONE, STATUS_BLOCKED, STATUS_DEAD_LETTER,
    STATUS_AUTH_REQUIRED, STATUS_REJECTED, STATUS_WAITING_DEPENDENCY,
    STATUS_SUPERSEDED,
)

EVENT_CREATED = "created"
EVENT_ASSIGNED = "assigned"
EVENT_STARTED = "started"
EVENT_NEEDS_HUMAN = "needs_human"
EVENT_ANSWERED = "answered"
EVENT_COMPLETED = "completed"
EVENT_FAILED = "failed"
EVENT_NOTE = "note"
EVENT_ACKNOWLEDGED = "acknowledged"
EVENT_SUBMITTED = "submitted"
EVENT_VERIFIED = "verified"
EVENT_SIGNED = "signed"
EVENT_DEAD_LETTER = "dead_letter"
EVENT_AUTH_REQUIRED = "auth_required"
EVENT_REJECTED = "rejected"
EVENT_ARTIFACT = "artifact"
EVENT_DEPENDENCY_WAIT = "dependency_wait"
EVENT_DEPENDENCY_READY = "dependency_ready"
EVENT_RESULT = "result"
EVENT_DEPENDENCIES_CHANGED = "dependencies_changed"
EVENT_SUPERSEDED = "superseded"

EVENT_TYPES = (
    EVENT_CREATED,
    EVENT_ASSIGNED,
    EVENT_STARTED,
    EVENT_NEEDS_HUMAN,
    EVENT_ANSWERED,
    EVENT_COMPLETED,
    EVENT_FAILED,
    EVENT_NOTE,
    EVENT_ACKNOWLEDGED,
    EVENT_SUBMITTED,
    EVENT_VERIFIED,
    EVENT_SIGNED,
    EVENT_DEAD_LETTER,
    EVENT_AUTH_REQUIRED,
    EVENT_REJECTED,
    EVENT_ARTIFACT,
    EVENT_DEPENDENCY_WAIT,
    EVENT_DEPENDENCY_READY,
    EVENT_RESULT,
    EVENT_DEPENDENCIES_CHANGED,
    EVENT_SUPERSEDED,
)

_EVENT_STATUS = {
    EVENT_CREATED: STATUS_TODO,
    EVENT_ASSIGNED: STATUS_TODO,
    EVENT_STARTED: STATUS_DOING,
    EVENT_NEEDS_HUMAN: STATUS_HUMAN,
    EVENT_ANSWERED: STATUS_DOING,
    EVENT_COMPLETED: STATUS_DONE,
    EVENT_FAILED: STATUS_BLOCKED,
    EVENT_ACKNOWLEDGED: STATUS_DOING,
    EVENT_SUBMITTED: STATUS_REVIEW,
    EVENT_VERIFIED: STATUS_VERIFIED,
    EVENT_SIGNED: STATUS_DONE,
    EVENT_DEAD_LETTER: STATUS_DEAD_LETTER,
    EVENT_AUTH_REQUIRED: STATUS_AUTH_REQUIRED,
    EVENT_REJECTED: STATUS_REJECTED,
    EVENT_DEPENDENCY_WAIT: STATUS_WAITING_DEPENDENCY,
    EVENT_DEPENDENCY_READY: STATUS_DOING,
    EVENT_RESULT: STATUS_REVIEW,
    EVENT_SUPERSEDED: STATUS_SUPERSEDED,
}

SOURCES = ("feishu", "console", "cron", "github", "manual", "m1")
TASK_TYPES = (
    "general", "implement", "test", "fix", "review", "design", "integrate",
    "report", "summary", "analysis", "research",
)
_TERMINAL_FOR_DEPENDENCY = frozenset({STATUS_DONE, STATUS_BLOCKED, STATUS_DEAD_LETTER, STATUS_REJECTED, STATUS_SUPERSEDED})
_TERMINAL_LOCKED = frozenset({STATUS_DONE, STATUS_REJECTED, STATUS_DEAD_LETTER, STATUS_SUPERSEDED})

#: A2A v1.0 任务状态（对外导出口径；内部仍用 Bandi 状态）。
A2A_STATES = {
    STATUS_TODO: "SUBMITTED",
    STATUS_DOING: "WORKING",
    STATUS_HUMAN: "INPUT_REQUIRED",
    STATUS_REVIEW: "INPUT_REQUIRED",
    STATUS_AUTH_REQUIRED: "AUTH_REQUIRED",
    STATUS_VERIFIED: "WORKING",
    STATUS_DONE: "COMPLETED",
    STATUS_BLOCKED: "FAILED",
    STATUS_DEAD_LETTER: "FAILED",
    STATUS_REJECTED: "REJECTED",
    STATUS_WAITING_DEPENDENCY: "WORKING",
    STATUS_SUPERSEDED: "COMPLETED",
}


class TaskError(RuntimeError):
    """任务账读写失败（**不许静默假成功**）。"""


class TaskNotFound(LookupError):
    """任务不存在。"""


def tasks_path(data_dir: Path) -> Path:
    return Path(data_dir) / "console" / TASKS_FILENAME


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _read_events(data_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    path = tasks_path(data_dir)
    if not path.exists():
        return [], []
    events: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise TaskError(f"读任务账失败：{exc}") from exc
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"第 {number} 行不是合法 JSON：{exc.msg}")
            continue
        if isinstance(item, dict):
            events.append(item)
        else:
            errors.append(f"第 {number} 行不是对象")
    return events, errors


@contextlib.contextmanager
def _append_lock(path: Path) -> Iterator[None]:
    """跨进程追加锁（Windows msvcrt / POSIX flock）；只保护写行。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with _APPEND_LOCK:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
        try:
            if os.name == "nt":
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                    os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


@contextlib.contextmanager
def _task_transaction(data_dir: Path) -> Iterator[None]:
    """跨进程事务锁：保护 create/append 的 read-modify-write，而不只写行。"""
    path = Path(data_dir) / "console" / "tasks.txn.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _TXN_LOCK:
        fd = os.open(path, os.O_CREAT | os.O_RDWR)
        try:
            if os.name == "nt":
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"0")
                    os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _task_transactional(func):
    @functools.wraps(func)
    def wrapper(data_dir, *args, **kwargs):
        with _task_transaction(Path(data_dir)):
            return func(data_dir, *args, **kwargs)
    return wrapper


def _append(data_dir: Path, event: Mapping[str, Any]) -> None:
    path = tasks_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _append_lock(path):
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(dict(event), ensure_ascii=False) + "\n")
    except OSError as exc:
        raise TaskError(f"写任务账失败：{exc}") from exc


def _fold(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    tasks: dict[str, dict[str, Any]] = {}
    for event in events:
        task_id = str(event.get("task_id") or "")
        if not task_id:
            continue
        task = tasks.get(task_id)
        if task is None:
            task = {
                "id": task_id,
                "title": str(event.get("title") or ""),
                "source": str(event.get("source") or "manual"),
                "prompt_preview": str(event.get("prompt_preview") or ""),
                "agent": "",
                "run_id": "",
                "job_id": "",
                "required_capabilities": [],
                "requested_by": "",
                "context_id": "",
                "parent_id": "",
                "project_id": "",
                "engagement_id": "",
                "ac_ids": [],
                "data_level": "",
                "depends_on": [],
                "task_type": "general",
                "acceptance": [],
                "readonly": False,
                "result": {},
                "artifacts": [],
                "due_at": "",
                "max_retries": 0,
                "retries": 0,
                "risk": "low",
                "approved": False,
                "boundary": [],
                "ack_evidence": "",
                "artifact_hash": "",
                "verified_by": "",
                "signed_by": "",
                "status": STATUS_TODO,
                "created_at": str(event.get("at") or ""),
                "updated_at": str(event.get("at") or ""),
                "events": [],
            }
            tasks[task_id] = task
        event_type = str(event.get("type") or "")
        prior_status = task["status"]
        next_status = _EVENT_STATUS.get(event_type)
        if event.get("status") in STATUSES:
            next_status = str(event["status"])
        allow_terminal_close = event_type in (EVENT_DEAD_LETTER, EVENT_SUPERSEDED)
        # verified/done 是交付结论：迟到的 completed/result/artifact 只能留痕，
        # 不许再把状态推回 done 或改写结果（防止绕过签署、追溯篡改）。
        late_blocked = prior_status in (STATUS_VERIFIED, STATUS_DONE) and event_type in (
            EVENT_COMPLETED, EVENT_RESULT, EVENT_ARTIFACT,
        )
        # 任何试图把终态重新拉回非终态的事件，都必须留痕为 ignored；
        # 否则事件流看起来像“又开始做了”，但 folded status 仍是 done。
        terminal_reopen = (
            prior_status in _TERMINAL_LOCKED
            and next_status is not None
            and next_status != prior_status
            and not allow_terminal_close
        )
        if late_blocked or terminal_reopen:
            event = dict(event)
            event["ignored"] = (
                "late_after_verified_or_done" if late_blocked else "late_after_terminal"
            )
            next_status = None
        task["events"].append(event)
        task["updated_at"] = str(event.get("at") or task["updated_at"])
        if next_status and (
            allow_terminal_close
            or not (task["status"] in _TERMINAL_LOCKED and next_status != task["status"])
        ):
            task["status"] = next_status
        if event.get("agent"):
            task["agent"] = str(event["agent"])
        if event.get("run_id"):
            task["run_id"] = str(event["run_id"])
        if event.get("job_id"):
            task["job_id"] = str(event["job_id"])
        if isinstance(event.get("required_capabilities"), list):
            task["required_capabilities"] = list(event["required_capabilities"])
        for key in ("requested_by", "context_id", "due_at", "risk", "artifact_hash", "ack_evidence"):
            if event.get(key):
                task[key] = str(event[key])
        if isinstance(event.get("artifacts"), list) and not late_blocked:
            task["artifacts"] = list(event["artifacts"])
        for key in ("parent_id", "project_id", "engagement_id", "data_level", "task_type"):
            if event.get(key):
                task[key] = str(event[key])
        for key in ("depends_on", "acceptance", "ac_ids"):
            if isinstance(event.get(key), list):
                task[key] = list(event[key])
        if isinstance(event.get("result"), dict) and event["result"] and not late_blocked:
            task["result"] = dict(event["result"])
        if event.get("approved") is not None and not late_blocked:
            task["approved"] = bool(event["approved"])
        if event.get("readonly") is not None:
            task["readonly"] = bool(event["readonly"])
        if event.get("evidence"):
            task["ack_evidence"] = str(event["evidence"])
        if isinstance(event.get("boundary"), list):
            task["boundary"] = list(event["boundary"])
        for key in ("max_retries", "retries"):
            if event.get(key) is not None:
                try:
                    task[key] = int(event[key])
                except (TypeError, ValueError):
                    pass
        if event_type == EVENT_ACKNOWLEDGED and event.get("actor"):
            task["acknowledged_by"] = str(event["actor"])
        if event_type == EVENT_VERIFIED and event.get("actor"):
            task["verified_by"] = str(event["actor"])
        if event_type == EVENT_SIGNED and event.get("actor"):
            task["signed_by"] = str(event["actor"])
        if (
            event_type == EVENT_ARTIFACT
            and isinstance(event.get("artifact"), dict)
            and not late_blocked
        ):
            task["artifacts"] = list(task.get("artifacts") or []) + [dict(event["artifact"])]
    return tasks


def _find_by_key(events: list[dict[str, Any]], key: str) -> str | None:
    if not key:
        return None
    for event in events:
        if str(event.get("idempotency_key") or "") == key:
            return str(event.get("task_id") or "") or None
    return None


@_task_transactional
def create_task(
    data_dir: Path,
    *,
    title: str,
    source: str = "console",
    prompt_preview: str = "",
    agent: str = "",
    run_id: str = "",
    job_id: str = "",
    required_capabilities: list[str] | None = None,
    requested_by: str = "",
    context_id: str = "",
    parent_id: str = "",
    project_id: str = "",
    engagement_id: str = "",
    ac_ids: list[str] | None = None,
    data_level: str = "",
    depends_on: list[str] | None = None,
    task_type: str = "general",
    acceptance: list[dict[str, Any]] | None = None,
    readonly: bool | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    due_at: str = "",
    max_retries: int = 0,
    risk: str = "low",
    approved: bool = False,
    boundary: list[str] | None = None,
    idempotency_key: str = "",
    now: str | None = None,
) -> dict[str, Any]:
    """建一条业务任务；同幂等键 ⇒ 返回已有任务（`created=False`）。"""
    clean_title = str(title or "").strip()
    if not clean_title:
        raise TaskError("任务标题不能为空")
    if source not in SOURCES:
        raise TaskError(f"source 只能是 {' / '.join(SOURCES)}，实际 {source!r}")
    clean_type = str(task_type or "general")
    if clean_type not in TASK_TYPES:
        raise TaskError(f"task_type 只能是 {' / '.join(TASK_TYPES)}，实际 {clean_type!r}")

    events, _errors = _read_events(data_dir)
    if idempotency_key:
        existing_id = _find_by_key(events, idempotency_key)
        if existing_id:
            tasks = _fold(events)
            return {"created": False, "task": tasks[existing_id]}

    task_id = "task_" + uuid.uuid4().hex[:10]
    clean_deps: list[str] = []
    known = _fold(events)
    for raw_dep in depends_on or []:
        dep = str(raw_dep or "").strip()
        if not dep:
            continue
        if dep == task_id:
            raise TaskError("任务不能依赖自己")
        if dep not in known:
            raise TaskNotFound(f"依赖任务不存在：{dep}")
        if dep not in clean_deps:
            clean_deps.append(dep)
    event = {
        "type": EVENT_CREATED,
        "task_id": task_id,
        "title": clean_title,
        "source": source,
        "prompt_preview": str(prompt_preview or "")[:240],
        "agent": str(agent or ""),
        "run_id": str(run_id or ""),
        "job_id": str(job_id or ""),
        "required_capabilities": list(required_capabilities or []),
        "requested_by": str(requested_by or ""),
        "context_id": str(context_id or task_id),
        "parent_id": str(parent_id or ""),
        "project_id": str(project_id or ""),
        "engagement_id": str(engagement_id or ""),
        "ac_ids": [str(a).strip() for a in (ac_ids or []) if str(a).strip()],
        "data_level": str(data_level or "").upper(),
        "depends_on": clean_deps,
        "task_type": clean_type,
        "acceptance": list(acceptance or []),
        "readonly": bool(readonly) if readonly is not None else (clean_type == "test"),
        "artifacts": list(artifacts or []),
        "due_at": str(due_at or ""),
        "max_retries": int(max_retries or 0),
        "retries": 0,
        "risk": str(risk or "low"),
        "approved": bool(approved),
        "boundary": list(boundary or []),
        "at": now or _now(),
        "idempotency_key": idempotency_key,
    }
    _append(data_dir, event)
    return {"created": True, "task": _fold([event])[task_id]}


def _append_event(
    data_dir: Path,
    task_id: str,
    event_type: str,
    *,
    status: str | None = None,
    agent: str = "",
    actor: str = "",
    run_id: str = "",
    job_id: str = "",
    note: str = "",
    evidence: str = "",
    artifact_hash: str = "",
    artifact: Mapping[str, Any] | None = None,
    result: Mapping[str, Any] | None = None,
    depends_on: list[str] | None = None,
    retries: int | None = None,
    approved: bool | None = None,
    idempotency_key: str = "",
    now: str | None = None,
) -> dict[str, Any]:
    """给任务追加一条进度事件，返回折叠后的任务。"""
    clean_id = str(task_id or "").strip()
    if not clean_id:
        raise TaskNotFound("task_id 不能为空")
    if event_type not in EVENT_TYPES or event_type == EVENT_CREATED:
        raise TaskError(f"事件类型不合法：{event_type!r}")
    if status is not None and status not in STATUSES:
        raise TaskError(f"status 只能是 {' / '.join(STATUSES)}，实际 {status!r}")

    events, _errors = _read_events(data_dir)
    tasks = _fold(events)
    if clean_id not in tasks:
        raise TaskNotFound(f"没有这个任务：{clean_id}")
    if idempotency_key and _find_by_key(events, idempotency_key):
        return tasks[clean_id]
    task = tasks[clean_id]
    if retries is not None:
        event_retries = int(retries)
    else:
        event_retries = None

    clean_actor = str(actor or "").strip()
    clean_evidence = str(evidence or "").strip()
    if event_type == EVENT_ACKNOWLEDGED:
        if not clean_actor:
            raise TaskError("acknowledged 必须带 actor")
        if not clean_evidence:
            raise TaskError("acknowledged 必须带开工证据（evidence）")
    if event_type in (EVENT_VERIFIED, EVENT_SIGNED, EVENT_DEAD_LETTER, EVENT_AUTH_REQUIRED, EVENT_REJECTED) and not clean_actor:
        raise TaskError(f"{event_type} 必须带 actor")
    executed_by = str(task.get("agent") or "")
    requested_by = str(task.get("requested_by") or "")
    if event_type == EVENT_VERIFIED:
        if clean_actor == executed_by:
            raise TaskError("四权分离：验证者不能是执行者")
        if requested_by and clean_actor == requested_by:
            raise TaskError("四权分离：验证者不能是发起者")
    if event_type == EVENT_SIGNED:
        if clean_actor == executed_by:
            raise TaskError("四权分离：签署者不能是执行者")
        if clean_actor == str(task.get("verified_by") or ""):
            raise TaskError("四权分离：签署者不能是验证者")
        if requested_by and clean_actor == requested_by:
            raise TaskError("四权分离：签署者不能是发起者")

    event = {
        "type": event_type,
        "task_id": clean_id,
        "status": status,
        "agent": str(agent or ""),
        "actor": clean_actor,
        "run_id": str(run_id or ""),
        "job_id": str(job_id or ""),
        "note": str(note or "")[:500],
        "evidence": clean_evidence[:1000],
        "artifact_hash": str(artifact_hash or ""),
        "artifact": dict(artifact or {}) if isinstance(artifact, Mapping) else {},
        "result": dict(result or {}) if isinstance(result, Mapping) else {},
        "depends_on": list(depends_on or []),
        "retries": event_retries,
        "approved": approved,
        "at": now or _now(),
        "idempotency_key": idempotency_key,
    }
    _append(data_dir, event)
    return _fold(events + [event])[clean_id]


def append_event(*args, **kwargs) -> dict[str, Any]:
    """给任务追加事件；读-验-写全程持事务锁。"""
    data_dir = args[0] if args else kwargs.get("data_dir")
    with _task_transaction(Path(data_dir)):
        return _append_event(*args, **kwargs)


def validate_result(result: Mapping[str, Any], *, task_type: str = "general") -> dict[str, Any]:
    """校验 Result Envelope；返回规范化副本。"""
    if not isinstance(result, Mapping):
        raise TaskError("result 必须是对象")
    payload = dict(result)
    summary = str(payload.get("summary") or "").strip()
    if not summary:
        raise TaskError("result 必须有 summary")
    verdict = str(payload.get("verdict") or "").upper()
    if task_type == "test":
        if verdict not in ("PASS", "FAIL", "UNKNOWN"):
            raise TaskError("test 结果必须有 verdict=PASS/FAIL/UNKNOWN")
        payload["verdict"] = verdict
    payload["summary"] = summary[:1000]
    for key in ("artifacts", "commands", "deviations", "assumptions", "open_questions"):
        if key in payload and not isinstance(payload[key], list):
            raise TaskError(f"result.{key} 必须是数组")
    if "tests" in payload and not isinstance(payload["tests"], Mapping):
        raise TaskError("result.tests 必须是对象")
    if "context_delta" in payload:
        delta = payload.get("context_delta")
        if not isinstance(delta, Mapping):
            raise TaskError("result.context_delta 必须是对象")
        clean_delta: dict[str, Any] = {}
        for key in ("decisions", "facts"):
            items = delta.get(key) or []
            if not isinstance(items, list):
                raise TaskError(f"context_delta.{key} 必须是数组")
            clean_items: list[dict[str, str]] = []
            for item in items:
                if isinstance(item, str) and item.strip():
                    clean_items.append({"title": item.strip()[:160], "body": item.strip()})
                elif isinstance(item, Mapping) and str(item.get("title") or "").strip():
                    clean_items.append({
                        "title": str(item.get("title")).strip()[:160],
                        "body": str(item.get("body") or item.get("title") or "").strip()[:2000],
                    })
                else:
                    raise TaskError(f"context_delta.{key} 每项必须是字符串或 {{title,body}}")
            clean_delta[key] = clean_items
        for key in ("open_questions", "files", "next_actions"):
            items = delta.get(key) or []
            if not isinstance(items, list):
                raise TaskError(f"context_delta.{key} 必须是数组")
            clean_delta[key] = [str(item)[:500] for item in items]
        payload["context_delta"] = clean_delta
    if "confidence" in payload:
        try:
            value = float(payload["confidence"])
        except (TypeError, ValueError) as exc:
            raise TaskError("result.confidence 必须是 0-1 数字") from exc
        if not 0.0 <= value <= 1.0:
            raise TaskError("result.confidence 必须在 0-1")
        payload["confidence"] = value
    return payload


@_task_transactional
def set_dependencies(
    data_dir: Path,
    task_id: str,
    depends_on: list[str],
    *,
    actor: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    """改已有任务的依赖；拒绝缺失/自依赖/成环。"""
    task = get_task(data_dir, task_id)
    if task is None:
        raise TaskNotFound(f"没有这个任务：{task_id}")
    events, _errors = _read_events(data_dir)
    tasks = _fold(events)
    clean: list[str] = []
    for raw in depends_on or []:
        dep = str(raw or "").strip()
        if not dep or dep in clean:
            continue
        if dep == task_id:
            raise TaskError("任务不能依赖自己")
        if dep not in tasks:
            raise TaskNotFound(f"依赖任务不存在：{dep}")
        clean.append(dep)

    def reaches(start: str, target: str, seen: set[str]) -> bool:
        if start == target:
            return True
        if start in seen or start not in tasks:
            return False
        seen.add(start)
        return any(reaches(str(dep), target, seen) for dep in tasks[start].get("depends_on") or [])

    for dep in clean:
        if reaches(dep, task_id, set()):
            raise TaskError(f"依赖会成环：{task_id} -> {dep}")
    if list(task.get("depends_on") or []) == clean:
        return task
    return _append_event(
        data_dir, task_id, EVENT_DEPENDENCIES_CHANGED,
        actor=actor, depends_on=clean,
        note="dependencies: " + (", ".join(clean) if clean else "none"),
        idempotency_key=idempotency_key,
    )


def record_result(
    data_dir: Path,
    task_id: str,
    result: Mapping[str, Any],
    *,
    actor: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    """记录一条 Result Envelope（QA/Worker 交付），状态由 verdict 决定。"""
    task = get_task(data_dir, task_id)
    if task is None:
        raise TaskNotFound(f"没有这个任务：{task_id}")
    payload = validate_result(result, task_type=str(task.get("task_type") or "general"))
    verdict = str(payload.get("verdict") or "").upper()
    status = STATUS_BLOCKED if verdict in ("FAIL", "UNKNOWN") else STATUS_REVIEW
    return append_event(
        data_dir, task_id, EVENT_RESULT,
        status=status,
        actor=actor,
        note=str(payload.get("summary") or "")[:200],
        result=payload,
        idempotency_key=idempotency_key,
    )


def list_children(data_dir: Path, parent_id: str) -> list[dict[str, Any]]:
    """列出某任务的直接子任务（只读）。"""
    events, _errors = _read_events(data_dir)
    return [
        task for task in _fold(events).values()
        if str(task.get("parent_id") or "") == str(parent_id or "")
    ]


def sync_parent_dependency(data_dir: Path, child_id: str) -> dict[str, Any] | None:
    """子任务到终态后，检查父任务依赖是否全部完成；全完成 ⇒ dependency_ready。

    **不递归触发**：只写父任务一条事件，父任务自己的事件由调用方处理。
    """
    events, _errors = _read_events(data_dir)
    tasks = _fold(events)
    child = tasks.get(str(child_id or ""))
    if child is None or child.get("status") not in _TERMINAL_FOR_DEPENDENCY:
        return None
    parent_id = str(child.get("parent_id") or "")
    if not parent_id or parent_id not in tasks:
        return None
    children = [task for task in tasks.values() if str(task.get("parent_id") or "") == parent_id]
    if not children or any(task.get("status") not in _TERMINAL_FOR_DEPENDENCY for task in children):
        return None
    parent = tasks[parent_id]
    if parent.get("status") != STATUS_WAITING_DEPENDENCY:
        return parent
    try:
        return append_event(
            data_dir, parent_id, EVENT_DEPENDENCY_READY,
            note="all children terminal",
            idempotency_key="parent:" + parent_id + ":dependency_ready",
        )
    except TaskError:
        return parent


def to_a2a(task: Mapping[str, Any]) -> dict[str, Any]:
    """把内部 Task 导出成 A2A v1.0 形状（只读；不实现传输层）。"""
    status = str(task.get("status") or STATUS_TODO)
    events = list(task.get("events") or [])
    return {
        "id": str(task.get("id") or ""),
        "contextId": str(task.get("context_id") or task.get("id") or ""),
        "status": {"state": A2A_STATES.get(status, "UNSPECIFIED")},
        "artifacts": list(task.get("artifacts") or []),
        "history": [
            {"event": str(e.get("type") or ""), "at": str(e.get("at") or ""), "note": str(e.get("note") or "")}
            for e in events
        ],
    }


def list_tasks(
    data_dir: Path, *, limit: int = 100, status: str | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """列任务；可选按当前状态过滤（只读）。"""
    events, errors = _read_events(data_dir)
    tasks = list(_fold(events).values())
    wanted = str(status or "").strip()
    if wanted:
        if wanted not in STATUSES:
            raise TaskError(f"不认识的任务状态：{wanted!r}")
        tasks = [task for task in tasks if task.get("status") == wanted]
    tasks.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return tasks[: max(1, min(int(limit), 500))], errors


def approve_task(
    data_dir: Path, task_id: str, *, actor: str = "owner", note: str = ""
) -> dict[str, Any]:
    """人工批准高风险任务；只记账，不派单。"""
    return append_event(
        data_dir, task_id, "answered", actor=actor,
        note=note or "人工批准执行", approved=True,
        status=STATUS_HUMAN,
    )


def find_task_by_job(data_dir: Path, job_id: str) -> dict[str, Any] | None:
    """按控制台 job_id 找任务（job 状态回调用）。"""
    wanted = str(job_id or "").strip()
    if not wanted:
        return None
    events, _errors = _read_events(data_dir)
    for task in _fold(events).values():
        if str(task.get("job_id") or "") == wanted:
            return task
    return None


def find_task_by_run(
    data_dir: Path, run_id: str, *, preferred_source: str = "feishu"
) -> dict[str, Any] | None:
    """按 M1 run_id 找任务（网关回写事件用）；找不到 ⇒ None。

    同一个 run 可能同时有 M1 同步占位任务与飞书任务 ⇒ 默认优先飞书任务，
    避免结果事件写到占位任务、飞书任务一直停在 todo。
    """
    wanted = str(run_id or "").strip()
    if not wanted:
        return None
    events, _errors = _read_events(data_dir)
    matches = [
        task for task in _fold(events).values()
        if str(task.get("run_id") or "") == wanted
    ]
    if preferred_source:
        for task in matches:
            if str(task.get("source") or "") == preferred_source:
                return task
    return matches[0] if matches else None


def get_task(data_dir: Path, task_id: str) -> dict[str, Any] | None:
    events, _errors = _read_events(data_dir)
    return _fold(events).get(str(task_id or ""))


__all__ = [
    "EVENT_TYPES",
    "SOURCES",
    "STATUSES",
    "TaskError",
    "TaskNotFound",
    "append_event",
    "create_task",
    "find_task_by_job",
    "find_task_by_run",
    "get_task",
    "approve_task",
    "to_a2a",
    "list_children",
    "record_result",
    "set_dependencies",
    "list_tasks",
    "sync_parent_dependency",
    "validate_result",
    "tasks_path",
]
