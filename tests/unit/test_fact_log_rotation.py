"""`chain` 事实日志的**轮转 + 跨文件读**单测（TASK-048 / T17b）。

**测什么**（**每条都是判据**）：

**写者（`v2.chain.append_fact`）**

1. 超过阈值 ⇒ 轮转（旧内容进 `.bak`，当条记录写进新文件）；
2. 轮转失败（改名抛错）⇒ **当条记录不丢**（继续写原文件）；
3. 没超限 ⇒ 不轮转、文件原封不动；
4. 阈值 ≤ 0 ⇒ **关闭轮转**（参数可注入 ⇒ 不用真造 16MB）。

**读者（`v2.touch.rotation.read_fact_log_lines`）**

5. 轮转后读到的历史**完整**（备份 + 当前文件都在）；
6. 跨文件**顺序正确**（旧备份在前、当前文件在后）；
7. **超 7 天的备份不读**（与清理口径一致）；
8. **坏行跳过**（一行脏数据不该让整份历史读不出来）；
9. 文件不存在 ⇒ 空列表（**不是错误**）；
10. 备份读不出来 ⇒ 抛 `FactLogUnavailable`（**故障 ≠ 空**）。

**两个真实读者**

11. 日报兜底（`daily.chain_run_ids`）跨备份仍能数出「昨天派了几件」；
12. 控制台兜底（`console.read_chain_runs`）跨备份仍能列出老 run。

**不测什么**：M1 的状态语义、日报卡片的渲染 —— 那是别处的活。
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from v2 import chain
from v2.console import server as console
from v2.touch import daily, rotation

#: 一个**固定**的时间戳（2026-11-08 12:00:00 **本地时间**）⇒ 备份名可预测。
FIXED_NOW = datetime(2026, 11, 8, 12, 0, 0).timestamp()

#: 8 天前的同一个时刻（**超出 7 天窗口** ⇒ 读侧不该读它）。
TOO_OLD_NOW = datetime(2026, 10, 31, 12, 0, 0).timestamp()


def _line(**fields: object) -> str:
    """把一条事实行序列化（JSONL 的一行）。"""
    return json.dumps(fields, ensure_ascii=False)


def _write(path: Path, text: str) -> Path:
    """写一个文件（**建父目录**）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ══════════════════════ 1. 写者：轮转触发 ══════════════════════


def test_append_fact_rotates_when_over_limit(tmp_path: Path) -> None:
    """超过阈值 ⇒ 旧内容进 `.bak`，**当条记录写进新文件**（历史不丢）。"""
    log = tmp_path / "feishu-chain.jsonl"
    _write(log, _line(run_id="run_old", created=True) + "\n")

    chain.append_fact(
        log,
        {"dispatch_id": "d1", "run_id": "run_new", "created": True},
        rotate_max_bytes=10,
        now=FIXED_NOW,
    )

    backups = list(tmp_path.glob("feishu-chain.jsonl.*.bak"))
    assert len(backups) == 1, "超限必须轮转出一个备份"
    assert "run_old" in backups[0].read_text(encoding="utf-8"), "备份必须留全内容"
    current = log.read_text(encoding="utf-8")
    assert "run_new" in current, "当条记录必须写进当前文件"
    assert "run_old" not in current, "旧内容已经搬走了"


def test_append_fact_below_limit_does_not_rotate(tmp_path: Path) -> None:
    """没超限 ⇒ **不轮转**（文件原封不动，无备份）。"""
    log = _write(tmp_path / "feishu-chain.jsonl", _line(run_id="run_old") + "\n")

    chain.append_fact(
        log,
        {"dispatch_id": "d1", "run_id": "run_new", "created": True},
        rotate_max_bytes=1024 * 1024,
        now=FIXED_NOW,
    )

    assert list(tmp_path.glob("*.bak")) == [], "没超限不许产生备份"
    assert log.read_text(encoding="utf-8").count("\n") == 2


