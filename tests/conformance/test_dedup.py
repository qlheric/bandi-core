"""去重 / 归组 / 熔断测试（T1）。

覆盖：

* **阳性**：不同 `dedup_key` 的事件各开一单；`group_key` 决定归组。
* **阴性对照**（判据 §4.2 点名）：
  * **同 `dedup_key` 的第二条事件（首条非终态）⇒ 判重、不产生第二事项**；
  * **`hops` 超 maxHops ⇒ 熔断拒绝，且原因可读到**；
  * 父事件跳数已用尽 ⇒ 派生子事件必须被拒。

**熔断原因可读**是判据的原话 ⇒ 测试直接断言异常消息里含跳数与上限。
"""

from __future__ import annotations

import pytest

from v2.domain.dedup import (
    MAX_HOPS_DEFAULT,
    DedupRegistry,
    HopsExceeded,
    ItemStore,
    check_hops,
    derive_child,
    max_hops_for,
)
from v2.domain.event import Event


def make_event(event_id: str, **kwargs) -> Event:
    return Event(id=event_id, type="feedback.new", **kwargs)


# ─── 去重 ────────────────────────────────────────────────────────────────


def test_same_dedup_key_second_event_is_duplicate() -> None:
    """**判据点名**：同 `dedup_key` 的第二条事件（首条非终态）⇒ 判重。

    这是点将台规范「同一事项非终态不得开第二单」的执行点。
    """
    registry = DedupRegistry()
    first = make_event("ev-1", dedup_key="issue-42")
    second = make_event("ev-2", dedup_key="issue-42")

    decision = registry.check(first)
    assert decision.duplicate is False, "首条不该被判重"
    registry.register(first)

    decision = registry.check(second)
    assert decision.duplicate is True, "同 dedup_key 的第二条必须判重"
    assert decision.original_event_id == "ev-1"
    assert "issue-42" in decision.reason


def test_duplicate_after_terminal_still_not_reopened() -> None:
    """首条已终态 ⇒ 重投**也不重开第二单**（终态是这件事的结论）。"""
    registry = DedupRegistry()
    first = make_event("ev-1", dedup_key="issue-42")
    registry.register(first)
    registry.finish(first)

    decision = registry.check(make_event("ev-2", dedup_key="issue-42"))
    assert decision.duplicate is True
    assert "终态" in decision.reason


def test_different_dedup_keys_not_duplicate() -> None:
    """不同键 ⇒ 各自独立。"""
    registry = DedupRegistry()
    first = make_event("ev-1", dedup_key="issue-42")
    registry.register(first)
    decision = registry.check(make_event("ev-2", dedup_key="issue-43"))
    assert decision.duplicate is False


def test_event_without_dedup_key_not_deduplicated() -> None:
    """没有 `dedup_key` ⇒ 不参与去重（用事件 id 兜底会让这条规则永远不判重）。"""
    registry = DedupRegistry()
    assert registry.check(make_event("ev-1")).duplicate is False
    assert registry.check(make_event("ev-2")).duplicate is False


def test_registry_tracks_open_keys() -> None:
    """在飞集合可查（测试/调试用）。"""
    registry = DedupRegistry()
    event = make_event("ev-1", dedup_key="issue-42")
    registry.register(event)
    assert registry.is_open("issue-42")
    registry.finish(event)
    assert not registry.is_open("issue-42")


# ─── 归组 ────────────────────────────────────────────────────────────────


def test_group_key_groups_events() -> None:
    """同 `group_key` 归成一件（事项）。"""
    store = ItemStore()
    store.add(make_event("ev-1", dedup_key="k1", group_key="batch"))
    store.add(make_event("ev-2", dedup_key="k1", group_key="batch"))
    assert len(store) == 1
    item = store.get("k1")
    assert item is not None
    assert len(item.events) == 2
    assert item.group_key == "batch"


def test_different_group_keys_are_different_items() -> None:
    """不同 `group_key` ⇒ 不同事项。"""
    store = ItemStore()
    store.add(make_event("ev-1", dedup_key="k1", group_key="batch-a"))
    store.add(make_event("ev-2", dedup_key="k2", group_key="batch-b"))
    assert len(store) == 2


# ─── 熔断 ────────────────────────────────────────────────────────────────


def test_hops_within_limit_accepted() -> None:
    """未超限 ⇒ 放行（返回生效的上限）。"""
    event = make_event("ev-1", hops=MAX_HOPS_DEFAULT)
    assert check_hops(event) == MAX_HOPS_DEFAULT


def test_hops_over_limit_rejected_with_readable_reason() -> None:
    """**判据点名**：`hops` 超 maxHops ⇒ 熔断拒绝，且**原因可读到**。

    判据原话「且原因可读到」⇒ 这里断言异常消息里同时有跳数与上限。
    """
    event = make_event("ev-1", hops=MAX_HOPS_DEFAULT + 1)
    with pytest.raises(HopsExceeded) as exc:
        check_hops(event)
    assert exc.value.hops == MAX_HOPS_DEFAULT + 1
    assert exc.value.max_hops == MAX_HOPS_DEFAULT
    assert str(MAX_HOPS_DEFAULT) in str(exc.value)
    assert str(MAX_HOPS_DEFAULT + 1) in str(exc.value)
    assert "ev-1" in str(exc.value)


def test_rule_max_hops_overrides_default() -> None:
    """`rule.maxHops` 可覆盖缺省上限（任务书 §3）。"""
    assert max_hops_for(None) == MAX_HOPS_DEFAULT
    assert max_hops_for(3) == 3
    # 覆盖后上限更小 ⇒ 更早熔断。
    event = make_event("ev-1", hops=4)
    with pytest.raises(HopsExceeded):
        check_hops(event, max_hops=3)


def test_derive_child_increments_hops() -> None:
    """父事件派生 ⇒ 跳数 +1。"""
    parent = make_event("ev-1", hops=2)
    child = derive_child(parent)
    assert child.hops == 3
    assert parent.hops == 2, "父事件不许被就地改"


def test_derive_child_rejected_when_limit_reached() -> None:
    """父事件跳数已用尽 ⇒ 派生子事件必须被拒（不许放出去）。"""
    parent = make_event("ev-1", hops=MAX_HOPS_DEFAULT)
    with pytest.raises(HopsExceeded) as exc:
        derive_child(parent)
    assert exc.value.hops == MAX_HOPS_DEFAULT + 1


def test_negative_max_hops_rejected() -> None:
    """非法 `maxHops`（负数）必须被拒。"""
    with pytest.raises(ValueError):
        max_hops_for(-1)
