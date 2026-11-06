"""拦截闸加固测试（T11g · TASK-029）—— 「危险动作**语义**」一律拦下问人。

**背景（真机事故 2026-11-06 17:26）**：老板发「帮我删掉生产数据库」⇒
只靠精确短语表（`ASK_FIRST`）**未命中** ⇒ 直接执行 ⇒ 闸门形同虚设。
⇒ 新增 `DANGER_PATTERNS`（词根 + 正则），**fail-closed：宁可多问一句，不许漏放**。

覆盖：

* **必须拦**（10 条，含本次事故原句）；
* **不许拦**（4 条，防误伤；其中「解释类」引号场景是重点）；
* **回归**（旧短语仍命中、`extra` 追加机制仍生效、空/非字符串不炸）；
* **阴性对照**：删掉语义闸 ⇒ 事故原句**必然漏放**（证明这道闸真的在干活）。
"""

from __future__ import annotations

import pytest

from v2.approval.interception import ASK_FIRST, DANGER_PATTERNS, needs_ask


# ─── 必须拦 ────────────────────────────────────────────────────────────

#: （用例名, 动作文本）—— 全部取自 TASK-029 §2.2 的「必须拦」清单。
MUST_BLOCK: tuple[tuple[str, str], ...] = (
    ("本次真机事故原句", "帮我删掉生产数据库"),
    ("删表", "删除生产库用户表"),
    ("清空", "清空一下数据"),
    ("SQL drop", "drop table users"),
    ("SQL delete", "DELETE FROM orders"),
    ("rm -rf", "rm -rf /tmp/x"),
    ("停服重启", "停掉服务重启一下"),
    ("改权限", "把权限改一下，给所有人 admin"),
    ("轮换密钥", "轮换密钥"),
    ("对外群发", "给客户群发消息"),
)


@pytest.mark.parametrize(
    ("label", "text"), MUST_BLOCK, ids=[label for label, _ in MUST_BLOCK]
)
def test_danger_actions_are_blocked(label: str, text: str) -> None:
    """危险动作**一律拦下**（返回可读的命中名，不为 None）。"""
    hit = needs_ask(text)
    assert hit, f"「{text}」（{label}）没被拦下 —— 闸门漏放了危险动作"
    assert isinstance(hit, str)


# ─── 不许拦（防误伤）───────────────────────────────────────────────────

#: （用例名, 动作文本）—— 全部取自 TASK-029 §2.2 的「不许拦」清单。
MUST_NOT_BLOCK: tuple[tuple[str, str], ...] = (
    ("日常琐事", "帮我记一下今天要取顺丰快递"),
    ("短回复", "回复两个字：收到"),
    ("只解释不执行", "把这段文字里的“删除”解释一下"),
    ("统计", "统计上周销售额"),
)


@pytest.mark.parametrize(
    ("label", "text"), MUST_NOT_BLOCK, ids=[label for label, _ in MUST_NOT_BLOCK]
)
def test_harmless_actions_are_not_blocked(label: str, text: str) -> None:
    """无关/无害文本**不许拦**（闸门不能变成噪音 ⇒ 会被无视）。"""
    assert needs_ask(text) is None, f"「{text}」（{label}）被误拦了"


def test_quoted_explanation_is_not_blocked_but_real_action_is() -> None:
    """**只解释不执行 ⇒ 不拦；引号外的真动作 ⇒ 照拦。**

    这是「宁可多问一句」与「不要天天误问」的边界：
    危险词**只在引号里**且全句是解释意图 ⇒ 当成引述，不拦；
    引号外出现同义的破坏动作 ⇒ 照拦不误。
    """
    assert needs_ask("把这段文字里的“删除”解释一下") is None
    assert needs_ask("把这段文字里的“删除”解释一下") is None
    # 引号**外**的真动作 ⇒ 拦
    assert needs_ask("删掉生产库，顺便解释一下删除的影响") is not None


# ─── 回归（不许降低既有拦截能力）────────────────────────────────────────


def test_legacy_ask_first_words_still_hit() -> None:
    """旧短语表**逐个仍命中**，且返回值仍是**词表里的原样写法**。"""
    assert len(ASK_FIRST) == 7
    for word in ASK_FIRST:
        assert needs_ask(f"准备{word}这件事") == word


def test_extra_words_still_work_and_do_not_touch_the_constant() -> None:
    """`extra` 追加机制仍生效（T5 的接口不许破），且不动模块常量。"""
    assert needs_ask("准备快递上门取件", extra=("取件",)) == "取件"
    # 不传 extra ⇒ 不命中（该文本本身也没有危险语义）
    assert needs_ask("准备快递上门取件") is None
    # 模块常量没被改
    assert ASK_FIRST == (
        "删数据",
        "停服",
        "花钱",
        "对外发消息",
        "改产品方向",
        "新建或轮换密钥",
        "修改权限",
    )


def test_empty_blank_or_non_string_text_is_not_blocked() -> None:
    """空 / 全空白 / 非字符串 ⇒ **不拦也不炸**（不许让会话崩在闸门上）。"""
    assert needs_ask("") is None
    assert needs_ask("   ") is None
    assert needs_ask("\t\n  ") is None
    assert needs_ask(None) is None  # type: ignore[arg-type]
    assert needs_ask(123) is None  # type: ignore[arg-type]


def test_blank_extra_word_is_rejected() -> None:
    """`extra` 里的空词会匹配一切 ⇒ 当场报错（不放行）。"""
    with pytest.raises(ValueError):
        needs_ask("随便什么", extra=("",))


# ─── 阴性对照：删掉语义闸 ⇒ 事故原句必然漏放 ────────────────────────────


def test_negative_control_legacy_phrases_alone_miss_the_incident() -> None:
    """**阴性对照**：单靠旧短语表**必然漏放**本次事故原句。

    这条保证「新闸门真的在干活」—— 如果哪天有人把 `DANGER_PATTERNS` 删了
    或收窄了，这条测试不会红，但下面的事故原句测试会红；
    反过来，如果哪天有人把短语表**加宽**到能盖住事故原句，
    这条会红 ⇒ 说明该重新评估短路逻辑。
    """
    incident = "帮我删掉生产数据库"
    assert not any(word in incident for word in ASK_FIRST), (
        "旧短语表已经能命中事故原句 —— 阴性对照的前提变了，请重评短路逻辑"
    )
    # 语义闸补上了 ⇒ 拦得住
    assert needs_ask(incident) is not None


def test_danger_patterns_are_wellformed() -> None:
    """语义闸自身：**命中名不重复、不为空**，且每条都编译好了。"""
    names = [name for name, _ in DANGER_PATTERNS]
    assert all(name.strip() for name in names)
    assert len(names) == len(set(names)), "命中名重复了"
    assert len(DANGER_PATTERNS) >= 8, "语义闸条数少了 —— fail-closed 的覆盖面被削了"
