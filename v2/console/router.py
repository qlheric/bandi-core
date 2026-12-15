"""控制台的**自动路由表**（TASK-060 / T20d · 自动路由 + 失败回退链）。

## 这一层负责什么

把「**这条活是什么类型 ⇒ 该谁干、失败了换谁**」这件事**写死成一张表**
（老大 2026-11-11 要求「分工明确 + 自动化流程」⇒ 设计见
`docs/executor-routing-v0.1.md` §三 / §四）：

| kind | 链路（优先 → 回退） | 说明 |
|---|---|---|
| `code` | `claude:claude-opus-5-5` → `claude:claude-fable-5-2` → `kimi:moonshot-cn/kimi-k3.1-pro` | 重活 / 多文件 |
| `review` | `agent:codex-cli` | 跨家族**只读**审查（仅已验证的 Codex；candidate 不进自动路由，TASK-072） |
| `long` | `kimi:moonshot-cn/kimi-k3.1-pro` → `claude:claude-opus-5-5` | 1M 上下文 / 长文档 |
| `fast` | `deepseek:deepseek-flash` → `claude:claude-fable-5-2` | 快问快答 / 摘要 |
| `default` | `deepseek:deepseek-flash` | 未指定类型 |

## 铁律（这一层的口径）

* **写死** —— 这张表是**常量**（不联网、不读配置、不看线路）
  ⇒ 派活路由**既快又确定**（页面拿到的链路与实际跑的链路永远一致）。
* **只管「选谁」** —— 本模块**不跑活、不排队、不记账**
  ⇒ 排队与执行在 `v2/console/jobs.py`，审计在 `v2/console/server.py`。
* **依赖为零** —— 本模块**不 import 本包任何其它模块**
  ⇒ 不会与 `jobs.py` / `registry.py` 形成环。
* **回退有上限** —— 最多回退 **2** 次（总尝试 ≤ **3**），
  **不许无限重试**（见 `MAX_FALLBACKS` / `MAX_ATTEMPTS`）。

## 链路里的执行器串 **必须**在精选白名单里

路由表里的每一项都是 `执行器:模型` 的形状，且**都在**
`v2/console/registry.py` 的 `CURATED_MODELS`（6 档）里
⇒ 派活校验（`jobs.parse_executor`）不会把路由表里的第一项拒掉。
`tests/unit/test_console_router.py` 守着这条（**不许悄悄加一个跑不了的模型**）。

## 命名纪律

本模块**不碰** M1 的账链、**不判幂等**、**不算预算**
⇒ 代码标识符里避开那三个词（`scripts/verify.py` 的 R2 检查扫 `v2/**`）。
"""

from __future__ import annotations

from typing import Any, Mapping

# ── 任务类型（kind）的闭集 ────────────────────────────────────────

#: 代码类（重活 / 多文件改动）。
KIND_CODE = "code"
#: 审查类（交叉审查 —— 换一个模型看一遍）。
KIND_REVIEW = "review"
#: 长文档类（1M 上下文 / 长文档）。
KIND_LONG = "long"
#: 快速类（快问快答 / 摘要）。
KIND_FAST = "fast"
#: 默认类（**未指定类型**）。
KIND_DEFAULT = "default"

#: 全部任务类型（**顺序 = 路由表 §1 的顺序** ⇒ `routes` 与任务卡逐行对齐）。
KINDS: tuple[str, ...] = (
    KIND_CODE,
    KIND_REVIEW,
    KIND_LONG,
    KIND_FAST,
    KIND_DEFAULT,
)

#: **页面下拉的顺序**（任务卡 §2 点名：「自动（默认）/ 代码 / 审查 / 长文 / 快速」）
#: ⇒ 第一项是「自动（默认）」⇒ **首屏默认选中它**。
#:
#: ⚠️ **与 `KINDS` 不同**：`KINDS` 是**路由表**的顺序（判据 1 看那个），
#: 这一个是**下拉**的顺序（页面看这个）—— **别混**。
KIND_MENU_ORDER: tuple[str, ...] = (
    KIND_DEFAULT,
    KIND_CODE,
    KIND_REVIEW,
    KIND_LONG,
    KIND_FAST,
)

