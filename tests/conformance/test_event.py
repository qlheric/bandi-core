"""事件层测试（T1）。

覆盖：

* **阳性**：autoloop 官方 conformance 用例 `examples/recipes/feedback/event.json`
  必须过；带三键的事件也必须过。
* **阴性对照**（判据 §4.2 点名）：
  * 事件删掉 `id` ⇒ 必须被拒；
  * 多余字段 ⇒ 必须被拒（契约 `additionalProperties: false`）；
  * 坏 `type`（大写）⇒ 必须被拒；
  * 坏信封键类型 ⇒ 必须被拒。

**阴性对照的价值**：它们是「校验链还活着」的证据。阳性通过再多，
只要有一条阴性对照没红，说明这套校验根本不拦东西。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2.domain.event import (
    Event,
    EventError,
    event_from_dispatch,
    parse_event,
    validate_event,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FEEDBACK_EVENT = REPO_ROOT / "vendor" / "autoloop-contract" / "examples" / "recipes" / "feedback" / "event.json"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


# ─── 阳性 ────────────────────────────────────────────────────────────────


def test_autoloop_feedback_event_accepted() -> None:
    """autoloop 官方用例必须过 —— 我们的实现不许比上游严。"""
    event = parse_event(load_json(FEEDBACK_EVENT))
    assert event.id == "feedback-42-revision-1"
    assert event.type == "feedback.new"


def test_event_with_three_envelope_keys_accepted() -> None:
    """三键（点将台契约已收编）必须能挂在事件上。"""
    event = parse_event(
        {
            "id": "ev-1",
            "type": "dispatch.request",
            "hops": 0,
            "dedup_key": "run-import-20261104",
            "group_key": "import-batch",
            "m1_run_id": "run_created_003",
        }
    )
    assert event.dedup_key == "run-import-20261104"
    assert event.group == "import-batch"


def test_event_with_zero_hops_accepted() -> None:
    """`hops=0` 是契约允许的（最小值 0）。"""
    event = parse_event({"id": "ev-2", "type": "feedback.new", "hops": 0})
    assert event.hops == 0


# ─── 阴性对照 ────────────────────────────────────────────────────────────


def test_missing_id_rejected() -> None:
    """**判据点名**：删掉 `id` 必须被拒。"""
    payload = load_json(FEEDBACK_EVENT)
    assert "id" in payload, "用例本身变了：feedback/event.json 里没有 id"
    del payload["id"]
    with pytest.raises(EventError):
        parse_event(payload)


def test_extra_field_rejected() -> None:
    """契约是 `additionalProperties: false` ⇒ 多余字段必须被拒。"""
    payload = load_json(FEEDBACK_EVENT)
    payload["unexpected"] = "x"
    with pytest.raises(EventError):
        parse_event(payload)


def test_bad_type_rejected() -> None:
    """事件 `type` 有自己的正则（大写非法）。"""
    with pytest.raises(EventError):
        parse_event({"id": "ev-3", "type": "Feedback.New"})


def test_bad_envelope_key_type_rejected() -> None:
    """信封键的类型约束必须真的生效（点将台契约）。"""
    with pytest.raises(EventError):
        parse_event({"id": "ev-4", "type": "feedback.new", "dedup_key": 123})


def test_negative_hops_rejected() -> None:
    """`hops` 最小值是 0 ⇒ 负数必须被拒。"""
    with pytest.raises(EventError):
        parse_event({"id": "ev-5", "type": "feedback.new", "hops": -1})


# ─── 派单适配器 ──────────────────────────────────────────────────────────


def test_event_from_dispatch_keeps_three_keys() -> None:
    """派单 frontmatter → Event：三键原样透传，派单专属字段进 `extra`。"""
    frontmatter = {
        "to": "coding-bot",
        "type": "dispatch",
        "status": "pending",
        "due": "2026-11-05 12:00",
        "window": "2026-11-04 21:00 ~ 2026-11-05 12:00",
        "precheck": "file:docs/spec.md",
        "mix": "70-30",
        "dedup_key": "run-import-20261104",
        "group_key": "import-batch",
    }
    event = event_from_dispatch(frontmatter, dispatch_id="dispatch-0001")
    assert event.id == "dispatch-0001"
    assert event.dedup_key == "run-import-20261104"
    assert event.group_key == "import-batch"
    # 派单专属字段不该被当成事件字段（也不该被契约拒）
    assert event.extra["to"] == "coding-bot"
    assert event.extra["window"] == "2026-11-04 21:00 ~ 2026-11-05 12:00"


def test_event_from_dispatch_requires_id() -> None:
    """没有 id 也没有 dispatch_id ⇒ 必须拒绝（不许造 id）。"""
    with pytest.raises(EventError):
        event_from_dispatch({"to": "coding-bot", "type": "dispatch"})


def test_event_from_dispatch_does_not_mutate_input() -> None:
    """适配器不许改调用方传进来的 dict。"""
    frontmatter = {"to": "coding-bot", "type": "dispatch", "status": "pending"}
    snapshot = dict(frontmatter)
    event_from_dispatch(frontmatter, dispatch_id="d-1")
    assert frontmatter == snapshot


# ─── 不可变性 ────────────────────────────────────────────────────────────


def test_with_hops_returns_new_event() -> None:
    """`with_hops` 不许就地改（父事件派生时不污染原事件）。"""
    event = Event(id="ev-6", type="feedback.new", hops=1)
    child = event.with_hops(2)
    assert event.hops == 1
    assert child.hops == 2
    assert child.id == event.id


def test_validate_event_accepts_event_instance() -> None:
    """校验器也接受 `Event` 实例（不必先转 dict）。"""
    validate_event(Event(id="ev-7", type="feedback.new"))
