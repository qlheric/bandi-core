"""五岗位 AI 员工能力包路由与候选员工评测晋级引擎（v0.6 / D-022 / D-024）。

设计边界：
1. **D-024 五大 FDE 固定岗位**：
   - `fde_lead`（人主导 / 治理拍板）
   - `discovery_ard`（需求考古 / ARD 编写与挑战）
   - `builder`（实现与补丁构建）
   - `independent_reviewer`（独立只读评审）
   - `ops_handover`（运维、回滚与交接）
2. **D-022 `AgentCard` 生命周期状态机**：
   - `candidate → verified → active → degraded → retired`（也允许 `active → degraded/retired`、
     `degraded → verified/active/retired`、`verified → retired`）；
   - **硬红线 1**：严禁 `candidate` 直接跃迁到 `active`（必须先经评测晋级为 `verified`）；
   - **硬红线 2**：`candidate → verified` 必须提供有效评测记录（`pass_rate >= 0.85`、
     `eval_suite_ref` 非空、`reviewed_by` 非空），否则拒绝 `eval_evidence_required`；
3. **D-022 + D-007 按能力选人路由引擎**：
   - 仅从 `status == "active"` 员工中选择（`candidate`/`verified`/`degraded`/`retired` 永不进入生产路由）；
   - **硬红线 3（数据密级 fail-closed）**：`L2` / `L3` 任务严禁派给 `deployment != "local"` 的云端模型；
     未定级默认按 `L3`；
   - **硬红线 4（跨模型家族评审 SoD）**：`independent_reviewer` 岗位若指定了 `builder_model_family`
     或 `exclude_families`，严禁选中同 `model_family` 的员工（即使人工 pin 也硬拒
     `same_family_review_forbidden`）。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import state_io
from .fs_lock import atomic_write_json, process_file_lock

FDE_ROLES: tuple[str, ...] = (
    "fde_lead",
    "discovery_ard",
    "builder",
    "independent_reviewer",
    "ops_handover",
)
AGENT_STATUSES: tuple[str, ...] = ("candidate", "verified", "active", "degraded", "retired")
DEPLOYMENTS: tuple[str, ...] = ("local", "cloud")
DATA_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")
COST_TIERS: tuple[str, ...] = ("low", "medium", "high")

_DATA_LEVEL_RANK: dict[str, int] = {"L1": 1, "L2": 2, "L3": 3}
_COST_RANK: dict[str, int] = {"low": 1, "medium": 2, "high": 3}
MIN_VERIFIED_PASS_RATE = 0.85

# 严格状态机转移表：绝不允许 candidate 直跳 active
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "candidate": frozenset({"verified", "retired"}),
    "verified": frozenset({"active", "retired"}),
    "active": frozenset({"degraded", "retired"}),
    "degraded": frozenset({"verified", "active", "retired"}),
    "retired": frozenset(),
}

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DEFAULT_BASELINE_IDS: frozenset[str] = frozenset({
    "claude-opus",
    "codex-cli",
    "antigravity-candidate",
    "local-qwen-airgap",
    "local-deepseek-reviewer",
})


class AgentRoutingError(ValueError):
    """员工卡注册、评测晋级或能力路由错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_str(value: Any, label: str, *, required: bool = False, max_len: int = 300) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise AgentRoutingError("invalid", f"{label} 必须是字符串")
    if required and not text:
        raise AgentRoutingError("invalid", f"{label} 不能为空")
    if len(text) > max_len:
        raise AgentRoutingError("invalid", f"{label} 超过长度上限 {max_len}")
    return text


def agent_cards_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "agent-cards.json"


