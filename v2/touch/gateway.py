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

**T11b-3 的小改（引导期「认领即用」）**

引导期（`owner_open_ids` 还是空的）老板的**第一条**消息**不该**被「无权限」挡住
（T11b-2 真机实测：owner 空 ⇒ 一切入站「无权限」，但老板第一次发消息不该被拒）。
鉴权顺序因此变成：

1. `open_id in owner_open_ids` ⇒ **放行**（原有行为，一字不变）；
2. 否则若 `is_bootstrap(chat_id)`（owner 空 **且** chat_id 命中引导会话）
   ⇒ **放行** + `claim_bootstrap(open_id)`（记首个发送者 + 标记认领）
   + 发一条**一次性**提示（`BOOTSTRAP_CLAIM_TEXT`）⇒ 然后**正常派单**；
3. 否则 ⇒ **拒绝**（原有「无权限」）。

**引导通道会自动关闭** —— `scripts/feishu_allow.py --confirm` 把 open_id 锁进
`owner_open_ids` 之后，`is_bootstrap` 一律 `False` ⇒ 回到路径 1 / 3。

**为什么「一次性提示」要单独打标记**：入站闸（`scripts/feishu_gateway.py`）
**已经**在网关之前调过 `record_first_sender` ⇒ 轮到网关时记录文件**一定已存在**
⇒ 不能用「文件是不是刚建」判断首次 ⇒ 用 `notice_sent_at` 标记
（见 `v2.touch.config.claim_bootstrap`）。

**卡片点击**（`handle_card_action`）：`ApprovalClick` **不带 chat_id** ⇒
* 放行条件只能按「引导期开着」（owner 空 **且** 引导会话已配置）粗判；
* **不发**「已认领」提示（**没 chat_id 发不出去**）⇒ 调 `claim_bootstrap`
  时传 `with_notice=False` ⇒ **不许**白白吃掉 `notice_sent_at`
  （否则老板第一条消息就永远看不到提示）。

**T11c 的小改（三支分派 + 结果卡）**

`handle_message` 在 runner 返回后**分三支**（**只发一张卡**）：

1. `needs_approval=True` ⇒ 发**审批卡**（`cards.build_approval_card`），
   **不发接单卡** ⇒ 返回 `status="awaiting_approval"`；
2. 有 `result["worker"]` ⇒ 发**结果卡**（`cards.build_result_card`）
   ⇒ 返回 `status="completed"`；
3. 都没有 ⇒ 发**接单卡**（**行为一字不变**）⇒ 返回 `status="dispatched"`。

**结果卡的判据只有 worker 的自述**（R6）：`worker["success"]` /
`worker["reason_kind"]` —— **绝不看 stderr**（成功跑也常有 stderr 输出）。
**`cost_micro_usd` 传 `None`** —— worker 没有成本数据 ⇒ **不造数**。

`handle_card_action`：resolver 成功后若返回里带 worker 结果 ⇒ 同样发**结果卡**
（点「继续」后能看到执行结果）；toast 文案区分「已继续，正在执行」/「已取消」。

**为什么审批后的结果卡发得出去**：`ApprovalClick` **不带 chat_id** ⇒
派单发审批卡时把「事项 → 会话」记进 `data_dir/feishu-item-chats.json`
⇒ 点击时用 `click.item_id` 反查会话（见 `_chat_for_item`）。

**为什么引导会话 / 首个发送者文件的位置能从 `dedupe_path` 反推**：
`scripts/feishu_gateway.py` 把 `dedupe_path` 设成 `<data_dir>/feishu-events.jsonl`
⇒ 父目录就是 `data_dir` ⇒ 引导会话文件 `<data_dir>/feishu-bootstrap-chat.txt`
与记录文件 `<data_dir>/feishu-first-sender.json` 都在同一个 `data_dir` 里
（⇒ **不需要改 `scripts/feishu_gateway.py`**）。

**T11d 的小改（接单卡必须「秒回」）**

