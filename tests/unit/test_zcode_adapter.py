"""ZCode headless 适配器：命令模式与失败口径。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from v2.console import executors_adapters as adapters  # noqa: E402


def _fake_result(monkeypatch, code: int, out: str, err: str = "") -> dict:
    captured: dict = {}

    def fake_run(cmd, *, cwd, env, timeout_s):
        captured["cmd"] = list(cmd)
        return code, out, err, False

    monkeypatch.setattr(adapters, "_ensure_zcode_provider", lambda: None)
    monkeypatch.setattr(adapters, "_run_process", fake_run)
    return captured


def test_zcode_readonly_uses_plan(monkeypatch, tmp_path: Path) -> None:
    captured = _fake_result(monkeypatch, 0, "OK")
    result = adapters.run_zcode("hello", model="GLM-5.3", cwd=tmp_path, allow_write=False)
    assert result.ok
    cmd = captured["cmd"]
    assert cmd[cmd.index("--mode") + 1] == "plan"
    assert "--cwd" in cmd and str(tmp_path) in cmd


def test_zcode_write_uses_edit(monkeypatch, tmp_path: Path) -> None:
    captured = _fake_result(monkeypatch, 0, "done")
    result = adapters.run_zcode("write", cwd=tmp_path, allow_write=True)
    assert result.ok
    cmd = captured["cmd"]
    assert cmd[cmd.index("--mode") + 1] == "edit"


def test_zcode_auth_failure_is_not_ok(monkeypatch, tmp_path: Path) -> None:
    _fake_result(monkeypatch, 1, "", "身份验证失败。")
    result = adapters.run_zcode("hello", cwd=tmp_path)
    assert result.ok is False
    assert "身份验证失败" in result.error


def test_zcode_is_registered() -> None:
    from v2.console import agent_adapters

    adapter = agent_adapters.get_adapter("zcode")
    assert adapter.headless is True
    assert adapter.write_supported is True
    assert adapter.readonly_supported is True
