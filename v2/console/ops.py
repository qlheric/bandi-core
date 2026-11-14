"""运维自检（T7）——启动/巡检时可核的硬检查。

只读：不启动/停止任何进程，不改文件（除了写探针）。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from v2.console import merge_queue, tasks


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": str(detail)[:300]}


def doctor(repo_root: Path, data_dir: Path) -> dict[str, Any]:
    """返回 `{ok, checks}`；失败项可机械判。"""
    repo = Path(repo_root).resolve()
    data = Path(data_dir).resolve()
    checks: list[dict[str, Any]] = []

    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        checks.append(_check("git_repo", result.returncode == 0 and result.stdout.strip() == "true",
                             result.stdout.strip() or result.stderr.strip()))
    except (OSError, subprocess.TimeoutExpired) as exc:
        checks.append(_check("git_repo", False, str(exc)))

    try:
        files, errors = tasks.list_tasks(data, limit=10)
        checks.append(_check("task_ledger", not errors, f"{len(files)} tasks; errors={len(errors)}"))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("task_ledger", False, f"{type(exc).__name__}: {exc}"))

    try:
        items = merge_queue.list_items(data)
        checks.append(_check("merge_queue", True, f"{len(items)} items"))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("merge_queue", False, f"{type(exc).__name__}: {exc}"))

    try:
        probe = data / "console" / ".doctor-probe"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(_check("data_dir_writable", True, str(data)))
    except OSError as exc:
        checks.append(_check("data_dir_writable", False, str(exc)))

    for name in ("console",):
        path = data / name
        checks.append(_check(name + "_dir", path.is_dir() or path.parent.is_dir(), str(path)))

    workspaces = data / "console" / "workspaces"
    try:
        dirs = [item for item in workspaces.iterdir() if item.is_dir()] if workspaces.is_dir() else []
        total = 0
        for item in dirs:
            for path in item.rglob("*"):
                if path.is_file():
                    try:
                        total += path.stat().st_size
                    except OSError:
                        pass
        checks.append(_check(
            "worktrees", len(dirs) < 100 and total < 2 * 1024 ** 3,
            f"{len(dirs)} dirs, {total / 1024 ** 2:.1f} MB; 清理入口：WorktreeManager.remove",
        ))
    except OSError as exc:
        checks.append(_check("worktrees", False, str(exc)))

    return {"ok": all(item["ok"] for item in checks), "checks": checks}


__all__ = ["doctor"]
