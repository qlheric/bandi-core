"""每日日报（TASK-031 / T12a ⇒ TASK-033 / T12c）—— 聚合口径 + CLI 行为 + 开机自启。

**测什么**

1. `v2.touch.daily.aggregate` 的**口径**（成功 / 失败 / 被否 / 进行中 / token）；
2. **坏数据不崩**（缺 status ⇒ 跳过 + note）；
3. `render_card` 与 `cards.build_daily_card` **同构**；
4. CLI：**`--dry-run` 不发卡**、**M1 不可达 ⇒ 不发卡 + 非 0 退出**；
5. `next_9am` 的**纯函数**行为；
6. `install_autostart.ps1` 的**日报启动项**（VBS + cmd + 幂等 + 卸载）；
7. **TASK-033 备注区红线**：卡上只许出现人话（无 URL / 异常类名 / JSON / run_id）。

**零网络、零飞书、零真 M1** —— 全部注入假对象 / 临时目录。
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from v2.touch import cards, daily

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = REPO_ROOT / "scripts"
INSTALL_PS1 = SCRIPTS / "install_autostart.ps1"


def _load_daily_report():
    """按文件路径加载 `scripts/daily_report.py`（`scripts/` 不是包）。"""
    path = SCRIPTS / "daily_report.py"
    spec = importlib.util.spec_from_file_location("_t12a_daily_report", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


dr = _load_daily_report()


# ══════════════════════ 替身 ══════════════════════


class FakeApi:
    """假发送端 —— 记录发了哪些卡（**绝不碰真飞书**）。"""

    def __init__(self) -> None:
        self.cards: list[tuple[str, dict]] = []
        self.texts: list[tuple[str, str]] = []

    def send_card(self, chat_id: str, card) -> str:
        self.cards.append((chat_id, dict(card)))
        return f"om_fake_{len(self.cards)}"

    def send_text(self, chat_id: str, text: str) -> str:
        self.texts.append((chat_id, text))
        return f"om_fake_text_{len(self.texts)}"


class FakeM1:
    """假 M1 客户端 —— 按 run_id 返回快照。

    `raise_for` 里的 run_id ⇒ 抛该异常（模拟 404 / 连不上）。
    """

    def __init__(
        self, snapshots: dict | None = None, *, raise_for: dict | None = None
    ) -> None:
        self.snapshots = dict(snapshots or {})
        self.raise_for = dict(raise_for or {})
        self.calls: list[str] = []

    def get_run(self, run_id: str):
        self.calls.append(run_id)
        if run_id in self.raise_for:
            raise self.raise_for[run_id]
        return dict(
            self.snapshots.get(run_id, {"run_id": run_id, "status": "succeeded"})
        )


class FakeM1Error(RuntimeError):
    """模拟 `M1ClientError`（带 `status`；`status=None` ⇒ 连不上）。"""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = None
        self._error_code = None


def _run(status: str, *, reason: str = "completed", tokens: int = 0) -> dict:
    """造一条 M1 run 快照（字段名对齐契约）。"""
    return {
        "run_id": f"run-{status}-{reason}-{tokens}",
        "status": status,
        "termination": {"reason": reason},
        "budget": {"used_tokens": tokens},
    }


def _fact_line(ts: str, run_id: str) -> str:
    """造一条「建 run」事实行。"""
    return json.dumps(
        {"ts": ts, "run_id": run_id, "created": True}, ensure_ascii=False
    )


def _note_lines(card: dict) -> list[str]:
    """取卡片里 **note element** 的每一行（备注区灰字）。

    **没有 note element ⇒ 空列表**（TASK-033 判据 8）。
    """
    lines: list[str] = []
    for element in card.get("elements") or []:
        if not isinstance(element, dict) or element.get("tag") != "note":
            continue
        for item in element.get("elements") or []:
            content = item.get("content") if isinstance(item, dict) else None
            if isinstance(content, str):
                lines.extend(content.split("\n"))
    return lines


def _card_text(card: dict) -> str:
    """整张卡的可读文本（正文 + 备注），用来断言「有没有出现某样东西」。"""
    return json.dumps(card, ensure_ascii=False)


# ══════════════════════ 1. aggregate：口径 ══════════════════════


def test_aggregate_counts_all_succeeded():
    """全成功 ⇒ total/succeeded 对得上，其余为 0。"""
    runs = [_run("succeeded", tokens=100), _run("succeeded", tokens=200)]
    stats = daily.aggregate(runs, date="2026-11-05")

    assert stats.total == 2
    assert stats.succeeded == 2
    assert stats.failed == 0
    assert stats.denied == 0
    assert stats.pending == 0
    assert stats.tokens == 300
    assert stats.cost_micro_usd is None


def test_aggregate_separates_denied_from_failed():
    """`approval_denied` **不算执行失败** ⇒ 单独一类。"""
    runs = [
        _run("failed", reason="tool_error"),
        _run("failed", reason="approval_denied"),
        _run("cancelled", reason="approval_denied"),
    ]
    stats = daily.aggregate(runs, date="2026-11-05")

    assert stats.failed == 1, "只有 tool_error 那条算执行失败"
    assert stats.denied == 2, "approval_denied 两条都算被否"
    assert stats.succeeded == 0
    # 恒等式：total == 成功 + 失败 + 被否 + 进行中 + 其它 + 跳过 + 取不到
    assert stats.total == (
        stats.succeeded
        + stats.failed
        + stats.denied
        + stats.pending
        + stats.other
        + stats.skipped
        + stats.unresolved
    )


def test_aggregate_pending_is_not_counted_as_terminal():
    """进行中（running / waiting_approval）⇒ 只报数，**不进终态**。"""
    runs = [
        _run("running"),
        _run("waiting_approval"),
        _run("paused"),
        _run("degraded"),
        _run("created"),
    ]
    stats = daily.aggregate(runs, date="2026-11-05")

    assert stats.pending == 5
    assert stats.succeeded == 0
    assert stats.failed == 0
    assert stats.denied == 0
    # 「待你拍板」只认 waiting_approval（老板不用为正在跑的活动手）。
    assert stats.pending_approvals == 1


def test_aggregate_sums_tokens_and_keeps_cost_none():
    """token 求和；`cost_micro_usd` **恒为 None**（无价格源）。"""
    runs = [_run("succeeded", tokens=10), _run("failed", tokens=5)]
    stats = daily.aggregate(runs, date="2026-11-05")

    assert stats.tokens == 15
    assert stats.cost_micro_usd is None


def test_aggregate_skips_run_without_status_and_records_note():
    """缺 status 的 run ⇒ **跳过 + note**，**不崩**。"""
    runs = [
        {"run_id": "run-1"},
        _run("succeeded", tokens=7),
        {"run_id": "run-2", "status": ""},
    ]
    stats = daily.aggregate(runs, date="2026-11-05")

    assert stats.succeeded == 1
    assert stats.total == 3
    assert stats.skipped == 2
    assert any("缺 status" in note for note in stats.notes), stats.notes
    assert any("2 条" in note for note in stats.notes), stats.notes


def test_aggregate_with_empty_list_is_zero_but_legal():
    """空列表 ⇒ total=0（**合法的「昨天没干活」**，卡片仍可发）。"""
    stats = daily.aggregate([], date="2026-11-05")

    assert stats.total == 0
    assert stats.succeeded == 0
    assert stats.failed == 0
    assert stats.denied == 0
    assert stats.pending == 0
    assert stats.tokens == 0
    assert stats.notes == ()

    # 卡片仍然**合法**（能发出去）。
    card = daily.render_card(stats)
    cards.validate_card(card)


def test_aggregate_skips_non_mapping_entries_without_crashing():
    """不是 JSON 对象的条目 ⇒ 跳过 + note，不崩。"""
    runs = [None, "字符串", _run("succeeded")]
    stats = daily.aggregate(runs, date="2026-11-05")

    assert stats.succeeded == 1
    assert stats.skipped == 2
    assert stats.notes


def test_aggregate_with_unresolved_in_total_but_not_in_buckets():
    """**取不到 M1 的** run ⇒ 算进「总派单」，**不进任何分项**，并记进 notes。

    **为什么**：M1 重启后老 run 会 404。若总数只数取到的那些 ⇒
    「总派单 3」而事实日志明明记了 6 件 ⇒ **数字骗人**。
    """
    stats = daily.aggregate([_run("succeeded")], date="2026-11-05", unresolved=2)

    assert stats.total == 3, "总派单该含取不到的那 2 条"
    assert stats.unresolved == 2
    assert stats.succeeded == 1
    assert stats.failed == 0
    assert stats.denied == 0
    assert stats.pending == 0
    assert any("查不到" in note for note in stats.notes), stats.notes


# ══════════════════════ 2. render_card ══════════════════════


def test_render_card_matches_build_daily_card_shape():
    """`render_card` 的返回与 `cards.build_daily_card` **同构**。"""
    stats = daily.aggregate([_run("succeeded", tokens=3)], date="2026-11-05")
    card = daily.render_card(stats)

    expected = cards.build_daily_card(
        date="2026-11-05",
        runs_total=1,
        succeeded=1,
        failed=0,
        denied=0,
        cost_micro_usd=None,
        pending_approvals=0,
        notes=(),
        tokens=3,
    )

    assert card["header"]["title"]["content"] == expected["header"]["title"]["content"]
    assert len(card["elements"]) == len(expected["elements"])
    assert (
        card["elements"][0]["text"]["content"]
        == expected["elements"][0]["text"]["content"]
    )
    cards.validate_card(card)


def test_render_card_has_no_amount_field():
    """**无价格源 ⇒ 卡片里不许出现金额字段**。"""
    stats = daily.aggregate([_run("succeeded", tokens=3)], date="2026-11-05")
    blob = _card_text(daily.render_card(stats))

    assert "金额" not in blob
    assert "$" not in blob
    assert "cost" not in blob


# ══════════════════ 3. TASK-033：备注区只许出现人话 ══════════════════


def test_three_404_notes_become_one_human_sentence():
    """判据 1：3 条 404 ⇒ **备注恰好 1 条**、含「3 条」、**不含**技术细节。

    **为什么**：老板 2026-11-06 18:55 截图 —— 备注区印的是
    `M1ClientError: GET http://… ⇒ HTTP 404: {"error":…}`
    ⇒ 那不是汇报，是日志。**技术细节一律不许上卡**。
    """
    details = [
        "run_aaa 取不到：M1ClientError: GET http://127.0.0.1:18085/runs/run_aaa"
        ' ⇒ HTTP 404: {"error":{"code":"not_found"}}'
        for _ in range(3)
    ]
    stats = daily.aggregate(
        [_run("succeeded")],
        date="2026-11-06",
        unresolved=3,
        unresolved_details=details,
    )
    card = daily.render_card(stats)

    lines = _note_lines(card)
    assert len(lines) == 1, lines
    assert "3 条" in lines[0], lines
    for banned in ("http", "M1ClientError", '{"', "run_"):
        assert banned not in lines[0], lines


def test_connection_error_note_says_cannot_reach_without_raw_exception():
    """判据 2：1 条连接错误 ⇒ 备注含「连不上」，且**不含异常原文**。"""
    detail = (
        "run_bbb 取不到：M1ClientError: GET http://127.0.0.1:18085/runs/run_bbb"
        " ⇒ Connection refused"
    )
    stats = daily.aggregate(
        [_run("succeeded")],
        date="2026-11-06",
        unresolved=1,
        unresolved_details=[detail],
    )
    card = daily.render_card(stats)

    lines = _note_lines(card)
    assert len(lines) == 1, lines
    assert "连不上" in lines[0], lines
    for banned in ("http", "M1ClientError", "Connection refused", "run_"):
        assert banned not in lines[0], lines


def test_notes_are_at_most_three_lines_and_eighty_chars():
    """判据 3：备注**总数 ≤ 3 行**、**每行 ≤ 80 字**。"""
    notes = [
        "一条很长的说明" * 20,
        "第二条也很长的说明" * 20,
        "第三条",
        "第四条（该被砍掉）",
    ]
    stats = daily.aggregate(
        [_run("succeeded")], date="2026-11-06", unresolved=0
    )
    card = cards.build_daily_card(
        date="2026-11-06",
        runs_total=1,
        succeeded=1,
        failed=0,
        denied=0,
        cost_micro_usd=None,
        pending_approvals=0,
        notes=notes,
    )

    lines = _note_lines(card)
    assert len(lines) <= 3, lines
    assert all(len(line) <= 80 for line in lines), lines


def test_technical_details_are_kept_in_log_payload_not_on_card():
    """**明细只进日志**：`stats_payload["details"]` 有原文，卡上没有。"""
    detail = (
        "run_ccc 取不到：M1ClientError: GET http://127.0.0.1:18085/runs/run_ccc"
        ' ⇒ HTTP 404: {"error":{"code":"not_found"}}'
    )
    stats = daily.aggregate(
        [_run("succeeded")],
        date="2026-11-06",
        unresolved=1,
        unresolved_details=[detail],
    )

    payload = daily.stats_payload(stats, ts="2026-11-06T09:00:00", sent=True)
    assert any("run_ccc" in item for item in payload["details"]), payload

    blob = _card_text(daily.render_card(stats))
    assert "run_ccc" not in blob, blob
    assert "http://" not in blob, blob


def test_humanize_notes_never_leaks_url_or_exception_class():
    """**红线总闸**：任何形状的技术细节都不许出现在人话句里。"""
    nasty = [
        "M1ClientError: GET http://127.0.0.1:18085/runs/x ⇒ HTTP 404: {\"error\":1}",
        "Traceback (most recent call last): ...",
        "run_deadbeef-0000-1111-2222-333344445555 取不到",
        "requests.exceptions.ConnectionError",
    ]
    human, details = daily.humanize_notes(nasty, unresolved=4)

    assert len(details) == 4, details
    for line in human:
        for banned in (
            "http://",
            "M1ClientError",
            '{"',
            "run_",
            "Traceback",
            "127.0.0.1",
        ):
            assert banned not in line, line


def test_humanize_notes_counts_are_not_undercounted():
    """**计数不许少报**：明细被截断时，差出来的条数归「其它」类。"""
    human, _details = daily.humanize_notes([], unresolved=3)
    assert len(human) == 1, human
    assert "3 条" in human[0], human


def test_card_title_is_boss_facing():
    """判据 6：标题是「班底日报 · 日期」（**不再是「日报 日期」**）。"""
    stats = daily.aggregate([_run("succeeded")], date="2026-11-06")
    title = daily.render_card(stats)["header"]["title"]["content"]

    assert "班底日报" in title, title
    assert "2026-11-06" in title, title


def test_card_body_is_three_plain_sentences():
    """正文是老板视角的三行短句（不再有「总派单：」这种工程口径词）。"""
    stats = daily.aggregate(
        [_run("succeeded"), _run("failed", reason="tool_error"), _run("failed", reason="approval_denied")],
        date="2026-11-06",
    )
    body = daily.render_card(stats)["elements"][0]["text"]["content"]

    assert "昨天共派：3 件" in body, body
    assert "成功 1 · 失败 1 · 你否掉 1" in body, body
    assert "待你拍板：0" in body, body


# ══════════════════ 4. CLI：--dry-run 不发 ══════════════════


def test_dry_run_does_not_send_any_card(tmp_path: Path, capsys):
    """判据 8：`--dry-run` ⇒ `send_card` 被调 **0 次**，且打印了 stats + 卡片。"""
    fact_log = tmp_path / "chain.jsonl"
    fact_log.write_text(_fact_line("2026-11-05T10:00:00", "run-x") + "\n", encoding="utf-8")

    api = FakeApi()
    client = FakeM1({"run-x": _run("succeeded", tokens=42)})

    code = dr.main(
        [
            "--dry-run",
            "--date",
            "2026-11-05",
            "--fact-log",
            str(fact_log),
        ],
        client=client,
        api=api,
        chat_id="oc_test",
        now=datetime(2026, 11, 6, 9, 0, 0),
    )

    assert code == 0
    assert api.cards == [], f"dry-run **不许**发卡，实际发了 {len(api.cards)} 张"
    out = capsys.readouterr().out
    assert "昨天共派：1 件" in out, out
    assert '"tokens": 42' in out, out
    assert "班底日报 · 2026-11-05" in out, out


def test_once_sends_exactly_one_card_to_the_given_chat(tmp_path: Path):
    """`--once` ⇒ 恰好发**一张**卡到指定会话。"""
    fact_log = tmp_path / "chain.jsonl"
    fact_log.write_text(
        "\n".join(
            [
                _fact_line("2026-11-05T10:00:00", "run-a"),
                _fact_line("2026-11-05T11:00:00", "run-b"),
                # 不在这一天的行 ⇒ 不该被算进来。
                _fact_line("2026-11-04T11:00:00", "run-c"),
                # 不是「建 run」事实行（没有 created 字段）⇒ 不该被算进来。
                json.dumps(
                    {"ts": "2026-11-05T12:00:00", "run_id": "run-d", "terminal": "x"},
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    api = FakeApi()
    client = FakeM1(
        {
            "run-a": _run("succeeded", tokens=10),
            "run-b": _run("failed", reason="tool_error", tokens=5),
        }
    )

    code = dr.main(
        [
            "--once",
            "--date",
            "2026-11-05",
            "--fact-log",
            str(fact_log),
        ],
        client=client,
        api=api,
        chat_id="oc_owner",
        now=datetime(2026, 11, 6, 9, 0, 0),
    )

    assert code == 0
    assert len(api.cards) == 1, api.cards
    chat_id, card = api.cards[0]
    assert chat_id == "oc_owner"
    assert "昨天共派：2 件" in card["elements"][0]["text"]["content"]
    assert sorted(client.calls) == ["run-a", "run-b"], client.calls


# ══════════════════ 5. CLI：M1 不可达 ⇒ 不发 ══════════════════


def test_m1_unreachable_skips_the_report_and_returns_nonzero(
    tmp_path: Path, capsys
):
    """判据 9：M1 不可达 ⇒ **不发卡**、退出码**非 0**、日志含 `report_skipped_m1_unreachable`。"""
    fact_log = tmp_path / "chain.jsonl"
    fact_log.write_text(_fact_line("2026-11-05T10:00:00", "run-x") + "\n", encoding="utf-8")

    api = FakeApi()
    client = FakeM1({}, raise_for={"run-x": FakeM1Error("连不上 M1", status=None)})

    code = dr.main(
        [
            "--once",
            "--date",
            "2026-11-05",
            "--fact-log",
            str(fact_log),
        ],
        client=client,
        api=api,
        chat_id="oc_owner",
        now=datetime(2026, 11, 6, 9, 0, 0),
    )

    assert code != 0, "M1 不可达 ⇒ 退出码该非 0"
    assert api.cards == [], "M1 不可达 ⇒ **不许**发卡（绝不发全是 0 的假日报）"

    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert dr.SKIPPED_M1_UNREACHABLE in combined, combined


def test_single_run_404_does_not_block_the_whole_report(tmp_path: Path):
    """**单个** run 查不到（404）⇒ 跳过那条，其余照常统计（日报仍发出）。

    **且卡上只有人话**（TASK-033）—— 404 的技术细节**不许上卡**。
    """
    fact_log = tmp_path / "chain.jsonl"
    fact_log.write_text(
        "\n".join(
            [
                _fact_line("2026-11-05T10:00:00", "run-a"),
                _fact_line("2026-11-05T11:00:00", "run-gone"),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    api = FakeApi()
    client = FakeM1(
        {"run-a": _run("succeeded", tokens=3)},
        raise_for={"run-gone": FakeM1Error("404", status=404)},
    )

    code = dr.main(
        [
            "--once",
            "--date",
            "2026-11-05",
            "--fact-log",
            str(fact_log),
        ],
        client=client,
        api=api,
        chat_id="oc_owner",
        now=datetime(2026, 11, 6, 9, 0, 0),
    )

    assert code == 0, "单个 run 404 不该让整张日报失败"
    assert len(api.cards) == 1
    card = api.cards[0][1]
    body = card["elements"][0]["text"]["content"]
    # **总派单按"派出去"算**（2 件，含取不到的那 1 件）—— 否则数字骗人。
    assert "昨天共派：2 件" in body, body
    # 分项只算取到的那 1 条。
    assert "成功 1" in body, body
    # **TASK-033**：取不到的那条 ⇒ 卡上只留人话句，**不许出现 run_id / 异常原文**。
    note_text = "\n".join(_note_lines(card))
    assert "1 条" in note_text, note_text
    assert "run-gone" not in note_text, note_text
    assert "M1ClientError" not in note_text, note_text
    assert "http://" not in note_text, note_text


def test_send_failure_is_not_retried(tmp_path: Path):
    """发送失败 ⇒ **不重试**（只试一次），退出码非 0。"""

    class BoomApi(FakeApi):
        def __init__(self) -> None:
            super().__init__()
            self.attempts = 0

        def send_card(self, chat_id: str, card) -> str:
            self.attempts += 1
            raise RuntimeError("飞书抽风")

    fact_log = tmp_path / "chain.jsonl"
    fact_log.write_text(_fact_line("2026-11-05T10:00:00", "run-x") + "\n", encoding="utf-8")

    api = BoomApi()
    client = FakeM1({"run-x": _run("succeeded")})

    code = dr.main(
        [
            "--once",
            "--date",
            "2026-11-05",
            "--fact-log",
            str(fact_log),
        ],
        client=client,
        api=api,
        chat_id="oc_owner",
        now=datetime(2026, 11, 6, 9, 0, 0),
    )

    assert code != 0
    assert api.attempts == 1, f"日报发失败**不许重试**，实际试了 {api.attempts} 次"


# ══════════════════ 6. next_9am（纯函数） ══════════════════


def test_next_9am_before_nine_is_today():
    """当天 09:00 **还没到** ⇒ 下一次就是**今天** 09:00。"""
    now = datetime(2026, 11, 6, 8, 30, 0)
    target = dr.next_9am(now)

    assert target == datetime(2026, 11, 6, 9, 0, 0)
    assert target.date() == now.date()


def test_next_9am_after_nine_is_tomorrow():
    """当天 09:00 **已过** ⇒ 下一次是**明天** 09:00（跨日）。"""
    now = datetime(2026, 11, 6, 9, 30, 0)
    target = dr.next_9am(now)

    assert target == datetime(2026, 11, 7, 9, 0, 0)
    assert target.date() == now.date() + timedelta(days=1)


def test_next_9am_exactly_nine_is_now():
    """正好 09:00:00 ⇒ 就是此刻（等 0 秒 ⇒ 立刻发）。"""
    now = datetime(2026, 11, 6, 9, 0, 0)
    assert dr.next_9am(now) == now


def test_yesterday_date_is_the_previous_day():
    """日报统计的是**昨天**。"""
    now = datetime(2026, 11, 6, 9, 0, 0)
    assert dr.yesterday_date(now) == "2026-11-05"


# ══════════════════ 7. 事实日志读取 ══════════════════


def test_read_run_ids_ignores_bad_lines_and_dedupes(tmp_path: Path):
    """坏行跳过、重复 run_id 去重、只有带 `created` 的行算数。"""
    fact_log = tmp_path / "chain.jsonl"
    fact_log.write_text(
        "\n".join(
            [
                "{不是 JSON",
                _fact_line("2026-11-05T10:00:00", "run-a"),
                _fact_line("2026-11-05T10:00:00", "run-a"),
                json.dumps(
                    {"ts": "2026-11-05T11:00:00", "run_id": "run-b", "created": False},
                    ensure_ascii=False,
                ),
                json.dumps(
                    {"ts": "2026-11-05T12:00:00", "run_id": "run-c", "terminal": "x"},
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    tz = dr._shanghai()
    ids = dr.read_run_ids(fact_log, date="2026-11-05", tz=tz)

    assert ids == ["run-a", "run-b"], ids


def test_read_run_ids_missing_file_returns_empty(tmp_path: Path):
    """事实日志不存在 ⇒ 空列表（**不是错误**）。"""
    tz = dr._shanghai()
    assert dr.read_run_ids(tmp_path / "nope.jsonl", date="2026-11-05", tz=tz) == []


def test_read_owner_chat_takes_first_allowed_chat(tmp_path: Path):
    """日报会话 = `allowed_chat_ids[0]`。"""
    allow = tmp_path / "allow.json"
    allow.write_text(
        json.dumps(
            {"owner_open_ids": ["ou_x"], "allowed_chat_ids": ["oc_1", "oc_2"]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert dr.read_owner_chat(allow) == "oc_1"


def test_read_owner_chat_missing_file_returns_empty(tmp_path: Path):
    """白名单文件没有 ⇒ 空串（⇒ 调用方不发，不许乱发）。"""
    assert dr.read_owner_chat(tmp_path / "nope.json") == ""


# ══════════════════ 8. --loop：睡到点（非轮询） ══════════════════


def test_loop_sleeps_until_nine_then_sends_once(tmp_path: Path):
    """`--loop`：先**睡到点**（不轮询），醒来发一张。"""
    fact_log = tmp_path / "chain.jsonl"
    fact_log.write_text(_fact_line("2026-11-05T10:00:00", "run-x") + "\n", encoding="utf-8")

    api = FakeApi()
    client = FakeM1({"run-x": _run("succeeded", tokens=1)})
    slept: list[float] = []

    clock = {"now": datetime(2026, 11, 6, 8, 0, 0)}

    def _now_factory() -> datetime:
        return clock["now"]

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        # 睡醒后把时钟推到 09:00（模拟真睡了一觉）。
        clock["now"] = clock["now"] + timedelta(seconds=seconds)

    code = dr.run_loop(
        client_factory=lambda: client,
        api_factory=lambda: api,
        chat_id="oc_owner",
        fact_log=fact_log,
        tz=dr._shanghai(),
        now_factory=_now_factory,
        sleep=_sleep,
        max_iterations=1,
    )

    assert code == 0
    assert slept and slept[0] == 3600.0, f"该睡到 09:00（3600 秒），实际睡了 {slept}"
    assert len(api.cards) == 1, api.cards
    # 统计的是**昨天**（11-05）。
    assert "班底日报 · 2026-11-05" in api.cards[0][1]["header"]["title"]["content"]


# ══════════════════ 9. CLI 参数 ══════════════════


def test_cli_requires_exactly_one_mode():
    """`--dry-run` / `--once` / `--loop` **互斥且必选一个**。"""
    with pytest.raises(SystemExit):
        dr.main([])
    with pytest.raises(SystemExit):
        dr.main(["--dry-run", "--once"])


# ══════════════════ 10. 安装脚本：日报启动项 ══════════════════


def _pwsh() -> str:
    """找 pwsh / powershell（找不到就跳过 —— 本机必有，但测试不该因此误报红）。"""
    for name in ("pwsh", "powershell"):
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            if not directory:
                continue
            candidate = Path(directory) / (name + ".exe")
            if candidate.is_file():
                return str(candidate)
    pytest.skip("本机没有 pwsh / powershell")


def _run_install(args: list[str]) -> subprocess.CompletedProcess:
    """跑 install 脚本，拿真实退出码与输出。"""
    return subprocess.run(
        [_pwsh(), "-NoProfile", "-File", str(INSTALL_PS1), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_install_writes_daily_cmd_and_vbs(tmp_path: Path):
    """装一次 ⇒ 日报 cmd 与**第二个 VBS**（与网关并存）都写出来。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    daily_cmd = tmp_path / "daily_report.cmd"

    proc = _run_install(
        [
            "-Action",
            "install",
            "-StartupDir",
            str(startup),
            "-DailyCmd",
            str(daily_cmd),
        ]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    # ① 日报 cmd 存在，内容对。
    assert daily_cmd.is_file(), f"该生成日报 cmd：{proc.stdout}{proc.stderr}"
    cmd_text = daily_cmd.read_text(encoding="ascii")
    assert "daily_report.py" in cmd_text, cmd_text
    assert "--loop" in cmd_text, cmd_text
    assert "daily-report.log" in cmd_text, cmd_text

    # ② Startup 里**两个** VBS：网关 + 日报（并存）。
    gateway_vbs = startup / "bandi-feishu-gateway.vbs"
    daily_vbs = startup / "bandi-daily-report.vbs"
    assert gateway_vbs.is_file(), f"该保留网关启动项：{proc.stdout}{proc.stderr}"
    assert daily_vbs.is_file(), f"该生成日报启动项：{proc.stdout}{proc.stderr}"

    vbs_text = daily_vbs.read_text(encoding="ascii")
    assert str(daily_cmd) in vbs_text, "日报 VBS 该指向日报 cmd 的绝对路径"
    assert "WScript.Shell" in vbs_text
    assert '", 0, False' in vbs_text, "日报 VBS 该隐藏窗口（Run 的第二参为 0）"


def test_install_is_idempotent_with_daily_item(tmp_path: Path):
    """重复 install **幂等**（跑两次都成功，产物一致）。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    daily_cmd = tmp_path / "daily_report.cmd"
    args = [
        "-Action",
        "install",
        "-StartupDir",
        str(startup),
        "-DailyCmd",
        str(daily_cmd),
    ]

    assert _run_install(args).returncode == 0
    first_vbs = (startup / "bandi-daily-report.vbs").read_text(encoding="ascii")
    first_cmd = daily_cmd.read_text(encoding="ascii")

    assert _run_install(args).returncode == 0
    assert (startup / "bandi-daily-report.vbs").read_text(encoding="ascii") == first_vbs
    assert daily_cmd.read_text(encoding="ascii") == first_cmd


def test_uninstall_removes_both_vbs_but_keeps_daily_cmd(tmp_path: Path):
    """uninstall 删**两个** VBS，但**日报 cmd 保留**（数据不删）。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    daily_cmd = tmp_path / "daily_report.cmd"
    install_args = [
        "-StartupDir",
        str(startup),
        "-DailyCmd",
        str(daily_cmd),
    ]
    assert _run_install(["-Action", "install", *install_args]).returncode == 0

    proc = _run_install(["-Action", "uninstall", *install_args])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (startup / "bandi-feishu-gateway.vbs").exists(), "网关 VBS 该被删"
    assert not (startup / "bandi-daily-report.vbs").exists(), "日报 VBS 该被删"
    assert daily_cmd.is_file(), "日报 cmd 该保留（不许顺手删数据）"


def test_status_requires_both_items_installed(tmp_path: Path):
    """status：两个都装好 ⇒ exit 0；只装网关 ⇒ 明确说未安装 + exit 非 0。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    daily_cmd = tmp_path / "daily_report.cmd"
    common = ["-StartupDir", str(startup), "-DailyCmd", str(daily_cmd)]

    # 只装网关（日报 VBS 不写）⇒ 不许假绿。
    assert _run_install(["-Action", "install", *common]).returncode == 0
    (startup / "bandi-daily-report.vbs").unlink()

    proc = _run_install(["-Action", "status", *common])
    combined = proc.stdout + proc.stderr
    assert proc.returncode != 0, combined
    assert "未安装" in combined, combined

    # 两个都装好 ⇒ exit 0。
    assert _run_install(["-Action", "install", *common]).returncode == 0
    proc = _run_install(["-Action", "status", *common])
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_daily_cmd_is_pure_ascii(tmp_path: Path):
    """日报 cmd：**纯 ASCII**（cmd 用系统 ANSI 码页读 ⇒ 中文会被当命令执行）。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    daily_cmd = tmp_path / "daily_report.cmd"
    assert (
        _run_install(
            [
                "-Action",
                "install",
                "-StartupDir",
                str(startup),
                "-DailyCmd",
                str(daily_cmd),
            ]
        ).returncode
        == 0
    )

    raw = daily_cmd.read_bytes()
    non_ascii = [b for b in raw if b > 127]
    assert not non_ascii, f"日报 cmd 含非 ASCII 字节：{non_ascii[:20]}"
