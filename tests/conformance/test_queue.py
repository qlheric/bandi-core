"""调度与死信测试（T1）。

覆盖：

* **阳性**：按窗口排序；并发池默认每池 2；死信五字段齐。
* **阴性对照**（判据 §4.2 点名）：
  * **`window` 右端过期 ⇒ 不是「杀掉」，而是保持 + 标记需人工**
    （对齐派单规范 §5）—— 作业**仍在队列里**，且被打上 `needs_human`；
  * 池满时不阻塞其它池；
  * 同 `dedup_key` 的第二条 ⇒ 不入队（不产生第二事项）。

**「不是杀掉」这条要验的是三件事**：① 作业没被移除；② 状态没变；
③ `needs_human` 标记存在。
"""

from __future__ import annotations

import pytest

from v2.domain.event import Event
from v2.scheduler.queue import (
    DEFAULT_POOL_SIZE,
    Job,
    Scheduler,
    StopReason,
    mark_needs_human,
    parse_window,
    window_expired,
)


def make_event(event_id: str, **kwargs) -> Event:
    return Event(id=event_id, type="dispatch.request", **kwargs)


def make_job(event_id: str, *, due: str | None = None, status: str | None = None, **kwargs) -> Job:
    """造一个作业。

    `status` 是**派单状态**（进 `Job.dispatch_status`），不是事件字段 ——
    两者别混（事件契约里没有 `status`）。
    """
    return Job(event=make_event(event_id, **kwargs), due=due, dispatch_status=status)


# ─── 排队与排序 ──────────────────────────────────────────────────────────


def test_queue_sorted_by_window_end() -> None:
    """按窗口排序：窗口早的先出来。"""
    scheduler = Scheduler()
    scheduler.submit(make_job("late", due="2026-12-01 10:00"))
    scheduler.submit(make_job("early", due="2026-11-04 10:00"))
    scheduler.submit(make_job("mid", due="2026-11-05 10:00"))
    assert [job.event.id for job in scheduler.queue] == ["early", "mid", "late"]


def test_submit_rejects_duplicate_dedup_key() -> None:
    """同 `dedup_key` 的第二条 ⇒ 不入队（不产生第二事项）。"""
    scheduler = Scheduler()
    assert scheduler.submit(make_job("ev-1", dedup_key="issue-42")) is True
    assert scheduler.submit(make_job("ev-2", dedup_key="issue-42")) is False
    assert scheduler.pending_count() == 1


# ─── 并发池 ──────────────────────────────────────────────────────────────


def test_pool_default_size_is_two() -> None:
    """并发池默认每池 2（任务书 §3）。"""
    assert DEFAULT_POOL_SIZE == 2
    scheduler = Scheduler()
    for i in range(3):
        scheduler.submit(make_job(f"ev-{i}", group_key="batch"))
    first = scheduler.next_ready()
    scheduler.start(first)
    second = scheduler.next_ready()
    scheduler.start(second)
    assert first is not None and second is not None
    # 第三个同池作业：池已满 ⇒ 不给。
    assert scheduler.next_ready() is None


def test_full_pool_does_not_block_other_pools() -> None:
    """池满时不阻塞其它池（不堵死整队）。"""
    scheduler = Scheduler()
    scheduler.submit(make_job("a1", group_key="pool-a"))
    scheduler.submit(make_job("a2", group_key="pool-a"))
    scheduler.submit(make_job("b1", group_key="pool-b"))

    first = scheduler.next_ready()
    scheduler.start(first)
    second = scheduler.next_ready()
    scheduler.start(second)
    third = scheduler.next_ready()
    assert third is not None
    assert third.event.id == "b1"


def test_groups_in_flight_reports_pool_usage() -> None:
    """统帅视图用：每个池当前占用。"""
    scheduler = Scheduler()
    job = make_job("a1", group_key="pool-a")
    scheduler.submit(job)
    scheduler.start(job)
    assert scheduler.groups_in_flight() == {"pool-a": 1}


# ─── 窗口过期 ────────────────────────────────────────────────────────────


def test_window_expired_detected() -> None:
    """窗口右端已过 ⇒ 判过期。"""
    job = make_job("ev-1", due="2020-01-01 00:00")
    assert window_expired(job) is True


def test_window_not_expired_when_in_future() -> None:
    """窗口未过 ⇒ 不判过期。"""
    job = make_job("ev-1", due="2099-01-01 00:00")
    assert window_expired(job) is False


def test_expired_window_is_kept_and_marked_needs_human() -> None:
    """**判据点名**：窗口右端过期 ⇒ **不是「杀掉」，而是保持 + 标记需人工**。

    派单规范 §5：「仍有意义但已过期 ⇒ **保持状态 + 进统帅视图待人工判断**（不丢件）」。
    """
    scheduler = Scheduler()
    job = make_job("ev-1", due="2020-01-01 00:00", status="pending")
    scheduler.submit(job)

    # 取件时应当跳过（不给跑），但**不许移除**。
    assert scheduler.next_ready() is None
    assert scheduler.pending_count() == 1, "过期件被丢出队列了 —— 应当保持不丢件"
    assert job.dispatch_status == "pending", "过期件的状态被改了 —— 应当保持原状态"
    assert job.needs_human, "过期件没打 needs_human 标记"
    assert "窗口过期" in job.needs_human


def test_expired_window_marked_job_listed_for_human() -> None:
    """过期件要能在统帅视图②区被找出来。"""
    scheduler = Scheduler()
    job = make_job("ev-1", due="2020-01-01 00:00", status="pending")
    scheduler.submit(job)
    scheduler.next_ready()
    assert [j.event.id for j in scheduler.needs_human_jobs()] == ["ev-1"]


