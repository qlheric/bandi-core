"""D-023 / D-024 五岗位能力包（Capability Pack）与 SuperBrain 只读知识挂载（v0.8）。

设计边界：
1. 五大 FDE 固定岗位（`fde_lead` / `discovery_ard` / `builder` / `independent_reviewer` / `ops_handover`）
   各自声明明确的能力边界：允许工具白名单、禁止动作、是否只读（`readonly_only`）、
   是否强制跨模型家族评审（`requires_cross_family_review`）、默认评测门槛与 SuperBrain 知识检索关键词；
2. 知识挂载严格复用 `v2.knowledge.superbrain`（只读扫描 `status=live` 且未过期条目，
   工作区只写指针 + hash，**绝不复制知识正文、绝不写回 vault**）；
3. 离线/气隙或无 SuperBrain 目录时优雅降级为 `knowledge_status="unavailable"`，不崩溃、不捏造知识条目。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from v2.knowledge import superbrain as sb_mod

from .agent_routing import FDE_ROLES, MIN_VERIFIED_PASS_RATE
from .fs_lock import atomic_write_json

PACK_SCHEMA_VERSION = "0.8.0"


class CapabilityPackError(ValueError):
    """岗位能力包校验、只读守卫或知识挂载错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


@dataclass(frozen=True)
class CapabilityPack:
    role: str
    title: str
    summary: str
    human_led: bool
    readonly_only: bool
    requires_cross_family_review: bool
    allowed_tools: tuple[str, ...]
    forbidden_actions: tuple[str, ...]
    default_eval_suite: str
    required_pass_rate: float
    knowledge_queries: tuple[str, ...]
    knowledge_categories: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": PACK_SCHEMA_VERSION,
            "role": self.role,
            "title": self.title,
            "summary": self.summary,
            "human_led": self.human_led,
            "readonly_only": self.readonly_only,
            "requires_cross_family_review": self.requires_cross_family_review,
            "allowed_tools": list(self.allowed_tools),
            "forbidden_actions": list(self.forbidden_actions),
            "default_eval_suite": self.default_eval_suite,
            "required_pass_rate": self.required_pass_rate,
            "knowledge_queries": list(self.knowledge_queries),
            "knowledge_categories": list(self.knowledge_categories),
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        payload["pack_sha256"] = hashlib.sha256(canonical).hexdigest()
        return payload


