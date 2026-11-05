"""用量记账与打回率（T6b-1）。

## 这是什么

治理层的**账目模块**（T6a 的状态机只管「能不能跑」，本模块管「跑了多少、花了多少、
被打回了多少」）：

| 指标 | 数据来源 | 落点 |
|---|---|---|
| **用量**（token） | worker 的 `step_end.usage` 5 字段 | `usage.jsonl` |
| **打回率** | 审批双库里的 `decided` 行 | 不落盘（现算） |
| **成本** | —— | **无价格源 ⇒ `null`** |

## 用量的 5 个键

```python
USAGE_KEYS = ("input", "output", "cacheRead", "cacheWrite", "total")
```

## 三条硬规矩

### ① 缺键不补 0

上游 worker 报什么就是什么：**没报的键就是没有这个键**，不补 0。
补 0 会让「没上报」和「真的是 0」混成一谈 —— 汇总出来的 `total` 就不可信了。

### ② 值必须是整数（`bool` 不算整数）

token 数只能是整数。**浮点 / 负数 / `bool` 一律 `ValueError`**：

* `bool` 是 `int` 的子类（`True` 是 1），但「1 个 token」和「真」不是一回事
  —— 收下 `True` 等于把布尔当计数，日后对账会错得没法看；
* 浮点 token 数是**上游算错了**（半截 token 不存在），照单全收只会把错误带进账本；
* 负数是坏数据。

### ③ 无价格源就写 `null`，**不造假数**

M1 现为 `price_snapshot_id=stub` ⇒ **没有价格表**。
所以每条用量记录都带：

```json
{"run_id": "...", "at": "...", "usage": {...}, "cost_micro_usd": null, "pricing": "absent"}
```

`cost_micro_usd` **恒为 `null`**、`pricing` 恒为 `"absent"` ——
宁可显式说「不知道」，也不写一个编出来的美元数（编出来的成本会一路传到账务决策上）。

## 打回率的口径

`rejection_rate(rows)` 只看 `kind == "decided"` 的行（`event` / `answer` 不算），
`choice` 认这些词：

* 打回：`deny` / `denied` / `reject` / `rejected`
* 放行：`approve` / `approved`
* **其余一律忽略**（既不进分母也不进分子）—— 「还没决定」「别的词」不该污染分母。

返回 `{approved, denied, total, rate}`；`total = approved + denied`，
`total == 0` ⇒ `rate = None`（**不是 0** —— 没有样本不等于「一次都没被打回」）。

## `parse_usage` 的返回形状（**有意的取舍**）

返回的是**扁平 dict**：命中的 5 键原样保留（缺哪些就缺哪些）；
**只有真的出现未知键时**才多一个 `ignored_keys` 键（列出被忽略的键名，排序后）。

这样「合法 5 键 ⇒ 原样返回」成立（`parse_usage(raw) == raw`），
同时未知键又**报了名**（不是悄悄吞掉）。
（代价：合法输入下 `result["ignored_keys"]` 会 `KeyError` ——
用 `result.get("ignored_keys", [])` 取。）

**只用标准库**（治理模块不许带依赖）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

__all__ = [
    "USAGE_KEYS",
    "USAGE_FILENAME",
    "PRICING_ABSENT",
    "PRICING_NOTE",
    "parse_usage",
    "record_usage",
    "usage_totals",
    "usage_records",
    "rejection_rate",
    "metrics_snapshot",
    "read_jsonl_rows",
]

#: 用量的 5 个键（**顺序即展示顺序**，汇总时也按这个顺序）。
USAGE_KEYS: tuple[str, ...] = ("input", "output", "cacheRead", "cacheWrite", "total")

#: 用量日志文件名（相对 `base_dir`）。
USAGE_FILENAME = "usage.jsonl"

#: 无价格源时写进记录里的定价标记。
PRICING_ABSENT = "absent"

#: 快照里那句「没有价格源」的说明。
PRICING_NOTE = "price snapshot absent (stub)"

#: 打回类词汇（`choice` 命中即算打回）。
DENIED_CHOICES: frozenset[str] = frozenset({"deny", "denied", "reject", "rejected"})

#: 放行类词汇（`choice` 命中即算放行）。
APPROVED_CHOICES: frozenset[str] = frozenset({"approve", "approved"})


# ─────────────────────────── 用量解析 ───────────────────────────


def parse_usage(raw: Mapping[str, Any]) -> dict[str, Any]:
    """把上游报的 `usage` 解析成**只含 5 个键**的干净 dict。

    * **只保留 5 键**（`USAGE_KEYS`）—— 别的键一律忽略。
    * **缺键不补 0**（结果里就没有那个键）。
    * **值必须是整数**（`bool` 不算）且 `>= 0` ⇒ 否则 `ValueError`。
    * **未知键会被报出来**：只有真的出现未知键时，返回里才多一个
      `ignored_keys` 键（排序后的键名列表）。

    参数 `raw` 必须是映射 ⇒ 否则 `TypeError`。

    ```python
    parse_usage({"input": 10, "output": 2, "cacheRead": 0,
                 "cacheWrite": 0, "total": 12})
    # ⇒ {'input': 10, 'output': 2, 'cacheRead': 0, 'cacheWrite': 0, 'total': 12}
    ```
    """
    if not isinstance(raw, Mapping):
        raise TypeError(
            f"usage 必须是映射（dict），实际是 {type(raw).__name__}"
        )

    clean: dict[str, Any] = {}
    ignored: list[str] = []
    for key, value in raw.items():
        if key not in USAGE_KEYS:
            ignored.append(str(key))
            continue
        # bool 是 int 的子类 ⇒ 必须先单独判掉，否则 True 会被当成 1 收下。
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"usage[{key!r}] 必须是整数 token 数（bool / 浮点都不许），收到：{value!r}"
            )
        if value < 0:
            raise ValueError(f"usage[{key!r}] 不能是负数，收到：{value!r}")
        clean[key] = value

    # 只有真有未知键才加 `ignored_keys` ⇒ 合法输入下 parse_usage(raw) == raw。
    if ignored:
        clean["ignored_keys"] = sorted(ignored)
    return clean


def _usage_part(parsed: Mapping[str, Any]) -> dict[str, int]:
    """从 `parse_usage` 的返回里取出**纯用量部分**（去掉 `ignored_keys`）。"""
    return {key: parsed[key] for key in USAGE_KEYS if key in parsed}


# ─────────────────────────── 用量落盘 ───────────────────────────


def record_usage(
    base_dir: Path,
    run_id: str,
    usage: Mapping[str, Any],
    at: str,
) -> dict[str, Any]:
    """记一条用量（追加 `base_dir/usage.jsonl`），返回落盘的那条记录。

    落盘格式（**一行一条 JSON**，append-only）：

    ```json
    {"run_id": "run-a", "at": "2026-11-05T10:00:00Z",
     "usage": {"input": 10, "total": 12}, "cost_micro_usd": null, "pricing": "absent"}
    ```

    * `usage` 只含**报上来**的键（缺键不补 0）。
    * `cost_micro_usd` 恒为 `null`、`pricing` 恒为 `"absent"` ——
      **无价格源就不写数**（编出来的成本比没有成本更坏）。
    * 写入走「append + flush + `fsync`」⇒ 断电不丢（与 `v2/approval/context.py` 同款）。

    参数非法（`run_id` / `at` 不是非空 str，`usage` 不合法）⇒ `ValueError` / `TypeError`。
    """
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError(f"run_id 必须是非空 str，收到：{run_id!r}")
    if not isinstance(at, str) or not at.strip():
        raise ValueError(f"at 必须是非空 str（时间戳不能缺），收到：{at!r}")

    parsed = parse_usage(usage)
    record = {
        "run_id": run_id,
        "at": at,
        "usage": _usage_part(parsed),
        # 无价格源（M1 现为 price_snapshot_id=stub）⇒ 显式 null，不造假数。
        "cost_micro_usd": None,
        "pricing": PRICING_ABSENT,
    }

    base = Path(base_dir)
    base.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True)
    with open(base / USAGE_FILENAME, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return record


def read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    """读一个 JSONL 文件 ⇒ 若干条记录。

    * 文件不存在 ⇒ `[]`（还没发生过，不是错）。
    * **坏行不许静默跳过** ⇒ 抛 `ValueError`（点名文件与行号）。
      静默跳过 = 账目对不上时没人知道哪条丢了。
    """
    file_path = Path(path)
    if not file_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for lineno, raw in enumerate(file_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{file_path} 第 {lineno} 行不是合法 JSON：{exc}") from exc
    return rows


def usage_records(base_dir: Path) -> list[dict[str, Any]]:
    """读全部用量记录（`usage.jsonl`）；没有 ⇒ `[]`。坏行 ⇒ `ValueError`。"""
    return read_jsonl_rows(Path(base_dir) / USAGE_FILENAME)


def usage_totals(base_dir: Path) -> dict[str, int]:
    """把 `usage.jsonl` 里的用量**逐键求和**。

    * **只含出现过的键**（某键一条记录都没报过 ⇒ 结果里没有它，不补 0）。
    * 一条记录都没有 ⇒ `{}`。
    * 坏行 / 坏数据 ⇒ `ValueError`（不许静默跳过）。
    """
    totals: dict[str, int] = {}
    for record in usage_records(base_dir):
        usage = record.get("usage")
        if not isinstance(usage, Mapping):
            raise ValueError(
                f"用量记录缺 usage 对象或格式不对：{json.dumps(record, ensure_ascii=False)}"
            )
        for key, value in usage.items():
            if key not in USAGE_KEYS:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"usage[{key!r}] 必须是整数，收到：{value!r}")
            totals[key] = totals.get(key, 0) + value
    # 按 USAGE_KEYS 的顺序输出（求和顺序无关，输出顺序有关 —— 便于人读与 diff）。
    return {key: totals[key] for key in USAGE_KEYS if key in totals}


# ─────────────────────────── 打回率 ───────────────────────────


def rejection_rate(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """从审批双库的记录里算**打回率**。

    * **只看 `kind == "decided"` 的行** —— `event`（发生了什么）与
      `answer`（人怎么答的）都不算，它们不是「决定」。
    * `choice` 命中 `deny/denied/reject/rejected` ⇒ 打回；
      命中 `approve/approved` ⇒ 放行；
      **其余一律忽略**（不进分子也不进分母）。
    * 返回 `{approved, denied, total, rate}`；
      `total = approved + denied`；`total == 0` ⇒ `rate = None`。

    ```python
    rejection_rate([{"kind": "decided", "choice": "approve"},
                    {"kind": "decided", "choice": "deny"}])
    # ⇒ {'approved': 1, 'denied': 1, 'total': 2, 'rate': 0.5}
    ```
    """
    approved = 0
    denied = 0
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if row.get("kind") != "decided":
            continue
        choice = row.get("choice")
        if not isinstance(choice, str):
            continue
        normalized = choice.strip().lower()
        if normalized in DENIED_CHOICES:
            denied += 1
        elif normalized in APPROVED_CHOICES:
            approved += 1
        # 其余：忽略（还没决定 / 别的词 ⇒ 不该污染分母）。

    total = approved + denied
    rate = (denied / total) if total else None
    return {"approved": approved, "denied": denied, "total": total, "rate": rate}


# ─────────────────────────── 快照 ───────────────────────────


def metrics_snapshot(
    base_dir: Path,
    *,
    rows: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """治理指标快照（一行 JSON 就能带走）。

    ```json
    {"usage_totals": {"input": 10, "total": 12}, "usage_records": 1,
     "rejection_rate": {"approved": 0, "denied": 0, "total": 0, "rate": null},
     "cost_micro_usd": null, "note": "price snapshot absent (stub)"}
    ```

    * `usage_totals` —— 逐键求和（只含出现过的键）。
    * `usage_records` —— 用量记录条数。
    * `rejection_rate` —— 按 `rows` 算（默认空 ⇒ 全 0、`rate=None`）。
    * `cost_micro_usd` —— **恒为 `null`**（无价格源）。
    * `note` —— 明写「没有价格快照」。
    """
    base = Path(base_dir)
    return {
        "usage_totals": usage_totals(base),
        "usage_records": len(usage_records(base)),
        "rejection_rate": rejection_rate(rows),
        "cost_micro_usd": None,
        "note": PRICING_NOTE,
    }
