"""Client Portal 最小操作面内核封装（TASK-082）：发布 / 邀请 / 可见性 / CR / 状态。

给本地操作员 CLI（`scripts/fde_portal_admin.py`）用的薄封装：直接调用现有 Portal 内核
（`snapshots` / `auth` / `change_requests` / `readiness`），**不重实现状态机、不新增网络暴露面、
不绕开审批状态机、不签发 FDE 批准票**。

使用说明：
    from v2.portal import admin
    pv = admin.release_preview(data_dir, "e1")            # 只读：当前发布 vs 候选 + publish_blockers
    snap = admin.publish_release(data_dir, "e1")          # FDE 显式发布（写快照 + 指针）
    issued = admin.issue_client_invite(data_dir, engagement_id="e1", email="a@c.com",
                                       name="张三", role="client_reviewer")
    admin.set_evidence_visibility(data_dir, engagement_id="e1", evidence_id="ev1",
                                  visibility="client")    # 只改候选，不自动发布
    admin.portal_status(data_dir, "e1")                   # 已发布 sha + readiness
    admin.record_emergency_post_review(data_dir, engagement_id="e1", cr_id="cr_...",
                                       summary="...", evidence_refs=["inc-1"])   # TASK-088

要点：
- `release_preview` / `portal_status` / `list_invites` / `list_change_requests` 只读，不写任何文件；
- 列出邀请绝不返回 token / token_hash；
- 存量项目不自动迁移旧快照：首次显式 `publish_release` 生成当前白名单候选，旧批准自然变 outdated；
- 可见性修改不自动发布：客户当前已发布快照/指针保持不变，需显式 `publish_release` 才生效。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from v2.fde import store as fde_store
from v2.fde.models import EVIDENCE_VISIBILITIES, Evidence

from . import auth, store
from . import change_requests as crm
from . import snapshots
from .models import Invite, InviteError, IssuedInvite, PortalError
from .readiness import client_readiness
from .snapshots import SnapshotError

#: 邀请元数据白名单（绝不含 token_hash / raw token）
INVITE_META_KEYS: tuple[str, ...] = (
    "invite_id", "engagement_id", "email", "name", "role", "approval_role",
    "created_at", "expires_at", "used_at", "revoked_at", "created_by",
)

#: FDE 固定身份（CLI 不可覆写 actor_role）
FDE_ROLE = "fde"
FDE_LEAD_ROLE = "fde_lead"
REVIEWER_ROLE = "client_reviewer"


# ---------------------------------------------------------------- 内部工具

def invite_meta(invite: Invite) -> dict[str, Any]:
    """邀请的对外元数据（白名单键；不含 token / token_hash）。"""
    return {key: getattr(invite, key, "") for key in INVITE_META_KEYS}


def _require_engagement(data_dir: Path, engagement_id: str) -> None:
    """engagement 必须存在；不存在 / 非法 id → SnapshotError("engagement_missing")。"""
    try:
        fde_store.load_engagement(Path(data_dir), engagement_id)
    except (ValueError, TypeError, OSError) as exc:
        raise SnapshotError("engagement_missing", f"engagement 不存在：{engagement_id}") from exc


def _sha256_of(payload: dict) -> str:
    """规范化 JSON 的 sha256（与 snapshots 同一口径：canonical_json）。"""
    return hashlib.sha256(snapshots.canonical_json(payload).encode("utf-8")).hexdigest()


def _read_pointer_meta(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """只读发布指针元数据（调用方须已确认指针合法，如经 published_snapshot）。"""
    path = snapshots.release_pointer_path(data_dir, engagement_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- 邀请

def list_invites(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """列出该 engagement 的邀请元数据（只读；绝无 token / token_hash）；按 (created_at, invite_id) 稳定排序。"""
    data_dir = Path(data_dir)
    _require_engagement(data_dir, engagement_id)
    rows = [
        invite_meta(inv)
        for inv in store.iter_invites(data_dir)
        if inv.engagement_id == engagement_id
    ]
    rows.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("invite_id") or "")))
    return rows


def issue_client_invite(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    name: str,
    role: str,
    created_by: str = "fde@local",
    approval_role: str = "",
    ttl_hours: float | None = None,
    now: datetime | None = None,
) -> IssuedInvite:
    """签发客户邀请：先拦截“Reviewer 带双签身份”，再走 auth.issue_invite（保留其审计/旧邀请撤销/内核校验）。

    - role == client_reviewer 且 approval_role 非空 ⇒ InviteError("approval_role_invalid")，不落任何邀请；
    - client_approver 可带 "" / business / risk（合法性仍由 auth.issue_invite 校验）。
    """
    approval_role_clean = str(approval_role or "").strip()
    if role == REVIEWER_ROLE and approval_role_clean:
        raise InviteError("approval_role_invalid", "client_reviewer 只评论，不得带 approval_role")
    return auth.issue_invite(
        Path(data_dir),
        engagement_id=engagement_id,
        email=email,
        name=name,
        role=role,
        created_by=created_by,
        ttl_hours=ttl_hours,
        approval_role=approval_role_clean,
        now=now,
    )


def revoke_client_invite(
    data_dir: Path,
    invite_id: str,
    *,
    actor_email: str = "fde@local",
    reason: str = "",
    now: datetime | None = None,
) -> Invite:
    """撤销邀请（固定 actor_role="fde"）：调用 auth.revoke_invite，连带撤销其未撤销会话。"""
    return auth.revoke_invite(
        Path(data_dir), invite_id, actor_email=actor_email, actor_role=FDE_ROLE,
        reason=reason, now=now,
    )


# ---------------------------------------------------------------- 证据可见性

def set_evidence_visibility(
    data_dir: Path,
    *,
    engagement_id: str,
    evidence_id: str,
    visibility: str,
    actor_email: str = "fde@local",
    now: datetime | None = None,
) -> Evidence:
    """切换 Evidence 可见性（internal/client），写审计；**不自动发布**，不写文件内容。

    - visibility 非 internal/client ⇒ ValueError；
    - engagement / evidence 不存在 ⇒ ValueError（load_engagement / load_evidence 抛 ValueError）；
    - old == new ⇒ 幂等返回，不写盘、不重复审计；
    - 改变时：只改 visibility 字段（其余字段原样），save_evidence 落盘，并追加 Portal 审计
      `evidence_visibility_changed`（result=visibility，detail={"from","to","ac_ids"}）。
      客户当前已发布快照/指针保持不变；需显式 publish_release 才生效。
    """
    if visibility not in EVIDENCE_VISIBILITIES:
        raise ValueError(f"visibility 必须是 {EVIDENCE_VISIBILITIES} 之一")
    data_dir = Path(data_dir)
    if not isinstance(evidence_id, str) or not evidence_id.strip() or any(
            bad in evidence_id for bad in ("/", "\\", "..")):
        raise ValueError("evidence_id 非法")

    with store.portal_process_lock(data_dir):
        fde_store.load_engagement(data_dir, engagement_id)   # 不存在 → ValueError
        evidence = fde_store.load_evidence(data_dir, engagement_id, evidence_id)  # 不存在 → ValueError
        old = evidence.visibility
        if old == visibility:
            return evidence                                  # 幂等：不写盘、不审计

        updated = Evidence(
            evidence_id=evidence.evidence_id,
            engagement_id=evidence.engagement_id,
            ac_ids=evidence.ac_ids,
            kind=evidence.kind,
            ref=evidence.ref,
            sha256=evidence.sha256,
            invalidated_by=evidence.invalidated_by,
            created_at=evidence.created_at,
            visibility=visibility,
            ard_version=evidence.ard_version,
            ac_digests=dict(evidence.ac_digests),
            fidelity=dict(evidence.fidelity),
        )
        fde_store.save_evidence(data_dir, updated)
        # 审计失败由 append_audit 的 outbox 机制恢复（已保证）
        auth.append_audit(
            data_dir,
            action="evidence_visibility_changed",
            engagement_id=engagement_id,
            actor_email=actor_email,
            actor_role=FDE_ROLE,
            object_type="evidence",
            object_id=evidence_id,
            result=visibility,
            detail={"from": old, "to": visibility, "ac_ids": list(evidence.ac_ids)},
            now=now,
        )
    return updated


# ---------------------------------------------------------------- 发布 / 预览 / 状态

def release_preview(
    data_dir: Path,
    engagement_id: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """只读预览：已发布版本 vs 白名单候选。不写任何文件/指针/快照/outbox。

    返回：
        {"published": {"snapshot_sha256","captured_at","published_at","published_by"} | None,
         "candidate_sha256": <build_snapshot_payload 的 canonical sha>,
         "changed": bool,
         "candidate": <白名单候选 payload>,
         "publish_blockers": ["emergency_post_review_overdue:<cr_id>", ...]}
    无发布 ⇒ published=None 且 changed=True。
    TASK-088：publish_blockers 来自内核 emergency_post_review_state 的 overdue（只读；
    `now` 仅用于测试注入，缺省取当前时间）。
    """
    data_dir = Path(data_dir)
    candidate = snapshots.build_snapshot_payload(data_dir, engagement_id)
    candidate_sha = _sha256_of(candidate)

    snap = snapshots.published_snapshot(data_dir, engagement_id)   # None 或校验过的已发布快照
    published: dict[str, Any] | None = None
    if snap is not None:
        pointer = _read_pointer_meta(data_dir, engagement_id) or {}
        published = {
            "snapshot_sha256": snap.sha256,
            "captured_at": snap.captured_at,
            "published_at": str(pointer.get("published_at") or ""),
            "published_by": str(pointer.get("published_by") or ""),
        }
    changed = published is None or published["snapshot_sha256"] != candidate_sha
    # TASK-088：发布阻塞项（紧急变更复盘逾期）——只读派生，不影响候选内容
    post_state = crm.emergency_post_review_state(data_dir, engagement_id, now=now)
    publish_blockers = [
        f"emergency_post_review_overdue:{cr_id}"
        for cr_id in (post_state.get("overdue") or [])
    ]
    # B-012：扫描客户可见有效证据中残留“待执行/待复跑/TODO”等过期中间态表述，发布前提醒收敛（非阻塞）
    from v2.fde import api as fde_api

    publish_warnings: list[str] = []
    stale_tokens = ("待执行", "待复跑", "待实跑", "待验证", "todo", "tbd")
    ev_rows = fde_api.engagement_detail(data_dir, engagement_id).get("evidence") or []
    for ev_obj in ev_rows:
        if not isinstance(ev_obj, dict):
            continue
        if str(ev_obj.get("visibility") or "internal") != "client" or ev_obj.get("invalidated_by"):
            continue
        fid = ev_obj.get("fidelity") if isinstance(ev_obj.get("fidelity"), dict) else {}
        haystack = " ".join(
            [str(ev_obj.get("ref") or ""), *[str(g or "") for g in (fid.get("unverified_gaps") or [])]]
        ).lower()
        if any(tok in haystack for tok in stale_tokens):
            publish_warnings.append(
                f"客户可见证据 {ev_obj.get('evidence_id')} 仍包含待办/过期表述，建议在发布终版快照前降回 internal 或更新终版证据"
            )
    return {
        "published": published,
        "candidate_sha256": candidate_sha,
        "changed": changed,
        "candidate": candidate,
        "publish_blockers": publish_blockers,
        "publish_warnings": publish_warnings,
    }


def publish_release(
    data_dir: Path,
    engagement_id: str,
    *,
    published_by: str = "fde@local",
    expected_candidate_sha256: str = "",
    now: datetime | None = None,
) -> snapshots.Snapshot:
    """FDE 显式发布：走内核 snapshots.publish_release（白名单候选 → 不可变快照 + 原子更新指针）。

    内核在存在逾期未复盘紧急变更时抛 SnapshotError("emergency_post_review_overdue")，
    不写快照、不更新指针；由 CLI / HTTP 路由呈现给操作员。
    """
    return snapshots.publish_release(
        Path(data_dir),
        engagement_id,
        published_by=published_by,
        expected_candidate_sha256=expected_candidate_sha256,
        now=now,
    )


def portal_status(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读状态：已发布 sha + published_at + client_readiness。engagement 不存在 → SnapshotError。"""
    data_dir = Path(data_dir)
    _require_engagement(data_dir, engagement_id)
    snap = snapshots.published_snapshot(data_dir, engagement_id)
    pointer = _read_pointer_meta(data_dir, engagement_id) or {}
    readiness = client_readiness(data_dir, engagement_id)
    return {
        "snapshot_sha256": snap.sha256 if snap else "",
        "published_at": str(pointer.get("published_at") or "") if snap else "",
        "readiness": readiness,
    }