_PACKS: dict[str, CapabilityPack] = {
    "fde_lead": CapabilityPack(
        role="fde_lead",
        title="FDE Lead（交付负责人 / 治理拍板）",
        summary="人类主导范围拍板、紧急变更首签、客户边界协商与最终放行决策，不替代代码构建或独立评审。",
        human_led=True,
        readonly_only=False,
        requires_cross_family_review=False,
        allowed_tools=("read_file", "fde_cli", "portal_release", "cr_emergency_lead", "operator_manage"),
        forbidden_actions=("auto_accept_client_delivery", "self_review_eval", "ddl_execute"),
        default_eval_suite="tests/unit/test_fde_v07_security_redteam.py",
        required_pass_rate=MIN_VERIFIED_PASS_RATE,
        knowledge_queries=("验收", "项目管理", "交付"),
        knowledge_categories=("10-岗位", "40-治理"),
    ),
    "discovery_ard": CapabilityPack(
        role="discovery_ard",
        title="Discovery & ARD（需求考古与边界契约）",
        summary="负责现场考古、数据机会评估、ARD/AC/非目标编写与证伪条件设计，禁止直接修改客户生产库。",
        human_led=False,
        readonly_only=False,
        requires_cross_family_review=True,
        allowed_tools=("read_file", "grep", "glob", "discovery_brief", "ard_draft", "data_opportunity_assess"),
        forbidden_actions=("ddl_execute", "prod_db_write", "publish_without_lock"),
        default_eval_suite="tests/unit/test_fde_discovery.py",
        required_pass_rate=MIN_VERIFIED_PASS_RATE,
        knowledge_queries=("产品经理", "需求", "数据分析"),
        knowledge_categories=("10-岗位", "20-能力域"),
    ),
    "builder": CapabilityPack(
        role="builder",
        title="Builder（隔离构建与补丁实现）",
        summary="在隔离 worktree 内按锁定 AC 实现代码/规则/配置与回归单测，产出冻结 commit SHA 供跨家族评审。",
        human_led=False,
        readonly_only=False,
        requires_cross_family_review=True,
        allowed_tools=("read_file", "edit_file", "write_file", "run_tests", "eval_run"),
        forbidden_actions=("self_review_own_diff", "bypass_data_level", "ddl_execute", "force_push"),
        default_eval_suite="tests/unit/test_fde_v07_integrity_and_convergence.py",
        required_pass_rate=MIN_VERIFIED_PASS_RATE,
        knowledge_queries=("架构", "后端", "测试"),
        knowledge_categories=("10-岗位", "30-工程"),
    ),
    "independent_reviewer": CapabilityPack(
        role="independent_reviewer",
        title="Independent Reviewer（跨模型家族独立只读评审）",
        summary="严格只读审查代码 diff、契约漂移、安全红线与评测产物，必须与 Builder 属于不同模型家族。",
        human_led=False,
        readonly_only=True,
        requires_cross_family_review=True,
        allowed_tools=("read_file", "grep", "glob", "git_diff_readonly", "eval_verify_readonly"),
        forbidden_actions=("edit_file", "write_file", "git_commit", "ddl_execute", "same_family_review"),
        default_eval_suite="tests/unit/test_fde_v06_agent_routing_and_counterfactual.py",
        required_pass_rate=MIN_VERIFIED_PASS_RATE,
        knowledge_queries=("审查", "验收", "测试"),
        knowledge_categories=("10-岗位", "40-治理"),
    ),
    "ops_handover": CapabilityPack(
        role="ops_handover",
        title="Ops & Handover（私有化部署、备份演练与移交运维）",
        summary="负责离线气隙打包、备份恢复演练、回滚 Runbook 验证、交接演练与 Operate 漂移回归巡检。",
        human_led=False,
        readonly_only=False,
        requires_cross_family_review=False,
        allowed_tools=("read_file", "handover_bundle", "backup_drill", "runbook_verify", "shadow_record"),
        forbidden_actions=("overwrite_prod_without_backup", "skip_rollback_test", "ddl_execute"),
        default_eval_suite="tests/unit/test_fde_v05_sso_secrets_airgap.py",
        required_pass_rate=MIN_VERIFIED_PASS_RATE,
        knowledge_queries=("交付", "运维", "部署"),
        knowledge_categories=("10-岗位", "30-工程", "40-治理"),
    ),
}

# v1.0.0 GA：只读岗位采用 fail-closed 白名单，任何未显式列入只读集合的 task_type 一律拒绝
_READONLY_TASK_TYPES: frozenset[str] = frozenset({
    "",
    "review",
    "read",
    "inspect",
    "analyze",
    "analysis",
    "verify",
    "test",
    "readonly",
    "report",
    "summary",
    "research",
    "plan",
})
_MAX_MOUNT_ENTRIES = 20


def get_capability_pack(role: str) -> CapabilityPack:
    clean = str(role or "").strip()
    if clean not in _PACKS:
        raise CapabilityPackError("invalid_role", f"未知 FDE 岗位：{role!r}，允许 {FDE_ROLES}")
    return _PACKS[clean]


