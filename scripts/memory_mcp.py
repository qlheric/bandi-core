"""Bandi 共享记忆 MCP（stdio）——给所有 MCP 客户端一套记忆入口。

启动：
    python scripts/memory_mcp.py

工具：
- memory_search(query, scope, status, kind, limit)
- memory_remember(title, body, kind, scope, project_id, tags)
- memory_list(scope, status, kind, limit)
- memory_brief(task_id, token_budget)
- superbrain_catalog()
- superbrain_search(query, limit)
- superbrain_read(id, max_chars)

stdio 采用 JSON-RPC 行协议；响应只走 stdout，日志走 stderr。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.knowledge import superbrain  # noqa: E402
from v2.memory import store as memory  # noqa: E402

TOOLS = [
    {
        "name": "memory_search",
        "description": "Search shared memory for this repository + global playbooks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "enum": ["repo", "global"], "default": "repo"},
                "status": {"type": "string", "default": "active"},
                "kind": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_remember",
        "description": "Write a candidate memory (agent writes are candidates by default).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "body": {"type": "string"},
                "kind": {"type": "string", "default": "fact"},
                "scope": {"type": "string", "enum": ["repo", "global"], "default": "repo"},
                "project_id": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "body"],
        },
    },
    {
        "name": "memory_list",
        "description": "List memory entries in a scope.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["repo", "global"], "default": "repo"},
                "status": {"type": "string", "default": "active"},
                "kind": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "superbrain_catalog",
        "description": "List Super Brain live knowledge/capability entries (read-only).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "superbrain_search",
        "description": "Search Super Brain by id/title/triggers (read-only; no repo memory).",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 20}},
            "required": ["query"],
        },
    },
    {
        "name": "superbrain_read",
        "description": "Read one Super Brain entry (read-only; body truncated).",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "max_chars": {"type": "integer", "default": 12000}},
            "required": ["id"],
        },
    },
    {
        "name": "memory_brief",
        "description": "Compile the current task context brief from shared memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "token_budget": {"type": "integer", "default": 2500},
            },
        },
    },
]


class MemoryMCP:
    def __init__(self, store: memory.MemoryStore, data_dir: Path, superbrain_root: Path | None = None) -> None:
        self.store = store
        self.data_dir = Path(data_dir)
        self.superbrain_root = Path(superbrain_root) if superbrain_root else None

    def handle(self, request: dict[str, Any]) -> dict[str, Any] | None:
        method = str(request.get("method") or "")
        request_id = request.get("id")
        if request_id is None:
            return None
        if method == "initialize":
            return self._ok(request_id, {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "bandi-memory", "version": "0.1.0"},
            })
        if method == "tools/list":
            return self._ok(request_id, {"tools": TOOLS})
        if method == "tools/call":
            params = request.get("params") or {}
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            try:
                result = self._call(name, args)
            except (memory.MemoryError, superbrain.SuperBrainError, OSError, ValueError) as exc:
                return self._ok(request_id, {
                    "content": [{"type": "text", "text": f"memory error: {exc}"}],
                    "isError": True,
                })
            return self._ok(request_id, {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": False,
            })
        return self._err(request_id, -32601, f"method not found: {method}")

    def _call(self, name: str, args: dict[str, Any]) -> Any:
        if name == "memory_search":
            scope = str(args.get("scope") or "repo")
            return self.store.search(
                str(args.get("query") or ""),
                repo_id=None if scope == "global" else self.store.repo_id,
                include_global=True,
                status=str(args.get("status") or "active"),
                kind=str(args.get("kind") or "") or None,
                limit=int(args.get("limit") or 20),
            )
        if name == "memory_list":
            scope = str(args.get("scope") or "repo")
            space = memory.SPACE_GLOBAL if scope == "global" else memory.repo_space(self.store.repo_id)
            return self.store.list_entries(
                space_id=space, status=str(args.get("status") or "active"),
                kind=str(args.get("kind") or "") or None, limit=int(args.get("limit") or 50),
            )
        if name == "memory_remember":
            scope = str(args.get("scope") or "repo")
            repo_id = "" if scope == "global" else self.store.repo_id
            space = memory.SPACE_GLOBAL if scope == "global" else memory.repo_space(self.store.repo_id)
            return self.store.remember(
                title=str(args.get("title") or ""), body=str(args.get("body") or ""),
                kind=str(args.get("kind") or "fact"), space_id=space, repo_id=repo_id,
                project_id=str(args.get("project_id") or ""),
                source="agent", tags=list(args.get("tags") or []), status="candidate",
            )
        if name == "superbrain_catalog":
            return {"items": superbrain.catalog(self.superbrain_root)}
        if name == "superbrain_search":
            return {"items": superbrain.search(
                str(args.get("query") or ""), self.superbrain_root,
                limit=int(args.get("limit") or 20),
            )}
        if name == "superbrain_read":
            return superbrain.read(
                str(args.get("id") or ""), self.superbrain_root,
                max_chars=int(args.get("max_chars") or 12000),
            )
        if name == "memory_brief":
            task = None
            task_id = str(args.get("task_id") or "")
            if task_id:
                from v2.console import tasks as tasks_mod
                task = tasks_mod.get_task(self.data_dir, task_id)
                if task is None:
                    raise memory.MemoryError(f"没有这个任务：{task_id}")
            return self.store.brief(
                repo_id=self.store.repo_id, task=task,
                token_budget=int(args.get("token_budget") or 2500),
            )
        raise memory.MemoryError(f"unknown tool: {name}")

    @staticmethod
    def _ok(request_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _err(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="memory-mcp")
    parser.add_argument("--data-dir", default=os.environ.get("BANDI_DATA_DIR") or str(REPO_ROOT / "var"))
    parser.add_argument("--repo", default=os.getcwd())
    parser.add_argument("--superbrain-root", default="")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    store = memory.default_store(data_dir, Path(args.repo))
    server = MemoryMCP(store, data_dir, Path(args.superbrain_root) if args.superbrain_root else None)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            print(f"memory-mcp bad json: {exc}", file=sys.stderr)
            continue
        response = server.handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
