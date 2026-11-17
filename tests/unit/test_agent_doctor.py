"""agent doctor 的只读探测与输出。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import agent_doctor as doctor_mod  # noqa: E402


def _proc(text: str = "1.2.3") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["x"], returncode=0, stdout=text, stderr=""
    )


def test_probe_agent_installed_and_missing() -> None:
    present = doctor_mod.AgentSpec("x", "x", "X", core=True)
    missing = doctor_mod.AgentSpec("y", "y", "Y")
    which = lambda command: "C:/bin/x.exe" if command == "x" else None
    ok = doctor_mod.probe_agent(present, which=which, runner=lambda cmd: _proc())
    no = doctor_mod.probe_agent(missing, which=which, runner=lambda cmd: _proc())
    assert ok["installed"] is True
    assert ok["version"] == "1.2.3"
    assert no["installed"] is False
    assert no["error"] == "not found"


def test_doctor_reports_core_missing() -> None:
    specs = (
        doctor_mod.AgentSpec("x", "x", "X", core=True),
        doctor_mod.AgentSpec("y", "y", "Y", core=True),
    )
    which = lambda command: "C:/bin/x.exe" if command == "x" else None
    payload = doctor_mod.doctor(specs, which=which, runner=lambda cmd: _proc())
    assert payload["installed"] == 1
    assert payload["missing"] == 1
    assert payload["core_missing"] == ["y"]


def test_render_contains_versions_and_summary() -> None:
    payload = {
        "rows": [
            {
                "name": "x", "installed": True, "version": "1.2.3",
                "path": "C:/bin/x.exe", "error": "",
            }
        ],
        "installed": 1,
        "missing": 0,
        "core_missing": [],
    }
    text = doctor_mod.render(payload)
    assert "1.2.3" in text
    assert "core_missing=none" in text
