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

**为什么引导会话 / 首个发送者文件的位置能从 `dedupe_path` 反推**：
`scripts/feishu_gateway.py` 把 `dedupe_path` 设成 `<data_dir>/feishu-events.jsonl`
⇒ 父目录就是 `data_dir` ⇒ 引导会话文件 `<data_dir>/feishu-bootstrap-chat.txt`
与记录文件 `<data_dir>/feishu-first-sender.json` 都在同一个 `data_dir` 里
（⇒ **不需要改 `scripts/feishu_gateway.py`**）。
"""

from __future__ import annotations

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

#: 引导期「已认领」提示文本（**只发一次** —— 每条 bootstrap 消息都发会刷屏）。
BOOTSTRAP_CLAIM_TEXT = (
    "已认领：这个会话已绑定为老板的指令入口"
    "（后续可用 scripts/feishu_allow.py --confirm 锁死）"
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

        **引导期**（owner 空 + 引导会话）：非白名单的发送者**也会被放行**，
        并记下 first-sender + 发一次「已认领」提示 ⇒ 返回里带
        `bootstrap_claimed=True`。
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
            "bootstrap_claimed": bootstrap_claimed,
        }

    # ── 入口 2：一次卡片按钮点击 ──
    def handle_card_action(self, click: events.ApprovalClick) -> dict[str, Any]:
        """处理一次卡片点击 ⇒ **必须返回 toast dict**（真机：返回 None ⇒ 按钮转圈）。

        * 不在白名单 ⇒ `{"type":"error","content":"无权限"}`（**不调 resolver**）；
        * 在白名单 ⇒ 调 `resolver(card_id, item_id, approved)`
          （给了 `resolver_with_run_id` 就调它，多带 `run_id`），
          成功 ⇒ `{"type":"success","content":"已收到：继续/取消"}`；
          失败 ⇒ `{"type":"error","content":"失败原因"}`。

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

        return {"type": TOAST_SUCCESS, "content": f"已收到：{choice}"}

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
