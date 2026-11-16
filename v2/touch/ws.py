"""飞书**长连接**（WebSocket）—— 收事件 + 适配成内部结构。

本模块是 T11b-2 里**唯一** import `lark_oapi` 的地方（`v2/touch/` 下其余模块
全是标准库）。做三件事：

1. **起连接** —— `lark_oapi.ws.Client(app_id, app_secret, event_handler=…, log_level=…)`
   （**参数一律用关键字** —— 真机踩过：位置参数会被 SDK 的签名顺序坑到）；
2. **适配事件** —— SDK 给的是**类型对象**（不是 dict），本模块把它映射成
   `v2.touch.events.InboundMessage` / `ApprovalClick`；
3. **兜住异常** —— 回调里的任何异常都在**回调内**吞掉并打印一行摘要 ——
   **绝不让 SDK 的事件线程死掉**（线程死了网关就聋了）。

**SDK 结构（2026-11-06 本机 lark-oapi 1.7.5 实测，不是猜的）**

```
P2ImMessageReceiveV1
├── header: EventHeader          # event_id / event_type / create_time / app_id
└── event:  P2ImMessageReceiveV1Data
    ├── sender: EventSender      # sender_type / sender_id.open_id
    └── message: EventMessage    # message_id / chat_id / chat_type
                                  # message_type / content（JSON 字符串）
P2CardActionTrigger
├── header: EventHeader
└── event:  P2CardActionTriggerData
    ├── action: CallBackAction   # value: Dict[str, Any] / tag / option
    └── operator: CallBackOperator  # open_id / user_id / union_id（**扁平**）
```

**一个 SDK 的真坑（2026-11-06 实测，本单必须绕开）**

卡片点击的 `operator`：**飞书文档形状是嵌套的**
（`operator.operator_id.open_id`），而 **SDK 的 `CallBackOperator` 是扁平的**
（`operator.open_id`）—— SDK 的反序列化（`lark_oapi/core/construct.py` 的
`init`）**只认自己 `_types` 里声明的键** ⇒ 嵌套的 `operator_id`
**会被整层丢掉** ⇒ 操作者的 `open_id` 变成 `None`。

⇒ 本模块**额外保留原始 JSON payload**（在 SDK 反序列化之前拦一份），
摊平时**原始 payload 优先**（两种形状都认），SDK 对象只作兜底。
这样无论飞书发哪种形状，都拿得到操作者 open_id。

（`sender` 那边没这问题 —— SDK 的 `EventSender._types` 声明了 `sender_id`，
嵌套层被保留。）

**返回值的硬要求（真机教训）**

* 卡片点击回调**必须**返回 `P2CardActionTriggerResponse`（带 `toast`）——
  返回 `None` ⇒ 真机上按钮**一直转圈**；
* 消息回调返 `None` 即可（它不是 callback 型事件，不回包）。

**适配层的取舍**：本模块**不自己解析** `content` 里的业务字段 ——
那件事交给 `v2.touch.events` 的纯映射（可单测）。本模块只把 SDK 对象
**摊平成飞书 webhook 形状的 dict**，再交给 `events.parse_*` ——
这样「SDK 形状」与「业务映射」两层各自可测。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.touch import events
from v2.touch.config import FeishuConfig
from v2.touch.gateway import Gateway

#: 本模块的日志器（**不打印 secret**）。
LOGGER = logging.getLogger("v2.touch.ws")

#: SDK 日志级别名 → `lark_oapi.core.enum.LogLevel` 的**枚举名**。
#:
#: **必须用 SDK 的枚举**（真机踩过：传字符串会让 SDK 内部 `logger.setLevel` 炸）。
LOG_LEVEL_NAMES: tuple[str, ...] = (
    "CRITICAL",
    "ERROR",
    "WARNING",
    "INFO",
    "DEBUG",
)


class WsError(RuntimeError):
    """长连接层的不变量被破坏（结构对不上 / SDK 缺件）。"""


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """从一个 SDK 对象（或 dict）上取属性。

    SDK 的模型对象是**普通属性**（不是 pydantic），所以 `getattr` 就能取；
    但为了兼容测试里塞的 dict，两条路都走。
    """
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _operator_layer(container: Any) -> Any:
    """从一个 `operator` 容器里挑出「装 open_id 的那一层」。

    * 嵌套（`operator.operator_id.open_id`）⇒ 返回 `operator_id`；
    * 扁平（`operator.open_id`，**SDK 的实际形状**）⇒ 返回 `operator` 本身。
    """
    if container is None:
        return None
    nested = _get(container, "operator_id")
    return nested if nested is not None else container


def flatten_message_event(data: Any) -> dict[str, Any]:
    """`P2ImMessageReceiveV1` → **摊平的 dict**（字段名与飞书 webhook 一致）。

    摊平后交给 `v2.touch.events.parse_message_event` —— 后者只认 dict，
    于是「SDK 形状」与「业务映射」两层各自可单测。

    摊平后的形状：

    ```python
    {"header": {"event_id":…, "event_type":…},
     "event": {"sender": {"sender_id": {"open_id":…}, "sender_type":…},
               "message": {"message_id":…, "chat_id":…, "chat_type":…,
                           "message_type":…, "content":…}}}
    ```
    """
    header = _get(data, "header")
    event = _get(data, "event")
    sender = _get(event, "sender")
    sender_id = _get(sender, "sender_id")
    message = _get(event, "message")

    return {
        "header": {
            "event_id": _get(header, "event_id"),
            "event_type": _get(header, "event_type"),
            "create_time": _get(header, "create_time"),
        },
        "event": {
            "sender": {
                "sender_type": _get(sender, "sender_type"),
                "sender_id": {
                    "open_id": _get(sender_id, "open_id"),
                    "user_id": _get(sender_id, "user_id"),
                    "union_id": _get(sender_id, "union_id"),
                },
            },
            "message": {
                "message_id": _get(message, "message_id"),
                "chat_id": _get(message, "chat_id"),
                "chat_type": _get(message, "chat_type"),
                "message_type": _get(message, "message_type"),
                "content": _get(message, "content"),
            },
        },
    }


def flatten_card_action_event(
    data: Any,
    *,
    raw: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """`P2CardActionTrigger` → **摊平的 dict**（字段名与飞书 webhook 一致）。

    **`operator` 的取值顺序**（见模块 docstring 的「SDK 的真坑」）：

    1. **原始 payload**（`raw`）里的 `event.operator` —— 两种形状都认
       （嵌套 `operator_id.open_id` / 扁平 `open_id`）；
    2. 拿不到 ⇒ 退回 SDK 对象上的 `event.operator`（SDK 是扁平的）。

    摊平后形状：

    ```python
    {"header": {"event_id":…, "event_type":…},
     "event": {"action": {"value": {…}, "tag":…},
               "operator": {"operator_id": {"open_id":…}}}}
    ```
    """
    header = _get(data, "header")
    event = _get(data, "event")
    action = _get(event, "action")
    operator = _get(event, "operator")

    # ① 原始 payload 优先（SDK 可能把嵌套层丢了）
    raw_event = _get(raw, "event") if raw is not None else None
    raw_layer = _operator_layer(_get(raw_event, "operator"))

    # ② SDK 对象兜底
    sdk_layer = _operator_layer(operator)

    def _pick(name: str) -> Any:
        value = _get(raw_layer, name)
        if value is not None:
            return value
        return _get(sdk_layer, name)

    return {
        "header": {
            "event_id": _get(header, "event_id"),
            "event_type": _get(header, "event_type"),
            "create_time": _get(header, "create_time"),
        },
        "event": {
            "action": {
                "value": _get(action, "value"),
                "tag": _get(action, "tag"),
                "option": _get(action, "option"),
            },
            "operator": {
                "operator_id": {
                    "open_id": _pick("open_id"),
                    "user_id": _pick("user_id"),
                    "union_id": _pick("union_id"),
                },
            },
        },
    }


def _toast_response(payload: Mapping[str, Any] | None) -> Any:
    """把 `{"type":…, "content":…}` 变成 SDK 的 `P2CardActionTriggerResponse`。

    **返回 `None` 是灾难**（真机：按钮一直转圈）⇒ 任何情况下都返回一个
    至少带 toast 的响应对象。
    """
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        CallBackToast,
        P2CardActionTriggerResponse,
    )

    payload = payload if isinstance(payload, Mapping) else {}
    toast_type = str(payload.get("type") or "error")
    content = str(payload.get("content") or "")
    if not content:
        content = "已收到" if toast_type == "success" else "处理失败"

    response = P2CardActionTriggerResponse()
    response.toast = CallBackToast()
    response.toast.type = toast_type
    response.toast.content = content
    return response


def build_handler(
    *,
    gateway: Gateway,
    bot_open_id: str | None = None,
    on_message: Callable[[dict[str, Any]], None] | None = None,
    on_card_action: Callable[[dict[str, Any]], None] | None = None,
    admit_message: Callable[[events.InboundMessage], bool] | None = None,
) -> Any:
    """造一个 SDK 的 `EventDispatcherHandler`（注册两个事件处理器）。

    * 消息回调 → `gateway.handle_message(msg)`；
    * 卡片回调 → `gateway.handle_card_action(click)` ⇒ **toast 响应**。

    **异常全在回调内吞掉**（打印一行摘要）—— SDK 的事件线程一旦因未捕获异常
    退出，网关就永久聋了。

    **`admit_message`**（可选）：**入站闸** —— 在调网关**之前**跑一次，
    返回 `False` ⇒ 这条消息**不进门**（用于「会话白名单 / 引导期」这类
    与业务无关的前置校验）。它必须在网关处理**之前**跑 ⇒ 才能拦住
    「不该收的消息」。

    **顺带拦一份原始 payload**：把 handler 的 `_do_without_validation` 包一层
    （SDK 反序列化**之前**拦）⇒ 卡片点击的 `operator` 嵌套层即使被 SDK 丢掉，
    也能从原始 JSON 里挖回 `open_id`（见模块 docstring 的「SDK 的真坑」）。

    :param gateway: 业务网关（注入 ⇒ 本模块不 import 任何业务链）。
    :param bot_open_id: 机器人自己的 open_id（防自环）。
    :param on_message: 消息处理完后的观察钩子（测试用；异常被吞）。
    :param on_card_action: 点击处理完后的观察钩子（测试用；异常被吞）。
    :param admit_message: 入站闸（返回 `False` ⇒ 拒收这条消息）。
    """
    from lark_oapi.event.dispatcher_handler import EventDispatcherHandler

    #: 最近的原始 payload（SDK 反序列化前拦下来的）。
    holder: dict[str, Any] = {"raw": None}

    def _handle_message(data: Any) -> None:
        try:
            payload = flatten_message_event(data)
            msg = events.parse_message_event(payload, bot_open_id=bot_open_id)
            if msg is None:
                LOGGER.info(
                    "忽略一条消息（类型/内容/发送者不匹配）：event_type=%s",
                    payload.get("header", {}).get("event_type"),
                )
                return
            if admit_message is not None and not admit_message(msg):
                LOGGER.info(
                    "拒收一条消息（会话不在白名单）：chat_id=%s event_id=%s",
                    msg.chat_id,
                    msg.event_id,
                )
                return
            result = gateway.handle_message(msg)
            LOGGER.info(
                "处理消息完成：event_id=%s status=%s",
                msg.event_id,
                (result or {}).get("status"),
            )
            if on_message is not None:
                on_message({"message": msg, "result": result})
        except Exception as exc:  # noqa: BLE001 - 绝不让 SDK 线程死掉
            LOGGER.exception(
                "处理消息时抛异常（已吞掉，网关继续跑）：%s: %s",
                type(exc).__name__,
                exc,
            )

    def _handle_card_action(data: Any) -> Any:
        try:
            payload = flatten_card_action_event(data, raw=holder.get("raw"))
            click = events.parse_card_action_event(payload, bot_open_id=bot_open_id)
            if click is None:
                LOGGER.info(
                    "忽略一次卡片点击（value 解析失败 / choice 非法 / 操作者不明）"
                )
                return _toast_response({"type": "error", "content": "无法识别的操作"})
            toast = gateway.handle_card_action(click)
            LOGGER.info(
                "处理点击完成：event_id=%s choice=%s run_id=%s",
                click.event_id,
                click.choice,
                click.run_id,
            )
            if on_card_action is not None:
                on_card_action({"click": click, "toast": toast})
            return _toast_response(toast)
        except Exception as exc:  # noqa: BLE001 - 绝不让 SDK 线程死掉
            LOGGER.exception(
                "处理卡片点击时抛异常（已吞掉，已回 error toast）：%s: %s",
                type(exc).__name__,
                exc,
            )
            return _toast_response({"type": "error", "content": f"处理失败：{exc}"})

    handler = EventDispatcherHandler.builder("", "")
    handler = handler.register_p2_im_message_receive_v1(_handle_message)
    handler = handler.register_p2_card_action_trigger(_handle_card_action)
    handler = handler.build()

    # ── 包一层 `_do_without_validation`：在 SDK 反序列化**之前**拦原始 JSON ──
    # （SDK 会把卡片 `operator` 的嵌套层丢掉 ⇒ 原始 payload 是唯一的救兵。）
    original = handler._do_without_validation

    def _do_without_validation(payload_bytes: bytes) -> Any:
        try:
            holder["raw"] = json.loads(payload_bytes.decode("utf-8"))
        except Exception:  # noqa: BLE001 - 拦不住就用 SDK 对象兜底
            holder["raw"] = None
        try:
            return original(payload_bytes)
        finally:
            holder["raw"] = None

    handler._do_without_validation = _do_without_validation
    return handler


def _start_heartbeat(client: Any, path: Path, interval_s: float = 5.0) -> None:
    """每 5 秒写一次 ``ws_connected``；只看 SDK 的 ``_conn``，不猜。"""
    def _loop() -> None:
        while True:
            try:
                payload = {
                    "ws_connected": getattr(client, "_conn", None) is not None,
                    "conn_id": str(getattr(client, "_conn_id", "") or ""),
                    "ts": time.time(),
                }
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
            except OSError:
                pass
            time.sleep(interval_s)

    threading.Thread(target=_loop, name="feishu-ws-heartbeat", daemon=True).start()


def run_long_connection(
    *,
    config: FeishuConfig,
    gateway: Gateway,
    log_level: str = "INFO",
    bot_open_id: str | None = None,
    on_message: Callable[[dict[str, Any]], None] | None = None,
    on_card_action: Callable[[dict[str, Any]], None] | None = None,
    admit_message: Callable[[events.InboundMessage], bool] | None = None,
    heartbeat_path: Path | None = None,
) -> None:
    """**常驻**：起长连接，收消息直到进程被终止。

    * `lark_oapi.ws.Client` 的参数**一律关键字**（真机踩过）；
    * `log_level` 用 **SDK 的 `LogLevel` 枚举**（传字符串会让 SDK 内部炸）；
    * **断线自愈由 SDK 负责**（`auto_reconnect=True`，默认开）；
    * 本函数**不返回**（除非起连接失败）⇒ 调用方不必写循环。

    :param config: 网关配置（凭据在这里，**绝不打印**）。
    :param gateway: 业务网关。
    :param log_level: 日志级别名（`INFO` / `DEBUG` / …）。
    :param admit_message: 入站闸（会话白名单 / 引导期）。
    """
    import lark_oapi as lark
    from lark_oapi.ws import Client

    level_name = str(log_level).upper()
    if level_name not in LOG_LEVEL_NAMES:
        level_name = "INFO"
    sdk_level = getattr(lark.LogLevel, level_name)

    handler = build_handler(
        gateway=gateway,
        bot_open_id=bot_open_id,
        on_message=on_message,
        on_card_action=on_card_action,
        admit_message=admit_message,
    )

    LOGGER.info("起长连接（app_id=%s，日志级别=%s）…", config.app_id, level_name)
    client = Client(
        app_id=config.app_id,
        app_secret=config.app_secret,
        event_handler=handler,
        log_level=sdk_level,
    )
    # WS 心跳：给控制台健康检查一个“长连接是否真在”的证据。
    if heartbeat_path is not None:
        _start_heartbeat(client, Path(heartbeat_path))

    # SDK 的 `start()` 内部跑 asyncio 事件循环直到被中断；
    # 断线自愈（重连）由 SDK 的 `auto_reconnect` 负责 ⇒ 本层不自己重试。
    client.start()


def make_sdk_event(payload: Mapping[str, Any]) -> Any:
    """把飞书 webhook 形状的 dict 变成 SDK 事件对象（**测试/探针用**）。

    * `im.message.receive_v1` ⇒ `P2ImMessageReceiveV1`；
    * `card.action.trigger` ⇒ `P2CardActionTrigger`。

    走 SDK 自己的 `JSON.unmarshal` ⇒ 形状与真机**完全一致**
    （测的就得是 SDK 的形状，不能手搓一个假对象）。
    """
    from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
    from lark_oapi.core.json import JSON
    from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTrigger

    event_type = str((payload.get("header") or {}).get("event_type") or "")
    raw = json.dumps(payload, ensure_ascii=False)
    if event_type == events.MESSAGE_EVENT_TYPE:
        return JSON.unmarshal(raw, P2ImMessageReceiveV1)
    if event_type == events.CARD_ACTION_EVENT_TYPE:
        return JSON.unmarshal(raw, P2CardActionTrigger)
    raise WsError(f"不认识的 event_type：{event_type!r}")