真机事故（2026-11-06 11:24）：老板发完消息 **42 秒没有任何回复** ——
因为**接单卡被 worker 阻塞了**（worker 跑完才发卡）。

现在改成：

1. `handle_message` 调 runner 时**带上 `on_dispatched` 回调**
   （**只有 runner 支持这个关键字时才带** —— 见 `_takes_keyword`；
   不支持的 runner ⇒ 老路径**一字不变**）；
2. runner 在**建 run 成功之后、跑 worker 之前**调这个回调
   ⇒ 回调里**立刻发接单卡** ⇒ 老板 2 秒内看到「已接单」；
3. worker 跑完后：**不再重发接单卡**，只发**结果卡**；
4. `needs_approval=True` ⇒ **不发接单卡**（只发审批卡 —— 回归不变）。

**为什么回调抛异常不许中断派单**（真机：发卡失败也得让 worker 跑完）：
回调异常由 `v2.chain` 吞掉并记日志（`logger.warning`）⇒ 网关侧**不必**兜。

**返回体多了两个键**：`ack_sent`（接单卡有没有发出去）与 `result_sent`
（结果卡有没有发出去）—— 便于真机日志一眼看出「接单秒回有没有成功」。
"""

from __future__ import annotations

import inspect
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.touch import cards, config as touch_config, events

#: 本模块的日志器（**不打印 secret**，open_id 只打前 8 位）。
LOGGER = logging.getLogger("v2.touch.gateway")

#: 去重键的命名空间前缀（`event_id` 与 `message_id` 分开存，避免撞键）。
EVENT_KEY_PREFIX = "event:"
MESSAGE_KEY_PREFIX = "message:"

#: 卡片点击回执里用的两个 toast 类型。
TOAST_SUCCESS = "success"
TOAST_ERROR = "error"

#: 结果卡的**状态文案**（**只看 worker 自述** —— R6；**绝不看 stderr**）。
#:
#: **为什么只有两档**：成败判据**只有** worker 的 `success` / `reason_kind`
#: （R6：判 Agent 成败只看 `turn_end.reason.kind`）—— 没有第三档。
RESULT_STATUS_SUCCESS = "成功"
RESULT_STATUS_FAILURE = "失败"

#: worker 没有文本摘要时的占位文案（**不编内容** —— 只说「没有摘要」）。
NO_TEXT_SUMMARY = "已完成（无文本摘要）"

#: 「事项 → 会话」映射文件的文件名（审批后要把结果卡发回原来的会话）。
#:
#: **为什么需要它**：`events.ApprovalClick` **不带 chat_id** ⇒ 点「继续」之后
#: 网关不知道该把结果卡发给谁 ⇒ 派单时先把这个事项在哪个会话**记下来**。
ITEM_CHAT_FILENAME = "feishu-item-chats.json"

#: 「事项 → 会话」映射最多留多少条（防文件无限长）。
ITEM_CHAT_LIMIT = 200

#: 引导期「已认领」提示文本（**只发一次** —— 每条 bootstrap 消息都发会刷屏）。
BOOTSTRAP_CLAIM_TEXT = (
    "已认领：这个会话已绑定为老板的指令入口"
    "（后续可用 scripts/feishu_allow.py --confirm 锁死）"
)


def _takes_keyword(func: Any, name: str) -> bool:
    """这个可调用对象**接不接受**某个关键字参数。

    **为什么需要它（T11d）**：接单卡前置靠 `runner(..., on_dispatched=…)` ——
    但**老的 runner 替身**（测试里的假 runner）**只收两个位置参数** ⇒
    直接传关键字会让它们炸 ⇒ 先问一句再传。

    * 显式声明了这个参数 ⇒ `True`；
    * 有 `**kwargs` ⇒ `True`；
    * 看不出来（`inspect` 失败）⇒ `False`（**宁可走老路**，不冒险）。
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):  # pragma: no cover - 极端的内建对象
        return False
    parameters = signature.parameters
    if name in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


