"""T13-3c：结果卡补「耗时 + 用量」+ 审批卡超时提醒 —— 纯单测，零网络。

判据对应 TASK-039 §2：

**§1.1 结果卡补两项（取不到就不显示，绝不造数）**

1. 有 `tokens` ⇒ 卡上出现「用量 19,618 tokens」（千分位）；
2. 有 `duration_s` ⇒ 卡上出现「耗时 37.4s」（一位小数）；
3. `tokens=None` / `duration_s=None` ⇒ **整行不显示**；
4. `tokens=0` ⇒ **不显示**（不许出现「0 tokens」）；
5. M1 不可达 / 字段缺失 ⇒ 不显示、**不崩**；
6. 网关把耗时与用量**如实**传给卡片。

**§1.2 审批卡超时提醒（每张卡最多 1 次）**

7. 阈值内 ⇒ 不提醒；
8. 超阈值 ⇒ 提醒**一次**；
9. 第二次扫描 ⇒ **不再**提醒（幂等）；
10. 已 approved / rejected ⇒ **不提醒**；
11. 时间源**可注入**（假时钟，不真等）；
12. 线程崩了不许拖垮网关（异常只记日志）。

**R6 纪律**：成败判据**只有** worker 自述的 `success` / `reason_kind`。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2.touch import cards, events, gateway


# ────────────────────────── 测试替身 ──────────────────────────


class FakeApi:
    """记录所有发送动作的假 api（**不碰网络**）。"""

    def __init__(self) -> None:
        self.texts: list[tuple[str, str]] = []
        self.cards: list[tuple[str, dict]] = []
        self.fail_card = False

    def send_text(self, chat_id: str, text: str) -> str:
        self.texts.append((chat_id, text))
        return "om-text"

    def send_card(self, chat_id: str, card: dict) -> str:
        if self.fail_card:
            raise RuntimeError("飞书发不出去了")
        self.cards.append((chat_id, card))
        return "om-card"


class FakeRunner:
    """假 runner：返回**指定的**结果 dict。"""

    def __init__(self, result: dict | None = None) -> None:
        self.calls: list[tuple[dict, str]] = []
        self._result = result

    def __call__(self, dispatch: dict, event_id: str) -> dict:
        self.calls.append((dispatch, event_id))
        return dict(self._result or {"run_id": "run-1", "dispatch_id": "d-1"})


class FakeResolver:
    """假 resolver：返回**指定的**结果 dict。"""

    def __init__(self, result: dict | None = None) -> None:
        self.calls: list[tuple[int, str, bool]] = []
        self._result = result

    def __call__(self, card_id: int, item_id: str, approved: bool) -> dict:
        self.calls.append((card_id, item_id, approved))
        return dict(self._result if self._result is not None else {"ok": True})


class FakeM1:
    """假 M1 客户端 —— `get_run` 返回指定快照（或抛异常）。"""

    def __init__(self, snapshot=None, *, boom: Exception | None = None) -> None:
        self._snapshot = snapshot
        self._boom = boom
        self.calls: list[str] = []

    def get_run(self, run_id: str) -> dict:
        self.calls.append(run_id)
        if self._boom is not None:
            raise self._boom
        if self._snapshot is None:
            return {}
        return dict(self._snapshot)


class FakeClock:
    """**可注入**的假时钟（单调钟 + 墙钟）—— 测试**不真等**。"""

    def __init__(self, *, mono: float = 100.0, wall: float = 1_700_000_000.0) -> None:
        self.mono = mono
        self.wall = wall

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds


def _make_gateway(
    tmp_path: Path,
    *,
    runner=None,
    resolver=None,
    api=None,
    m1_client=None,
    clock=None,
):
    """造一个网关（去重表 / 事项会话映射 / 审批状态账都落在 `tmp_path` 里）。"""
    api = api if api is not None else FakeApi()
    runner = runner if runner is not None else FakeRunner()
    resolver = resolver if resolver is not None else FakeResolver()
    clock = clock if clock is not None else FakeClock()
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset({"ou_boss"}),
        dedupe_path=tmp_path / "feishu-events.jsonl",
        data_dir=tmp_path,
    )
    gw = gateway.Gateway(
        api,
        runner=runner,
        resolver=resolver,
        config=config,
        m1_client=m1_client,
        monotonic_fn=clock.monotonic,
        now_fn=clock.time,
    )
    return gw, api, runner, resolver, clock


def _msg(*, event_id: str = "evt-1", message_id: str = "om-1", chat_id: str = "oc-1"):
    """造一条已解析的入站消息。"""
    return events.InboundMessage(
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        open_id="ou_boss",
        text="帮我把上周销售数据整理成一页",
        is_p2p=True,
    )


def _worker_ok(**extra) -> dict:
    """一份「成功」的 worker 段。"""
    payload = {
        "success": True,
        "reason_kind": "completed",
        "session_id": "sess-1",
        "text_len": 6,
        "events": 3,
    }
    payload.update(extra)
    return payload


def _card_text(card: dict) -> str:
    """把一张卡片摊平成一段文本（便于断言「含某句话」）。"""
    return json.dumps(card, ensure_ascii=False)


def _result_card(tmp_path: Path, *, worker=None, tokens=None, duration_s=None, m1=None):
    """走一遍「消息 → 结果卡」路径 ⇒ 返回 `(卡片, api, clock)`。"""
    runner = FakeRunner(
        {
            "run_id": "run-metrics-1",
            "needs_approval": False,
            "worker": worker if worker is not None else _worker_ok(text="干完了"),
        }
    )
    gw, api, _runner, _resolver, clock = _make_gateway(
        tmp_path, runner=runner, m1_client=m1
    )
    result = gw.handle_message(_msg())
    assert result is not None
    assert result["status"] == "completed"
    assert len(api.cards) == 1
    return api.cards[0][1], api, clock, result


# ══════════════ §1.1：结果卡「用量 / 耗时」══════════════


def test_result_card_shows_tokens_with_thousands_separator():
    """判据 1：`tokens=19618` ⇒ 卡上出现「19,618 tokens」（千分位）。"""
    card = cards.build_result_card(
        run_id="run-1",
        status="成功",
        summary="干完了",
        evidence=[],
        cost_micro_usd=None,
        tokens=19618,
    )
    blob = _card_text(card)

    assert "19,618 tokens" in blob, blob
    cards.validate_card(card)


def test_result_card_shows_duration_with_one_decimal():
    """判据 2：`duration_s=37.42` ⇒ 卡上出现「耗时 37.4s」（一位小数）。"""
    card = cards.build_result_card(
        run_id="run-1",
        status="成功",
        summary="干完了",
        evidence=[],
        cost_micro_usd=None,
        duration_s=37.42,
    )
    blob = _card_text(card)

    assert "耗时 37.4s" in blob, blob
    cards.validate_card(card)


def test_result_card_shows_both_metrics_in_one_line():
    """判据 2（续）：两项都有 ⇒ **同一行**，`耗时 · 用量`。"""
    card = cards.build_result_card(
        run_id="run-1",
        status="成功",
        summary="干完了",
        evidence=[],
        cost_micro_usd=None,
        tokens=19618,
        duration_s=37.4,
    )
    blob = _card_text(card)

    assert "耗时 37.4s · 用量 19,618 tokens" in blob, blob


def test_result_card_omits_metrics_line_when_both_none():
    """判据 3：两项都 `None` ⇒ **整行不显示**（连「耗时」都不许出现）。"""
    card = cards.build_result_card(
        run_id="run-1",
        status="成功",
        summary="干完了",
        evidence=[],
        cost_micro_usd=None,
        tokens=None,
        duration_s=None,
    )
    blob = _card_text(card)

    assert "耗时" not in blob, blob
    assert "tokens" not in blob, blob
    cards.validate_card(card)


def test_result_card_omits_tokens_when_none_but_keeps_duration():
    """判据 3（续）：只有耗时 ⇒ 不出现「tokens」字样。"""
    card = cards.build_result_card(
        run_id="run-1",
        status="成功",
        summary="干完了",
        evidence=[],
        cost_micro_usd=None,
        tokens=None,
        duration_s=12.0,
    )
    blob = _card_text(card)

    assert "耗时 12.0s" in blob, blob
    assert "tokens" not in blob, blob


def test_result_card_never_shows_zero_tokens():
    """判据 4：`tokens=0` ⇒ **不显示**（不许出现「0 tokens」）。"""
    card = cards.build_result_card(
        run_id="run-1",
        status="成功",
        summary="干完了",
        evidence=[],
        cost_micro_usd=None,
        tokens=0,
        duration_s=5.0,
    )
    blob = _card_text(card)

    assert "0 tokens" not in blob, blob
    assert "tokens" not in blob, blob
    assert "耗时 5.0s" in blob, blob


# ══════════════ §1.1：网关侧取数（不造数 / 不崩）══════════════


def test_gateway_passes_tokens_and_duration_to_result_card(tmp_path):
    """判据 6：网关把 M1 的 `used_tokens` 与**实测耗时**如实传给卡片。"""
    m1 = FakeM1({"budget": {"used_tokens": 19618}})
    card, _api, _clock, result = _result_card(tmp_path, m1=m1)

    blob = _card_text(card)
    assert "用量 19,618 tokens" in blob, blob
    assert result["tokens"] == 19618
    # 假时钟没动 ⇒ 耗时 0.0s
    assert result["duration_s"] == pytest.approx(0.0)


def test_gateway_result_card_shows_elapsed_duration(tmp_path):
    """判据 6（续）：假时钟走 37.4s ⇒ 卡片显示「耗时 37.4s」。"""
    runner = FakeRunner(
        {
            "run_id": "run-dur-1",
            "needs_approval": False,
            "worker": _worker_ok(text="干完了"),
        }
    )
    clock = FakeClock()
    gw, api, _runner, _resolver, _clock = _make_gateway(
        tmp_path, runner=runner, clock=clock
    )

    # 跑 worker 之前把时钟往前拨（模拟 worker 跑了 37.4 秒）
    class _SlowRunner(FakeRunner):
        def __call__(self, dispatch, event_id):
            result = super().__call__(dispatch, event_id)
            clock.advance(37.4)
            return result

    gw._runner = _SlowRunner(
        {
            "run_id": "run-dur-1",
            "needs_approval": False,
            "worker": _worker_ok(text="干完了"),
        }
    )
    gw.handle_message(_msg())

    assert len(api.cards) == 1
    blob = _card_text(api.cards[0][1])
    assert "耗时 37.4s" in blob, blob


def test_gateway_omits_tokens_when_m1_unreachable(tmp_path):
    """判据 5：M1 不可达 ⇒ **不显示用量**、**不崩**（卡照发）。"""
    m1 = FakeM1(boom=RuntimeError("M1 连不上"))
    card, _api, _clock, result = _result_card(tmp_path, m1=m1)

    blob = _card_text(card)
    assert "tokens" not in blob, blob
    assert result["tokens"] is None


def test_gateway_omits_tokens_when_field_missing(tmp_path):
    """判据 5（续）：M1 快照里**缺 `budget.used_tokens`** ⇒ 不显示、不崩。"""
    m1 = FakeM1({"status": "succeeded"})
    card, _api, _clock, result = _result_card(tmp_path, m1=m1)

    assert "tokens" not in _card_text(card)
    assert result["tokens"] is None


def test_gateway_omits_tokens_when_no_m1_client(tmp_path):
    """判据 5（续）：**没有 M1 客户端** ⇒ 不显示用量（不猜）。"""
    card, _api, _clock, result = _result_card(tmp_path, m1=None)

    assert "tokens" not in _card_text(card)
    assert result["tokens"] is None


def test_gateway_never_shows_zero_tokens_from_m1(tmp_path):
    """判据 4（续）：M1 报 `used_tokens=0` ⇒ **不显示**（0 等于「没记上」）。"""
    m1 = FakeM1({"budget": {"used_tokens": 0}})
    card, _api, _clock, result = _result_card(tmp_path, m1=m1)

    assert "0 tokens" not in _card_text(card)
    assert result["tokens"] is None


# ══════════════ §1.2：审批卡超时提醒 ═══════════════


def _pending_approval_result(run_id: str = "run-approval-1", *, item_id: str = "item-9"):
    """一份「命中拦截」的 runner 结果。"""
    return {
        "needs_approval": True,
        "ask": {
            "title": "帮我删掉生产数据库",
            "text": "帮我删掉生产数据库",
            "options": ["继续", "取消"],
        },
        "card_id": 7,
        "run_id": run_id,
        "item_id": item_id,
    }


def _write_pending(tmp_path: Path, *, card_id: int = 7, item_id: str = "item-9",
                  created_epoch: float = 1_700_000_000.0, chat_id: str = "oc-1"):
    """在审批状态账里写一条「pending」记录（模拟网关发过一张审批卡）。"""
    path = tmp_path / gateway.APPROVAL_STATE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "kind": gateway.APPROVAL_KIND_PENDING,
        "card_id": card_id,
        "item_id": item_id,
        "run_id": "run-approval-1",
        "chat_id": chat_id,
        "title": "帮我删掉生产数据库",
        "status": "pending",
        "created_at": gateway._epoch_to_iso(created_epoch),
        "created_epoch": created_epoch,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def test_reminder_does_not_fire_within_threshold(tmp_path):
    """判据 7：还没到阈值（15 分钟）⇒ **不提醒**。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0 + 10 * 60)  # 才过 10 分钟
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )

    assert reminder.scan_once() == []
    assert api.cards == []


