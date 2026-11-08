"""v0.5.0 快照构造与**旧→新字段映射**（V2 侧对契约演进的适配层）。

## 为什么有这一个模块

契约从 v0.2 一路升到 v0.5（`vendor/m1-contract/`），字段改了一批：

| 旧（v0.2） | 新（v0.4 / v0.5） |
|---|---|
| `step` 是**单对象** | `step` 是**数组** |
| `audit[].ts`（ISO 字符串） | `audit[].ts_ms`（**epoch 毫秒整数**，进哈希） |
| `step[].idempotency_scope` | `step[].dedupe_scope`（可空） |
| `tools[].idempotency_key_template` | `tools[].dedupe_key_template` |
| `run.error = {"code":"none"}` | `run.error = null`（无错时显式为 null） |
| —— | `run.side_effect_unknown`（boolean，新增必填） |
| —— | `run.reservations[]`（数组，新增必填，可空） |
| —— | `step[].effective_tier`（= `min(policy.capability_tier, tool.tier)`，新增必填） |
| `audit[].type` 自由字符串 | `audit[].type` **枚举**（新增 `state_transition`） |
| `spec.version` 是 `const` | `spec.version` 是**版本集合** |
| —— | **v0.5**：`tools[].annotations`（MCP ToolAnnotations 四键，新增必填） |
| `audit[].payload.result`（自由串） | **v0.5**：`audit[].payload.result_digest`（64 位小写 hex） |

**这两张表在本仓只此一份**（`V04_FIELD_MIGRATIONS` / `V05_FIELD_MIGRATIONS`），
且**每一条都由单元测试对着契约原文核过**
（`tests/unit/test_snapshot_migration.py` / `tests/unit/test_contract_v05.py`）
⇒ 契约再改，这张表会立刻红 —— 它不会悄悄变成第二真源。

## 三条纪律

* **R1**：本模块**不是状态机** —— 它只造「形状正确」的数据，不推进任何状态。
* **R2**：本模块**不算预算、不判幂等、不做状态裁决** —— 那是 M1 的活。
  本模块造的审计条目是**形状示例**：链上的 `hash` 用**与纪律⑤ 同一个公式**算出来
  （`contract_check.audit_hash`），这样 stub 快照自己就能过链校验；
  **不编造业务事实**（不编假的 `reservations` 条目、不编状态转移留痕）。
* **不造数**：缺字段就是缺字段 —— 宁可留空数组，也不编一个假的条目。

## v0.5 的两条新纪律在本模块的落法

1. **工具注解**：`tool_entry.annotations` 四键必填。本模块**按 `tier`/`side_effect`
   反推**四个 hint（`mapping.annotations_for_tier_side_effect`）——
   反推与校验器的正推**互逆**（映射规则只有一份，在 `mapping.py`）。
2. **结果摘要**：审计载荷里**不再放 `result` 自由文本**，改 `result_digest`
   （`sha256(args canonical bytes)`，口径与 `args_digest` 同一套 ⇒ 复用实现，不另写一套）。
"""

from __future__ import annotations

from typing import Any, Mapping

from .contract_check import (
    GENESIS_HASH,
    TIER_ORDER,
    args_digest,
    audit_hash,
    contract_version,
    result_digest,
)
from .mapping import annotations_for_tier_side_effect, side_effect_for_tier

#: stub 用的权限档（能力上限）。`read` = 最保守的那档（不会凭空授权写操作）。
STUB_POLICY_TIER = "read"

#: stub 用的工具档（与 `STUB_POLICY_TIER` 同档 ⇒ `effective_tier` 仍为 `read`）。
STUB_TOOL_TIER = "read"

#: stub 用的工具名（一眼看出是假数据，不会被误读成真工具）。
STUB_TOOL_NAME = "stub.tool"

#: stub 的价格快照 id —— 一眼能看出「这是没接线的数据」。
STUB_PRICE_SNAPSHOT = "stub/not-connected"

#: stub 的执行框架标识（契约 v0.3 起 `spec.framework` 是**自由字符串**，不是枚举）。
STUB_FRAMEWORK = "v2-stub"

