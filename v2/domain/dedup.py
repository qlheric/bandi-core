"""去重 / 归组 / 跳数熔断。

对应点将台《派单规范》§2.1 三键语义：

* `dedup_key` = **同一事项的跨投递身份** —— 同键的重复投递**不产生第二单**。
  口径：**首条非终态时**，同键的第二条被判重（不产生第二事项）。
  首条已进终态（`verified`/`rejected`/`dead`）⇒ 视为**同一事项的又一次投递**，
  仍然不产生第二单（终态是"这件事的结论"，重投不重开）。
* `group_key` = **跨单聚合** —— 同组共用一个并发池（调度层用，见 `v2/scheduler/queue.py`）。
* `hops` = **跳数熔断** —— 事件在系统间转发时累加，超限 ⇒ 拒绝并落**显式原因**。

**纪律**：

* **R2**：本模块**不实现幂等账本**（那归 M1）。这里只做「同键是否已在飞」的
  **在飞集合**判定 —— 集合是**调度器的内存状态**，不是持久化的幂等账。
* 熔断上限 `maxHops` 缺省 **8**，可被 `rule.maxHops` 覆盖（见 `MAX_HOPS_DEFAULT`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .event import Event

#: 跳数熔断的缺省上限（任务书 §3 指定；可被 `rule.maxHops` 覆盖）。
MAX_HOPS_DEFAULT = 8

#: 去重键为空时的口径：**不参与去重**（各自独立）。
#: 为什么不用事件 id 兜底：事件 id 每次投递都不同 ⇒ 用它去重等于**永远不判重**，
#: 那这条规则就是死的。派单规范 §2.1 也是这个口径（"缺省 ⇒ 以单文件 id 兜底"
#: 是**幂等键**的事，不是**去重**的事）。


class DedupDecision:
    """去重判定结果。

    `duplicate=True` ⇒ 这条事件**不产生第二事项**（调度层应跳过）。
    """

    __slots__ = ("duplicate", "reason", "original_event_id")

    def __init__(
        self,
        duplicate: bool,
        *,
        reason: str = "",
        original_event_id: str | None = None,
    ) -> None:
        self.duplicate = duplicate
        self.reason = reason
        self.original_event_id = original_event_id

    def __bool__(self) -> bool:
        """`True` = 是重复件（应跳过）。"""
        return self.duplicate

    def __repr__(self) -> str:  # pragma: no cover - 只为可读
        return (
            f"DedupDecision(duplicate={self.duplicate}, reason={self.reason!r}, "
            f"original_event_id={self.original_event_id!r})"
        )


@dataclass
class DedupRegistry:
    """在飞事项的登记表。

    **只记在飞**（非终态）的事项 ⇒ 「同一事项不得开第二单」这条纪律才成立。
    终态由调度层在事项结束时调 `finish()` 移除。
    """

    #: dedup_key → 首个事件 id（谁开的这一单）
    _open: dict[str, str] = field(default_factory=dict)
    #: 已完成（终态）的事项的 dedup_key —— 重投不重开，但也不在飞。
    _closed: set[str] = field(default_factory=set)

    def check(self, event: Event) -> DedupDecision:
        """判这条事件是不是重复投递。

        * 没有 `dedup_key` ⇒ 不参与去重（`duplicate=False`）。
        * 键已在飞 ⇒ 判重，指回首个事件 id。
        * 键已终态 ⇒ **仍然判重**（同一事项不重开第二单）。
        * 键没见过 ⇒ 不判重（调用方应 `register()` 开单）。
        """
        key = event.dedup_key
        if not key:
            return DedupDecision(False, reason="没有 dedup_key，不参与去重")
        if key in self._open:
            return DedupDecision(
                True,
                reason=f"dedup_key「{key}」已有在飞事项",
                original_event_id=self._open[key],
            )
        if key in self._closed:
            return DedupDecision(
                True,
                reason=f"dedup_key「{key}」的事项已进终态，不重开第二单",
                original_event_id=None,
            )
        return DedupDecision(False, reason=f"dedup_key「{key}」是新事项")

    def register(self, event: Event) -> None:
        """开单登记（只有 `check` 说"不重复"时才调）。"""
        key = event.dedup_key
        if key and key not in self._open:
            self._open[key] = event.id

    def finish(self, event: Event) -> None:
        """事项进终态 ⇒ 从在飞表移出，记入终态表（重投不重开）。"""
        key = event.dedup_key
        if not key:
            return
        self._open.pop(key, None)
        self._closed.add(key)

    def close_for_replay(self, dedup_key: str) -> None:
        """**人工重放**前，把终态表里的键挪开 ⇒ 允许再开一次。

        为什么要有这个口子：死信**只进不出**，但「重放」是人的显式动作
        （派单规范 §6「按『重放』而非『重试』对待」）⇒ 重放时这一事项要能重新开单，
        否则重放会被去重挡掉。
        """
        self._closed.discard(dedup_key)
        self._open.pop(dedup_key, None)

    def is_open(self, dedup_key: str) -> bool:
        """这个键是否有一单在飞。"""
        return dedup_key in self._open

    def open_keys(self) -> Iterable[str]:
        """当前在飞的所有键（调试/测试用）。"""
        return tuple(self._open)


class HopsExceeded(Exception):
    """跳数超限 —— **拒绝并落显式原因**（不静默丢弃）。"""

    def __init__(self, *, hops: int, max_hops: int, event_id: str) -> None:
        self.hops = hops
        self.max_hops = max_hops
        self.event_id = event_id
        super().__init__(
            f"事件「{event_id}」跳数 {hops} 超过上限 {max_hops} —— 已熔断拒绝"
        )


def max_hops_for(rule_max_hops: int | None = None) -> int:
    """取本条规则生效的跳数上限（`rule.maxHops` 覆盖缺省值）。"""
    if rule_max_hops is None:
        return MAX_HOPS_DEFAULT
    if not isinstance(rule_max_hops, int) or isinstance(rule_max_hops, bool) or rule_max_hops < 0:
        raise ValueError(f"maxHops 要是非负整数，收到 {rule_max_hops!r}")
    return rule_max_hops


def check_hops(event: Event, *, max_hops: int | None = None) -> int:
    """校验事件的跳数；超限抛 `HopsExceeded`（**带可读原因**）。

    `max_hops=None` ⇒ 用缺省 8。
    """
    limit = max_hops_for(max_hops)
    if event.hops > limit:
        raise HopsExceeded(hops=event.hops, max_hops=limit, event_id=event.id)
    return limit


def derive_child(parent: Event, *, max_hops: int | None = None) -> Event:
    """从父事件派生一个子事件（跳数 +1），并**当场做熔断判定**。

    父事件的跳数已用尽时 ⇒ 抛 `HopsExceeded` ⇒ **不发出去**。
    """
    limit = max_hops_for(max_hops)
    child_hops = parent.hops + 1
    if child_hops > limit:
        raise HopsExceeded(hops=child_hops, max_hops=limit, event_id=parent.id)
    return parent.with_hops(child_hops)


@dataclass
class Item:
    """一个「事项」（点将台术语）：同 `dedup_key` 的多次投递归为一件。"""

    dedup_key: str | None
    group_key: str | None
    events: list[Event] = field(default_factory=list)

    @property
    def first(self) -> Event:
        return self.events[0]

    @property
    def latest(self) -> Event:
        return self.events[-1]


class ItemStore:
    """事项库 —— 按 `dedup_key` 把事件归成事项。

    **为什么不是「每个事件一件事」**：点将台规范要求「同一事项非终态不得开第二单」，
    而同一事项的多次投递**事件 id 各不相同** ⇒ 必须靠 `dedup_key` 归拢。
    """

    def __init__(self) -> None:
        self._items: dict[str, Item] = {}

    def add(self, event: Event) -> Item:
        """把事件放进它的事项（没有 `dedup_key` ⇒ 单独一件，键用事件 id）。"""
        key = event.dedup_key or f"event:{event.id}"
        item = self._items.get(key)
        if item is None:
            item = Item(dedup_key=event.dedup_key, group_key=event.group_key)
            self._items[key] = item
        item.events.append(event)
        return item

    def get(self, dedup_key: str) -> Item | None:
        return self._items.get(dedup_key)

    def __len__(self) -> int:
        return len(self._items)

    def items(self) -> Iterable[Item]:
        return tuple(self._items.values())


def group_of(event: Event, *, default: str = "") -> str:
    """并发池归属 —— `group_key` 缺省则不分组（各自独立调度）。"""
    return event.group_key or default


def dedup_summary(events: Iterable[Event]) -> Mapping[str, Any]:
    """把一组事件按 `dedup_key` 归组，给出统计（测试/日志用）。"""
    summary: dict[str, Any] = {"total": 0, "keys": {}}
    for event in events:
        summary["total"] += 1
        key = event.dedup_key or f"event:{event.id}"
        summary["keys"][key] = summary["keys"].get(key, 0) + 1
    return summary