def test_append_fact_rotation_disabled_when_threshold_zero(tmp_path: Path) -> None:
    """阈值 ≤ 0 ⇒ **关闭轮转**（可注入 ⇒ 不用真造 16MB）。"""
    log = _write(tmp_path / "feishu-chain.jsonl", _line(run_id="run_old") + "\n")

    chain.append_fact(
        log,
        {"dispatch_id": "d1", "run_id": "run_new", "created": True},
        rotate_max_bytes=0,
        now=FIXED_NOW,
    )

    assert list(tmp_path.glob("*.bak")) == []
    assert "run_old" in log.read_text(encoding="utf-8")


# ══════════════════════ 2. 写者：轮转失败不丢记录 ══════════════════════


def test_append_fact_keeps_record_when_rotation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """轮转失败（改名抛错）⇒ **当条记录照样落盘**（原文件里）。

    **红线**：账本服务**不许**因为轮转失败而丢一条事实。
    """
    log = _write(tmp_path / "feishu-chain.jsonl", _line(run_id="run_old") + "\n")

    def boom(*_args, **_kwargs):
        raise OSError("文件被占用")

    monkeypatch.setattr(rotation.os, "replace", boom)

    chain.append_fact(
        log,
        {"dispatch_id": "d1", "run_id": "run_new", "created": True},
        rotate_max_bytes=10,
        now=FIXED_NOW,
    )

    text = log.read_text(encoding="utf-8")
    assert "run_old" in text, "原文件必须完好"
    assert "run_new" in text, "**当条记录不许丢**"
    assert list(tmp_path.glob("*.bak")) == [], "轮转失败不该留下半个备份"


def test_append_fact_survives_rotation_raising_unexpected_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """轮转抛**非 OSError** 的异常（意外 bug）⇒ 也**不许丢当条记录**。"""
    log = _write(tmp_path / "feishu-chain.jsonl", _line(run_id="run_old") + "\n")

    def boom(*_args, **_kwargs):
        raise RuntimeError("意外的轮转 bug")

    monkeypatch.setattr(rotation, "rotate_if_needed", boom)

    chain.append_fact(
        log,
        {"dispatch_id": "d1", "run_id": "run_new", "created": True},
        rotate_max_bytes=10,
        now=FIXED_NOW,
    )

    text = log.read_text(encoding="utf-8")
    assert "run_old" in text and "run_new" in text, "轮转炸了也不能丢记录"


# ══════════════════════ 3. 读侧：跨文件历史完整 + 顺序 ══════════════════════


def test_read_fact_log_lines_spans_backup_and_current(tmp_path: Path) -> None:
    """轮转后读到的历史**完整**（备份 + 当前文件都在）。"""
    log = tmp_path / "feishu-chain.jsonl"
    _write(log, _line(run_id="run_new", ts="2026-11-08T10:00:00") + "\n")
    _write(
        tmp_path / "feishu-chain.jsonl.2026-11-07.1.bak",
        _line(run_id="run_old", ts="2026-11-07T10:00:00") + "\n",
    )

    rows = rotation.read_fact_log_lines(log, keep_days=7, now=FIXED_NOW)

    assert [row["run_id"] for row in rows] == ["run_old", "run_new"], "历史必须一条不少"


def test_read_fact_log_lines_orders_backups_old_to_new(tmp_path: Path) -> None:
    """跨文件**顺序正确**：备份按 (日期, 序号) 旧→新，当前文件排最后。"""
    log = tmp_path / "feishu-chain.jsonl"
    _write(log, _line(run_id="run_now") + "\n")
    _write(tmp_path / "feishu-chain.jsonl.2026-11-06.1.bak", _line(run_id="run_d6") + "\n")
    _write(tmp_path / "feishu-chain.jsonl.2026-11-07.1.bak", _line(run_id="run_d7a") + "\n")
    _write(tmp_path / "feishu-chain.jsonl.2026-11-07.2.bak", _line(run_id="run_d7b") + "\n")

    rows = rotation.read_fact_log_lines(log, keep_days=7, now=FIXED_NOW)

    assert [row["run_id"] for row in rows] == [
        "run_d6",
        "run_d7a",
        "run_d7b",
        "run_now",
    ], "顺序必须是「旧 → 新」，同日的按序号排（不许按文件名排成 1,10,2）"


