"""headless worker 超时必须显式标 timeout，不能留空让链判成 tool_error。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.worker import headless  # noqa: E402


class _FakeProc:
    def __init__(self) -> None:
        self.calls = 0

    def communicate(self, input=None, timeout=None):
        self.calls += 1
        if self.calls == 1:
            raise subprocess.TimeoutExpired(cmd="dsh", timeout=timeout or 1)
        return "", ""

    def poll(self):
        return 0

    def kill(self) -> None:
        return None


def test_timed_out_run_sets_timeout_reason(monkeypatch) -> None:
    monkeypatch.setattr(headless.subprocess, "Popen", lambda *a, **k: _FakeProc())
    monkeypatch.setattr(headless, "_kill_tree", lambda proc: None)
    result = headless.run_headless("do it", timeout_s=1.0)
    assert result.success is False
    assert result.reason_kind == "timeout"