# ---------------------------------------------------------------- Change Request（FDE 侧）

def list_change_requests(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """列出该 engagement 的所有 CR（as_dict 列表）；验证 engagement 存在。"""
    data_dir = Path(data_dir)
    _require_engagement(data_dir, engagement_id)
    return [cr.as_dict() for cr in crm.list_change_requests(data_dir, engagement_id)]


def assess_change_request_as_fde(
    data_dir: Path,
    *,
    engagement_id: str,
    cr_id: str,
    risk_tier: str,
    impact_analysis: str,
    catalog_ref: str = "",
    catalog_version: str = "",
    actor_email: str = "fde@local",
    now: datetime | None = None,
) -> crm.ChangeRequest:
    """FDE 影响评估：固定 actor_role="fde"（CLI/调用方无法改成客户角色）。

    TASK-088：`catalog_ref` / `catalog_version` 透传给内核（standard 档必须命中预授权目录）；
    非字符串由本层显式按 invalid 拒绝（不静默转成空串）。
    """
    if not isinstance(catalog_ref, str) or not isinstance(catalog_version, str):
        raise crm.ChangeRequestError("invalid", "catalog_ref / catalog_version 必须是字符串")
    return crm.assess_change_request(
        Path(data_dir),
        engagement_id=engagement_id,
        cr_id=cr_id,
        actor_email=actor_email,
        actor_role=FDE_ROLE,
        risk_tier=risk_tier,
        impact_analysis=impact_analysis,
        catalog_ref=catalog_ref,
        catalog_version=catalog_version,
        now=now,
    )


def emergency_lead_decide(
    data_dir: Path,
    *,
    engagement_id: str,
    cr_id: str,
    decision: str = "approved",
    comment: str = "",
    actor_email: str = "fde-lead@local",
    now: datetime | None = None,
) -> crm.ChangeRequest:
    """紧急 CR 的 FDE Lead 首签：固定 actor_role="fde_lead"、approval_role=""。"""
    return crm.decide_change_request(
        Path(data_dir),
        engagement_id=engagement_id,
        cr_id=cr_id,
        actor_email=actor_email,
        actor_role=FDE_LEAD_ROLE,
        approval_role="",
        decision=decision,
        comment=comment,
        now=now,
    )


def record_emergency_post_review(
    data_dir: Path,
    *,
    engagement_id: str,
    cr_id: str,
    summary: str,
    evidence_refs: Sequence[str] | str,
    actor_email: str = "fde@local",
    actor_role: str = FDE_ROLE,
    now: datetime | None = None,
) -> crm.ChangeRequest:
    """TASK-088：登记已批准紧急 CR 的 24h 复盘结论。

    只允许 `actor_role` 为 `fde` / `fde_lead`（其余 ⇒ forbidden）；内核
    `record_post_review` 负责校验（summary / evidence_refs / 状态 / 不可重复覆盖）与审计，
    读写边界沿用内核（只写 CR 的 post_review 与 updated_at，不改 status / due / approvals）。
    """
    if actor_role not in (FDE_ROLE, FDE_LEAD_ROLE):
        raise crm.ChangeRequestError("forbidden", "只有 fde / fde_lead 可以登记紧急变更复盘")
    return crm.record_post_review(
        Path(data_dir),
        engagement_id=engagement_id,
        cr_id=cr_id,
        actor_email=actor_email,
        actor_role=actor_role,
        summary=summary,
        evidence_refs=evidence_refs,
        now=now,
    )


def draft_change_request_for_client_as_fde(
    data_dir: Path,
    *,
    engagement_id: str,
    on_behalf_of_email: str,
    title: str,
    description: str,
    risk_tier: str,
    impact_analysis: str,
    rationale: str = "",
    expected_date: str = "",
    affected_ac_ids: Sequence[str] = (),
    catalog_ref: str = "",
    catalog_version: str = "",
    actor_email: str = "fde@local",
    actor_role: str = FDE_ROLE,
    actor_id: str = "",
    now: datetime | None = None,
) -> crm.ChangeRequest:
    """v4.4 D-048：FDE 代客起草并评估 CR，交由客户批准人独立签认。"""
    if actor_role not in (FDE_ROLE, FDE_LEAD_ROLE):
        raise crm.ChangeRequestError("forbidden", "只有 fde / fde_lead 可以代客起草变更单")
    return crm.draft_change_request_for_client(
        Path(data_dir),
        engagement_id=engagement_id,
        fde_email=actor_email,
        actor_role=actor_role,
        on_behalf_of_email=on_behalf_of_email,
        title=title,
        description=description,
        risk_tier=risk_tier,
        impact_analysis=impact_analysis,
        rationale=rationale,
        expected_date=expected_date,
        affected_ac_ids=affected_ac_ids,
        catalog_ref=catalog_ref,
        catalog_version=catalog_version,
        actor_id=actor_id,
        now=now,
    )


def revoke_portal_account(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    actor_email: str = "fde@local",
    reason: str = "",
    now: datetime | None = None,
) -> bool:
    """显式撤销客户自助续登账号及该邮箱全部活跃会话（无视历史邀请是否已过期清理）。"""
    from . import accounts as portal_accounts

    _require_engagement(Path(data_dir), engagement_id)
    return portal_accounts.revoke_account(
        Path(data_dir),
        engagement_id=engagement_id,
        email=email,
        actor_email=actor_email,
        actor_role=FDE_ROLE,
        reason=reason or "admin_account_revoked",
        invite_id="",
        now=now,
    )


def issue_offline_go_live_code(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    step: str,
    snapshot_sha256: str = "",
    issued_by: str = "fde@local",
    ttl_minutes: int = 120,
    enforce_dual_custody: bool = False,
    now: datetime | None = None,
):
    """v4.4 D-038：无公网 SMTP 场景下由 FDE 为当前已发布快照签发绑定式一次性离线 Go-Live 双签核验码。"""
    from . import accounts as portal_accounts

    target_sha = str(snapshot_sha256 or "").strip() or snapshots.current_snapshot_sha(Path(data_dir), engagement_id)
    if not target_sha:
        raise snapshots.SnapshotStale("尚无已发布快照，请先发布后再签发离线双签核验码")
    return portal_accounts.issue_offline_go_live_code(
        Path(data_dir),
        engagement_id=engagement_id,
        email=email,
        snapshot_sha256=target_sha,
        step=step,
        issued_by=issued_by,
        ttl_minutes=ttl_minutes,
        enforce_dual_custody=enforce_dual_custody,
        now=now,
    )


__all__ = [
    "INVITE_META_KEYS",
    "FDE_ROLE",
    "FDE_LEAD_ROLE",
    "REVIEWER_ROLE",
    "PortalError",
    "invite_meta",
    "list_invites",
    "issue_client_invite",
    "revoke_client_invite",
    "revoke_portal_account",
    "set_evidence_visibility",
    "release_preview",
    "publish_release",
    "portal_status",
    "list_change_requests",
    "draft_change_request_for_client_as_fde",
    "issue_offline_go_live_code",
    "assess_change_request_as_fde",
    "emergency_lead_decide",
    "record_emergency_post_review",
]
