"""审批契约层测试（T4b-1a · ask + card）。

真源：`vendor/autoloop-contract/schema.json` 的 `$defs/ask` / `$defs/card`
（read-only 冻结件 —— 本文件**不修改**契约，只拿它当标尺）。

覆盖：

* **阳性**：`build_ask` 四组合法参数（2/3/4/5 个 options，含/不含 recommend）
  全部过 `$defs/ask`；`Card.to_dict()` 过 `$defs/card`。
* **阴性对照（参数层）**：7 条非法输入各自 `ValueError`
  —— 6 options / 1 option / 空 title / 空白 text / recommend 超上限 /
  key 101 字符 / options 元素 201 字符。
* **阴性对照（契约层）**：多余键、缺 required 键 ⇒ `jsonschema.ValidationError`
  （证明 `validate_*` 这一层不是摆设）。
* **状态机**：`open→decided`（有 choice）通过、无 choice 抛错、
  `decided→done` 通过、`done→closed` 抛错；`kind="notice"` 的 `open→closed` 通过。
"""

from __future__ import annotations

import pytest
from jsonschema import ValidationError

from v2.approval import (
    TERMINAL_STATES,
    Card,
    IllegalCardTransition,
    build_ask,
    validate_ask,
    validate_card,
)

# ─── ask：阳性 ─────────────────────────────────────────────────────────


def test_build_ask_two_options_without_recommend() -> None:
    """2 个 options、不给 recommend ⇒ 合法的 ask。"""
    obj = build_ask("标题", "正文", ["A", "B"])
    assert set(obj) == {"title", "text", "options"}
    assert obj["options"] == ["A", "B"]
    validate_ask(obj)


def test_build_ask_three_options_with_recommend() -> None:
    """3 个 options + recommend=2（上限）⇒ 合法的 ask。"""
    obj = build_ask("标题", "正文", ["A", "B", "C"], recommend=2)
    assert obj["recommend"] == 2
    validate_ask(obj)


def test_build_ask_four_options_with_optional_fields() -> None:
    """4 个 options + about/key ⇒ 合法的 ask（可选键要能带上）。"""
    obj = build_ask(
        "标题",
        "正文",
        ["A", "B", "C", "D"],
        recommend=3,
        about="补充说明",
        key="k-001",
    )
    assert obj["about"] == "补充说明"
    assert obj["key"] == "k-001"
    validate_ask(obj)


def test_build_ask_five_options_at_limit() -> None:
    """5 个 options（上限）+ recommend=4（上限）⇒ 合法的 ask。"""
    obj = build_ask("标题", "正文", ["A", "B", "C", "D", "E"], recommend=4)
    validate_ask(obj)


def test_build_ask_omits_absent_optional_keys() -> None:
    """没传的可选键**不出现**（不塞 None —— 契约里它们不是 required，
    塞 null 反而过不了 schema）。"""
    obj = build_ask("标题", "正文", ["A", "B"])
    assert "recommend" not in obj
    assert "about" not in obj
    assert "key" not in obj


# ─── ask：阴性对照（参数层，各出一条 ValueError）──────────────────────


def test_build_ask_rejects_six_options() -> None:
    """6 个 options ⇒ 拒（契约最多 5 个）。"""
    with pytest.raises(ValueError, match="options"):
        build_ask("标题", "正文", ["A", "B", "C", "D", "E", "F"])


def test_build_ask_rejects_single_option() -> None:
    """1 个 option ⇒ 拒（契约至少 2 个 —— 单选没有"选项"可言）。"""
    with pytest.raises(ValueError, match="options"):
        build_ask("标题", "正文", ["A"])


def test_build_ask_rejects_empty_title() -> None:
    """空 title ⇒ 拒。"""
    with pytest.raises(ValueError, match="title"):
        build_ask("", "正文", ["A", "B"])


def test_build_ask_rejects_whitespace_only_text() -> None:
    """全空白 text ⇒ 拒（长度够但没有实质内容）。"""
    with pytest.raises(ValueError, match="text"):
        build_ask("标题", "   \n\t ", ["A", "B"])


def test_build_ask_rejects_recommend_above_limit() -> None:
    """recommend 超上限（3 个 options 却给 recommend=3）⇒ 拒。"""
    with pytest.raises(ValueError, match="recommend"):
        build_ask("标题", "正文", ["A", "B", "C"], recommend=3)


def test_build_ask_rejects_key_101_chars() -> None:
    """key 101 字符 ⇒ 拒（上限 100）。"""
    with pytest.raises(ValueError, match="key"):
        build_ask("标题", "正文", ["A", "B"], key="k" * 101)


def test_build_ask_rejects_option_201_chars() -> None:
    """options 元素 201 字符 ⇒ 拒（上限 200）。"""
    with pytest.raises(ValueError, match=r"options\[0\]"):
        build_ask("标题", "正文", ["x" * 201, "B"])


# ─── ask：阴性对照（契约层，证明 validate_ask 不是摆设）──────────────


def test_validate_ask_rejects_extra_key() -> None:
    """多余键 ⇒ 契约 `additionalProperties:false` 拒（`build_ask` 造不出来，
    只能手搓 dict ⇒ 这一层专门拦这条路）。"""
    obj = build_ask("标题", "正文", ["A", "B"])
    obj["多余键"] = 1
    with pytest.raises(ValidationError):
        validate_ask(obj)


def test_validate_ask_rejects_missing_required_key() -> None:
    """缺 required 键（删掉 text）⇒ 契约拒 —— **阴性对照：删一个必填字段就变红**。"""
    obj = build_ask("标题", "正文", ["A", "B"])
    del obj["text"]
    with pytest.raises(ValidationError):
        validate_ask(obj)


