"""Orca watcher 的心跳与单轮行为。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import orca_watch  # noqa: E402


def test_watch_tick_writes_success_heartbeat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        orca_watch.orca_bridge,
        "watch_once",
        lambda **kwargs: {"changed": [{"task_id": "t1"}], "count": 1},
    )
    payload = orca_watch.watch_tick(
        console_base="http://127.0.0.1:18086",
        orca="orca",
        data_dir=tmp_path,
    )
    assert payload["ok"] is True
    assert payload["changed"] == 1
    health = orca_watch.read_health(tmp_path)
    assert health["present"] is True
    assert health["ok"] is True
    assert health["changed"] == 1
    assert health["stale"] is False


def test_watch_tick_records_failure_without_raising(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(**kwargs):
        raise RuntimeError("orca offline")

    monkeypatch.setattr(orca_watch.orca_bridge, "watch_once", boom)
    payload = orca_watch.watch_tick(
        console_base="http://127.0.0.1:18086",
        orca="orca",
        data_dir=tmp_path,
    )
    assert payload["ok"] is False
    assert "orca offline" in payload["error"]
    health = orca_watch.read_health(tmp_path)
    assert health["present"] is True
    assert health["ok"] is False
    assert "orca offline" in health["last_error"]


def test_read_health_missing_and_bad_file(tmp_path: Path) -> None:
    missing = orca_watch.read_health(tmp_path)
    assert missing["present"] is False
    (tmp_path / "orca-watch-heartbeat.json").write_text("{bad", encoding="utf-8")
    bad = orca_watch.read_health(tmp_path)
    assert bad["present"] is False


def test_start_watcher_reports_missing_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def missing():
        raise orca_watch.orca_bridge.BridgeError("no orca")

    monkeypatch.setattr(orca_watch.orca_bridge, "resolve_orca_cli", missing)
    assert (
        orca_watch.start_watcher(
            console_base="http://127.0.0.1:18086", data_dir=tmp_path
        )
        is None
    )
    health = orca_watch.read_health(tmp_path)
    assert health["present"] is True
    assert health["ok"] is False
    assert "no orca" in health["last_error"]


def test_heartbeat_json_shape(tmp_path: Path) -> None:
    orca_watch._write_heartbeat(
        tmp_path / "orca-watch-heartbeat.json",
        {"ok": True, "changed": 0, "ts": 123.0},
    )
    raw = json.loads((tmp_path / "orca-watch-heartbeat.json").read_text(encoding="utf-8"))
    assert raw["ok"] is True
    assert raw["ts"] == 123.0

