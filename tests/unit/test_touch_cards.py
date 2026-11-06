"""飞书卡片构造（`v2.touch.cards`）—— 纯逻辑测试，零网络。

判据对应 TASK-020 §2.3 的「卡片」7 条，
日报卡另加 TASK-033 §2.2 的**可读性**口径（老板视角）。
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


# ══════════════════ TASK-033：日报卡的可读性 ══════════════════


def _daily_card(**kwargs):
    """造一张日报卡（默认值是「昨天共派 5 件」那种正常情况）。"""
    base = {
        "date": "2026-11-06",
        "runs_total": 5,
        "succeeded": 3,
        "failed": 1,
        "denied": 1,
        "cost_micro_usd": None,
        "pending_approvals": 2,
        "notes": (),
    }
    base.update(kwargs)
    return cards.build_daily_card(**base)


def _note_lines(card) -> list[str]:
    """取备注区（note 灰字）的每一行。"""
    lines: list[str] = []
    for element in card.get("elements") or []:
        if not isinstance(element, dict) or element.get("tag") != "note":
            continue
        for item in element.get("elements") or []:
            content = item.get("content") if isinstance(item, dict) else None
            if isinstance(content, str):
                lines.extend(content.split("\n"))
    return lines


def test_daily_card_shows_tokens_with_thousands_separator():
    """判据 4：`tokens=19618` ⇒ 卡上出现「19,618 tokens」（千分位）。"""
    card = _daily_card(tokens=19618)
    body = card["elements"][0]["text"]["content"]

    assert "19,618 tokens" in body, body
    cards.validate_card(card)


def test_daily_card_omits_tokens_when_none():
    """判据 5：`tokens=None` ⇒ **不出现 "tokens" 字样**。"""
    card = _daily_card(tokens=None)
    blob = json.dumps(card, ensure_ascii=False)

    assert "tokens" not in blob, blob
    cards.validate_card(card)


def test_daily_card_title_is_boss_facing():
    """判据 6：标题是「班底日报 · 日期」（老板一眼认得出这是日报）。"""
    title = _daily_card()["header"]["title"]["content"]

    assert "班底日报" in title, title
    assert "2026-11-06" in title, title


def test_daily_card_body_is_three_plain_sentences():
    """正文是老板视角的三行短句（不是工程口径词）。"""
    body = _daily_card()["elements"][0]["text"]["content"]

    assert "昨天共派：5 件" in body, body
    assert "成功 3 · 失败 1 · 你否掉 1" in body, body
    assert "待你拍板：2" in body, body


def test_daily_card_has_no_amount_when_cost_is_none():
    """判据 7：`cost_micro_usd=None` ⇒ 不出现金额 / cost 字样。"""
    blob = json.dumps(_daily_card(), ensure_ascii=False)

    assert "金额" not in blob, blob
    assert "$" not in blob, blob
    assert "cost" not in blob, blob


def test_daily_card_with_empty_notes_renders_no_note_element():
    """判据 8：空 notes ⇒ **不渲染 note element**（卡片干净）。"""
    card = _daily_card(notes=())

    assert _note_lines(card) == [], card
    assert all(element.get("tag") != "note" for element in card["elements"]), card
    cards.validate_card(card)


def test_daily_card_notes_are_capped_at_three_lines_of_eighty_chars():
    """判据 3：备注 ≤ 3 行、每行 ≤ 80 字（超长被截断）。"""
    card = _daily_card(
        notes=[
            "很长的说明" * 40,
            "第二条很长的说明" * 40,
            "第三条",
            "第四条（该被砍掉）",
        ]
    )
    lines = _note_lines(card)

    assert len(lines) <= 3, lines
    assert all(len(line) <= 80 for line in lines), lines