@dataclass(frozen=True)
class GatewayConfig:
    """网关配置。

    * `owner_open_ids` —— **只有**这些人能下指令/点审批（防冒充）；
    * `default_to` —— 派单默认派给谁（点将台里的 agent 名）；
    * `dedupe_path` —— 去重表路径（JSONL）；
    * `data_dir` —— **可选**的运行产物目录（引导会话文件 / 首个发送者记录）；
      **不给 ⇒ 从 `dedupe_path` 的父目录反推**（两者本来就在同一个 `var/` 里）；
    * `bootstrap_chat_id` —— **可选**的引导会话 id（显式覆盖；
      **不给 ⇒ 从 `data_dir/feishu-bootstrap-chat.txt` 读**）。
    """

    owner_open_ids: frozenset[str]
    default_to: str = "coding-bot"
    dedupe_path: Path = Path("var/feishu-events.jsonl")
    data_dir: Path | None = None
    bootstrap_chat_id: str = ""

    # ── 引导期定位（缺省从 dedupe_path 反推）──
    @property
    def effective_data_dir(self) -> Path:
        """运行产物目录（`data_dir` 优先 ⇒ 否则 `dedupe_path` 的父目录）。"""
        if self.data_dir is not None:
            return Path(self.data_dir)
        return Path(self.dedupe_path).parent

    @property
    def effective_bootstrap_chat_id(self) -> str:
        """引导会话 id（显式给的优先 ⇒ 否则读 `data_dir/feishu-bootstrap-chat.txt`）。"""
        if self.bootstrap_chat_id:
            return str(self.bootstrap_chat_id)
        return touch_config.read_bootstrap_chat_id(self.effective_data_dir) or ""

    def is_bootstrap(self, chat_id: str) -> bool:
        """**引导期**判定：owner 空 **且** chat_id 命中引导会话。

        **owner 名单非空 ⇒ 一律 `False`** ⇒ 引导通道自动关闭。
        """
        return touch_config.is_bootstrap_session(
            owner_open_ids=self.owner_open_ids,
            chat_id=chat_id,
            data_dir=self.effective_data_dir,
            bootstrap_chat_id=self.effective_bootstrap_chat_id,
        )

    @property
    def bootstrap_open(self) -> bool:
        """**引导期是否开着**（owner 空 **且** 引导会话已配置）。

        **卡片点击没有 chat_id**（`ApprovalClick` 不带）⇒ 点击只能按这个粗口径判。
        """
        if self.owner_open_ids:
            return False
        return bool(self.effective_bootstrap_chat_id)


