"""共享标准库跨进程文件锁与原子 JSON 写原语（v0.1.1）。

设计目标：
- 纯标准库实现（Windows ``msvcrt.locking`` / POSIX ``fcntl.flock``），零第三方依赖；
- 同线程可重入（按规范化锁文件路径计深度），避免同一调用链内重复加锁自锁；
- 原子写 JSON：同目录 UUID 唯一临时文件 + flush + ``os.fsync`` + ``os.replace``，
  避免固定 ``.tmp`` 名称并发踩踏或读到半截 JSON；失败自动清理临时文件。
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

FILE_LOCK_TIMEOUT_ENV = "BANDI_FILE_LOCK_TIMEOUT_S"
DEFAULT_FILE_LOCK_TIMEOUT_S = 30.0
_WIN_LOCK_RETRY_ERRNOS: frozenset[int] = frozenset(
    {errno.EACCES, errno.EAGAIN, getattr(errno, "EDEADLK", 36)}
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl

#: 进程内互斥表，保护 _HELD_LOCKS 与同进程多线程互斥
_PROCESS_MUTEX = threading.RLock()
#: lock_key -> [重入深度, fd, owner_thread_id]
_HELD_LOCKS: dict[str, list[int]] = {}
#: 每条 lock_key 独立的进程内 RLock（避免不同 data_dir 互相阻塞）
_KEY_LOCKS: dict[str, threading.RLock] = {}


def _key_rlock(key: str) -> threading.RLock:
    with _PROCESS_MUTEX:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _KEY_LOCKS[key] = lock
        return lock


def _resolve_lock_timeout(explicit: float | None = None) -> float:
    raw = explicit if explicit is not None else os.environ.get(FILE_LOCK_TIMEOUT_ENV, "")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_FILE_LOCK_TIMEOUT_S
    try:
        val = float(str(raw).strip())
    except ValueError:
        return DEFAULT_FILE_LOCK_TIMEOUT_S
    if val != val:
        return DEFAULT_FILE_LOCK_TIMEOUT_S
    return max(0.2, min(300.0, val))


def _os_lock(fd: int, *, timeout_s: float | None = None) -> None:
    """阻塞获取 fd 第 0 字节排它锁（Windows 区分暂态争用与致命 IO 错误，带 5ms 退避与有界超时）。"""
    if os.name == "nt":
        deadline = time.monotonic() + _resolve_lock_timeout(timeout_s)
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                err_no = getattr(exc, "errno", None)
                if err_no is not None and err_no not in _WIN_LOCK_RETRY_ERRNOS:
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError("获取跨进程文件锁超时") from exc
                time.sleep(0.005)
    fcntl.flock(fd, fcntl.LOCK_EX)


def _os_unlock(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def process_file_lock(lock_path: Path) -> Iterator[None]:
    """跨进程可重入排它文件锁。

    锁顺序：先拿该路径对应的进程内 ``RLock``，再拿 OS 级文件锁；
    同一线程对同一 ``lock_path`` 嵌套进入只增加重入深度，退出归零后解锁并关闭 fd。
    """
    path = Path(lock_path)
    key = os.path.normcase(os.path.abspath(path))
    rlock = _key_rlock(key)
    tid = threading.get_ident()
    with rlock:
        with _PROCESS_MUTEX:
            held = _HELD_LOCKS.get(key)
        if held is not None and held[2] == tid:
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
            with _PROCESS_MUTEX:
                _HELD_LOCKS[key] = [1, fd, tid]
            try:
                yield
            finally:
                with _PROCESS_MUTEX:
                    _HELD_LOCKS.pop(key, None)
                _os_unlock(fd)
        finally:
            os.close(fd)


def _should_skip_test_fsync() -> bool:
    """仅在 pytest 测试进程内且显式开启 BANDI_TEST_NO_FSYNC=1 时旁路 tmp_path 写盘 fsync；生产环境永不生效。"""
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and os.environ.get("BANDI_TEST_NO_FSYNC") == "1"


def atomic_write_text(path: Path, text: str) -> None:
    """原子写 UTF-8 文本（UUID 临时文件 + fsync + os.replace；Windows 处理并发读瞬态共享冲突）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    skip_fsync = _should_skip_test_fsync()
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            if not skip_fsync:
                os.fsync(fh.fileno())
        if os.name == "nt":
            for attempt in range(12):
                try:
                    os.replace(tmp, target)
                    break
                except PermissionError:
                    if attempt >= 11:
                        raise
                    time.sleep(0.005 * (attempt + 1))
        else:
            os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_write_json(
    path: Path,
    payload: dict[str, Any],
    *,
    sort_keys: bool = False,
    ensure_ascii: bool = False,
    indent: int = 2,
    trailing_newline: bool = False,
) -> None:
    """原子写 JSON（UUID 临时文件 + fsync + os.replace）。"""
    text = json.dumps(payload, ensure_ascii=ensure_ascii, indent=indent, sort_keys=sort_keys)
    if trailing_newline:
        text += "\n"
    atomic_write_text(path, text)


__all__ = ["process_file_lock", "atomic_write_text", "atomic_write_json"]
