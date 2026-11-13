"""共享记忆 CLI / MCP 入口测试。"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.memory import store as memory  # noqa: E402


def test_cli_remember_and_search(tmp_path: Path) -> None:
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    repo.mkdir()
    cmd = [
        sys.executable, str(REPO_ROOT / "scripts" / "memory.py"),
        "--data-dir", str(data), "--repo", str(repo),
        "remember", "--title", "CLI 记忆", "--body", "CLI 也能写", "--kind", "fact",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    entry = json.loads(out.stdout)["entry"]
    cmd = [
        sys.executable, str(REPO_ROOT / "scripts" / "memory.py"),
        "--data-dir", str(data), "--repo", str(repo), "search", "CLI", "--status", "candidate",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    items = json.loads(out.stdout)["items"]
    assert any(item["id"] == entry["id"] for item in items)


def test_mcp_tools(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("memory_mcp", REPO_ROOT / "scripts" / "memory_mcp.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    db = memory.MemoryStore(tmp_path / "memory.db", repo_root=tmp_path / "repo")
    server = module.MemoryMCP(db, tmp_path)
    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "bandi-memory"
    listed = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert any(tool["name"] == "memory_search" for tool in listed["result"]["tools"])
    called = server.handle({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "memory_remember", "arguments": {
            "title": "MCP 记忆", "body": "MCP 写候选", "kind": "decision",
        }},
    })
    assert called["result"]["isError"] is False
    found = server.handle({
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "memory_search", "arguments": {"query": "MCP", "status": "candidate"}},
    })
    assert "MCP 记忆" in found["result"]["content"][0]["text"]
