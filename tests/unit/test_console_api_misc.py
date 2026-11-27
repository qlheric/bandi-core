"""路由纯函数测试。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import api_misc  # noqa: E402


def test_wakeups_payload_groups_by_reason_and_status() -> None:
    out = api_misc.wakeups_payload([
        {"trigger_reason": "manual", "status": "ok"},
        {"trigger_reason": "manual", "status": "failed"},
        {"trigger_reason": "cron", "status": "timeout"},
        {"status": "ok"},
    ])
    by_reason = {item["reason"]: item for item in out["items"]}
    assert out["count"] == 4
    assert by_reason["manual"] == {"reason": "manual", "count": 2, "ok": 1, "failed": 1}
    assert by_reason["cron"] == {"reason": "cron", "count": 1, "ok": 0, "failed": 1}
    assert by_reason["unknown"]["count"] == 1
