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
4. **`pending` 只报数、不猜结果** —— 进行中的 run 不许算成成功或失败。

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
取不到的那些**只进 notes**（说明有几件没查到），**不塞进任何分项**。

**为什么 `pending` 与 `pending_approvals` 要分开**：`pending` 是「还没结案的」，
里面混着**正在跑**的（老板不用动手）；`pending_approvals` 才是**要老板拍板**的
—— 卡片上「待你拍板」那一行只认后者（老板视角不许拿正在跑的活来烦他）。

**恒等式（可测）**：

```
total == succeeded + failed + denied + pending + other + skipped + unresolved
```

哪一条对不上 ⇒ 说明口径改了（改口径要改这张等式 + 改测试）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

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


@dataclass(frozen=True)
class DailyStats:
    """一天的统计结果（**冻结** ⇒ 不可变，改了就 `replace`）。

    * `date` —— 统计的那一天（`YYYY-MM-DD`）；
    * `total` —— 当天派出去的 run 条数（**含取不到的**）；
    * `succeeded` / `failed` / `denied` —— 三类终态；
    * `pending` —— 非终态计数（**只报数，不猜结果**）；
    * `tokens` —— token 总量；
    * `cost_micro_usd` —— **恒为 `None`**（无价格源）；
    * `notes` —— 参考行（跳过的坏条目、取不到的 run、其它状态的条目）；
    * `pending_approvals` —— **要老板拍板**的条数（卡片上那一行只看它）；
    * `other` —— 终态但不属于上面任何一类的条数；
    * `skipped` —— 字段非法/缺字段而被跳过的条数；
    * `unresolved` —— **取不到 M1** 的条数（算进 `total`，不进任何分项）。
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
) -> DailyStats:
    """把若干条 M1 run 快照算成一天的统计（**纯函数**）。

    **不读网、不读盘、不看时钟** —— 时间窗口是**调用方**的事
    （本模块只管"给定的这些 run 属于哪一天"）。

    **坏条目不崩**：不是 JSON 对象的、缺 `status` 的 ⇒ **跳过并记进 notes**
    （`"3 条 run 缺 status，已跳过"`）—— 绝不拿它们凑数，也绝不静默吞掉。

    :param runs: M1 `GET /runs/{id}` 的返回（若干条）。
    :param date: 统计的那一天（`YYYY-MM-DD`）—— 原样写进结果。
    :param unresolved: **取不到 M1** 的条数（调用方知道事实日志里派了几件、
        但只有这些取到了）⇒ 它们**算进 `total`**，**不进任何分项**，并记进 notes。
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
    if missing:
        notes.append(f"{missing} 条 run 在 M1 里查不到，未计入分类")
    if other:
        notes.append(f"{other} 条 run 处于其它状态（未归类）")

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
    )


def render_card(stats: DailyStats) -> dict[str, Any]:
    """把 `DailyStats` 映射成**飞书日报卡**（复用 `cards.build_daily_card`）。

    `cost_micro_usd` 直接透传（永远是 `None`）⇒ 卡片里**不出现金额字段**。
    """
    return cards.build_daily_card(
        date=stats.date,
        runs_total=stats.total,
        succeeded=stats.succeeded,
        failed=stats.failed,
        denied=stats.denied,
        cost_micro_usd=stats.cost_micro_usd,
        pending_approvals=stats.pending_approvals,
        notes=stats.notes,
    )


def stats_payload(
    stats: DailyStats, *, ts: str = "", sent: bool = False
) -> dict[str, Any]:
    """日报的**日志行**（一行 JSON，能被机器读）。

    字段固定（TASK-031 §3.2）：`ts` / `date` / `sent` / `total` / `succeeded` /
    `failed` / `denied` / `pending` / `tokens`。

    `ts` 由调用方给（**本模块不看时钟** —— 纯函数不许自己取时间）。
    """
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
    }
