"""调度面板的测试（TASK-053 / T16c）。

## 用例清单（对齐 TASK-053 判据 §4.1）

| # | 用例 | 覆盖 |
|---|------|------|
| 1 | DSH 内置调度解析（cron / rrule / at 三种 kind） | §2.4 |
| 2 | cron 任务库解析（毫秒时间戳 ⇒ ISO） | §2.4 |
| 3 | 两个来源合起来 ⇒ 条数相加 | §2.4 |
| 4 | 字段缺失 ⇒ 写 `null`（**不编**） | §2.4 |
| 5 | 来源读不到 ⇒ 空列表 + `errors`（**不许编**） | §2.4 |
| 6 | 两个来源都读不到 ⇒ 空列表 + errors | §2.4 |
| 7 | 坏 JSON ⇒ errors（**不 500**） | §2.4 |
| 8 | 阴性对照：删掉 `tasks` 键 ⇒ errors | §2.4 |

## 测试纪律

* **不碰真 DSH home** —— 全部用 `tmp_path` 造；
* **不启动任何调度器** —— 只读 JSON。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import schedules as sch  # noqa: E402


# ══════════════════════════ 夹具 ══════════════════════════


@pytest.fixture
def dsh_home(tmp_path: Path) -> Path:
    """造一个假的 DSH home（含内置调度存档 + cron 任务库）。"""
    home = tmp_path / "dsh-home"

    store = home / "storages"
    store.mkdir(parents=True, exist_ok=True)
    (store / "schedule.json").write_text(
        json.dumps(
            {
                "unit": {"name": "schedule", "version": 2},
                "tables": {
                    "tasks": {
                        "schedule-aaa": {
                            "record": {
                                "id": "schedule-aaa",
                                "kind": "cron",
                                "title": "盘后监听",
                                "expression": "50 21 * * 1-5",
                                "timeZone": "Asia/Shanghai",
                                "scheduledAt": "2026-11-10T13:50:00.000Z",
                            },
                            "status": "active",
                            "lastDelivery": {
                                "deliveredAt": "2026-11-09T13:50:00.152Z"
                            },
                        },
                        "schedule-bbb": {
                            "record": {
                                "id": "schedule-bbb",
                                "kind": "rrule",
                                "title": "月度报告",
                                "rrule": "DTSTART;TZID=Asia/Shanghai:20261201T090000",
                                "scheduledAt": "2026-12-01T01:00:00.000Z",
                            },
                            "status": "active",
                        },
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    cron_dir = home / "data" / "cron"
    cron_dir.mkdir(parents=True, exist_ok=True)
    (cron_dir / "tasks.json").write_text(
        json.dumps(
            {
                "version": 1,
                "tasks": [
                    {
                        "id": "cron_aaa",
                        "title": "Morning Patrol",
                        "schedule": "38 8 * * 1-5",
                        "status": "active",
                        "timezone": "Asia/Shanghai",
                        "lastRunAt": 1794184680003,
                        "nextRunAt": 1794271080000,
                    },
                    {
                        "id": "cron_bbb",
                        "title": "夜间健康报告",
                        "schedule": "35 3 * * *",
                        "status": "paused",
                        "timezone": "",
                        "lastRunAt": None,
                        "nextRunAt": None,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return home


# ══════════════════════════ 1. DSH 内置调度 ══════════════════════════


def test_dsh_schedules_parsed(dsh_home: Path) -> None:
    """DSH 内置调度：cron / rrule 两种 kind 都认。"""
    items = sch.read_dsh_schedules(dsh_home / "storages" / "schedule.json")
    assert len(items) == 2
    by_id = {item.id: item for item in items}
    assert by_id["schedule-aaa"].expression == "50 21 * * 1-5"
    assert by_id["schedule-aaa"].timezone == "Asia/Shanghai"
    assert by_id["schedule-aaa"].last_run_at == "2026-11-09T13:50:00.152Z"
    assert by_id["schedule-bbb"].expression.startswith("DTSTART")
    assert by_id["schedule-bbb"].source == sch.SOURCE_DSH


def test_dsh_missing_fields_are_null(dsh_home: Path) -> None:
    """**没有的字段写 `null`**（不许拿别处的值凑）。"""
    items = sch.read_dsh_schedules(dsh_home / "storages" / "schedule.json")
    by_id = {item.id: item for item in items}
    assert by_id["schedule-bbb"].timezone is None
    assert by_id["schedule-bbb"].last_run_at is None


# ══════════════════════════ 2. cron 任务库 ══════════════════════════


def test_cron_tasks_parsed(dsh_home: Path) -> None:
    """cron：毫秒时间戳 ⇒ ISO 串。"""
    items = sch.read_cron_schedules(dsh_home / "data" / "cron" / "tasks.json")
    assert len(items) == 2
    by_id = {item.id: item for item in items}
    assert by_id["cron_aaa"].expression == "38 8 * * 1-5"
    assert by_id["cron_aaa"].source == sch.SOURCE_CRON
    assert by_id["cron_aaa"].last_run_at is not None
    assert by_id["cron_aaa"].last_run_at.startswith("20")
    assert by_id["cron_bbb"].timezone is None
    assert by_id["cron_bbb"].last_run_at is None
    assert by_id["cron_bbb"].next_run_at is None


def test_cron_missing_tasks_key_is_negative_control(dsh_home: Path) -> None:
    """**阴性对照**：**删掉** `tasks` 键 ⇒ 抛 `ValueError`（不许静默给空）。"""
    path = dsh_home / "data" / "cron" / "tasks.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.pop("tasks")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError):
        sch.read_cron_schedules(path)


# ══════════════════════════ 3. 合起来 ══════════════════════════


def test_collect_merges_both_sources(dsh_home: Path) -> None:
    """两个来源合起来。"""
    result = sch.collect(dsh_home=dsh_home)
    assert result.errors == []
    assert len(result.items) == 4
    sources = {item.source for item in result.items}
    assert sources == {sch.SOURCE_DSH, sch.SOURCE_CRON}
    payload = result.as_dict()
    assert set(payload) == {"schedules", "errors"}
    assert len(payload["schedules"]) == 4


def test_collect_missing_home_yields_empty_and_error() -> None:
    """**DSH home 都没有** ⇒ 空列表 + errors（**不许编**）。"""
    result = sch.collect(home_fn=lambda: None)
    assert result.items == []
    assert result.errors
    assert result.as_dict()["schedules"] == []


def test_collect_missing_files_yields_errors(dsh_home: Path) -> None:
    """来源文件不在 ⇒ 空列表 + errors（**不 500**）。"""
    (dsh_home / "storages" / "schedule.json").unlink()
    (dsh_home / "data" / "cron" / "tasks.json").unlink()
    result = sch.collect(dsh_home=dsh_home)
    assert result.items == []
    assert len(result.errors) == 2


def test_collect_broken_json_yields_error(dsh_home: Path) -> None:
    """坏 JSON ⇒ errors（**不许崩**）。"""
    (dsh_home / "data" / "cron" / "tasks.json").write_text("{ 这不是 JSON", encoding="utf-8")
    result = sch.collect(dsh_home=dsh_home)
    assert any("cron" in e for e in result.errors)
    # DSH 内置调度**不受牵连**。
    assert len(result.items) == 2


def test_collect_shape_has_all_contract_fields(dsh_home: Path) -> None:
    """每条都有契约里的八个字段。"""
    result = sch.collect(dsh_home=dsh_home)
    for item in result.as_dict()["schedules"]:
        for key in (
            "id",
            "source",
            "title",
            "expression",
            "timezone",
            "status",
            "last_run_at",
            "next_run_at",
        ):
            assert key in item, f"缺字段 {key}"

def test_set_cron_status_snapshots_and_is_idempotent(dsh_home: Path, tmp_path: Path) -> None:
    """启停：写前逐字节快照；同状态不重复写；未知 id/非法状态要报。"""
    store = dsh_home / "data" / "cron" / "tasks.json"
    before = store.read_bytes()
    out = sch.set_cron_status("cron_aaa", "paused", dsh_home=dsh_home, data_dir=tmp_path)
    assert out["changed"] is True
    assert out["old_status"] == "active" and out["new_status"] == "paused"
    snap = tmp_path / "console" / "snapshots" / out["snapshot"]
    assert snap.is_file() and snap.read_bytes() == before
    after = json.loads(store.read_text(encoding="utf-8"))
    assert {t["id"]: t["status"] for t in after["tasks"]}["cron_aaa"] == "paused"

    again = sch.set_cron_status("cron_aaa", "paused", dsh_home=dsh_home, data_dir=tmp_path)
    assert again["changed"] is False and again["snapshot"] is None

    with pytest.raises(sch.ScheduleNotFound):
        sch.set_cron_status("nope", "paused", dsh_home=dsh_home, data_dir=tmp_path)
    with pytest.raises(ValueError):
        sch.set_cron_status("cron_aaa", "running", dsh_home=dsh_home, data_dir=tmp_path)


def test_update_cron_and_run_now(dsh_home: Path, tmp_path: Path) -> None:
    from datetime import datetime

    out = sch.update_cron(
        "cron_aaa", {"schedule": "0 9 * * *", "timeoutSeconds": 120},
        dsh_home=dsh_home, data_dir=tmp_path / "var", now_fn=lambda: datetime(2026, 11, 15, 9, 0),
    )
    assert out["changed"] is True and out["snapshot"]
    raw = json.loads((dsh_home / "data" / "cron" / "tasks.json").read_text(encoding="utf-8"))
    assert raw["tasks"][0]["schedule"] == "0 9 * * *"
    assert raw["tasks"][0]["timeoutSeconds"] == 120
    with pytest.raises(ValueError):
        sch.update_cron("cron_aaa", {"nope": 1}, dsh_home=dsh_home, data_dir=tmp_path / "var")
    with pytest.raises(sch.ScheduleNotFound):
        sch.update_cron("missing", {"title": "x"}, dsh_home=dsh_home, data_dir=tmp_path / "var")

    now = datetime(2026, 11, 15, 9, 30)
    run = sch.request_cron_run_now("cron_aaa", dsh_home=dsh_home, data_dir=tmp_path / "var", now_fn=lambda: now)
    assert run["changed"] is True
    raw = json.loads((dsh_home / "data" / "cron" / "tasks.json").read_text(encoding="utf-8"))
    assert raw["tasks"][0]["nextRunAt"] == int(now.timestamp() * 1000)
    assert raw["tasks"][0]["status"] == "active"