#: stub 审计条目的时间戳（**写死的常量**，不掺时间戳 ⇒ 同一份快照永远逐字节相同）。
STUB_TS_MS = 1_700_000_000_000

#: stub 的 step id（审计条目要引用它）。
STUB_STEP_ID = "step_0"

#: stub 的工具入参（**假数据**，只用来算 `args_digest`）。
STUB_ARGS_VALUE: dict[str, Any] = {"path": "reports/summary.md"}

#: stub 的工具结果（**假数据**，只用来算 `result_digest`）。
STUB_RESULT_VALUE: dict[str, Any] = {"ok": True, "items": []}

#: 旧→新的字段映射表（**机器可读**；每条都由单元测试对着契约核过）。
#:
#: 每一项 = `(旧路径, 新路径, 说明)`。
V04_FIELD_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("step", "step[]", "step 由单对象改成数组（minItems≥1）"),
    ("run.audit[].ts", "run.audit[].ts_ms", "时间戳改 epoch 毫秒整数，且参与哈希"),
    ("step[].idempotency_scope", "step[].dedupe_scope", "改名；允许 null"),
    (
        "run.tools[].idempotency_key_template",
        "run.tools[].dedupe_key_template",
        "改名（幂等 4→2，只剩 run 级业务键 + step 级去重范围）",
    ),
    ("run.error.code=none", "run.error=null", "去掉 'none' 哨兵；无错时整个字段为 null"),
    ("——", "run.side_effect_unknown", "新增必填；outcome_unknown 的读侧事实"),
    ("——", "run.reservations[]", "新增必填（可空数组）；reserve→settle 结构化留痕"),
    ("——", "step[].effective_tier", "新增必填；= min(policy.capability_tier, tool.tier)"),
    ("run.audit[].type（自由串）", "run.audit[].type（枚举）", "枚举只增不删；新增 state_transition"),
    ("spec.version（const）", "spec.version（版本集合）", "新增版本只改契约这一处"),
)

#: **v0.5** 的字段映射表（同一形状：`(旧路径, 新路径, 说明)`）。
V05_FIELD_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    (
        "——",
        "run.tools[].annotations",
        "新增必填；MCP ToolAnnotations 四键（readOnly/destructive/idempotent/openWorld）",
    ),
    (
        "run.audit[].payload.result",
        "run.audit[].payload.result_digest",
        "自由文本删；改 64 位小写 hex 摘要（原文走 extra 逃生舱、不参与哈希）",
    ),
)


def effective_tier_for(policy_tier: str, tool_tier: str) -> str:
    """`min(policy.capability_tier, tool.tier)`（顺序 read < write < destructive）。

    **这是契约纪律⑥ 的裁决口径**（`vendor/m1-contract/CONFORMANCE.md` §3.6）——
    本模块只做**算**，不做「该不该放行」的判定（那是控制面策略执行器的活）。
    """
    if policy_tier not in TIER_ORDER or tool_tier not in TIER_ORDER:
        raise ValueError(
            f"权限档不在契约枚举内：policy={policy_tier!r} tool={tool_tier!r}"
            f"（合法取值：{sorted(TIER_ORDER)}）"
        )
    return min((policy_tier, tool_tier), key=lambda tier: TIER_ORDER[tier])


def side_effect_for(policy_tier: str, tool_tier: str) -> str:
    """stub 工具的 `side_effect`（**由 `tier` 推**，不写死）。

    **为什么不能写死**：契约 §3.8.2 的映射规则要求注解与 `tier`/`side_effect` 自洽
    ⇒ 改了 `tier` 就必须跟着改 `side_effect`，否则造出来的快照**自己判自己红**。
    """
    return side_effect_for_tier(tool_tier)


