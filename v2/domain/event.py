"""事件模型 —— 形状照 autoloop 契约 `$defs/event`，**不自己发明字段**。

真源：`vendor/autoloop-contract/schema.json` 的 `$defs/event`（read-only 冻结件）。
本模块做三件事：

1. 把契约的 `$defs/event` 抽成可执行的校验器（用已装的 `jsonschema`）；
2. 在契约字段之外**加三个信封扩展键** `dedup_key` / `group_key` / `m1_run_id`
   —— 这三个键已由点将台契约收编（`vendor/djt-contract/dispatch.schema.json`），
   **不是** V2 私挂的字段；
3. 提供「派单 frontmatter → Event」的适配器。

**为什么信封键要挂到事件上**：点将台三键定义的是「一张派单」的调度身份，
而 V2 的调度器按事件排队（见 `v2/scheduler/queue.py`）。挂在事件上 ⇒ 事件进队列
就自带去重键与并发池归属，不必再回头查派单文件。

**扩展键的处理方式**：契约 `$defs/event` 是 `additionalProperties: false`，
所以校验走「**核心字段按 autoloop 契约校 + 三个信封键按点将台契约校**」两步 ——
**不修改契约文件**（vendor 是只读冻结件，改了就触发漂移门禁）。

**两层严格度**（有意不同，别混）：

* `parse_event` = **线上格式**解析 ⇒ 多余字段**必须拒**
  （对齐契约的 `additionalProperties: false`）。
* `event_from_dispatch` = **派单适配** ⇒ 派单专属字段（`to`/`status`/`due`/
  `window`/`precheck`/`mix`…）进 `extra`，**不参与契约校验**（它们不是事件字段）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
AUTOLOOP_SCHEMA_PATH = REPO_ROOT / "vendor" / "autoloop-contract" / "schema.json"
DISPATCH_SCHEMA_PATH = REPO_ROOT / "vendor" / "djt-contract" / "dispatch.schema.json"

#: 信封扩展三键 —— 权威在点将台契约（`dispatch.schema.json` 的 `properties`）。
ENVELOPE_KEYS: tuple[str, ...] = ("dedup_key", "group_key", "m1_run_id")

#: 契约 `$defs/event` 的核心字段名（`hops` 也是核心字段）。
CORE_KEYS: tuple[str, ...] = (
    "id",
    "type",
    "subject",
    "summary",
    "detail",
    "link",
    "hops",
)


class EventError(ValueError):
    """事件不合法 —— 校验失败时抛，带**可读的原因**（不是裸 jsonschema 报错）。"""


def _load_json(path: Path) -> dict[str, Any]:
    # 点将台/autoloop 的 JSON 可能带 BOM ⇒ 一律 utf-8-sig
    return json.loads(path.read_text(encoding="utf-8-sig"))


@lru_cache(maxsize=1)
def envelope_key_contract() -> dict[str, Any]:
    """从点将台契约里取三个信封键的 schema 片段。"""
    schema = _load_json(DISPATCH_SCHEMA_PATH)
    props = schema.get("properties", {})
    missing = [key for key in ENVELOPE_KEYS if key not in props]
    if missing:
        raise RuntimeError(
            f"点将台契约未声明信封键 {missing}"
            "（2026-11-04 起三键应由点将台契约收编；被删就说明契约回退了）"
        )
    return {key: props[key] for key in ENVELOPE_KEYS}


@lru_cache(maxsize=1)
def event_validator() -> Draft202012Validator:
    """autoloop `$defs/event` 的可执行校验器。

    autoloop 的 `schema.json` 根节点只有 `$id` + `$defs`（无顶层 `$ref`/`type`），
    直接拿整份文档去校等于什么都不校 ⇒ 必须显式 ref 到要验的那个 def。
    """
    schema = _load_json(AUTOLOOP_SCHEMA_PATH)
    sub_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": "#/$defs/event",
    }
    Draft202012Validator.check_schema(sub_schema)
    return Draft202012Validator(sub_schema)


@lru_cache(maxsize=1)
def envelope_validators() -> dict[str, Draft202012Validator]:
    """信封三键的校验器（**每个键一个**，片段取自点将台契约，不是手抄的 pattern）。

    为什么逐键建：点将台契约里 `dedup_key` 的 schema 片段描述的是**这个键的值**
    （`{"type": "string", ...}`），不是「三个键组成的对象」⇒ 拿整个对象去校会
    校成「对象本身必须是字符串」⇒ 永远不报错（**假绿**）。
    """
    return {
        key: Draft202012Validator(fragment)
        for key, fragment in envelope_key_contract().items()
    }


def format_errors(errors: list[Any], *, limit: int = 10) -> str:
    """把 jsonschema 报错整理成**中文可读**的多行文本。"""
    lines: list[str] = []
    for err in errors[:limit]:
        where = "/".join(str(part) for part in err.absolute_path) or "<root>"
        lines.append(f"  - /{where}: {err.message}")
    if len(errors) > limit:
        lines.append(f"  ...（共 {len(errors)} 条，已截断到前 {limit} 条）")
    return "\n".join(lines)


@dataclass(frozen=True)
class Event:
    """一个事件。

    核心字段（`id`/`type`/`subject`/`summary`/`detail`/`link`/`hops`）语义
    **完全照契约**；`hops` 缺省 0（契约允许 0~2^53-1）。
    三个信封键可选（契约已收编）。
    """

    id: str
    type: str
    subject: str | None = None
    summary: str | None = None
    detail: str | None = None
    link: str | None = None
    hops: int = 0
    # ── 信封扩展（点将台契约收编的三键）──
    dedup_key: str | None = None
    group_key: str | None = None
    m1_run_id: str | None = None
    #: 投递来源（`rules.json` 的 `sources` 编号）—— **不在契约里**，
    #: 但 rules 的 `when.source` 路由必需 ⇒ 走信封，不进核心字段校验。
    source: str | None = None
    #: 契约之外、随事件一起携带的附加信息（如派单的 `to`/`due`/`window`）。
    extra: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """完整 dict（核心字段 + 信封键 + source + extra）。"""
        payload: dict[str, Any] = {"id": self.id, "type": self.type}
        for name in ("subject", "summary", "detail", "link"):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        payload["hops"] = self.hops
        for key in ENVELOPE_KEYS:
            value = getattr(self, key)
            if value is not None:
                payload[key] = value
        if self.source is not None:
            payload["source"] = self.source
        if self.extra:
            payload.update(self.extra)
        return payload

    def core_dict(self) -> dict[str, Any]:
        """**只有契约核心字段**（送 `$defs/event` 校验器的那份）。

        注意：`subject` 等可空字段**缺省就不出现**（契约允许缺省），
        但 `hops` 一定出现 —— 契约里它是核心字段，缺省值 0 是合法的。
        """
        payload: dict[str, Any] = {"id": self.id, "type": self.type}
        for name in ("subject", "summary", "detail", "link"):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        payload["hops"] = self.hops
        return payload

    def with_hops(self, hops: int) -> "Event":
        """复制一份并改跳数（不可变 ⇒ 父事件派生时不会污染原事件）。"""
        return Event(
            id=self.id,
            type=self.type,
            subject=self.subject,
            summary=self.summary,
            detail=self.detail,
            link=self.link,
            hops=hops,
            dedup_key=self.dedup_key,
            group_key=self.group_key,
            m1_run_id=self.m1_run_id,
            source=self.source,
            extra=dict(self.extra),
        )

    @property
    def group(self) -> str:
        """并发池归属 —— 有 `group_key` 用它，没有则**不分组**（各自独立调度）。"""
        return self.group_key or ""


def validate_event(event: Event | Mapping[str, Any]) -> None:
    """校验事件的**核心字段 + 信封键**；不合法就抛 `EventError`（带中文原因）。

    `extra` **不参与**校验（它是契约之外的附加信息，见模块 docstring 的「两层严格度」）。
    """
    if isinstance(event, Event):
        core = event.core_dict()
        envelope = {key: getattr(event, key) for key in ENVELOPE_KEYS}
        envelope = {k: v for k, v in envelope.items() if v is not None}
    else:
        payload = dict(event)
        core = {k: v for k, v in payload.items() if k in CORE_KEYS}
        envelope = {k: payload[k] for k in ENVELOPE_KEYS if k in payload}

    errors = list(event_validator().iter_errors(core))
    if errors:
        raise EventError("事件不符合 autoloop $defs/event 契约：\n" + format_errors(errors))

    if envelope:
        for key, value in envelope.items():
            key_errors = list(envelope_validators()[key].iter_errors(value))
            if key_errors:
                raise EventError(
                    f"事件的信封键 {key} 不符合点将台契约：\n" + format_errors(key_errors)
                )


def parse_event(payload: Mapping[str, Any], *, source: str | None = None) -> Event:
    """从 dict 构造并**校验**一个事件（**线上格式，最严**）；不合法就抛 `EventError`。

    * 多余字段**拒**（对齐契约的 `additionalProperties: false`）；
    * `source`（投递来源编号）单独传 —— 它不在 `$defs/event` 里，
      塞进核心字段会被契约拒掉。
    """
    known = set(CORE_KEYS) | set(ENVELOPE_KEYS) | {"source"}
    unknown = sorted(set(payload) - known)
    if unknown:
        raise EventError(
            "事件有多余字段（契约 additionalProperties: false）："
            + "、".join(unknown)
        )

    event = Event(
        id=payload.get("id"),  # type: ignore[arg-type]
        type=payload.get("type"),  # type: ignore[arg-type]
        subject=payload.get("subject"),
        summary=payload.get("summary"),
        detail=payload.get("detail"),
        link=payload.get("link"),
        hops=int(payload.get("hops", 0) or 0),
        dedup_key=payload.get("dedup_key"),
        group_key=payload.get("group_key"),
        m1_run_id=payload.get("m1_run_id"),
        source=source if source is not None else payload.get("source"),
        extra={},
    )
    validate_event(event)
    return event


def event_from_dispatch(
    frontmatter: Mapping[str, Any],
    *,
    source: str | None = None,
    dispatch_id: str | None = None,
) -> Event:
    """**派单 frontmatter（dict）→ Event** 的适配器。

    派单文件（点将台）的 frontmatter 字段与事件字段**不是一套**：

    * 派单有 `to` / `status` / `due` / `window` / `precheck` / `mix` 等**调度语义**，
      事件没有 ⇒ 那些**只进 `extra`**（不参与契约校验）。
    * 派单没有 `id` ⇒ 用 `dispatch_id`（单文件 id）兜底。
    * 派单的 `type` 固定是 `dispatch` ⇒ **不能**直接当事件类型（事件的 type
      有自己的正则 `^[a-z][a-z0-9_.-]{0,63}$`）⇒ 事件类型取
      `event_type`（自定义）缺省 `dispatch.request`。

    三键 `dedup_key` / `group_key` / `m1_run_id` **原样透传**（契约已收编）。
    """
    payload = dict(frontmatter)

    event_id = payload.pop("id", None) or dispatch_id
    if not event_id:
        raise EventError("派单没有 id，且未提供 dispatch_id 兜底 —— 事件必须有 id")

    event_type = payload.pop("event_type", None) or "dispatch.request"

    event = Event(
        id=str(event_id),
        type=str(event_type),
        subject=payload.pop("subject", None),
        summary=payload.pop("summary", None) or payload.pop("title", None),
        detail=payload.pop("detail", None),
        link=payload.pop("link", None),
        hops=int(payload.pop("hops", 0) or 0),
        dedup_key=payload.get("dedup_key"),
        group_key=payload.get("group_key"),
        m1_run_id=payload.get("m1_run_id"),
        source=source if source is not None else payload.get("source"),
        extra=payload,
    )
    validate_event(event)
    return event
