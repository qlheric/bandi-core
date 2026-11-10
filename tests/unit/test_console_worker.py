"""`v2.console.worker` 单测：key 读取优先级 + 工厂形态（**不真跑 worker**）。"""

from __future__ import annotations

import pytest

from v2.console import worker as worker_mod


def test_read_key_prefers_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key-123")
    cred = tmp_path / "creds.yaml"
    cred.write_text("refs:\n  DEEPSEEK_API_KEY: file-key-456\n", encoding="utf-8")
    assert worker_mod.read_deepseek_key(cred) == "env-key-123"


def test_read_key_falls_back_to_file(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cred = tmp_path / "creds.yaml"
    cred.write_text('DEEPSEEK_API_KEY: "sk-file-789"\n', encoding="utf-8")
    assert worker_mod.read_deepseek_key(cred) == "sk-file-789"


def test_read_key_missing_is_empty(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert worker_mod.read_deepseek_key(tmp_path / "nope.yaml") == ""


def test_factory_returns_callable_without_running(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    fn = worker_mod.make_approval_worker(credentials=tmp_path / "nope.yaml")
    assert callable(fn)
