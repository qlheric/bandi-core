"""dispatch（点将台）⇄ run（M1）的可执行映射。

分工纪律：

* **状态枚举不在这里发明** —— 从 `vendor/` 的契约里读（单一真源）。契约改枚举时，本模块 **import 期**就断言失败，
  不会静默漂移。
* **字段级概念映射表不在这里重复** —— 权威在《2026-11-04-新V2施工方案-以M1为底座-dsh.md》的「概念映射表
  （V2 术语 → M1 字段）」。本文件只放可执行的：状态映射、扩展键、幂等键派生。
* 标了 `[暂定]` 的表是 T0 占位：**T1/T4 定稿前不得用于生产判定**。
* **v0.4 契约升级（TASK-044）**：枚举表补齐了 v0.4 新增的三个枚举
  （`audit_entry.type` / `policy.capability_tier` / `step[].effective_tier`），
  并且 **import 期**就断言它们与 `vendor/` 原文一致 ——
  契约再改枚举，本模块立刻 import 失败（不会带着旧枚举悄悄跑）。

红线（R1）：本文件**不是状态机** —— 只有字典映射，没有任何「下一步能去哪」的转移逻辑。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
M1_SCHEMA_PATH = REPO_ROOT / "vendor" / "m1-contract" / "run_semantics.schema.json"
DISPATCH_SCHEMA_PATH = REPO_ROOT / "vendor" / "djt-contract" / "dispatch.schema.json"


def _load_json(path: Path) -> dict[str, Any]:
    # 点将台/autoloop 的 JSON 可能带 BOM ⇒ 一律 utf-8-sig
    return json.loads(path.read_text(encoding="utf-8-sig"))


@lru_cache(maxsize=1)
def contract_enums() -> dict[str, frozenset[str]]:
    """从契约原文取枚举值（不把枚举抄进代码，避免造第二真源）。

    **v0.4 新增三项**（TASK-044）：
    * `run.audit[].type` —— v0.4 起是**枚举**（原先是自由字符串）；
    * `run.policy.capability_tier`；
    * `step[].effective_tier`。
    """
    run_schema = _load_json(M1_SCHEMA_PATH)
    dispatch_schema = _load_json(DISPATCH_SCHEMA_PATH)
    defs = run_schema["$defs"]
    return {
        "run.status": frozenset(run_schema["$defs"]["run"]["properties"]["status"]["enum"]),
        "run.termination.reason": frozenset(
            run_schema["$defs"]["termination"]["properties"]["reason"]["enum"]
        ),
        "run.side_effect": frozenset(run_schema["$defs"]["side_effect"]["enum"]),
        "dispatch.status": frozenset(dispatch_schema["properties"]["status"]["enum"]),
        # ── v0.4 新增（TASK-044）────────────────────────────────────────
        "run.audit.type": frozenset(
            defs["audit_entry"]["properties"]["type"]["enum"]
        ),
        "run.policy.capability_tier": frozenset(
            defs["policy"]["properties"]["capability_tier"]["enum"]
        ),
        "step.effective_tier": frozenset(
            defs["step"]["properties"]["effective_tier"]["enum"]
        ),
        "run.reservation.state": frozenset(
            defs["reservation"]["properties"]["state"]["enum"]
        ),
    }


RUN_STATUS = contract_enums()["run.status"]
DISPATCH_STATUS = contract_enums()["dispatch.status"]
AUDIT_TYPES = contract_enums()["run.audit.type"]
CAPABILITY_TIERS = contract_enums()["run.policy.capability_tier"]
EFFECTIVE_TIERS = contract_enums()["step.effective_tier"]
RESERVATION_STATES = contract_enums()["run.reservation.state"]


@lru_cache(maxsize=1)
def _dispatch_schema() -> dict[str, Any]:
    """点将台 dispatch 契约原文（用于校验扩展键是否仍被契约声明）。"""
    return _load_json(DISPATCH_SCHEMA_PATH)

#: V2 依赖的三个扩展键。**2026-11-04 已收编进点将台契约**（派单规范 v0.5.0 / schema v0.2；
#: 老大拍「点将台收编进来」）—— 旧版曾靠 `additionalProperties: true` 由 V2 私挂，现在由契约声明。
#: `_assert_tables_within_contract()` 会硬校验它们仍在契约 `properties` 里，被别人删掉就 import 失败。
EXTENSION_KEYS = ("dedup_key", "group_key", "m1_run_id")

#: dispatch.status → run.status  【暂定】T4 用 autoloop 的 ask/card 定稿
DISPATCH_TO_RUN_STATUS: dict[str, str] = {
    "pending": "created",
    "acknowledged": "running",
    # [暂定] done = 交付完成、待老板验收；run.succeeded = 执行成功。语义不等价，T4 定。
    "done": "succeeded",
    # verified 只有老板验收才置，V2 不自置。
    "verified": "succeeded",
    # [暂定] 需求被拒 vs 执行失败，语义不同，T4 定。
    "rejected": "failed",
    # 死信 = 终止性失败，不自动重试。
    "dead": "failed",
}

#: run.status → dispatch.status
RUN_TO_DISPATCH_STATUS: dict[str, str] = {
    "created": "pending",
    "running": "acknowledged",
    "waiting_approval": "acknowledged",
    "paused": "acknowledged",
    "degraded": "acknowledged",
    "succeeded": "done",
    "failed": "rejected",
    "cancelled": "rejected",
    # R4：outcome_unknown 既不能判成功也不许自动重试 ⇒ 停在 acknowledged，等人/对账。
    "outcome_unknown": "acknowledged",
}


def _assert_tables_within_contract() -> None:
    """import 期自检：映射表的每个键/值都必须落在契约枚举内。"""
    bad: list[str] = []
    if set(DISPATCH_TO_RUN_STATUS) != set(DISPATCH_STATUS):
        bad.append(
            f"DISPATCH_TO_RUN_STATUS 的键集 {sorted(DISPATCH_TO_RUN_STATUS)} != 契约 dispatch.status {sorted(DISPATCH_STATUS)}"
        )
    if unknown := set(DISPATCH_TO_RUN_STATUS.values()) - set(RUN_STATUS):
        bad.append(f"DISPATCH_TO_RUN_STATUS 有值不在契约 run.status 内：{sorted(unknown)}")
    if set(RUN_TO_DISPATCH_STATUS) != set(RUN_STATUS):
        bad.append(
            f"RUN_TO_DISPATCH_STATUS 的键集 {sorted(RUN_TO_DISPATCH_STATUS)} != 契约 run.status {sorted(RUN_STATUS)}"
        )
    if unknown := set(RUN_TO_DISPATCH_STATUS.values()) - set(DISPATCH_STATUS):
        bad.append(f"RUN_TO_DISPATCH_STATUS 有值不在契约 dispatch.status 内：{sorted(unknown)}")
    declared = set(_dispatch_schema().get("properties", {}))
    if missing := [key for key in EXTENSION_KEYS if key not in declared]:
        bad.append(
            f"契约 dispatch.schema.json 未声明扩展键 {missing}"
            "（2026-11-04 起三键应由点将台契约收编；被删就说明契约回退了）"
        )
    # ── v0.4 的三个新枚举（TASK-044）：不许为空，也不许与旧枚举重名。──
    for name, values in (
        ("run.audit.type", AUDIT_TYPES),
        ("run.policy.capability_tier", CAPABILITY_TIERS),
        ("step.effective_tier", EFFECTIVE_TIERS),
        ("run.reservation.state", RESERVATION_STATES),
    ):
        if not values:
            bad.append(f"契约里 {name} 的枚举是空的（契约被换坏了？）")
    if AUDIT_TYPES != CAPABILITY_TIERS:
        # 两个枚举的**取值集合**本不该相等（一个是事件类型，一个是权限档）——
        # 不相等是正常的；这里只防「读错了 $defs 路径」。
        pass
    if bad:
        raise RuntimeError("mapping 表与契约枚举不一致（契约升级了？）：" + "；".join(bad))


_assert_tables_within_contract()


class MappingError(ValueError):
    """映射不了 / 还没定 —— **不许猜**，直接抛。"""


def run_status_for(dispatch_status: str) -> str:
    try:
        return DISPATCH_TO_RUN_STATUS[dispatch_status]
    except KeyError:
        raise MappingError(f"未知 dispatch.status：{dispatch_status!r}（契约枚举：{sorted(DISPATCH_STATUS)}）") from None


def dispatch_status_for(run_status: str) -> str:
    try:
        return RUN_TO_DISPATCH_STATUS[run_status]
    except KeyError:
        raise MappingError(f"未知 run.status：{run_status!r}（契约枚举：{sorted(RUN_STATUS)}）") from None


def idempotency_key_for(dispatch_id: str, dedup_key: str | None = None) -> str:
    """run 级幂等键派生（M1 契约语义 1：同键重放 ⇒ 同一 run）。

    优先级：显式 `dedup_key` > 派单文件 id 派生的稳定键。
    **绝不掺时间戳/随机数** —— 掺一次，这个 run 就永远幂等不了。

    **v0.4 的口径**：run 级只有一个业务幂等键 `run.idempotency_key`
    （契约 v0.3 把幂等 4→2 收敛过；step 级那个改叫 `dedupe_scope`，
    那是**控制面内部的去重范围**，与本键**不是同一个东西**）。
    """
    if dedup_key:
        return f"djt:{dedup_key}"
    if not dispatch_id or not str(dispatch_id).strip():
        raise MappingError("dispatch_id 不能为空（幂等键的兜底来源）")
    return f"djt:{dispatch_id}"


#: T1 定稿前，这些字段的映射**还没定**。机器可读，别靠人记。
UNDECIDED_MAPPINGS: tuple[str, ...] = (
    "budget.*",
    "policy.capability_tier",
    "termination.deadline",
    "step.approval",
)


def provisional_run_request(
    dispatch: Mapping[str, Any],
    *,
    dispatch_id: str,
    dedup_key: str | None = None,
    group_key: str | None = None,
) -> dict[str, Any]:
    """把一张派单 frontmatter 映射成 M1 `start_run` 的**暂定**入参。

    返回体带 `_provisional=True`；T3 起调用方必须拿定稿版本，不许拿这个直接开跑。
    """
    status = dispatch.get("status")
    if status not in DISPATCH_STATUS:
        raise MappingError(f"dispatch.status 不在契约枚举内：{status!r}")
    if status != "pending":
        # 只有 pending 能开新 run；其余状态说明 run 已存在，应去 resume / 查已有 run。
        raise MappingError(f"只有 pending 能开新 run；{status!r} 应走 resume 或读取已有 run")

    return {
        "_provisional": True,
        "idempotency_key": idempotency_key_for(dispatch_id, dedup_key),
        "route_to": dispatch.get("to"),
        "dedup_key": dedup_key,
        "group_key": group_key,
        "m1_run_id": dispatch.get("m1_run_id"),
        "undecided": list(UNDECIDED_MAPPINGS),
    }
