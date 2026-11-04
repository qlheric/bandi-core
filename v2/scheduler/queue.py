"""调度与死信。

职责（任务书 §3）：

* **排队**：按 `window`/`due` 排序（窗口越早越靠前 ⇒ 过期件能被先看见）；
* **并发池**：同 `group_key` 共用一个池，**默认每池 2**；
* **死信**：终止性失败进死信，**五字段缺一不可**（派单规范 §6）：
  ① 完整原始作业 ② 停止原因（**分类**，不是最后一行错误串）
  ③ 对端原始响应（**逐字**） ④ 完整尝试历史 ⑤ 进死信时间。

**窗口过期的处置**（任务书 §4.2 点名 + 派单规范 §5）：

> **不是「杀掉」，而是「保持 + 标记需人工」。**
> 超窗的单**保持原状态**，打 `needs_human` 标记，进统帅视图待人工判断（不丢件）。

对应派单契约的 `needs_human` 字段（`vendor/djt-contract/dispatch.schema.json`：
「【需人工判断】的标记（如「窗口过期」）。不新增状态，避免破坏状态机」）。

**纪律**：

* **R1** 本层**不是**第二个 run 状态机 —— 只有「排队 / 运行中 / 已死信」三态的
  **调度**语义，不翻译也不推进 M1 的 run 状态（那在 `v2/bridge/`）。
* **R4** `outcome_unknown` **禁自动重试** ⇒ 死信**只进不出**；
  `replay()` 必须由人显式调用（按派单规范 §6 的「**重放**而非**重试**」）。
* **不自己实现幂等账**（R2）—— 去重判定在 `v2/domain/dedup.py` 的在飞集合里，
  这里只做**调度**。
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence

from ..domain.dedup import DedupRegistry
from ..domain.event import Event

#: 并发池默认大小（任务书 §3：默认每池 2）。
DEFAULT_POOL_SIZE = 2


class StopReason(str, Enum):
    """终止性失败的**分类**（派单规范 §6：「停止原因（分类），不是最后一行错误串」）。

    * `INVALID_REQUEST` —— 参数错 / 内容非法 / 越权（派单规范 §6 列举的三类）。
    * `REJECTED` —— 对端业务性拒绝（不重试）。
    * `RESOURCE_EXHAUSTED` —— 资源不足 / 池满且超时。
    * `MAX_ATTEMPTS` —— 超过最大尝试次数。
    * `OUTCOME_UNKNOWN` —— 结果未知（**禁自动重试**，必须人工对账）。
    * `UNCLASSIFIED` —— 其它未归类的终止性失败。
    """

    INVALID_REQUEST = "invalid_request"
    REJECTED = "rejected"
    RESOURCE_EXHAUSTED = "resource_exhausted"
    MAX_ATTEMPTS = "max_attempts"
    OUTCOME_UNKNOWN = "outcome_unknown"
    UNCLASSIFIED = "unclassified"


class DeadLetterReason(str, Enum):
    """死信的原因分类（`StopReason` 的超集 —— 死信还要说清「谁把它丢进去的」）。"""

    TERMINAL_FAILURE = "terminal_failure"
    EXPIRED_WINDOW = "expired_window"
    HOP_EXCEEDED = "hop_exceeded"


@dataclass
class DeadLetter:
    """死信条目 —— **五字段缺一不可**（派单规范 §6）。"""

    #: ① 完整原始作业（修好后可**重放**，不必从日志拼凑）。
    job: Mapping[str, Any]
    #: ② 停止原因（**分类**，不是最后一行错误串）。
    reason: str
    #: ③ 对端原始响应（**逐字**）—— 转述会丢线索。
    response: str
    #: ④ 完整尝试历史。
    attempts: list[Mapping[str, Any]]
    #: ⑤ 进死信时间。
    dead_at: str
    #: 死信原因分类（`DeadLetterReason`）—— 与 `reason` 分开：
    #: `reason` 是**停止原因分类**，`category` 是**谁把它丢进死信的**。
    category: str = DeadLetterReason.TERMINAL_FAILURE.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "job": dict(self.job),
            "reason": self.reason,
            "response": self.response,
            "attempts": [dict(a) for a in self.attempts],
            "dead_at": self.dead_at,
            "category": self.category,
        }


class TerminalFailure(Exception):
    """终止性失败 —— 抛它就进死信，**不重试**。

    带 `reason`（分类）与 `response`（对端原始响应，逐字）。
    """

    def __init__(
        self,
        reason: str,
        response: str = "",
        *,
        category: str = DeadLetterReason.TERMINAL_FAILURE.value,
    ) -> None:
        self.reason = reason
        self.response = response
        self.category = category
        super().__init__(f"{reason}: {response}" if response else reason)


class WindowExpired(Exception):
    """窗口右端已过 —— **不是杀掉**，保持原状态 + 标记需人工。

    派单规范 §5：「超窗的处置不是『超时杀掉』，而是『前置条件检查』……
    仍有意义但已过期 ⇒ **保持状态 + 进统帅视图待人工判断**（不丢件）」。
    """

    def __init__(self, *, window_end: str, now: str) -> None:
        self.window_end = window_end
        self.now = now
        super().__init__(f"窗口右端 {window_end} 已过（当前 {now}）—— 保持状态，标记需人工")


@dataclass
class Job:
    """队列里的一件事（一个事件 + 它的调度上下文）。"""

    event: Event
    #: 窗口右端（`YYYY-MM-DD HH:MM`）；缺省用 `due`。
    due: str | None = None
    #: 窗口左端；缺省不限。
    window_start: str | None = None
    #: 派单状态（点将台六状态之一）—— 调度层**只读不改**（R1）。
    dispatch_status: str | None = None
    #: 尝试历史（每跑一次记一条）。
    attempts: list[Mapping[str, Any]] = field(default_factory=list)
    #: `needs_human` 标记（派单契约的可选字段）—— 窗口过期等情形打上。
    needs_human: str | None = None

    @property
    def sort_key(self) -> tuple[str, str]:
        """排序键：**窗口越早越靠前**；无窗口的排在有窗口之后（按 id 稳定）。"""
        return (self.window_end_key, self.event.id)

    @property
    def window_end_key(self) -> str:
        """窗口右端的可比较字符串（缺省用一个很大的值 ⇒ 排最后）。"""
        raw = self.due or ""
        return raw or "9999-12-31 23:59"

    @property
    def group(self) -> str:
        """并发池归属（`group_key`；缺省 ⇒ 不分组）。"""
        return self.event.group_key or ""


def _now_iso(now: _dt.datetime | None = None) -> str:
    moment = now or _dt.datetime.now()
    return moment.strftime("%Y-%m-%d %H:%M")


def parse_window(window: str) -> tuple[str | None, str | None]:
    """解析点将台的 `window`（`"左端 ~ 右端"`）⇒ `(左端, 右端)`。

    契约（`dispatch.schema.json`）：`window` 形如 `^.+\\s*[~至]\\s*.+$`。
    解析不出来就**返回 `(None, None)`**（不猜）—— 调用方据此当"没窗口"处理。
    """
    if not isinstance(window, str):
        return (None, None)
    for sep in ("~", "至"):
        if sep in window:
            left, _, right = window.partition(sep)
            return (left.strip() or None, right.strip() or None)
    return (None, None)


def window_expired(job: Job, *, now: _dt.datetime | None = None) -> bool:
    """这个作业的窗口右端是否已过。"""
    raw = job.due
    if not raw:
        return False
    moment = now or _dt.datetime.now()
    try:
        end = _dt.datetime.strptime(raw.strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        # 换不成时间戳 ⇒ **不判过期**（不许猜，宁可漏判也不误杀）。
        return False
    return moment > end


def mark_needs_human(job: Job, *, now: _dt.datetime | None = None) -> dict[str, Any]:
    """给作业打 `needs_human` 标记（**保持原状态**，不杀）。

    **同时把标记写回作业本身**（`job.needs_human`）—— 只返回一个新 dict 而不落盘的话，
    调用方很容易把返回值丢掉 ⇒ 标记等于没打（这正是本单实测踩到的坑）。

    派单契约里 `needs_human` 是**自由文本**（「【需人工判断】的标记（如「窗口过期」）」）。
    """
    stamp = _now_iso(now)
    reason = f"窗口过期（窗口右端 {job.due} 已过，检查时间 {stamp}）"
    job.needs_human = reason
    return {
        "needs_human": reason,
        "status": job.dispatch_status,
    }


@dataclass
class Scheduler:
    """调度器 —— 排队 + 并发池 + 死信。

    **不是状态机**（R1）：这里只有「排队 / 运行中 / 已死信」三态的**调度**语义，
    不翻译也不推进 M1 的 run 状态。
    """

    #: 待调度的事件（按窗口排序后排队）。
    queue: list[Job] = field(default_factory=list)
    #: 正在跑的作业（按并发池计数）。
    running: dict[str, Job] = field(default_factory=dict)
    #: 死信区。
    dead_letters: list[DeadLetter] = field(default_factory=list)
    #: 池大小（默认 2）。
    pool_size: int = DEFAULT_POOL_SIZE
    #: 去重登记（在飞事项）。
    registry: DedupRegistry = field(default_factory=DedupRegistry)
    #: 每池的实际并发上限（`group_key` → 上限）；缺省用 `pool_size`。
    pool_limits: dict[str, int] = field(default_factory=dict)

    # ─── 入队 ────────────────────────────────────────────────────────────

    def submit(self, job: Job) -> bool:
        """入队；**判重时直接拒**（不产生第二事项）。

        返回 `True` = 已入队；`False` = 判重被拒（`job` 未入队）。
        """
        decision = self.registry.check(job.event)
        if decision.duplicate:
            return False
        self.registry.register(job.event)
        self.queue.append(job)
        self.queue.sort(key=lambda j: j.sort_key)
        return True

    # ─── 取件 ────────────────────────────────────────────────────────────

    def next_ready(self, *, now: _dt.datetime | None = None) -> Job | None:
        """取下一个**可跑**的作业（窗口没过 + 池有空位）。

        * **窗口已过** ⇒ 不杀，标记 `needs_human` 后**跳过**（**留在队里**等人看）；
        * **池已满** ⇒ 跳过这个池的作业，看别的池（不堵死整队）。
        """
        for index, job in enumerate(self.queue):
            if window_expired(job, now=now):
                # 保持原状态 + 标记需人工（不丢件、不杀）。
                mark_needs_human(job, now=now)
                continue
            if self._pool_full(job.group):
                continue
            return self.queue.pop(index)
        return None

    def _pool_full(self, group: str) -> bool:
        """这个池是否已满。"""
        limit = self.pool_limits.get(group, self.pool_size)
        used = sum(1 for running_job in self.running.values() if running_job.group == group)
        return used >= limit

    def start(self, job: Job) -> None:
        """把作业标为运行中（占一个池位）。"""
        self.running[job.event.id] = job

    def finish(self, job: Job, *, outcome: str = "done") -> None:
        """作业结束。

        * `outcome == "done"` ⇒ 事项进终态（从在飞表移出，重投不重开）。
        * `outcome == "outcome_unknown"` ⇒ **禁自动重试**（R4）：进死信，等人工对账。
        """
        self.running.pop(job.event.id, None)
        self._dequeue(job)
        if outcome == "outcome_unknown":
            self.dead_letter(
                job,
                reason=StopReason.OUTCOME_UNKNOWN.value,
                response="",
                category=DeadLetterReason.TERMINAL_FAILURE.value,
            )
            return
        self.registry.finish(job.event)

    def _dequeue(self, job: Job) -> None:
        """把作业从待跑队列里移除（按 id 匹配 —— 作业可能已被取走）。"""
        self.queue = [queued for queued in self.queue if queued.event.id != job.event.id]

    # ─── 死信 ────────────────────────────────────────────────────────────

    def dead_letter(
        self,
        job: Job,
        *,
        reason: str,
        response: str,
        category: str = DeadLetterReason.TERMINAL_FAILURE.value,
        dead_at: str | None = None,
    ) -> DeadLetter:
        """把作业放进死信（**五字段齐**）。

        派单规范 §6 的纪律：**「死信里有东西」就该在统帅视图上显形** ⇒
        死信是**追加式**的，不是覆盖。
        """
        letter = DeadLetter(
            job={
                "event_id": job.event.id,
                "event_type": job.event.type,
                "source": job.event.source,
                "dedup_key": job.event.dedup_key,
                "group_key": job.event.group_key,
                "m1_run_id": job.event.m1_run_id,
                "due": job.due,
                "dispatch_status": job.dispatch_status,
                "payload": job.event.to_dict(),
            },
            reason=reason,
            response=response,
            attempts=[dict(a) for a in job.attempts],
            dead_at=dead_at or _now_iso(),
            category=category,
        )
        self.dead_letters.append(letter)
        # 死信 = 终止 ⇒ 作业不再待跑，事项也不再在飞
        #（但**不重开**：`DedupRegistry.finish` 记终态，重投不产生第二单）。
        self._dequeue(job)
        self.registry.finish(job.event)
        return letter

    def replay(self, event_id: str) -> Job | None:
        """**人工**重放一条死信（按「重放」而非「重试」对待）。

        **不自动**：死信只进不出（派单规范 §6 纪律③「盲目重投 = 更慢的重试循环」）。
        重放前应先修根因 —— 本函数**不检查**根因是否修好（那是人的判断）。
        """
        for index, letter in enumerate(self.dead_letters):
            if letter.job.get("event_id") != event_id:
                continue
            event_payload = letter.job.get("payload") or {}
            from ..domain.event import parse_event

            event = parse_event(event_payload, source=letter.job.get("source"))
            job = Job(
                event=event,
                due=letter.job.get("due"),
                dispatch_status=letter.job.get("dispatch_status"),
            )
            self.dead_letters.pop(index)
            # 重放 ⇒ 事项重新在飞（允许再开一次，这是「重放」的语义）。
            if event.dedup_key:
                self.registry.close_for_replay(event.dedup_key)
            self.submit(job)
            return job
        return None

    # ─── 视图 ────────────────────────────────────────────────────────────

    def pending_count(self) -> int:
        return len(self.queue)

    def running_count(self) -> int:
        return len(self.running)

    def dead_count(self) -> int:
        return len(self.dead_letters)

    def groups_in_flight(self) -> Mapping[str, int]:
        """每个池当前占用（统帅视图用）。"""
        counts: dict[str, int] = {}
        for job in self.running.values():
            counts[job.group] = counts.get(job.group, 0) + 1
        return counts

    def needs_human_jobs(self) -> list[Job]:
        """所有待人工判断的作业（统帅视图②区）。"""
        return [job for job in self.queue if job.needs_human]


def submit_events(
    scheduler: Scheduler,
    events: Iterable[Event],
    *,
    due: str | None = None,
    status: str | None = None,
) -> list[Job]:
    """把一批事件提交给调度器（跳过判重的）。"""
    jobs: list[Job] = []
    for event in events:
        job = Job(event=event, due=due, dispatch_status=status)
        if scheduler.submit(job):
            jobs.append(job)
    return jobs


def dead_letter_summary(letters: Sequence[DeadLetter]) -> list[dict[str, Any]]:
    """死信摘要（统帅视图显形用）。"""
    return [
        {
            "event_id": letter.job.get("event_id"),
            "reason": letter.reason,
            "category": letter.category,
            "dead_at": letter.dead_at,
        }
        for letter in letters
    ]
