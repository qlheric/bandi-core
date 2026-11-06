"""T11c：飞书网关的**结果卡 / 审批卡**闭环 —— 纯单测，零网络。

判据对应 TASK-024 §2.4 的 8 条：

1. `needs_approval=True` ⇒ 发**审批卡**（2 个按钮、`value` 含 run_id），
   **没有接单卡**，`status="awaiting_approval"`；
2. worker 成功 ⇒ 结果卡文案含「成功」+ run_id + reason_kind；
3. worker 失败（`reason_kind="timeout"`）⇒ 结果卡含「失败」；
   **断言不看 stderr**（stderr 有内容但 `success=True` ⇒ 仍判成功）；
4. 无 worker ⇒ 仍发**接单卡**（回归）；
5. 结果卡 `cost_micro_usd` 缺省 ⇒ 卡片里**不出现**金额字样；
6. 审批点「继续」⇒ resolver 返回带 worker 结果 ⇒ 发**结果卡** + toast success；
7. 审批点「取消」⇒ toast 含「取消」、**不发**结果卡；
8. `chain.include_text` 缺省**不改变** worker 键集；`True` 时带 `text` 且 ≤2000 字。

**R6 纪律**：成败判据**只有** worker 自述的 `success` / `reason_kind` ——
本文件里**绝不**出现「看 stderr 判失败」的断言。
"""

from __future__ import annotations

import json
from pathlib import Path

from v2.chain import WORKER_TEXT_MAX, run_dispatch
from v2.touch import events, gateway
from v2.worker.headless import WorkerResult


# ────────────────────────── 测试替身 ──────────────────────────


class FakeApi:
    """记录所有发送动作的假 api（**不碰网络**）。"""

    def __init__(self) -> None:
        self.texts: list[tuple[str, str]] = []
        self.cards: list[tuple[str, dict]] = []

    def send_text(self, chat_id: str, text: str) -> str:
        self.texts.append((chat_id, text))
        return "om-text"

    def send_card(self, chat_id: str, card: dict) -> str:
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


def _make_gateway(tmp_path: Path, *, runner=None, resolver=None, api=None):
    """造一个网关（去重表与事项会话映射都落在 `tmp_path` 里）。"""
    api = api if api is not None else FakeApi()
    runner = runner if runner is not None else FakeRunner()
    resolver = resolver if resolver is not None else FakeResolver()
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset({"ou_boss"}),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(api, runner=runner, resolver=resolver, config=config)
    return gw, api, runner, resolver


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


def _click(
    *,
    event_id: str = "evt-click-1",
    card_id: int = 7,
    item_id: str = "item-9",
    choice: str = "继续",
    run_id: str = "run-approval-2",
):
    """造一次卡片点击（`card_id` 与审批卡发出去的那张**一致**）。"""
    return events.ApprovalClick(
        event_id=event_id,
        open_id="ou_boss",
        card_id=card_id,
        item_id=item_id,
        choice=choice,
        approved=choice == "继续",
        run_id=run_id,
    )


def _card_text(card: dict) -> str:
    """把一张卡片摊平成一段文本（便于断言「含某句话」）。"""
    return json.dumps(card, ensure_ascii=False)


def _buttons(card: dict) -> list[dict]:
    """取出卡片里所有 button。"""
    found: list[dict] = []
    for element in card.get("elements") or []:
        for action in element.get("actions") or []:
            if action.get("tag") == "button":
                found.append(action)
    return found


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


def _approval_result(run_id: str, *, item_id: str = "item-9") -> dict:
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


# ══════════════ 判据 1：命中拦截 ⇒ 审批卡（不是接单卡）══════════════


