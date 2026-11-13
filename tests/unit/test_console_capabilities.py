"""能力包发现/装配测试（临时技能根）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import capabilities  # noqa: E402


def _skill(root: Path, name: str, description: str) -> Path:
    path = root / name
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(
        "---\nname: " + name + "\ndescription: " + description + "\nversion: 0.2.0\n---\n\n# " + name + "\n",
        encoding="utf-8",
    )
    (path / "helper.py").write_text("print('ok')\n", encoding="utf-8")
    return path


def test_discover_and_mount(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    _skill(root, "alpha", "alpha skill")
    _skill(root, "beta", "beta skill")
    packs = capabilities.discover([root])
    assert {p.id for p in packs} == {"alpha", "beta"}
    assert capabilities.list_packs([root])[0]["name"]

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manifest = capabilities.mount(workspace, ["alpha"], agent="claude-code", roots=[root])
    assert manifest["count"] == 1
    target = workspace / ".capabilities" / "claude-code" / "skills" / "alpha"
    assert (target / "SKILL.md").is_file() and (target / "helper.py").is_file()
    assert (workspace / ".claude" / "skills" / "alpha" / "SKILL.md").is_file()
    saved = json.loads((workspace / ".capabilities" / "claude-code" / "manifest.json").read_text(encoding="utf-8"))
    assert saved["installed"][0]["id"] == "alpha"


def test_unknown_and_unsafe_ids(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    _skill(root, "alpha", "alpha")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(capabilities.CapabilityError):
        capabilities.mount(workspace, ["nope"], roots=[root])
    with pytest.raises(capabilities.CapabilityError):
        capabilities.get_pack("../escape", roots=[root])
