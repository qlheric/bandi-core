"""card 契约层 —— 形状照 autoloop 契约 `$defs/card`（read-only 冻结件）。

真源：`vendor/autoloop-contract/schema.json` 的 `$defs/card`。本模块**不发明字段**。

**契约的 14 个字段全是 required**（可空的必须**显式写 null**，不能缺键）：

```
id version kind state title text options ref recommend choice answer by result link
```

`to_dict()` 因此**永远给满 14 个键** —— 可空的写 `None`（JSON 里是 `null`）。

**状态机**（本模块加的**语义**，契约里没有 —— 契约只管形状）：

| kind | 允许的迁移 |
|---|---|
| `ask` | `open → decided`（**必须**先有 `choice` 或 `answer` 非 None）、`decided → done`、`decided → closed` |
| `notice` | `open → closed` |

* 终态 `done` / `closed` **不许再变**。
* `ask` 的 `open → closed` **不合法**（ask 有问必答，不能不答就关）。
* `notice` 的 `open → decided` / `open → done` **不合法**（通知没有"决定"这一步）。
* 非法迁移 ⇒ `IllegalCardTransition`，消息带 `from` / `to`。

**为什么 `transition_to` 返回新实例而不是原地改**：卡片是**共享状态**，
原地改会让「谁改了这张卡」无处可查、也让并发写没法防。
返回新实例 ⇒ 旧卡不变、新卡是新状态 ⇒ 调用方自己决定要不要替换。
（`Card` 因此是 `frozen=True` 的 dataclass。）
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
AUTOLOOP_SCHEMA_PATH = REPO_ROOT / "vendor" / "autoloop-contract" / "schema.json"

#: 契约里的 kind 枚举。
KINDS: tuple[str, ...] = ("ask", "notice")

#: 契约里的 state 枚举。
STATES: tuple[str, ...] = ("open", "decided", "done", "closed")

#: 终态 —— 不可再迁移。
TERMINAL_STATES: frozenset[str] = frozenset({"done", "closed"})

#: 契约 `$defs/card` 的 14 个字段（顺序 = `to_dict()` 的键序）。
CARD_FIELDS: tuple[str, ...] = (
    "id",
    "version",
    "kind",
    "state",
    "title",
    "text",
    "options",
    "ref",
    "recommend",
    "choice",
    "answer",
    "by",
    "result",
    "link",
)

#: 迁移表：`{(kind, from_state): 允许的 to_state 集合}`。
ALLOWED_TRANSITIONS: dict[tuple[str, str], frozenset[str]] = {
    ("ask", "open"): frozenset({"decided"}),
    ("ask", "decided"): frozenset({"done", "closed"}),
    ("notice", "open"): frozenset({"closed"}),
}


class IllegalCardTransition(ValueError):
    """非法状态迁移 —— 消息带 `from` / `to`（以及 kind）。

    继承 `ValueError`：调用方若只关心「参数/状态不合法」，一个 `except ValueError`
    就能兜住（测试里也常这么写）。
    """

    def __init__(self, kind: str, from_state: str, to_state: str, reason: str = "") -> None:
        self.kind = kind
        self.from_state = from_state
        self.to_state = to_state
        self.reason = reason
        message = f"非法的卡片状态迁移：kind={kind} {from_state} → {to_state}"
        if reason:
            message += f"（{reason}）"
        super().__init__(message)


def _load_json(path: Path) -> dict[str, Any]:
    """读契约文件（可能带 BOM ⇒ 一律 utf-8-sig）。"""
    return json.loads(path.read_text(encoding="utf-8-sig"))


@lru_cache(maxsize=1)
def _card_validator() -> Draft202012Validator:
    """`$defs/card` 的可执行校验器（契约根节点无顶层 `$ref` ⇒ 必须显式 ref）。"""
    schema = _load_json(AUTOLOOP_SCHEMA_PATH)
    sub_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": "#/$defs/card",
    }
    Draft202012Validator.check_schema(sub_schema)
    return Draft202012Validator(sub_schema)


@dataclass(frozen=True)
class Card:
    """一张审批卡（契约 `$defs/card` 的形状 + 本模块的状态机）。

    **14 个字段全部必填**（契约 `required`）—— 可空的字段用 `None` 表示，
    `to_dict()` 会显式写成 `null`。
    """

    id: int
    version: int
    kind: str
    state: str = "open"
    title: str = ""
    text: str = ""
    options: Sequence[str] = field(default_factory=list)
    ref: str | None = None
    recommend: int | None = None
    choice: int | None = None
    answer: str | None = None
    by: str | None = None
    result: str | None = None
    link: str | None = None

    def __post_init__(self) -> None:
        """构造即自检（形状层面的硬约束，**不合法直接抛 `ValueError`**）。

        这些是契约里写死的：id/version ≥1、kind/state 在枚举内、
        `kind="ask"` 时 options 2–5 个（契约 `oneOf` 的 ask 分支）、
        `recommend`/`choice` 为 null 或 ≥0 的整数、其余字段类型对得上。

        **只校契约写死的** —— 契约没管的（例如 `recommend` 与 options 个数的
        绑定，那是 `$defs/ask` 的 `oneOf` 才管的事）**不在这里加码**，
        免得本模块比契约更严、把契约合法的卡片也拒了。
        """
        if not isinstance(self.id, int) or isinstance(self.id, bool) or self.id < 1:
            raise ValueError(f"Card.id 必须是 >=1 的 int，实际 {self.id!r}")
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise ValueError(f"Card.version 必须是 >=1 的 int，实际 {self.version!r}")
        if self.kind not in KINDS:
            raise ValueError(f"Card.kind 必须是 {KINDS} 之一，实际 {self.kind!r}")
        if self.state not in STATES:
            raise ValueError(f"Card.state 必须是 {STATES} 之一，实际 {self.state!r}")
        options = list(self.options)
        for index, item in enumerate(options):
            if not isinstance(item, str):
                raise ValueError(
                    f"Card.options[{index}] 必须是 str，实际 {type(item).__name__}"
                )
        if self.kind == "ask" and not (2 <= len(options) <= 5):
            raise ValueError(
                f"kind='ask' 的卡片 options 必须 2–5 个，实际 {len(options)} 个"
            )
        for name in ("recommend", "choice"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"Card.{name} 必须是 None 或 >=0 的 int，实际 {value!r}")
        for name in ("title", "text"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise ValueError(f"Card.{name} 必须是 str，实际 {type(value).__name__}")
        for name in ("ref", "answer", "by", "result", "link"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"Card.{name} 必须是 str 或 None，实际 {type(value).__name__}")

    def to_dict(self) -> dict[str, Any]:
        """完整 dict：**14 个键全给**（可空的写 `None`，JSON 里是 `null`）。

        契约 `required` 了全部 14 个 ⇒ **不能省略可空键**
    （少一个键 schema 就红）。
        """
        return {
            "id": self.id,
            "version": self.version,
            "kind": self.kind,
            "state": self.state,
            "title": self.title,
            "text": self.text,
            "options": list(self.options),
            "ref": self.ref,
            "recommend": self.recommend,
            "choice": self.choice,
            "answer": self.answer,
            "by": self.by,
            "result": self.result,
            "link": self.link,
        }

    def transition_to(self, new_state: str) -> "Card":
        """迁移到 `new_state`，**返回新实例**（旧卡不动）。

        非法迁移 ⇒ `IllegalCardTransition`（消息带 from/to）。

        额外的两条业务约束：

        * `ask` 的 `open → decided` **必须**已有 `choice` 或 `answer` 非 None
          （没作答就"已决定"是自相矛盾的）；
        * 终态（`done` / `closed`）不许再迁。
        """
        if new_state not in STATES:
            raise IllegalCardTransition(
                self.kind,
                self.state,
                str(new_state),
                f"目标状态不在契约枚举 {STATES} 内",
            )
        if self.state in TERMINAL_STATES:
            raise IllegalCardTransition(
                self.kind,
                self.state,
                new_state,
                f"{self.state} 是终态，不许再变",
            )

        allowed = ALLOWED_TRANSITIONS.get((self.kind, self.state), frozenset())
        if new_state not in allowed:
            raise IllegalCardTransition(
                self.kind,
                self.state,
                new_state,
                f"kind={self.kind} 不允许这一步（允许的目标：{sorted(allowed) or '无'}）",
            )

        if self.kind == "ask" and self.state == "open" and new_state == "decided":
            if self.choice is None and self.answer is None:
                raise IllegalCardTransition(
                    self.kind,
                    self.state,
                    new_state,
                    "ask 卡转 decided 前必须先有 choice 或 answer",
                )

        return replace(self, state=new_state)


def validate_card(obj: Mapping[str, Any]) -> None:
    """照契约 `$defs/card` 校一个卡片对象；**不合法就抛 `jsonschema.ValidationError`**。

    这一层是给「手搓 dict / 反序列化出来的对象」走的闸门 ——
    `Card` 构造时已自检过，但绕过它进来的数据没被校过。

    校的是「14 个键全 required」（少一个就红）+ `kind="ask"` 时 options 2–5。
    """
    _card_validator().validate(dict(obj))