class Gateway:
    """飞书网关（全部依赖注入 ⇒ 可纯单测）。

    :param api: 有 `send_text` / `send_card` 的对象。
    :param runner: 建派单的函数 `(dispatch, event_id) -> dict`
        （**可选**支持 `on_dispatched=` 关键字 ⇒ 接单卡前置，T11d）。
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
        runner: Callable[..., dict],
        resolver: Callable[[int, str, bool], dict],
        config: GatewayConfig,
        resolver_with_run_id: Callable[[int, str, bool, str], dict] | None = None,
    ) -> None:
        self._api = api
        self._runner = runner
        self._resolver = resolver
        self._config = config
        self._resolver_with_run_id = resolver_with_run_id
        # T11d：runner **接不接受** `on_dispatched` 关键字 ⇒ 决定接单卡能不能前置。
        # 不接受 ⇒ 老路径一字不变（不传这个关键字）。
        self._runner_takes_on_dispatched = _takes_keyword(runner, "on_dispatched")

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
        * `"awaiting_approval"` —— 命中拦截，已发**审批卡**（等老板拍板）；
        * `"completed"` —— worker 真跑完了，已发**结果卡**；
        * `"failed"` —— runner 抛异常（失败文本已发给对方）。

        **引导期**（owner 空 + 引导会话）：非白名单的发送者**也会被放行**，
        并记下 first-sender + 发一次「已认领」提示 ⇒ 返回里带
        `bootstrap_claimed=True`。

        **T11d**：接单卡**前置**（runner 建 run 成功后立刻发，不等 worker）；
        返回里带 `ack_sent`（接单卡有没有发出去）与 `result_sent`（结果卡有没有发出去）。
        """
        # 1. 鉴权（**在最前**：不认识的人连去重表都不该占位）
        #    引导期例外：owner 空 + 引导会话 ⇒ 放行并**认领**（T11b-3）。
        bootstrap_claimed = False
        if msg.open_id not in self._config.owner_open_ids:
            if not self._config.is_bootstrap(msg.chat_id):
                self._safe_send_text(msg.chat_id, "无权限：只有指定的人能下指令。")
                return {"status": "rejected", "reason": "not_owner"}
            # 引导期 ⇒ 认领（记首个发送者 + 标记认领 + 一次性提示）
            self._claim_bootstrap(msg.chat_id, msg.open_id, with_notice=True)
            bootstrap_claimed = True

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
        #
        # **T11d**：接单卡**前置** —— runner 在**建 run 成功后、跑 worker 之前**
        # 调 `on_dispatched` ⇒ 老板 2 秒内就能看到「已接单」（不等 worker）。
        # `ack_state` 记住接单卡发没发 ⇒ worker 跑完**不再重发**接单卡。
        ack_state = {"attempted": False, "sent": False}

        def _on_dispatched(payload: Mapping[str, Any]) -> None:
            """runner 回调：**run 已建好** ⇒ 立刻发接单卡。

            * `needs_approval=True` ⇒ **不发接单卡**（命中拦截 ⇒ 只发审批卡）；
            * 发不出去 ⇒ 记 `sent=False`（**不抛** —— 链那边也会兜住）。
            """
            if bool(payload.get("needs_approval")):
                LOGGER.info(
                    "命中拦截 ⇒ 不发接单卡（只发审批卡）：run=%s",
                    payload.get("run_id") or "",
                )
                return
            card = self._build_ack_card(dispatch, payload, msg.event_id)
            ack_state["attempted"] = True
            ack_state["sent"] = self._safe_send_card(msg.chat_id, card)
            if ack_state["sent"]:
                LOGGER.info("已发接单卡：run=%s", payload.get("run_id") or "")

        try:
            if self._runner_takes_on_dispatched:
                result = self._runner(
                    dispatch, msg.event_id, on_dispatched=_on_dispatched
                )
            else:
                # 老 runner（只收两个位置参数）⇒ **一字不变**地走老路。
                result = self._runner(dispatch, msg.event_id)
        except Exception as exc:  # noqa: BLE001 - 网关不许因一条消息崩
            # 接单卡已发 ⇒ **只补一条失败文本**（**不发**「失败」卡）。
            self._safe_send_text(msg.chat_id, f"失败：{exc}（已记录）")
            return {
                "status": "failed",
                "reason": type(exc).__name__,
                "error": str(exc),
                "ack_sent": bool(ack_state["sent"]),
                "result_sent": False,
            }

        result = result if isinstance(result, Mapping) else {}

        # ── 5. 三支分派（**只发一张卡**）───────────────────────────────
        # ① 命中拦截 ⇒ 发**审批卡**（不发接单卡）；
        # ② 有 worker 结果 ⇒ 发**结果卡**（接单卡**已经**在回调里发过了 ⇒ 不重发）；
        # ③ 都没有 ⇒ 发**接单卡**（**行为一字不变**）。
        needs_approval = bool(result.get("needs_approval", False))
        worker = result.get("worker")
        worker_map = worker if isinstance(worker, Mapping) else None

        # ① 审批卡（命中拦截 ⇒ **不发接单卡**）
        if needs_approval:
            ask = result.get("ask")
            ask_map = ask if isinstance(ask, Mapping) else {}
            item_id = str(result.get("item_id") or msg.event_id)
            approval_card = cards.build_approval_card(
                card_id=int(result.get("card_id") or 1),
                item_id=item_id,
                run_id=str(result.get("run_id") or ""),
                title=str(ask_map.get("title") or dispatch.get("summary") or "需要审批"),
                text=str(
                    ask_map.get("text")
                    or dispatch.get("prompt")
                    or dispatch.get("summary")
                    or "（无正文）"
                ),
                options=list(ask_map.get("options") or ["继续", "取消"]),
            )
            card_sent = self._safe_send_card(msg.chat_id, approval_card)
            # 记下这个事项在哪个会话 ⇒ 审批放行后的结果卡知道发给谁
            # （`ApprovalClick` 不带 chat_id）。
            self._remember_item_chat(item_id, msg.chat_id)
            return {
                "status": "awaiting_approval",
                "dispatch": dict(dispatch),
                "run_id": str(result.get("run_id") or ""),
                "needs_approval": True,
                "card_sent": card_sent,
                "ack_sent": bool(ack_state["sent"]),
                "result_sent": False,
                "bootstrap_claimed": bootstrap_claimed,
            }

        # ② 结果卡（有 worker 结果 ⇒ 老板能直接看到干完了什么）
        #
        # **接单卡不重发** —— 它在 `on_dispatched` 回调里已经发过了（T11d）。
        # （老 runner 不支持回调 ⇒ 这条路**只发结果卡** ⇒ 与 T11c 一字不差。）
        if worker_map is not None:
            run_id = str(result.get("run_id") or "")
            result_card = self._build_result_card(run_id, worker_map)
            result_sent = self._safe_send_card(msg.chat_id, result_card)
            if result_sent:
                LOGGER.info("已发结果卡：run=%s", run_id)
            return {
                "status": "completed",
                "dispatch": dict(dispatch),
                "run_id": run_id,
                "needs_approval": False,
                "card_sent": result_sent,
                "ack_sent": bool(ack_state["sent"]),
                "result_sent": result_sent,
                "bootstrap_claimed": bootstrap_claimed,
                "worker": dict(worker_map),
            }

        # ③ 接单卡（**行为一字不变** —— 没有 worker 的老路径）
        if not ack_state["attempted"]:
            ack_state["attempted"] = True
            ack_state["sent"] = self._safe_send_card(
                msg.chat_id, self._build_ack_card(dispatch, result, msg.event_id)
            )

        return {
            "status": "dispatched",
            "dispatch": dict(dispatch),
            "run_id": str(result.get("run_id") or ""),
            "needs_approval": False,
            "ack_sent": bool(ack_state["sent"]),
            "result_sent": False,
            "bootstrap_claimed": bootstrap_claimed,
        }

    # ── 入口 2：一次卡片按钮点击 ──
    def handle_card_action(self, click: events.ApprovalClick) -> dict[str, Any]:
        """处理一次卡片点击 ⇒ **必须返回 toast dict**（真机：返回 None ⇒ 按钮转圈）。

        * 不在白名单 ⇒ `{"type":"error","content":"无权限"}`（**不调 resolver**）；
        * 在白名单 ⇒ 调 `resolver(card_id, item_id, approved)`
          （给了 `resolver_with_run_id` 就调它，多带 `run_id`），
          成功 ⇒ `{"type":"success","content":"已继续，正在执行"}`
          （点了「取消」⇒ `已取消`）；
          失败 ⇒ `{"type":"error","content":"失败原因"}`。

        **resolver 返回里带 worker 结果 ⇒ 另发一张结果卡**
        （点「继续」后老板要能看到执行结果）。

        **引导期**（owner 空 + 引导会话已配置）⇒ 放行（并记 first-sender）。
        **注意**：`ApprovalClick` **不带 chat_id** ⇒ 点击只能按「引导期开着」
        这个粗口径放行，不做会话级校验；也**发不出**「已认领」提示
        ⇒ `with_notice=False`（不许白吃 `notice_sent_at` 标记）。
        """
        if click.open_id not in self._config.owner_open_ids:
            if not self._config.bootstrap_open:
                return {"type": TOAST_ERROR, "content": "无权限"}
            # 引导期 ⇒ 记 first-sender（认领）；**不发**「已认领」提示
            # （点击没有 chat_id ⇒ 提示发不出去 ⇒ 不能吃 `notice_sent_at`）
            self._claim_bootstrap("", click.open_id, with_notice=False)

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

            # resolver 成功 ⇒ 若它带了 worker 结果 ⇒ 发**结果卡**
            # （点「继续」后老板要能看到执行结果）。
            worker = result.get("worker")
            if isinstance(worker, Mapping) and worker:
                self._send_result_after_approval(click, worker)

        # toast 文案**区分**「已继续，正在执行」/「已取消」。
        if click.approved:
            return {"type": TOAST_SUCCESS, "content": "已继续，正在执行"}
        return {"type": TOAST_SUCCESS, "content": "已取消"}

    # ── 内部：接单卡（T11d 前置）────────────────────────────────────────

    @staticmethod
    def _build_ack_card(
        dispatch: Mapping[str, Any],
        payload: Mapping[str, Any],
        fallback_dispatch_id: str = "",
    ) -> dict[str, Any]:
        """造**接单卡**（`cards.build_dispatch_ack`）。

        `payload` 可以是 runner 回调给的 `on_dispatched` 参数
        （含 `run_id` / `dispatch_id`），也可以是 runner 的返回值
        （老路径，含 `eta`）⇒ **同一张卡，两种来源**。

        `dispatch_id` 的兜底顺序：`payload` 里的 → `fallback_dispatch_id`
        （消息的 `event_id`）⇒ **绝不**出现空串（卡片标题要能认）。
        """
        return cards.build_dispatch_ack(
            dispatch_id=str(payload.get("dispatch_id") or fallback_dispatch_id or ""),
            run_id=str(payload.get("run_id") or ""),
            to=str(dispatch.get("to") or ""),
            summary=str(dispatch.get("summary") or ""),
            eta=str(payload["eta"]) if payload.get("eta") else None,
        )

    # ── 内部：结果卡（T11c）──────────────────────────────────────────

    @staticmethod
    def _build_result_card(run_id: str, worker: Mapping[str, Any]) -> dict[str, Any]:
        """按 worker 的**自述**造一张结果卡。

        **判据只有 worker 自己说的**（R6）：`success` / `reason_kind` ——
        **绝不看 stderr**（dsh 成功跑时 stderr 里也有插件告警 ⇒ 拿它判会全红）。

        * `summary` —— 有文本就展示（卡片自己会截断），没有 ⇒ 「无文本摘要」；
        * `evidence` —— run_id / reason_kind / 事件条数 / 文本长度；
        * `cost_micro_usd` —— **传 `None`**（worker 没有成本数据 ⇒ **不造数**）。
        """
        success = bool(worker.get("success"))
        status = RESULT_STATUS_SUCCESS if success else RESULT_STATUS_FAILURE
        text = str(worker.get("text") or "").strip()
        summary = text if text else NO_TEXT_SUMMARY
        evidence = [
            f"run_id：{run_id}",
            f"reason_kind：{worker.get('reason_kind') or ''}",
            f"事件条数：{worker.get('events')}",
            f"文本长度：{worker.get('text_len')}",
        ]
        card = cards.build_result_card(
            run_id=run_id,
            status=status,
            summary=summary,
            evidence=evidence,
            cost_micro_usd=None,
        )
        # 模板颜色**显式修正**：`v2.touch.cards.build_result_card` 按**英文**
        # status（`succeeded`/`success`/`done`）挑模板 ⇒ 我们传的是中文
        # 「成功 / 失败」⇒ 它会一律给 `red`（成功也显示成红色，误导老板）。
        # `cards.py` **不在本单边界内** ⇒ 不改它，在这里纠正。
        card["header"]["template"] = "green" if success else "red"
        return card

    def _send_result_after_approval(
        self,
        click: events.ApprovalClick,
        worker: Mapping[str, Any],
    ) -> bool:
        """审批放行后把 worker 的结果发成**结果卡**（发不出去也不许崩）。

        **会话从哪来**：`ApprovalClick` **不带 chat_id** ⇒ 用 `click.item_id`
        去「事项 → 会话」映射里反查（派单发审批卡时记下的）。
        查不到 ⇒ **不发**（宁可不发，也不发错会话）+ 打警告。
        """
        chat_id = self._chat_for_item(click.item_id)
        if not chat_id:
            LOGGER.warning(
                "审批后的结果卡发不出去：不知道事项 %s 在哪个会话"
                "（派单时没记下 ⇒ 跳过；不许乱发）",
                click.item_id,
            )
            return False
        card = self._build_result_card(click.run_id or "", worker)
        return self._safe_send_card(chat_id, card)

    # ── 内部：引导期认领 ──
    def _claim_bootstrap(self, chat_id: str, open_id: str, *, with_notice: bool) -> None:
        """引导期认领：记 first-sender + 标记认领 +（可选）**一次性**发「已认领」提示。

        * 写盘失败 ⇒ **只打警告，不影响业务**（网关不许因一条消息崩）；
        * 「已认领」提示**只发一次** ⇒ 由 `notice_sent_at` 标记控制
          （不能用「文件是不是刚建」—— 入站闸已经先记过了）；
        * `with_notice=False` ⇒ **不许**吃 `notice_sent_at`
          （调用方发不出去提示时必须传 `False`）。
        """
        at = datetime.now().isoformat(timespec="seconds")
        try:
            claim = touch_config.claim_bootstrap(
                self._config.effective_data_dir,
                open_id,
                chat_id=chat_id,
                at=at,
                with_notice=with_notice,
            )
        except OSError as exc:
            LOGGER.warning("记首个发送者失败（不影响业务）：%s", exc)
            return

        LOGGER.warning(
            "引导期认领：owner 白名单是空的 ⇒ 放行并记录发送者 open_id=%s"
            "（文件=%s；老大确认后跑 scripts/feishu_allow.py --confirm 锁死）",
            touch_config.mask_open_id(open_id),
            claim.record.path,
        )
        if claim.notice and chat_id:
            self._safe_send_text(chat_id, BOOTSTRAP_CLAIM_TEXT)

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

    # ── 内部：事项 → 会话 映射（T11c）────────────────────────────────

    def _item_chat_path(self) -> Path:
        """「事项 → 会话」映射文件的位置（`data_dir/feishu-item-chats.json`）。"""
        return self._config.effective_data_dir / ITEM_CHAT_FILENAME

    def _remember_item_chat(self, item_id: str, chat_id: str) -> None:
        """记住「这个事项在哪个会话」（⇒ 审批后的结果卡知道发给谁）。

        * 写盘失败 ⇒ **只打警告，不影响业务**（网关不许因一条消息崩）；
        * 只留**最近** `ITEM_CHAT_LIMIT` 条（防文件无限长）。
        """
        if not item_id or not chat_id:
            return
        path = self._item_chat_path()
        try:
            data = self._read_item_chats()
            data[item_id] = {
                "chat_id": str(chat_id),
                "at": datetime.now().isoformat(timespec="seconds"),
            }
            if len(data) > ITEM_CHAT_LIMIT:
                keep = list(data.items())[-ITEM_CHAT_LIMIT:]
                data = dict(keep)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            LOGGER.warning("记事项会话失败（不影响业务）：%s", exc)

    def _read_item_chats(self) -> dict[str, Any]:
        """读「事项 → 会话」映射（**坏文件当空的**，不许崩）。"""
        path = self._item_chat_path()
        try:
            raw = path.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError, OSError):
            return {}
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _chat_for_item(self, item_id: str) -> str:
        """查「这个事项在哪个会话」（查不到 ⇒ 空串 ⇒ 不发）。"""
        record = self._read_item_chats().get(str(item_id))
        if not isinstance(record, Mapping):
            return ""
        return str(record.get("chat_id") or "")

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