def test_needs_approval_sends_approval_card_not_ack_card(tmp_path):
    """判据 1：`needs_approval=True` ⇒ 发**审批卡**（2 按钮、value 含 run_id）。

    **不发接单卡** ⇒ 标题里不该有「已接单」；`status="awaiting_approval"`。
    """
    runner = FakeRunner(_approval_result("run-approval-1"))
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "awaiting_approval"
    assert result["needs_approval"] is True
    # **只发一张卡**
    assert len(api.cards) == 1
    _chat_id, card = api.cards[0]
    title = card["header"]["title"]["content"]
    assert "待审批" in title
    assert "已接单" not in title, "命中拦截时**不该**发接单卡"
    # 按钮：两个（继续 / 取消），`value` 里带 run_id
    buttons = _buttons(card)
    assert len(buttons) == 2
    values = [button["value"] for button in buttons]
    assert all(isinstance(value, dict) for value in values)
    assert all(value["run_id"] == "run-approval-1" for value in values)
    assert {value["choice"] for value in values} == {"继续", "取消"}


# ══════════════ 判据 2：worker 成功 ⇒ 结果卡 ══════════════


def test_worker_success_sends_result_card(tmp_path):
    """判据 2：worker 成功 ⇒ 结果卡含「成功」+ run_id + reason_kind。"""
    runner = FakeRunner(
        {
            "run_id": "run-worker-1",
            "needs_approval": False,
            "worker": _worker_ok(text="干完了：收到两个字", text_len=8),
        }
    )
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "completed"
    assert len(api.cards) == 1
    _chat_id, card = api.cards[0]
    blob = _card_text(card)
    assert "成功" in card["header"]["title"]["content"]
    assert "run-worker-1" in blob
    assert "completed" in blob
    # 文本摘要进了卡片
    assert "干完了：收到两个字" in blob
    # **不是**接单卡
    assert "已接单" not in card["header"]["title"]["content"]


# ══════════════ 补充：结果卡的模板颜色（成功绿 / 失败红）══════════════


def test_result_card_template_is_green_on_success(tmp_path):
    """补充：成功 ⇒ 卡片头**绿色**（不是红色）。

    (`v2.touch.cards` 按英文 status 挑模板 ⇒ 中文「成功」会被判成 red；
    网关侧已显式修正 ⇒ 这里钉住。)
    """
    runner = FakeRunner(
        {
            "run_id": "run-green-1",
            "needs_approval": False,
            "worker": _worker_ok(text="干完了"),
        }
    )
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)

    gw.handle_message(_msg())

    _chat_id, card = api.cards[0]
    assert card["header"]["template"] == "green"


def test_result_card_template_is_red_on_failure(tmp_path):
    """补充：失败 ⇒ 卡片头**红色**。"""
    runner = FakeRunner(
        {
            "run_id": "run-red-1",
            "needs_approval": False,
            "worker": {
                "success": False,
                "reason_kind": "error",
                "session_id": "sess-3",
                "text_len": 0,
                "events": 0,
            },
        }
    )
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)

    gw.handle_message(_msg())

    _chat_id, card = api.cards[0]
    assert card["header"]["template"] == "red"


# ══════════════ 判据 3：worker 失败 ⇒ 失败卡（R6：只看自述）══════════════


def test_worker_failure_reason_timeout_sends_failure_result_card(tmp_path):
    """判据 3：`reason_kind="timeout"` ⇒ 结果卡含「失败」。"""
    runner = FakeRunner(
        {
            "run_id": "run-fail-1",
            "needs_approval": False,
            "worker": {
                "success": False,
                "reason_kind": "timeout",
                "session_id": "sess-2",
                "text_len": 0,
                "events": 1,
            },
        }
    )
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "completed"
    _chat_id, card = api.cards[0]
    assert "失败" in card["header"]["title"]["content"]
    assert "timeout" in _card_text(card)