def validate_role_dispatch(
    role: str,
    *,
    requested_write: bool = False,
    task_type: str = "",
) -> dict[str, Any]:
    """校验岗位能力包是否允许当前派单形态（例如 independent_reviewer 仅放行只读白名单）。"""
    pack = get_capability_pack(role)
    clean_type = str(task_type or "").strip().lower()
    if pack.readonly_only and (bool(requested_write) or clean_type not in _READONLY_TASK_TYPES):
        raise CapabilityPackError(
            "role_readonly_violation",
            f"岗位 {pack.role} 为严格只读能力包，仅允许只读任务白名单，拒绝派发（task_type={clean_type or 'write'}）",
        )
    return {
        "role": pack.role,
        "readonly_only": pack.readonly_only,
        "requires_cross_family_review": pack.requires_cross_family_review,
        "allowed_tools": list(pack.allowed_tools),
        "forbidden_actions": list(pack.forbidden_actions),
    }


def _resolve_knowledge_pointers(
    pack: CapabilityPack,
    *,
    superbrain_root: Path | None = None,
    limit: int = 6,
) -> tuple[str, list[dict[str, str]], str]:
    """从 SuperBrain 只读检索匹配当前岗位的 live 知识指针（不复制正文，离线时优雅降级）。"""
    root = Path(superbrain_root) if superbrain_root is not None else sb_mod.DEFAULT_ROOT
    try:
        seen: dict[str, dict[str, str]] = {}
        for q in pack.knowledge_queries:
            rows = sb_mod.search(q, root=root, limit=limit, include_stale=False)
            for row in rows:
                cat = str(row.get("category") or "").strip()
                # fail-closed：空 category 不得绕过岗位类别白名单
                if pack.knowledge_categories and (not cat or cat not in pack.knowledge_categories):
                    continue
                eid = str(row.get("id") or "")
                if eid and eid not in seen:
                    seen[eid] = {
                        "id": eid,
                        "title": str(row.get("title") or ""),
                        "category": cat,
                        "path": str(row.get("path") or ""),
                        "hash": str(row.get("hash") or ""),
                        "version": str(row.get("version") or ""),
                    }
                if len(seen) >= limit:
                    break
            if len(seen) >= limit:
                break
        return "connected", list(seen.values()), ""
    except (sb_mod.SuperBrainError, OSError, ValueError) as exc:
        return "unavailable", [], type(exc).__name__


def resolve_capability_pack(
    role: str,
    *,
    superbrain_root: Path | None = None,
    include_knowledge: bool = True,
    knowledge_limit: int = 6,
) -> dict[str, Any]:
    """返回单个岗位完整能力包（含可选 SuperBrain 只读知识指针列表）。"""
    pack = get_capability_pack(role)
    base = pack.as_dict()
    kb_error = ""
    if include_knowledge:
        kb_status, pointers, kb_error = _resolve_knowledge_pointers(
            pack, superbrain_root=superbrain_root, limit=knowledge_limit,
        )
    else:
        kb_status, pointers = "skipped", []
    base["knowledge_status"] = kb_status
    base["knowledge_pointers"] = pointers
    if kb_error:
        base["knowledge_error"] = kb_error
    return base


def list_capability_packs(
    *,
    superbrain_root: Path | None = None,
    include_knowledge: bool = False,
) -> dict[str, Any]:
    """按 D-024 固定顺序返回全部 5 岗位能力包。"""
    packs = [
        resolve_capability_pack(
            role,
            superbrain_root=superbrain_root,
            include_knowledge=include_knowledge,
        )
        for role in FDE_ROLES
    ]
    return {
        "schema_version": PACK_SCHEMA_VERSION,
        "count": len(packs),
        "packs": packs,
    }


