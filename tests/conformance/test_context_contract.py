"""拦截词表 + 事项级双库测试（T4b-1b · TASK-006b）。

真源：`vendor/autoloop-contract/schema.json` 的 `$defs/context-answer` /
`$defs/context-decided`，以及 `rules.ts` 的默认 `ASK_FIRST`
（read-only 冻结件 —— 本文件**不修改**契约，只拿它当标尺）。

覆盖：

* **needs_ask**：七类词逐个命中、英文大小写变体、无关文本 ⇒ None、
  空串/全空白 ⇒ None、`extra` 追加命中、`extra` 不改模块常量。
* **ContextStore**：三种 kind 各写一条 ⇒ 顺序对；answer/decided 过契约；
  **阴性对照**：answer 缺字段 ⇒ 抛错、decided 的 choice 允许 None、
  非法 item_id（含 `..`、`/`、超长）⇒ ValueError（目录穿越防线）。
* **append-only**：同一 item_id 写两次 ⇒ 文件 2 行（不覆盖）。
* **落盘可读**：重开新实例 `load()` 内容不变。

（T11g 起：`needs_ask` 加了语义闸 `DANGER_PATTERNS`，
语义闸的测试在 `tests/conformance/test_interception.py`；
本文件里的「短语闸」用例保持原样，只把 `extra` 那条的样例词
从「上线」换成语义闸管不到的中性词 —— 详见该用例的 docstring。）
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from v2.approval import (
    ANSWER_FIELDS,
    ASK_FIRST,
    DECIDED_FIELDS,
    ContextContractError,
    ContextStore,
    needs_ask,
)

CONTRACT_PATH = Path("vendor/autoloop-contract/schema.json")


# ─── needs_ask ─────────────────────────────────────────────────────────


def test_needs_ask_hits_every_one_of_the_seven_default_words() -> None:
    """七类中文项**逐个**都能命中（返回命中的词本身）。"""
    assert len(ASK_FIRST) == 7
    for word in ASK_FIRST:
        hit = needs_ask(f"准备{word}这件事")
        assert hit == word, f"{word!r} 没命中（实际 {hit!r}）"


def test_needs_ask_is_case_insensitive_for_latin_words() -> None:
    """英文词大小写不敏感（`extra` 里常有英文）。"""
    assert needs_ask("准备 Deploy 上线", extra=("deploy",)) == "deploy"
    assert needs_ask("准备 DEPLOY 上线", extra=("deploy",)) == "deploy"
    assert needs_ask("准备 Deploy 上线", extra=("DEPLOY",)) == "DEPLOY"


def test_needs_ask_returns_none_for_unrelated_text() -> None:
    """无关文本 ⇒ None。"""
    assert needs_ask("读一下这个配置文件") is None
    assert needs_ask("跑一遍单元测试") is None


def test_needs_ask_returns_none_for_empty_or_blank_text() -> None:
    """空串 / 全空白 ⇒ None（没活干 ⇒ 没什么可拦的）。"""
    assert needs_ask("") is None
    assert needs_ask("   ") is None
    assert needs_ask("\t\n  ") is None


def test_needs_ask_extra_adds_words_without_touching_the_constant() -> None:
    """`extra` 追加命中；且**模块常量不变**。

    （T11g 起，样例不再用「上线」——「上线」已属语义闸的「对外发布」，
    不传 `extra` 也会被拦。这条断言的是 **`extra` 机制本身**，
    故改用语义闸管不到的中性词「取件」。）
    """
    assert needs_ask("准备快递上门取件", extra=("取件",)) == "取件"
    # `extra` 里的词不在默认词表 ⇒ 不传 extra 时不该命中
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


def test_needs_ask_rejects_blank_extra_word() -> None:
    """`extra` 里的空词会匹配一切 ⇒ 当场报错（不放行）。"""
    with pytest.raises(ValueError):
        needs_ask("随便什么", extra=("",))


# ─── ContextStore：三种 kind ───────────────────────────────────────────


@pytest.fixture()
def store(tmp_path: Path) -> ContextStore:
    """一个落在 tmp_path 上的空库。"""
    return ContextStore(tmp_path)


def _answer_kwargs(**overrides: object) -> dict:
    """一份合法的 answer 参数（测试里按需覆盖某个字段）。"""
    kwargs: dict = {
        "card": 1,
        "title": "要删数据吗？",
        "options": ["删", "不删"],
        "choice": 0,
        "text": None,
        "about": "清理测试表",
        "by": "老大",
        "at": "2026-11-05T10:01:00Z",
    }
    kwargs.update(overrides)
    return kwargs


def _decided_kwargs(**overrides: object) -> dict:
    """一份合法的 decided 参数。"""
    kwargs: dict = {
        "card": 1,
        "title": "要删数据吗？",
        "choice": "删",
        "at": "2026-11-05T10:02:00Z",
    }
    kwargs.update(overrides)
    return kwargs


def test_store_writes_three_kinds_and_loads_them_in_order(store: ContextStore) -> None:
    """event / answer / decided 各一条 ⇒ load() 三条且**顺序对**。"""
    store.append_event("item-1", {"action": "删数据"}, at="2026-11-05T10:00:00Z")
    store.append_answer("item-1", **_answer_kwargs())
    store.append_decided("item-1", **_decided_kwargs())

    records = store.load("item-1")
    assert [r["kind"] for r in records] == ["event", "answer", "decided"]
    assert records[0]["at"] == "2026-11-05T10:00:00Z"
    assert records[0]["payload"] == {"action": "删数据"}
    assert records[2]["choice"] == "删"


def test_store_answer_and_decided_pass_their_contract(store: ContextStore) -> None:
    """answer / decided 落盘后**过契约**（`$defs` 的 required 全给）。"""
    store.append_answer("item-1", **_answer_kwargs())
    store.append_decided("item-1", **_decided_kwargs())
    records = store.load("item-1")
    answer, decided = records[0], records[1]

    # required 全在
    for key in ANSWER_FIELDS:
        assert key in answer, f"answer 缺 {key}"
    for key in DECIDED_FIELDS:
        assert key in decided, f"decided 缺 {key}"

    # 拿契约真源校一遍（read-only 冻结件）
    schema = json.loads(CONTRACT_PATH.read_text(encoding="utf-8-sig"))
    for def_name, obj in (
        ("context-answer", answer),
        ("context-decided", decided),
    ):
        sub = {
            "$schema": schema["$schema"],
            "$defs": schema["$defs"],
            "$ref": f"#/$defs/{def_name}",
        }
        Draft202012Validator(sub).validate(obj)


def test_store_answer_missing_field_raises(store: ContextStore) -> None:
    """**阴性对照**：answer 缺 `about` ⇒ 抛错（点名缺哪个字段）。"""
    kwargs = _answer_kwargs()
    del kwargs["about"]
    with pytest.raises((TypeError, ValueError)) as excinfo:
        store.append_answer("item-1", **kwargs)
    assert "about" in str(excinfo.value)


def test_store_answer_with_contract_violation_raises(store: ContextStore) -> None:
    """**阴性对照**：answer 的 card=0（契约要求 ≥1）⇒ 抛错。"""
    with pytest.raises((TypeError, ValueError)) as excinfo:
        store.append_answer("item-1", **_answer_kwargs(card=0))
    assert isinstance(excinfo.value, ContextContractError)


def test_store_decided_with_contract_violation_raises(store: ContextStore) -> None:
    """**阴性对照**：decided 的 card=0（契约要求 ≥1）⇒ 抛错（decided 也校契约）。"""
    with pytest.raises((TypeError, ValueError)) as excinfo:
        store.append_decided("item-1", **_decided_kwargs(card=0))
    assert isinstance(excinfo.value, ContextContractError)


def test_store_decided_allows_none_choice(store: ContextStore) -> None:
    """decided 的 `choice` **允许 None**（契约里就是 ["string","null"]）。"""
    store.append_decided("item-1", **_decided_kwargs(choice=None))
    record = store.load("item-1")[0]
    assert record["choice"] is None
    assert record["kind"] == "decided"


def test_store_is_append_only_two_writes_make_two_lines(tmp_path: Path) -> None:
    """**append-only**：同一 item_id 写两次 ⇒ 文件 2 行（不覆盖）。"""
    store = ContextStore(tmp_path)
    store.append_event("item-1", {"n": 1}, at="t0")
    store.append_event("item-1", {"n": 2}, at="t1")

    paths = list(tmp_path.glob("item-1*.jsonl"))
    assert len(paths) == 1
    lines = [
        ln for ln in paths[0].read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    assert len(lines) == 2
    assert [json.loads(ln)["payload"]["n"] for ln in lines] == [1, 2]


@pytest.mark.parametrize(
    "bad_id",
    [
        "../escape",  # 目录穿越（字符集放行 `..` ⇒ 必须显式拒）
        "..",
        "a/b",  # 目录分隔符
        "a\\b",
        "",
        "x" * 129,  # 超长（上限 128）
        "含中文",  # 非法字符
    ],
)
def test_store_rejects_illegal_item_id(store: ContextStore, bad_id: str) -> None:
    """**阴性对照**：非法 item_id ⇒ ValueError（目录穿越防线）。"""
    with pytest.raises(ValueError):
        store.append_event(bad_id, {"n": 1}, at="t0")
    with pytest.raises(ValueError):
        store.load(bad_id)


def test_store_rejects_illegal_item_id_without_escaping_base_dir(
    tmp_path: Path,
) -> None:
    """**阴性对照**：穿越型 id 一个字节都不许写到 base_dir 外面。"""
    base = tmp_path / "base"
    store = ContextStore(base)
    with pytest.raises(ValueError):
        store.append_event("../escape", {"n": 1}, at="t0")
    assert not (tmp_path / "escape.jsonl").exists()
    assert not (tmp_path / "..jsonl").exists()


def test_store_reload_from_new_instance_gives_same_content(tmp_path: Path) -> None:
    """**落盘可读**：重开一个新实例，`load()` 内容不变。"""
    first = ContextStore(tmp_path)
    first.append_event("item-1", {"n": 1}, at="t0")
    first.append_answer("item-1", **_answer_kwargs())
    before = first.load("item-1")

    second = ContextStore(tmp_path)  # 新实例
    after = second.load("item-1")
    assert after == before
    assert len(after) == 2


def test_store_load_missing_item_returns_empty_list(store: ContextStore) -> None:
    """文件不存在 ⇒ []（不是错）。"""
    assert store.load("never-existed") == []


def test_store_event_requires_non_empty_at(store: ContextStore) -> None:
    """**阴性对照**：event 的 `at` 必填且不许空。"""
    with pytest.raises(ValueError):
        store.append_event("item-1", {"n": 1}, at="")
