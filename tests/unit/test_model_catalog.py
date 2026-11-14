"""模型目录（只读、无 token）与 agent model 后缀测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agent_adapters, model_catalog  # noqa: E402


def test_claude_catalog_hides_secrets(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "providers.json"
    cfg.write_text(json.dumps({
        "_tokenNote": "secret",
        "providers": [{
            "id": "relay", "label": "Relay", "baseUrl": "https://relay.example",
            "token": "sk-should-not-leak", "models": ["claude-a", "claude-b"],
        }],
    }), encoding="utf-8")
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://relay.example"}}), encoding="utf-8")
    monkeypatch.setattr(model_catalog, "CLAUDE_PROVIDERS", cfg)
    monkeypatch.setattr(model_catalog, "CLAUDE_SETTINGS", settings)
    monkeypatch.setattr(model_catalog, "_opencode_groups", lambda: [])
    monkeypatch.setattr(model_catalog, "_codex_groups", lambda: [])
    monkeypatch.setattr(model_catalog, "_cursor_groups", lambda: [])
    agents = model_catalog.catalog(force=True)
    text = json.dumps(agents, ensure_ascii=False)
    assert "sk-should-not-leak" not in text and "relay.example" not in text
    claude = next(item for item in agents if item["id"] == "claude-code")
    assert [m["value"] for m in claude["groups"][0]["models"]] == [
        "agent:claude-code|claude-a", "agent:claude-code|claude-b",
    ]


def test_parse_profile() -> None:
    assert agent_adapters.parse_profile("opencode|opencode/deepseek") == (
        "opencode", "opencode/deepseek",
    )
    assert agent_adapters.parse_profile("codex-cli") == ("codex-cli", "")