def test_reminder_fires_once_after_threshold(tmp_path):
    """判据 8：超过阈值（15 分钟）⇒ **提醒一次**。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0 + 16 * 60)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )

    reminded = reminder.scan_once()

    assert len(reminded) == 1
    assert len(api.cards) == 1
    _chat_id, card = api.cards[0]
    blob = _card_text(card)
    assert "审批提醒" in card["header"]["title"]["content"]
    assert "16 分钟" in blob, blob


def test_reminder_does_not_fire_twice(tmp_path):
    """判据 9：第二次扫描 ⇒ **不再**提醒（每张卡最多 1 次）。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0 + 16 * 60)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )

    assert len(reminder.scan_once()) == 1
    assert len(api.cards) == 1
    # 再扫一次（时间又过了 10 分钟）⇒ **不再**提醒
    clock.advance(600)
    assert reminder.scan_once() == []
    assert len(api.cards) == 1, "每张卡最多提醒一次"


def test_reminder_skips_approved_approval(tmp_path):
    """判据 10：已 approved ⇒ **不提醒**。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    path = tmp_path / gateway.APPROVAL_STATE_FILENAME
    with path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "kind": gateway.APPROVAL_KIND_DECIDED,
                    "card_id": 7,
                    "item_id": "item-9",
                    "status": "approved",
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0 + 60 * 60)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )

    assert reminder.scan_once() == []
    assert api.cards == []


def test_reminder_skips_rejected_approval(tmp_path):
    """判据 10（续）：已 rejected ⇒ **不提醒**。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    path = tmp_path / gateway.APPROVAL_STATE_FILENAME
    with path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "kind": gateway.APPROVAL_KIND_DECIDED,
                    "card_id": 7,
                    "item_id": "item-9",
                    "status": "rejected",
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0 + 60 * 60)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )

    assert reminder.scan_once() == []
    assert api.cards == []