#: 任务类型的**中文标签**（页面显示用；后端只认 `kind` 的英文名）。
KIND_LABELS: dict[str, str] = {
    KIND_CODE: "代码",
    KIND_REVIEW: "审查",
    KIND_LONG: "长文",
    KIND_FAST: "快速",
    KIND_DEFAULT: "自动（默认）",
}

# ── 回退上限 ──────────────────────────────────────────────────────

#: **最多回退 2 次** ⇒ 总尝试次数 ≤ 3（**不许无限重试**）。
MAX_FALLBACKS = 2
#: 总尝试次数上限（首次 + 回退）。
MAX_ATTEMPTS = MAX_FALLBACKS + 1


# ═══════════════════════════ 路由表（写死）═══════════════════════════


#: **路由表本体**（**写死的常量** ⇒ 可测、可复现）。
#:
#: **每条路由**：
#: * `kind` —— 任务类型（英文名，接口认它）；
#: * `label` —— 中文标签（页面显示）；
#: * `note` —— 一句话说明（**给老大看的分工口径**）；
#: * `steps` —— 链路（`(执行器:模型, 显示名)` 的序列，**第一项优先**）。
#:
#: ⚠️ **步骤里的执行器串必须命中精选白名单**（`registry.CURATED_MODELS`）
#: ⇒ 否则派活时会被 `jobs.parse_executor` 拒掉（400）——
#: 那就等于「路由表写的第一条根本派不出去」⇒ 单测守着。
ROUTES: tuple[dict[str, Any], ...] = (
    {
        "kind": KIND_CODE,
        "label": KIND_LABELS[KIND_CODE],
        "note": "重活 / 多文件",
        "steps": (
            ("claude:claude-opus-5-5", "Opus 5.5"),
            ("claude:claude-fable-5-2", "Fable 5.2"),
            ("kimi:moonshot-cn/kimi-k3.1-pro", "Kimi K3.1 Pro"),
        ),
    },
    {
        "kind": KIND_REVIEW,
        "label": KIND_LABELS[KIND_REVIEW],
        "note": "跨家族只读审查（不与 code 同源；仅已验证的 Codex）",
        # TASK-072：自动 review 只保留**已验证**的 Codex 只读评审；
        # Antigravity 在 agenthub 里仍是 candidate（verified=False）⇒
        # 只能显式评测，**不得**进入任何自动路由 / 回退链。
        "steps": (
            ("agent:codex-cli", "Codex CLI"),
        ),
    },
    {
        "kind": KIND_LONG,
        "label": KIND_LABELS[KIND_LONG],
        "note": "1M 上下文 / 长文档",
        "steps": (
            ("kimi:moonshot-cn/kimi-k3.1-pro", "Kimi K3.1 Pro"),
            ("claude:claude-opus-5-5", "Opus 5.5"),
        ),
    },
    {
        "kind": KIND_FAST,
        "label": KIND_LABELS[KIND_FAST],
        "note": "快问快答 / 摘要",
        "steps": (
            ("deepseek:deepseek-flash", "DeepSeek Flash"),
            ("claude:claude-fable-5-2", "Fable 5.2"),
        ),
    },
    {
        "kind": KIND_DEFAULT,
        "label": KIND_LABELS[KIND_DEFAULT],
        "note": "未指定类型",
        "steps": (
            ("deepseek:deepseek-flash", "DeepSeek Flash"),
        ),
    },
)


# ═══════════════════════════ 读表 ═══════════════════════════


def list_routes() -> list[dict[str, Any]]:
    """路由表（**副本**）⇒ `[{"kind", "label", "note", "chain", "steps"}, …]`。

    * `chain` —— 执行器串的序列（**第一项优先**，后面的就是回退顺序）；
    * `steps` —— `{"executor", "label"}` 的序列（**页面画链路用**）。
    * 返回**副本** ⇒ 调用方改不动那张常量表。
    """
    out: list[dict[str, Any]] = []
    for route in ROUTES:
        steps = tuple(route.get("steps") or ())
        out.append(
            {
                "kind": str(route.get("kind") or ""),
                "label": str(route.get("label") or ""),
                "note": str(route.get("note") or ""),
                "chain": [str(executor) for executor, _label in steps],
                "steps": [
                    {"executor": str(executor), "label": str(label)}
                    for executor, label in steps
                ],
            }
        )
    return out


