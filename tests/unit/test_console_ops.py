"""单实例锁与运维自检测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import ops, single_instance  # noqa: E402


def test_single_instance_lock(tmp_path: Path) -> None:
    path = tmp_path / "console" / "console.lock"
    first = single_instance.InstanceLock(path)
    second = single_instance.InstanceLock(path)
    first.acquire()
    try:
        with pytest.raises(single_instance.InstanceLocked):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


def test_doctor_reports_checks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    report = ops.doctor(repo, tmp_path / "var")
    assert "checks" in report and isinstance(report["checks"], list)
    names = {item["name"] for item in report["checks"]}
    assert {"git_repo", "task_ledger", "merge_queue", "data_dir_writable"} <= names
    assert report["ok"] is False  # temp dir 不是 git 仓
