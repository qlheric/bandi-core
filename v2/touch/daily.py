"""每日日报的**聚合口径** —— 纯函数，零网络 / 零文件 IO / 零凭据。

做的是「一堆 M1 的 run 快照 → 一张日报卡」：

```
GET /runs/{id} 的返回（若干条）  +  取不到的那些（调用方告知）
        │  aggregate(runs, date="2026-11-05", unresolved=2)
        ▼
    DailyStats（总数 / 成功 / 失败 / 被否 / 进行中 / token）
        │  render_card(stats)
        ▼
    飞书卡片（复用 cards.build_daily_card）
```

**红线（不造数）**

1. `aggregate` **不读网、不读盘、不打时间** —— 只把**给它的**快照算成数；
2. **取不到就写进 notes** —— 字段缺失的 run **跳过并记进 notes**，
   绝不拿 0 冒充「昨天没干活」；
3. **金额恒为 `None`** —— 本仓**没有价格源**（治理侧 `cost_micro_usd` 也是 `null`）
   ⇒ 卡片里**不出现任何金额字段**（与 `cards.build_daily_card` 的口径一致）；
4. `pending` 只报数、不猜结果 —— 进行中的 run 不许算成成功或失败。

**口径（TASK-031 §2，写死在代码里，免得"数不对"）**

| 指标 | 口径 |
|---|---|
| `total` | 当天**派出去**的 run 条数（事实日志的行数）—— **含取不到的那些** |
| `succeeded` | `status == "succeeded"` |
| `failed` | `status == "failed"` 且 `termination.reason != "approval_denied"` |
| `denied` | `termination.reason == "approval_denied"`（老板点的取消 ⇒ 单独一类） |
| `pending` | 非终态（`created` / `running` / `waiting_approval` / `paused` / `degraded` / `outcome_unknown`） |
| `pending_approvals` | `status == "waiting_approval"`（**今天要老板动手的**） |
| `other` | 终态但不属于上面任何一类（如 `cancelled` 且不是被否） |
| `tokens` | 每条 run 的 `budget.used_tokens` 求和（**token 数，不是钱**） |
| `cost_micro_usd` | **恒为 `None`**（无价格源） |

**为什么「总数」要含取不到的**（真机教训，2026-11-06）：
M1 重启后老 run 会查不到（404）。若「总派单」只数**取到的**那些，
老板会看到「总派单 3」而事实日志明明记了 6 件 ⇒ **数字骗人**。
所以 `total` = 派出去的总件数（`unresolved` 也算在里面），
取不到的那些**不塞进任何分项**（说明见 `humanize_notes`）。

**为什么 `pending` 与 `pending_approvals` 要分开**：`pending` 是「还没结案的」，
里面混着**正在跑**的（老板不用动手）；`pending_approvals` 才是**要老板拍板**的
—— 卡片上「待你拍板」那一行只认后者（老板视角不许拿正在跑的活来烦他）。

**恒等式（可测）**：

```
total == succeeded + failed + denied + pending + other + skipped + unresolved
```

哪一条对不上 ⇒ 说明口径改了（改口径要改这张等式 + 改测试）。

---

**备注区红线（TASK-033 · 老板 2026-11-06 18:55 截图事故）**

第一版把调用方追加的取不到明细（`M1ClientError: GET http://… ⇒ HTTP 404: {"error":…}`）
**原样塞进卡片备注** ⇒ 老板看到的不是汇报，是日志。**本卡只允许出现人话**：

* **上卡**：按原因归类后的**计数与性质**（如「有 3 条历史记录已不在账本里（M1 重启过）」）；
* **不上卡**：URL、异常类名、JSON、run_id 长串、Traceback —— 一律只进日志文件；
* 归类与拆分在 `humanize_notes`（**纯函数**）；明细进 `stats_payload` 的 `details` 字段
  ⇒ 由调用方写进 `var/daily-report.log`。

---

**TASK-041：取数层（`load_runs`）—— 日报的第一个数据源抽象**

根因（2026-11-07）：日报只靠 **chain 日志 + 逐 run GET** 取数 ⇒
① M1 重启后老 run 404 ⇒「3 条 run 在 M1 里查不到」；
② 逐条 GET 又慢又容易整片失联。

于是加了**两档数据源**：

| source | 含义 | 怎么拿数据 |
|---|---|---|
| `m1_list` | **优先**：M1 账本的**列表**接口（一次调用拿全部） | `GET /runs?since=…&limit=…` |
| `chain_log` | **兜底**：chain 事实日志 + 逐 run GET（旧口径） | `read_run_ids` → `get_run` |

**核心语义（钉死）**：

* **接口不可用（404 / 形状不符）⇒ `list_runs` 返回 `None`**，**不是空列表** ——
  空列表会被误读成「昨天没干活」，而事实是「压根没查成」；
* `load_runs` 拿不到列表（`None`）⇒ **自动退回 chain 日志**，并在卡片备注里
  **加一行口径说明**（`（本日数据取自任务日志，M1 账本不可用）`）⇒ 老板知道数是从哪来的；
* **M1 连不上 ⇒ 抛 `M1Unreachable`**（沿用 T12a 红线：**绝不发一张"全是 0"的假日报**）。

**本模块的纯度**：`aggregate` / `render_card` / `humanize_notes` / `stats_payload`
仍是**纯函数**（零网络、零文件 IO、零时钟）。
只有 `load_runs` 这一层是**取数**（它得发 HTTP、得读 chain 日志）——
它的入参（`m1_client` / `fact_log` / `tz`）**全部由调用方注入** ⇒ 可单测。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, time as _time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from v2.touch import cards

# ── 状态常量（对齐 M1 契约 `run_semantics.schema.json` 的 `status` 闭集）──

#: 终态「成功」。
STATUS_SUCCEEDED = "succeeded"

#: 终态「失败」（执行失败）。
STATUS_FAILED = "failed"

#: 「被否」的终止原因（老板点的取消 ⇒ **单独一类，不算执行失败**）。
REASON_APPROVAL_DENIED = "approval_denied"

#: 需要老板动手拍板的状态。
STATUS_WAITING_APPROVAL = "waiting_approval"

#: **非终态**集合（还没结案 ⇒ 只报数，不猜结果）。
#:
#: `created`（刚建还没跑）、`outcome_unknown`（副作用可能已发生，契约说它还能
#: 回到 `running`）都归这里 —— 它们**没有**结论，不许算成成功或失败。
PENDING_STATUSES: frozenset[str] = frozenset(
    {
        "created",
        "running",
        STATUS_WAITING_APPROVAL,
        "paused",
        "degraded",
        "outcome_unknown",
    }
)

# ═══════════════════════ 备注区口径（TASK-033）═══════════════════════

#: 备注区**最多几行**（老板一眼看完 ⇒ 多了是噪声）。
NOTES_MAX_LINES = 3

#: 备注区**每行最多几个字**。
NOTES_LINE_MAX = 80

#: 命中任一标记 ⇒ 这条 note 是**技术细节**（**不许上卡**，只进日志）。
#:
#: 判据是**形状**，不是「有没有错」—— 老板卡上不该出现任何这一类东西。
#: `取不到` 是**明细句**的信号（`run_xxx 取不到：<异常原文>` ⇒ 原文必带技术形状）。
_TECH_MARKERS: tuple[str, ...] = (
    "http://",
    "https://",
    "M1ClientError",
    '{"',
    "Traceback",
    "run_",
    "Error",
    "Exception",
    "127.0.0.1",
    "⇒",
    "取不到",
)

#: 「查不到 / 不在账本」类（M1 重启过 ⇒ 老记录不在账本里）的判据。
_NOT_FOUND_MARKERS: tuple[str, ...] = ("404", "not found", "已不在账本", "查不到")

#: 「连不上」类（M1 暂时不可达）的判据。
_UNREACHABLE_MARKERS: tuple[str, ...] = (
    "连不上",
    "连不到",
    "连接",
    "connection",
    "refused",
    "timeout",
    "timed out",
    "不可达",
    "502",
    "503",
    "504",
)

#: 归类原因码。
REASON_NOT_FOUND = "not_found"
REASON_UNREACHABLE = "unreachable"
REASON_OTHER = "other"

# ═══════════════════════ 取数层常量（TASK-041）════════════════════════

#: 数据源：**M1 账本列表**（优先）。
SOURCE_M1_LIST = "m1_list"

#: 数据源：**chain 事实日志 + 逐 run GET**（兜底）。
SOURCE_CHAIN_LOG = "chain_log"

#: 模式：`auto` = 先 M1 后兜底（缺省）。
SOURCE_AUTO = "auto"

#: 模式：**只用 M1 列表接口**（接口不存在时**仍退回** chain 日志）。
SOURCE_M1_LIST_MODE = "m1"

#: 模式：**只用 chain 任务日志**（旧口径；压根不调列表接口）。
SOURCE_CHAIN_MODE = "chain"

#: 合法的 `--source` 取值（**对外**的「模式」：用户说他想要哪种口径）。
#:
#: **注意与「数据源」的区别**（TASK-041）：
#: * **模式**（mode）= `auto` / `m1` / `chain` —— 用户**要求的**口径；
#: * **数据源**（source）= `m1_list` / `chain_log` —— 数**实际**从哪来。
#:
#: `m1` 模式在列表接口**不存在**时**仍会退回** chain 日志（判据 3）⇒
#: 那时数据源就是 `chain_log`。
SOURCES: tuple[str, ...] = (SOURCE_AUTO, SOURCE_M1_LIST_MODE, SOURCE_CHAIN_MODE)

#: 走 M1 列表接口时，**一次要多少条**（一天几百件量级）。
M1_LIST_LIMIT = 500

#: 兜底到 chain 日志时，卡片备注里追加的**口径说明行**（让人知道数是从哪来的）。
#:
#: **纯人话**（不含 URL / 异常类名 / run_id ⇒ 过得去 `humanize_notes` 的闸）。
CHAIN_LOG_SOURCE_NOTE = "（本日数据取自任务日志，M1 账本不可用）"

#: 默认时区（日报口径全程 Asia/Shanghai）。
DEFAULT_TZ_NAME = "Asia/Shanghai"

#: epoch 秒 / 毫秒的分界（**小于它 ⇒ 当秒看**）。
#:
#: 11 位以内 ⇒ 秒级（2026 年 ≈ 1.8e9）；13 位 ⇒ 毫秒级（≈ 1.8e12）。
_EPOCH_MS_THRESHOLD = 10**11


class M1Unreachable(RuntimeError):
    """M1 **连不上**（⇒ 整张日报不发 —— 绝不发一张"全是 0"的假日报）。

    **TASK-041**：M1 列表接口连不上时也抛这个（而不是"当成空列表"）。
    """


class M1ListError(RuntimeError):
    """M1 **列表接口出错**（5xx 之类）—— 且调用方**选择了不兜底**。

    **与 `M1Unreachable` 的分工**：

    * `M1Unreachable` = **连不上** ⇒ 任何模式都**整卡不发**（T12a 红线）；
    * `M1ListError` = **连得上但接口报错** ⇒ 只有 `m1` 模式会抛
      （`auto` 模式会退回 chain 日志继续）。

    **为什么 `m1` 模式不兜底**：接口**不存在**（⇒ 换条路走，只是慢）
    与 M1 **出了事**（⇒ 数据可能残缺）是两回事 —— 后者兜底会拿一份
    **可能缺件**的数去当日报 ⇒ 宁可这一轮**不发**（退出码非 0 + 明确原因）。
    """


@dataclass(frozen=True)
class DailyStats:
    """一天的统计结果（**冻结** ⇒ 不可变，改了就 `replace`）。

    * `date` —— 统计的那一天（`YYYY-MM-DD`）；
    * `total` —— 当天派出去的 run 条数（**含取不到的**）；
    * `succeeded` / `failed` / `denied` —— 三类终态；
    * `pending` —— 非终态计数（**只报数，不猜结果**）；
    * `tokens` —— token 总量；
    * `cost_micro_usd` —— **恒为 `None`**（无价格源）；
    * `notes` —— 参考行（跳过说明等；**技术明细不许进这里上卡**）；
    * `pending_approvals` —— **要老板拍板**的条数（卡片上那一行只看它）；
    * `other` —— 终态但不属于上面任何一类的条数；
    * `skipped` —— 字段非法/缺字段而被跳过的条数；
    * `unresolved` —— **取不到 M1** 的条数（算进 `total`，不进任何分项）；
    * `details` —— **技术明细**（run_id / 错误原文）⇒ **只进日志，不上卡**；
    * `source` —— **数据源**（TASK-041：`m1_list` / `chain_log`）⇒ 日志里可见。
    """

    date: str
    total: int
    succeeded: int
    failed: int
    denied: int
    pending: int
    tokens: int
    cost_micro_usd: int | None
    notes: tuple[str, ...]
    pending_approvals: int = 0
    other: int = 0
    skipped: int = 0
    unresolved: int = 0
    details: tuple[str, ...] = ()
    source: str = SOURCE_M1_LIST


def _used_tokens(run: Mapping[str, Any]) -> int:
    """这条 run 用了多少 token（**取不到就是 0**，不报错、不猜）。

    **字段名是 M1 契约里的 `budget.used_tokens`**（`vendor/m1-contract/run_semantics.schema.json`）。
    缺 `budget` / 缺 `used_tokens` / 不是整数 / 是负数 ⇒ 一律当 0。
    """
    block = run.get("budget")
    if not isinstance(block, Mapping):
        return 0
    value = block.get("used_tokens")
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value > 0 else 0


def _termination_reason(run: Mapping[str, Any]) -> str:
    """取 `termination.reason`（取不到 ⇒ 空串）。"""
    termination = run.get("termination")
    if not isinstance(termination, Mapping):
        return ""
    reason = termination.get("reason")
    return reason.strip() if isinstance(reason, str) else ""


def aggregate(
    runs: Sequence[Mapping[str, Any]],
    *,
    date: str,
    unresolved: int = 0,
    unresolved_details: Sequence[str] = (),
    source: str = SOURCE_M1_LIST,
) -> DailyStats:
    """把若干条 M1 run 快照算成一天的统计（**纯函数**）。

    **不读网、不读盘、不看时钟** —— 时间窗口是**调用方**的事
    （本模块只管"给定的这些 run 属于哪一天"）。

    **坏条目不崩**：不是 JSON 对象的、缺 `status` 的 ⇒ **跳过并记进 notes**
    （`"3 条 run 缺 status，已跳过"`）—— 绝不拿它们凑数，也绝不静默吞掉。

    :param runs: M1 `GET /runs/{id}`（或 `GET /runs` 列表）的返回（若干条）。
    :param date: 统计的那一天（`YYYY-MM-DD`）—— 原样写进结果。
    :param unresolved: **取不到 M1** 的条数（调用方知道事实日志里派了几件、
        但只有这些取到了）⇒ 它们**算进 `total`**，**不进任何分项**。
    :param unresolved_details: 取不到的那些的**错误原文**（如
        `"run_xxx 取不到：M1ClientError: GET http://… ⇒ HTTP 404: …"`）⇒
        **原样存进 `details`**（⇒ 只进日志，**绝不上卡**）。
    :param source: **数据源**（TASK-041：`m1_list` / `chain_log`）⇒ 只落日志 + 决定备注行。
    """
    total = 0
    succeeded = 0
    failed = 0
    denied = 0
    pending = 0
    pending_approvals = 0
    other = 0
    tokens = 0
    bad_shape = 0
    missing_status = 0
    missing = max(int(unresolved), 0)

    for run in runs or ():
        total += 1
        if not isinstance(run, Mapping):
            bad_shape += 1
            continue
        status = run.get("status")
        if not isinstance(status, str) or not status.strip():
            missing_status += 1
            continue
        status = status.strip()

        # 「被否」**先判** —— 被否的 run 终态可能是 `failed` 也可能是 `cancelled`，
        # 但它**不是执行失败**（口径表：`failed` 要求 reason != approval_denied）。
        reason = _termination_reason(run)
        if reason == REASON_APPROVAL_DENIED:
            denied += 1
        elif status == STATUS_SUCCEEDED:
            succeeded += 1
        elif status == STATUS_FAILED:
            failed += 1
        elif status in PENDING_STATUSES:
            pending += 1
            if status == STATUS_WAITING_APPROVAL:
                pending_approvals += 1
        else:
            # 终态但不属于上面任何一类（如 `cancelled` 且不是被否）⇒ 单独记。
            other += 1

        tokens += _used_tokens(run)

    skipped = bad_shape + missing_status
    notes: list[str] = []
    if bad_shape:
        notes.append(f"{bad_shape} 条 run 不是 JSON 对象，已跳过")
    if missing_status:
        notes.append(f"{missing_status} 条 run 缺 status，已跳过")
    if other:
        notes.append(f"{other} 条 run 处于其它状态（未归类）")
    if missing:
        notes.append(f"{missing} 条 run 在 M1 里查不到，未计入分类")

    return DailyStats(
        date=str(date),
        total=total + missing,
        succeeded=succeeded,
        failed=failed,
        denied=denied,
        pending=pending,
        tokens=tokens,
        # **无价格源 ⇒ 恒为 None**（卡片因此不显示金额）。
        cost_micro_usd=None,
        notes=tuple(notes),
        pending_approvals=pending_approvals,
        other=other,
        skipped=skipped,
        unresolved=missing,
        # **技术明细只进日志**（卡片由 `humanize_notes` 把它们挡在外面）。
        details=tuple(str(item) for item in (unresolved_details or ())),
        source=str(source),
    )


# ═══════════════════════ 备注区：人话化（TASK-033）═══════════════════════


def is_technical_note(note: str) -> bool:
    """这条 note 是不是**技术细节**（⇒ **不许上卡**，只进日志）。

    判据是**形状**（URL / 异常类名 / JSON / run_id 长串 / Traceback），
    不是「有没有错」—— 老板卡上不该出现任何这一类东西。
    """
    text = str(note or "")
    return any(marker in text for marker in _TECH_MARKERS)


def classify_unresolved_detail(detail: str) -> str:
    """把一条**取不到**的明细归类：`not_found` / `unreachable` / `other`。

    * **not_found** —— 404（老记录不在账本里，通常是 M1 重启过）；
    * **unreachable** —— 连不上 / 超时 / 5xx（M1 暂时不可用）；
    * **other** —— 其它原因（**只报数与性质**，不报原文）。
    """
    text = str(detail or "").lower()
    if any(marker.lower() in text for marker in _NOT_FOUND_MARKERS):
        return REASON_NOT_FOUND
    if any(marker.lower() in text for marker in _UNREACHABLE_MARKERS):
        return REASON_UNREACHABLE
    return REASON_OTHER


def _clip(text: str, limit: int = NOTES_LINE_MAX) -> str:
    """截到 ≤ `limit` 字（超了用 `…` 收尾）。"""
    text = str(text or "")
    if len(text) <= limit:
        return text
    if limit <= 1:
        return "…"
    return text[: limit - 1] + "…"


def humanize_notes(
    notes: Sequence[str],
    *,
    extra_details: Sequence[str] = (),
    unresolved: int = 0,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """把备注区**人话化** ⇒ 返回 `(人话句, 技术明细)`。

    **这是「不许上技术细节」的唯一闸门**（TASK-033）：

    1. 带技术形状的 note（URL / 异常类名 / JSON / run_id / Traceback）
       ⇒ **从卡上剔除**，原文进「技术明细」（⇒ 调用方写日志）；
    2. 技术明细**按原因归类**（404 / 连不上 / 其它）⇒ 卡片上只报**数与性质**；
    3. 剩下的人话 note 保留；
    4. **最多 `NOTES_MAX_LINES` 行、每行 ≤ `NOTES_LINE_MAX` 字**。

    **计数不许少报**：明细可能被调用方截断（只留前几条）⇒ 差出来的条数
    也得报（只有一类出现过 ⇒ 归同类；多类混杂 ⇒ 归「其它」）。

    归类后的人话句（示例）：

    * 404 ⇒ `有 3 条历史记录已不在账本里（M1 重启过），未计入分类`
    * 连不上 ⇒ `M1 暂时连不上，有 2 条没查到（不计入分类）`
    * 其它 ⇒ `有 1 条记录没查到（未计入分类）`
    """
    raw_notes = [str(note) for note in (notes or ())]
    details: list[str] = []
    for item in list(extra_details or ()):
        text = str(item)
        if text not in details:
            details.append(text)
    technical_notes = [note for note in raw_notes if is_technical_note(note)]
    for note in technical_notes:
        if note not in details:
            details.append(note)

    buckets: dict[str, int] = {
        REASON_NOT_FOUND: 0,
        REASON_UNREACHABLE: 0,
        REASON_OTHER: 0,
    }
    for detail in details:
        key = classify_unresolved_detail(detail)
        buckets[key] = buckets.get(key, 0) + 1

    # **计数不许少报**：明细数 < unresolved ⇒ 差出来的条数也得报。
    # 归哪一类：只有一类出现过 ⇒ 大概率同类（同一次 M1 重启 / 断连）；
    # 多类混杂 ⇒ 归「其它」（**宁可笼统，也不许瞎归**）。
    total_unresolved = max(int(unresolved), 0)
    remainder = total_unresolved - sum(buckets.values())
    if remainder > 0:
        non_zero = [key for key, count in buckets.items() if count]
        if len(non_zero) == 1:
            buckets[non_zero[0]] += remainder
        else:
            buckets[REASON_OTHER] += remainder

    human = [note for note in raw_notes if not is_technical_note(note)]
    # 「查不到 / 未计入分类」这类**兜底句** ⇒ 被更具体的分类句替代（不重复报）。
    generic = [
        note
        for note in human
        if ("查不到" in note or "没查到" in note or "未计入分类" in note)
    ]
    human = [note for note in human if note not in generic]

    sentences: list[str] = []
    if buckets.get(REASON_NOT_FOUND):
        sentences.append(
            f"有 {buckets[REASON_NOT_FOUND]} 条历史记录已不在账本里（M1 重启过），未计入分类"
        )
    if buckets.get(REASON_UNREACHABLE):
        sentences.append(
            f"M1 暂时连不上，有 {buckets[REASON_UNREACHABLE]} 条没查到（不计入分类）"
        )
    if buckets.get(REASON_OTHER):
        sentences.append(f"有 {buckets[REASON_OTHER]} 条记录没查到（未计入分类）")

    sentences.extend(human)
    clipped = tuple(_clip(line) for line in sentences[:NOTES_MAX_LINES])
    return clipped, tuple(details)


def render_card(stats: DailyStats) -> dict[str, Any]:
    """把 `DailyStats` 映射成**飞书日报卡**（复用 `cards.build_daily_card`）。

    **备注区在这里过人话闸门**（`humanize_notes`）⇒ 技术细节**绝不上卡**。
    `cost_micro_usd` 直接透传（永远是 `None`）⇒ 卡片里**不出现金额字段**。

    **TASK-041**：兜底到 chain 日志（`source == "chain_log"`）⇒ **加一行口径说明**
    （`（本日数据取自任务日志，M1 账本不可用）`）⇒ 老板知道这份数是从哪来的。
    该行**放最前**（备注区最多 3 行 ⇒ 放最后会被挤掉）。
    """
    notes, _details = humanize_notes(
        stats.notes,
        extra_details=stats.details,
        unresolved=stats.unresolved,
    )
    if str(stats.source) == SOURCE_CHAIN_LOG:
        # 口径说明**放最前**（备注区最多 3 行 ⇒ 放最后会被挤掉）。
        notes = (CHAIN_LOG_SOURCE_NOTE,) + tuple(notes)
    return cards.build_daily_card(
        date=stats.date,
        runs_total=stats.total,
        succeeded=stats.succeeded,
        failed=stats.failed,
        denied=stats.denied,
        cost_micro_usd=stats.cost_micro_usd,
        pending_approvals=stats.pending_approvals,
        notes=notes,
        tokens=stats.tokens,
    )


def stats_payload(
    stats: DailyStats, *, ts: str = "", sent: bool = False
) -> dict[str, Any]:
    """日报的**日志行**（一行 JSON，能被机器读）。

    字段固定（TASK-031 §3.2）：`ts` / `date` / `sent` / `total` / `succeeded` /
    `failed` / `denied` / `pending` / `tokens`。

    **额外带 `details`（TASK-033）** —— 取不到的 run 的**完整明细**
    （run_id / 错误原文）⇒ **只在这里，日志文件里**，**绝不上卡**。

    **额外带 `source`（TASK-041）** —— 数据源（`m1_list` / `chain_log`）
    ⇒ 事后一眼看出「这份数是从哪来的」。

    `ts` 由调用方给（**本模块不看时钟** —— 纯函数不许自己取时间）。
    """
    _notes, details = humanize_notes(
        stats.notes,
        extra_details=stats.details,
        unresolved=stats.unresolved,
    )
    merged: list[str] = []
    for item in list(stats.details) + list(details):
        if item not in merged:
            merged.append(item)
    return {
        "ts": str(ts),
        "date": stats.date,
        "sent": bool(sent),
        "total": stats.total,
        "succeeded": stats.succeeded,
        "failed": stats.failed,
        "denied": stats.denied,
        "pending": stats.pending,
        "tokens": stats.tokens,
        "source": str(stats.source),
        "details": merged,
    }


# ═══════════════════════ 取数层（TASK-041）══════════════════════════════
#
# 下面这些函数**会读网 / 读盘**（它们是取数层，不是聚合层）。
# 入参全部由调用方注入 ⇒ 依然可单测（假 client + 临时目录）。


def _resolve_tz(tz: Any = None) -> Any:
    """拿时区对象（没给 ⇒ 用 `Asia/Shanghai`；本机没有 IANA 库就 fail closed）。"""
    if tz is not None:
        return tz
    from v2.domain.tz import zone

    return zone(DEFAULT_TZ_NAME)


def _parse_date(date: str) -> datetime:
    """`YYYY-MM-DD` ⇒ 当天 00:00 的 **naive** datetime（解析不了 ⇒ `ValueError`）。"""
    text = str(date or "").strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"日期格式不对（要 YYYY-MM-DD）：{date!r}") from exc


def _local_midnight_epoch_ms(date: str, tz: Any) -> int:
    """某天**本地 00:00** ⇒ epoch **毫秒**（M1 列表接口的 `since` 参数）。"""
    naive = _parse_date(date)
    local = datetime.combine(naive.date(), _time.min, tzinfo=tz)
    return int(local.timestamp() * 1000)


def _epoch_ms_of(value: Any) -> int | None:
    """把一个时间戳值（数字）换成 epoch **毫秒**（秒级自动 ×1000）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = int(value)
    if number <= 0:
        return None
    if abs(number) < _EPOCH_MS_THRESHOLD:
        return number * 1000
    return number


