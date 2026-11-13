"""Repo lease 测试（跨进程租约的语义验证）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import leases  # noqa: E402


def test_acquire_conflict_heartbeat_release(tmp_path: Path) -> None:
    first = leases.acquire(tmp_path, "repo:main", owner="task-a", ttl_s=100, now=1000)
    assert first["owner"] == "task-a"
    with pytest.raises(leases.LeaseConflict):
        leases.acquire(tmp_path, "repo:main", owner="task-b", now=1001)

    renewed = leases.heartbeat(tmp_path, "repo:main", owner="task-a", ttl_s=100, now=1050)
    assert renewed["expires_at"] == 1150
    with pytest.raises(leases.LeaseConflict):
        leases.heartbeat(tmp_path, "repo:main", owner="task-b", now=1050)

    released = leases.release(tmp_path, "repo:main", owner="task-a")
    assert released is True
    assert leases.inspect(tmp_path, "repo:main") is None


def test_expired_lease_not_stolen_by_default(tmp_path: Path) -> None:
    leases.acquire(tmp_path, "repo:main", owner="task-a", ttl_s=10, now=1000)
    with pytest.raises(leases.LeaseConflict):
        leases.acquire(tmp_path, "repo:main", owner="task-b", now=2000)
    assert leases.reclaim_expired(tmp_path, "repo:main", now=2000) is True
    second = leases.acquire(tmp_path, "repo:main", owner="task-b", now=2001)
    assert second["owner"] == "task-b"


def test_release_only_by_owner(tmp_path: Path) -> None:
    leases.acquire(tmp_path, "repo:main", owner="task-a", now=1000)
    with pytest.raises(leases.LeaseConflict):
        leases.release(tmp_path, "repo:main", owner="task-b")
    assert leases.inspect(tmp_path, "repo:main") is not None
