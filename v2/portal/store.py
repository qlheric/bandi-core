"""Client Portal v0.1 file-first 存储层（TASK-062）。

目录布局（JSON 文件即真相）：
    <data_dir>/fde/portal/invites/<invite_id>.json
    <data_dir>/fde/portal/sessions/<session_id>.json
    <data_dir>/fde/portal/audit.jsonl          （append-only）
    <data_dir>/fde/portal/audit-outbox/<ns>_<event_id>.json   （TASK-078：待补写审计，原子写）

要点：
- 原子写：同目录临时文件 + os.replace，避免读到半截 JSON。
- 并发：模块级 RLock（可重入，auth 层可在持锁时再调用本模块）。仅进程内有效。
- id 只允许 [A-Za-z0-9_-]，杜绝路径穿越。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from .models import Invite, Session

# 模块级可重入锁：所有“读-改-写”与审计追加都在它下面完成
LOCK = threading.RLock()

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def portal_root(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "portal"


def invites_dir(data_dir: Path) -> Path:
    return portal_root(data_dir) / "invites"


def sessions_dir(data_dir: Path) -> Path:
    return portal_root(data_dir) / "sessions"


def audit_path(data_dir: Path) -> Path:
    return portal_root(data_dir) / "audit.jsonl"


def audit_outbox_dir(data_dir: Path) -> Path:
    """TASK-078：待补写审计目录（每个 pending 事件一个 JSON 文件）。"""
    return portal_root(data_dir) / "audit-outbox"


def is_safe_id(value: str) -> bool:
    """id 白名单校验：防止 ../ 之类的路径穿越。"""
    return isinstance(value, str) and bool(_ID_RE.match(value))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """原子写 JSON（UTF-8）：先写同目录临时文件，再 replace 覆盖目标。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():  # replace 失败时清理残留临时文件
            tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any] | None:
    """读 JSON 对象；文件不存在 / 损坏 / 非对象 一律返回 None（由调用方决定报什么错）。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


# ---------------------------------------------------------------- 邀请

def save_invite(data_dir: Path, invite: Invite) -> Path:
    if not is_safe_id(invite.invite_id):
        raise ValueError("invite_id 非法")
    path = invites_dir(data_dir) / f"{invite.invite_id}.json"
    with LOCK:
        _write_json(path, invite.as_dict())
    return path


def load_invite(data_dir: Path, invite_id: str) -> Invite | None:
    if not is_safe_id(invite_id):
        return None
    data = _read_json(invites_dir(data_dir) / f"{invite_id}.json")
    return Invite.from_dict(data) if data is not None else None


def iter_invites(data_dir: Path) -> Iterator[Invite]:
    folder = invites_dir(data_dir)
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        data = _read_json(path)
        if data is not None:
            yield Invite.from_dict(data)


def find_invite_by_hash(data_dir: Path, token_hash: str) -> Invite | None:
    """全量扫描按哈希查找（v0.1 体量足够；规模上来再加索引）。"""
    for invite in iter_invites(data_dir):
        if invite.token_hash == token_hash:
            return invite
    return None


# ---------------------------------------------------------------- 会话

def save_session(data_dir: Path, session: Session) -> Path:
    if not is_safe_id(session.session_id):
        raise ValueError("session_id 非法")
    path = sessions_dir(data_dir) / f"{session.session_id}.json"
    with LOCK:
        _write_json(path, session.as_dict())
    return path


def iter_sessions(data_dir: Path) -> Iterator[Session]:
    folder = sessions_dir(data_dir)
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        data = _read_json(path)
        if data is not None:
            yield Session.from_dict(data)


def find_session_by_hash(data_dir: Path, token_hash: str) -> Session | None:
    for session in iter_sessions(data_dir):
        if session.token_hash == token_hash:
            return session
    return None


# ---------------------------------------------------------------- 审计

def append_audit_line(data_dir: Path, record: dict[str, Any]) -> None:
    """只追加一行 JSON；绝不覆盖或截断已有内容。"""
    path = audit_path(data_dir)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)


def read_audit_lines(data_dir: Path) -> list[str]:
    path = audit_path(data_dir)
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def read_event_ids(data_dir: Path) -> set[str]:
    """audit.jsonl 里已有的 event_id 集合（坏行 / 无 event_id 的旧行跳过）。"""
    ids: set[str] = set()
    for line in read_audit_lines(data_dir):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("event_id"), str):
            ids.add(item["event_id"])
    return ids


def write_pending_event(data_dir: Path, record: dict[str, Any]) -> Path:
    """原子写一条待补写审计到 outbox；文件名以纳秒时间戳开头，按名排序即写入顺序。"""
    event_id = record.get("event_id")
    if not is_safe_id(event_id):
        raise ValueError("event_id 非法")
    path = audit_outbox_dir(data_dir) / f"{time.time_ns():020d}_{event_id}.json"
    with LOCK:
        _write_json(path, record)
    return path


def list_pending_events(data_dir: Path) -> list[tuple[Path, dict[str, Any] | None]]:
    """按写入顺序列出 outbox 中的 (路径, 记录)；损坏文件记录为 None（调用方保留不删）。"""
    folder = audit_outbox_dir(data_dir)
    if not folder.is_dir():
        return []
    return [(path, _read_json(path)) for path in sorted(folder.glob("*.json"))]


def remove_pending_event(path: Path) -> None:
    """删除一条已补写（或已确认存在）的 pending 文件；不存在视为已删。"""
    Path(path).unlink(missing_ok=True)


__all__ = [
    "LOCK",
    "portal_root",
    "invites_dir",
    "sessions_dir",
    "audit_path",
    "audit_outbox_dir",
    "is_safe_id",
    "save_invite",
    "load_invite",
    "iter_invites",
    "find_invite_by_hash",
    "save_session",
    "iter_sessions",
    "find_session_by_hash",
    "append_audit_line",
    "read_audit_lines",
    "read_event_ids",
    "write_pending_event",
    "list_pending_events",
    "remove_pending_event",
]
