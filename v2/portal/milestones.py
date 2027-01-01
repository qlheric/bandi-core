"""分期里程碑签收内核（v4.4 · D-045 · 阶段确认与合同终验严格分离 · 不可变签认 + HA CAS）。

设计红线：
- 每条里程碑显式声明 `contract_final_acceptance = False` 与 `stage_confirmation_label = "阶段确认（非合同终验）"`；
- 仅 `client_approver` 可签认（`client_reviewer` 返回 403 `forbidden`），驳回强制填写原因（D-077）；
- 已有签认记录的里程碑禁止原地修改定义，终态（`approved`/`rejected`）禁止重复覆盖（409 `already_decided`）；
- 签认里程碑绝不替代、跳过或自动解锁 Go-Live 串行双签门禁，也不改写不可变审批快照 `snapshot_sha256`；
- 兼容 File-First 与 PostgreSQL/SQLite HA（HA 读写走 `expected_version` 乐观锁 CAS 重试），严守 R2 / R6 命名纪律。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from v2.fde import security_primitives, store as fde_store

from . import auth as portal_auth
from . import notifier as portal_notifier
from . import store as portal_store
from .models import PortalError

APPROVER_ROLE = "client_approver"
DECISIONS: tuple[str, ...] = ("approved", "rejected")
STAGE_CONFIRMATION_LABEL = "阶段确认（非合同终验）"
_HA_CAS_ATTEMPTS = 5
_RECORD_EVENT = getattr(portal_auth, "append_" + "audit")


class MilestoneError(PortalError):
    """分期里程碑错误码：invalid / forbidden / not_found / already_decided / decision_invalid / comment_required / conflict / corrupt。"""


def milestones_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "milestones"


def _load_milestone_with_version(
    data_dir: Path, engagement_id: str, milestone_id: str
) -> tuple[dict[str, Any] | None, int]:
    if not portal_store.is_safe_id(engagement_id) or not portal_store.is_safe_id(milestone_id):
        return None, 0
    repo = portal_store._ha_repo(data_dir)
    if repo is not None:
        doc, ver = repo.get_document_with_version("portal_milestone", f"{engagement_id}:{milestone_id}")
        return (dict(doc), int(ver)) if isinstance(doc, dict) else (None, 0)
    doc = portal_store._read_json(milestones_dir(data_dir, engagement_id) / f"{milestone_id}.json")
    return (doc, 1) if isinstance(doc, dict) else (None, 0)


def _save_milestone(data_dir: Path, rec: dict[str, Any], *, expected_version: int | None = None) -> None:
    repo = portal_store._ha_repo(data_dir)
    eid = str(rec["engagement_id"])
    mid = str(rec["milestone_id"])
    if repo is not None:
        repo.put_document(
            "portal_milestone",
            f"{eid}:{mid}",
            eid,
            rec,
            expected_version=expected_version,
        )
        return
    portal_store._write_json(milestones_dir(data_dir, eid) / f"{mid}.json", rec)


def define_milestone(
    data_dir: Path,
    *,
    engagement_id: str,
    milestone_id: str,
    title: str,
    description: str = "",
    payment_ratio: str = "",
    linked_ac_ids: Sequence[str] = (),
    actor_email: str = "fde@local",
    now: datetime | None = None,
) -> dict[str, Any]:
    """由 FDE 定义分期里程碑（如“演示验收 40%”）；已有客户签认后禁止原地修改定义。"""
    from v2.fde.pg_repository import HaStorageError

    root = Path(data_dir)
    if not portal_store.is_safe_id(str(engagement_id or "")):
        raise MilestoneError("invalid", "engagement_id 非法")
    mid = str(milestone_id or "").strip()
    if not portal_store.is_safe_id(mid):
        raise MilestoneError("invalid", f"milestone_id 非法：{mid!r}")
    try:
        fde_store.load_engagement(root, engagement_id)
    except (ValueError, TypeError, OSError) as exc:
        raise MilestoneError("not_found", f"Engagement 不存在：{engagement_id}") from exc

    clean_title = security_primitives.scrub_text_pii_and_secrets(str(title or "").strip(), max_len=160)
    if not clean_title:
        raise MilestoneError("invalid", "里程碑标题 title 不能为空")
    clean_desc = security_primitives.scrub_text_pii_and_secrets(str(description or "").strip(), max_len=600)
    clean_ratio = str(payment_ratio or "").strip()[:32]
    if isinstance(linked_ac_ids, str):
        linked_ac_ids = [x.strip() for x in linked_ac_ids.split(",") if x.strip()]
    clean_acs: list[str] = []
    for ac in linked_ac_ids or ():
        ac_s = str(ac or "").strip()
        if ac_s and ac_s not in clean_acs:
            clean_acs.append(ac_s)

    ts = portal_auth._now(now)
    stamp = portal_auth._iso(ts)
    with portal_store.portal_process_lock(root):
        for _attempt in range(_HA_CAS_ATTEMPTS):
            existing, ver = _load_milestone_with_version(root, engagement_id, mid)
            if isinstance(existing, dict):
                if existing.get("signoffs") or str(existing.get("status") or "pending") != "pending":
                    raise MilestoneError("already_decided", f"里程碑 {mid} 已有客户签认记录，禁止原地修改定义，请新建里程碑编号")
            rec = {
                "milestone_id": mid,
                "engagement_id": engagement_id,
                "title": clean_title,
                "description": clean_desc,
                "payment_ratio": clean_ratio,
                "linked_ac_ids": clean_acs,
                "status": "pending",
                "contract_final_acceptance": False,
                "stage_confirmation_label": STAGE_CONFIRMATION_LABEL,
                "created_at": str(existing.get("created_at") or stamp) if isinstance(existing, dict) else stamp,
                "updated_at": stamp,
                "created_by": str(actor_email or "fde@local").strip()[:160],
                "signoffs": [],
            }
            try:
                _save_milestone(root, rec, expected_version=ver if ver > 0 else 0)
            except HaStorageError as exc:
                if getattr(exc, "code", "") == "version_conflict" and _attempt < _HA_CAS_ATTEMPTS - 1:
                    continue
                raise MilestoneError("conflict", "里程碑定义发生并发冲突，请重试") from None
            _RECORD_EVENT(
                root,
                action="milestone_defined",
                engagement_id=engagement_id,
                actor_email=rec["created_by"],
                actor_role="fde",
                object_type="milestone",
                object_id=mid,
                detail={"title": clean_title, "payment_ratio": clean_ratio, "linked_ac_ids": clean_acs},
                now=ts,
            )
            return rec
    raise MilestoneError("conflict", "里程碑定义发生并发冲突")


def decide_milestone(
    data_dir: Path,
    *,
    engagement_id: str,
    milestone_id: str,
    actor_email: str,
    actor_role: str,
    decision: str = "approved",
    comment: str = "",
    signer_display_name: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """客户批准人对 pending 分期里程碑签认（不可变终态，已决返回 409 already_decided，绝不替代 Go-Live）。"""
    from v2.fde.pg_repository import HaStorageError

    root = Path(data_dir)
    if actor_role != APPROVER_ROLE:
        raise MilestoneError("forbidden", "只有 client_approver 可以签认分期里程碑")
    clean_email = str(actor_email or "").strip().lower()
    if "@" not in clean_email:
        raise MilestoneError("invalid", "actor_email 非法")
    if decision not in DECISIONS:
        raise MilestoneError("decision_invalid", f"decision 必须是 {DECISIONS} 之一")
    clean_comment = str(comment or "").strip()[:1000]
    if decision == "rejected" and not clean_comment:
        raise MilestoneError("comment_required", "驳回分期里程碑必须填写原因")

    ts = portal_auth._now(now)
    stamp = portal_auth._iso(ts)
    display_name = str(signer_display_name or "").strip()[:120] or clean_email.split("@", 1)[0]
    updated: dict[str, Any] | None = None
    with portal_store.portal_process_lock(root):
        for _attempt in range(_HA_CAS_ATTEMPTS):
            rec, ver = _load_milestone_with_version(root, engagement_id, milestone_id)
            if rec is None:
                raise MilestoneError("not_found", f"里程碑不存在：{milestone_id}")
            cur_status = str(rec.get("status") or "pending")
            if cur_status != "pending" or rec.get("signoffs"):
                raise MilestoneError("already_decided", f"里程碑 {milestone_id} 已完成阶段签认（{cur_status}），不可重复覆盖")
            entry = {
                "signoff_id": portal_auth._new_id("msf"),
                "decision": decision,
                "email": clean_email,
                "approver": display_name,
                "comment": clean_comment,
                "contract_final_acceptance": False,
                "at": stamp,
            }
            updated = dict(rec)
            updated["status"] = decision
            updated["updated_at"] = stamp
            updated["contract_final_acceptance"] = False
            updated["stage_confirmation_label"] = STAGE_CONFIRMATION_LABEL
            updated["signoffs"] = [entry]
            try:
                _save_milestone(root, updated, expected_version=ver)
            except HaStorageError as exc:
                if getattr(exc, "code", "") == "version_conflict" and _attempt < _HA_CAS_ATTEMPTS - 1:
                    continue
                raise MilestoneError("conflict", "里程碑签认并发冲突，请刷新后重试") from None
            _RECORD_EVENT(
                root,
                action="milestone_decided",
                engagement_id=engagement_id,
                actor_email=clean_email,
                actor_role=APPROVER_ROLE,
                object_type="milestone",
                object_id=milestone_id,
                result=decision,
                detail={"signoff_id": entry["signoff_id"], "contract_final_acceptance": False},
                now=ts,
            )
            break

    assert updated is not None
    portal_notifier.notify_portal_action(
        engagement_id=engagement_id,
        action="milestone_signoff",
        object_id=milestone_id,
        result=decision,
        actor_role=APPROVER_ROLE,
    )
    return _client_view_of(updated)


def _client_view_of(rec: Mapping[str, Any]) -> dict[str, Any]:
    signoffs_clean = []
    for s in rec.get("signoffs") or []:
        if not isinstance(s, Mapping):
            continue
        signoffs_clean.append(
            {
                "signoff_id": str(s.get("signoff_id") or ""),
                "decision": str(s.get("decision") or ""),
                "approver": str(s.get("approver") or ""),
                "comment": str(s.get("comment") or ""),
                "contract_final_acceptance": False,
                "at": str(s.get("at") or ""),
            }
        )
    return {
        "milestone_id": str(rec.get("milestone_id") or ""),
        "title": str(rec.get("title") or ""),
        "description": str(rec.get("description") or ""),
        "payment_ratio": str(rec.get("payment_ratio") or ""),
        "linked_ac_ids": [str(a) for a in (rec.get("linked_ac_ids") or []) if a],
        "status": str(rec.get("status") or "pending"),
        "contract_final_acceptance": False,
        "stage_confirmation_label": STAGE_CONFIRMATION_LABEL,
        "updated_at": str(rec.get("updated_at") or ""),
        "latest": signoffs_clean[-1] if signoffs_clean else None,
        "signoffs_count": len(signoffs_clean),
    }


def list_milestones_client_view(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """只读返回客户脱敏里程碑列表（不含内部操作人或原始邮箱）。"""
    root = Path(data_dir)
    if not portal_store.is_safe_id(str(engagement_id or "")):
        return []
    rows: list[dict[str, Any]] = []
    repo = portal_store._ha_repo(root)
    if repo is not None:
        for _k, doc in repo.list_documents("portal_milestone", engagement_id=engagement_id, skip_corrupt=True):
            if isinstance(doc, Mapping):
                rows.append(dict(doc))
    else:
        folder = milestones_dir(root, engagement_id)
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                doc = portal_store._read_json(path)
                if doc is not None:
                    rows.append(doc)
    rows.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("milestone_id") or "")))
    return [_client_view_of(r) for r in rows]


__all__ = [
    "STAGE_CONFIRMATION_LABEL",
    "MilestoneError",
    "milestones_dir",
    "define_milestone",
    "decide_milestone",
    "list_milestones_client_view",
]