def _iso_to_epoch_ms(text: str, tz: Any) -> int | None:
    """ISO 时间串 ⇒ epoch 毫秒（naive ⇒ 当**本地**时间解释；解析不了 ⇒ `None`）。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return int(parsed.timestamp() * 1000)


def _run_epoch_ms(run: Mapping[str, Any], tz: Any) -> int | None:
    """这条 run 是**什么时候**创建的（epoch 毫秒；取不到 ⇒ `None`）。

    **字段名的现实**（TASK-041）：M1 契约里没有统一的时间字段，
    实测 M1 快照带的是 `ts` / `ts_ms`。本函数按以下顺序找（**先到先得**）：

    1. `created_at` —— ISO 时间串；
    2. `created_ts` —— 数字（秒或毫秒都行）；
    3. `ts_ms` —— 数字；
    4. `ts` —— ISO 时间串。

    **找不到 ⇒ `None`**（不许猜一个时间出来 —— 猜了就会落错窗口）。
    """
    if not isinstance(run, Mapping):
        return None
    for key in ("created_at", "created_ts", "ts_ms", "ts"):
        if key not in run:
            continue
        value = run.get(key)
        if isinstance(value, str):
            stamp = _iso_to_epoch_ms(value, tz)
        else:
            stamp = _epoch_ms_of(value)
        if stamp is not None:
            return stamp
    return None


def date_of_run(run: Mapping[str, Any], tz: Any) -> str | None:
    """这条 run 落在**哪一天**（本地日期串；时间取不到 ⇒ `None`）。"""
    stamp = _run_epoch_ms(run, tz)
    if stamp is None:
        return None
    return datetime.fromtimestamp(stamp / 1000, tz).date().isoformat()


def date_of_ts(ts: str, tz: Any) -> str | None:
    """chain 日志的 `ts`（ISO 串）⇒ **本地日期串**（解析不了 ⇒ `None`）。

    事实日志里的 `ts` 是 `datetime.now().isoformat()`（**naive 本地时间**）⇒
    这里把它当作 `tz` 的本地时间解释 ⇒ 再取日期。
    """
    stamp = _iso_to_epoch_ms(ts, tz)
    if stamp is None:
        return None
    return datetime.fromtimestamp(stamp / 1000, tz).date().isoformat()


def filter_runs_by_date(
    runs: Sequence[Mapping[str, Any]], *, date: str, tz: Any
) -> list[dict[str, Any]]:
    """把 M1 列表里的 run **落到某个日期窗口**。

    * **有时间戳** ⇒ 按它落窗口（不在窗口内的**丢掉**）；
    * **没有时间戳** ⇒ **保留**（服务端已经按 `since` 过滤过一次 ⇒
      客户端这边**不许**因为缺字段就把 run 扔了 —— 扔了就是少算）。

    :param runs: M1 列表接口返回的 run 快照。
    :param date: 目标日期（`YYYY-MM-DD`）。
    :param tz: 时区对象。
    """
    out: list[dict[str, Any]] = []
    for run in runs or ():
        if not isinstance(run, Mapping):
            continue
        day = date_of_run(run, tz)
        if day is not None and day != str(date):
            continue
        out.append(dict(run))
    return out


def chain_run_ids(fact_log: Path, *, date: str, tz: Any) -> list[str]:
    """从 chain 事实日志里取出**这一天**派出去的 `run_id`（**去重 + 保序**）。

    * 只取**带 `created` 字段**的行（那是 chain 记的「建 run」事实行）；
      `created` 的值**不筛** —— `created=false` 是 M1 的**幂等命中**
      （同键重跑），那条 run 照样是当天派出去的；
    * **坏行跳过**（一行脏数据不该让整张日报出不来）；
    * 事实日志不存在 ⇒ 空列表（**不是错误** ⇒「昨天没干活」是合法结论）。
    """
    path = Path(fact_log)
    try:
        raw = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError, OSError):
        return []

    run_ids: list[str] = []
    seen: set[str] = set()
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except (TypeError, ValueError):
            continue  # 坏行 —— 跳过，不崩
        if not isinstance(record, Mapping):
            continue
        if "created" not in record:
            continue  # 不是「建 run」事实行
        if date_of_ts(record.get("ts", ""), tz) != str(date):
            continue
        run_id = record.get("run_id")
        if not isinstance(run_id, str) or not run_id or run_id in seen:
            continue
        seen.add(run_id)
        run_ids.append(run_id)
    return run_ids


def fetch_runs_by_id(
    client: Any,
    run_ids: Sequence[str],
    *,
    on_error: Callable[[str, str], None] | None = None,
) -> list[dict[str, Any]]:
    """逐个 `GET /runs/{id}` ⇒ 快照列表（**chain 兜底口径**）。

    **连不上 M1 ⇒ 抛 `M1Unreachable`**（整卡不发）。
    **单个 run 出错（404 / 坏 JSON…）⇒ 跳过那条并回调 `on_error`**
    （一个 run 查不到，不该让一整天的日报出不来）。
    """
    snapshots: list[dict[str, Any]] = []
    for run_id in run_ids:
        try:
            snapshot = client.get_run(run_id)
        except Exception as exc:  # noqa: BLE001 - 逐个判「M1 挂了」还是「这条查不到」
            if _is_unreachable(exc):
                raise M1Unreachable(f"M1 连不上：{exc}") from exc
            if on_error is not None:
                on_error(run_id, f"{type(exc).__name__}: {exc}")
            continue
        if isinstance(snapshot, Mapping):
            snapshots.append(dict(snapshot))
        elif on_error is not None:
            on_error(run_id, "响应不是 JSON 对象")
    return snapshots


def _is_unreachable(exc: BaseException) -> bool:
    """这个异常是不是「M1 连不上」（⇒ 整卡不发）。

    判据：**没有 HTTP 状态码**就是连不上（`M1ClientError` 只在连不上/超时时
    不带 `status`；4xx/5xx 一定带 `status`）。
    """
    return getattr(exc, "status", None) is None


#: `_try_list_runs` 的三档状态（**语义不许混**）。
LIST_OK = "ok"
LIST_UNAVAILABLE = "unavailable"
LIST_ERROR = "error"


def _try_list_runs(
    client: Any, *, since_ms: int, limit: int
) -> tuple[str, list[dict[str, Any]]]:
    """试一次 M1 列表接口 ⇒ `(状态, runs)`。

    **状态**（三选一，**语义不许混**）：

    * `"ok"` ⇒ 列表拿到了（**可能是空列表** ⇒ 「这个窗口一条都没有」）；
    * `"unavailable"` ⇒ **接口不可用**（404 / 形状不符 / 客户端压根没这个方法）
      ⇒ 调用方**必须**退回 chain 日志（**不是「一条都没有」**）；
    * `"error"` ⇒ **M1 出事了**（5xx 之类）⇒ 调用方按自己的口径决定退不退。
    """
    list_runs = getattr(client, "list_runs", None)
    if not callable(list_runs):
        # 客户端没有这个方法（老客户端 / 假对象）⇒ 接口不可用。
        return LIST_UNAVAILABLE, []
    try:
        listed = list_runs(since_ms=since_ms, limit=limit)
    except Exception as exc:  # noqa: BLE001 - 分辨「M1 出事」还是「连不上」
        if _is_unreachable(exc):
            # **连不上** ⇒ 整张日报不发（沿用 T12a 红线），**不当成空列表**。
            raise M1Unreachable(f"M1 连不上：{exc}") from exc
        return LIST_ERROR, []
    if listed is None:
        # **接口不可用**（404 / 形状不符）—— 与「空列表」是两件事。
        return LIST_UNAVAILABLE, []
    if not isinstance(listed, list):
        return LIST_UNAVAILABLE, []
    runs = [dict(item) for item in listed if isinstance(item, Mapping)]
    return LIST_OK, runs


def load_runs(
    *,
    date: str,
    m1_client: Any,
    fact_log: Path,
    tz: Any = None,
    source: str = SOURCE_AUTO,
    on_error: Callable[[str, str], None] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """取「这一天」的 run 快照 ⇒ 返回 `(runs, source)`。

    **两档数据源（TASK-041）**：

    1. **优先 M1 账本列表**（`m1_client.list_runs(since=当天00:00毫秒, limit=500)`）
       ⇒ 一次调用拿全部 ⇒ 落在窗口内的 run 就是全部；
    2. **拿不到就退回 chain 日志**（`chain_run_ids` + 逐 run `get_run`）
       —— M1 侧列表接口**尚未落地** ⇒ 这条是当下的主路径。

    **`source` 的取值**：

    * `"m1_list"` —— 数据来自 M1 列表接口；
    * `"chain_log"` —— 数据来自 chain 日志（**卡片上会加一行口径说明**）。

    **模式（`source` 参数，缺省 `auto`）**：

    | 模式 | M1 列表不可用（404/形状不符） | M1 列表**出错**（5xx） |
    |---|---|---|
    | `auto` | **退回 chain 日志** | **退回 chain 日志** |
    | `m1` | **退回 chain 日志**（判据 3：当前 M1 侧接口还没落地） | **不退回** ⇒ 抛 `M1ListError` |
    | `chain` | 压根不调列表接口 | 压根不调列表接口 |

    **模式 ≠ 数据源**：模式是用户**要求的**口径；数据源是数**实际**从哪来
    （`m1_list` / `chain_log`）。`m1` 模式在接口不存在时**仍会退回** ⇒
    那时数据源就是 `chain_log`。

    **M1 连不上 ⇒ 抛 `M1Unreachable`**（任何模式）——
    **绝不发一张"全是 0"的假日报**（T12a 红线）。

    **为什么 `m1` 模式对"出错"不退回**：接口**不存在**（⇒ 换条路走，只是慢）
    与 M1 **出了事**（⇒ 数据可能不全）是两回事 —— 后者退回 chain 日志
    会拿一份**可能残缺**的数去当日报 ⇒ 宁可这一轮**不发**。

    :param date: 统计的那一天（`YYYY-MM-DD`）。
    :param m1_client: M1 客户端（**注入** ⇒ 可单测）。
    :param fact_log: chain 事实日志路径（**注入** ⇒ 可单测）。
    :param tz: 时区对象（不给 ⇒ `Asia/Shanghai`）。
    :param source: `auto` / `m1` / `chain`。
    :param on_error: 单条 run 取不到时的回调（`(run_id, 错误原文)`）。
    """
    mode = str(source or SOURCE_AUTO).strip().lower()
    if mode not in SOURCES:
        raise ValueError(f"source 只能是 {' / '.join(SOURCES)}，实际 {source!r}")
    zone = _resolve_tz(tz)

    if mode != SOURCE_CHAIN_MODE:
        since_ms = _local_midnight_epoch_ms(date, zone)
        state, runs = _try_list_runs(m1_client, since_ms=since_ms, limit=M1_LIST_LIMIT)
        if state == LIST_OK:
            return filter_runs_by_date(runs, date=date, tz=zone), SOURCE_M1_LIST
        if state == LIST_ERROR and mode == SOURCE_M1_LIST_MODE:
            # `m1` 模式：M1 出错**不退回**（拿残缺的数当日报比不报更坏）。
            raise M1ListError("M1 列表接口出错（m1 模式不退回 chain 日志）")
        # `unavailable`（或 auto 模式的 error）⇒ 落下面走 chain 日志。

    # ── 兜底：chain 事实日志 + 逐 run GET（旧口径）──
    run_ids = chain_run_ids(Path(fact_log), date=date, tz=zone)
    runs = fetch_runs_by_id(m1_client, run_ids, on_error=on_error)
    return runs, SOURCE_CHAIN_LOG
