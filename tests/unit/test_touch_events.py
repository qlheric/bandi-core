"""飞书事件映射（`v2.touch.events`）—— 纯逻辑测试，零网络。

判据对应 TASK-020 §2.3 的「事件」6 条。
"""

from __future__ import annotations

import json

from v2.touch import events


def _text_payload(
    *,
    event_type: str = "im.message.receive_v1",
    message_type: str = "text",
    sender_type: str = "user",
    open_id: str = "ou_boss",
    text: str = "帮我把上周销售数据整理成一页",
    chat_type: str = "p2p",
    content: str | None = None,
) -> dict:
    """造一个飞书 `im.message.receive_v1` 形状的 payload。"""
    return {
        "schema": "2.0",
        "header": {"event_type": event_type, "event_id": "evt-1001"},
        "event": {
            "sender": {
                "sender_id": {"open_id": open_id},
                "sender_type": sender_type,
            },
            "message": {
                "message_id": "om-2002",
                "chat_id": "oc-3003",
                "chat_type": chat_type,
                "message_type": message_type,
                "content": content
                if content is not None
                else json.dumps({"text": text}, ensure_ascii=False),
            },
        },
    }


def _action_payload(value, *, event_id: str = "evt-4004", open_id: str = "ou_boss") -> dict:
    """造一个飞书 `card.action.trigger` 形状的 payload。"""
    return {
        "schema": "2.0",
        "header": {"event_type": "card.action.trigger", "event_id": event_id},
        "event": {
            "operator": {"operator_id": {"open_id": open_id}},
            "action": {"value": value},
        },
    }


# ── 8. 文本消息解析：字段正确 ──
def test_parse_message_event_fields():
    msg = events.parse_message_event(_text_payload())
    assert msg is not None
    assert msg.event_id == "evt-1001"
    assert msg.message_id == "om-2002"
    assert msg.chat_id == "oc-3003"
    assert msg.open_id == "ou_boss"
    assert msg.text == "帮我把上周销售数据整理成一页"
    assert msg.is_p2p is True


# ── 9. 非 text 消息 ⇒ None（其它事件类型同理）──
def test_non_text_message_returns_none():
    assert events.parse_message_event(_text_payload(message_type="image")) is None
    assert events.parse_message_event(_text_payload(event_type="card.action.trigger")) is None
    # content 坏 JSON / 空文本 ⇒ None
    assert events.parse_message_event(_text_payload(content="{not json")) is None
    assert events.parse_message_event(_text_payload(content=json.dumps({"text": "  "}))) is None


# ── 10. sender_type=="app" ⇒ None；bot_open_id 相同 ⇒ None ──
def test_self_loop_guards():
    assert events.parse_message_event(_text_payload(sender_type="app")) is None
    assert events.parse_message_event(_text_payload(open_id="ou_bot"), bot_open_id="ou_bot") is None
    # 不同 open_id ⇒ 照常解析
    assert events.parse_message_event(_text_payload(open_id="ou_human"), bot_open_id="ou_bot") is not None


# ── 11. message_to_dispatch：dedup_key / status / prompt / summary ──
def test_message_to_dispatch_shape():
    msg = events.parse_message_event(_text_payload(text="一" * 200))
    assert msg is not None
    dispatch = events.message_to_dispatch(msg)
    assert dispatch["dedup_key"] == "feishu:evt-1001"
    assert dispatch["status"] == "pending"
    assert dispatch["type"] == "dispatch"
    assert dispatch["prompt"] == msg.text
    assert len(dispatch["summary"]) <= 80
    assert dispatch["to"] == "coding-bot"
    assert dispatch["due"]


# ── 12. 卡片回调：继续 ⇒ approved=True；取消 ⇒ False ──
def test_card_action_approved_flags():
    click = events.parse_card_action_event(
        _action_payload(
            {"action": "approval", "card_id": 3, "item_id": "item-9", "choice": "继续"}
        )
    )
    assert click is not None
    assert click.approved is True
    assert click.choice == "继续"
    assert click.card_id == 3
    assert click.item_id == "item-9"
    assert click.event_id == "evt-4004"
    assert click.open_id == "ou_boss"

    cancel = events.parse_card_action_event(
        _action_payload(
            {"action": "approval", "card_id": 3, "item_id": "item-9", "choice": "取消"}
        )
    )
    assert cancel is not None
    assert cancel.approved is False


# ── 13. 卡片回调 value 坏 JSON / 未知 choice / 缺 item_id ⇒ None ──
def test_card_action_rejects_bad_payloads():
    assert events.parse_card_action_event(_action_payload("{not json")) is None
    assert (
        events.parse_card_action_event(
            _action_payload(
                {"action": "approval", "card_id": 3, "item_id": "i", "choice": "随便"}
            )
        )
        is None
    )
    assert (
        events.parse_card_action_event(
            _action_payload({"action": "approval", "card_id": 3, "choice": "继续"})
        )
        is None
    )
    assert (
        events.parse_card_action_event(
            _action_payload({"action": "approval", "item_id": "i", "choice": "继续"})
        )
        is None
    )
    # 事件类型不对 ⇒ None
    assert (
        events.parse_card_action_event(
            {"header": {"event_type": "im.message.receive_v1", "event_id": "e"}, "event": {}}
        )
        is None
    )


# ── 补充：value 是 JSON 字符串时也能解析（飞书两种都给）──
def test_card_action_accepts_json_string_value():
    value = json.dumps(
        {"action": "approval", "card_id": 1, "item_id": "item-1", "choice": "继续"},
        ensure_ascii=False,
    )
    click = events.parse_card_action_event(_action_payload(value))
    assert click is not None
    assert click.approved is True


# ── 补充：卡片按钮 value 与解析器闭环（构造出来的卡点得动）──
def test_card_value_round_trip():
    from v2.touch import cards

    card = cards.build_approval_card(
        card_id=7,
        item_id="item-7",
        run_id="run-7",
        title="要动生产库",
        text="清空生产库",
        options=["继续", "取消"],
    )
    button = card["elements"][-1]["actions"][0]
    click = events.parse_card_action_event(_action_payload(button["value"]))
    assert click is not None
    assert click.card_id == 7
    assert click.item_id == "item-7"
    assert click.approved is True
