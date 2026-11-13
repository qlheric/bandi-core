"""仓库租约（Repo Lease）——跨进程的“谁在写这个库”凭证。

## 为什么

多 Agent 同库并行写会互相覆盖。lease 不是全局锁死：
- 拿到 lease 才能进入写阶段；
- 拿不到 ⇒ `LeaseConflict`，调用方把任务标 `queued_waiting_lease`；
- 心跳续租；过期可回收；释放只允许 owner 本人。

## 存储

`<data_dir>/console/leases/<name>.json`；用 `O_CREAT|O_EXCL` 原子创建，
避免两个进程同时“抢到”。心跳走临时文件 + `os.replace`，不产生半截 JSON。

## 边界

这是**库级**租约，不替代 git worktree，也不替代任务账锁。
默认 TTL 15 分钟；进程崩溃后由 `inspect`/`reclaim_expired` 显式回收，
**不自动偷锁**（调用方决定是否抢占）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

DEFAULT_TTL_S = 900.0
LEASE_DIRNAME = "leases"


class LeaseError(RuntimeError):
    """租约读写失败。"""


class LeaseConflict(LeaseError):
    """租约已被别人持有。"""


def leases_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "console" / LEASE_DIRNAME


def lease_path(data_dir: Path, name: str) -> Path:
    safe = "".join(ch for ch in str(name or "") if ch.isalnum() or ch in "-_.") or "repo"
    return leases_dir(data_dir) / (safe + ".json")


def _now() -> float:
    return time.time()


def _read(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(dict(payload), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def inspect(data_dir: Path, name: str, *, now: float | None = None) -> dict[str, Any] | None:
    """读当前租约（不抢锁）；过期也返回，带 `expired` 标记。"""
    stamp = _now() if now is None else float(now)
    payload = _read(lease_path(data_dir, name))
    if payload is None:
        return None
    payload["expired"] = float(payload.get("expires_at") or 0) <= stamp
    return payload


def acquire(
    data_dir: Path,
    name: str,
    *,
    owner: str,
    ttl_s: float = DEFAULT_TTL_S,
    now: float | None = None,
    metadata: Mapping[str, Any] | None = None,
    steal_expired: bool = False,
) -> dict[str, Any]:
    """抢租约；成功返回 lease，失败抛 `LeaseConflict`。"""
    clean_owner = str(owner or "").strip()
    if not clean_owner:
        raise LeaseError("owner 不能为空")
    stamp = _now() if now is None else float(now)
    path = lease_path(data_dir, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": str(name),
        "owner": clean_owner,
        "acquired_at": stamp,
        "heartbeat_at": stamp,
        "expires_at": stamp + float(ttl_s),
        "metadata": dict(metadata or {}),
    }

    for _attempt in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
            return payload
        except FileExistsError:
            current = _read(path)
            if current is None:
                # 坏文件：显式报错，不静默覆盖（可能是另一个进程正在写）。
                raise LeaseConflict(f"租约文件损坏，拒绝抢占：{path}")
            if str(current.get("owner") or "") == clean_owner:
                return current
            expired = float(current.get("expires_at") or 0) <= stamp
            if expired and steal_expired:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            raise LeaseConflict(
                f"租约被 {current.get('owner')} 持有，至 {current.get('expires_at')}"
            )
        except OSError as exc:
            raise LeaseError(f"抢租约失败：{exc}") from exc
    raise LeaseConflict(f"租约抢不到：{name}")


def heartbeat(
    data_dir: Path,
    name: str,
    *,
    owner: str,
    ttl_s: float = DEFAULT_TTL_S,
    now: float | None = None,
) -> dict[str, Any]:
    """续租；只有 owner 可以续。"""
    current = inspect(data_dir, name, now=now)
    if current is None:
        raise LeaseError(f"没有这个租约：{name}")
    if str(current.get("owner") or "") != str(owner or ""):
        raise LeaseConflict(f"租约不属于 {owner}：当前 {current.get('owner')}")
    stamp = _now() if now is None else float(now)
    current["heartbeat_at"] = stamp
    current["expires_at"] = stamp + float(ttl_s)
    current.pop("expired", None)
    _write_atomic(lease_path(data_dir, name), current)
    return current


def release(data_dir: Path, name: str, *, owner: str) -> bool:
    """释放租约；非 owner ⇒ LeaseConflict，**不许替别人释放**。"""
    current = inspect(data_dir, name)
    if current is None:
        return False
    if str(current.get("owner") or "") != str(owner or ""):
        raise LeaseConflict(f"租约不属于 {owner}：当前 {current.get('owner')}")
    try:
        lease_path(data_dir, name).unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise LeaseError(f"释放租约失败：{exc}") from exc
    return True


def reclaim_expired(data_dir: Path, name: str, *, now: float | None = None) -> bool:
    """显式回收过期租约；未过期 ⇒ False（不偷锁）。"""
    current = inspect(data_dir, name, now=now)
    if current is None:
        return False
    if not current.get("expired"):
        return False
    try:
        lease_path(data_dir, name).unlink()
    except FileNotFoundError:
        return False
    return True


__all__ = [
    "DEFAULT_TTL_S",
    "LeaseConflict",
    "LeaseError",
    "acquire",
    "heartbeat",
    "inspect",
    "lease_path",
    "leases_dir",
    "reclaim_expired",
    "release",
]