def _agent_lock_path(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / ".fde.lock"


_DEFAULT_EXECUTOR_MAP: dict[str, str] = {
    "claude-opus": "claude:claude-opus-5-5",
    "codex-cli": "agent:codex-cli",
    "antigravity-candidate": "agent:antigravity-candidate",
    "local-qwen-airgap": "worker:local-qwen-airgap",
    "local-deepseek-reviewer": "worker:local-deepseek-reviewer",
}


def default_agent_cards() -> list[dict[str, Any]]:
    """契合决策台账 D-022/D-024/MODEL-ROLE 的默认初始员工卡（只读模板，不主动落盘）。"""
    return [
        {
            "agent_id": "claude-opus",
            "display_name": "Claude Opus（构建/发现主力）",
            "model_family": "anthropic",
            "deployment": "cloud",
            "max_data_level": "L1",
            "status": "active",
            "origin": "baseline_seeded",
            "executor_ref": _DEFAULT_EXECUTOR_MAP["claude-opus"],
            "capabilities": ["discovery_ard", "builder", "ops_handover"],
            "readonly_only": False,
            "cost_tier": "high",
            "eval_records": [],
            "updated_at": "",
        },
        {
            "agent_id": "codex-cli",
            "display_name": "Codex CLI（跨家族独立只读评审）",
            "model_family": "openai",
            "deployment": "cloud",
            "max_data_level": "L1",
            "status": "active",
            "origin": "baseline_seeded",
            "executor_ref": _DEFAULT_EXECUTOR_MAP["codex-cli"],
            "capabilities": ["discovery_ard", "builder", "independent_reviewer", "ops_handover"],
            "readonly_only": False,
            "cost_tier": "medium",
            "eval_records": [],
            "updated_at": "",
        },
        {
            "agent_id": "antigravity-candidate",
            "display_name": "Antigravity（候选评审与挑战者，未评测不进生产）",
            "model_family": "google",
            "deployment": "cloud",
            "max_data_level": "L1",
            "status": "candidate",
            "origin": "baseline_seeded",
            "executor_ref": _DEFAULT_EXECUTOR_MAP["antigravity-candidate"],
            "capabilities": ["discovery_ard", "independent_reviewer"],
            "readonly_only": True,
            "cost_tier": "medium",
            "eval_records": [],
            "updated_at": "",
        },
        {
            "agent_id": "local-qwen-airgap",
            "display_name": "本地隔离构建模型（支持 L2/L3 不出网）",
            "model_family": "local_qwen",
            "deployment": "local",
            "max_data_level": "L3",
            "status": "active",
            "origin": "baseline_seeded",
            "executor_ref": _DEFAULT_EXECUTOR_MAP["local-qwen-airgap"],
            "capabilities": ["discovery_ard", "builder", "ops_handover"],
            "readonly_only": False,
            "cost_tier": "low",
            "eval_records": [],
            "updated_at": "",
        },
        {
            "agent_id": "local-deepseek-reviewer",
            "display_name": "本地隔离独立只读评审（跨家族 L2/L3）",
            "model_family": "local_deepseek",
            "deployment": "local",
            "max_data_level": "L3",
            "status": "active",
            "origin": "baseline_seeded",
            "executor_ref": _DEFAULT_EXECUTOR_MAP["local-deepseek-reviewer"],
            "capabilities": ["independent_reviewer", "ops_handover"],
            "readonly_only": True,
            "cost_tier": "low",
            "eval_records": [],
            "updated_at": "",
        },
    ]


def _normalize_card(raw: Mapping[str, Any]) -> dict[str, Any]:
    aid = _clean_str(raw.get("agent_id"), "agent_id", required=True, max_len=64)
    if not _SAFE_ID_RE.match(aid) or ".." in aid:
        raise AgentRoutingError("invalid", "agent_id 格式非法")
    display_name = _clean_str(raw.get("display_name"), "display_name", required=True, max_len=160)
    family = _clean_str(raw.get("model_family"), "model_family", required=True, max_len=64).lower()
    if not _SAFE_ID_RE.match(family):
        raise AgentRoutingError("invalid", "model_family 格式非法")
    deployment = _clean_str(raw.get("deployment") or "cloud", "deployment", required=True, max_len=16).lower()
    if deployment not in DEPLOYMENTS:
        raise AgentRoutingError("invalid", f"deployment 必须是 {DEPLOYMENTS}")
    max_level = _clean_str(raw.get("max_data_level") or "L1", "max_data_level", required=True, max_len=8).upper()
    if max_level not in DATA_LEVELS:
        raise AgentRoutingError("invalid", f"max_data_level 必须是 {DATA_LEVELS}")
    # D-007 红线：云端模型绝不允许声明高于 L1 的数据密级
    if deployment == "cloud" and max_level != "L1":
        raise AgentRoutingError("cloud_data_level_forbidden", "D-007 红线：cloud 模型 max_data_level 仅允许为 L1")
    status = _clean_str(raw.get("status") or "candidate", "status", required=True, max_len=16).lower()
    if status not in AGENT_STATUSES:
        raise AgentRoutingError("invalid", f"status 必须是 {AGENT_STATUSES}")
    raw_caps = raw.get("capabilities")
    if not isinstance(raw_caps, (list, tuple)) or not raw_caps:
        raise AgentRoutingError("invalid", "capabilities 至少需要 1 个岗位能力")
    caps: list[str] = []
    for c in raw_caps:
        cs = _clean_str(c, "capability", required=True, max_len=32)
        if cs not in FDE_ROLES:
            raise AgentRoutingError("invalid", f"未知岗位能力：{cs}，允许 {FDE_ROLES}")
        if cs not in caps:
            caps.append(cs)
    readonly_only = bool(raw.get("readonly_only", False))
    if readonly_only and "builder" in caps:
        raise AgentRoutingError("invalid", "readonly_only 员工不可挂载 builder 写码岗位")
    cost_tier = _clean_str(raw.get("cost_tier") or "medium", "cost_tier", required=True, max_len=16).lower()
    if cost_tier not in COST_TIERS:
        raise AgentRoutingError("invalid", f"cost_tier 必须是 {COST_TIERS}")
    eval_records = raw.get("eval_records")
    if eval_records is None:
        clean_evals: list[dict[str, Any]] = []
    elif isinstance(eval_records, list):
        clean_evals = [dict(r) for r in eval_records if isinstance(r, Mapping)]
    else:
        raise AgentRoutingError("invalid", "eval_records 必须是列表")
    raw_origin = _clean_str(raw.get("origin") or "", "origin", max_len=32)
    if raw_origin:
        origin = raw_origin
    elif aid in _DEFAULT_BASELINE_IDS and not clean_evals:
        origin = "baseline_seeded"
    else:
        origin = "registered"
    executor_ref = _clean_str(raw.get("executor_ref") or "", "executor_ref", max_len=120)
    if not executor_ref:
        executor_ref = _DEFAULT_EXECUTOR_MAP.get(aid) or (
            f"worker:local-{aid}" if deployment == "local" else f"agent:{aid}"
        )
    ref_lower = executor_ref.lower()
    # TASK-059 硬红线：禁止注册已退役的 ollama:* 执行器
    if ref_lower.startswith("ollama:"):
        raise AgentRoutingError("invalid", "遵循 TASK-059：禁止注册已退役的 ollama:* 执行器，请改用 worker:local-*")
    # D-007 硬红线：deployment=local 员工必须绑定严格本地隔离执行器 worker:local-*
    if deployment == "local" and not (ref_lower.startswith("worker:local-") and len(ref_lower) > len("worker:local-")):
        raise AgentRoutingError("invalid", "deployment=local 的员工卡必须绑定 worker:local-* 本地隔离执行器")
    if deployment == "cloud" and ref_lower.startswith("worker:local-"):
        raise AgentRoutingError("invalid", "deployment=cloud 的员工卡不可声明 worker:local-* 本地执行器")
    return {
        "agent_id": aid,
        "display_name": display_name,
        "model_family": family,
        "deployment": deployment,
        "max_data_level": max_level,
        "status": status,
        "origin": origin,
        "executor_ref": executor_ref,
        "capabilities": caps,
        "readonly_only": readonly_only,
        "cost_tier": cost_tier,
        "eval_records": clean_evals,
        "updated_at": str(raw.get("updated_at") or _now_iso()),
    }


def _read_cards_unlocked(data_dir: Path) -> tuple[str, list[dict[str, Any]]]:
    path = agent_cards_path(Path(data_dir))
    try:
        raw = state_io.read_json_doc(
            Path(data_dir),
            namespace="agent_cards",
            doc_key="registry",
            file_path=path,
        )
        if raw is None:
            return "default", default_agent_cards()
        rows = raw.get("agents") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            raise ValueError("agents must be list")
        return "custom", [_normalize_card(r) for r in rows]
    except (OSError, ValueError, AgentRoutingError, state_io.StateIoError):
        return "corrupt", []


def list_agent_cards(data_dir: Path) -> dict[str, Any]:
    """只读列出全部员工卡；文件损坏时 fail-closed 返回 status='corrupt' 且空列表。"""
    source, cards = _read_cards_unlocked(Path(data_dir))
    return {
        "status": "corrupt" if source == "corrupt" else "valid",
        "source": source,
        "roles": list(FDE_ROLES),
        "agents": cards,
    }


def register_agent_card(
    data_dir: Path,
    *,
    agent_id: str,
    display_name: str,
    model_family: str,
    deployment: str = "cloud",
    max_data_level: str = "L1",
    capabilities: Sequence[str],
    readonly_only: bool = False,
    cost_tier: str = "medium",
    executor_ref: str = "",
) -> dict[str, Any]:
    """注册新员工卡（按 D-022 强制初始状态为 `candidate`，绝不绕过评测直接入生产）。"""
    card = _normalize_card(
        {
            "agent_id": agent_id,
            "display_name": display_name,
            "model_family": model_family,
            "deployment": deployment,
            "max_data_level": max_data_level,
            "status": "candidate",
            "executor_ref": executor_ref,
            "capabilities": list(capabilities),
            "readonly_only": readonly_only,
            "cost_tier": cost_tier,
            "eval_records": [],
            "updated_at": _now_iso(),
        }
    )
    path = agent_cards_path(Path(data_dir))
    with process_file_lock(_agent_lock_path(data_dir)):
        source, cards = _read_cards_unlocked(data_dir)
        if source == "corrupt":
            raise AgentRoutingError("corrupt", "agent-cards.json 已损坏（fail-closed）")
        if any(c["agent_id"] == card["agent_id"] for c in cards):
            raise AgentRoutingError("already_exists", f"员工卡已存在：{card['agent_id']}")
        cards.append(card)
        state_io.write_json_doc(
            Path(data_dir),
            namespace="agent_cards",
            doc_key="registry",
            engagement_id=state_io.GLOBAL_SCOPE_EID,
            file_path=path,
            payload={"version": 1, "agents": cards},
            ensure_ascii=False,
            indent=2,
        )
    return card


def transition_agent_status(
    data_dir: Path,
    agent_id: str,
    *,
    target_status: str,
    actor: str,
    reason: str = "",
    eval_suite_ref: str = "",
    pass_rate: float | None = None,
    reviewed_by: str = "",
    eval_artifact_sha256: str = "",
    eval_artifact_path: str = "",
) -> dict[str, Any]:
    """按 D-022 状态机跃迁员工状态；candidate → verified 强制校验独立复核、可核验评测产物 SHA-256 与通过率 >= 0.85。"""
    aid = _clean_str(agent_id, "agent_id", required=True, max_len=64)
    target = _clean_str(target_status, "target_status", required=True, max_len=16).lower()
    if target not in AGENT_STATUSES:
        raise AgentRoutingError("invalid", f"target_status 必须是 {AGENT_STATUSES}")
    clean_actor = _clean_str(actor, "actor", required=True, max_len=200)
    clean_reason = _clean_str(reason, "reason", max_len=500)

    path = agent_cards_path(Path(data_dir))
    with process_file_lock(_agent_lock_path(data_dir)):
        source, cards = _read_cards_unlocked(data_dir)
        if source == "corrupt":
            raise AgentRoutingError("corrupt", "agent-cards.json 已损坏（fail-closed）")
        target_card: dict[str, Any] | None = None
        for c in cards:
            if c["agent_id"] == aid:
                target_card = c
                break
        if target_card is None:
            raise AgentRoutingError("not_found", f"员工卡不存在：{aid}")

        current = target_card["status"]
        if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
            raise AgentRoutingError(
                "invalid_transition",
                f"不允许从 {current} 直接跃迁至 {target}（D-022 状态机门禁）",
            )

        if target == "verified":
            clean_suite = _clean_str(eval_suite_ref, "eval_suite_ref", max_len=300)
            clean_rev = _clean_str(reviewed_by, "reviewed_by", max_len=200)
            if (
                not clean_suite
                or not clean_rev
                or pass_rate is None
                or isinstance(pass_rate, bool)
                or not isinstance(pass_rate, (int, float))
                or float(pass_rate) < MIN_VERIFIED_PASS_RATE
                or float(pass_rate) > 1.0
            ):
                raise AgentRoutingError(
                    "eval_evidence_required",
                    f"晋级 verified 必须提供 eval_suite_ref、独立 reviewed_by 且 pass_rate >= {MIN_VERIFIED_PASS_RATE}",
                )
            # v0.7 P0-4：严禁操作人自审（reviewed_by 不可等于 actor）
            if clean_rev.lower() == clean_actor.lower():
                raise AgentRoutingError(
                    "self_review_forbidden",
                    "D-022 评测晋级必须由独立复核人签认，禁止自审（reviewed_by 不可等于 actor）",
                )
            # v0.7 P0-4：强制绑卡可核验评测产物 SHA-256（直接 64 位 hex 或指向真实磁盘文件）
            clean_sha = _clean_str(eval_artifact_sha256, "eval_artifact_sha256", max_len=128).lower()
            clean_art_path = _clean_str(eval_artifact_path, "eval_artifact_path", max_len=500)
            resolved_sha = ""
            if clean_sha:
                if not _SHA256_RE.match(clean_sha):
                    raise AgentRoutingError(
                        "eval_evidence_required",
                        "eval_artifact_sha256 必须是 64 位十六进制 SHA-256 摘要",
                    )
                resolved_sha = clean_sha
            elif clean_art_path:
                art_file = Path(clean_art_path)
                if not art_file.is_file():
                    raise AgentRoutingError(
                        "eval_evidence_required",
                        "eval_artifact_path 指向的评测产物文件不存在",
                    )
                try:
                    resolved_sha = hashlib.sha256(art_file.read_bytes()).hexdigest()
                except OSError as exc:
                    raise AgentRoutingError("eval_evidence_required", "无法读取 eval_artifact_path 产物") from exc
            else:
                raise AgentRoutingError(
                    "eval_evidence_required",
                    "晋级 verified 必须提供 64 位 eval_artifact_sha256 或可核验的 eval_artifact_path",
                )

            target_card["eval_records"].append(
                {
                    "eval_suite_ref": clean_suite,
                    "eval_artifact_sha256": resolved_sha,
                    "pass_rate": round(float(pass_rate), 4),
                    "reviewed_by": clean_rev,
                    "recorded_by": clean_actor,
                    "recorded_at": _now_iso(),
                    "reason": clean_reason,
                }
            )

        target_card["status"] = target
        target_card["updated_at"] = _now_iso()
        target_card["last_transition"] = {
            "from": current,
            "to": target,
            "actor": clean_actor,
            "reason": clean_reason,
            "at": target_card["updated_at"],
        }
        state_io.write_json_doc(
            Path(data_dir),
            namespace="agent_cards",
            doc_key="registry",
            engagement_id=state_io.GLOBAL_SCOPE_EID,
            file_path=path,
            payload={"version": 1, "agents": cards},
            ensure_ascii=False,
            indent=2,
        )
    return target_card


def select_agent_for_role(
    data_dir: Path,
    *,
    role: str,
    data_level: str = "L3",
    builder_model_family: str = "",
    exclude_families: Sequence[str] | None = None,
    pinned_agent_id: str = "",
    prefer_low_cost: bool = False,
) -> dict[str, Any]:
    """D-022/D-024 按能力、数据分级与跨家族评审硬门选人（纯只读决策，全量透明排除账）。"""
    clean_role = _clean_str(role, "role", required=True, max_len=32)
    if clean_role not in FDE_ROLES:
        raise AgentRoutingError("invalid", f"role 必须是 {FDE_ROLES}")
    clean_level = _clean_str(data_level or "L3", "data_level", required=True, max_len=8).upper()
    if clean_level not in DATA_LEVELS:
        raise AgentRoutingError("invalid", f"data_level 必须是 {DATA_LEVELS}")

    forbidden_families: set[str] = set()
    if exclude_families:
        for fam in exclude_families:
            if isinstance(fam, str) and fam.strip():
                forbidden_families.add(fam.strip().lower())
    if clean_role == "independent_reviewer" and str(builder_model_family or "").strip():
        forbidden_families.add(str(builder_model_family).strip().lower())

    source, cards = _read_cards_unlocked(Path(data_dir))
    if source == "corrupt":
        raise AgentRoutingError("corrupt", "agent-cards.json 已损坏（fail-closed）")

    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    req_rank = _DATA_LEVEL_RANK[clean_level]

    for card in cards:
        aid = card["agent_id"]
        if card["status"] != "active":
            excluded.append({"agent_id": aid, "reason": f"status_not_active:{card['status']}"})
            continue
        if clean_role not in card["capabilities"]:
            excluded.append({"agent_id": aid, "reason": f"missing_capability:{clean_role}"})
            continue
        # D-022 / D-023 硬门：independent_reviewer 岗位必须强制具备 readonly_only 隔离能力
        if clean_role == "independent_reviewer" and not card["readonly_only"]:
            excluded.append({"agent_id": aid, "reason": "reviewer_must_be_readonly_only"})
            continue
        # D-007 硬门：L2/L3 严禁云端模型
        if req_rank >= 2 and card["deployment"] != "local":
            excluded.append({"agent_id": aid, "reason": f"cloud_forbidden_for_{clean_level}"})
            continue
        if _DATA_LEVEL_RANK.get(card["max_data_level"], 1) < req_rank:
            excluded.append({"agent_id": aid, "reason": f"max_data_level_too_low:{card['max_data_level']}"})
            continue
        if card["model_family"] in forbidden_families:
            excluded.append({"agent_id": aid, "reason": f"same_family_excluded:{card['model_family']}"})
            continue
        eligible.append(card)

    clean_pin = str(pinned_agent_id or "").strip()
    if clean_pin:
        # 人工 pin 仍必须服从非 candidate、数据密级与跨家族评审硬红线
        pinned_card = next((c for c in cards if c["agent_id"] == clean_pin), None)
        if pinned_card is None:
            raise AgentRoutingError("not_found", f"pin 的员工不存在：{clean_pin}")
        if pinned_card["model_family"] in forbidden_families:
            raise AgentRoutingError(
                "same_family_review_forbidden",
                f"D-022 跨家族硬门：禁止将 {clean_pin}（家族 {pinned_card['model_family']}）用于同源评审",
            )
        if not any(c["agent_id"] == clean_pin for c in eligible):
            reason = next((e["reason"] for e in excluded if e["agent_id"] == clean_pin), "ineligible")
            raise AgentRoutingError("pinned_agent_ineligible", f"pin 的员工不可用：{reason}")
        selected = pinned_card
        selection_mode = "pinned"
    else:
        if not eligible:
            raise AgentRoutingError(
                "no_eligible_agent",
                f"无满足条件的 active 员工（role={clean_role}, data_level={clean_level}）",
            )
        # 排序策略：prefer_low_cost 时优先 low cost，否则优先本地隔离（对敏感数据）或能力质量
        if prefer_low_cost:
            eligible.sort(key=lambda c: (_COST_RANK.get(c["cost_tier"], 2), c["agent_id"]))
        else:
            eligible.sort(
                key=lambda c: (
                    0 if (req_rank >= 2 and c["deployment"] == "local") else 1,
                    0 if (clean_role == "independent_reviewer" and c["readonly_only"]) else 1,
                    c["agent_id"],
                )
            )
        selected = eligible[0]
        selection_mode = "auto"

    return {
        "role": clean_role,
        "data_level": clean_level,
        "selection_mode": selection_mode,
        "selected": selected,
        "eval_backed": bool(selected.get("eval_records")),
        "origin": str(selected.get("origin") or "registered"),
        "eligible_ids": [c["agent_id"] for c in eligible],
        "excluded": excluded,
        "forbidden_families": sorted(forbidden_families),
    }


__all__ = [
    "FDE_ROLES",
    "AGENT_STATUSES",
    "DEPLOYMENTS",
    "COST_TIERS",
    "MIN_VERIFIED_PASS_RATE",
    "ALLOWED_TRANSITIONS",
    "AgentRoutingError",
    "agent_cards_path",
    "default_agent_cards",
    "list_agent_cards",
    "register_agent_card",
    "transition_agent_status",
    "select_agent_for_role",
]