def test_reminder_uses_injected_clock_without_real_waiting(tmp_path):
    """判据 11：**时间源可注入** ⇒ 测试不真等（假时钟直接跳）。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )

    assert reminder.scan_once() == []
    clock.advance(20 * 60)  # **只动假时钟** ⇒ 立刻跨过阈值
    assert len(reminder.scan_once()) == 1


def test_reminder_zero_threshold_disables_it(tmp_path):
    """判据 11（续）：阈值 `0` ⇒ **关闭**（不提醒、不起线程）。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0 + 999 * 60)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=0, now_fn=clock.time
    )

    assert reminder.enabled is False
    assert reminder.scan_once() == []
    assert api.cards == []
    assert reminder.start() is False


def test_reminder_survives_api_failure(tmp_path):
    """判据 12：飞书发不出去 ⇒ **不记已提醒**（下轮再试），且**不崩**。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    api = FakeApi()
    api.fail_card = True
    clock = FakeClock(wall=1_700_000_000.0 + 16 * 60)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )

    assert reminder.scan_once() == []
    # 没记 `reminded_at` ⇒ 发得出去的那轮还会再试
    path = tmp_path / gateway.APPROVAL_STATE_FILENAME
    kinds = [
        json.loads(line)["kind"]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert gateway.APPROVAL_KIND_REMINDER not in kinds


def test_reminder_thread_exception_does_not_crash(tmp_path):
    """判据 12（续）：线程体抛异常 ⇒ **只记日志**、线程不死。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)

    class BoomReminder(gateway.ApprovalReminder):
        def scan_once(self):
            raise RuntimeError("扫描炸了")

    clock = FakeClock(wall=1_700_000_000.0 + 16 * 60)
    reminder = BoomReminder(
        FakeApi(), data_dir=tmp_path, remind_minutes=15, interval_s=0.01,
        now_fn=clock.time,
    )
    assert reminder.start() is True
    # 线程还活着 ⇒ 没有被异常带走
    import time as _time

    _time.sleep(0.1)
    assert reminder._thread is not None and reminder._thread.is_alive()
    reminder.stop()


