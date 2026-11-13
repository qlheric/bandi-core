"""WorktreeManager 单测（临时 git 仓，不碰真库）。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console.worktrees import WorktreeManager  # noqa: E402


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "tester")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    return repo


def test_create_list_remove_worktree(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    manager = WorktreeManager(repo, tmp_path / "data")
    made = manager.create("t1")
    assert made["created"] is True
    path = Path(made["path"])
    assert path.is_dir() and (path / "README.md").is_file()
    assert manager.branch_for("t1") == "task/t1"

    items = manager.list()
    assert any(item.get("branch") == "task/t1" for item in items)

    (path / "work.txt").write_text("generated\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "work")
    assert manager.remove("t1", delete_branch=True) is True
    assert not path.exists()
    branches = subprocess.run(
        ["git", "branch", "--list", "task/t1"], cwd=str(repo),
        capture_output=True, text=True, check=True,
    ).stdout
    assert branches.strip() == ""
