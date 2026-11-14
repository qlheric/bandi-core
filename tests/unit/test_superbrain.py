"""Super Brain 只读 Source 测试（S1）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.knowledge import superbrain  # noqa: E402


def _doc(root: Path, category: str, name: str, *, status: str = "live", review: str = "2099-01-01",
         triggers: str = "[测试, 验收]") -> Path:
    base = root / category
    base.mkdir(parents=True, exist_ok=True)
    path = base / name
    path.write_text(
        "---\n"
        f"id: test.{name.replace('.md', '')}\n"
        "title: 测试知识\n"
        "type: pack\n"
        f"status: {status}\n"
        "version: 1.0.0\n"
        "role: qa\n"
        f"triggers: {triggers}\n"
        f"reviewDue: {review}\n"
        "---\n\n正文内容\n",
        encoding="utf-8",
    )
    return path


def test_catalog_filters_live_and_stale(tmp_path: Path) -> None:
    _doc(tmp_path, "30-工程", "live.md")
    _doc(tmp_path, "30-工程", "draft.md", status="draft")
    _doc(tmp_path, "30-工程", "stale.md", review="2020-01-01")
    _doc(tmp_path, "_模板", "template.md")
    items = superbrain.catalog(tmp_path)
    assert [item["id"] for item in items] == ["test.live"]
    assert superbrain.search("验收", tmp_path)[0]["id"] == "test.live"
    assert superbrain.search("draft", tmp_path) == []


def test_read_hash_and_pointer(tmp_path: Path) -> None:
    path = _doc(tmp_path, "40-治理", "governance.md")
    entry = superbrain.read("test.governance", tmp_path)
    assert "正文内容" in entry["body"]
    before = entry["hash"]
    path.write_text(path.read_text(encoding="utf-8") + "改\n", encoding="utf-8")
    assert superbrain.read("test.governance", tmp_path)["hash"] != before
    workspace = tmp_path / "ws"
    manifest = superbrain.mount_pointers(workspace, ["test.governance"], tmp_path)
    pointer = Path(manifest["entries"][0]["pointer"])
    text = pointer.read_text(encoding="utf-8")
    assert "Super Brain pointer" in text and "正文内容" not in text
    assert (workspace / ".bandi" / "knowledge" / "manifest.json").is_file()


def test_unknown_and_unsafe_id_rejected(tmp_path: Path) -> None:
    with pytest.raises(superbrain.SuperBrainError):
        superbrain.get("../secret", tmp_path)
    with pytest.raises(superbrain.SuperBrainError):
        superbrain.get("no.such", tmp_path)



def test_mcp_superbrain_tools(tmp_path: Path) -> None:
    from scripts.memory_mcp import MemoryMCP
    from v2.memory import store as memory

    _doc(tmp_path, "30-工程", "mcp.md")
    mcp = MemoryMCP(memory.MemoryStore(tmp_path / "memory.db"), tmp_path / "var", tmp_path)
    response = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "superbrain_search", "arguments": {"query": "验收"}}})
    assert response is not None and response["result"]["isError"] is False
    assert "test.mcp" in response["result"]["content"][0]["text"]