# ─── card：形状 ───────────────────────────────────────────────────────


def make_ask_card(**overrides) -> Card:
    """造一张默认的 ask 卡（open 态、没作答）。"""
    base = {
        "id": 1,
        "version": 1,
        "kind": "ask",
        "state": "open",
        "title": "标题",
        "text": "正文",
        "options": ["A", "B"],
    }
    base.update(overrides)
    return Card(**base)


def test_card_to_dict_matches_contract() -> None:
    """`Card.to_dict()` ⇒ 过 `$defs/card`（14 个键全在）。"""
    card = make_ask_card(ref="ref-1", recommend=1, link="http://x")
    payload = card.to_dict()
    assert len(payload) == 14
    validate_card(payload)


def test_card_to_dict_gives_all_nullable_keys_as_none() -> None:
    """可空的键**必须显式出现**（值为 None）—— 契约 14 个字段全 required，
    少一个键 schema 就红。"""
    payload = make_ask_card().to_dict()
    for key in ("ref", "recommend", "choice", "answer", "by", "result", "link"):
        assert key in payload
        assert payload[key] is None


@pytest.mark.parametrize("count", [2, 3, 4, 5])
def test_ask_card_options_count_in_range(count: int) -> None:
    """ask 卡的 options 2–5 个都合法（契约 `oneOf` 的 ask 分支）。"""
    card = make_ask_card(options=["o"] * count)
    validate_card(card.to_dict())


def test_ask_card_options_out_of_range_rejected() -> None:
    """ask 卡的 options 6 个 ⇒ 构造时就拒。"""
    with pytest.raises(ValueError, match="options"):
        make_ask_card(options=["o"] * 6)


def test_card_id_and_version_must_be_positive() -> None:
    """id / version 必须 ≥1（契约 `minimum: 1`）。"""
    with pytest.raises(ValueError, match="id"):
        make_ask_card(id=0)
    with pytest.raises(ValueError, match="version"):
        make_ask_card(version=0)


# ─── card：状态机 ─────────────────────────────────────────────────────


def test_terminal_states_are_done_and_closed() -> None:
    """终态集合必须正好是 `{done, closed}` —— 这条守着「终态不许再变」那条
    **显式检查**（否则它只靠迁移表兜着，自身失效时没人会发现）。"""
    assert set(TERMINAL_STATES) == {"done", "closed"}


def test_open_to_decided_with_choice_allowed() -> None:
    """ask 卡 `open → decided`（已有 choice）⇒ 通过。"""
    card = make_ask_card(choice=0)
    new = card.transition_to("decided")
    assert new.state == "decided"
    assert card.state == "open"  # 旧卡不动（返回新实例）
    validate_card(new.to_dict())


def test_open_to_decided_with_answer_allowed() -> None:
    """ask 卡 `open → decided`（已有 answer）⇒ 通过。"""
    card = make_ask_card(answer="同意")
    assert card.transition_to("decided").state == "decided"


def test_open_to_decided_without_answer_rejected() -> None:
    """ask 卡 `open → decided` 但**没有** choice/answer ⇒ 拒。"""
    card = make_ask_card()
    with pytest.raises(IllegalCardTransition, match="open"):
        card.transition_to("decided")


def test_decided_to_done_allowed() -> None:
    """ask 卡 `decided → done` ⇒ 通过。"""
    card = make_ask_card(choice=1, state="decided")
    assert card.transition_to("done").state == "done"


def test_done_to_closed_rejected() -> None:
    """`done` 是终态 ⇒ 再迁（哪怕迁到别的终态）拒。"""
    card = make_ask_card(choice=1, state="done")
    with pytest.raises(IllegalCardTransition, match="done"):
        card.transition_to("closed")


def test_closed_to_done_rejected() -> None:
    """`closed` 也是终态 ⇒ 再迁拒。"""
    card = make_ask_card(choice=1, state="closed")
    with pytest.raises(IllegalCardTransition, match="closed"):
        card.transition_to("done")


def test_notice_open_to_closed_allowed() -> None:
    """notice 卡 `open → closed` ⇒ 通过。"""
    card = Card(id=2, version=1, kind="notice", title="通知", text="正文")
    new = card.transition_to("closed")
    assert new.state == "closed"
    validate_card(new.to_dict())


def test_notice_open_to_decided_rejected() -> None:
    """notice 卡 `open → decided` ⇒ 拒（通知没有"决定"这一步）。"""
    card = Card(id=3, version=1, kind="notice", title="通知", text="正文")
    with pytest.raises(IllegalCardTransition, match="notice"):
        card.transition_to("decided")


def test_ask_open_to_closed_rejected() -> None:
    """ask 卡 `open → closed` ⇒ 拒（ask 有问必答，不能不答就关）。"""
    card = make_ask_card()
    with pytest.raises(IllegalCardTransition, match="closed"):
        card.transition_to("closed")


def test_illegal_transition_message_carries_from_and_to() -> None:
    """异常消息必须带 from / to（否则排查时不知道是哪一步越界）。"""
    card = make_ask_card()
    with pytest.raises(IllegalCardTransition) as excinfo:
        card.transition_to("closed")
    message = str(excinfo.value)
    assert "open" in message
    assert "closed" in message
    assert excinfo.value.from_state == "open"
    assert excinfo.value.to_state == "closed"


# ─── card：阴性对照（契约层）──────────────────────────────────────────


def test_validate_card_rejects_missing_required_key() -> None:
    """缺 required 键（删掉 state）⇒ 契约拒 —— **阴性对照：删一个必填字段就变红**。"""
    payload = make_ask_card().to_dict()
    del payload["state"]
    with pytest.raises(ValidationError):
        validate_card(payload)