def tool_entry(
    tool: str,
    tier: str,
    side_effect: str,
    *,
    args_schema: Mapping[str, Any] | None = None,
    dedupe_key_template: str | None = None,
    result_budget_bytes: int = 4096,
    open_world: bool = True,
) -> dict[str, Any]:
    """造一个**合法的工具目录条目**（契约 `$defs/tool_entry`，v0.5.0）。

    * `annotations` 四键由 `tier` + `side_effect` **反推**（`mapping` 里那份映射表的
      **反向**）⇒ 造出来的条目**必然**过纪律⑨（校验器的正推与这里的反推互逆）；
    * `tier` / `side_effect` 不是自洽组合 ⇒ `ValueError`（**不许凑一个能过的注解**）。
    """
    annotations = annotations_for_tier_side_effect(
        tier, side_effect, open_world=open_world
    )
    return {
        "tool": tool,
        "tier": tier,
        "annotations": annotations,
        "args_schema": dict(args_schema) if args_schema is not None else {"type": "object"},
        "side_effect": side_effect,
        "dedupe_key_template": dedupe_key_template
        or f"run/{{run_id}}/step/{{step_id}}/{tool}",
        "result_budget_bytes": result_budget_bytes,
    }


def audit_entry(
    *,
    run_id: str,
    seq: int = 0,
    ts_ms: int = STUB_TS_MS,
    type: str = "tool_call",
    step_id: str = STUB_STEP_ID,
    attempt: int = 1,
    tool: str = STUB_TOOL_NAME,
    args: Any = None,
    result: Any = None,
    reason: str = "",
    extra: Mapping[str, Any] | None = None,
    prev_hash: str = GENESIS_HASH,
) -> dict[str, Any]:
    """造一条**合法的审计条目**（契约 `$defs/audit_entry`，v0.5.0）。

    * **v0.5：结果只以 `result_digest` 表达**（`sha256` of args-canonical bytes），
      **不再放 `result` 自由文本**（自由文本参与哈希 ⇒ 不可复现）；
    * `args` 同理只留 `args_digest`；
    * `hash` 用**纪律⑤ 的同一个公式**算（`contract_check.audit_hash`）
      ⇒ 造出来的链**自己能过链校验**；
    * 人可读的原文 ⇒ 走 `extra` 逃生舱（**不参与哈希**）。
    """
    payload: dict[str, Any] = {"tool": tool}
    if args is not None:
        payload["args_digest"] = args_digest(args)
    if result is not None:
        payload["result_digest"] = result_digest(result)
    if reason:
        payload["reason"] = reason
    if extra:
        payload["extra"] = dict(extra)

    entry: dict[str, Any] = {
        "seq": seq,
        "ts_ms": ts_ms,
        "type": type,
        "run_id": run_id,
        "step_id": step_id,
        "attempt": attempt,
        "payload": payload,
        "prev_hash": prev_hash,
    }
    # hash 依赖 prev_hash ⇒ 先占位再算（纪律⑤ 的公式把 prev_hash 算进去）。
    entry["hash"] = audit_hash(entry)
    return entry


def stub_run_snapshot(run_id: str, *, idempotency_key: str = "") -> dict[str, Any]:
    """造一份**合法的 run 快照**（`$defs/run` 形状，v0.5.0）。

    字段不是我们发明的：取 `vendor/m1-contract/fixtures/valid/run_created.json`
    的**最小合法子集**，并由
    `tests/conformance/test_mapping.py::test_stub_run_snapshot_conforms_to_contract`
    对着契约验 —— 契约改字段时那个测试立刻红，stub 不会悄悄变成第二真源。

    **v0.5**：
    * `tools[]` 带一条**带 `annotations`** 的条目（四键齐全，由 tier/side_effect 反推）；
    * `audit[]` 带一条**用 `result_digest`** 的条目（不再放 `result` 自由文本）。
    """
    return {
        "run_id": run_id,
        "status": "created",
        "clock": "wall",
        "idempotency_key": idempotency_key or f"stub-{run_id}",
        "policy": {
            "capability_tier": STUB_POLICY_TIER,
            "max_attempts": 1,
            "retry_profile": {
                "name": "model_only",
                "max_attempts": 1,
                "backoff_ms": 0,
                "retryable_tools": [],
            },
        },
        "budget": {
            "max_steps": 0,
            "max_tool_calls": 0,
            "max_tokens": 0,
            "max_cost_usd": 0,
            "currency": "USD",
            "price_snapshot_id": STUB_PRICE_SNAPSHOT,
        },
        "termination": {"reason": "completed"},
        # v0.3 起：没有错误时**整个字段为 null**（不再用 code="none" 哨兵）。
        "error": None,
        # v0.3 起：status=outcome_unknown ⇔ true；created ⇒ false。
        "side_effect_unknown": False,
        # v0.5：审计载荷的结果用 `result_digest`（64 位小写 hex），不放自由文本。
        "audit": [
            audit_entry(
                run_id=run_id,
                tool=STUB_TOOL_NAME,
                args=STUB_ARGS_VALUE,
                result=STUB_RESULT_VALUE,
                reason="stub",
            )
        ],
        # v0.5：工具条目带 `annotations`（MCP ToolAnnotations 四键）。
        "tools": [
            tool_entry(
                STUB_TOOL_NAME,
                STUB_TOOL_TIER,
                side_effect_for(STUB_POLICY_TIER, STUB_TOOL_TIER),
            )
        ],
        # v0.3 起：预算预留/结算留痕（可为空数组 —— **没有就留空，不编条目**）。
        "reservations": [],
    }