def mount_role_pack(
    workspace: Path,
    role: str,
    *,
    superbrain_root: Path | None = None,
    entry_ids: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """在目标隔离工作区挂载岗位能力包清单与只读 SuperBrain 知识指针（不复制正文、不写 vault）。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise CapabilityPackError("invalid_workspace", f"目标工作区不存在：{ws}")
    # 防 .bandi 符号链接逃逸到工作区外
    bandi_dir = (ws / ".bandi").resolve()
    pack_file = (ws / ".bandi" / "capability-pack.json").resolve()
    if not bandi_dir.is_relative_to(ws) or not pack_file.is_relative_to(ws):
        raise CapabilityPackError("invalid_workspace", "工作区 .bandi 目录存在越界路径或符号链接逃逸")

    pack = get_capability_pack(role)
    effective_root = Path(superbrain_root) if superbrain_root is not None else sb_mod.DEFAULT_ROOT
    resolved = resolve_capability_pack(
        role, superbrain_root=effective_root, include_knowledge=True,
    )

    selected_ids: list[str] = []
    if entry_ids is not None:
        if isinstance(entry_ids, (str, bytes)) or not isinstance(entry_ids, (list, tuple)):
            raise CapabilityPackError("invalid", "entry_ids 必须是字符串列表")
        seen_ids: set[str] = set()
        for raw_id in entry_ids:
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise CapabilityPackError("invalid", "entry_ids 元素必须是非空字符串")
            clean_id = raw_id.strip()
            if clean_id not in seen_ids:
                seen_ids.add(clean_id)
                selected_ids.append(clean_id)
        if len(selected_ids) > _MAX_MOUNT_ENTRIES:
            raise CapabilityPackError("invalid", f"单次挂载知识指针上限为 {_MAX_MOUNT_ENTRIES} 条")
        # 校验调用方显式请求的每条 entry 均处于 live/未过期 且属于该岗位允许的 knowledge_categories
        for eid in selected_ids:
            try:
                entry = sb_mod.get(eid, root=effective_root, include_stale=False)
            except (sb_mod.SuperBrainError, OSError) as exc:
                raise CapabilityPackError("knowledge_mount_failed", f"知识条目不可用或已过期：{eid}") from exc
            if str(entry.get("status") or "") != "live":
                raise CapabilityPackError("knowledge_mount_failed", f"禁止挂载非 live 知识条目：{eid}")
            cat = str(entry.get("category") or "").strip()
            if pack.knowledge_categories and (not cat or cat not in pack.knowledge_categories):
                raise CapabilityPackError(
                    "knowledge_category_forbidden",
                    f"知识条目 {eid} 所属类别 {cat or '<empty>'} 不在岗位 {pack.role} 允许范围内",
                )
    else:
        selected_ids = [p["id"] for p in resolved["knowledge_pointers"]]

    mounted_manifest: dict[str, Any] = {"count": 0, "entries": []}
    if selected_ids:
        kb_dir = (ws / ".bandi" / "knowledge").resolve()
        if not kb_dir.is_relative_to(ws):
            raise CapabilityPackError("invalid_workspace", "工作区 .bandi/knowledge 目录存在越界路径逃逸")
        try:
            mounted_manifest = sb_mod.mount_pointers(ws, selected_ids, root=effective_root)
        except (sb_mod.SuperBrainError, OSError) as exc:
            raise CapabilityPackError("knowledge_mount_failed", f"知识指针挂载失败：{exc}") from exc

    record = {
        **resolved,
        "mounted_knowledge_count": int(mounted_manifest.get("count") or 0),
        "mounted_entry_ids": [str(e.get("id") or "") for e in (mounted_manifest.get("entries") or [])],
    }
    atomic_write_json(pack_file, record, ensure_ascii=False, indent=2)
    return {
        "pack_path": str(pack_file),
        "role": resolved["role"],
        "pack_sha256": resolved["pack_sha256"],
        "mounted_knowledge_count": record["mounted_knowledge_count"],
        "mounted_entry_ids": record["mounted_entry_ids"],
    }


__all__ = [
    "PACK_SCHEMA_VERSION",
    "CapabilityPackError",
    "CapabilityPack",
    "get_capability_pack",
    "validate_role_dispatch",
    "resolve_capability_pack",
    "list_capability_packs",
    "mount_role_pack",
]
