"""Agent 适配器协议测试（不真跑 LLM）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import agent_adapters  # noqa: E402


def test_adapters_registered() -> None:
    ids = {item["id"] for item in agent_adapters.list_adapters()}
    assert {"claude-code", "kimi-code", "codex-cli", "antigravity", "hermes", "opencode",
            "cursor-agent", "minimax-code", "dsh-lead", "claude-code-write"} <= ids
    by_id = {item["id"]: item for item in agent_adapters.list_adapters()}
    assert by_id["codex-cli"]["headless"] is True
    assert by_id["cursor-agent"]["headless"] is True
    assert by_id["claude-code"]["write_supported"] is False
    assert by_id["kimi-code"]["write_supported"] is False
    assert by_id["codex-cli"]["write_supported"] is True
    assert by_id["antigravity"]["headless"] is True
    assert by_id["antigravity"]["readonly_supported"] is True
    assert by_id["antigravity"]["write_supported"] is False
    assert by_id["claude-code-write"]["headless"] is True
    assert by_id["claude-code-write"]["write_supported"] is True
    assert by_id["opencode"]["write_supported"] is True


def test_readonly_requires_capable_adapter() -> None:
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.run_agent("hermes", "test", readonly=True)
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.run_agent("opencode", "test", readonly=True)


def test_unknown_agent_rejected() -> None:
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.get_adapter("nope")


def test_unsupported_agent_fails_cleanly() -> None:
    probe = agent_adapters.probe_agent("dsh-lead")
    assert probe["ok"] is False and "人机协同" in probe["error"]
    with pytest.raises(agent_adapters.AgentAdapterError):
        agent_adapters.run_agent("dsh-lead", "test")


def test_codex_args_readonly_and_write(monkeypatch, tmp_path: Path) -> None:
    seen = []
    envs = []
    stdins = []

    class Result:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        envs.append(dict(kwargs.get("env") or {}))
        stdins.append(kwargs.get("stdin"))
        return Result()

    (tmp_path / ".bandi").mkdir()
    (tmp_path / ".bandi" / "traceparent").write_text("00-" + "a" * 32 + "-" + "b" * 16 + "-01\n", encoding="utf-8")
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "codex")
    monkeypatch.setattr(agent_adapters.subprocess, "run", fake_run)
    agent_adapters.run_agent("codex-cli", "hello", model="llmapi@gpt-5.5", cwd=tmp_path, readonly=True)
    agent_adapters.run_agent("codex-cli", "hello", model="llmapi@gpt-5.5", cwd=tmp_path, readonly=False)
    codex_calls = [item for item in seen if item and item[0].lower().endswith(("codex", "codex.cmd"))]
    assert codex_calls[0][1:5] == ["exec", "--skip-git-repo-check", "--sandbox", "read-only"]
    assert codex_calls[1][1:5] == ["exec", "--skip-git-repo-check", "--sandbox", "workspace-write"]
    assert "--profile" in codex_calls[0] and "llmapi" in codex_calls[0]
    assert "-m" in codex_calls[0] and "gpt-5.5" in codex_calls[0]
    assert codex_calls[0][-1] == "hello"
    assert envs[0]["TRACEPARENT"].startswith("00-")
    assert stdins[0] is not None


def test_codex_bare_model_is_not_treated_as_profile(monkeypatch, tmp_path: Path) -> None:
    """`gpt-6.3-astra` 是模型名，不是 Codex profile。"""
    seen = []
    class Result:
        returncode = 0
        stdout = "ok"
        stderr = ""
    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        return Result()
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "codex")
    monkeypatch.setattr(agent_adapters.subprocess, "run", fake_run)
    agent_adapters.run_agent("codex-cli", "hello", model="gpt-6.3-astra",
                             cwd=tmp_path, readonly=True)
    call = seen[0]
    assert "--profile" not in call
    assert "-m" in call and "gpt-6.3-astra" in call


def test_codex_default_model_and_official_env(monkeypatch, tmp_path: Path) -> None:
    seen = []
    envs = []
    class Result:
        returncode = 0
        stdout = "OK"
        stderr = ""
    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        envs.append(dict(kwargs.get("env") or {}))
        return Result()
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "codex")
    monkeypatch.setattr(agent_adapters.subprocess, "run", fake_run)
    monkeypatch.setattr(agent_adapters, "_codex_proxy", lambda: "http://127.0.0.1:7897")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    agent_adapters.run_agent("codex-cli", "hello", cwd=tmp_path, readonly=True)
    call = seen[0]
    assert "-m" in call and "gpt-6.1-sol" in call
    assert "OPENAI_BASE_URL" not in envs[0]
    assert envs[0]["HTTPS_PROXY"] == "http://127.0.0.1:7897"


def test_codex_finds_new_version_dir_after_upgrade(monkeypatch, tmp_path: Path) -> None:
    """Codex 升级换目录、PATH 仍旧 ⇒ 要按桌面安装目录重查（PR #387 同类）。"""
    version = tmp_path / "AppData" / "Local" / "OpenAI" / "Codex" / "bin" / "v2"
    version.mkdir(parents=True)
    (version / "codex.exe").write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    monkeypatch.setattr(agent_adapters.shutil, "which", lambda name: None)
    command = agent_adapters._command_for(agent_adapters.get_adapter("codex-cli"))
    assert command.endswith("codex.exe")
    assert "OpenAI" in command


def test_antigravity_args_readonly(monkeypatch, tmp_path: Path) -> None:
    seen = []
    class Result:
        returncode = 0
        stdout = "ok"
        stderr = ""
    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        return Result()
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "agy")
    monkeypatch.setattr(agent_adapters.subprocess, "run", fake_run)
    agent_adapters.run_agent("antigravity", "review this", cwd=tmp_path, readonly=True)
    call = [item for item in seen if item and item[0] == "agy"][0]
    assert call[1:3] == ["--print", "review this"]
    assert "--model" in call and "gemini-4-neon-high" in call
    assert "--effort" in call and "high" in call
    assert "--mode" in call and "plan" in call


def test_cursor_args_plan(monkeypatch, tmp_path: Path) -> None:
    seen = []
    class Result:
        returncode = 0
        stdout = "ok"
        stderr = ""
    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        return Result()
    monkeypatch.setattr(agent_adapters, "_command_for", lambda adapter: "cursor-agent")
    monkeypatch.setattr(agent_adapters.subprocess, "run", fake_run)
    agent_adapters._run_cli(agent_adapters.get_adapter("cursor-agent"), "hi",
                            model="sonnet-4-thinking", cwd=tmp_path,
                            timeout_s=10, readonly=True)
    call = [item for item in seen if item and item[0] == "cursor-agent"][0]
    assert call[1:5] == ["-p", "--output-format", "text", "--trust"]
    assert "--mode" in call and "plan" in call
    assert "--model" in call and "sonnet-4-thinking" in call