def test_success_is_not_decided_by_stderr(tmp_path):
    """判据 3（续 · **R6**）：stderr 有内容但 `success=True` ⇒ **仍判成功**。

    （dsh 成功跑时 stderr 里也有插件告警 ⇒ 拿 stderr 判会**每一次都误判失败**。）
    """
    runner = FakeRunner(
        {
            "run_id": "run-stderr-1",
            "needs_approval": False,
            "worker": _worker_ok(
                text="答完了",
                # **干扰项**：worker 段里带了 stderr 噪声，但判据不看它。
                stderr="dsh-mnemon@0.5.8 与 dsh 0.2.1-rc.5 不匹配",
            ),
        }
    )
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "completed"
    _chat_id, card = api.cards[0]
    assert "成功" in card["header"]["title"]["content"]
    assert "失败" not in card["header"]["title"]["content"]


# ══════════════ 判据 4：无 worker ⇒ 仍发接单卡（回归）══════════════


def test_no_worker_still_sends_dispatch_ack_card(tmp_path):
    """判据 4（回归）：没有 worker ⇒ 仍发**接单卡**，status=dispatched。

    （T11b-1/T11b-3 的既有行为**一字不变**。）
    """
    gw, api, runner, _resolver = _make_gateway(tmp_path)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "dispatched"
    assert result["needs_approval"] is False
    assert len(api.cards) == 1
    _chat_id, card = api.cards[0]
    assert card["header"]["title"]["content"].startswith("已接单")
    assert result["ack_sent"] is True


# ══════════════ 判据 5：没有成本数据 ⇒ 不造数 ══════════════


def test_result_card_has_no_amount_when_cost_is_missing(tmp_path):
    """判据 5：worker 没有成本数据 ⇒ 结果卡里**不出现**金额字样。

    （没有价目表就不许瞎写钱 —— 与治理口径一致。）
    """
    runner = FakeRunner(
        {
            # run_id **不含** "cost" 字样（免得断言被自己的名字带偏）。
            "run_id": "run-amount-1",
            "needs_approval": False,
            "worker": _worker_ok(text="干完了"),
        }
    )
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)

    gw.handle_message(_msg())

    _chat_id, card = api.cards[0]
    blob = _card_text(card)
    assert "cost" not in blob.lower()
    assert "金额" not in blob
    assert "$" not in blob


# ══════════════ 判据 6：审批点「继续」⇒ 结果卡 ══════════════


def test_approval_continue_with_worker_result_sends_result_card(tmp_path):
    """判据 6：点「继续」⇒ resolver 返回带 worker ⇒ 发**结果卡** + toast success。

    **前置**：这条消息命中过拦截 ⇒ 派单时把「事项 → 会话」记下来了
    （`ApprovalClick` 不带 chat_id ⇒ 结果卡靠反查会话发出去）。
    """
    runner = FakeRunner(_approval_result("run-approval-2"))
    resolver = FakeResolver(
        {
            "decision": "approve",
            "run_status": "running",
            "worker": _worker_ok(text="删完了（模拟）", text_len=9),
        }
    )
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner, resolver=resolver)

    # ① 先走消息路径（命中拦截 ⇒ 发审批卡 + 记「事项 → 会话」）
    gw.handle_message(_msg(event_id="evt-a1", message_id="om-a1", chat_id="oc-chat-1"))
    assert len(api.cards) == 1

    # ② 再点「继续」
    toast = gw.handle_card_action(_click(item_id="item-9", run_id="run-approval-2"))

    assert toast["type"] == "success"
    # **区分性**断言：旧文案「已收到：继续」**不含**「正在执行」⇒ 测得住。
    assert "正在执行" in toast["content"]
    # resolver 被调了（card_id 与审批卡一致）
    assert len(resolver.calls) == 1
    assert resolver.calls[0] == (7, "item-9", True)
    # **结果卡**发出来了（第二张卡）
    assert len(api.cards) == 2
    chat_id, card = api.cards[1]
    assert chat_id == "oc-chat-1", "结果卡必须发回原来的会话"
    assert "成功" in card["header"]["title"]["content"]
    assert "run-approval-2" in _card_text(card)
    assert "删完了（模拟）" in _card_text(card)


# ══════════════ 判据 7：审批点「取消」⇒ 不发结果卡 ══════════════


