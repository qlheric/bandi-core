"""业务看板聚合测试（只读口径）。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import board  # noqa: E402


def test_board_lanes_and_dedup() -> None:
    jobs = [
        {"job_id": "j1", "status": "queued", "executor": "worker:headless", "prompt_preview": "排队活"},
        {"job_id": "j2", "status": "running", "executor": "claude:opus", "prompt_preview": "在跑的活"},
        {"job_id": "j3", "status": "ok", "executor": "worker:headless", "prompt_preview": "完成活"},
        {"job_id": "j4", "status": "failed", "executor": "worker:headless", "prompt_preview": "失败活"},
    ]
    runs = [
        {"run_id": "r1", "status": "waiting_approval", "ts": "2026-11-14T01:00:00", "tokens": 10},
        {"run_id": "r2", "status": "running", "ts": "2026-11-14T02:00:00", "tokens": 20},
        {"run_id": "r3", "status": "succeeded", "ts": "2026-11-14T03:00:00", "tokens": 30},
        {"run_id": "r4", "status": "failed", "ts": "2026-11-14T04:00:00", "tokens": 40},
    ]
    approvals = [
        {"card_id": 7, "item_id": "i7", "run_id": "r1", "title": "要批的事", "source": "local", "prompt_preview": "正文"},
    ]
    out = board.build_board(jobs=jobs, runs=runs, approvals=approvals)
    counts = out["counts"]
    assert counts["todo"] == 1
    assert counts["doing"] == 2  # j2 + r2
    assert counts["human"] == 1  # 审批卡（r1 被去重）
    assert counts["done"] == 2  # j3 + r3
    assert counts["blocked"] == 2  # j4 + r4
    ids = [card["id"] for card in out["cards"]]
    assert "run:r1" not in ids and "approval:7:r1" in ids


def test_board_carries_errors_without_faking() -> None:
    out = board.build_board(errors=["M1 列表失败"])
    assert out["errors"] == ["M1 列表失败"]
    assert sum(out["counts"].values()) == 0

def test_board_prefers_task_over_bare_run() -> None:
    tasks = [{"id": "t1", "status": "doing", "title": "飞书周报", "source": "feishu", "run_id": "r2"}]
    runs = [{"run_id": "r2", "status": "running", "ts": "2026-11-14T02:00:00"}]
    out = board.build_board(runs=runs, tasks=tasks)
    ids = [card["id"] for card in out["cards"]]
    assert "task:t1" in ids
    assert "run:r2" not in ids
    assert out["counts"]["doing"] == 1


def test_task_counts_exclude_run_cards() -> None:
    tasks = [
        {"id": "t1", "status": "doing", "title": "飞书周报", "source": "feishu"},
        {"id": "t2", "status": "done", "title": "已完成", "source": "feishu"},
    ]
    runs = [{"run_id": "r1", "status": "running", "ts": "2026-11-14T02:00:00"}]
    jobs = [{"job_id": "j1", "status": "queued", "executor": "worker:headless", "prompt_preview": "排队活"}]
    out = board.build_board(jobs=jobs, runs=runs, tasks=tasks)
    assert out["task_total"] == 2
    assert out["task_counts"]["doing"] == 1
    assert out["task_counts"]["done"] == 1
    assert out["task_counts"]["todo"] == 0
    assert sum(out["counts"].values()) == 4
