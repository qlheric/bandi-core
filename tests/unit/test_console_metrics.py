"""任务指标测试。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import metrics, tasks  # noqa: E402


def test_metrics_rates(tmp_path: Path) -> None:
    done = tasks.create_task(tmp_path, title="完成单", task_type="implement", agent="c")
    done_id = done["task"]["id"]
    tasks.append_event(tmp_path, done_id, "verified", actor="qa")
    tasks.append_event(tmp_path, done_id, "signed", actor="lead")

    parent = tasks.create_task(tmp_path, title="父单", task_type="implement", agent="c")
    pid = parent["task"]["id"]
    test = tasks.create_task(tmp_path, title="测试", task_type="test", parent_id=pid, agent="qa")
    tasks.record_result(tmp_path, test["task"]["id"], {"summary": "失败", "verdict": "FAIL"})
    fix = tasks.create_task(tmp_path, title="修复", task_type="fix", parent_id=pid, agent="c")
    tasks.append_event(tmp_path, fix["task"]["id"], "failed", note="boom")

    out = metrics.compute(tmp_path)
    assert out["total"] == 4
    assert out["fix_tasks"] == 1
    assert out["acceptance_rate"] == 0.3333  # done 1 / terminal 3（done + test blocked + fix blocked）
    assert out["rework_rate"] == 0.25
    assert out["unverified_done"] == 0
    assert out["errors"] == []


def test_metrics_flags_stalled_nonterminal_tasks(tmp_path: Path) -> None:
    old = tasks.create_task(
        tmp_path, title="两小时没动", now="2020-01-01T00:00:00+00:00"
    )
    fresh = tasks.create_task(tmp_path, title="刚建")
    out = metrics.compute(tmp_path)
    assert out["stalled_tasks"] == 1
    assert old["task"]["id"] in out["stalled_task_ids"]
    assert fresh["task"]["id"] not in out["stalled_task_ids"]
