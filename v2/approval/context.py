"""事项级双库 —— 一个事项一件事、一问一答、一决定，都落在**同一个 append-only 文件**里。

真源：`vendor/autoloop-contract/schema.json` 的 `$defs/context-answer` /
`$defs/context-decided`（read-only 冻结件，本模块**一个字都不改**）。

**为什么要「双库」**：一个事项（item）会先后产生三类东西 ——
① 发生过什么（event）、② 人怎么答的（answer）、③ 最后定了什么（decided）。
它们**必须按时间顺序排在同一条线上**（"先问了 → 再答了 → 才定的"），
拆成三个文件/两张表就会丢掉这个顺序 ⇒ 一个事项一个 JSONL。

**文件布局**：`base_dir/<item_id>.jsonl`，一行一条 JSON，**只追加不覆盖**。

**写入方式**（防丢的三个动作，一个都不能少）：

1. `open(..., "a")` —— 追加模式 ⇒ 绝不覆盖既有内容。
2. `write` + `flush` —— 把数据从 Python 缓冲推到 OS。
3. `os.fsync` —— 把数据从 OS 缓冲推到磁盘（**断电也不丢**）。

**进程内锁**：`threading.Lock`（同进程多线程写同一事项时不打架）。
跨进程不在本模块职责内（append-only + 单行 JSON 本身对并发追加是安全的）。

**item_id 的目录穿越防线**（两道，都要）：

1. **字符集**：`item_id` 只许 `[A-Za-z0-9._:-]{1,128}` ⇒ 拼不进目录分隔符
   （`/` `\\` 都不在表内）。
2. **不许含 `..`**：字符集**允许** `.`，所以光靠字符集**会放行 `..`** ——
   但任务要求 `..` 必须是非法 id ⇒ 这里**额外**显式拒。
   （`..` 拼上 `.jsonl` 虽是 `...jsonl` 这个普通文件名、不是真穿越，
   但"能当目录段用"这件事本身就该在入口堵死 —— 不给"以后拼路径"留口子。）

**Windows 上的文件名坑**：契约允许的 `:` 在 Windows 上**不是合法文件名字符**
（`open("a:b.jsonl")` 直接 `FileNotFoundError`）。所以落盘时把 `:` **百分号编码**
成 `%3A`。`%` 不在 `item_id` 的字符集里 ⇒ 编码**无歧义、可逆**，
且其余所有 id 的文件名与 id **一字不差**。
"""

from __future__ import annotations

import json
import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator, ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
AUTOLOOP_SCHEMA_PATH = REPO_ROOT / "vendor" / "autoloop-contract" / "schema.json"

#: 合法的 item_id：字母数字 + `.` `_` `:`，1–128 个字符。
#: **不含 `/` `\\`** ⇒ 拼不进目录。
ITEM_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

#: 三种 kind。
KINDS: tuple[str, ...] = ("event", "answer", "decided")

#: answer / decided 各自的契约字段（照抄 `$defs`，不发明）。
ANSWER_FIELDS: tuple[str, ...] = (
    "card",
    "title",
    "options",
    "choice",
    "text",
    "about",
    "by",
    "at",
)
DECIDED_FIELDS: tuple[str, ...] = ("card", "title", "choice", "at")


class ContextContractError(ValueError, ValidationError):
    """内容不符合契约（`$defs/context-answer` / `$defs/context-decided`）。

    **同时是 `ValueError` 和 `jsonschema.ValidationError`** ——
    两边都能兜住：调用方按 `ValueError` 捕（"参数不合法"），
    按 `ValidationError` 捕（"没过契约"）都不会漏。
    """

    def __init__(self, message: str) -> None:
        ValidationError.__init__(self, message)
        ValueError.__init__(self, message)


def _load_json(path: Path) -> dict[str, Any]:
    """读契约文件（可能带 BOM ⇒ 一律 utf-8-sig）。"""
    return json.loads(path.read_text(encoding="utf-8-sig"))


