"""契约校验（V2 侧读 `vendor/m1-contract/` 的 v0.5.0 判据）。

## 为什么 V2 侧要有一份

M1 侧有自己的校验器（`tools/contract_check.py`，**不在 vendor 里**）。
V2 侧留一份**只读**的判据实现，是为了回答一个本仓天天要问的问题：
**「这份 run 快照 / 契约文档合不合法」** ——
控制台要展示快照、日报要核对状态转移、控制面给的账链要能验，
都不能只看 JSON 长得像不像。

**它不做什么**（R2）：不推进状态、不写审计链、不算预算、不判幂等 ——
那些是 M1 的活。这里只做**读 + 判**。

## 判据（照抄 `vendor/m1-contract/CONFORMANCE.md`，不是本文件发明的）

| 纪律 | 判据 | 违反时的 RFC 6901 路径 |
|---|---|---|
| ① | schema 形状（含 v0.5 的 `result_digest` 的 `pattern`） | 见 §2.2 的路径推导规则 |
| ⑤ | 审计链：genesis / 链式 / 重算 | `/run/audit/<i>/hash`（重算不符） |
| ④ | 文档内嵌转移表 == 权威表 | `/x-status-transitions/<state>` |
| ⑥ | `effective_tier == min(policy.capability_tier, tool.tier)` | `/step/<i>/effective_tier` |
| ⑦ | `side_effect_unknown` 与 `run.status` 一致 | `/run/side_effect_unknown` |
| ⑧ | replay 五条判据（状态转移重放） | `/run/audit/<i>/payload…` |
| ⑨ | **v0.5**：工具注解与 `tier`/`side_effect` 一致 | `/run/tools/<i>/annotations` |

**检查顺序是写死的**（CONFORMANCE §3.7.3 + §3.8.4）：
`schema → 审计链（⑤）→ 转移表（④）→ 权限档（⑥）→ 副作用标志（⑦）→ replay（⑧）
→ 工具注解一致性（⑨）`
⇒ 两端（M1 的校验器与本模块）的结论顺序一致。

> ⚠️ **v0.5 的 `result_digest`（§3.9）不是一条独立纪律** ——
> 契约 §3.9.1 明写：「格式非法（不是 64 位小写 hex）⇒ **schema `pattern` 拒**
> ⇒ 路径 `/run/audit/<i>/payload/result_digest`」。
> ⇒ 它由 **schema 那一层**负责，**不在 `CHECK_ORDER` 里另判一遍**
> （另判会多报一条 ⇒ 两端输出分叉）。
> 本模块另提供 `check_result_digest()` 作**独立可测的读侧判据**（不接进主链）。

**一条文档只报第一条错误**（同 §2.2 末尾）：
多条命中时按「路径层级深 → 浅、同一层按字段名字母序」排序后取第一条。

## 两套 canonical 口径（**别混用**，契约 README §3 末尾点名过）

| 口径 | 排序 | 用在哪 |
|---|---|---|
| **JCS（纪律⑤）** | UTF-16 码元序（RFC 8785 §3.2.3） | 审计链哈希 |
| **args canonical（§3.9 / `args_digest`）** | **码位序** + NFC + null 键剔除 | `args_digest` / `result_digest` |

## 两种入参形态

本模块的判据既吃**完整文档**（`{spec, run, step}`），
也吃**光秃秃的 run 快照**（`{run_id, status, audit, …}`）。

* 完整文档 ⇒ 路径前缀是 `/run/…`（与契约文档一致）；
* run 快照 ⇒ 路径前缀是 `/…`（快照自己的根就是 run）。

**怎么区分**：看有没有 `run` 键（且它是对象）。
`/run/…` 与 `/…` 的差别只是前缀，**判据本身一模一样**。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator

from .mapping import side_effect_for_annotations, tier_for_annotations

REPO_ROOT = Path(__file__).resolve().parents[2]
M1_CONTRACT_DIR = REPO_ROOT / "vendor" / "m1-contract"
M1_SCHEMA_PATH = M1_CONTRACT_DIR / "run_semantics.schema.json"
STATUS_TRANSITIONS_PATH = M1_CONTRACT_DIR / "status-transitions.json"

#: 权限档顺序（数值小 = 权限小）—— 契约 §2 语义 5 写死的裁决口径。
TIER_ORDER: dict[str, int] = {"read": 0, "write": 1, "destructive": 2}

#: 审计链 genesis 的 `prev_hash`（64 个 0）。
GENESIS_HASH = "0" * 64

#: jsonschema 报错消息里引用的字段名（`'x' was unexpected` / `'x' is a required property`）。
_QUOTED_RE = re.compile(r"'([^']+)'")

#: `result_digest` 的形状（契约 §3.9.1：`^[0-9a-f]{64}$`）。
RESULT_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Violation:
    """一条判据的违反结论。

    :param path: RFC 6901 路径（如 `/run/audit/1/hash`）。
    :param reason: 人话理由（**只报事实，不编**）。
    :param criterion: 触发的判据（`schema` / `chain` / `transitions` /
        `effective_tier` / `side_effect_unknown` / `replay` /
        `tool_annotations` / `result_digest`）。
    """

    path: str
    reason: str
    criterion: str

    def as_text(self) -> str:
        return f"{self.path}（{self.criterion}）：{self.reason}"


# ────────────────────────────── 真源读取 ──────────────────────────────


def _load_json(path: Path) -> dict[str, Any]:
    """读 JSON（可能带 BOM ⇒ 一律 utf-8-sig）。"""
    return json.loads(path.read_text(encoding="utf-8-sig"))


@lru_cache(maxsize=1)
def contract_schema() -> dict[str, Any]:
    """M1 run 语义契约原文（`run_semantics.schema.json`）。"""
    return _load_json(M1_SCHEMA_PATH)


@lru_cache(maxsize=1)
def status_transitions() -> dict[str, Any]:
    """**权威**状态转移表（`status-transitions.json`）—— 唯一权威，不看 fixture 内嵌的那份。"""
    return _load_json(STATUS_TRANSITIONS_PATH)


@lru_cache(maxsize=1)
def contract_version() -> str:
    """契约当前版本（从权威表的 `version` 读 —— **不写死**）。"""
    version = status_transitions().get("version")
    if not isinstance(version, str) or not version:
        raise RuntimeError(f"权威转移表里没有 version：{STATUS_TRANSITIONS_PATH}")
    return version


@lru_cache(maxsize=1)
def _document_validator() -> Draft202012Validator:
    """整份文档（`spec` + `run` + `step`）的校验器。"""
    schema = contract_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@lru_cache(maxsize=1)
def _run_validator() -> Draft202012Validator:
    """`$defs/run` 单独拎出来当 schema 用（run 快照就是它）。"""
    schema = contract_schema()
    sub_schema = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": "#/$defs/run",
    }
    Draft202012Validator.check_schema(sub_schema)
    return Draft202012Validator(sub_schema)


def validate_run_snapshot(snapshot: Mapping[str, Any]) -> list[Violation]:
    """校验一份 **run 快照**（`$defs/run` 形状）⇒ 违反列表（空 = 合法）。"""
    return _collect(_run_validator().iter_errors(snapshot), "schema")


def validate_document(document: Mapping[str, Any]) -> list[Violation]:
    """校验一份 **完整文档**（`spec` + `run` + `step`）⇒ 违反列表（空 = 合法）。"""
    return _collect(_document_validator().iter_errors(document), "schema")


# ────────────────────────────── 路径推导 ──────────────────────────────


def _pointer(path: Sequence[Any]) -> str:
    """jsonschema 的 `error.path` ⇒ RFC 6901 指针（根 = `/`）。"""
    if not path:
        return "/"
    return "/" + "/".join(str(part) for part in path)


def _child(pointer: str, field: str) -> str:
    """父指针 + 字段名 ⇒ 子指针（根时补上开头的 `/`）。"""
    if pointer == "/":
        return f"/{field}"
    return f"{pointer.rstrip('/')}/{field}"


def _schema_path(error: Any) -> str:
    """一条 jsonschema 错误 ⇒ RFC 6901 路径（CONFORMANCE §2.2 的推导规则）。"""
    pointer = _pointer(list(error.path))
    if error.validator == "required":
        names = _QUOTED_RE.findall(error.message)
        if names:
            return _child(pointer, names[0])
        return pointer
    if error.validator == "additionalProperties":
        # §2.2.1：带 `patternProperties` 的 object，多余字段一律报**父路径**
        # （jsonschema 的消息形态里抓不到字段名）。
        failing = error.schema if isinstance(error.schema, Mapping) else {}
        if "patternProperties" in failing:
            return pointer
        names = _QUOTED_RE.findall(error.message)
        if names:
            return _child(pointer, names[0])
        return pointer
    return pointer


def _collect(errors: Any, criterion: str) -> list[Violation]:
    """jsonschema 错误列表 ⇒ 违反列表（**按路径深 → 浅、同层字母序**排序）。"""
    items = [(_schema_path(error), error.message) for error in errors]
    items.sort(key=lambda pair: (-len(pair[0].strip("/").split("/")), pair[0]))
    return [Violation(path=path, reason=reason, criterion=criterion) for path, reason in items]


# ────────────────────────────── JCS（纪律⑤的规范化口径）──────────────────────────────


def _utf16_key(name: str) -> bytes:
    """键排序用的 UTF-16 码元序字节（RFC 8785 §3.2.3 口径）。

    **为什么不用 `json.dumps(sort_keys=True)`**：那走的是**码位序**，
    与纪律⑤ 要求的 **UTF-16 码元序**在非 BMP 键名上会分叉
    （契约的 `audit_nonbmp_key.json` 就是这条边界的证据）。
    """
    return name.encode("utf-16-be", errors="surrogatepass")


def _es_number(value: float) -> str:
    """浮点 ⇒ ECMAScript `Number::toString` 的字面量（RFC 8785 §3.2.2.3）。

    Python 的 `repr` 在 `1e16` / `1e-7` 这类值上与 ECMAScript 不同
    （`1e+16` vs `10000000000000000000`、`1e-07` vs `1e-7`）⇒ 这里做一次归一。
    """
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"数字不是有限值：{value!r}")
    if value == 0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    text = repr(value)
    if "e" in text or "E" in text:
        mantissa, _, exponent = text.lower().partition("e")
        sign = "-" if exponent.startswith("-") else "+"
        mantissa = mantissa.rstrip("0").rstrip(".") if "." in mantissa else mantissa
        return f"{mantissa}e{sign}{abs(int(exponent))}"
    return text


def _canonical(value: Any) -> str:
    """JCS 口径的紧凑 JSON（键按 UTF-16 码元序、无空白、非 ASCII 不转义）。"""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _es_number(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_canonical(item) for item in value) + "]"
    if isinstance(value, Mapping):
        items = sorted(value.items(), key=lambda kv: _utf16_key(kv[0]))
        body = ",".join(
            json.dumps(str(key), ensure_ascii=False) + ":" + _canonical(item)
            for key, item in items
        )
        return "{" + body + "}"
    raise TypeError(f"JCS 不支持这种类型：{type(value).__name__}")


def canonical_json(value: Any) -> str:
    """JCS（RFC 8785）口径的紧凑 JSON（**公开别名**，供外部复用）。"""
    return _canonical(value)


# ─────────────────── args canonical（§3.9 / `args_digest` 口径）───────────────────
#
# ⚠️ **与上面的 JCS 不是一套**：这里的键按**码位序**排、字符串走 **NFC**、
# **null 值的键剔除**（契约 README §3 写死；JCS 那套是 UTF-16 码元序、不剔除 null）。
# 契约 §3.9.2 明确写「`result_digest` 与 `args_digest` 同一套 canonical
# ⇒ 复用现成实现，**不另写一套**」—— 这里就是那套。


def _nfc(text: str) -> str:
    """字符串 NFC 归一化（契约 README §3 第 2 条）。"""
    return unicodedata.normalize("NFC", text)


def canonicalize_args(value: Any) -> Any:
    """args canonical 口径的**值规范化**（码位序 + NFC + null 键剔除）。

    * 对象：键先 NFC 归一再按**码位序**排（Python `str` 比较即码位序）；
    * 对象里**值为 null 的键剔除**（未传 ≠ 传 null）—— 数组里的 null **保留**
      （数组有序，null 是一个元素不是一个「没传的键」）；
    * 字符串（键与值）一律 NFC 归一化。
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _nfc(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [canonicalize_args(item) for item in value]
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if item is None:
                continue  # null 值的键剔除
            normalized[_nfc(str(key))] = canonicalize_args(item)
        return {key: normalized[key] for key in sorted(normalized)}
    raise TypeError(f"args canonical 不支持这种类型：{type(value).__name__}")


def canonical_args_json(value: Any) -> str:
    """args canonical 口径的**紧凑 JSON**（非 ASCII 原样输出，UTF-8 字节）。"""
    return _canonical(canonicalize_args(value))


def args_digest(value: Any) -> str:
    """`args_digest`（契约 README §3）：sha256(args canonical bytes) 的小写 hex。"""
    return hashlib.sha256(canonical_args_json(value).encode("utf-8")).hexdigest()


def result_digest(value: Any) -> str:
    """`result_digest`（契约 §3.9.2）：**与 `args_digest` 同一套 canonical**。

    ```
    result_digest = sha256( canonical_json(canonicalize(result_value)).encode("utf-8") ).hexdigest()
    ```

    **不另写一套**（契约明令：两套算法迟早分叉）⇒ 直接复用 `args_digest`。
    """
    return args_digest(value)


def audit_hash(entry: Mapping[str, Any]) -> str:
    """按纪律⑤ 的公式重算一条审计条目的哈希。

    ```
    canonical = JCS([ str(seq), str(ts_ms), type, run_id, step_id,
                      str(attempt), JCS(payload), prev_hash ])
    hash      = sha256( canonical.encode("utf-8") ).hexdigest()
    ```

    **注意两处**：
    * `ts_ms` 是整数毫秒（v0.3 起），公式里用 `str(ts_ms)`；旧的 ISO 字符串 `ts` 已作废；
    * `JCS(payload)` 是**字符串**（不是嵌套对象）—— 数组里那一项是它的**结果**。
    """
    parts = [
        str(entry.get("seq")),
        str(entry.get("ts_ms")),
        str(entry.get("type")),
        str(entry.get("run_id")),
        str(entry.get("step_id")),
        str(entry.get("attempt")),
        _canonical(entry.get("payload")),
        str(entry.get("prev_hash")),
    ]
    return hashlib.sha256(_canonical(parts).encode("utf-8")).hexdigest()


# ────────────────────────────── 两种入参形态的适配 ───────────────────────────────


def _run_of(container: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """取出「run 那一层」。

    * 完整文档（`{spec, run, step}`）⇒ `container["run"]`；
    * run 快照（`{run_id, status, audit, …}`）⇒ `container` 自己。
    """
    inner = container.get("run")
    if isinstance(inner, Mapping):
        return inner
    return container


def _prefix_of(container: Mapping[str, Any]) -> str:
    """路径前缀：完整文档 ⇒ `/run`；run 快照 ⇒ 空（根就是 run）。"""
    inner = container.get("run")
    return "/run" if isinstance(inner, Mapping) else ""


def _audit_path(prefix: str, index: int, field: str = "") -> str:
    """审计条目的路径（`/run/audit/3/hash` 或 `/audit/3/hash`）。"""
    base = f"{prefix}/audit/{index}"
    return f"{base}/{field}" if field else base


# ────────────────────────────── 审计链（纪律⑤）──────────────────────────────


def check_audit_chain(container: Mapping[str, Any]) -> Violation | None:
    """纪律⑤：审计链的 genesis / 链式 / 重算 ⇒ 第一条违反（没有则 `None`）。"""
    run = _run_of(container)
    prefix = _prefix_of(container)
    audit = run.get("audit")
    if not isinstance(audit, list):
        return None

    previous_hash = GENESIS_HASH
    for index, entry in enumerate(audit):
        if not isinstance(entry, Mapping):
            return Violation(
                path=_audit_path(prefix, index),
                reason="审计条目不是对象",
                criterion="chain",
            )
        prev_hash = entry.get("prev_hash")
        if prev_hash != previous_hash:
            return Violation(
                path=_audit_path(prefix, index, "prev_hash"),
                reason=(
                    f"链式断裂：prev_hash={prev_hash!r}，上一条的 hash={previous_hash!r}"
                ),
                criterion="chain",
            )
        recomputed = audit_hash(entry)
        if entry.get("hash") != recomputed:
            return Violation(
                path=_audit_path(prefix, index, "hash"),
                reason=(
                    f"哈希重算不符：声明 {entry.get('hash')!r}，重算 {recomputed!r}"
                ),
                criterion="chain",
            )
        previous_hash = recomputed
    return None


# ────────────────────────────── 转移表（纪律④）──────────────────────────────


def check_embedded_transitions(document: Mapping[str, Any]) -> Violation | None:
    """纪律④：文档内嵌的 `x-status-transitions` 必须与权威表**逐状态逐目标相等**。

    **文档不带这张表 ⇒ 不报错**（v0.3 起它不是 required；权威表在别处）。
    """
    embedded = document.get("x-status-transitions")
    if embedded is None:
        return None
    if not isinstance(embedded, Mapping):
        return Violation(
            path="/x-status-transitions",
            reason="内嵌转移表不是对象",
            criterion="transitions",
        )
    authority = status_transitions().get("transitions", {})
    for state, targets in authority.items():
        got = embedded.get(state)
        if got is None:
            return Violation(
                path=f"/x-status-transitions/{state}",
                reason=f"内嵌表缺状态 {state}",
                criterion="transitions",
            )
        if not isinstance(got, list):
            return Violation(
                path=f"/x-status-transitions/{state}",
                reason=f"内嵌表的状态 {state} 的目标不是数组",
                criterion="transitions",
            )
        if sorted(str(t) for t in got) != sorted(str(t) for t in targets):
            return Violation(
                path=f"/x-status-transitions/{state}",
                reason=(
                    f"内嵌表与权威表不等：内嵌 {sorted(got)}，权威 {sorted(tuple(targets))}"
                ),
                criterion="transitions",
            )
    return None


# ────────────────────────────── 权限档（纪律⑥）──────────────────────────────


def min_tier(policy_tier: str, tool_tier: str) -> str:
    """`min(policy.capability_tier, tool.tier)`（顺序 read < write < destructive）。"""
    return min((policy_tier, tool_tier), key=lambda tier: TIER_ORDER.get(tier, 99))


def check_effective_tier(document: Mapping[str, Any]) -> Violation | None:
    """纪律⑥：每个 step 的 `effective_tier` 必须等于 `min(policy, tool)`。"""
    run = _run_of(document)
    steps = document.get("step")
    if not isinstance(steps, list):
        return None
    policy = run.get("policy")
    if not isinstance(policy, Mapping):
        return None
    policy_tier = policy.get("capability_tier")
    if not isinstance(policy_tier, str):
        return None

    tool_tiers: dict[str, str] = {}
    tools = run.get("tools")
    if isinstance(tools, list):
        for item in tools:
            if isinstance(item, Mapping) and isinstance(item.get("tool"), str):
                tier = item.get("tier")
                if isinstance(tier, str):
                    tool_tiers[item["tool"]] = tier

    for index, step in enumerate(steps):
        if not isinstance(step, Mapping):
            continue
        request = step.get("grant_request")
        if not isinstance(request, Mapping):
            continue
        tool = request.get("tool")
        if not isinstance(tool, str) or tool not in tool_tiers:
            # 工具不在目录里 ⇒ 没有裁决依据 ⇒ **不猜**（schema 校验会管住 tools 本身）。
            continue
        expected = min_tier(policy_tier, tool_tiers[tool])
        actual = step.get("effective_tier")
        if actual != expected:
            return Violation(
                path=f"/step/{index}/effective_tier",
                reason=(
                    f"effective_tier 越权或写错：期望 "
                    f"min(policy={policy_tier}, tool={tool_tiers[tool]})={expected}，"
                    f"实际 {actual!r}"
                ),
                criterion="effective_tier",
            )
    return None


# ────────────────────────────── 副作用标志（纪律⑦）────────────────────────────


def check_side_effect_unknown(container: Mapping[str, Any]) -> Violation | None:
    """纪律⑦：`status == outcome_unknown` ⇔ `side_effect_unknown == true`."""
    run = _run_of(container)
    prefix = _prefix_of(container)
    status = run.get("status")
    flag = run.get("side_effect_unknown")
    if not isinstance(status, str) or not isinstance(flag, bool):
        return None
    expected = status == "outcome_unknown"
    if flag != expected:
        return Violation(
            path=f"{prefix}/side_effect_unknown" if prefix else "/side_effect_unknown",
            reason=(
                f"与 status 不一致：status={status!r} ⇒ side_effect_unknown 应为 "
                f"{expected}，实际 {flag!r}"
            ),
            criterion="side_effect_unknown",
        )
    return None


# ─────────────────────── 工具注解一致性（纪律⑨ / 契约 v0.5 §3.8）───────────────────────


def check_tool_annotations(container: Mapping[str, Any]) -> Violation | None:
    """纪律⑨：`tools[].annotations` 与 `tier` / `side_effect` 必须一致 ⇒ 第一条违反。

    **推导规则（契约 §3.8.2，两端写死）**：

    | 推导项 | 规则 |
    |---|---|
    | `tier` | `destructive if destructiveHint else (read if readOnlyHint else write)` |
    | `side_effect` | `none if readOnlyHint else (idempotent if idempotentHint else non_idempotent)` |

    * 拒绝路径是 **`/run/tools/<i>/annotations`**（**不是** `/run/tools/<i>/tier`）：
      事实来源是**注解**，`tier`/`side_effect` 只是被推导出来的那一端；
    * **形状不对（缺 hint / hint 不是布尔）⇒ 这里不报错**，交给 schema 报
      （契约 §3.8.3：同一处问题报两遍 ⇒ 双端路径不一致 ⇒ 输出分叉）；
    * `openWorldHint` **不入推导链**（它是 `outcome_unknown` 的预测变量）⇒ 自由取值。
    """
    run = _run_of(container)
    prefix = _prefix_of(container)
    tools = run.get("tools")
    if not isinstance(tools, list):
        return None

    for index, item in enumerate(tools):
        if not isinstance(item, Mapping):
            continue
        annotations = item.get("annotations")
        if not isinstance(annotations, Mapping):
            continue  # 形状问题 ⇒ schema 管
        tier = item.get("tier")
        side_effect = item.get("side_effect")
        if not isinstance(tier, str) or not isinstance(side_effect, str):
            continue  # 形状问题 ⇒ schema 管
        expected_tier = tier_for_annotations(annotations)
        expected_side = side_effect_for_annotations(annotations)
        if tier == expected_tier and side_effect == expected_side:
            continue
        return Violation(
            path=f"{prefix}/tools/{index}/annotations",
            reason=(
                f"工具注解与 tier/side_effect 不一致：注解推出 "
                f"tier={expected_tier!r} / side_effect={expected_side!r}，"
                f"实际 tier={tier!r} / side_effect={side_effect!r}"
                f"（annotations={dict(annotations)!r}）"
            ),
            criterion="tool_annotations",
        )
    return None


# ─────────────────────────── 审计结果摘要（契约 v0.5 §3.9）───────────────────────────
#
# ⚠️ **本函数不接进 `CHECK_ORDER`**（契约 §3.9.1：`result_digest` 的格式由
# **schema 的 `pattern`** 负责；另判一遍会多报一条 ⇒ 双端输出分叉）。
# 它是**独立可测的读侧判据**（控制台 / 日报想知道「这份快照的结果摘要合不合法」时用）。

def check_result_digest(container: Mapping[str, Any]) -> Violation | None:
    """§3.9（**独立判据**，不在主链）：审计载荷的结果必须以 `result_digest` 表达。

    * `result_digest` 必须是 **64 位小写 hex**（schema 的 `pattern` 也会拒，
      这里再查一遍是把**拒绝路径**钉死在 `/run/audit/<i>/payload/result_digest`）；
    * **旧字段 `result`（自由字符串）已删除** —— 再出现 ⇒ 判红
      （自由文本参与哈希 ⇒ 同一份结果换个措辞哈希就变、不可复现）；
    * **载荷里没有 `result_digest` 不算错** —— 契约的 `audit_payload` 没有 `required`
      （不是每条审计载荷都带工具结果）⇒ **不猜、不编**。
    """
    run = _run_of(container)
    prefix = _prefix_of(container)
    audit = run.get("audit")
    if not isinstance(audit, list):
        return None

    for index, entry in enumerate(audit):
        if not isinstance(entry, Mapping):
            continue
        payload = entry.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if "result" in payload:
            return Violation(
                path=_audit_path(prefix, index, "payload/result_digest"),
                reason=(
                    "v0.5 已删自由文本 result；结果必须以 result_digest"
                    "（64 位小写 hex）表达，原文走 extra 逃生舱（不参与哈希）"
                ),
                criterion="result_digest",
            )
        digest = payload.get("result_digest")
        if digest is None:
            continue
        if not isinstance(digest, str) or not RESULT_DIGEST_RE.match(digest):
            return Violation(
                path=_audit_path(prefix, index, "payload/result_digest"),
                reason=(
                    f"result_digest 格式非法：{digest!r}"
                    "（必须是 64 位小写 hex：^[0-9a-f]{64}$）"
                ),
                criterion="result_digest",
            )
    return None


# ────────────────────────────── replay（纪律⑧）──────────────────────────────


def state_transitions_in(container: Mapping[str, Any]) -> list[dict[str, Any]]:
    """快照/文档里的**状态转移留痕**（`type == "state_transition"` 的审计条目）。

    * 没有审计 / 没有留痕 ⇒ **空列表**（**不造数**）；
    * 每条只取契约写死的字段（`seq` / `ts_ms` / `from` / `to` / `actor` / `cause` /
      `evidence_ref?`）。

    **供控制台 / 日报读**（不判定）—— 判定的活儿在 `check_replay`。
    """
    run = _run_of(container)
    audit = run.get("audit")
    if not isinstance(audit, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in audit:
        if not isinstance(entry, Mapping) or entry.get("type") != "state_transition":
            continue
        payload = entry.get("payload")
        if not isinstance(payload, Mapping):
            continue
        item: dict[str, Any] = {
            "seq": entry.get("seq"),
            "ts_ms": entry.get("ts_ms"),
            "from": payload.get("from"),
            "to": payload.get("to"),
            "actor": payload.get("actor"),
            "cause": payload.get("cause"),
        }
        evidence = payload.get("evidence_ref")
        if isinstance(evidence, str):
            item["evidence_ref"] = evidence
        out.append(item)
    return out


def check_replay(container: Mapping[str, Any]) -> Violation | None:
    """纪律⑧：重放状态转移序列（五条判据）⇒ 第一条违反（没有则 `None`）。

    | # | 判据 | 路径 |
    |---|---|---|
    | 1 | 第一条的 `from` 必须是 `created` | `/run/audit/<i>/payload/from` |
    | 2 | 后一条的 `from` == 前一条的 `to` | `/run/audit/<i>/payload/from` |
    | 3 | 每条 `from→to` 必须在权威表里合法 | `/run/audit/<i>/payload` |
    | 4 | `from == outcome_unknown` ⇒ `evidence_ref` 必填 | `/run/audit/<i>/payload/evidence_ref` |
    | 5 | `from` / `to` 必须是合法状态名 | `/run/audit/<i>/payload/from`（`to` 同理） |
    """
    run = _run_of(container)
    prefix = _prefix_of(container)
    audit = run.get("audit")
    if not isinstance(audit, list):
        return None

    authority = status_transitions()
    states = set(authority.get("states", []))
    edges = authority.get("transitions", {})

    previous_to: str | None = None
    first = True
    for index, entry in enumerate(audit):
        if not isinstance(entry, Mapping) or entry.get("type") != "state_transition":
            continue
        payload = entry.get("payload")
        if not isinstance(payload, Mapping):
            return Violation(
                path=_audit_path(prefix, index, "payload"),
                reason="state_transition 的 payload 不是对象",
                criterion="replay",
            )
        from_state = payload.get("from")
        to_state = payload.get("to")

        # 判据 5：状态名合法。
        if from_state not in states:
            return Violation(
                path=_audit_path(prefix, index, "payload/from"),
                reason=f"from={from_state!r} 不是合法状态名",
                criterion="replay",
            )
        if to_state not in states:
            return Violation(
                path=_audit_path(prefix, index, "payload/to"),
                reason=f"to={to_state!r} 不是合法状态名",
                criterion="replay",
            )

        # 判据 1 / 2：链式连续（首条必须从 `created` 起步）。
        if first:
            if from_state != "created":
                return Violation(
                    path=_audit_path(prefix, index, "payload/from"),
                    reason=f"第一条状态转移的 from 必须是 created，实际 {from_state!r}",
                    criterion="replay",
                )
        elif from_state != previous_to:
            return Violation(
                path=_audit_path(prefix, index, "payload/from"),
                reason=f"链式断裂：from={from_state!r}，上一条的 to={previous_to!r}",
                criterion="replay",
            )
        first = False

        # 判据 3：边必须在权威表里。
        allowed = edges.get(from_state, [])
        if to_state not in allowed:
            return Violation(
                path=_audit_path(prefix, index, "payload"),
                reason=(
                    f"非法边 {from_state}→{to_state}"
                    f"（权威表允许的目标：{sorted(allowed)}）"
                ),
                criterion="replay",
            )

        # 判据 4：离开 `outcome_unknown` 必须带外部对账证据。
        if from_state == "outcome_unknown":
            evidence = payload.get("evidence_ref")
            if not isinstance(evidence, str) or not evidence.strip():
                return Violation(
                    path=_audit_path(prefix, index, "payload/evidence_ref"),
                    reason=(
                        "离开 outcome_unknown 必须带 evidence_ref"
                        "（无外部对账证据不得离开未知态）"
                    ),
                    criterion="replay",
                )

        previous_to = to_state
    return None


# ────────────────────────────── 总入口 ──────────────────────────────

#: 总检查的**顺序**（CONFORMANCE §3.7.3 + §3.8.4 写死；不许改）。
#:
#: ⚠️ **§3.9（`result_digest`）不在这个列表里** —— 它**不是一条独立纪律**，
#: 而是 **schema 的 `pattern` 判据**（契约 §3.9.1 明写：
#: 「格式非法 ⇒ schema `pattern` 拒 ⇒ 路径 `/run/audit/<i>/payload/result_digest`」）。
#: ⇒ 放这里会**多判一遍**（schema 已经拒过了）⇒ 两端输出会分叉。
CHECK_ORDER: tuple[str, ...] = (
    "schema",
    "chain",
    "transitions",
    "effective_tier",
    "side_effect_unknown",
    "replay",
    "tool_annotations",
)


def _stages(container: Mapping[str, Any]) -> Violation | None:
    """纪律⑤/④/⑥/⑦/⑧/⑨ 依次走（**⑥ 需要 `step` 数组**，由调用方决定跑不跑）。"""
    for stage in CHECK_ORDER[1:]:
        if stage == "chain":
            violation = check_audit_chain(container)
        elif stage == "transitions":
            violation = check_embedded_transitions(container)
        elif stage == "effective_tier":
            violation = check_effective_tier(container)
        elif stage == "side_effect_unknown":
            violation = check_side_effect_unknown(container)
        elif stage == "tool_annotations":
            violation = check_tool_annotations(container)
        else:
            violation = check_replay(container)
        if violation is not None:
            return violation
    return None


def check_document(document: Mapping[str, Any]) -> Violation | None:
    """按 `CHECK_ORDER` 走一遍 ⇒ **第一条**违反（没有则 `None` = 合法）。

    **一条文档只报第一条**（CONFORMANCE §2.2 末尾）——
    这样两个实现（M1 的校验器与本模块）的结论才能逐字节对齐。
    """
    schema_errors = list(_document_validator().iter_errors(document))
    if schema_errors:
        return _collect(schema_errors, "schema")[0]
    return _stages(document)


def check_run_snapshot(snapshot: Mapping[str, Any]) -> Violation | None:
    """校验一份 **run 快照** ⇒ 第一条违反（没有则 `None`）。

    run 快照没有 `step` 数组 ⇒ 纪律⑥（权限档）无从裁决（**不猜**）；
    其余判据照走。
    """
    schema_errors = list(_run_validator().iter_errors(snapshot))
    if schema_errors:
        return _collect(schema_errors, "schema")[0]
    for stage in CHECK_ORDER[1:]:
        if stage == "effective_tier":
            continue  # run 快照里没有 step ⇒ 无从裁决
        if stage == "chain":
            violation = check_audit_chain(snapshot)
        elif stage == "transitions":
            violation = check_embedded_transitions(snapshot)
        elif stage == "side_effect_unknown":
            violation = check_side_effect_unknown(snapshot)
        elif stage == "tool_annotations":
            violation = check_tool_annotations(snapshot)
        else:
            violation = check_replay(snapshot)
        if violation is not None:
            return violation
    return None