def test_read_fact_log_lines_ignores_backups_outside_window(tmp_path: Path) -> None:
    """**超 7 天的备份不读**（与清理口径一致：留下的读得到，清掉的读不到）。"""
    log = tmp_path / "feishu-chain.jsonl"
    _write(log, _line(run_id="run_now") + "\n")
    _write(
        tmp_path / "feishu-chain.jsonl.2026-10-31.1.bak",
        _line(run_id="run_too_old") + "\n",
    )

    rows = rotation.read_fact_log_lines(log, keep_days=7, now=FIXED_NOW)

    assert [row["run_id"] for row in rows] == ["run_now"], "超窗备份不许读"


def test_read_fact_log_lines_keep_days_zero_reads_everything(tmp_path: Path) -> None:
    """`keep_days <= 0` ⇒ **不做日期过滤**（与「关闭清理」对齐 ⇒ 不误丢）。"""
    log = tmp_path / "feishu-chain.jsonl"
    _write(log, _line(run_id="run_now") + "\n")
    _write(
        tmp_path / "feishu-chain.jsonl.2020-01-01.1.bak",
        _line(run_id="run_ancient") + "\n",
    )

    rows = rotation.read_fact_log_lines(log, keep_days=0, now=FIXED_NOW)

    assert [row["run_id"] for row in rows] == ["run_ancient", "run_now"]


# ══════════════════════ 4. 读侧：坏行 / 不存在 / 故障 ══════════════════════


def test_read_fact_log_lines_skips_bad_lines(tmp_path: Path) -> None:
    """**坏行跳过**（一行脏数据不该让整份历史读不出来）。"""
    log = tmp_path / "feishu-chain.jsonl"
    _write(
        log,
        "\n".join(
            [
                _line(run_id="run_ok"),
                "这行是坏 JSON —— 跳过，不崩",
                "[1, 2, 3]",  # 不是 JSON 对象
                "",
                _line(run_id="run_ok2"),
            ]
        )
        + "\n",
    )

    rows = rotation.read_fact_log_lines(log, keep_days=7, now=FIXED_NOW)

    assert [row["run_id"] for row in rows] == ["run_ok", "run_ok2"]


def test_read_fact_log_lines_missing_file_returns_empty(tmp_path: Path) -> None:
    """文件不存在 ⇒ **空列表**（不是错误 ⇒「昨天没干活」是合法结论）。"""
    assert rotation.read_fact_log_lines(tmp_path / "nope.jsonl", now=FIXED_NOW) == []


def test_read_fact_log_lines_raises_when_nothing_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """文件在但**一个都读不出来** ⇒ 抛 `FactLogUnavailable`（**故障 ≠ 空**）。"""
    log = _write(tmp_path / "feishu-chain.jsonl", _line(run_id="run_ok") + "\n")

    def boom(*_args, **_kwargs):
        raise OSError("磁盘坏了")

    monkeypatch.setattr(rotation.Path, "read_text", boom)

    with pytest.raises(rotation.FactLogUnavailable):
        rotation.read_fact_log_lines(log, keep_days=7, now=FIXED_NOW)


# ══════════════════════ 5. 两个真实读者 ══════════════════════


def test_daily_chain_run_ids_spans_rotated_backup(tmp_path: Path) -> None:
    """日报兜底：轮转后**仍能数出「昨天派了几件」**（跨备份读）。

    **红线**：日报的「总派单」取自事实日志 ⇒ 轮转一次就少算 ⇒ **数字骗人**。
    """
    log = tmp_path / "feishu-chain.jsonl"
    today = date.today()
    yesterday = today - timedelta(days=1)
    # 昨天的两条记录已经轮转进备份（用相对日期，避免测试随日历过期）。
    _write(
        tmp_path / ("feishu-chain.jsonl." + yesterday.isoformat() + ".1.bak"),
        "\n".join(
            [
                _line(ts=yesterday.isoformat() + "T09:00:00", run_id="run_1", created=True),
                _line(ts=yesterday.isoformat() + "T10:00:00", run_id="run_2", created=True),
            ]
        )
        + "\n",
    )
    # 今天的一条在当前文件里。
    _write(log, _line(ts=today.isoformat() + "T09:00:00", run_id="run_3", created=True) + "\n")

    tz = daily._resolve_tz()
    ids = daily.chain_run_ids(log, date=yesterday.isoformat(), tz=tz)

    assert ids == ["run_1", "run_2"], "昨天的派单数必须完整（跨备份）"
    assert daily.chain_run_ids(log, date=today.isoformat(), tz=tz) == ["run_3"]