@lru_cache(maxsize=2)
def _context_validator(def_name: str) -> Draft202012Validator:
    """`$defs/context-answer` / `$defs/context-decided` 的可执行校验器。

    契约根节点无顶层 `$ref` ⇒ 必须显式 ref 到对应的 `$defs`。
    （与 `ask.py` / `card.py` 同一套路。）
    """
    if def_name not in ("context-answer", "context-decided"):
        raise ValueError(f"没有这个契约定义：{def_name}")
    schema = _load_json(AUTOLOOP_SCHEMA_PATH)
    sub_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": f"#/$defs/{def_name}",
    }
    Draft202012Validator.check_schema(sub_schema)
    return Draft202012Validator(sub_schema)


def _check_item_id(item_id: str) -> str:
    """校 `item_id`（目录穿越防线）；合法就原样返回。"""
    if not isinstance(item_id, str):
        raise TypeError(f"item_id 必须是 str，实际是 {type(item_id).__name__}")
    if not ITEM_ID_PATTERN.match(item_id):
        raise ValueError(
            f"item_id 不合法：{item_id!r}"
            f"（只许 [A-Za-z0-9._:-] 的 1–128 个字符）"
        )
    # 字符集放行了 `.` ⇒ `..` / `.` 必须**显式**拒（目录穿越防线第二道）。
    if ".." in item_id or item_id == ".":
        raise ValueError(f"item_id 不合法：{item_id!r}（不许含 `..`，也不许是 `.`）")
    return item_id


def _filename_for(item_id: str) -> str:
    """事项的文件名（`:` 百分号编码 —— Windows 不许 `:` 进文件名）。"""
    return item_id.replace(":", "%3A") + ".jsonl"