def routing_payload() -> dict[str, Any]:
    """`GET /api/routing` 的**完整响应体**。

    形状：`{"routes": [...], "kinds": [...], "max_attempts": 3, "max_fallbacks": 2}`。

    * **只读** —— 不改任何状态、不排任何活；
    * `kinds` —— 任务类型的名字与标签（页面下拉的数据源）。
    """
    return {
        "routes": list_routes(),
        # **下拉的顺序**（`KIND_MENU_ORDER`）⇒ 首屏默认「自动（默认）」。
        "kinds": [
            {"kind": kind, "label": KIND_LABELS.get(kind, kind)}
            for kind in KIND_MENU_ORDER
        ],
        "max_attempts": MAX_ATTEMPTS,
        "max_fallbacks": MAX_FALLBACKS,
    }


def normalize_kind(value: Any) -> str:
    """把页面传来的任务类型**规整**成表里的名字。

    * 空 / `None` ⇒ **空串**（=「没指定任务类型」）；
    * 大小写与首尾空白**不敏感**（`Code` ⇒ `code`）；
    * **不在表里** ⇒ 原样返回（**不猜**）⇒ 由调用方判非法并回 400。
    """
    text = str(value or "").strip().lower()
    return text


def route_of(kind: Any) -> dict[str, Any] | None:
    """查这个任务类型的路由（**查不到 ⇒ `None`**）。"""
    name = normalize_kind(kind)
    for route in list_routes():
        if route["kind"] == name:
            return route
    return None


def chain_of(kind: Any) -> tuple[str, ...]:
    """这个任务类型的**链路**（执行器串序列）；**查不到 ⇒ 空元组**。"""
    route = route_of(kind)
    if route is None:
        return ()
    return tuple(str(item) for item in route["chain"])


def step_label(executor: Any) -> str:
    """这个执行器串在路由表里的**显示名**（**查不到 ⇒ 原样返回**）。"""
    text = str(executor or "")
    for route in ROUTES:
        for executor_id, label in route.get("steps") or ():
            if str(executor_id) == text:
                return str(label)
    return text


def next_in_chain(kind: Any, current: Any) -> str:
    """链路里的**下一项**（**没有 ⇒ 空串** = 不该再回退了）。

    * `current` —— 本次用的执行器串；
    * 找不到 `current` 在链里的位置 ⇒ 返回**空串**（**不瞎猜下一项**）。
    """
    chain = chain_of(kind)
    if not chain:
        return ""
    text = str(current or "")
    for index, executor in enumerate(chain):
        if executor == text:
            if index + 1 >= len(chain):
                return ""
            return chain[index + 1]
    return ""


def chain_display(kind: Any) -> str:
    """链路的**一行显示**（如 `Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro`）。

    * 页面直接显示这句话 ⇒ 老大**看得见**这条活会怎么走。
    """
    route = route_of(kind)
    if route is None:
        return ""
    return " → ".join(str(item["label"]) for item in route["steps"])


def describe(kind: Any) -> Mapping[str, Any]:
    """一个任务类型的**摘要**（给 job 流水与 API 响应用）。"""
    route = route_of(kind)
    if route is None:
        return {}
    return {
        "kind": route["kind"],
        "label": route["label"],
        "chain": list(route["chain"]),
        "display": chain_display(kind),
    }


__all__ = [
    "KIND_CODE",
    "KIND_DEFAULT",
    "KIND_FAST",
    "KIND_LABELS",
    "KIND_LONG",
    "KIND_MENU_ORDER",
    "KIND_REVIEW",
    "KINDS",
    "MAX_ATTEMPTS",
    "MAX_FALLBACKS",
    "ROUTES",
    "chain_display",
    "chain_of",
    "describe",
    "list_routes",
    "next_in_chain",
    "normalize_kind",
    "route_of",
    "routing_payload",
    "step_label",
]
