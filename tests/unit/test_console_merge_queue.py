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
    sha = _git(repo, "rev-parse", "task/t1").stdout.strip()
    data = tmp_path / "data"
    entry = merge_queue.enqueue(data, "t1", "task/t1", commit_sha=sha)
    assert entry["status"] == "queued"
    merged = merge_queue.merge_next(repo, data)
    assert merged and merged["status"] == "merged"
    assert merged["merged_sha"] == sha
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "t1\n"
    assert merge_queue.merge_next(repo, data) is None


def test_enqueue_without_signed_sha_is_rejected(tmp_path: Path) -> None:
    data = tmp_path / "data"
    try:
        merge_queue.enqueue(data, "t1", "task/t1")
    except merge_queue.MergeError as exc:
        assert "commit_sha" in str(exc)
    else:  # pragma: no cover - 明确失败
        raise AssertionError("缺少 commit_sha 时必须拒绝")


def test_merge_uses_signed_sha_not_moved_branch(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _branch_with_change(repo, "task/t1", "signed\n")
    signed = _git(repo, "rev-parse", "task/t1").stdout.strip()
    # 签字后分支继续前进：merge 只能合签字 SHA，不能合新头。
    _git(repo, "checkout", "task/t1")
    (repo / "shared.txt").write_text("moved\n", encoding="utf-8")
    _git(repo, "add", "shared.txt")
    _git(repo, "commit", "-m", "after sign")
    _git(repo, "checkout", "main")
    data = tmp_path / "data"
    merge_queue.enqueue(data, "t1", "task/t1", commit_sha=signed)
    merged = merge_queue.merge_next(repo, data)
    assert merged and merged["status"] == "merged"
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "signed\n"


def test_conflict_aborts_and_marks(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _branch_with_change(repo, "task/t1", "t1\n")
    _branch_with_change(repo, "task/t2", "t2\n")
    data = tmp_path / "data"
    merge_queue.enqueue(data, "t1", "task/t1",
                        commit_sha=_git(repo, "rev-parse", "task/t1").stdout.strip())
    merge_queue.enqueue(data, "t2", "task/t2",
                        commit_sha=_git(repo, "rev-parse", "task/t2").stdout.strip())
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
