"""Client Portal 审批：AC 单签 + Go-Live 串行双签（TASK-063，file-first，append-only）。

使用说明：
    snap = seal_snapshot(data_dir, "e1")                       # 客户审阅的就是这份快照
    approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email="a@c.com",
               actor_role="client_approver", snapshot_sha256=snap.sha256)

    otp = request_go_live_otp(data_dir, engagement_id="e1", email="biz@c.com")
    approve_go_live(data_dir, engagement_id="e1", actor_email="biz@c.com",
                    actor_role="client_approver", approval_role="business",
                    snapshot_sha256=snap.sha256, otp_challenge_id=otp.challenge_id, otp_code=otp.code)
    # 再由另一邮箱以 approval_role="risk" 走同样流程
    go_live_status(data_dir, engagement_id="e1", snapshot_sha256=snap.sha256)

规则要点：
- 每个决定一条记录：<data_dir>/fde/engagements/<id>/portal/approvals/<approval_id>.json，从不改旧记录；
  状态一律由 list_approvals 归并推导。旧快照的记录保留不删。
- 必须针对“当前快照”提交，否则 SnapshotStale。
- Go-Live：先 business 后 risk；每步一票；两步必须不同邮箱；任一拒绝即终止；
  批准需邮箱 OTP（先全部前置校验，再校验并消费 OTP，最后写记录）；拒绝无需 OTP 但必须写原因。
- go_live_status 的 approved_emails 恒按 GO_LIVE_STEPS（business → risk）排序且邮箱唯一，
  不受目录遍历 / 文件创建顺序 / approval_id 随机后缀影响（TASK-064）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _now, append_audit
from .models import PortalError
from .otp import IssuedOtp, OtpError, request_otp, verify_otp
from .snapshots import SnapshotStale, current_snapshot_sha, latest_ac_ids, seal_snapshot

APPROVER_ROLE = "client_approver"
DECISIONS: tuple[str, ...] = ("approved", "rejected")
GO_LIVE_STEPS: tuple[str, ...] = ("business", "risk")   # 串行顺序


class ApprovalError(PortalError):
    """审批错误：forbidden / invalid / decision_invalid / ac_not_found / approval_role_invalid /
    wrong_step / already_rejected / already_approved / same_email / comment_required。"""


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    engagement_id: str
    kind: str                  # "ac" | "go_live"
    subject_id: str            # ac_id 或 "go_live"
    snapshot_sha256: str
    step: str                  # "ac" / "business" / "risk"
    email: str
    role: str                  # "client_approver"
    decision: str              # "approved" | "rejected"
    comment: str
    otp_verified: bool
    created_at: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- 存储

def approvals_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "approvals"


def _new_approval_id(ts: datetime) -> str:
    """时间前缀 + 随机后缀：同秒内也唯一，且按 id 排序≈按时间排序。"""
    import secrets
    return f"apr_{ts.strftime('%Y%m%dT%H%M%S%f')}_{secrets.token_hex(4)}"


def _save(data_dir: Path, rec: ApprovalRecord) -> None:
    path = approvals_dir(data_dir, rec.engagement_id) / f"{rec.approval_id}.json"
    if path.exists():  # append-only：绝不覆盖
        raise ApprovalError("invalid", f"审批记录已存在：{rec.approval_id}")
    store._write_json(path, rec.as_dict())


def list_approvals(
    data_dir: Path,
    engagement_id: str,
    kind: str | None = None,
    subject_id: str | None = None,
) -> list[ApprovalRecord]:
    """读出该 engagement 的全部审批记录（按 created_at, approval_id 排序），可按 kind/subject 过滤。"""
    folder = approvals_dir(data_dir, engagement_id)
    rows: list[ApprovalRecord] = []
    if folder.is_dir():
        names = {f for f in ApprovalRecord.__dataclass_fields__}
        for path in folder.glob("*.json"):
            data = store._read_json(path)
            if data is None:
                continue
            try:
                rec = ApprovalRecord(**{k: v for k, v in data.items() if k in names})
            except TypeError:
                continue  # 字段缺失的坏记录跳过
            if kind is not None and rec.kind != kind:
                continue
            if subject_id is not None and rec.subject_id != subject_id:
                continue
            rows.append(rec)
    rows.sort(key=lambda r: (r.created_at, r.approval_id))
    return rows


# ---------------------------------------------------------------- 通用校验

def _check_actor(actor_email: str, actor_role: str) -> str:
    if actor_role != APPROVER_ROLE:
        raise ApprovalError("forbidden", "只有 client_approver 可以审批")
    email = str(actor_email or "").strip().lower()
    if not email or "@" not in email:
        raise ApprovalError("invalid", "actor_email 不能为空")
    return email


def _check_decision(decision: str) -> None:
    if decision not in DECISIONS:
        raise ApprovalError("decision_invalid", f"decision 必须是 {DECISIONS} 之一")


def _require_current(data_dir: Path, engagement_id: str, snapshot_sha256: str, now: datetime) -> None:
    """必须针对当前快照；通过后确保该快照已封存落盘（审批锚定的内容可回溯）。"""
    current = current_snapshot_sha(data_dir, engagement_id)
    if str(snapshot_sha256 or "") != current:
        raise SnapshotStale()
    seal_snapshot(data_dir, engagement_id, now=now)


def _audit(data_dir: Path, rec: ApprovalRecord, ts: datetime) -> None:
    append_audit(
        data_dir, action="approval_recorded", engagement_id=rec.engagement_id,
        actor_email=rec.email, actor_role=APPROVER_ROLE,
        object_type=rec.kind, object_id=rec.subject_id,
        version=rec.snapshot_sha256, result=rec.decision,
        detail={"approval_id": rec.approval_id, "step": rec.step, "otp_verified": rec.otp_verified},
        now=ts,
    )


# ---------------------------------------------------------------- AC 单签

def approve_ac(
    data_dir: Path,
    *,
    engagement_id: str,
    ac_id: str,
    actor_email: str,
    actor_role: str,
    snapshot_sha256: str,
    decision: str = "approved",
    comment: str = "",
    now: datetime | None = None,
) -> ApprovalRecord:
    """AC 单签；同邮箱 + 同 AC + 同快照 + 同决定 → 幂等返回已有记录。"""
    ts = _now(now)
    email = _check_actor(actor_email, actor_role)
    _check_decision(decision)
    with store.LOCK:
        if ac_id not in latest_ac_ids(data_dir, engagement_id):
            raise ApprovalError("ac_not_found", f"AC 不存在于最新 ARD：{ac_id}")
        _require_current(data_dir, engagement_id, snapshot_sha256, ts)
        for old in list_approvals(data_dir, engagement_id, kind="ac", subject_id=ac_id):
            if old.email == email and old.snapshot_sha256 == snapshot_sha256 and old.decision == decision:
                return old  # 幂等：不重复写、不重复审计
        rec = ApprovalRecord(
            approval_id=_new_approval_id(ts), engagement_id=engagement_id, kind="ac",
            subject_id=ac_id, snapshot_sha256=snapshot_sha256, step="ac", email=email,
            role=APPROVER_ROLE, decision=decision, comment=str(comment or ""),
            otp_verified=False, created_at=_iso(ts),
        )
        _save(data_dir, rec)
        _audit(data_dir, rec, ts)
    return rec


# ---------------------------------------------------------------- Go-Live 双签

def request_go_live_otp(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    now: datetime | None = None,
) -> IssuedOtp:
    """为 Go-Live 批准签发邮箱 OTP（purpose=go_live）。"""
    return request_otp(data_dir, engagement_id=engagement_id, email=email, now=now)


def _go_live_records(data_dir: Path, engagement_id: str, snapshot_sha256: str) -> list[ApprovalRecord]:
    return [r for r in list_approvals(data_dir, engagement_id, kind="go_live", subject_id="go_live")
            if r.snapshot_sha256 == snapshot_sha256]


def _first_by_step(records: list[ApprovalRecord], step: str) -> ApprovalRecord | None:
    for r in records:
        if r.step == step:
            return r
    return None


def _approved_emails_in_step_order(records: list[ApprovalRecord]) -> list[str]:
    """批准邮箱按 GO_LIVE_STEPS 顺序（business → risk）输出，同步骤内保持 records 原序，邮箱去重。

    TASK-064：records 的排序键是 (created_at, approval_id)；同一时刻写入时只剩 approval_id 的
    随机后缀决定先后，会让 risk 排到 business 前面。这里显式按步骤序号做稳定排序，消除不确定性。
    未知步骤（理论上不存在）排在最后。
    """
    order = {step: i for i, step in enumerate(GO_LIVE_STEPS)}
    approved = [r for r in records if r.decision == "approved"]
    approved.sort(key=lambda r: order.get(r.step, len(GO_LIVE_STEPS)))  # sort 是稳定排序
    emails: list[str] = []
    for r in approved:
        if r.email not in emails:
            emails.append(r.email)
    return emails


def approve_go_live(
    data_dir: Path,
    *,
    engagement_id: str,
    actor_email: str,
    actor_role: str,
    approval_role: str,
    snapshot_sha256: str,
    decision: str = "approved",
    comment: str = "",
    otp_challenge_id: str = "",
    otp_code: str = "",
    now: datetime | None = None,
) -> ApprovalRecord:
    """Go-Live 串行双签的一票。前置校验全过 → （批准时）校验并消费 OTP → 写记录 + 审计。"""
    ts = _now(now)
    email = _check_actor(actor_email, actor_role)
    _check_decision(decision)
    if approval_role not in GO_LIVE_STEPS:
        raise ApprovalError("approval_role_invalid", f"approval_role 必须是 {GO_LIVE_STEPS} 之一")
    if decision == "rejected" and not str(comment or "").strip():
        raise ApprovalError("comment_required", "拒绝必须填写原因")

    with store.LOCK:
        _require_current(data_dir, engagement_id, snapshot_sha256, ts)
        records = _go_live_records(data_dir, engagement_id, snapshot_sha256)
        if any(r.decision == "rejected" for r in records):
            raise ApprovalError("already_rejected", "该快照的 Go-Live 已被拒绝")
        business = _first_by_step(records, "business")
        risk = _first_by_step(records, "risk")
        if business and risk:
            raise ApprovalError("already_approved", "该快照的 Go-Live 已完成双签")
        expected = "business" if business is None else "risk"
        if approval_role != expected:
            raise ApprovalError("wrong_step", f"当前应由 {expected} 审批")
        if business is not None and business.email == email:
            raise ApprovalError("same_email", "同一邮箱不能占据两个审批步骤")

        otp_verified = False
        if decision == "approved":
            if not otp_challenge_id or not otp_code:
                raise OtpError("invalid", "批准 Go-Live 必须提供邮箱验证码")
            # 失败抛 OtpError，不写批准记录
            verify_otp(data_dir, challenge_id=otp_challenge_id, code=otp_code,
                       engagement_id=engagement_id, email=email, now=ts)
            otp_verified = True

        rec = ApprovalRecord(
            approval_id=_new_approval_id(ts), engagement_id=engagement_id, kind="go_live",
            subject_id="go_live", snapshot_sha256=snapshot_sha256, step=approval_role,
            email=email, role=APPROVER_ROLE, decision=decision, comment=str(comment or ""),
            otp_verified=otp_verified, created_at=_iso(ts),
        )
        _save(data_dir, rec)
        _audit(data_dir, rec, ts)
    return rec


def go_live_status(
    data_dir: Path,
    *,
    engagement_id: str,
    snapshot_sha256: str,
    current_sha256: str | None = None,
) -> dict:
    """由审批记录推导 Go-Live 状态（不持久化）。current_sha256 缺省时现场计算。"""
    if current_sha256 is None:
        current_sha256 = current_snapshot_sha(data_dir, engagement_id)
    records = _go_live_records(data_dir, engagement_id, snapshot_sha256)
    business = _first_by_step(records, "business")
    risk = _first_by_step(records, "risk")
    is_current = snapshot_sha256 == current_sha256

    if not is_current:
        state = "outdated"
    elif any(r.decision == "rejected" for r in records):
        state = "rejected"
    elif business is None:
        state = "pending_business"
    elif risk is None:
        state = "pending_risk"
    elif business.decision == risk.decision == "approved" and business.email != risk.email:
        state = "approved"
    else:  # 理论上不可达（写入侧已拦截），保守视为未完成
        state = "pending_risk"

    return {
        "snapshot_sha256": snapshot_sha256,
        "current": is_current,
        "state": state,
        "business": business.as_dict() if business else None,
        "risk": risk.as_dict() if risk else None,
        # TASK-064：按步骤顺序 business → risk，邮箱唯一（不受文件/目录顺序影响）
        "approved_emails": _approved_emails_in_step_order(records),
    }


__all__ = [
    "APPROVER_ROLE",
    "DECISIONS",
    "GO_LIVE_STEPS",
    "ApprovalError",
    "ApprovalRecord",
    "SnapshotStale",
    "OtpError",
    "approvals_dir",
    "list_approvals",
    "approve_ac",
    "request_go_live_otp",
    "approve_go_live",
    "go_live_status",
]
