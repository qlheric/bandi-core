"""MergeQueue 单测（临时 git 仓）。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import merge_queue  # noqa: E402


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=False)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-b", "main").returncode == 0
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "tester")
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    return repo


def _branch_with_change(repo: Path, branch: str, content: str) -> None:
    assert _git(repo, "checkout", "-b", branch, "main").returncode == 0
    (repo / "shared.txt").write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", branch)
    _git(repo, "checkout", "main")


def test_enqueue_and_merge_clean(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _branch_with_change(repo, "task/t1", "t1\n")
    data = tmp_path / "data"
    entry = merge_queue.enqueue(data, "t1", "task/t1")
    assert entry["status"] == "queued"
    merged = merge_queue.merge_next(repo, data)
    assert merged and merged["status"] == "merged"
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "t1\n"
    assert merge_queue.merge_next(repo, data) is None


def test_conflict_aborts_and_marks(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _branch_with_change(repo, "task/t1", "t1\n")
    _branch_with_change(repo, "task/t2", "t2\n")
    data = tmp_path / "data"
    merge_queue.enqueue(data, "t1", "task/t1")
    merge_queue.enqueue(data, "t2", "task/t2")
    assert merge_queue.merge_next(repo, data)["status"] == "merged"
    conflicted = merge_queue.merge_next(repo, data)
    assert conflicted and conflicted["status"] == "conflict"
    # merge --abort 后主仓应回到干净状态
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""


def test_doctor_ok(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    report = merge_queue.doctor(repo, tmp_path / "data")
    assert report["ok"] is True
    assert {item["name"] for item in report["checks"]} >= {"git", "repo", "worktree", "data_dir_writable"}