def stub_document(run_id: str, *, idempotency_key: str = "") -> dict[str, Any]:
    """造一份**合法的完整文档**（`spec` + `run` + `step[]`，v0.5.0）。

    **为什么要单独造整份文档**：run 快照（`$defs/run`）里**没有** `step` 数组，
    所以「`step` 是数组」「`effective_tier` = `min(policy, tool)`」这两条
    **在 run 快照上无从校验** ⇒ 得有一份带 `step` 的文档才能验。

    * `spec.version` 取**契约当前版本**（从权威转移表读 ⇒ 不写死）；
    * `step[].dedupe_scope` 用新名（不是旧的 `idempotency_scope`）；
    * `step[].effective_tier` 由 `effective_tier_for` **算**出来（不是写死的）；
    * 审计**只放一条工具调用条目**（不编状态转移留痕 —— 那是控制面的活）。
    """
    run = stub_run_snapshot(run_id, idempotency_key=idempotency_key)
    scope = f"{run['run_id']}/step_0/{STUB_TOOL_NAME}"
    step = {
        "step_id": "step_0",
        "attempt": 1,
        "side_effect": side_effect_for(STUB_POLICY_TIER, STUB_TOOL_TIER),
        # v0.3 起：控制面分配的去重范围（**新名**），可为 null。
        "dedupe_scope": scope,
        # v0.3 起：生效权限档 = min(policy, tool)。
        "effective_tier": effective_tier_for(STUB_POLICY_TIER, STUB_TOOL_TIER),
        "approval": {"required": False, "status": "approved"},
        "args": {},
        "granted": {
            "deadline_at_ms": 0,
            "deadline_ms": 0,
            "clock": "wall",
            "scope": scope,
        },
        "grant_request": {
            "run_id": run["run_id"],
            "step_id": "step_0",
            "attempt": 1,
            "dedupe_scope": scope,
            "tool": STUB_TOOL_NAME,
            "args": {},
        },
    }
    return {
        "spec": {
            "version": contract_version(),
            "clock": "wall",
            "framework": STUB_FRAMEWORK,
        },
        "run": run,
        "step": [step],
    }


def document_from_run_snapshot(
    snapshot: Mapping[str, Any],
    steps: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """M1 回的 **run 快照** ⇒ 一份**可校验的完整文档**（补 `spec` 与 `step`）。

    * `spec` 用契约当前版本 + `run.clock`（**从快照读**，不猜）；
    * `step` 缺省给**空数组** —— 但契约要求 `minItems ≥ 1`
      ⇒ 调用方若要「完整合法」必须自己传 `steps`
      （**不编一个假 step 出来**）；
    * 其余字段**原样透传**（不重命名、不补默认值）。
    """
    clock = snapshot.get("clock")
    if not isinstance(clock, str) or not clock:
        raise ValueError("run 快照里没有 clock（spec.clock 要从它读）")
    return {
        "spec": {
            "version": contract_version(),
            "clock": clock,
            "framework": STUB_FRAMEWORK,
        },
        "run": dict(snapshot),
        "step": [dict(step) for step in (steps or [])],
    }
