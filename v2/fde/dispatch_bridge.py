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

from . import agent_routing, capability_packs, egress_guard, plugin_mount, store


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
    superbrain_root: Path | None = None,
) -> dict[str, Any]:
    """根据 Engagement 权威密级、岗位能力包与 AgentCard 路由出真实可执行派单计划。"""
    try:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise DispatchBridgeError("invalid", str(exc)) from exc

    if not store.engagement_exists(Path(data_dir), eid):
        raise DispatchBridgeError("not_found", f"Engagement 不存在：{eid}")
    try:
        engagement = store.load_engagement(Path(data_dir), eid)
    except (ValueError, TypeError, OSError) as exc:
        raise DispatchBridgeError("corrupt", f"Engagement 数据损坏无法读取：{eid}") from exc

    if engagement.stage == "draft":
        raise DispatchBridgeError(
            "draft_engagement_dispatch_forbidden",
            f"D-003 红线：Engagement {eid} 处于 draft 态，激活准入前禁止派发交付任务",
        )

    effective_level = policy_mod.effective_data_level(engagement.data_level, task_data_level)
    if effective_level not in agent_routing.DATA_LEVELS:
        raise DispatchBridgeError(
            "data_level_blocked",
            f"D-007 红线：未知或非法数据密级 {effective_level!r}，fail-closed 拒绝派单",
        )

    # v2.2 统一门禁汇流口：加载已挂载插件快照，强制校验密级交集与 requires_local_only
    try:
        mount_loaded = plugin_mount.load_active_mount(Path(data_dir), eid)
    except plugin_mount.PluginMountError as exc:
        raise DispatchBridgeError(exc.code, str(exc)) from exc

    requires_local_only = False
    mount_meta: dict[str, Any] | None = None
    if mount_loaded is not None:
        msnap = mount_loaded["snapshot"]
        allowed_lv = list(msnap.get("effective_allowed_data_levels") or [])
        if effective_level not in allowed_lv:
            raise DispatchBridgeError(
                "plugin_data_level_incompatible",
                f"有效密级 {effective_level} 不在已挂载插件允许交集 {allowed_lv} 内，fail-closed 拒单",
            )
        requires_local_only = bool(msnap.get("effective_requires_local_only", False))
        mount_meta = {
            "active_bundle_sha256": mount_loaded["active_bundle_sha256"],
            "trust_tier": str(msnap.get("trust_tier") or ""),
            "requires_local_only": requires_local_only,
            "allowed_data_levels": allowed_lv,
            "allowed_local_tools": list(plugin_mount.resolve_allowed_local_tools(fde_role, mount_loaded)),
            "effective_forbidden_actions": list(plugin_mount.effective_forbidden_actions_for_role(fde_role, mount_loaded)),
        }

    egress_doc = egress_guard.load_egress_policy(Path(data_dir), eid)
    if egress_doc.get("status") == "corrupt":
        raise DispatchBridgeError(
            "egress_policy_corrupt",
            f"出口策略文件损坏（fail-closed 拒单）：{egress_doc.get('error', '')}",
        )
    if egress_doc.get("configured") and egress_doc.get("code_egress_policy") == "strict_local_only":
        requires_local_only = True
        if mount_meta is not None:
            mount_meta["requires_local_only"] = True

    routing_level = "L2" if (requires_local_only and effective_level == "L1") else effective_level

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

    # D-022 跨模型家族硬门：independent_reviewer 必须声明需回避的 builder_model_family 或 exclude_families
    clean_builder_family = str(builder_model_family or "").strip()
    clean_excludes = [str(f).strip() for f in (exclude_families or ()) if isinstance(f, str) and str(f).strip()]
    if role_guard["role"] == "independent_reviewer" and not clean_builder_family and not clean_excludes:
        raise DispatchBridgeError(
            "builder_family_required",
            "D-022 跨家族硬门：independent_reviewer 派单必须提供 builder_model_family 或 exclude_families",
        )

    try:
        routed = agent_routing.select_agent_for_role(
            Path(data_dir),
            role=fde_role,
            data_level=routing_level,
            builder_model_family=clean_builder_family,
            exclude_families=clean_excludes or None,
            pinned_agent_id=pinned_agent_id,
            prefer_low_cost=prefer_low_cost,
        )
    except agent_routing.AgentRoutingError as exc:
        raise DispatchBridgeError(exc.code, str(exc)) from exc

    selected = routed.get("selected")
    if not isinstance(selected, dict):
        raise DispatchBridgeError("corrupt", "路由返回的员工卡结构非法")
    agent_id = str(selected.get("agent_id") or "").strip()
    deployment = str(selected.get("deployment") or "").strip()
    model_family = str(selected.get("model_family") or "").strip()
    executor = str(selected.get("executor_ref") or "").strip()
    if not agent_id or not deployment or not model_family or not executor:
        raise DispatchBridgeError("corrupt", f"选中员工 {agent_id or '<unknown>'} 缺少关键路由字段")

    # 双重兜底：只读岗位严禁选中非只读员工
    if role_guard["readonly_only"] and not bool(selected.get("readonly_only")):
        raise DispatchBridgeError(
            "role_readonly_violation",
            f"岗位 {role_guard['role']} 严禁路由至非只读员工 {agent_id}",
        )

    # 双重兜底（fail-closed）：非 L1 密级或已挂载插件强制 requires_local_only 时绝不允许非本地执行器流出
    if (effective_level != "L1" or requires_local_only) and (deployment != "local" or not is_local_executor(executor)):
        raise DispatchBridgeError(
            "data_level_blocked",
            f"D-007 红线：effective_data_level={effective_level}, requires_local_only={requires_local_only} 严禁派发非本地执行器 {executor}",
        )

    result_payload = {
        "engagement_id": eid,
        "engagement_stage": engagement.stage,
        "effective_data_level": effective_level,
        "requires_local_only": requires_local_only,
        "fde_role": routed["role"],
        "selection_mode": routed["selection_mode"],
        "selected_agent": selected,
        "executor": executor,
        "deployment": deployment,
        "model_family": model_family,
        "eval_backed": bool(routed.get("eval_backed")),
        "origin": str(routed.get("origin") or selected.get("origin") or "unknown"),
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
        "egress_policy": {
            "code_egress_policy": egress_doc["code_egress_policy"],
            "configured": bool(egress_doc["configured"]),
            "zdr_claim_forbidden": True,
        },
    }
    if mount_meta is not None:
        result_payload["plugin_mount"] = mount_meta
    return result_payload


__all__ = [
    "DispatchBridgeError",
    "is_local_executor",
    "resolve_fde_dispatch",
]
