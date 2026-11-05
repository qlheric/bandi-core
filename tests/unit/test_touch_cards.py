"""飞书卡片构造（`v2.touch.cards`）—— 纯逻辑测试，零网络。

判据对应 TASK-020 §2.3 的「卡片」7 条。
"""

from __future__ import annotations

import json

import pytest

from v2.touch import cards


# ── 1. 派活确认卡：header 标题含 dispatch_id/run_id，有 1 个 element ──
def test_dispatch_ack_header_and_single_element():
    card = cards.build_dispatch_ack(
        dispatch_id="d-001",
        run_id="run-77",
        to="coding-bot",
        summary="把上周销售数据整理成一页",
        eta="10 分钟",
    )
    header = card["header"]["title"]["content"]
    assert "d-001" in header
    assert "run-77" in header
    assert len(card["elements"]) == 1
    cards.validate_card(card)


# ── 2. 审批卡：按钮数 == options 数；每个 value 可 json.loads 且 choice 对应 ──
def test_approval_card_button_count_and_values():
    options = ["继续", "取消", "改成只读"]
    card = cards.build_approval_card(
        card_id=3,
        item_id="item-9",
        run_id="run-88",
        title="要动生产库",
        text="清空生产库表",
        options=options,
    )
    buttons = [
        action
        for element in card["elements"]
        for action in element.get("actions", [])
        if action.get("tag") == "button"
    ]
    assert len(buttons) == len(options)
    # 飞书新版卡片回调要求 value 为对象（dict）
    parsed = [button["value"] for button in buttons]
    assert all(isinstance(item, dict) for item in parsed), parsed
    assert [item["choice"] for item in parsed] == options
    for item in parsed:
        assert item["action"] == "approval"
        assert item["card_id"] == 3
        assert item["item_id"] == "item-9"
    cards.validate_card(card)


# ── 3. 审批卡：第一个按钮 primary、取消按钮 danger ──
def test_approval_card_button_types():
    card = cards.build_approval_card(
        card_id=1,
        item_id="item-1",
        run_id="run-1",
        title="危险动作",
        text="上下文",
        options=["继续", "取消"],
    )
    actions = card["elements"][-1]["actions"]
    types = {action["text"]["content"]: action["type"] for action in actions}
    assert types["继续"] == "primary"
    assert types["取消"] == "danger"


# ── 4. 结果卡：cost_micro_usd=None ⇒ 卡片 JSON 文本里不出现 cost 字样 ──
def test_result_card_without_cost_has_no_cost_field():
    card = cards.build_result_card(
        run_id="run-5",
        status="succeeded",
        summary="干完了",
        evidence=["改了 3 个文件"],
        cost_micro_usd=None,
    )
    blob = json.dumps(card, ensure_ascii=False)
    assert "cost" not in blob
    assert "micro" not in blob
    cards.validate_card(card)


# ── 5. 结果卡：cost_micro_usd=12345 ⇒ 按 micro-USD 展示 ──
def test_result_card_with_cost_shows_micro_usd():
    card = cards.build_result_card(
        run_id="run-5",
        status="succeeded",
        summary="干完了",
        evidence=["改了 3 个文件"],
        cost_micro_usd=12345,
    )
    blob = json.dumps(card, ensure_ascii=False)
    assert "$" in blob or "micro" in blob
    assert "0.012345" in blob
    cards.validate_card(card)


# ── 6. 超长 summary/text/evidence 被截断到上限 ──
def test_truncation_limits():
    long_summary = "摘" * 500
    long_text = "本" * 2000
    long_evidence = "证" * 500

    # `_trunc` 的契约：截断后总长**正好** limit（limit-1 正文字 + 1 个 `…`）
    assert len(cards._trunc(long_summary, cards.SUMMARY_MAX)) == cards.SUMMARY_MAX
    assert len(cards._trunc(long_text, cards.TEXT_MAX)) == cards.TEXT_MAX
    assert len(cards._trunc(long_evidence, cards.EVIDENCE_MAX)) == cards.EVIDENCE_MAX
    assert cards._trunc(long_summary, cards.SUMMARY_MAX).endswith("…")
    # 不超长时原样返回
    assert cards._trunc("短", cards.SUMMARY_MAX) == "短"

    ack = cards.build_dispatch_ack(
        dispatch_id="d", run_id="r", to="t", summary=long_summary
    )
    ack_text = json.dumps(ack, ensure_ascii=False)
    assert "摘" * (cards.SUMMARY_MAX - 1) + "…" in ack_text

    approval = cards.build_approval_card(
        card_id=1, item_id="i", run_id="r", title="t", text=long_text, options=["继续"]
    )
    assert "本" * (cards.TEXT_MAX - 1) + "…" in json.dumps(approval, ensure_ascii=False)

    result = cards.build_result_card(
        run_id="r",
        status="succeeded",
        summary=long_summary,
        evidence=[long_evidence],
        cost_micro_usd=None,
    )
    assert "证" * (cards.EVIDENCE_MAX - 1) + "…" in json.dumps(result, ensure_ascii=False)


# ── 7. validate_card 对缺 header / 空 elements / button value 非 JSON 各抛 ValueError ──
def test_validate_card_rejects_broken_cards():
    good = cards.build_dispatch_ack(
        dispatch_id="d", run_id="r", to="t", summary="s"
    )

    no_header = {k: v for k, v in good.items() if k != "header"}
    with pytest.raises(ValueError):
        cards.validate_card(no_header)

    empty_elements = dict(good)
    empty_elements["elements"] = []
    with pytest.raises(ValueError):
        cards.validate_card(empty_elements)

    bad_value = json.loads(json.dumps(good))
    bad_value["elements"] = [
        {"tag": "action", "actions": [{"tag": "button", "value": "not-json"}]}
    ]
    with pytest.raises(ValueError):
        cards.validate_card(bad_value)


# ── 补充：日报卡金额口径 + 凭据红线 ──
def test_daily_card_cost_and_counts():
    card = cards.build_daily_card(
        date="2026-11-06",
        runs_total=5,
        succeeded=3,
        failed=1,
        denied=1,
        cost_micro_usd=None,
        pending_approvals=2,
        notes=["有个卡没回"],
    )
    blob = json.dumps(card, ensure_ascii=False)
    assert "cost" not in blob and "micro" not in blob
    assert "2026-11-06" in card["header"]["title"]["content"]
    assert "2" in blob
    cards.validate_card(card)


def test_validate_card_rejects_credential_field():
    card = cards.build_dispatch_ack(dispatch_id="d", run_id="r", to="t", summary="s")
    card["elements"][0]["token"] = "cli_secret_value"
    with pytest.raises(ValueError):
        cards.validate_card(card)
