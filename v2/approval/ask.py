"""ask 契约层 —— 形状照 autoloop 契约 `$defs/ask`（read-only 冻结件）。

真源：`vendor/autoloop-contract/schema.json` 的 `$defs/ask`。本模块**不发明字段**。

**两道关，顺序有意义**：

1. **参数层先拒**（`build_ask`）：类型、长度、取值范围、互相约束
   （`recommend` 不得超过 `options` 个数）—— 错误消息要说清「哪个参数、为什么」，
   让人一眼能改；**不等 schema 来报**。
2. **契约层再校**（`validate_ask`）：照 `$defs/ask` 的 `required` /
   `additionalProperties:false` / `oneOf`（绑定 options 长度与 recommend 上限）
   校一遍 —— 这一层专门抓「绕过 `build_ask` 直接塞 dict 进来」的路径。

**为什么两层都要有**：契约里 `recommend` 的 `oneOf` 是按 options 长度分支的
（长 2 ⇒ ≤1；长 3 ⇒ ≤2；…），这类**跨字段约束**用参数层写最直白，
但只写参数层就漏掉了「手搓 dict」这条路；只写 schema 层则报错信息是
JSONPath 噪音，排障体验差。

**长度上限（照抄契约，别自创）**：
title ≤200、text ≤4000、options 元素 ≤200、about ≤4000、key ≤100、options 2–5 个。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
AUTOLOOP_SCHEMA_PATH = REPO_ROOT / "vendor" / "autoloop-contract" / "schema.json"

#: 必填三键（契约 `required`）。
REQUIRED_KEYS: tuple[str, ...] = ("title", "text", "options")

#: 可选三键（契约里可选，缺省**不出现**）。
OPTIONAL_KEYS: tuple[str, ...] = ("recommend", "about", "key")

#: 各字段的长度上限（照抄契约）。
MAX_TITLE = 200
MAX_TEXT = 4000
MAX_OPTION = 200
MAX_ABOUT = 4000
MAX_KEY = 100

#: options 的个数范围（契约 `minItems` / `maxItems`）。
MIN_OPTIONS = 2
MAX_OPTIONS = 5


def _load_json(path: Path) -> dict[str, Any]:
    """读契约文件（可能带 BOM ⇒ 一律 utf-8-sig）。"""
    return json.loads(path.read_text(encoding="utf-8-sig"))


@lru_cache(maxsize=1)
def _ask_validator() -> Draft202012Validator:
    """`$defs/ask` 的可执行校验器。

    契约根节点只有 `$schema` + `$id` + `$defs`（**没有**顶层 `$ref`/`type`）
    ⇒ 直接拿整份文档去校等于什么都不校 ⇒ 显式 `$ref` 到 `$defs/ask`。
    `$defs` 一起带上，是为了将来 `$defs/ask` 里若出现内部 `$ref` 也能解析。
    """
    schema = _load_json(AUTOLOOP_SCHEMA_PATH)
    sub_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": "#/$defs/ask",
    }
    Draft202012Validator.check_schema(sub_schema)
    return Draft202012Validator(sub_schema)


def _check_text(
    value: Any,
    *,
    param: str,
    max_len: int,
    min_len: int = 1,
) -> str:
    """校一个「必须是 str、长度在界内、含非空白」的参数。

    **含非空白**这一条对应契约里的 `pattern: "\\S"` ——
    只看 `minLength` 的话，一个全空格串会「合法」，
    但对人类来说那等于没填。
    """
    if not isinstance(value, str):
        raise ValueError(f"参数 {param} 必须是 str，实际是 {type(value).__name__}")
    if len(value) < min_len:
        raise ValueError(f"参数 {param} 长度至少 {min_len}，实际 {len(value)}")
    if len(value) > max_len:
        raise ValueError(f"参数 {param} 长度最多 {max_len}，实际 {len(value)}")
    if not value.strip():
        raise ValueError(f"参数 {param} 必须含非空白字符（现在是空串或全空白）")
    return value


def build_ask(
    title: str,
    text: str,
    options: Sequence[str],
    *,
    recommend: int | None = None,
    about: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """造一个**合法的** ask 对象（契约 `$defs/ask` 的形状）。

    参数：

    * `title`：str，1–200 字符，必须含非空白。
    * `text`：str，1–4000 字符，必须含非空白。
    * `options`：**2–5** 个 str，每个 1–200 字符、含非空白。
    * `recommend`：None 或 int，`0 <= recommend <= len(options)-1`。
    * `about`：None 或 str ≤4000。
    * `key`：None 或 str ≤100。

    **任何一条不满足 ⇒ `ValueError`**，消息点名是哪个参数、为什么。
    （`recommend` 的上界随 options 个数变，所以必须先校 options。）

    返回 dict **只含必填三键 + 传了的可选键** —— 缺省的可选键**不出现**
    （不塞 `None`），因为契约里它们是可选的，塞 `None` 反而过不了 schema。
    """
    _check_text(title, param="title", max_len=MAX_TITLE)
    _check_text(text, param="text", max_len=MAX_TEXT)

    # options：先看容器，再看个数，最后逐个看元素
    if isinstance(options, (str, bytes)) or not isinstance(options, Sequence):
        raise ValueError(
            f"参数 options 必须是 str 的序列（list/tuple），实际是 {type(options).__name__}"
        )
    options = list(options)
    if len(options) < MIN_OPTIONS or len(options) > MAX_OPTIONS:
        raise ValueError(
            f"参数 options 个数必须 {MIN_OPTIONS}–{MAX_OPTIONS} 个，实际 {len(options)} 个"
        )
    for index, item in enumerate(options):
        _check_text(item, param=f"options[{index}]", max_len=MAX_OPTION)

    if recommend is not None:
        # bool 是 int 的子类 ⇒ 显式拒（True 不该被当成推荐第 1 项）
        if isinstance(recommend, bool) or not isinstance(recommend, int):
            raise ValueError(
                f"参数 recommend 必须是 None 或 int，实际是 {type(recommend).__name__}"
            )
        if recommend < 0 or recommend > len(options) - 1:
            raise ValueError(
                f"参数 recommend 必须在 0–{len(options) - 1} 之间"
                f"（options 有 {len(options)} 个），实际 {recommend}"
            )

    if about is not None:
        if not isinstance(about, str):
            raise ValueError(f"参数 about 必须是 None 或 str，实际是 {type(about).__name__}")
        if len(about) > MAX_ABOUT:
            raise ValueError(f"参数 about 长度最多 {MAX_ABOUT}，实际 {len(about)}")

    if key is not None:
        if not isinstance(key, str):
            raise ValueError(f"参数 key 必须是 None 或 str，实际是 {type(key).__name__}")
        if len(key) > MAX_KEY:
            raise ValueError(f"参数 key 长度最多 {MAX_KEY}，实际 {len(key)}")

    payload: dict[str, Any] = {
        "title": title,
        "text": text,
        "options": list(options),
    }
    if recommend is not None:
        payload["recommend"] = recommend
    if about is not None:
        payload["about"] = about
    if key is not None:
        payload["key"] = key
    return payload


def validate_ask(obj: Mapping[str, Any]) -> None:
    """照契约 `$defs/ask` 校一个 ask 对象；**不合法就抛 `jsonschema.ValidationError`**。

    这一层是给「手搓 dict / 反序列化出来的对象」走的闸门 ——
    `build_ask` 已经校过一遍参数，但绕过它进来的数据没被校过。

    校的是 `additionalProperties:false`（多余键拒）+ `oneOf`
    （options 长度与 recommend 上限的绑定）。
    """
    _ask_validator().validate(dict(obj))