def test_console_chain_runs_spans_rotated_backup(tmp_path: Path) -> None:
    """控制台兜底：轮转后**老 run 仍在列表里**（跨备份读）。"""
    log = tmp_path / "feishu-chain.jsonl"
    today = date.today()
    yesterday = today - timedelta(days=1)
    _write(
        tmp_path / ("feishu-chain.jsonl." + yesterday.isoformat() + ".1.bak"),
        _line(ts=yesterday.isoformat() + "T09:00:00", run_id="run_old", created=True) + "\n",
    )
    _write(log, _line(ts=today.isoformat() + "T09:00:00", run_id="run_new", created=True) + "\n")

    runs = console.read_chain_runs(log)

    ids = [item["run_id"] for item in runs]
    assert "run_old" in ids, "轮转前的老 run 不许从列表里消失"
    assert "run_new" in ids


def test_console_chain_runs_missing_file_still_unavailable(tmp_path: Path) -> None:
    """文件不存在 ⇒ 仍抛 `ChainLogUnavailable`（控制台该回 503，不回空列表）。"""
    with pytest.raises(console.ChainLogUnavailable):
        console.read_chain_runs(tmp_path / "根本没有这个文件.jsonl")


# ══════════════════════ 6. 并发追加不崩（简单顺序模拟）══════════════════════


def test_repeated_appends_across_rotation_keep_all_records(tmp_path: Path) -> None:
    """反复追加（触发多次轮转）⇒ **一条记录都不许丢**（顺序模拟并发）。

    **怎么做**：连写 20 条，每写几条就把阈值压小 ⇒ 逼出多次轮转 ⇒
    最后读回来（当前文件 + 全部备份）应当仍是 20 条、顺序不乱。
    """
    log = tmp_path / "feishu-chain.jsonl"
    for index in range(20):
        chain.append_fact(
            log,
            {"dispatch_id": f"d{index}", "run_id": f"run_{index}", "created": True},
            rotate_max_bytes=200,
            now=FIXED_NOW,
        )

    rows = rotation.read_fact_log_lines(log, keep_days=7, now=FIXED_NOW)
    run_ids = [row["run_id"] for row in rows]

    assert len(run_ids) == 20, f"应有 20 条，实际 {len(run_ids)} 条"
    assert run_ids == [f"run_{i}" for i in range(20)], "顺序必须是写入顺序"
    assert len(list(tmp_path.glob("*.bak"))) >= 1, "这轮应当至少轮转过一次"


def test_rotation_of_10k_lines_is_fast(tmp_path: Path) -> None:
    """**量级对照**：1 万行的事实日志轮转 + 读回 **< 2 秒**（不许卡住网关）。"""
    log = tmp_path / "feishu-chain.jsonl"
    _write(
        log,
        "\n".join(
            _line(ts="2026-11-08T09:00:00", run_id=f"run_{i}", created=True)
            for i in range(10_000)
        )
        + "\n",
    )

    started = time.perf_counter()
    chain.append_fact(
        log,
        {"dispatch_id": "d", "run_id": "run_last", "created": True},
        rotate_max_bytes=1024,
        now=FIXED_NOW,
    )
    rows = rotation.read_fact_log_lines(log, keep_days=7, now=FIXED_NOW)
    elapsed = time.perf_counter() - started

    assert len(rows) == 10_001, "1 万行 + 1 条，一条都不许少"
    assert elapsed < 2.0, f"轮转+读回 1 万行花了 {elapsed:.3f}s —— 太慢"
