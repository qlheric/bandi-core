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

**T13-3c 的小改（结果卡补「耗时 + 用量」+ 审批卡超时提醒）**

1. **结果卡多一行「耗时 / 用量」**（`cards.build_result_card` 加两个可选参数）：
   * `duration_s` —— **网关侧实测**（run 开始 → worker 结束）；
   * `tokens` —— **best-effort** `GET M1 /runs/{run_id}` 的 `budget.used_tokens`；
   * **取不到就传 `None`** ⇒ 卡片不显示那一半（**绝不填 0**）。
   两个时钟都**可注入**（`monotonic_fn` / `now_fn`）⇒ 测得到、不用真等。
2. **审批卡超时提醒**（`ApprovalReminder`）：网关内后台线程（daemon）每 60s 扫
   `var/feishu-approvals.jsonl` 里 `pending` 且**创建超过阈值**的卡 ⇒ 发一张
   **无按钮**的提醒卡 ⇒ 记 `reminded_at`（**每张卡最多提醒 1 次**）。
   已 approved / rejected / expired 的**不提醒**；线程崩了**不许拖垮网关**。

**T17c（TASK-051）的小改：`.bak` 启动加载（封掉「重启后重复派单」的口子）**

去重表存在的**唯一理由**就是「同一件事不许派两次单」。
T17a 加了轮转 ⇒ 旧键被挪进 `.bak` ⇒ **只读当前文件的网关重启后会忘掉旧键**
⇒ 同一事件重投**可能多派一次单**（脑侧复核 TASK-047 时发现的真口子）。

现在：

1. `_seen_keys()` **第一次**加载时走 `rotation.read_jsonl_with_backups`
   ⇒ **当前文件 + 窗口内的 `.bak`** 一起读（坏行跳过，坏行不影响其它键）；
2. 审批提醒的「pending 扫描」**同样跨备份**读
   ⇒ 轮转过的「还在等拍板」的卡**不会漏提醒**；
3. 轮转阈值与保留天数**可配**（构造参数 + CLI 开关）：
   `keep_days`（默认 7）/ `dedupe_max_bytes`（默认 8MB）/
   `approval_max_bytes`（默认 2MB）。

