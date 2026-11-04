"""审批契约层 —— ask（问）与 card（卡）、拦截词表与事项级双库。

**真源**：`vendor/autoloop-contract/schema.json` 的 `$defs/ask` / `$defs/card` /
`$defs/context-answer` / `$defs/context-decided`
（read-only 冻结件，本包**一个字都不改**）。

* `ask.build_ask` —— 造一个合法的 ask 对象（参数层先拒，给中文原因）。
* `ask.validate_ask` —— 照 `$defs/ask` 校一个（手搓 dict 的闸门）。
* `card.Card` —— 一张卡（14 字段 + 状态机）。
* `card.validate_card` —— 照 `$defs/card` 校一个。
* `interception.needs_ask` —— **拦截判定的唯一入口**（这活要不要先问一句）。
* `context.ContextStore` —— 事项级双库（一事项一 JSONL，append-only）。

**为什么分几个模块**：ask 是「问的内容」，card 是「问在流程里的那一格状态」，
interception 是「要不要问」，context 是「问过之后的事记录」——
形状不同、生命周期不同 ⇒ 不混在一个文件里。
"""

from __future__ import annotations

from .ask import (
    MAX_ABOUT,
    MAX_KEY,
    MAX_OPTION,
    MAX_OPTIONS,
    MAX_TEXT,
    MAX_TITLE,
    MIN_OPTIONS,
    OPTIONAL_KEYS,
    REQUIRED_KEYS,
    build_ask,
    validate_ask,
)
from .card import (
    ALLOWED_TRANSITIONS,
    CARD_FIELDS,
    KINDS,
    STATES,
    TERMINAL_STATES,
    Card,
    IllegalCardTransition,
    validate_card,
)
from .context import (
    ANSWER_FIELDS,
    DECIDED_FIELDS,
    ITEM_ID_PATTERN,
    ContextContractError,
    ContextStore,
)
from .interception import ASK_FIRST, needs_ask

__all__ = [
    # ask
    "build_ask",
    "validate_ask",
    "REQUIRED_KEYS",
    "OPTIONAL_KEYS",
    "MIN_OPTIONS",
    "MAX_OPTIONS",
    "MAX_TITLE",
    "MAX_TEXT",
    "MAX_OPTION",
    "MAX_ABOUT",
    "MAX_KEY",
    # card
    "Card",
    "IllegalCardTransition",
    "validate_card",
    "CARD_FIELDS",
    "KINDS",
    "STATES",
    "TERMINAL_STATES",
    "ALLOWED_TRANSITIONS",
    # interception
    "ASK_FIRST",
    "needs_ask",
    # context
    "ContextStore",
    "ContextContractError",
    "ANSWER_FIELDS",
    "DECIDED_FIELDS",
    "ITEM_ID_PATTERN",
]
