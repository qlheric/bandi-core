"""FDE 路由真派单桥接内核（v0.8 · D-001 / D-003 / D-022 / D-023 / D-024）。

把 `v2/fde/agent_routing.py`、`v2/fde/capability_packs.py` 与 Console 真实派活链路
（`v2/console/policy.py`、`v2/console/server.py`）拧成一体：
1. **D-003 Draft 禁派单硬门**：`engagement.stage == "draft"` 时拒绝派发客户交付任务
   （`draft_engagement_dispatch_forbidden`）；
2. **权威密级只紧不松**：读取磁盘 `Engagement.data_level`，用 `policy.effective_data_level`
   合并任务/请求体等级，未定级或损坏按 `L3` fail-closed；
3. **D-023 岗位只读守卫**：校验 `capability_packs.validate_role_dispatch`，禁止向
   `independent_reviewer` 派发写类任务；
4. **D-022 能力与跨家族路由**：调用 `agent_routing.select_agent_for_role`，确保：
   - `L2/L3` 仅能命中 `deployment == "local"` 且本地隔离执行器（`worker:local-*`）的员工；
   - `independent_reviewer` 强制回避 `builder_model_family`（同源硬拒）；
   - `candidate`/`degraded`/`retired` 永不进入生产派单。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from v2.console import policy as policy_mod

from . import agent_routing, capability_packs, store


class DispatchBridgeError(ValueError):
    """FDE 真派单解析与策略门禁错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def is_local_executor(executor: Any) -> bool:
    """判断执行器串是否属于严格本地隔离执行器（遵循 TASK-059 不用 ollama，约定为 `worker:local-*`）。"""
    text = str(executor or "").strip().lower()
    return text.startswith("worker:local-") and len(text) > len("worker:local-")


def resolve_fde_dispatch(
    data_dir: Path,
    *,
    engagement_id: str,
    fde_role: str,
    task_type: str = "",
    requested_write: bool = False,
    task_data_level: str = "",
    builder_model_family: str = "",
    exclude_families: Sequence[str] | None = None,
    pinned_agent_id: str = "",
    prefer_low_cost: bool = False,
    allow_draft: bool = False,
    superbrain_root: Path | None = None,
) -> dict[str, Any]:
    """根据 Engagement 权威密级、岗位能力包与 AgentCard 路由出真实可执行派单计划。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise DispatchBridgeError("invalid", str(exc)) from exc

    try:
        engagement = store.load_engagement(Path(data_dir), eid)
    except (ValueError, TypeError, OSError) as exc:
        raise DispatchBridgeError("not_found", f"Engagement 不存在或无法读取：{eid}") from exc

    if engagement.stage == "draft" and not allow_draft:
        raise DispatchBridgeError(
            "draft_engagement_dispatch_forbidden",
            f"D-003 红线：Engagement {eid} 处于 draft 态，激活准入前禁止派发交付任务",
        )

    effective_level = policy_mod.effective_data_level(engagement.data_level, task_data_level)

    try:
        role_guard = capability_packs.validate_role_dispatch(
            fde_role,
            requested_write=requested_write,
            task_type=task_type,
        )
        pack = capability_packs.resolve_capability_pack(
            fde_role,
            superbrain_root=superbrain_root,
            include_knowledge=False,
        )
    except capability_packs.CapabilityPackError as exc:
        raise DispatchBridgeError(exc.code, str(exc)) from exc

    try:
        routed = agent_routing.select_agent_for_role(
            Path(data_dir),
            role=fde_role,
            data_level=effective_level,
            builder_model_family=builder_model_family,
            exclude_families=exclude_families,
            pinned_agent_id=pinned_agent_id,
            prefer_low_cost=prefer_low_cost,
        )
    except agent_routing.AgentRoutingError as exc:
        raise DispatchBridgeError(exc.code, str(exc)) from exc

    selected = routed["selected"]
    executor = str(selected.get("executor_ref") or "").strip()
    if not executor:
        raise DispatchBridgeError("invalid", f"选中员工 {selected['agent_id']} 缺少有效 executor_ref")

    # 双重兜底：L2/L3 绝不允许任何非本地执行器串流出（即使卡片被人工篡改）
    if effective_level in ("L2", "L3") and (selected.get("deployment") != "local" or not is_local_executor(executor)):
        raise DispatchBridgeError(
            "data_level_blocked",
            f"D-007 红线：effective_data_level={effective_level} 严禁派发非本地执行器 {executor}",
        )

    return {
        "engagement_id": eid,
        "engagement_stage": engagement.stage,
        "effective_data_level": effective_level,
        "fde_role": routed["role"],
        "selection_mode": routed["selection_mode"],
        "selected_agent": selected,
        "executor": executor,
        "deployment": selected["deployment"],
        "model_family": selected["model_family"],
        "eval_backed": bool(routed.get("eval_backed")),
        "origin": str(routed.get("origin") or selected.get("origin") or "registered"),
        "capability_pack": {
            "role": pack["role"],
            "title": pack["title"],
            "pack_sha256": pack["pack_sha256"],
            "readonly_only": role_guard["readonly_only"],
            "requires_cross_family_review": role_guard["requires_cross_family_review"],
            "allowed_tools": role_guard["allowed_tools"],
            "forbidden_actions": role_guard["forbidden_actions"],
        },
        "eligible_ids": routed["eligible_ids"],
        "excluded": routed["excluded"],
        "forbidden_families": routed["forbidden_families"],
    }


__all__ = [
    "DispatchBridgeError",
    "is_local_executor",
    "resolve_fde_dispatch",
]
