"""Client Portal v0.1 file-first 存储层（TASK-062）。

目录布局（JSON 文件即真相）：
    <data_dir>/fde/portal/invites/<invite_id>.json
    <data_dir>/fde/portal/sessions/<session_id>.json
    <data_dir>/fde/portal/audit.jsonl          （append-only）
    <data_dir>/fde/portal/audit-outbox/<ns>_<event_id>.json   （TASK-078：待补写审计，原子写）

要点：
- 原子写：同目录临时文件 + os.replace，避免读到半截 JSON。
- 并发：模块级 RLock（可重入，auth 层可在持锁时再调用本模块）。仅进程内有效；
  审计补写/追加另加跨进程文件锁 audit_process_lock（TASK-079，锁序：先 LOCK 后文件锁）。
- id 只允许 [A-Za-z0-9_-]，杜绝路径穿越。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

if os.name == "nt":  # 跨进程锁：标准库实现（Windows msvcrt / 其它平台 fcntl），不引入新依赖
    import msvcrt
else:
    import fcntl

from v2.fde.fs_lock import _os_lock as _fde_os_lock, _os_unlock as _fde_os_unlock, atomic_write_json, process_file_lock

from .models import Invite, Session

# 模块级可重入锁：所有“读-改-写”与审计追加都在它下面完成
LOCK = threading.RLock()

# v0.2-c：进程内 O(1) 哈希→文件名索引（仅加速定位，命中后仍直读最新磁盘 JSON，
# 绝不缓存对象正文，跨进程修改立即可见；未命中自动回退目录全扫并回填）
_INVITE_HASH_INDEX: dict[tuple[str, str], str] = {}
_SESSION_HASH_INDEX: dict[tuple[str, str], str] = {}
_HASH_INDEX_MAX = 4096


def _dir_key(folder: Path) -> str:
    return os.path.normcase(os.path.abspath(folder))


def _remember_index(index: dict[tuple[str, str], str], folder: Path, token_hash: str, filename: str) -> None:
    if not token_hash:
        return
    with LOCK:
        if len(index) >= _HASH_INDEX_MAX:
            index.clear()
        index[(_dir_key(folder), token_hash)] = filename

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


def audit_lock_path(data_dir: Path) -> Path:
    """TASK-079：跨进程审计锁文件（只作锁用，内容为空，不参与 audit.jsonl 读取）。"""
    return portal_root(data_dir) / "audit.lock"


def portal_lock_path(data_dir: Path) -> Path:
    """v0.1.1：跨进程 Portal 业务锁文件（18086 内部 Console 与 18087 portal-only 共用 data_dir 时互斥）。"""
    return portal_root(data_dir) / "portal.lock"


@contextlib.contextmanager
def portal_process_lock(data_dir: Path) -> Iterator[None]:
    """v0.1.1：Portal 业务跨进程互斥（锁序：先 LOCK → portal.lock → [可选 audit.lock / events.lock]）。"""
    with LOCK, process_file_lock(portal_lock_path(data_dir)):
        yield


# 本进程已持有的审计文件锁：锁文件路径 -> [重入深度, fd]；只在持 LOCK 时读写
_PROCESS_LOCKS: dict[str, list[int]] = {}


def _os_lock(fd: int) -> None:
    """复用统一跨进程文件锁（含 Windows 退避与有界超时，避免死循环占满 CPU）。"""
    _fde_os_lock(fd)


def _os_unlock(fd: int) -> None:
    _fde_os_unlock(fd)


@contextlib.contextmanager
def audit_process_lock(data_dir: Path) -> Iterator[None]:
    """TASK-079：审计跨进程互斥（先取进程内 LOCK，再取 <portal>/audit.lock 文件锁）。

    同一进程内可重入（按锁文件路径计深度，避免同进程二次加锁自锁）；
    两个进程（如内部 Console 与 portal-only 共用 data_dir）对同一 data_dir 的审计补写/追加串行。
    用法：
        with store.audit_process_lock(data_dir):
            ...  # 读 pending / known → append → verify → 删 pending
    """
    path = audit_lock_path(data_dir)
    key = os.path.normcase(os.path.abspath(path))
    with LOCK:
        held = _PROCESS_LOCKS.get(key)
        if held is not None:      # 本进程（持 LOCK 的同一线程）已持有：只加深度
            held[0] += 1
            try:
                yield
            finally:
                held[0] -= 1
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _os_lock(fd)
            _PROCESS_LOCKS[key] = [1, fd]
            try:
                yield
            finally:
                _PROCESS_LOCKS.pop(key, None)
                _os_unlock(fd)
        finally:
            os.close(fd)


def is_safe_id(value: str) -> bool:
    """id 白名单校验：防止 ../ 之类的路径穿越。"""
    return isinstance(value, str) and bool(_ID_RE.match(value))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """原子写 JSON（UTF-8）：UUID 临时文件 + fsync + replace 覆盖目标。"""
    atomic_write_json(Path(path), payload, ensure_ascii=False, indent=2)


def _read_json(path: Path) -> dict[str, Any] | None:
    """读 JSON 对象；文件不存在 / 损坏 / 非对象 一律返回 None（由调用方决定报什么错）。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _ha_repo(data_dir: Path) -> Any:
    from v2.fde import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir))


