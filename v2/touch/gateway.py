"""飞书**网关** —— 把「飞书来的一条消息 / 一次点击」变成「调一次链 / 一次审批」。

**逻辑可测、传输可注入**：本模块**不 import 任何网络库**，
所有对外动作都靠注入进来的三个函数：

* `api` —— 有 `send_text(chat_id, text)` 与 `send_card(chat_id, card)` 两个方法；
* `runner(dispatch, event_id) -> dict` —— 建派单（真实实现是 `v2.chain.run_dispatch_guarded`）；
* `resolver(card_id, item_id, approved) -> dict` —— 落地审批决定
  （真实实现是 `v2.chain.resolve_approval`）。

**行为五条（红线）**

1. **鉴权**：只有 `owner_open_ids` 里的人能下指令 ——
   不在名单 ⇒ 回一句「无权限」+ 返回 `{"status":"rejected"}`，**不建 run**；
2. **去重**：`event_id` 或 `message_id` 已出现过 ⇒ `{"status":"duplicate"}`，**不再派单**
   （双键去重：同一 `message_id` 换了 `event_id` 重投也算重复）；
3. **派单**：`message_to_dispatch` → `runner(...)` → 成功后发**派活确认卡**；
4. **异常**：runner 抛任何异常 ⇒ 发一条失败文本，**绝不向飞书抛** ——
   网关不许因为一条消息崩掉；
5. **卡片点击**：`handle_card_action` **必须返回 dict**（toast）——
   返回 `None` ⇒ 真机上按钮一直转圈（真机教训）。

**去重表**：`config.dedupe_path`（JSONL，每行 `{"key":…}`），
写入用**追加 + `os.fsync`**（防崩溃丢记录）；读的时候**坏行跳过**（不许因一行脏数据崩掉）。

**T11b-2 的小改（只加不减，不改已验收行为）**

真审批入口 `v2.chain.resolve_approval(decision, *, client, run_id, item_id, …)`
**不收 `card_id`** —— 它要的是 `run_id`。而按钮点击回调只带 `value`
（T11b-2 已把 `run_id` 写进按钮 `value`，见 `v2.touch.cards.build_approval_card`）。

于是本模块多了一个**可选**注入点 `resolver_with_run_id`：

* **不给**（缺省）⇒ 走老的 `resolver(card_id, item_id, approved)` **三参**路径 ——
  **已验收行为一字不变**（T11b-1 的 19 条测试原样通过）；
* **给了** ⇒ 走 `resolver_with_run_id(card_id, item_id, approved, run_id)` **四参**路径 ——
  `run_id` 从 `click.run_id` 取（`ApprovalClick` 的新字段，缺省 `""`）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.touch import cards, events

#: 去重键的命名空间前缀（`event_id` 与 `message_id` 分开存，避免撞键）。
EVENT_KEY_PREFIX = "event:"
MESSAGE_KEY_PREFIX = "message:"

#: 卡片点击回执里用的两个 toast 类型。
TOAST_SUCCESS = "success"
TOAST_ERROR = "error"


@dataclass(frozen=True)
class GatewayConfig:
    """网关配置。

    * `owner_open_ids` —— **只有**这些人能下指令/点审批（防冒充）；
    * `default_to` —— 派单默认派给谁（点将台里的 agent 名）；
    * `dedupe_path` —— 去重表路径（JSONL）。
    """

    owner_open_ids: frozenset[str]
    default_to: str = "coding-bot"
    dedupe_path: Path = Path("var/feishu-events.jsonl")


class Gateway:
    """飞书网关（全部依赖注入 ⇒ 可纯单测）。

    :param api: 有 `send_text` / `send_card` 的对象。
    :param runner: 建派单的函数 `(dispatch, event_id) -> dict`。
    :param resolver: 落地审批决定的函数 `(card_id, item_id, approved) -> dict`。
    :param config: 网关配置。
    :param resolver_with_run_id: **可选**的审批落地函数
        `(card_id, item_id, approved, run_id) -> dict`。
        给了就走它（真审批需要 `run_id`）；**没给就走 `resolver` 三参路径**
        （老行为，一字不变）。
    """

    def __init__(
        self,
        api: Any,
        *,
        runner: Callable[[dict, str], dict],
        resolver: Callable[[int, str, bool], dict],
        config: GatewayConfig,
        resolver_with_run_id: Callable[[int, str, bool, str], dict] | None = None,
    ) -> None:
        self._api = api
        self._runner = runner
        self._resolver = resolver
        self._config = config
        self._resolver_with_run_id = resolver_with_run_id

    # ── 对外属性 ──
    @property
    def config(self) -> GatewayConfig:
        return self._config

    @property
    def api(self) -> Any:
        return self._api

    # ── 入口 1：一条入站消息 ──
    def handle_message(self, msg: events.InboundMessage) -> dict[str, Any] | None:
        """处理一条飞书消息 ⇒ 返回结果 dict（`status` 说明发生了什么）。

        `status` 的取值：

        * `"rejected"` —— 不在白名单，**没建 run**；
        * `"duplicate"` —— 去重表命中，**没派单**；
        * `"dispatched"` —— 已派单（`ack_sent` 说明确认卡有没有发出去）；
        * `"failed"` —— runner 抛异常（失败文本已发给对方）。
        """
        # 1. 鉴权（**在最前**：不认识的人连去重表都不该占位）
        if msg.open_id not in self._config.owner_open_ids:
            self._safe_send_text(msg.chat_id, "无权限：只有指定的人能下指令。")
            return {"status": "rejected", "reason": "not_owner"}

        # 2. 去重（**双键**：event_id 或 message_id 命中都算重复）
        keys = self._message_keys(msg)
        seen = self._seen_keys()
        if any(key in seen for key in keys):
            return {
                "status": "duplicate",
                "reason": "already_seen",
                "keys": list(keys),
            }

        # 3. 记录去重键（**追加 + fsync**）—— 先落账再派单：
        #    崩了也不会重复建 run（TASK 判据 4：同一 event_id 重投 ⇒ 只有 1 个 run）。
        self._append_keys(keys)

        dispatch = events.message_to_dispatch(msg, to=self._config.default_to)

        # 4. 派单（runner 抛异常 ⇒ 不向飞书抛）
        try:
            result = self._runner(dispatch, msg.event_id)
        except Exception as exc:  # noqa: BLE001 - 网关不许因一条消息崩
            self._safe_send_text(msg.chat_id, f"失败：{exc}（已记录）")
            return {
                "status": "failed",
                "reason": type(exc).__name__,
                "error": str(exc),
            }

        result = result if isinstance(result, Mapping) else {}

        # 5. 回**派活确认卡**
        ack = cards.build_dispatch_ack(
            dispatch_id=str(result.get("dispatch_id") or msg.event_id),
            run_id=str(result.get("run_id") or ""),
            to=str(dispatch.get("to") or self._config.default_to),
            summary=str(dispatch.get("summary") or ""),
            eta=str(result["eta"]) if result.get("eta") else None,
        )
        ack_sent = self._safe_send_card(msg.chat_id, ack)

        return {
            "status": "dispatched",
            "dispatch": dict(dispatch),
            "run_id": str(result.get("run_id") or ""),
            "needs_approval": bool(result.get("needs_approval", False)),
            "ack_sent": ack_sent,
        }

    # ── 入口 2：一次卡片按钮点击 ──
    def handle_card_action(self, click: events.ApprovalClick) -> dict[str, Any]:
        """处理一次卡片点击 ⇒ **必须返回 toast dict**（真机：返回 None ⇒ 按钮转圈）。

        * 不在白名单 ⇒ `{"type":"error","content":"无权限"}`（**不调 resolver**）；
        * 在白名单 ⇒ 调 `resolver(card_id, item_id, approved)`
          （给了 `resolver_with_run_id` 就调它，多带 `run_id`），
          成功 ⇒ `{"type":"success","content":"已收到：继续/取消"}`；
          失败 ⇒ `{"type":"error","content":"失败原因"}`。
        """
        if click.open_id not in self._config.owner_open_ids:
            return {"type": TOAST_ERROR, "content": "无权限"}

        choice = events.CHOICE_CONTINUE if click.approved else events.CHOICE_CANCEL
        try:
            if self._resolver_with_run_id is not None:
                result = self._resolver_with_run_id(
                    click.card_id, click.item_id, click.approved, click.run_id
                )
            else:
                result = self._resolver(click.card_id, click.item_id, click.approved)
        except Exception as exc:  # noqa: BLE001 - 点错了不许把网关搞崩
            return {"type": TOAST_ERROR, "content": f"失败：{exc}"}

        if isinstance(result, Mapping):
            error = result.get("error")
            if error:
                return {"type": TOAST_ERROR, "content": f"失败：{error}"}
            if result.get("ok") is False:
                return {"type": TOAST_ERROR, "content": "失败：审批未生效"}

        return {"type": TOAST_SUCCESS, "content": f"已收到：{choice}"}

    # ── 内部：去重键 ──
    @staticmethod
    def _message_keys(msg: events.InboundMessage) -> tuple[str, ...]:
        """一条消息对应的**两个**去重键（`event_id` + `message_id`）。"""
        keys = [f"{EVENT_KEY_PREFIX}{msg.event_id}"]
        if msg.message_id:
            keys.append(f"{MESSAGE_KEY_PREFIX}{msg.message_id}")
        return tuple(keys)

    def _seen_keys(self) -> set[str]:
        """读去重表 ⇒ 已见过的键集合（**坏行跳过**，文件不存在 ⇒ 空集）。"""
        path = Path(self._config.dedupe_path)
        seen: set[str] = set()
        try:
            raw = path.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return seen
        except OSError:
            return seen
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except (TypeError, ValueError):
                # 坏行 —— 跳过，不崩（判据：去重文件坏行 ⇒ 不崩仍能判重）。
                continue
            if isinstance(record, Mapping):
                key = record.get("key")
                if isinstance(key, str) and key:
                    seen.add(key)
        return seen

    def _append_keys(self, keys: tuple[str, ...]) -> None:
        """把去重键**追加**写进去并 `fsync`（防崩溃丢记录）。"""
        path = Path(self._config.dedupe_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        at = datetime.now().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as handle:
            for key in keys:
                handle.write(
                    json.dumps({"key": key, "at": at}, ensure_ascii=False) + "\n"
                )
            handle.flush()
            os.fsync(handle.fileno())

    # ── 内部：发送（发不出去也不许崩）──
    def _safe_send_text(self, chat_id: str, text: str) -> bool:
        """发文本；失败**吞掉**并返回 `False`（发送失败不影响业务，红线）。"""
        try:
            self._api.send_text(chat_id, text)
        except Exception:  # noqa: BLE001 - 发不出去不许拖垮业务
            return False
        return True

    def _safe_send_card(self, chat_id: str, card: Mapping[str, Any]) -> bool:
        """发卡片；失败**吞掉**并返回 `False`。"""
        try:
            self._api.send_card(chat_id, card)
        except Exception:  # noqa: BLE001
            return False
        return True
