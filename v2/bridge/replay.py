"""**状态转移留痕**的读出层（契约 v0.4 的 `state_transition`）。

## 为什么单独一个模块

契约 v0.4 起，「每一次状态推进」都必须在审计链里留一条
`type="state_transition"` 的条目（`from` / `to` / `actor` / `cause`，
离开 `outcome_unknown` 时**必须**带 `evidence_ref`）。

**这批留痕是控制台与日报的新数据源**：
控制台要看「这条 run 经历了哪几次状态转移」，日报要看「昨天有没有 run
卡在未知态没出来」。

## 三条纪律

* **只读**：本模块只把审计链里**已经存在**的留痕**读出来**。
* **不造数**：没有留痕 ⇒ **空列表**（绝不编一条假的转移出来）。
* **不判定**：「这条转移合不合法」是 `contract_check` 的活（纪律⑧）——
  本模块**不**替它下结论（也不重复实现一遍判据）。
"""

from __future__ import annotations

from typing import Any, Mapping

from .contract_check import state_transitions_in

#: 一次状态转移的**读出形状**（键名固定，方便控制台 / 日报直接消费）。
#:
#: * `seq` —— 审计条目的序号；
#: * `ts_ms` —— 事件时间（epoch 毫秒整数；**没有就是没有** ⇒ `None`）；
#: * `from` / `to` —— 转移两端（`run.status` 的 9 个状态之一）；
#: * `actor` —— 发起主体（`control_plane` / `executor` / `human` / `policy`）；
#: * `cause` —— 人话原因；
#: * `evidence_ref` —— 外部对账证据（**可选**：没有就不带这个键）。
TRANSITION_KEYS: tuple[str, ...] = (
    "seq",
    "ts_ms",
    "from",
    "to",
    "actor",
    "cause",
)


def transitions_of(container: Mapping[str, Any]) -> list[dict[str, Any]]:
    """一份 **run 快照**（或完整文档）⇒ 它的状态转移留痕列表（**只读**；没有 ⇒ 空列表）。

    :param container: M1 回的 run 快照（`$defs/run` 形状）或整份文档
        （`{spec, run, step}`）—— 两种都吃。
    """
    return [dict(item) for item in state_transitions_in(container)]


def last_transition(container: Mapping[str, Any]) -> dict[str, Any] | None:
    """最后一次状态转移（**没有留痕 ⇒ `None`**）。

    **不要**拿它当「当前状态」—— 当前状态是 `run.status`，
    这只是「**留痕里**的最后一次转移」（两者可能不同：留痕可能还没写完）。
    """
    items = transitions_of(container)
    return items[-1] if items else None


def transition_timeline(container: Mapping[str, Any]) -> list[str]:
    """状态转移的**时间线**（`["running", "waiting_approval", …]` 这样的可读序列）。

    * 没有留痕 ⇒ **空列表**（不造数）；
    * 状态名取自留痕本身（**不猜**、不补首尾状态）。
    """
    return [str(item.get("to")) for item in transitions_of(container)]


def unresolved_unknown_evidence(container: Mapping[str, Any]) -> list[dict[str, Any]]:
    """**离开未知态却没带证据**的转移（契约纪律⑧ 判据 4 的「读侧」）。

    * 这是**给日报看的红旗**（2026-11-07 契约 v0.4 新增的语义）：
      run 从 `outcome_unknown` 走了出去，却**没有外部对账证据**
      ⇒ 说明有人未经对账就把它判成成功/失败（那正是 v0.4 要堵的洞）；
    * **没有这样的转移 ⇒ 空列表**（正常的 run 不该命中这里）。
    """
    out: list[dict[str, Any]] = []
    for item in transitions_of(container):
        if item.get("from") != "outcome_unknown":
            continue
        evidence = item.get("evidence_ref")
        if not isinstance(evidence, str) or not evidence.strip():
            out.append(dict(item))
    return out