# ---------------------------------------------------------------- 邀请

def save_invite(data_dir: Path, invite: Invite, *, expected_version: int | None = None) -> Path:
    if not is_safe_id(invite.invite_id):
        raise ValueError("invite_id 非法")
    repo = _ha_repo(data_dir)
    if repo is not None:
        repo.put_document(
            "portal_invite",
            invite.invite_id,
            invite.engagement_id,
            invite.as_dict(),
            expected_version=expected_version,
            lookup_hash=invite.token_hash,
            expires_at=invite.expires_at,
        )
        try:
            purge_expired_portal_auth(data_dir, limit=16)
        except Exception:  # noqa: BLE001 - 惰性 TTL 清理失败不阻断主流程
            pass
        return Path(f"pg://portal_invite/{invite.invite_id}")
    folder = invites_dir(data_dir)
    path = folder / f"{invite.invite_id}.json"
    with LOCK:
        _write_json(path, invite.as_dict())
    _remember_index(_INVITE_HASH_INDEX, folder, invite.token_hash, path.name)
    return path


def load_invite(data_dir: Path, invite_id: str) -> Invite | None:
    if not is_safe_id(invite_id):
        return None
    repo = _ha_repo(data_dir)
    if repo is not None:
        data = repo.get_document("portal_invite", invite_id)
        return Invite.from_dict(data) if data is not None else None
    data = _read_json(invites_dir(data_dir) / f"{invite_id}.json")
    return Invite.from_dict(data) if data is not None else None


def iter_invites(data_dir: Path) -> Iterator[Invite]:
    repo = _ha_repo(data_dir)
    if repo is not None:
        for _k, data in repo.list_documents("portal_invite", skip_corrupt=True):
            yield Invite.from_dict(data)
        return
    folder = invites_dir(data_dir)
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        data = _read_json(path)
        if data is not None:
            yield Invite.from_dict(data)


def find_invite_by_hash(data_dir: Path, token_hash: str) -> Invite | None:
    """按哈希查找邀请：HA 模式优先 O(1) lookup_hash 复合索引直查（未命中自动兼容旧行并自愈回填）。"""
    if not token_hash:
        return None
    repo = _ha_repo(data_dir)
    if repo is not None:
        indexed = repo.find_document_by_lookup_hash("portal_invite", token_hash, skip_corrupt=True)
        if indexed is not None:
            invite = Invite.from_dict(indexed[1])
            if invite.token_hash == token_hash:
                return invite
        # 向后兼容 v3.1/v3.2 升级前尚未回填 lookup_hash 的存量行，命中后以 CAS 乐观锁安全回填（冲突则放弃，绝不覆盖新 used_at/revoked_at）
        for _k, data in repo.list_documents("portal_invite", skip_corrupt=True):
            invite = Invite.from_dict(data)
            if invite.token_hash == token_hash:
                try:
                    cur_doc, ver = repo.get_document_with_version("portal_invite", invite.invite_id)
                    if isinstance(cur_doc, dict) and ver > 0:
                        fresh = Invite.from_dict(cur_doc)
                        repo.put_document(
                            "portal_invite",
                            fresh.invite_id,
                            fresh.engagement_id,
                            fresh.as_dict(),
                            expected_version=ver,
                            lookup_hash=fresh.token_hash,
                            expires_at=fresh.expires_at,
                        )
                        return fresh
                except Exception:  # noqa: BLE001 - 冲突或异常时直接重读最新记录
                    latest = repo.get_document("portal_invite", invite.invite_id)
                    if isinstance(latest, dict):
                        return Invite.from_dict(latest)
                return invite
        return None
    folder = invites_dir(data_dir)
    key = (_dir_key(folder), token_hash)
    with LOCK:
        cached_name = _INVITE_HASH_INDEX.get(key)
    if cached_name:
        data = _read_json(folder / cached_name)
        if data is not None:
            invite = Invite.from_dict(data)
            if invite.token_hash == token_hash:
                return invite
        with LOCK:
            _INVITE_HASH_INDEX.pop(key, None)
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json")):
        data = _read_json(path)
        if data is None:
            continue
        invite = Invite.from_dict(data)
        _remember_index(_INVITE_HASH_INDEX, folder, invite.token_hash, path.name)
        if invite.token_hash == token_hash:
            return invite
    return None


