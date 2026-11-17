"""飞书事件 → 业务意图 —— **纯映射**，零网络 / 零文件 IO / 零凭据。

做的是「飞书推过来的原始 payload → 本层能懂的结构」：

* `im.message.receive_v1`（有人发消息）→ `InboundMessage` → `message_to_dispatch`
  ⇒ 一张待建的派单；
* `card.action.trigger`（有人点卡片按钮）→ `ApprovalClick`
  ⇒ 一个待交给 `v2.chain.resolve_approval` 的审批决定。

**本层不自己判**「同意/拒绝该不该生效」—— 只把「人点了什么」翻译出来，
真正的生效判定在 `v2.chain.resolve_approval`（走 M1 PEP）。
本层也**不建 run**（那是 T11b 的 `gateway.py`），更**不存状态**（R1）。

防自环（硬规则 2）：`sender_type == "app"` ⇒ 一律忽略 —— 机器人自己发出去的消息
不许再进链，否则会无限循环；给了 `bot_open_id` 时，发送者 open_id 相同也忽略。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Sequence

#: 只处理这两个事件类型（其余一律 `None`）。
MESSAGE_EVENT_TYPE = "im.message.receive_v1"
CARD_ACTION_EVENT_TYPE = "card.action.trigger"

#: 审批卡的合法选项 —— 与 `v2.touch.cards.APPROVAL_OPTIONS`、
#: `v2.chain.resolve_approval` 的默认 `ask_options` 一致。
CHOICE_CONTINUE = "继续"
CHOICE_CANCEL = "取消"
APPROVAL_CHOICES: frozenset[str] = frozenset({CHOICE_CONTINUE, CHOICE_CANCEL})

#: 派单 summary 的长度上限（`message_to_dispatch` 用）。
DISPATCH_SUMMARY_MAX = 80


@dataclass(frozen=True)
class InboundMessage:
    """已解析的一条飞书消息（**只带本层要用的字段**）。"""

    event_id: str
    message_id: str
    chat_id: str
    open_id: str
    text: str
    is_p2p: bool
    #: 重放消息的原事件 id；非空表示这是 replay（去重用新 id，派单仍用原 id）。
    replay_of: str = ""


@dataclass(frozen=True)
class ApprovalClick:
    """一次卡片按钮点击（`approved` 已由 `choice` 推出，**不代表已生效**）。

    **`run_id`**（TASK-022 §3.0）：真审批入口 `v2.chain.resolve_approval` 要的是
    `run_id`（**不收 `card_id`**）⇒ 它必须跟着按钮一起回到点击回调里
    ⇒ 发卡时写进按钮 `value`，点击时从 `value` 取。
    **带缺省值 `""`** ⇒ 旧构造方式（不传 run_id）依然合法，不破坏既有行为。
    """

    event_id: str
    open_id: str
    card_id: int
    item_id: str
    choice: str
    approved: bool
    run_id: str = ""


def _default_due() -> str:
    """默认截止时间：当天 23:59（`<年>-<月>-<日> 23:59`）。

    「当天」取**本机当前日期**（本层无状态，但截止时间本身必须来自真实时间，
    不能编）。
    """
    now = datetime.now()
    return f"{now.year:04d}-{now.month:02d}-{now.day:02d} 23:59"


def _header(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    header = payload.get("header")
    return header if isinstance(header, Mapping) else {}


def _event(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    event = payload.get("event")
    return event if isinstance(event, Mapping) else {}


def parse_message_event(
    payload: Mapping[str, Any],
    *,
    bot_open_id: str | None = None,
) -> InboundMessage | None:
    """`im.message.receive_v1` → `InboundMessage`；**不该处理的一律 `None`**。

    返回 `None` 的情形（都**不是异常** —— 事件流里混着别的东西很正常）：

    * `header.event_type` 不是 `im.message.receive_v1`；
    * `message_type != "text"`（T11b 会回一句「暂只支持文本」）；
    * `sender.sender_type == "app"`（**防自环**：机器人自己的消息）；
    * 给了 `bot_open_id` 且发送者 open_id 与之相同（同样是防自环）；
    * `content` 不是 JSON 字符串 / 解析失败 / 文本为空；
    * 关键字段缺失（`event_id` / `message_id` / `chat_id` / `open_id`）。
    """
    if not isinstance(payload, Mapping):
        return None
    header = _header(payload)
    if header.get("event_type") != MESSAGE_EVENT_TYPE:
        return None

    event = _event(payload)
    message = event.get("message")
    if not isinstance(message, Mapping):
        return None
    if message.get("message_type") != "text":
        return None

    sender = event.get("sender")
    if not isinstance(sender, Mapping):
        return None
    # 防自环：机器人（app）自己发的消息不进链
    if sender.get("sender_type") == "app":
        return None

    sender_id = sender.get("sender_id")
    if not isinstance(sender_id, Mapping):
        return None
    open_id = sender_id.get("open_id")
    if not isinstance(open_id, str) or not open_id:
        return None
    if bot_open_id and open_id == bot_open_id:
        return None

    raw_content = message.get("content")
    if not isinstance(raw_content, str) or not raw_content:
        return None
    try:
        content = json.loads(raw_content)
    except (TypeError, ValueError):
        return None
    if not isinstance(content, Mapping):
        return None
    text = content.get("text")
    if not isinstance(text, str) or not text.strip():
        return None

    event_id = header.get("event_id")
    message_id = message.get("message_id")
    chat_id = message.get("chat_id")
    if not isinstance(event_id, str) or not event_id:
        return None
    if not isinstance(message_id, str) or not message_id:
        return None
    if not isinstance(chat_id, str) or not chat_id:
        return None

    return InboundMessage(
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        open_id=open_id,
        text=text,
        is_p2p=message.get("chat_type") == "p2p",
    )


def message_to_dispatch(
    msg: InboundMessage,
    *,
    to: str = "coding-bot",
    due: str | None = None,
) -> dict[str, Any]:
    """一条入站消息 → **待建派单的 dict**（不建 run、不落盘）。

    产出的字段与点将台派单语义对齐：

    * `type="dispatch"` / `status="pending"`；
    * `due` 缺省 = 当天 23:59；
    * `summary` = 正文前 80 字；`prompt` = 原文（**全文，不截**）；
    * `dedup_key = f"feishu:{event_id}"` ——
      **必须含 event_id**，否则重复投递会重复建 run（设计稿 R2）。
    """
    return {
        "to": to,
        "type": "dispatch",
        "status": "pending",
        "due": due or _default_due(),
        "summary": msg.text[:DISPATCH_SUMMARY_MAX],
        "prompt": msg.text,
        "dedup_key": f"feishu:{msg.event_id}",
    }


def _parse_action_value(raw: Any) -> Mapping[str, Any] | None:
    """按钮 `value` 可能是 dict，也可能是 JSON 字符串；两种都能解 ⇒ 返回 dict。"""
    if isinstance(raw, Mapping):
        return raw
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if isinstance(parsed, Mapping):
            return parsed
    return None


def parse_card_action_event(
    payload: Mapping[str, Any],
    *,
    bot_open_id: str | None = None,
) -> ApprovalClick | None:
    """`card.action.trigger` → `ApprovalClick`；**不该处理的一律 `None`**。

    返回 `None` 的情形：

    * `header.event_type` 不是 `card.action.trigger`；
    * `action.value` 解析失败（坏 JSON / 不是 dict）；
    * `choice` 不在 `{"继续","取消"}` 内；
    * 缺 `card_id` / `item_id`；
    * `operator.operator_id.open_id` 与 `bot_open_id` 相同（机器人自己点的按钮）。

    **`run_id`**（TASK-022 §3.0）：从按钮 `value` 里取（发卡时写进去的）。
    缺了 ⇒ `""`（不报错 —— 旧卡片没这个键）。
    """
    if not isinstance(payload, Mapping):
        return None
    header = _header(payload)
    if header.get("event_type") != CARD_ACTION_EVENT_TYPE:
        return None

    event = _event(payload)
    action = event.get("action")
    if not isinstance(action, Mapping):
        return None
    value = _parse_action_value(action.get("value"))
    if value is None:
        return None

    choice = value.get("choice")
    if not isinstance(choice, str) or choice not in APPROVAL_CHOICES:
        return None

    card_id = value.get("card_id")
    if isinstance(card_id, bool) or not isinstance(card_id, int):
        return None
    item_id = value.get("item_id")
    if not isinstance(item_id, str) or not item_id:
        return None

    event_id = header.get("event_id")
    if not isinstance(event_id, str) or not event_id:
        return None

    operator = event.get("operator")
    operator_id = operator.get("operator_id") if isinstance(operator, Mapping) else None
    open_id = operator_id.get("open_id") if isinstance(operator_id, Mapping) else None
    if not isinstance(open_id, str) or not open_id:
        return None
    if bot_open_id and open_id == bot_open_id:
        return None

    run_id = value.get("run_id")
    run_id = str(run_id) if isinstance(run_id, str) else ""

    return ApprovalClick(
        event_id=event_id,
        open_id=open_id,
        card_id=card_id,
        item_id=item_id,
        choice=choice,
        approved=choice == CHOICE_CONTINUE,
        run_id=run_id,
    )


def options_or_default(options: Sequence[str] | None) -> tuple[str, ...]:
    """给一组选项；空/缺省 ⇒ 标准两选项（继续/取消）。"""
    if not options:
        return (CHOICE_CONTINUE, CHOICE_CANCEL)
    return tuple(str(option) for option in options)