def test_approval_cancel_does_not_send_result_card(tmp_path):
    """判据 7：点「取消」⇒ toast 含「取消」、**不发**结果卡。"""
    runner = FakeRunner(_approval_result("run-approval-3"))
    resolver = FakeResolver({"decision": "deny", "run_status": "failed", "worker": None})
    gw, api, _runner, _resolver = _make_gateway(tmp_path, runner=runner, resolver=resolver)

    gw.handle_message(_msg(event_id="evt-a2", message_id="om-a2", chat_id="oc-chat-1"))
    assert len(api.cards) == 1

    toast = gw.handle_card_action(
        _click(item_id="item-9", run_id="run-approval-3", choice="取消")
    )

    assert toast["type"] == "success"
    # **逐字**断言：旧文案「已收到：取消」≠「已取消」⇒ 测得住。
    assert toast["content"] == "已取消"
    assert "正在执行" not in toast["content"]
    assert resolver.calls == [(7, "item-9", False)]
    # **没有**结果卡（还是只有那张审批卡）
    assert len(api.cards) == 1


# ══════════════ 判据 8：chain.include_text ══════════════


class _StubClient:
    """假 M1 客户端（**不发 HTTP**）—— 只回 run_id。"""

    def start_run(self, spec, *, require_approval: bool = False) -> dict:
        return {"run_id": "stub-run-1", "created": True}


def _fake_worker(text: str) -> WorkerResult:
    """假 worker（**不跑 dsh**）—— 返回一个可预期的 `WorkerResult`。"""
    return WorkerResult(
        text=text,
        session_id="sess-x",
        success=True,
        reason_kind="completed",
        events=2,
    )


def _dispatch(prompt: str = "干点活") -> dict:
    """造一张派单。"""
    return {
        "to": "coding-bot",
        "type": "dispatch",
        "status": "pending",
        "due": "2026-11-06 23:59",
        "summary": "干点活",
        "prompt": prompt,
        "dedup_key": "feishu:evt-t11c",
    }


def test_include_text_default_keeps_worker_key_set_unchanged(tmp_path):
    """判据 8（前一半）：`include_text` 缺省 ⇒ worker 段的键集**一字不差**。

    （既有断言 `set(worker) == {success, reason_kind, session_id, text_len, events}`
    必须继续成立。）
    """
    result = run_dispatch(
        _dispatch(),
        dispatch_id="t11c-1",
        client=_StubClient(),
        fact_log=tmp_path / "chain.jsonl",
        worker=lambda prompt: _fake_worker("答完了"),
    )

    assert set(result["worker"]) == {
        "success",
        "reason_kind",
        "session_id",
        "text_len",
        "events",
    }
    assert "text" not in result["worker"]


def test_include_text_true_adds_truncated_text(tmp_path):
    """判据 8（后一半）：`include_text=True` ⇒ 带 `text` 且**≤2000 字**。"""
    long_text = "啊" * 5000
    result = run_dispatch(
        _dispatch(),
        dispatch_id="t11c-2",
        client=_StubClient(),
        fact_log=tmp_path / "chain.jsonl",
        worker=lambda prompt: _fake_worker(long_text),
        include_text=True,
    )

    worker = result["worker"]
    assert "text" in worker
    assert len(worker["text"]) == WORKER_TEXT_MAX
    assert worker["text"].endswith("…")
    # 其它键**一个都没少**
    assert set(worker) == {
        "success",
        "reason_kind",
        "session_id",
        "text_len",
        "events",
        "text",
    }


def test_include_text_true_keeps_short_text_untouched(tmp_path):
    """判据 8（补）：文本**不超上限** ⇒ **一字不改**（不许被截）。"""
    result = run_dispatch(
        _dispatch(),
        dispatch_id="t11c-3",
        client=_StubClient(),
        fact_log=tmp_path / "chain.jsonl",
        worker=lambda prompt: _fake_worker("短答复"),
        include_text=True,
    )

    assert result["worker"]["text"] == "短答复"
