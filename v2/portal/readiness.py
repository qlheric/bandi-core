"""客户批准 readiness 只读派生投影（TASK-073）：内部 Go-Live “可进运营”的唯一权威。

唯一事实源 = Portal append-only 审批记录（锚定**当前已发布快照** SHA）：
    - AC：已发布 payload 的 acceptance 为准；每个 AC 取当前 SHA 上最后一条决定
      （list_approvals 的 (created_at, approval_id) 序），语义与 http_api._ac_status 一致：
      approved / rejected / pending；只有旧快照记录 → outdated（不计入当前批准）。
    - Go-Live：approvals.go_live_status(snapshot=current, current=current) 的 state；
      无发布 → "unpublished"。
内部 GoLivePacket.status / signoffs 只是 FDE 准备材料，**不参与**本投影。

使用说明：
    from v2.portal.readiness import client_readiness
    r = client_readiness(data_dir, "e1")
    r["ready"]          # True ⇔ 当前发布上 AC 全批准 且 Go-Live business→risk 双签 approved
    r["go_live_state"]  # unpublished / pending_business / pending_risk / approved / rejected

约束：
    - 本模块**只读**：不写任何文件、不发布、不改指针、不改审批记录、不改 GoLivePacket；
    - 已发布快照 / 指针损坏 → SnapshotError("corrupt") 原样上抛，不静默回退。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from . import approvals as portal_approvals
from . import change_requests as portal_change_requests
from . import snapshots as portal_snapshots
from . import store as portal_store

#: 单个 AC 在当前发布上的派生状态取值
AC_STATES: tuple[str, ...] = ("approved", "rejected", "pending", "outdated")


def _ac_state(records: list[Any], current_sha: str) -> str:
    """向后兼容简单判定：当前快照上有记录 → 最后一条决定；只有旧快照记录 → outdated；无记录 → pending。"""
    current = [r for r in records if r.snapshot_sha256 == current_sha]
    if current:
        return str(current[-1].decision)
    if records:
        return "outdated"
    return "pending"


def resolve_ac_decision(
    data_dir: Path,
    engagement_id: str,
    ac_id: str,
    records: list[Any],
    current_snap: portal_snapshots.Snapshot | None,
    *,
    snap_cache: dict[str, portal_snapshots.Snapshot | None] | None = None,
) -> dict[str, Any]:
    """D-043 单条 AC 细粒度状态推导（Portal 视图与 FDE readiness 唯一共享真源）：
    1. 当前已发布快照上已有决定 → 取最后一条，current=True, inherited=False；
    2. 仅有历史快照记录 → 比对该 AC 在历史快照与当前快照中的 ac_content_fingerprint
       （锚定 ARD 版本/契约 + AC 条文/验证方式 + 关联客户可见证据集合）：
       - 指纹完全一致 → 沿用该决定（approved 不误伤重签；rejected 不因重发无关 AC 被洗白），
         current=True, inherited=True；
       - 指纹已变（ARD 升版、AC 修改或该 AC 证据整改替换）→ outdated（内容已更新 · 需重审），
         current=False, inherited=False；
    3. 无任何历史记录 → pending。"""
    current_sha = current_snap.sha256 if current_snap is not None else ""
    current_recs = [r for r in records if r.snapshot_sha256 == current_sha] if current_sha else []
    if current_recs:
        last = current_recs[-1]
        return {
            "state": str(last.decision),
            "current": True,
            "inherited": False,
            "inherited_from_snapshot": "",
            "latest": last,
        }
    if records:
        last = records[-1]
        if current_snap is not None and last.snapshot_sha256:
            cache = snap_cache if snap_cache is not None else {}
            old_sha = str(last.snapshot_sha256)
            if old_sha not in cache:
                cache[old_sha] = portal_snapshots.load_snapshot_for_engagement(
                    data_dir, engagement_id, old_sha
                )
            old_snap = cache[old_sha]
            if old_snap is not None:
                cur_fp = portal_snapshots.ac_content_fingerprint(current_snap.payload, ac_id)
                old_fp = portal_snapshots.ac_content_fingerprint(old_snap.payload, ac_id)
                if cur_fp and old_fp and cur_fp == old_fp:
                    return {
                        "state": str(last.decision),
                        "current": True,
                        "inherited": True,
                        "inherited_from_snapshot": old_sha,
                        "latest": last,
                    }
        return {
            "state": "outdated",
            "current": False,
            "inherited": False,
            "inherited_from_snapshot": "",
            "latest": last,
        }
    return {
        "state": "pending",
        "current": True,
        "inherited": False,
        "inherited_from_snapshot": "",
        "latest": None,
    }


def _display_names(data_dir: Path, engagement_id: str) -> dict[str, str]:
    names: dict[str, str] = {}
    for invite in portal_store.iter_invites(data_dir):
        if invite.engagement_id == engagement_id and invite.email and invite.name:
            names[invite.email] = invite.name
    return names


def client_ac_feedback(data_dir: Path, engagement_id: str) -> dict[str, dict[str, Any]]:
    """D-039：只读导出每个已发布 AC 的最新客户审批结论与驳回原文（供 FDE 控制台与一键重修使用）。"""
    data_dir = Path(data_dir)
    snap = portal_snapshots.published_snapshot(data_dir, engagement_id)
    if snap is None:
        return {}
    ac_ids = [ac_id for ac_id in portal_snapshots.ac_ids_of(snap.payload) if ac_id]
    records = portal_approvals.list_approvals(data_dir, engagement_id, kind="ac")
    names = _display_names(data_dir, engagement_id)
    snap_cache: dict[str, portal_snapshots.Snapshot | None] = {}
    out: dict[str, dict[str, Any]] = {}
    for ac_id in ac_ids:
        res = resolve_ac_decision(
            data_dir,
            engagement_id,
            ac_id,
            [r for r in records if r.subject_id == ac_id],
            snap,
            snap_cache=snap_cache,
        )
        latest = res["latest"]
        if latest is None:
            out[ac_id] = {
                "ac_id": ac_id,
                "state": res["state"],
                "decision": "",
                "current": bool(res["current"]),
                "inherited": bool(res["inherited"]),
                "inherited_from_snapshot": str(res["inherited_from_snapshot"] or ""),
                "snapshot_sha256": snap.sha256,
                "comment": "",
                "approver": "",
                "email": "",
                "at": "",
                "signature_meaning": "",
                "approval_id": "",
            }
            continue
        email = str(latest.email or "")
        display = str(latest.signer_display_name or "").strip() or names.get(email) or email.split("@", 1)[0]
        out[ac_id] = {
            "ac_id": ac_id,
            "state": res["state"],
            "decision": str(latest.decision or ""),
            "current": bool(res["current"]),
            "inherited": bool(res["inherited"]),
            "inherited_from_snapshot": str(res["inherited_from_snapshot"] or ""),
            "snapshot_sha256": str(latest.snapshot_sha256 or snap.sha256),
            "comment": str(latest.comment or ""),
            "approver": display,
            "email": email,
            "at": str(latest.created_at or ""),
            "signature_meaning": str(latest.effective_signature_meaning()),
            "approval_id": str(latest.approval_id or ""),
        }
    return out


def client_readiness(data_dir: Path, engagement_id: str, now: datetime | None = None) -> dict[str, Any]:
    """派生当前已发布版本上的客户批准状态（JSON 可序列化 dict，只读）。

    返回字段：
        published / snapshot_sha256 / ac_total / ac_approved / ac_rejected / ac_pending /
        ac_outdated / ac_ready / go_live_state / client_approved /
        emergency_post_review_pending / emergency_post_review_overdue / emergency_overdue / ready
    TASK-087：紧急变更复盘逾期不撤销 client_approved / 已放行记录，但 ready=False。
    """
    data_dir = Path(data_dir)
    # 发布损坏（指针坏 / 快照缺失 / 哈希不符）→ SnapshotError 上抛，不静默
    snap = portal_snapshots.published_snapshot(data_dir, engagement_id)
    counts = {state: 0 for state in AC_STATES}
    # 紧急变更 24h 复盘状态（只读；旧无 due 的 emergency 不计入）
    emergency = portal_change_requests.emergency_post_review_state(data_dir, engagement_id, now=now)
    emergency_pending = list(emergency.get("pending") or [])
    emergency_overdue_ids = list(emergency.get("overdue") or [])
    emergency_overdue = bool(emergency_overdue_ids)

    if snap is None:
        # 无发布：安全空态（TASK-071 已接受 "unpublished"），任何旧审批都不算数
        return {
            "published": False,
            "snapshot_sha256": "",
            "ac_total": 0,
            "ac_approved": 0,
            "ac_rejected": 0,
            "ac_pending": 0,
            "ac_outdated": 0,
            "ac_ready": False,
            "go_live_state": "unpublished",
            "client_approved": False,
            "emergency_post_review_pending": emergency_pending,
            "emergency_post_review_overdue": emergency_overdue_ids,
            "emergency_overdue": emergency_overdue,
            "ready": False,
        }

    current_sha = snap.sha256
    # AC 列表只来自已发布 payload（不是 live ARD）；空 id 跳过
    ac_ids = [ac_id for ac_id in portal_snapshots.ac_ids_of(snap.payload) if ac_id]
    records = portal_approvals.list_approvals(data_dir, engagement_id, kind="ac")
    snap_cache: dict[str, portal_snapshots.Snapshot | None] = {}
    for ac_id in ac_ids:
        res = resolve_ac_decision(
            data_dir,
            engagement_id,
            ac_id,
            [r for r in records if r.subject_id == ac_id],
            snap,
            snap_cache=snap_cache,
        )
        state = str(res["state"])
        counts[state if state in counts else "pending"] += 1   # 未知决定保守算 pending

    ac_total = len(ac_ids)
    # 只有“全部当前 AC 都 approved”才算 ready；rejected / pending / outdated 一律不算
    ac_ready = ac_total > 0 and counts["approved"] == ac_total

    go_live = portal_approvals.go_live_status(
        data_dir, engagement_id=engagement_id,
        snapshot_sha256=current_sha, current_sha256=current_sha,
    )
    go_live_state = str(go_live.get("state") or "")
    client_approved = bool(ac_ready and go_live_state == "approved")

    return {
        "published": True,
        "snapshot_sha256": current_sha,
        "ac_total": ac_total,
        "ac_approved": counts["approved"],
        "ac_rejected": counts["rejected"],
        "ac_pending": counts["pending"],
        "ac_outdated": counts["outdated"],
        "ac_ready": ac_ready,
        "go_live_state": go_live_state,
        "client_approved": client_approved,
        "emergency_post_review_pending": emergency_pending,
        "emergency_post_review_overdue": emergency_overdue_ids,
        "emergency_overdue": emergency_overdue,
        # 唯一“可进运营”结论：客户已批准且无逾期未复盘的紧急变更
        "ready": client_approved and not emergency_overdue,
    }


__all__ = ["AC_STATES", "client_readiness", "client_ac_feedback", "resolve_ac_decision"]
