"""Bandi 共享记忆 CLI —— 任何 Agent 都能用同一套记忆。

示例：
    python scripts/memory.py search "八步门"
    python scripts/memory.py remember --kind decision --title "..." --body "..."
    python scripts/memory.py promote mem_xxx --target global --actor lead
    python scripts/memory.py consolidate --project p1 --actor lead
    python scripts/memory.py brief --task task_xxx
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.memory import store as memory  # noqa: E402


def _force_utf8_stdio() -> None:
    """Windows 管道默认按 GBK 编码；中文 JSON 必须强制 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _store(args: argparse.Namespace) -> memory.MemoryStore:
    data_dir = Path(args.data_dir or os.environ.get("BANDI_DATA_DIR") or REPO_ROOT / "var")
    repo_root = Path(args.repo or os.getcwd()).resolve()
    return memory.default_store(data_dir, repo_root)


def _print(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(prog="memory")
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--repo", default="")
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search")
    p_search.add_argument("query")
    p_search.add_argument("--scope", choices=("repo", "global"), default="repo")
    p_search.add_argument("--status", default="active")
    p_search.add_argument("--kind", default="")
    p_search.add_argument("--limit", type=int, default=20)

    p_list = sub.add_parser("list")
    p_list.add_argument("--scope", choices=("repo", "global"), default="repo")
    p_list.add_argument("--status", default="active")
    p_list.add_argument("--kind", default="")
    p_list.add_argument("--project", default="")
    p_list.add_argument("--limit", type=int, default=100)

    p_remember = sub.add_parser("remember")
    p_remember.add_argument("--title", required=True)
    p_remember.add_argument("--body", default="")
    p_remember.add_argument("--body-file", default="")
    p_remember.add_argument("--kind", default="fact")
    p_remember.add_argument("--scope", choices=("repo", "global"), default="repo")
    p_remember.add_argument("--project", default="")
    p_remember.add_argument("--tag", action="append", default=[])
    p_remember.add_argument("--source", default="agent")
    p_remember.add_argument("--status", default="candidate")

    p_promote = sub.add_parser("promote")
    p_promote.add_argument("entry_id")
    p_promote.add_argument("--target", choices=("repo", "global"), default="global")
    p_promote.add_argument("--actor", required=True)
    p_promote.add_argument("--note", default="")

    p_consolidate = sub.add_parser("consolidate")
    p_consolidate.add_argument("--project", required=True)
    p_consolidate.add_argument("--actor", required=True)
    p_consolidate.add_argument("--task", action="append", default=[])
    p_consolidate.add_argument("--project-name", default="")

    p_audit = sub.add_parser("audit")
    p_audit.add_argument("--limit", type=int, default=100)

    p_brief = sub.add_parser("brief")
    p_brief.add_argument("--task", default="")
    p_brief.add_argument("--budget", type=int, default=2500)

    args = parser.parse_args(argv)
    try:
        db = _store(args)
        if args.command == "search":
            items = db.search(
                args.query, repo_id=None if args.scope == "global" else db.repo_id,
                include_global=True, status=args.status, kind=args.kind or None, limit=args.limit,
            )
            _print({"items": items, "count": len(items), "repo_id": db.repo_id})
        elif args.command == "list":
            space = memory.SPACE_GLOBAL if args.scope == "global" else memory.repo_space(db.repo_id)
            items = db.list_entries(space_id=space, project_id=args.project or None,
                                    status=args.status, kind=args.kind or None, limit=args.limit)
            _print({"items": items, "count": len(items), "repo_id": db.repo_id})
        elif args.command == "remember":
            body = args.body
            if args.body_file:
                body = Path(args.body_file).read_text(encoding="utf-8")
            repo_id = "" if args.scope == "global" else db.repo_id
            space = memory.SPACE_GLOBAL if args.scope == "global" else memory.repo_space(db.repo_id)
            entry = db.remember(
                title=args.title, body=body, kind=args.kind, space_id=space, repo_id=repo_id,
                project_id=args.project, source=args.source, tags=args.tag, status=args.status,
            )
            _print({"entry": entry})
        elif args.command == "promote":
            if args.target == "repo":
                entry = db.activate(args.entry_id, actor=args.actor)
            else:
                entry = db.promote(args.entry_id, target_space=memory.SPACE_GLOBAL,
                                   actor=args.actor, note=args.note)
            _print({"entry": entry})
        elif args.command == "consolidate":
            tasks = []
            data_dir = Path(args.data_dir or os.environ.get("BANDI_DATA_DIR") or REPO_ROOT / "var")
            if args.task:
                from v2.console import tasks as tasks_mod
                for task_id in args.task:
                    task = tasks_mod.get_task(data_dir, task_id)
                    if task is None:
                        raise memory.MemoryError(f"证据任务不存在：{task_id}")
                    tasks.append(task)
            else:
                from v2.console import tasks as tasks_mod
                all_tasks, _errors = tasks_mod.list_tasks(data_dir, limit=500)
                tasks = [task for task in all_tasks if str(task.get("project_id") or "") == args.project]
            _print(db.close_project(db.repo_id, args.project, actor=args.actor,
                                     tasks=tasks, project_name=args.project_name))
        elif args.command == "audit":
            _print({"items": db.list_audit(limit=args.limit)})
        elif args.command == "brief":
            task = None
            if args.task:
                from v2.console import tasks as tasks_mod
                data_dir = Path(args.data_dir or os.environ.get("BANDI_DATA_DIR") or REPO_ROOT / "var")
                task = tasks_mod.get_task(data_dir, args.task)
                if task is None:
                    raise memory.MemoryError(f"没有这个任务：{args.task}")
            _print(db.brief(repo_id=db.repo_id, task=task, token_budget=args.budget))
        return 0
    except (memory.MemoryError, OSError) as exc:
        print(f"memory error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