class ContextStore:
    """事项级双库 —— 落盘在 `base_dir/<item_id>.jsonl`（append-only）。

    用法::

        store = ContextStore(Path("var/context"))
        store.append_event("item-1", {"action": "删数据"}, at="2026-11-05T10:00:00Z")
        store.append_answer("item-1", card=1, title="删数据？", options=["删", "不删"],
                            choice=0, text=None, about="清理测试表", by="老大",
                            at="2026-11-05T10:01:00Z")
        store.append_decided("item-1", card=1, title="删数据？", choice="删",
                             at="2026-11-05T10:02:00Z")
        store.next_card_id("item-1")   # 2（已有第 1 张卡 ⇒ 下一张是 2）
        store.load("item-1")   # 三条，按写入顺序
    """

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = Path(base_dir)
        self._lock = threading.Lock()

    # ─── 内部 ───────────────────────────────────────────────────────────

    def _path_for(self, item_id: str) -> Path:
        """事项的文件路径（校过 item_id ⇒ 不会跑出 base_dir）。"""
        _check_item_id(item_id)
        return self._base_dir / _filename_for(item_id)

    def _append(self, item_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
        """追加一条记录到事项文件（append + flush + fsync）。"""
        path = self._path_for(item_id)
        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with self._lock:
            self._base_dir.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        return dict(record)

    # ─── 写 ────────────────────────────────────────────────────────────

    def append_event(self, item_id: str, payload: dict, at: str) -> dict:
        """追加一条 **event**（"这件事发生过什么"）。

        * `payload`：事件正文（自由 dict，原样落盘，放在 `payload` 子对象里
          —— 不与 `kind`/`at` 撞键）。
        * `at`：时间戳字符串（**必填**）—— 没有时间戳的事件在时间线上没有位置。

        返回落盘的那条记录（含 `kind="event"`、`at`、`payload`）。
        """
        if not isinstance(payload, Mapping):
            raise TypeError(
                f"payload 必须是 dict（映射），实际是 {type(payload).__name__}"
            )
        if not isinstance(at, str) or not at.strip():
            raise ValueError("event 的 at 必须是非空 str（时间戳不能缺）")
        record = {"kind": "event", "at": at, "payload": dict(payload)}
        return self._append(item_id, record)

    def append_answer(
        self,
        item_id: str,
        *,
        card: int,
        title: str,
        options: list[str],
        choice: int | None,
        text: str | None,
        about: str,
        by: str | None,
        at: str,
    ) -> dict:
        """追加一条 **answer**（"人怎么答的"）—— **必填字段照契约全给**。

        契约 `$defs/context-answer` 的 required 是
        `card,title,options,choice,text,about,by,at` —— 八键**一个都不能少**
        （可空的写 `None` ⇒ JSON `null`；**不能缺键**）。

        八个参数**全部是 keyword-only 且无默认值** ⇒ **没传就是缺字段**，
        Python 自己抛 `TypeError: append_answer() missing 1 required keyword-only
        argument: 'about'` —— 消息**直接点名缺哪个字段**。

        落盘前**再过一遍契约** ⇒ 类型/取值不合（`card=0`、`about=None`…）
        抛 `ContextContractError`（是 `ValueError`，也是 `jsonschema.ValidationError`）。
        """
        if isinstance(options, str):
            raise TypeError("answer 的 options 必须是 list（不能是单个 str）")
        record = {
            "kind": "answer",
            "card": card,
            "title": title,
            "options": list(options),
            "choice": choice,
            "text": text,
            "about": about,
            "by": by,
            "at": at,
        }
        _validate_context("context-answer", record, answer=True)
        return self._append(item_id, record)

    def append_decided(
        self,
        item_id: str,
        *,
        card: int,
        title: str,
        choice: str | None,
        at: str,
    ) -> dict:
        """追加一条 **decided**（"最后定了什么"）。

        契约 `$defs/context-decided` 的 required 是 `card,title,choice,at`。
        `choice` **允许 `None`**（契约里就是 `["string","null"]`）——
        定了但没记下选项，也是合法状态。

        缺字段 ⇒ `TypeError`（点名缺哪个，同上）。
        """
        record = {
            "kind": "decided",
            "card": card,
            "title": title,
            "choice": choice,
            "at": at,
        }
        _validate_context("context-decided", record)
        return self._append(item_id, record)

    # ─── 读 ────────────────────────────────────────────────────────────

    def next_card_id(self, item_id: str) -> int:
        """这个事项**下一张卡**的编号（**只读，绝不写**）。

        规则：**已出现过的最大 `card` + 1**；一件卡都没有 ⇒ `1`
        （契约 `$defs/context-answer` 的 `card` 是 `integer, minimum: 1`
        ⇒ 编号从 1 起）。

        * **只看 `answer` / `decided` 两类行** —— `event` 行没有 `card` 字段
          （它记的是「发生了什么」，不是「哪张卡」）；
        * **只看能用的 `card`**：必须是 `>=1` 的整数（`bool` 不算整数 ——
          `True` 是 `int` 的子类，但当卡片号没有意义）；
        * **只读** —— 本方法不改文件、不写盘（它只调 `load`）。

        用途：一个事项先后要问几次，每次问的卡号要**递增**，
        好让「第一张卡 / 第二张卡」对得上（审批闭环的可追溯性）。
        """
        highest = 0
        for record in self.load(item_id):
            if record.get("kind") not in ("answer", "decided"):
                continue
            card = record.get("card")
            if (
                isinstance(card, int)
                and not isinstance(card, bool)
                and card >= 1
                and card > highest
            ):
                highest = card
        return highest + 1

    def load(self, item_id: str) -> list[dict]:
        """读事项的**全部**记录（按写入顺序的混合序列）。

        * **原样返回** —— 调用方按 `kind` 自己分流
          （本模块不替调用方决定"哪些是 answer"）。
        * 文件不存在 ⇒ `[]`（事项还没发生过事，不是错）。
        """
        path = self._path_for(item_id)
        if not path.exists():
            return []
        with self._lock:
            raw = path.read_text(encoding="utf-8")
        records: list[dict] = []
        for lineno, line in enumerate(raw.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path} 第 {lineno} 行不是合法 JSON：{exc}") from exc
        return records


def _validate_context(
    def_name: str,
    record: Mapping[str, Any],
    *,
    answer: bool = False,
) -> None:
    """照契约校一条 answer/decided 记录；不合 ⇒ `ContextContractError`。

    **先查 required 键在不在**（消息直接点名缺哪个），
    再交给 schema 校类型/取值 —— 报错信息对人对机器都要能用。
    """
    required = ANSWER_FIELDS if answer else DECIDED_FIELDS
    missing = [key for key in required if key not in record]
    if missing:
        raise ContextContractError(f"{def_name} 缺必填字段：{'、'.join(missing)}")
    try:
        _context_validator(def_name).validate(dict(record))
    except ValidationError as exc:
        raise ContextContractError(f"{def_name} 不合契约：{exc.message}") from exc