# ---------------------------------------------------------------- 会话

def save_session(data_dir: Path, session: Session, *, expected_version: int | None = None) -> Path:
    if not is_safe_id(session.session_id):
        raise ValueError("session_id 非法")
    repo = _ha_repo(data_dir)
    if repo is not None:
        repo.put_document(
            "portal_session",
            session.session_id,
            session.engagement_id,
            session.as_dict(),
            expected_version=expected_version,
            lookup_hash=session.token_hash,
            expires_at=session.absolute_expires_at,
        )
        try:
            purge_expired_portal_auth(data_dir, limit=16)
        except Exception:  # noqa: BLE001 - 惰性 TTL 清理失败不阻断主流程
            pass
        return Path(f"pg://portal_session/{session.session_id}")
    folder = sessions_dir(data_dir)
    path = folder / f"{session.session_id}.json"
    with LOCK:
        _write_json(path, session.as_dict())
    _remember_index(_SESSION_HASH_INDEX, folder, session.token_hash, path.name)
    return path


def iter_sessions(data_dir: Path) -> Iterator[Session]:
    repo = _ha_repo(data_dir)
    if repo is not None:
        for _k, data in repo.list_documents("portal_session"):
            yield Session.from_dict(data)
        return
    folder = sessions_dir(data_dir)
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        data = _read_json(path)
        if data is not None:
            yield Session.from_dict(data)


def find_session_by_hash(data_dir: Path, token_hash: str) -> Session | None:
    """按哈希查找会话：HA 模式优先 O(1) lookup_hash 复合索引直查（未命中自动兼容旧行并自愈回填）。"""
    if not token_hash:
        return None
    repo = _ha_repo(data_dir)
    if repo is not None:
        indexed = repo.find_document_by_lookup_hash("portal_session", token_hash, skip_corrupt=True)
        if indexed is not None:
            session = Session.from_dict(indexed[1])
            if session.token_hash == token_hash:
                return session
        for _k, data in repo.list_documents("portal_session", skip_corrupt=True):
            session = Session.from_dict(data)
            if session.token_hash == token_hash:
                try:
                    cur_doc, ver = repo.get_document_with_version("portal_session", session.session_id)
                    if isinstance(cur_doc, dict) and ver > 0:
                        fresh = Session.from_dict(cur_doc)
                        repo.put_document(
                            "portal_session",
                            fresh.session_id,
                            fresh.engagement_id,
                            fresh.as_dict(),
                            expected_version=ver,
                            lookup_hash=fresh.token_hash,
                            expires_at=fresh.absolute_expires_at,
                        )
                        return fresh
                except Exception:  # noqa: BLE001 - 冲突时放弃回填并重读防覆盖 revoked_at
                    latest = repo.get_document("portal_session", session.session_id)
                    if isinstance(latest, dict):
                        return Session.from_dict(latest)
                return session
        return None
    folder = sessions_dir(data_dir)
    key = (_dir_key(folder), token_hash)
    with LOCK:
        cached_name = _SESSION_HASH_INDEX.get(key)
    if cached_name:
        data = _read_json(folder / cached_name)
        if data is not None:
            session = Session.from_dict(data)
            if session.token_hash == token_hash:
                return session
        with LOCK:
            _SESSION_HASH_INDEX.pop(key, None)
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json")):
        data = _read_json(path)
        if data is None:
            continue
        session = Session.from_dict(data)
        _remember_index(_SESSION_HASH_INDEX, folder, session.token_hash, path.name)
        if session.token_hash == token_hash:
            return session
    return None


