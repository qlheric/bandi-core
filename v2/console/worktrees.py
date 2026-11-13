"""每任务 git worktree（隔离工作区）——T2 的可复用底座。

## 为什么

多个 Agent 用同一个 `cwd` 写库会互相覆盖。每个 Task 一个 worktree +
永久绑定分支；Agent 只在自己的目录里写，主仓不 checkout。

## 约定

- worktree 根：`<data_dir>/console/workspaces/<task_id>/`
- 分支：`task/<task_id>`（永久绑定，禁止在 worktree 里 checkout 别的分支）
- 主仓始终留在原分支；合并是单独的 MergeQueue（下一刀），不在本模块自动做
- `remove` 只回收目录；默认保留分支，显式 `delete_branch=True` 才删

## 边界

本模块不启动 Agent、不合并、不碰主工作区文件；只做 git worktree 生命周期。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

_WORKTREE_ROOT = "workspaces"
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class WorktreeError(RuntimeError):
    """worktree 生命周期失败。"""


def _safe_task_id(task_id: str) -> str:
    value = str(task_id or "").strip()
    if not _SAFE_ID.match(value):
        raise WorktreeError(f"task_id 不安全：{task_id!r}")
    return value


class WorktreeManager:
    """管理一个仓库的 per-task worktree。"""

    def __init__(self, repo_root: Path, data_dir: Path) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.root = Path(data_dir).resolve() / "console" / _WORKTREE_ROOT
        self.root.mkdir(parents=True, exist_ok=True)

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        cmd = ["git", *args]
        try:
            result = subprocess.run(
                cmd,
                cwd=str(cwd or self.repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except OSError as exc:
            raise WorktreeError(f"git 不可用：{exc}") from exc
        if result.returncode != 0:
            raise WorktreeError(
                f"git {' '.join(args)} 失败（exit={result.returncode}）："
                f"{(result.stderr or result.stdout).strip()[:300]}"
            )
        return result.stdout

    def path_for(self, task_id: str) -> Path:
        return self.root / _safe_task_id(task_id)

    def branch_for(self, task_id: str) -> str:
        return "task/" + _safe_task_id(task_id)

    def current_branch(self) -> str:
        """主仓当前分支（合并目标）。"""
        return self._git("rev-parse", "--abbrev-ref", "HEAD").strip()

    def create(self, task_id: str, *, base: str = "HEAD") -> dict[str, Any]:
        safe = _safe_task_id(task_id)
        path = self.path_for(safe)
        branch = self.branch_for(safe)
        if path.exists():
            return {"task_id": safe, "path": str(path), "branch": branch, "created": False}

        # 分支已存在 ⇒ 直接挂；否则从 base 新建。
        branches = self._git("branch", "--list", branch).strip()
        if branches:
            self._git("worktree", "add", str(path), branch)
        else:
            self._git("worktree", "add", "-b", branch, str(path), base)
        return {"task_id": safe, "path": str(path), "branch": branch, "base": base, "created": True}

    def list(self) -> list[dict[str, Any]]:
        raw = self._git("worktree", "list", "--porcelain")
        items: list[dict[str, Any]] = []
        current: dict[str, Any] = {}
        for line in raw.splitlines():
            if not line.strip():
                if current:
                    items.append(current)
                    current = {}
                continue
            key, _, value = line.partition(" ")
            if key == "worktree":
                current["path"] = value
            elif key == "HEAD":
                current["head"] = value
            elif key == "branch":
                current["branch"] = value.removeprefix("refs/heads/")
        if current:
            items.append(current)
        root = self.root.resolve()
        kept: list[dict[str, Any]] = []
        for item in items:
            try:
                if Path(str(item.get("path") or "")).resolve().is_relative_to(root):
                    kept.append(item)
            except (OSError, ValueError):
                continue
        return kept

    def remove(self, task_id: str, *, delete_branch: bool = False) -> bool:
        safe = _safe_task_id(task_id)
        path = self.path_for(safe)
        branch = self.branch_for(safe)
        existed = path.exists()
        if existed:
            self._git("worktree", "remove", "--force", str(path))
        if delete_branch:
            branches = self._git("branch", "--list", branch).strip()
            if branches:
                self._git("branch", "-D", branch)
        return existed


__all__ = ["WorktreeError", "WorktreeManager"]
