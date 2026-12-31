"""FDE v0.1 domain objects (file-first).

Five object families, deliberately small:

* Engagement — one customer delivery engagement
* ARD + AcceptanceCriterion — the contract
* Task — existing Bandi task (not redefined here)
* Evidence — a verifiable artifact linked to one or more ACs
* GoLivePacket — the signed handover/launch record

No database, no second run state machine. JSON files under
``<data_dir>/fde/engagements/<engagement_id>/`` are the source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import hashlib
from typing import Any, Mapping


DATA_LEVELS = ("L1", "L2", "L3")
STAGES = ("draft", "discovery", "design", "build", "prove", "go_live", "operate")
ARD_STATUSES = ("draft", "locked", "superseded")
PACKET_STATUSES = ("draft", "ready", "signed")
# 证据可见性（TASK-063 / D-066）：默认 internal；只有 client 才可能进入客户快照
EVIDENCE_VISIBILITIES = ("internal", "client")
# FDA CSA（Computer Software Assurance）风险分级（向后兼容空串 = 未分级）
CSA_RISK_TIERS = ("", "direct_gxp_high", "indirect_medium", "support_low")
CSA_RISK_TIER_LABELS: dict[str, str] = {
    "direct_gxp_high": "Direct GxP High（脚本化严格验证）",
    "indirect_medium": "Indirect Medium（半脚本/抽样验证）",
    "support_low": "Support Low（非脚本探索测试）",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Engagement:
    tenant_id: str
    engagement_id: str
    customer: str
    title: str
    stage: str = "draft"
    data_level: str = "L3"
    created_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        _require(bool(self.tenant_id.strip()), "tenant_id 不能为空")
        _require(bool(self.engagement_id.strip()), "engagement_id 不能为空")
        _require(bool(self.customer.strip()), "customer 不能为空")
        _require(self.stage in STAGES, f"stage 必须是 {STAGES}")
        _require(self.data_level in DATA_LEVELS, f"data_level 必须是 {DATA_LEVELS}")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AcceptanceCriterion:
    ac_id: str
    statement: str
    verification: str
    owner: str = ""
    csa_risk_tier: str = ""

    def __post_init__(self) -> None:
        _require(bool(self.ac_id.strip()), "ac_id 不能为空")
        _require(bool(self.statement.strip()), "AC statement 不能为空")
        _require(bool(self.verification.strip()), "AC verification 不能为空")
        _require(self.csa_risk_tier in CSA_RISK_TIERS, f"csa_risk_tier 必须是 {CSA_RISK_TIERS}")


@dataclass(frozen=True)
class ARD:
    engagement_id: str
    version: int
    problem: str
    scope: str
    non_goals: tuple[str, ...]
    acceptance: tuple[AcceptanceCriterion, ...]
    assumptions: tuple[dict[str, Any], ...] = ()
    status: str = "draft"
    created_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        _require(bool(self.engagement_id.strip()), "engagement_id 不能为空")
        _require(isinstance(self.version, int) and self.version >= 1, "ARD version 必须是 >=1 的整数")
        _require(self.status in ARD_STATUSES, f"status 必须是 {ARD_STATUSES}")
        _require(bool(self.acceptance), "ARD 至少要有 1 条 AC")
        _require(len({ac.ac_id for ac in self.acceptance}) == len(self.acceptance), "AC id 不能重复")

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["non_goals"] = list(self.non_goals)
        payload["assumptions"] = list(self.assumptions)
        return payload


def ac_content_digest(ac: AcceptanceCriterion | Mapping[str, Any]) -> str:
    """v0.7 P0-5：计算单条 AC（ac_id + statement + verification）的稳定 16 位 SHA-256 摘要，
    用于检测 ARD 修订后既有 Evidence 是否过时。"""
    if isinstance(ac, AcceptanceCriterion):
        ac_id, statement, verification = ac.ac_id, ac.statement, ac.verification
    else:
        ac_id = str(ac.get("ac_id") or "")
        statement = str(ac.get("statement") or "")
        verification = str(ac.get("verification") or "")
    raw = f"{ac_id.strip()}\n{statement.strip()}\n{verification.strip()}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    engagement_id: str
    ac_ids: tuple[str, ...]
    kind: str
    ref: str
    sha256: str = ""
    invalidated_by: str = ""
    created_at: str = field(default_factory=_now)
    # 向后兼容：旧数据无该键时 load 走默认值 internal（store.load_evidence 用 **data 构造）
    visibility: str = "internal"
    # v0.7 P0-5：登记证据时锚定的 ARD 版本与逐条 AC 内容摘要（向后兼容旧数据默认空）
    ard_version: int = 0
    ac_digests: dict[str, str] = field(default_factory=dict)
    # v4.4 D-076/D-079：环境真伪元数据标签（向后兼容旧数据默认空 dict）
    fidelity: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require(bool(self.evidence_id.strip()), "evidence_id 不能为空")
        _require(bool(self.engagement_id.strip()), "engagement_id 不能为空")
        _require(bool(self.ac_ids), "Evidence 至少要关联 1 条 AC")
        _require(bool(self.kind.strip()), "kind 不能为空")
        _require(bool(self.ref.strip()), "ref 不能为空")
        _require(self.visibility in EVIDENCE_VISIBILITIES, f"visibility 必须是 {EVIDENCE_VISIBILITIES}")
        if self.fidelity:
            from .evidence_fidelity import validate_stored_fidelity

            validated = validate_stored_fidelity(self.fidelity)
            object.__setattr__(self, "fidelity", validated)

    @property
    def valid(self) -> bool:
        return not self.invalidated_by

    @property
    def client_visible(self) -> bool:
        """客户可见 = 显式标记 client 且未作废。"""
        return self.visibility == "client" and self.valid

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["ac_ids"] = list(self.ac_ids)
        payload["ac_digests"] = dict(self.ac_digests)
        payload["fidelity"] = dict(self.fidelity)
        return payload


@dataclass(frozen=True)
class GoLivePacket:
    engagement_id: str
    status: str = "draft"
    evidence_ids: tuple[str, ...] = ()
    signoffs: tuple[dict[str, Any], ...] = ()
    created_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        _require(bool(self.engagement_id.strip()), "engagement_id 不能为空")
        _require(self.status in PACKET_STATUSES, f"status 必须是 {PACKET_STATUSES}")
        if self.status == "signed":
            _require(bool(self.evidence_ids), "signed packet 必须有证据")
            _require(bool(self.signoffs), "signed packet 必须有签字")

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["evidence_ids"] = list(self.evidence_ids)
        payload["signoffs"] = list(self.signoffs)
        return payload


__all__ = [
    "DATA_LEVELS",
    "STAGES",
    "ARD_STATUSES",
    "PACKET_STATUSES",
    "EVIDENCE_VISIBILITIES",
    "CSA_RISK_TIERS",
    "CSA_RISK_TIER_LABELS",
    "Engagement",
    "AcceptanceCriterion",
    "ARD",
    "ac_content_digest",
    "Evidence",
    "GoLivePacket",
]