# ---------------------------------------------------------------- 审计

def append_audit_line(data_dir: Path, record: dict[str, Any]) -> None:
    """只追加一行 JSON；绝不覆盖或截断已有内容。

    TASK-079：若已有文件非空且末字节不是换行（上次半行写入），先补一个 "\\n" 让半行成为独立坏行，
    再追加完整新行——保留历史字节为新文件前缀（append-only），新事件是可读的合法行。
    """
    repo = _ha_repo(data_dir)
    if repo is not None:
        repo.append_run_event("__portal__", "audit_log", dict(record))
        return
    path = audit_path(data_dir)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab") as fh:
            payload = line.encode("utf-8")
            if fh.tell() > 0:
                with path.open("rb") as rh:
                    rh.seek(-1, os.SEEK_END)
                    if rh.read(1) != b"\n":
                        payload = b"\n" + payload
            fh.write(payload)


def read_audit_lines(data_dir: Path) -> list[str]:
    repo = _ha_repo(data_dir)
    if repo is not None:
        rows, _last = repo.read_run_events_after("__portal__", "audit_log", after_seq=0)
        return [
            json.dumps({k: v for k, v in row.items() if k != "seq"}, ensure_ascii=False, separators=(",", ":"))
            for row in rows
        ]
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
    key = f"{time.time_ns():020d}_{event_id}"
    repo = _ha_repo(data_dir)
    if repo is not None:
        repo.put_document("portal_outbox", key, "__portal__", dict(record))
        return Path(f"pg://portal_outbox/{key}")
    path = audit_outbox_dir(data_dir) / f"{key}.json"
    with LOCK:
        _write_json(path, record)
    return path


def list_pending_events(data_dir: Path) -> list[tuple[Path, dict[str, Any] | None]]:
    """按写入顺序列出 outbox 中的 (路径, 记录)；损坏文件记录为 None（调用方保留不删）。"""
    repo = _ha_repo(data_dir)
    if repo is not None:
        return [
            (Path(f"pg://portal_outbox/{k}"), doc)
            for k, doc in repo.list_documents("portal_outbox")
        ]
    folder = audit_outbox_dir(data_dir)
    if not folder.is_dir():
        return []
    return [(path, _read_json(path)) for path in sorted(folder.glob("*.json"))]


def remove_pending_event(path: Path, *, data_dir: Path | None = None) -> None:
    """删除一条已补写（或已确认存在）的 pending 文件；不存在视为已删。"""
    raw = str(path).replace("\\", "/")
    if raw.startswith("pg:/portal_outbox/") or raw.startswith("pg://portal_outbox/"):
        key = raw.rsplit("/", 1)[-1]
        base = Path(data_dir) if data_dir is not None else Path(".")
        repo = _ha_repo(base)
        if repo is not None:
            repo.delete_document("portal_outbox", key)
        return
    Path(path).unlink(missing_ok=True)


def purge_expired_portal_auth(data_dir: Path, *, now_iso: str = "", limit: int = 200) -> dict[str, int]:
    """HA 模式下有界分批清理过期的客户会话与邀请，防止长期运行表膨胀。"""
    repo = _ha_repo(data_dir)
    if repo is None:
        return {"sessions_purged": 0, "invites_purged": 0}
    purged_sessions = repo.purge_expired_documents("portal_session", now_iso, limit=limit)
    purged_invites = repo.purge_expired_documents("portal_invite", now_iso, limit=limit)
    return {"sessions_purged": purged_sessions, "invites_purged": purged_invites}


__all__ = [
    "LOCK",
    "portal_root",
    "invites_dir",
    "sessions_dir",
    "audit_path",
    "audit_outbox_dir",
    "audit_lock_path",
    "audit_process_lock",
    "portal_lock_path",
    "portal_process_lock",
    "is_safe_id",
    "save_invite",
    "load_invite",
    "iter_invites",
    "find_invite_by_hash",
    "save_session",
    "iter_sessions",
    "find_session_by_hash",
    "purge_expired_portal_auth",
    "append_audit_line",
    "read_audit_lines",
    "read_event_ids",
    "write_pending_event",
    "list_pending_events",
    "remove_pending_event",
]