def test_gateway_records_approval_pending_in_state_log(tmp_path):
    """判据（网关侧）：发了审批卡 ⇒ **状态账里有一条 pending**（提醒线程才有的扫）。"""
    runner = FakeRunner(_pending_approval_result())
    gw, api, _runner, _resolver, _clock = _make_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result["status"] == "awaiting_approval"
    path = tmp_path / gateway.APPROVAL_STATE_FILENAME
    records = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    pending = [r for r in records if r["kind"] == gateway.APPROVAL_KIND_PENDING]
    assert len(pending) == 1
    assert pending[0]["card_id"] == 7
    assert pending[0]["item_id"] == "item-9"
    assert pending[0]["chat_id"] == "oc-1"


def test_gateway_records_decision_so_reminder_stops(tmp_path):
    """判据（网关侧）：点完按钮 ⇒ 状态账里记「已拍板」⇒ **不再提醒**。"""
    runner = FakeRunner(_pending_approval_result())
    resolver = FakeResolver({"decision": "approve", "run_status": "running"})
    gw, api, _runner, _resolver, _clock = _make_gateway(
        tmp_path, runner=runner, resolver=resolver
    )
    gw.handle_message(_msg())

    toast = gw.handle_card_action(
        events.ApprovalClick(
            event_id="evt-click-1",
            open_id="ou_boss",
            card_id=7,
            item_id="item-9",
            choice="继续",
            approved=True,
            run_id="run-approval-1",
        )
    )
    assert toast["type"] == "success"

    path = tmp_path / gateway.APPROVAL_STATE_FILENAME
    records = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    decided = [r for r in records if r["kind"] == gateway.APPROVAL_KIND_DECIDED]
    assert len(decided) == 1
    assert decided[0]["status"] == "approved"


def test_reminder_card_has_no_buttons(tmp_path):
    """提醒卡**不带按钮** —— 点提醒卡不该误触发审批。"""
    _write_pending(tmp_path, created_epoch=1_700_000_000.0)
    api = FakeApi()
    clock = FakeClock(wall=1_700_000_000.0 + 16 * 60)
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=15, now_fn=clock.time
    )
    reminder.scan_once()

    _chat_id, card = api.cards[0]
    buttons = [
        action
        for element in card.get("elements") or []
        for action in element.get("actions") or []
    ]
    assert buttons == [], card
    cards.validate_card(card)
