"""双产线只读口径：native / orca，不做自动跨线。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from v2.console import lanes  # noqa: E402


def test_lane_of_and_summary() -> None:
    tasks = [
        {"id": "t1", "agent": "", "status": "todo"},
        {"id": "t2", "agent": "agent:codex-cli|x", "status": "doing"},
        {"id": "t3", "agent": "orca:claude", "status": "doing"},
        {"id": "t4", "agent": "orca:codex", "status": "done"},
    ]
    assert lanes.lane_of(tasks[0]) == "native"
    assert lanes.lane_of(tasks[2]) == "orca"
    out = lanes.summarize(tasks, jobs=[{"status": "queued"}, {"status": "ok"}])
    by_id = {row["id"]: row for row in out["lanes"]}
    assert by_id["native"]["tasks"] == 2
    assert by_id["native"]["active_tasks"] == 1
    assert by_id["native"]["active_jobs"] == 1
    assert by_id["orca"]["tasks"] == 2
    assert "no automatic" in out["policy"]
