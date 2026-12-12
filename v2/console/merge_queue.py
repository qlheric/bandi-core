"""合并队列（MergeQueue）——worktree 分支按顺序合入目标分支。

## 为什么

Worktree 只解决“各写各的”；完成后的分支必须**顺序合并**，否则主仓仍会互相覆盖。
本模块只做：
1. 入队一个待合并任务；
2. 每次合并队头一条；
3. 冲突/失败 ⇒ `git merge --abort`，标记 `conflict/failed`，**停下问人**。

## 边界

- 合并前目标仓必须**干净**（`git status --porcelain` 为空）；
- 只在目标分支上合并；不在 worktree 里 checkout；
- 不自动解决冲突，不 force push，不重置。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

QUEUE_FILENAME = "merge-queue.json"
STATUS_QUEUED = "queued"
STATUS_MERGING = "merging"
STATUS_MERGED = "merged"
STATUS_CONFLICT = "conflict"
STATUS_FAILED = "failed"


class MergeError(RuntimeError):
    """合并队列读写或 git 操作失败。"""


def queue_path(data_dir: Path) -> Path:
    return Path(data_dir) / "console" / QUEUE_FILENAME


def _read(data_dir: Path) -> list[dict[str, Any]]:
    path = queue_path(data_dir)
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MergeError(f"读合并队列失败：{exc}") from exc
    items = payload.get("items") if isinstance(payload, dict) else None
    return [dict(item) for item in items] if isinstance(items, list) else []


def _write(data_dir: Path, items: list[dict[str, Any]]) -> None:
    path = queue_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def enqueue(data_dir: Path, task_id: str, branch: str, *, commit_sha: str = "",
            target: str = "main", now: float | None = None) -> dict[str, Any]:
    """入队；同 task 已存在且未终态 ⇒ 返回已有项。

    ``commit_sha`` 是**签字时冻结的提交 SHA**，不是 branch 名。合并时只认
    这个 SHA：即使签字后分支又前进，也只会合入签字覆盖的那一版。
    """
    clean_task = str(task_id or "").strip()
    clean_branch = str(branch or "").strip()
    clean_sha = str(commit_sha or "").strip()
    if not clean_task or not clean_branch:
        raise MergeError("task_id / branch 不能为空")
    if not clean_sha:
        raise MergeError("commit_sha 不能为空：合并必须绑定签字提交")
    items = _read(data_dir)
    for item in items:
        if item.get("task_id") == clean_task and item.get("status") in (STATUS_QUEUED, STATUS_MERGING):
            return item
    entry = {
        "task_id": clean_task,
        "branch": clean_branch,
        "commit_sha": clean_sha,
        "target": str(target or "main"),
        "status": STATUS_QUEUED,
        "requested_at": time.time() if now is None else float(now),
        "merged_at": None,
        "error": "",
    }
    items.append(entry)
    _write(data_dir, items)
    return entry


def list_items(data_dir: Path) -> list[dict[str, Any]]:
    return _read(data_dir)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )
    except OSError as exc:
        raise MergeError(f"git 不可用：{exc}") from exc


def merge_next(repo_root: Path, data_dir: Path) -> dict[str, Any] | None:
    """合并队头一条；没有 queued ⇒ None。冲突/失败返回该条（状态已更新）。"""
    repo = Path(repo_root).resolve()
    items = _read(data_dir)
    index = next((i for i, item in enumerate(items) if item.get("status") == STATUS_QUEUED), None)
    if index is None:
        return None

    status = _git(repo, "status", "--porcelain")
    if status.returncode != 0:
        raise MergeError(f"git status 失败：{status.stderr.strip()[:300]}")
    if status.stdout.strip():
        raise MergeError("目标仓不干净：先提交/清理再合并（拒绝在脏仓上 merge）")

    entry = items[index]
    target = str(entry.get("target") or "main")
    branch = str(entry.get("branch") or "")
    signed_sha = str(entry.get("commit_sha") or "").strip()
    if not signed_sha:
        entry["status"] = STATUS_FAILED
        entry["error"] = "缺少 commit_sha：拒绝按 branch 名合并（防签后分支移动）"
        _write(data_dir, items)
        return entry
    resolved = _git(repo, "rev-parse", "--verify", signed_sha + "^{commit}")
    if resolved.returncode != 0:
        entry["status"] = STATUS_FAILED
        entry["error"] = f"签字 SHA 不存在：{signed_sha[:12]}"
        _write(data_dir, items)
        return entry
    signed_sha = resolved.stdout.strip()
    on_branch = _git(repo, "merge-base", "--is-ancestor", signed_sha, branch)
    if on_branch.returncode != 0:
        entry["status"] = STATUS_FAILED
        entry["error"] = f"签字 SHA {signed_sha[:12]} 不在分支 {branch} 上"
        _write(data_dir, items)
        return entry
    entry["status"] = STATUS_MERGING
    _write(data_dir, items)

    current = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if current != target:
        checkout = _git(repo, "checkout", target)
        if checkout.returncode != 0:
            entry["status"] = STATUS_FAILED
            entry["error"] = f"切到 {target} 失败：{checkout.stderr.strip()[:300]}"
            _write(data_dir, items)
            return entry

    merged = _git(
        repo, "merge", "--no-ff", signed_sha, "-m",
        f"merge task {entry.get('task_id')} signed {signed_sha[:12]}",
    )
    if merged.returncode != 0:
        _git(repo, "merge", "--abort")
        entry["status"] = STATUS_CONFLICT
        entry["error"] = (merged.stderr or merged.stdout).strip()[:500]
        _write(data_dir, items)
        return entry

    entry["status"] = STATUS_MERGED
    entry["merged_sha"] = signed_sha
    entry["merged_at"] = time.time()
    entry["error"] = ""
    _write(data_dir, items)
    # 成功合并后回收 worktree + 分支；失败不回滚合并结论，只留 warning。
    try:
        from v2.console.worktrees import WorktreeManager
        WorktreeManager(Path(repo_root), Path(data_dir)).remove(
            "job_" + str(entry.get("task_id") or ""), delete_branch=True,
        )
        entry["worktree_cleaned"] = True
    except Exception as exc:  # noqa: BLE001
        entry["worktree_cleaned"] = False
        entry["cleanup_error"] = str(exc)[:300]
        print(f"合并后回收 worktree 失败（{entry.get('task_id')}）：{exc}")
    _write(data_dir, items)
    return entry


def doctor(repo_root: Path, data_dir: Path) -> dict[str, Any]:
    """合并/工作区前置检查（只读）。"""
    repo = Path(repo_root).resolve()
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    version = _git(repo, "version")
    add("git", version.returncode == 0, version.stdout.strip() or version.stderr.strip())
    inside = _git(repo, "rev-parse", "--is-inside-work-tree")
    add("repo", inside.returncode == 0 and inside.stdout.strip() == "true", inside.stdout.strip() or inside.stderr.strip())
    worktrees = _git(repo, "worktree", "list", "--porcelain")
    add("worktree", worktrees.returncode == 0, "ok" if worktrees.returncode == 0 else worktrees.stderr.strip())
    try:
        probe = Path(data_dir) / "console" / ".doctor-probe"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("data_dir_writable", True, str(Path(data_dir)))
    except OSError as exc:
        add("data_dir_writable", False, str(exc))

    return {"ok": all(item["ok"] for item in checks), "checks": checks}


__all__ = [
    "STATUS_CONFLICT", "STATUS_FAILED", "STATUS_MERGED", "STATUS_MERGING", "STATUS_QUEUED",
    "MergeError", "doctor", "enqueue", "list_items", "merge_next", "queue_path",
]