**去重/审批语义一个字没改** —— 只是「读哪儿」从「只读当前文件」变成
「当前文件 + 窗口内的备份」。
"""

from __future__ import annotations

from v2.console import policy as policy_mod

import inspect
import json
import logging
import os
import threading
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from v2.touch import cards, config as touch_config, events, inbox as inbox_mod, rotation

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
#: 产品型请求的识别词：需要先立项，不直接派单。
_PRODUCT_VERBS = ("做一个", "制作一个", "开发一个", "搭一个", "建一个", "实现一个")
_PRODUCT_OBJECTS = ("桌面", "宠物", "应用", "客户端", "工具", "系统", "网站", "产品")
_PRODUCT_SPEC_KEYS = ("目录", "技术栈", "模型", "Agent", "分工")


def _product_intake_text() -> str:
    return (
        "收到的是产品型任务，先不派单。请回填五项：\n"
        "目录=…\n技术栈=…\n模型=…\nAgent=…\n分工=…\n"
        "可参考默认：目录 G:\\workagent1\\<项目名>；技术栈 Electron/Node；"
        "模型按任务选；Agent 默认 Cursor；分工=先方案后实现。"
    )


def _needs_product_intake(text: str) -> bool:
    body = str(text or "")
    if not body.strip():
        return False
    return any(v in body for v in _PRODUCT_VERBS) and any(o in body for o in _PRODUCT_OBJECTS)


def _has_product_spec(text: str) -> bool:
    body = str(text or "")
    return all((key + "=" in body or key + "：" in body or key + ":" in body) for key in _PRODUCT_SPEC_KEYS)


BOOTSTRAP_CLAIM_TEXT = (
    "已认领：这个会话已绑定为老板的指令入口"
    "（后续可用 scripts/feishu_allow.py --confirm 锁死）"
)

# ─── T13-3c：审批状态账 + 超时提醒 ──────────────────────────────────────

#: 审批状态账的文件名（**JSONL，只追加**）—— 记「哪张审批卡、什么时候发的、
#: 后来拍板了没有、提醒过没有」。
#:
#: **为什么要它**：审批卡是**发出去就没了**的东西 —— 老板忘了点，
#: V2 这边**没有任何地方**记着「还有一张卡在等他」⇒ 超时提醒无从谈起。
APPROVAL_STATE_FILENAME = "feishu-approvals.jsonl"

#: 审批卡**超时**的默认阈值（分钟）—— 超过这个时长还没拍板 ⇒ 提醒一次。
DEFAULT_APPROVAL_REMIND_MINUTES = 15

#: 提醒扫描的间隔（秒）—— 后台线程每 60s 扫一次。
APPROVAL_REMIND_SCAN_INTERVAL_S = 60.0

#: 审批卡**最长挂着**多久（分钟）—— 超过 ⇒ 记 `expired`（**不再提醒**）。
#:
#: **为什么要有上限**：老板可能一周后才想起来 ⇒ 那时候提醒已无意义。
DEFAULT_APPROVAL_EXPIRE_MINUTES = 24 * 60

#: 审批状态账里的几类记录（`kind` 字段的取值）。
APPROVAL_KIND_PENDING = "approval_pending"
APPROVAL_KIND_DECIDED = "approval_decided"
APPROVAL_KIND_REMINDER = "approval_reminder"
APPROVAL_KIND_EXPIRED = "approval_expired"

#: 审批卡的**终态**（这些状态**不提醒**）。
APPROVAL_TERMINAL_STATUSES = ("approved", "rejected", "expired")

# ─── T17a：运行账轮转参数 ──────────────────────────────────────

#: 去重表的轮转阈值（**8 MB**）—— 超了就改名存档。
DEDUPE_ROTATE_MAX_BYTES = 8 * 1024 * 1024

#: 审批状态账的轮转阈值（**2 MB**）—— 超了就改名存档。
APPROVAL_ROTATE_MAX_BYTES = 2 * 1024 * 1024

#: 轮转出来的备份**保留几天**（T17a）—— 超期的备份自动删掉。
ROTATE_KEEP_DAYS = 7


def _pick_int(new: int | None, legacy: int | None, default: int) -> int:
    """挑一个整数（**新名优先** ⇒ 旧名兼容 ⇒ 都不给 ⇒ 缺省）。

    **为什么用 `None` 当「没给」的哨兵**：缺省值本身就是合法取值
    （7 天 / 8MB / 2MB）⇒ 不能拿缺省值当哨兵 ⇒ 只能用 `None`。

    **为什么要有旧名**：T17a 的构造参数名（`rotate_keep_days` /
    `dedupe_rotate_max_bytes` / `approval_rotate_max_bytes`）**已经在用**
    ⇒ 不许悄悄改名打断既有调用方 ⇒ 保留为**别名**。
    """
    if new is not None:
        return int(new)
    if legacy is not None:
        return int(legacy)
    return int(default)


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


def _epoch_to_iso(epoch: float) -> str:
    """epoch 秒 → ISO 字符串（**带时区** ⇒ 解析回来不会丢偏移）。"""
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).isoformat()


def _iso_to_epoch(text: str) -> float | None:
    """ISO 字符串 → epoch 秒（解析不了 ⇒ `None`，**不猜**）。"""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        parsed = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _append_jsonl(path: Path, record: Mapping[str, Any]) -> None:
    """往 JSONL **追加**一行并 `fsync`（防崩溃丢记录）。

    * 写盘失败 ⇒ **吞掉并记日志**（审批提醒是**尽力而为**，不许拖垮网关）；
    * **只追加不覆盖** ⇒ 历史记录永远在。
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(dict(record), ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        LOGGER.warning("写审批状态账失败（不影响业务）：%s", exc)


def _no_merge_key(record: dict[str, Any]) -> Any:
    """「永远不合并」的取键函数 —— 审批状态账用它。

    **为什么**：审批账的记录**没有 `key` 字段**（它们按 `card_id`/`item_id`
    归并，那套逻辑在 `_pending_entries` 里）⇒ 若按 `key` 合并，两条**没有 key**
    的记录会被当成同一条 ⇒ **少读一条** ⇒ 漏提醒。
    返回 `None` ⇒ 每条记录各自独立（**一条都不丢**）。
    """
    return None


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
    :param m1_client: **可选**的 M1 客户端（要 `get_run(run_id)`）——
        用来 best-effort 取 `budget.used_tokens`（T13-3c）。
        **不给 ⇒ 结果卡不显示「用量」**（绝不造数）。
    :param monotonic_fn: **可选**的单调钟（默认 `time.monotonic`）—— 测耗时用。
    :param now_fn: **可选**的墙钟（默认 `time.time`）—— 记审批状态账用。
    :param keep_days: **可选**的轮转备份保留天数（默认 7 天，T17c）。
        **同时是 `.bak` 的读窗口** ⇒ 保留几天就读几天的备份。
    :param dedupe_max_bytes: **可选**的去重表轮转阈值（默认 8MB，T17c）。
    :param approval_max_bytes: **可选**的审批账轮转阈值（默认 2MB，T17c）。
    :param rotate_keep_days: **可选**的旧名（等价于 `keep_days`）—— 兼容保留。
    :param dedupe_rotate_max_bytes: **可选**的旧名（等价于 `dedupe_max_bytes`）。
    :param approval_rotate_max_bytes: **可选**的旧名（等价于 `approval_max_bytes`）。

    **T17a**：去重键**进程内缓存**（`_seen`）+ 运行账**按大小轮转**。
    **T17c**：启动时**跨 `.bak` 加载去重键** ⇒ **进程重启后旧键仍在**
    （否则同一事件重投**可能多派一次单**）。
    """

    def __init__(
        self,
        api: Any,
        *,
        runner: Callable[..., dict],
        resolver: Callable[[int, str, bool], dict],
        config: GatewayConfig,
        resolver_with_run_id: Callable[[int, str, bool, str], dict] | None = None,
        m1_client: Any | None = None,
        monotonic_fn: Callable[[], float] = time.monotonic,
        now_fn: Callable[[], float] = time.time,
        # ── T17c：轮转阈值与保留天数（**可配**；`None` ⇒ 没给）──
        keep_days: int | None = None,
        dedupe_max_bytes: int | None = None,
        approval_max_bytes: int | None = None,
        # ── T17a 的旧名（**别名**：给了就生效；新名优先）──
        rotate_keep_days: int | None = None,
        dedupe_rotate_max_bytes: int | None = None,
        approval_rotate_max_bytes: int | None = None,
        task_recorder: Callable[[str, dict[str, Any]], Any] | None = None,
        inbox_path: Path | None = None,
    ) -> None:
        self._api = api
        self._runner = runner
        self._resolver = resolver
        self._config = config
        self._resolver_with_run_id = resolver_with_run_id
        # T13-3c：M1 客户端（**可选**）—— 只用来 best-effort 取 tokens。
        self._m1_client = m1_client
        # 任务账回调（可选）：`(action, payload) -> Any`，失败**不阻塞**飞书回复。
        self._task_recorder = task_recorder
        self._inbox = inbox_mod.Inbox(inbox_path or (config.effective_data_dir / "feishu-inbox.jsonl"))
        # 两个时钟都**可注入** ⇒ 测试不靠真等。
        self._monotonic = monotonic_fn
        self._now = now_fn
        # T17a：去重键的**进程内集合**（首次判重时一次性加载 ⇒ 之后 O(1)）。
        # `None` = 还没加载（**懒加载** ⇒ 没跑过判重就不占内存）。
        self._seen: set[str] | None = None
        # 去重表读故障：本轮只当空集，但**不缓存**，下一次消息必须重读。
        self._seen_unavailable = False
        # T17c：三个轮转参数（**可注入** ⇒ 单测能用小阈值触发轮转；
        # 新名优先，旧名当别名 ⇒ 既有调用方一字不改也能用）。
        self._keep_days = _pick_int(
            keep_days, rotate_keep_days, ROTATE_KEEP_DAYS
        )
        self._dedupe_max_bytes = _pick_int(
            dedupe_max_bytes, dedupe_rotate_max_bytes, DEDUPE_ROTATE_MAX_BYTES
        )
        self._approval_max_bytes = _pick_int(
            approval_max_bytes, approval_rotate_max_bytes, APPROVAL_ROTATE_MAX_BYTES
        )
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

    @property
    def data_dir(self) -> Path:
        """运行产物目录（审批状态账也落在这儿）。"""
        return self._config.effective_data_dir

    # ── 入口 1：一条入站消息 ──
    def _record_task(self, action: str, payload: dict[str, Any]) -> Any:
        """best-effort 任务账回调：记不上只 warning，**不影响飞书主流程**。"""
        if self._task_recorder is None:
            return None
        try:
            return self._task_recorder(action, dict(payload))
        except Exception as exc:  # noqa: BLE001 - 账本坏不许拖垮消息处理
            LOGGER.warning("任务账写入失败（action=%s）：%s", action, exc)
            return None

    def handle_message(self, msg: events.InboundMessage) -> dict[str, Any] | None:
        """公开入口：正常返回即标 Inbox done；异常/进程退出则留 pending 供重放。"""
        result: dict[str, Any] | None = None
        try:
            result = self._handle_message(msg)
            return result
        finally:
            # duplicate / deferred 都不能当成功：留下 pending，下一次重放才有机会。
            if result is not None and result.get("status") not in ("duplicate", "deferred"):
                keys = {msg.event_id}
                if msg.replay_of:
                    keys.add(msg.replay_of)
                for key in keys:
                    try:
                        self._inbox.mark_done(key)
                    except OSError as exc:  # noqa: BLE001 - 账本坏不许拖垮回复
                        LOGGER.warning("inbox 标记 done 失败：%s", exc)

    def replay_pending(self, *, min_age_s: float = inbox_mod.DEFAULT_MIN_AGE_S) -> int:
        """把超时仍未完成的入站消息重派一次；返回重放条数。"""
        tries = 0
        for record in self._inbox.pending(min_age_s=min_age_s):
            replay = events.InboundMessage(
                event_id=f"{record.event_id}:replay",
                # 重放必须有独立 message_id：不能拿原 id 去撞原消息的去重键。
                message_id=f"replay:{record.event_id}",
                chat_id=record.chat_id,
                open_id=record.open_id,
                text=record.text,
                is_p2p=record.is_p2p,
                replay_of=record.event_id,
            )
            try:
                out = self.handle_message(replay)
                if out is not None and out.get("status") not in ("duplicate", "deferred"):
                    self._inbox.mark_done(record.event_id)
                    tries += 1
            except Exception as exc:  # noqa: BLE001 - 重放失败留 pending，下次再试
                LOGGER.warning("inbox 重放失败 event=%s：%s", record.event_id, exc)
        return tries

    def _handle_message(self, msg: events.InboundMessage) -> dict[str, Any] | None:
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
        if self._seen_unavailable:
            # fail-closed：去重账读不出来时宁可暂不派单，也不拿空集硬派。
            return self._defer_dedupe(msg)
        if any(key in seen for key in keys):
            return {
                "status": "duplicate",
                "reason": "already_seen",
                "keys": list(keys),
            }

        # 3. 先落 inbox，再记去重键：只要消息可能丢，必须留下可重放记录。
        #    （先记去重键后落 inbox 时，崩在中间就成了「永远查不到、也永不重放」。）
        self._inbox.record(msg)
        self._append_keys(keys)

        # 重放用新的去重身份（event_id/message_id），但派单逻辑仍用原事件 id：
        # M1 的 dedup_key 因此还能合并同一条业务，不会被重放拆成两条。
        logical_event_id = msg.replay_of or msg.event_id
        dispatch_msg = events.InboundMessage(
            event_id=logical_event_id,
            message_id=msg.message_id,
            chat_id=msg.chat_id,
            open_id=msg.open_id,
            text=msg.text,
            is_p2p=msg.is_p2p,
        )
        dispatch = events.message_to_dispatch(dispatch_msg, to=self._config.default_to)
        dispatch["budget"] = policy_mod.run_budget()

        # 3.5 产品型订单先立项，不替老板预设目录/模型/Agent。
        if _needs_product_intake(msg.text) and not _has_product_spec(msg.text):
            sent = self._safe_send_text(msg.chat_id, _product_intake_text())
            return {
                "status": "needs_intake",
                "reason": "product_intake_required",
                "sent": sent,
            }

        # 3.55 inbox 已在去重键之前落盘；这里不再重复记录。

        # 3.6 先把消息写进任务账，再建 run：网关即使退出，任务和原文也还在。
        feishu_task_id = self._record_task(
            "created",
            {
                "event_id": logical_event_id,
                "run_id": "",
                "title": str(dispatch.get("summary") or msg.text)[:160],
                "prompt_preview": str(msg.text or "")[:240],
                "source": "feishu",
            },
        )

        # 4. 派单（runner 抛异常 ⇒ 不向飞书抛）
        #
        # **T11d**：接单卡**前置** —— runner 在**建 run 成功后、跑 worker 之前**
        # 调 `on_dispatched` ⇒ 老板 2 秒内就能看到「已接单」（不等 worker）。
        # `ack_state` 记住接单卡发没发 ⇒ worker 跑完**不再重发**接单卡。
        ack_state = {"attempted": False, "sent": False}

        # T13-3c：**耗时**从「run 开始」量到「worker 结束」。
        # 起点：runner 建 run 成功（`on_dispatched` 回调）⇒ 那一刻 run 才真的存在；
        # **回调没来过**（老 runner）⇒ 退回「收到消息」那一刻。
        timing = {"started_at": self._monotonic()}

        def _on_dispatched(payload: Mapping[str, Any]) -> None:
            """runner 回调：**run 已建好** ⇒ 立刻发接单卡。

            * `needs_approval=True` ⇒ **不发接单卡**（命中拦截 ⇒ 只发审批卡）；
            * 发不出去 ⇒ 记 `sent=False`（**不抛** —— 链那边也会兜住）。
            """
            timing["started_at"] = self._monotonic()
            timing["run_id"] = str(payload.get("run_id") or "")
            if bool(payload.get("needs_approval")):
                LOGGER.info(
                    "命中拦截 ⇒ 不发接单卡（只发审批卡）：run=%s",
                    payload.get("run_id") or "",
                )
                return
            card = self._build_ack_card(dispatch, payload, logical_event_id)
            ack_state["attempted"] = True
            ack_state["sent"] = self._safe_send_card(msg.chat_id, card)
            if ack_state["sent"]:
                LOGGER.info("已发接单卡：run=%s", payload.get("run_id") or "")
            # run 建好后把 run_id 写回早建任务，run_sync 才不会另建 M1 占位单。
            if feishu_task_id:
                self._record_task(
                    "event",
                    {
                        "task_id": feishu_task_id,
                        "run_id": str(payload.get("run_id") or ""),
                        "type": "assigned",
                        "note": "run 已创建，飞书任务接管",
                    },
                )
                # worker 马上就开跑 ⇒ 先把业务状态推到 doing；
                # 否则长单在账上会一直显示 todo，直到结果回来。
                self._record_task(
                    "event",
                    {
                        "task_id": feishu_task_id,
                        "run_id": str(payload.get("run_id") or ""),
                        "type": "started",
                        "note": "飞书 worker 已开始",
                    },
                )

        try:
            if self._runner_takes_on_dispatched:
                result = self._runner(
                    dispatch, logical_event_id, on_dispatched=_on_dispatched
                )
            else:
                # 老 runner（只收两个位置参数）⇒ **一字不变**地走老路。
                result = self._runner(dispatch, logical_event_id)
        except Exception as exc:  # noqa: BLE001 - 网关不许因一条消息崩
            # 接单卡已发 ⇒ **只补一条失败文本**（**不发**「失败」卡）。
            self._safe_send_text(msg.chat_id, f"失败：{exc}（已记录）")
            if feishu_task_id:
                self._record_task(
                    "event",
                    {
                        "task_id": feishu_task_id,
                        "run_id": str(timing.get("run_id") or ""),
                        "type": "failed",
                        "note": f"{type(exc).__name__}: {exc}"[:300],
                    },
                )
            return {
                "status": "failed",
                "reason": type(exc).__name__,
                "error": str(exc),
                "ack_sent": bool(ack_state["sent"]),
                "result_sent": False,
            }

        result = result if isinstance(result, Mapping) else {}
        run_id = str(result.get("run_id") or "")
        summary = str(dispatch.get("summary") or dispatch.get("prompt") or "").strip()
        # 任务已在收单时创建；这里不再重复建。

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
            item_id = str(result.get("item_id") or logical_event_id)
            card_id = int(result.get("card_id") or 1)
            run_id = str(result.get("run_id") or "")
            title = str(ask_map.get("title") or dispatch.get("summary") or "需要审批")
            approval_card = cards.build_approval_card(
                card_id=card_id,
                item_id=item_id,
                run_id=run_id,
                title=title,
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
            # T13-3c：把「这张审批卡还在等他」**记进审批状态账**
            # ⇒ 超时提醒线程才知道该提醒谁、提醒到哪个会话。
            self._record_approval_pending(
                card_id=card_id,
                item_id=item_id,
                run_id=run_id,
                chat_id=msg.chat_id,
                title=title,
            )
            self._record_task("event", {"run_id": run_id, "type": "needs_human", "note": title})
            return {
                "status": "awaiting_approval",
                "dispatch": dict(dispatch),
                "run_id": run_id,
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
            duration_s = self._elapsed_since(timing["started_at"])
            tokens = self._fetch_used_tokens(run_id)
            report_rel, report_abs = self._write_report_artifact(
                run_id, str(worker_map.get("text") or "")
            )
            if report_abs is None:
                report_rel, report_abs = self._find_report_path(
                    str(worker_map.get("text") or "")
                )
            result_card = self._build_result_card(
                run_id, worker_map, tokens=tokens, duration_s=duration_s,
                report_path=report_rel,
            )
            result_sent = self._safe_send_card(msg.chat_id, result_card)
            if result_sent:
                LOGGER.info("已发结果卡：run=%s", run_id)
            if report_abs is not None:
                file_sent = self._safe_send_file(msg.chat_id, report_abs)
                LOGGER.info("回报文件：%s（发送=%s）", report_rel, file_sent)
            self._record_task(
                "event",
                {
                    "run_id": run_id,
                    "task_id": feishu_task_id,
                    "type": (
                        "failed"
                        if (worker_map.get("success") is False or worker_map.get("ok") is False)
                        else "completed"
                    ),
                    "note": "飞书结果卡",
                },
            )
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
                "duration_s": duration_s,
                "tokens": tokens,
            }

        # ③ 接单卡（**行为一字不变** —— 没有 worker 的老路径）
        if not ack_state["attempted"]:
            ack_state["attempted"] = True
            ack_state["sent"] = self._safe_send_card(
                msg.chat_id, self._build_ack_card(dispatch, result, logical_event_id)
            )

        self._record_task("event", {"run_id": str(result.get("run_id") or ""), "type": "assigned"})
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

        **T13-3c**：点完就把审批状态账里那张卡标成**已拍板**
        （approved / rejected）⇒ 超时提醒线程**不再**提醒它。
        """
        if click.open_id not in self._config.owner_open_ids:
            if not self._config.bootstrap_open:
                return {"type": TOAST_ERROR, "content": "无权限"}
            # 引导期：**只认已认领的那个发送者**（2026-11-08 审查修复）。
            # 原实现只看 `bootstrap_open` ⇒ 群里任何看见卡片的人都能点「继续」批掉
            # 一个危险动作。审批的点击权必须收敛到「已认领的 owner 候选」。
            claimed = touch_config.read_first_sender_open_id(
                self._config.effective_data_dir
            )
            if claimed is not None and claimed != click.open_id:
                return {
                    "type": TOAST_ERROR,
                    "content": "无权限：这张审批卡不属于你",
                }
            # 引导期 ⇒ 记 first-sender（认领）；**不发**「已认领」提示
            # （点击没有 chat_id ⇒ 提示发不出去 ⇒ 不能吃 `notice_sent_at`）
            self._claim_bootstrap("", click.open_id, with_notice=False)

        choice = events.CHOICE_CONTINUE if click.approved else events.CHOICE_CANCEL
        # T13-3c：审批放行后 worker 才跑 ⇒ **耗时**从这里量起。
        started_at = self._monotonic()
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
                # **不记「已拍板」**：resolver 都没成功，M1 里那张卡还是 pending
                # ⇒ 记了会让超时提醒线程永远闭嘴（2026-11-08 审查修复）。
                return {"type": TOAST_ERROR, "content": f"失败：{error}"}
            if result.get("ok") is False:
                return {"type": TOAST_ERROR, "content": "失败：审批未生效"}

        # T13-3c：**真的拍板了** ⇒ 记进审批状态账（提醒线程据此不再提醒这张卡）。
        self._record_approval_decided(
            card_id=click.card_id,
            item_id=click.item_id,
            status="approved" if click.approved else "rejected",
        )

        if isinstance(result, Mapping):
            # resolver 成功 ⇒ 若它带了 worker 结果 ⇒ 发**结果卡**
            # （点「继续」后老板要能看到执行结果）。
            worker = result.get("worker")
            if isinstance(worker, Mapping) and worker:
                self._send_result_after_approval(
                    click,
                    worker,
                    duration_s=self._elapsed_since(started_at),
                )

        # 任务账：审批动作也回写（best-effort；run_id 命不中就不记）。
        self._record_task(
            "event",
            {
                "run_id": str(click.run_id or ""),
                "type": "answered",
                "note": "approve" if click.approved else "deny",
            },
        )
        if not click.approved:
            self._record_task("event", {"run_id": str(click.run_id or ""), "type": "failed", "note": "approval_denied"})
        elif isinstance(result, Mapping) and isinstance(result.get("worker"), Mapping) and result["worker"]:
            self._record_task("event", {"run_id": str(click.run_id or ""), "type": "completed", "note": "approval_worker"})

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

    # ── 内部：结果卡（T11c / T13-3c）────────────────────────────────────

    def _report_root(self) -> Path:
        """回报文件根：优先显式 data_dir，其次 effective_data_dir（兼容测试替身）。"""
        raw = getattr(self._config, "data_dir", None)
        return Path(raw) if raw is not None else Path(self.data_dir)

    def _write_report_artifact(self, run_id: str, text: str) -> tuple[str, Path | None]:
        """长回报落成 docs/reports/*.md，返回 (相对路径, 绝对路径)。"""
        if len(text) < 800:
            return "", None
        try:
            root = self._report_root().resolve()
            for candidate in [root, *root.parents]:
                if (candidate / ".git").is_dir():
                    root = candidate
                    break
            folder = root / "docs" / "reports"
            folder.mkdir(parents=True, exist_ok=True)
            safe_id = run_id.rsplit("_", 1)[-1][:12] or "run"
            name = f"feishu-{safe_id}-{time.strftime('%Y%m%d-%H%M')}.md"
            path = folder / name
            body = (
                f"# 飞书回报 · {run_id}\n\n"
                f"> 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n\n---\n\n"
                f"{text}\n"
            )
            path.write_text(body, encoding="utf-8")
            return path.relative_to(root).as_posix(), path
        except OSError as exc:
            LOGGER.warning("写回报文件失败：%s", exc)
            return "", None

    def _find_report_path(self, text: str) -> tuple[str, Path | None]:
        """M1 自己在回答里写了 docs/reports/xxx.md ⇒ 认领并发送。"""
        match = re.search(r"docs/reports/[A-Za-z0-9._\-\u4e00-\u9fff]+\.md", text or "")
        if not match:
            return "", None
        try:
            root = self._report_root().resolve()
            for candidate in [root, *root.parents]:
                if (candidate / ".git").is_dir():
                    root = candidate
                    break
            path = (root / match.group(0)).resolve()
            reports = (root / "docs" / "reports").resolve()
            path.relative_to(reports)
            if not path.is_file():
                return "", None
            return path.relative_to(root).as_posix(), path
        except (OSError, ValueError):
            return "", None

    def _safe_send_file(self, chat_id: str, path: Path | None) -> bool:
        if path is None or not hasattr(self._api, "send_file"):
            return False
        try:
            self._api.send_file(chat_id, path)
            return True
        except Exception as exc:  # noqa: BLE001 - 文件发不出去不拖垮结果卡
            LOGGER.warning("发送回报文件失败：%s", exc)
            return False

    @staticmethod
    def _build_result_card(
        run_id: str,
        worker: Mapping[str, Any],
        *,
        tokens: int | None = None,
        duration_s: float | None = None,
        report_path: str = "",
    ) -> dict[str, Any]:
        """按 worker 的**自述**造一张结果卡。

        **判据只有 worker 自己说的**（R6）：`success` / `reason_kind` ——
        **绝不看 stderr**（dsh 成功跑时 stderr 里也有插件告警 ⇒ 拿它判会全红）。

        * `summary` —— 有文本就展示（卡片自己会截断），没有 ⇒ 「无文本摘要」；
        * `evidence` —— run_id / reason_kind / 事件条数 / 文本长度；
        * `cost_micro_usd` —— **传 `None`**（worker 没有成本数据 ⇒ **不造数**）；
        * `duration_s` / `tokens` —— T13-3c 的两项（**取不到就是 `None`**
          ⇒ 卡片不显示那一半）。
        """
        success = bool(worker.get("success"))
        status = RESULT_STATUS_SUCCESS if success else RESULT_STATUS_FAILURE
        text = str(worker.get("text") or "").strip()
        summary = text if text else NO_TEXT_SUMMARY
        if report_path:
            summary = text[:500].rstrip() + "\n\n…全文已生成：" + report_path
        evidence = [
            f"run_id：{run_id}",
            f"reason_kind：{worker.get('reason_kind') or ''}",
            f"事件条数：{worker.get('events')}",
            f"文本长度：{worker.get('text_len')}",
        ]
        if report_path:
            evidence.append(f"全文文件：{report_path}")
        card = cards.build_result_card(
            run_id=run_id,
            status=status,
            summary=summary,
            evidence=evidence,
            cost_micro_usd=None,
            tokens=tokens,
            duration_s=duration_s,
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
        *,
        duration_s: float | None = None,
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
        tokens = self._fetch_used_tokens(click.run_id or "")
        card = self._build_result_card(
            click.run_id or "", worker, tokens=tokens, duration_s=duration_s
        )
        return self._safe_send_card(chat_id, card)

    # ── 内部：耗时 / 用量（T13-3c）──────────────────────────────────────

    def _elapsed_since(self, started_at: float) -> float | None:
        """从 `started_at` 到现在过了几秒（**量不出来就 `None`**）。

        * 单调钟回退（`started_at` 更大）⇒ `None`（**不许显示负数**）；
        * 结果**保留三位小数**（卡片自己会四舍五入成一位）。
        """
        try:
            now = float(self._monotonic())
            started = float(started_at)
        except (TypeError, ValueError):
            return None
        elapsed = now - started
        if elapsed < 0:
            return None
        return round(elapsed, 3)

    def _fetch_used_tokens(self, run_id: str) -> int | None:
        """best-effort 取这条 run 的 `budget.used_tokens`（**取不到 ⇒ `None`**）。

        * 没有 `m1_client` / 没有 `run_id` ⇒ `None`；
        * M1 不可达（异常）⇒ `None`（**绝不填 0**）；
        * 字段缺失 / 不是整数 ⇒ `None`；
        * `used_tokens <= 0` ⇒ `None`（**0 等于「没记上」**，
          显示「用量 0 tokens」会误导老板）。
        """
        if self._m1_client is None or not run_id:
            return None
        getter = getattr(self._m1_client, "get_run", None)
        if getter is None:
            return None
        try:
            snapshot = getter(run_id)
        except Exception as exc:  # noqa: BLE001 - 取不到就不显示，不许崩
            LOGGER.info("取 run 用量失败（结果卡不显示用量）：run=%s %s", run_id, exc)
            return None
        if not isinstance(snapshot, Mapping):
            return None
        usage = snapshot.get("budget")
        if not isinstance(usage, Mapping):
            return None
        value = usage.get("used_tokens")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if value <= 0:
            return None
        return value

    # ── 内部：审批状态账（T13-3c）───────────────────────────────────────

    def _approval_state_path(self) -> Path:
        """审批状态账的位置（`data_dir/feishu-approvals.jsonl`）。"""
        return self.data_dir / APPROVAL_STATE_FILENAME

    def _rotate_approval_state(self) -> None:
        """审批状态账**轮转**（T17a）—— 超 2MB 就改名存档，旧备份留 7 天。

        **失败不崩**：轮转内部已兜住异常 ⇒ 这里只调不处理。
        """
        rotation.rotate_if_needed(
            self._approval_state_path(),
            max_bytes=self._approval_max_bytes,
            keep_days=self._keep_days,
            now=float(self._now()),
        )

    def _record_approval_pending(
        self,
        *,
        card_id: int,
        item_id: str,
        run_id: str,
        chat_id: str,
        title: str,
    ) -> None:
        """记一条「这张审批卡还在等老板」（**追加**）。

        写盘失败 ⇒ **只打警告**（网关不许因一条账崩）。
        """
        created = float(self._now())
        self._rotate_approval_state()
        _append_jsonl(
            self._approval_state_path(),
            {
                "kind": APPROVAL_KIND_PENDING,
                "card_id": int(card_id),
                "item_id": str(item_id),
                "run_id": str(run_id),
                "chat_id": str(chat_id),
                "title": str(title),
                "status": "pending",
                "created_at": _epoch_to_iso(created),
                "created_epoch": created,
            },
        )

    def _record_approval_decided(self, *, card_id: int, item_id: str, status: str) -> None:
        """记一条「这张卡已经拍板了」（`approved` / `rejected`）。"""
        self._rotate_approval_state()
        _append_jsonl(
            self._approval_state_path(),
            {
                "kind": APPROVAL_KIND_DECIDED,
                "card_id": int(card_id),
                "item_id": str(item_id),
                "status": str(status),
                "decided_at": _epoch_to_iso(float(self._now())),
            },
        )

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

    # ── 内部：去重失败 ──
    def _defer_dedupe(self, msg: events.InboundMessage) -> dict[str, Any]:
        """去重账读不出来：记 deferred，超过上限转 dead_letter，不派单。"""
        reason = "去重账读不出来，暂不派单"
        self._inbox.defer(msg, reason)
        attempts = self._inbox.attempts(msg.event_id)
        if attempts >= inbox_mod.DEFAULT_MAX_ATTEMPTS:
            self._inbox.mark_dead(msg.event_id, reason)
            self._safe_send_text(
                msg.chat_id,
                "去重账持续不可用，这条消息已转人工死信，未执行；请修复去重账后重发。",
            )
            return {
                "status": "dead_letter",
                "reason": "dedupe_unavailable",
                "attempts": attempts,
            }
        self._safe_send_text(
            msg.chat_id,
            "去重账暂不可用，这条消息已记录、未执行；稍后自动重试。",
        )
        return {
            "status": "deferred",
            "reason": "dedupe_unavailable",
            "attempts": attempts,
        }

    # ── 内部：去重键 ──
    @staticmethod
    def _message_keys(msg: events.InboundMessage) -> tuple[str, ...]:
        """一条消息对应的**两个**去重键（`event_id` + `message_id`）。"""
        keys = [f"{EVENT_KEY_PREFIX}{msg.event_id}"]
        if msg.message_id:
            keys.append(f"{MESSAGE_KEY_PREFIX}{msg.message_id}")
        return tuple(keys)

    def _seen_keys(self) -> set[str]:
        """已见过的键集合（**T17a：内存化** ⇒ O(1) 查询，不每条消息读盘）。

        **行为一字不变**：还是「读去重表 ⇒ 键集合」，但——
        * **第一次**调用 ⇒ 把整个 JSONL **一次性**读进内存（坏行跳过，不崩）；
        * 之后 ⇒ **直接返回内存集合**（**不再读盘**）；
        * `_append_keys` 追加后 ⇒ **同步更新内存集合**（新键立即生效）。

        **为什么内存化**：原实现每条消息都 `read_text` 整个文件 ⇒ O(n) 读盘，
        消息一多就越来越慢（T17a 审查待办 1/3）。

        **T17c：跨 `.bak` 加载（封掉「重启后重复派单」）**

        轮转把旧键挪进 `.bak` ⇒ **只读当前文件的话，进程重启后旧键就忘了**
        ⇒ 同一事件重投**可能多派一次单**（去重表存在的唯一理由被架空）。

        所以第一次加载走 `rotation.read_jsonl_with_backups`：
        **当前文件 + 窗口内的 `.bak`** 一起读（坏行跳过）⇒ **重启后旧键仍在**。

        * 读窗口 = `keep_days`（与**清理**窗口同口径 ⇒ 读到的与留下的同口径）；
        * 账本在、但**一个都读不出来** ⇒ 记警告 + 当作空集
          （**网关不许因为账本读不出来而崩**）。
        """
        if self._seen is not None:
            return self._seen
        path = Path(self._config.dedupe_path)
        seen: set[str] = set()
        try:
            records = rotation.read_jsonl_with_backups(
                path,
                keep_days=self._keep_days,
                now=float(self._now()),
            )
        except rotation.FactLogUnavailable as exc:
            # 账本在、但**一个都读不出来** ⇒ 故障（不是「空」）⇒ 网关不许崩。
            # 但**不能缓存空集**：否则接下来所有消息都绕过旧键判重。
            LOGGER.warning("去重表读不出来（本轮当空集，下次重读）：%s", exc)
            self._seen_unavailable = True
            return set()
        self._seen_unavailable = False
        for record in records:
            key = record.get("key")
            if isinstance(key, str) and key:
                seen.add(key)
        # **照样缓存**（哪怕文件不存在）：本进程内追加的键会同步进来。
        self._seen = seen
        return seen

    def _append_keys(self, keys: tuple[str, ...]) -> None:
        """把去重键**追加**写进去并 `fsync`（防崩溃丢记录）。

        **T17a 两处改动**（**业务语义不变**）：
        1. 追加前**先轮转**（`max_bytes=8MB` / `keep_days=7`，**T17c 起可配**）
           ⇒ 去重表不会无限长；
        2. 写完**同步更新内存集合**（`self._seen`）⇒ 新键**立即**能判重
           （不必等下次进程启动）。
        """
        path = Path(self._config.dedupe_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 轮转失败**不许**影响业务（`rotate_if_needed` 内部已经兜住异常）。
        rotation.rotate_if_needed(
            path,
            max_bytes=self._dedupe_max_bytes,
            keep_days=self._keep_days,
            now=float(self._now()),
        )
        at = datetime.now().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as handle:
            for key in keys:
                handle.write(
                    json.dumps({"key": key, "at": at}, ensure_ascii=False) + "\n"
                )
            handle.flush()
            os.fsync(handle.fileno())
        # 同步内存集合（**新键立即生效**）。读故障时**保持 None**，
        # 让下一次 _seen_keys 重读旧键，不能只缓存本次新键。
        if self._seen is not None:
            self._seen.update(keys)
        elif not self._seen_unavailable:
            self._seen = set(keys)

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


class ApprovalReminder:
    """审批卡**超时提醒器**（T13-3c §1.2）—— 后台线程，每 60s 扫一次。

    **做什么**：扫 `data_dir/feishu-approvals.jsonl` ⇒ 找出
    `pending` **且**创建超过 `remind_minutes` 的审批卡 ⇒ 发一张
    **无按钮**的提醒卡（「原审批卡还在等你」）⇒ 记 `reminded_at`。

    **每张卡最多提醒 1 次**：幂等键 = `(card_id, item_id)` + 已有 `reminded_at`
    ⇒ 第二次扫描**不再**提醒。

    **已拍板的（approved / rejected / expired）不提醒**。

    **线程崩了不许拖垮网关**：扫描体整个包在 `try/except` 里 ⇒
    异常只记日志，线程继续下一轮。

    **时间源可注入**（`now_fn`）⇒ 测试用假时钟，**不真等**。

    **T17a**：提醒线程写的审批账**同样轮转**（与网关写的是同一个文件）。

    **T17c**：pending 扫描**跨 `.bak`** 读 —— 轮转把「还在等拍板」的记录挪进
    `.bak` 了 ⇒ 只读当前文件就会**漏提醒** ⇒ 必须一起读。
    """

    def __init__(
        self,
        api: Any,
        *,
        data_dir: Path,
        remind_minutes: int = DEFAULT_APPROVAL_REMIND_MINUTES,
        expire_minutes: int = DEFAULT_APPROVAL_EXPIRE_MINUTES,
        interval_s: float = APPROVAL_REMIND_SCAN_INTERVAL_S,
        now_fn: Callable[[], float] = time.time,
        logger: logging.Logger | None = None,
        state_rotate_max_bytes: int = APPROVAL_ROTATE_MAX_BYTES,
        rotate_keep_days: int = ROTATE_KEEP_DAYS,
    ) -> None:
        self._api = api
        self._data_dir = Path(data_dir)
        self._remind_minutes = max(int(remind_minutes), 0)
        self._expire_minutes = max(int(expire_minutes), 0)
        self._interval_s = float(interval_s)
        self._now = now_fn
        # T17a：审批账的轮转参数（**提醒线程写的也是同一个账** ⇒ 也要轮转）。
        self._state_rotate_max_bytes = int(state_rotate_max_bytes)
        self._rotate_keep_days = int(rotate_keep_days)
        self._log = logger if logger is not None else LOGGER
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    # ── 对外属性 ──
    @property
    def state_path(self) -> Path:
        """审批状态账的位置（`data_dir/feishu-approvals.jsonl`）。"""
        return self._data_dir / APPROVAL_STATE_FILENAME

    @property
    def enabled(self) -> bool:
        """阈值 `0` ⇒ **关闭**（不提醒）。"""
        return self._remind_minutes > 0

    # ── 启动 / 停止 ──
    def start(self) -> bool:
        """起后台线程（daemon ⇒ 随网关进程一起退出）。

        * `remind_minutes == 0` ⇒ **不启动**（关闭提醒）⇒ 返回 `False`；
        * 已在跑 ⇒ 不重复起 ⇒ 返回 `False`。
        """
        if not self.enabled:
            return False
        if self._thread is not None and self._thread.is_alive():
            return False
        self._stop_event.clear()
        thread = threading.Thread(
            target=self._loop, name="feishu-approval-reminder", daemon=True
        )
        self._thread = thread
        thread.start()
        return True

    def stop(self, timeout: float = 1.0) -> None:
        """让线程停下（测试用；网关正常退出时进程自己带走它）。"""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None

    def _loop(self) -> None:
        """线程主体：每 `interval_s` 扫一次，**异常不许拖垮网关**。"""
        while not self._stop_event.is_set():
            try:
                self.scan_once()
            except Exception as exc:  # noqa: BLE001 - 线程崩了不许拖垮网关
                self._log.warning("审批提醒扫描出错（已忽略）：%s", exc)
            self._stop_event.wait(self._interval_s)

    # ── 扫描（纯逻辑，可单测）──
    def scan_once(self) -> list[dict[str, Any]]:
        """扫一遍 ⇒ 返回**这次提醒了哪些卡**（列表，便于测试断言）。

        * 只看 `pending` 且**没拍板**、**没提醒过**的卡；
        * 超过 `remind_minutes` ⇒ 提醒一次；
        * 超过 `expire_minutes` ⇒ 记 `expired`（**不再提醒**）；
        * 提醒卡**发不出去** ⇒ **不记** `reminded_at`（下轮再试）
          —— 已送达的**最多一次**。
        """
        if not self.enabled:
            return []

        now = float(self._now())
        reminded: list[dict[str, Any]] = []
        for entry in self._pending_entries():
            created = entry.get("created_epoch")
            if not isinstance(created, (int, float)) or isinstance(created, bool):
                continue
            age_minutes = (now - float(created)) / 60.0

            if self._expire_minutes and age_minutes > self._expire_minutes:
                self._mark_expired(entry)
                continue
            if age_minutes < self._remind_minutes:
                continue

            waited = int(age_minutes)
            card = cards.build_approval_reminder_card(
                card_id=int(entry.get("card_id") or 1),
                item_id=str(entry.get("item_id") or ""),
                run_id=str(entry.get("run_id") or ""),
                title=str(entry.get("title") or ""),
                waited_minutes=waited,
            )
            chat_id = str(entry.get("chat_id") or "")
            if not chat_id:
                continue
            try:
                self._api.send_card(chat_id, card)
            except Exception as exc:  # noqa: BLE001 - 发不出去下轮再试
                self._log.warning("审批提醒发不出去（不记已提醒）：%s", exc)
                continue
            self._rotate_state()
            _append_jsonl(
                self.state_path,
                {
                    "kind": APPROVAL_KIND_REMINDER,
                    "card_id": int(entry.get("card_id") or 1),
                    "item_id": str(entry.get("item_id") or ""),
                    "reminded_at": _epoch_to_iso(now),
                },
            )
            reminded.append(dict(entry))
            self._log.info(
                "审批提醒已发：card_id=%s item=%s（等了 %s 分钟）",
                entry.get("card_id"),
                entry.get("item_id"),
                waited,
            )
        return reminded

    # ── 内部：读状态账 ──
    @staticmethod
    def _record_key(record: Mapping[str, Any]) -> tuple[int, str] | None:
        """一条审批账记录的归并键；坏 card_id 返回 None（跳过，不炸整轮）。"""
        try:
            card_id = int(record.get("card_id") or 0)
        except (TypeError, ValueError):
            return None
        return card_id, str(record.get("item_id") or "")

    def _pending_entries(self) -> list[dict[str, Any]]:
        """从审批状态账里挑出「还在等、还没提醒过」的卡。

        * 状态按 `(card_id, item_id)` 归并 —— **后写的记录覆盖先写的**
          （拍板 / 提醒 / 过期都算后写）；
        * `decided` / `expired` / 已提醒 ⇒ **不返回**。

        **T17c**：读的是**当前文件 + 窗口内的 `.bak`**（见 `_read_state_records`）。
        """
        records = self._read_state_records()
        latest: dict[tuple[int, str], dict[str, Any]] = {}
        order: list[tuple[int, str]] = []
        skipped = 0
        for record in records:
            kind = str(record.get("kind") or "")
            if kind != APPROVAL_KIND_PENDING:
                continue
            key = self._record_key(record)
            if key is None:
                skipped += 1
                continue
            if key not in latest:
                order.append(key)
            latest[key] = record

        # 后写的终态记录（decided / expired / reminder）把 pending 顶掉。
        decided: set[tuple[int, str]] = set()
        reminded: set[tuple[int, str]] = set()
        for record in records:
            kind = str(record.get("kind") or "")
            key = self._record_key(record)
            if key is None:
                skipped += 1
                continue
            if kind == APPROVAL_KIND_DECIDED:
                decided.add(key)
            elif kind == APPROVAL_KIND_EXPIRED:
                decided.add(key)
            elif kind == APPROVAL_KIND_REMINDER:
                reminded.add(key)
        if skipped:
            self._log.warning("审批状态账跳过 %s 条坏记录（继续扫描）", skipped)

        result: list[dict[str, Any]] = []
        for key in order:
            if key in decided or key in reminded:
                continue
            result.append(latest[key])
        return result

    def _read_state_records(self) -> list[dict[str, Any]]:
        """读审批状态账（**当前文件 + 窗口内的 `.bak`**）⇒ 全部记录。

        **T17c：为什么必须跨备份**：轮转把旧记录挪进 `.bak` ⇒ 只读当前文件
        就**忘掉**「这张卡还 pending」⇒ 提醒会漏 ⇒ 必须一起读。

        * 审批账的记录**没有 `key` 字段** ⇒ `key_fn` 返回 `None`
          ⇒ **每条记录各自独立**（**一条都不许被合并掉**）；
        * 账本在、但**一个都读不出来** ⇒ 记警告 + 当作空账
          （**提醒线程不许因为账读不出来而崩**）。
        """
        try:
            return rotation.read_jsonl_with_backups(
                self.state_path,
                keep_days=self._rotate_keep_days,
                now=float(self._now()),
                key_fn=_no_merge_key,
            )
        except rotation.FactLogUnavailable as exc:
            self._log.warning("审批状态账读不出来（当作空账）：%s", exc)
            return []

    def _rotate_state(self) -> None:
        """审批状态账**轮转**（T17a）—— 提醒线程写的部分也归它管。

        **失败不崩**：轮转内部已兜住异常 ⇒ 这里只调不处理。
        """
        rotation.rotate_if_needed(
            self.state_path,
            max_bytes=self._state_rotate_max_bytes,
            keep_days=self._rotate_keep_days,
            now=float(self._now()),
        )

    def _mark_expired(self, entry: Mapping[str, Any]) -> None:
        """把这张卡记成 `expired`（**不再提醒**）。"""
        self._rotate_state()
        _append_jsonl(
            self.state_path,
            {
                "kind": APPROVAL_KIND_EXPIRED,
                "card_id": int(entry.get("card_id") or 1),
                "item_id": str(entry.get("item_id") or ""),
                "expired_at": _epoch_to_iso(float(self._now())),
            },
        )
        self._log.info(
            "审批卡过期（不再提醒）：card_id=%s item=%s",
            entry.get("card_id"),
            entry.get("item_id"),
        )