def test_expired_window_marks_needs_human() -> None:
    """过期件必须被打上 `needs_human` 标记（统帅视图②区）。"""
    job = make_job("ev-1", due="2020-01-01 00:00", status="pending")
    marked = mark_needs_human(job)
    assert "needs_human" in marked
    assert "窗口过期" in marked["needs_human"]
    assert marked["status"] == "pending", "标记需人工不许改状态"
    # 标记必须**落到作业上**（不然调用方把返回值一丢，标记等于没打）。
    assert job.needs_human == marked["needs_human"]


def test_unparsable_due_is_not_treated_as_expired() -> None:
    """换不成时间戳的 `due` ⇒ **不判过期**（不许猜，宁可漏判也不误杀）。"""
    job = make_job("ev-1", due="not-a-timestamp")
    assert window_expired(job) is False


def test_parse_window() -> None:
    """点将台 `window`（`左 ~ 右`）解析。"""
    assert parse_window("2026-11-04 21:00 ~ 2026-11-05 12:00") == (
        "2026-11-04 21:00",
        "2026-11-05 12:00",
    )
    assert parse_window("2026-11-04 21:00 至 2026-11-05 12:00") == (
        "2026-11-04 21:00",
        "2026-11-05 12:00",
    )
    assert parse_window("garbage") == (None, None)


# ─── 死信 ────────────────────────────────────────────────────────────────


def test_dead_letter_has_five_fields() -> None:
    """死信五字段缺一不可（派单规范 §6）。"""
    scheduler = Scheduler()
    job = make_job("ev-1", dedup_key="issue-42")
    job.attempts.append({"attempt": 1, "at": "2026-11-04 10:00", "result": "failed"})
    scheduler.submit(job)

    letter = scheduler.dead_letter(
        job,
        reason=StopReason.INVALID_REQUEST.value,
        response="参数错：缺少 to",
    )
    payload = letter.to_dict()
    # ① 完整原始作业 ② 停止原因分类 ③ 对端原始响应 ④ 尝试历史 ⑤ 进死信时间
    assert payload["job"]["event_id"] == "ev-1"
    assert payload["reason"] == "invalid_request"
    assert payload["response"] == "参数错：缺少 to"
    assert len(payload["attempts"]) == 1
    assert payload["dead_at"]


def test_dead_letter_response_is_verbatim() -> None:
    """对端原始响应**逐字**保留（转述会丢线索）。"""
    scheduler = Scheduler()
    job = make_job("ev-1")
    raw = '{"error":"bad request","detail":"字段 to 不能为空"}'
    letter = scheduler.dead_letter(
        job, reason=StopReason.INVALID_REQUEST.value, response=raw
    )
    assert letter.response == raw


def test_dead_letter_reason_is_classified_not_error_string() -> None:
    """停止原因是**分类**，不是最后一行错误串。"""
    scheduler = Scheduler()
    job = make_job("ev-1")
    letter = scheduler.dead_letter(
        job, reason=StopReason.INVALID_REQUEST.value, response="stack trace..."
    )
    assert letter.reason in {member.value for member in StopReason}


def test_outcome_unknown_is_not_auto_retried() -> None:
    """**R4**：`outcome_unknown` ⇒ 进死信，**禁自动重试**。"""
    scheduler = Scheduler()
    job = make_job("ev-1", dedup_key="issue-42")
    scheduler.submit(job)
    scheduler.start(job)

    scheduler.finish(job, outcome="outcome_unknown")
    assert scheduler.dead_count() == 1
    assert scheduler.dead_letters[0].reason == StopReason.OUTCOME_UNKNOWN.value
    # 不自动重放：作业不在待跑队列里，也没人动它。
    assert scheduler.pending_count() == 0
    assert scheduler.running_count() == 0


def test_finished_item_closes_dedup_and_is_not_reopened() -> None:
    """正常完成 ⇒ 事项进终态（重投不重开第二单）。"""
    scheduler = Scheduler()
    job = make_job("ev-1", dedup_key="issue-42")
    scheduler.submit(job)
    scheduler.start(job)
    scheduler.finish(job, outcome="done")

    second = make_job("ev-2", dedup_key="issue-42")
    assert scheduler.submit(second) is False


def test_dead_letters_are_append_only() -> None:
    """死信是**追加式**的（不覆盖 —— 「死信里有东西」就该显形）。"""
    scheduler = Scheduler()
    scheduler.dead_letter(make_job("ev-1"), reason=StopReason.REJECTED.value, response="x")
    scheduler.dead_letter(make_job("ev-2"), reason=StopReason.REJECTED.value, response="y")
    assert scheduler.dead_count() == 2


def test_replay_is_explicit_only() -> None:
    """死信**只进不出**：重放必须由人显式调用（按「重放」而非「重试」）。"""
    scheduler = Scheduler()
    job = make_job("ev-1", dedup_key="issue-42")
    scheduler.submit(job)
    scheduler.dead_letter(job, reason=StopReason.REJECTED.value, response="x")

    assert scheduler.dead_count() == 1
    replayed = scheduler.replay("ev-1")
    assert replayed is not None
    assert scheduler.dead_count() == 0
    assert scheduler.pending_count() == 1


def test_replay_of_unknown_event_returns_none() -> None:
    """重放不存在的死信 ⇒ 返回 `None`（不造作业）。"""
    scheduler = Scheduler()
    assert scheduler.replay("nope") is None
