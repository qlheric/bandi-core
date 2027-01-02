"""Client Portal 审批：AC 单签 + Go-Live 串行双签（TASK-063，file-first，append-only）。

使用说明（TASK-069 起：客户提交“自己审阅过的快照 SHA”，服务端只验、不代换；
TASK-071 起：唯一“当前版本” = FDE 显式发布的版本，批准流程从不发布 / 封存）：
    publish_release(data_dir, "e1", published_by="fde@corp.com")   # 只有 FDE 发布入口会调
    sha = current_snapshot_sha(data_dir, "e1")                 # 客户 GET 时看到的已发布版本
    approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email="a@c.com",
               actor_role="client_approver", snapshot_sha256=sha)

    otp = request_go_live_otp(data_dir, engagement_id="e1", email="biz@c.com",
                              snapshot_sha256=sha, step="business")
    approve_go_live(data_dir, engagement_id="e1", actor_email="biz@c.com",
                    actor_role="client_approver", approval_role="business",
                    snapshot_sha256=sha, otp_challenge_id=otp.challenge_id, otp_code=otp.code)
    # 再由另一邮箱以 approval_role="risk" 走同样流程
    go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)

规则要点：
- 每个决定一条记录：<data_dir>/fde/engagements/<id>/portal/approvals/<approval_id>.json，从不改旧记录；
  状态一律由 list_approvals 归并推导。旧快照的记录保留不删。
- 必须针对“当前已发布快照”提交，否则 SnapshotStale（无发布 / 缺失 / 格式错 / 不一致，均不写盘）；
  已发布快照文件损坏 → SnapshotError("corrupt")。批准**不**调用 publish_release / seal_snapshot，
  不改发布指针 ⇒ 批准不会让自己所在版本失效（TASK-071）。
- Go-Live：先 business 后 risk；每步一票；两步必须不同邮箱；任一拒绝即终止；
  批准需邮箱 OTP，且 OTP 绑定（快照, 步骤, 邮箱）——A 快照 / business 的 OTP 不能用于 B 快照或 risk；
  先全部前置校验，再校验并消费 OTP，最后写记录；拒绝无需 OTP 但必须写原因。
- go_live_status 的 approved_emails 恒按 GO_LIVE_STEPS（business → risk）排序且邮箱唯一，
  不受目录遍历 / 文件创建顺序 / approval_id 随机后缀影响（TASK-064）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from v2.fde import portal_events as fde_portal_events
from v2.fde import store as fde_store

from . import store
from .auth import _iso, _now, append_audit
from .models import PortalError
from .otp import IssuedOtp, OtpError, request_otp, verify_otp
from .snapshots import (Snapshot, SnapshotStale, ac_ids_of, current_snapshot_sha, is_sha256_hex,
                        published_snapshot)

APPROVER_ROLE = "client_approver"
DECISIONS: tuple[str, ...] = ("approved", "rejected")
GO_LIVE_STEPS: tuple[str, ...] = ("business", "risk")   # 串行顺序
SOLO_GO_LIVE_STEP = "solo_owner"  # solo_fast 小微单老板终验步骤（enterprise_strict 严禁使用）
# 21 CFR Part 11 §11.50 电子签名含义枚举（技术控制就绪，需配合甲方 QMS SOP 使用）
SIGNATURE_MEANINGS: tuple[str, ...] = ("review", "approval", "qa_release", "risk_signoff", "rejection")
SIGNATURE_MEANING_LABELS: dict[str, str] = {
    "review": "技术/业务审阅确认（Review）",
    "approval": "正式验收批准（Approval）",
    "qa_release": "质量保证放行（QA Release）",
    "risk_signoff": "风控/合规双签放行（Risk Sign-Off）",
    "rejection": "明确驳回并留痕（Rejection）",
}


class ApprovalError(PortalError):
    """审批错误：forbidden / invalid / decision_invalid / signature_meaning_invalid / ac_not_found /
    approval_role_invalid / wrong_step / already_rejected / already_approved / same_email /
    comment_required / event_log_error（TASK-118：签认事件同步失败，新记录已回滚）。"""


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
    signature_meaning: str = ""
    signer_display_name: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def effective_signature_meaning(self) -> str:
        if self.signature_meaning in SIGNATURE_MEANINGS:
            return self.signature_meaning
        if self.decision == "rejected":
            return "rejection"
        if self.kind == "go_live" and self.step == "risk":
            return "risk_signoff"
        return "approval"


# ---------------------------------------------------------------- 存储

def approvals_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "approvals"


def _new_approval_id(ts: datetime) -> str:
    """时间前缀 + 随机后缀：同秒内也唯一，且按 id 排序≈按时间排序。"""
    import secrets
    return f"apr_{ts.strftime('%Y%m%dT%H%M%S%f')}_{secrets.token_hex(4)}"


def _save(data_dir: Path, rec: ApprovalRecord) -> None:
    repo = store._ha_repo(data_dir)
    if repo is not None:
        doc_key = f"{rec.engagement_id}:{rec.approval_id}"
        if repo.get_document("portal_approval", doc_key) is not None:
            raise ApprovalError("invalid", f"审批记录已存在：{rec.approval_id}")
        repo.put_document("portal_approval", doc_key, rec.engagement_id, rec.as_dict())
        return
    path = approvals_dir(data_dir, rec.engagement_id) / f"{rec.approval_id}.json"
    if path.exists():  # append-only：绝不覆盖
        raise ApprovalError("invalid", f"审批记录已存在：{rec.approval_id}")
    store._write_json(path, rec.as_dict())
    from v2.fde import event_broker as fde_event_broker

    fde_event_broker.publish_portal_update(data_dir, rec.engagement_id, kind="portal_approval")


def _rollback_new_record(data_dir: Path, rec: ApprovalRecord) -> None:
    """TASK-118：事件同步失败时只删除本次新建的这一条 ApprovalRecord（不碰旧记录）。"""
    repo = store._ha_repo(data_dir)
    if repo is not None:
        try:
            repo.delete_document("portal_approval", f"{rec.engagement_id}:{rec.approval_id}")
        except Exception:  # noqa: BLE001
            pass  # 回滚失败不掩盖原始 event_log_error
        return
    path = approvals_dir(data_dir, rec.engagement_id) / f"{rec.approval_id}.json"
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass  # 回滚失败不掩盖原始 event_log_error；遗留由文档说明人工对账


def _save_and_sync_event(data_dir: Path, rec: ApprovalRecord) -> None:
    """TASK-118：保存新 ApprovalRecord 后立刻写事件账；事件失败则回滚新记录并抛
    ApprovalError("event_log_error")（不返回成功、不写成功审计）。"""
    _save(data_dir, rec)
    try:
        fde_portal_events.record_approval_signoff(data_dir, rec)
    except fde_portal_events.PortalEventError:
        _rollback_new_record(data_dir, rec)
        raise ApprovalError("event_log_error", "签认事件同步失败，本次签认未生效") from None


def list_approvals(
    data_dir: Path,
    engagement_id: str,
    kind: str | None = None,
    subject_id: str | None = None,
) -> list[ApprovalRecord]:
    """读出该 engagement 的全部审批记录（按 created_at, approval_id 排序），可按 kind/subject 过滤。"""
    rows: list[ApprovalRecord] = []
    names = {f for f in ApprovalRecord.__dataclass_fields__}
    repo = store._ha_repo(data_dir)
    if repo is not None:
        for _key, data in repo.list_documents("portal_approval", engagement_id=engagement_id):
            if not isinstance(data, dict):
                continue
            try:
                rec = ApprovalRecord(**{k: v for k, v in data.items() if k in names})
            except TypeError:
                continue
            if kind is not None and rec.kind != kind:
                continue
            if subject_id is not None and rec.subject_id != subject_id:
                continue
            rows.append(rec)
        rows.sort(key=lambda r: (r.created_at, r.approval_id))
        return rows
    folder = approvals_dir(data_dir, engagement_id)
    if folder.is_dir():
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


def _check_signature_meaning(raw: Any, decision: str) -> str:
    clean = str(raw or "").strip().lower()
    if not clean:
        return ""
    if clean not in SIGNATURE_MEANINGS:
        raise ApprovalError("signature_meaning_invalid", f"signature_meaning 必须是 {SIGNATURE_MEANINGS} 之一")
    if decision == "rejected" and clean != "rejection":
        raise ApprovalError("signature_meaning_invalid", "拒绝决定只能使用 signature_meaning='rejection'")
    if decision == "approved" and clean == "rejection":
        raise ApprovalError("signature_meaning_invalid", "批准决定不可使用 signature_meaning='rejection'")
    return clean


def _clean_signer_name(raw: Any) -> str:
    return str(raw or "").strip()[:120]


def _acquire_ha_ac_lease(
    data_dir: Path,
    engagement_id: str,
    lease_key: str,
    owner_id: str,
    *,
    ts: datetime,
) -> bool:
    """HA 模式下以 `expected_version=0` 原子租约锁序列化同一 (engagement, ac, snapshot) 并发签认。"""
    import time
    from datetime import timedelta
    from v2.fde import pg_repository as fde_pg_repo

    repo = store._ha_repo(data_dir)
    if repo is None:
        return False
    expires = _iso(ts + timedelta(seconds=15))
    for _attempt in range(12):
        try:
            repo.put_document(
                "portal_ac_lease",
                lease_key,
                engagement_id,
                {"owner_id": owner_id, "acquired_at": _iso(ts)},
                expected_version=0,
                expires_at=expires,
            )
            return True
        except fde_pg_repo.HaStorageError as exc:
            if exc.code != "version_conflict":
                raise
            # 清理异常遗留的过期租约（幂等有界）
            try:
                repo.purge_expired_documents("portal_ac_lease", now_iso=_iso(_now()), limit=8)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.02)
    raise ApprovalError("invalid", "并发审批冲突，请刷新后重试")


def _release_ha_ac_lease(data_dir: Path, lease_key: str, owner_id: str) -> None:
    repo = store._ha_repo(data_dir)
    if repo is None:
        return
    try:
        doc = repo.get_document("portal_ac_lease", lease_key)
        if isinstance(doc, dict) and doc.get("owner_id") == owner_id:
            repo.delete_document("portal_ac_lease", lease_key)
    except Exception:  # noqa: BLE001
        pass


def _claim_ha_go_live_slot(
    data_dir: Path,
    engagement_id: str,
    slot_key: str,
    approval_id: str,
    email: str,
    *,
    ts: datetime,
) -> bool:
    """HA 模式下以 `expected_version=0` 唯一建槽防多 Pod 同一步骤双签（绝不靠非原子版本号递增）。"""
    from v2.fde import pg_repository as fde_pg_repo

    repo = store._ha_repo(data_dir)
    if repo is None:
        return False
    try:
        repo.put_document(
            "portal_go_live_slot",
            slot_key,
            engagement_id,
            {"approval_id": approval_id, "email": email, "state": "claimed", "at": _iso(ts)},
            expected_version=0,
        )
        return True
    except fde_pg_repo.HaStorageError as exc:
        if exc.code == "version_conflict":
            raise ApprovalError("wrong_step", "并发 Go-Live 签认冲突，当前步骤已被占用，请刷新核对") from None
        raise


def _release_ha_go_live_slot_if_owner(data_dir: Path, slot_key: str, approval_id: str) -> None:
    """仅当 OTP 失败或事件同步失败回滚时释放本请求占用的 Go-Live 槽位（绝不误删已提交槽位）。"""
    repo = store._ha_repo(data_dir)
    if repo is None:
        return
    try:
        doc = repo.get_document("portal_go_live_slot", slot_key)
        if isinstance(doc, dict) and doc.get("approval_id") == approval_id and doc.get("state") == "claimed":
            repo.delete_document("portal_go_live_slot", slot_key)
    except Exception:  # noqa: BLE001
        pass


def _commit_ha_go_live_slot(data_dir: Path, engagement_id: str, slot_key: str, approval_id: str, email: str, ts: datetime) -> None:
    repo = store._ha_repo(data_dir)
    if repo is None:
        return
    try:
        repo.put_document(
            "portal_go_live_slot",
            slot_key,
            engagement_id,
            {"approval_id": approval_id, "email": email, "state": "committed", "at": _iso(ts)},
        )
    except Exception:  # noqa: BLE001
        pass


def _check_current(data_dir: Path, engagement_id: str, snapshot_sha256: Any) -> Snapshot:
    """只校验不写盘（TASK-071：以已发布版本为唯一当前客户版本）：
    提交的 SHA 必须是 64 位小写 hex，且存在已发布版本并与其 SHA 相等，否则 SnapshotStale；
    已发布但快照文件损坏 → SnapshotError("corrupt")（由 published_snapshot 抛出）。"""
    if not is_sha256_hex(snapshot_sha256):
        raise SnapshotStale()
    snap = published_snapshot(data_dir, engagement_id)
    if snap is None or snapshot_sha256 != snap.sha256:
        raise SnapshotStale()
    return snap


def _require_current(data_dir: Path, engagement_id: str, snapshot_sha256: Any) -> Snapshot:
    """批准前置：只校验客户提交的是当前已发布版本。**不发布、不封存、不改指针**（TASK-071）。
    调用方须持有 store.LOCK。"""
    return _check_current(data_dir, engagement_id, snapshot_sha256)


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
    signature_meaning: str = "",
    signer_display_name: str = "",
    now: datetime | None = None,
) -> ApprovalRecord:
    """AC 单签（TASK-076 幂等 / 改票语义 + v3.3 HA 原子租约互斥 + 21 CFR Part 11 三要素绑定）。"""
    ts = _now(now)
    email = _check_actor(actor_email, actor_role)
    _check_decision(decision)
    meaning = _check_signature_meaning(signature_meaning, decision)
    signer_name = _clean_signer_name(signer_display_name)
    # D-077：驳回必须填写非空原因（与 approve_go_live 同口径，杜绝 comment_len=0 空驳回归档）
    if decision == "rejected" and not str(comment or "").strip():
        raise ApprovalError("comment_required", "驳回必须填写原因")
    lease_key = f"{engagement_id}:ac:{ac_id}:{snapshot_sha256}"
    new_id = _new_approval_id(ts)
    with store.portal_process_lock(data_dir):
        acquired_lease = _acquire_ha_ac_lease(data_dir, engagement_id, lease_key, new_id, ts=ts)
        try:
            # TASK-071：先校验版本（缺失 / 过期先报 snapshot_stale），再按该已发布版本校验 ac_id
            snap = _require_current(data_dir, engagement_id, snapshot_sha256)
            if ac_id not in ac_ids_of(snap.payload):
                raise ApprovalError("ac_not_found", f"AC 不存在于已发布版本：{ac_id}")
            current = [r for r in list_approvals(data_dir, engagement_id, kind="ac", subject_id=ac_id)
                       if r.snapshot_sha256 == snapshot_sha256]
            if current and current[-1].email == email and current[-1].decision == decision:
                # 若本次显式声明了不同的 Part 11 signature_meaning，绝不静默丢弃；否则按幂等返回当前记录
                prev_meaning = current[-1].effective_signature_meaning()
                if not meaning or prev_meaning == meaning:
                    return current[-1]
            rec = ApprovalRecord(
                approval_id=new_id, engagement_id=engagement_id, kind="ac",
                subject_id=ac_id, snapshot_sha256=snapshot_sha256, step="ac", email=email,
                role=APPROVER_ROLE, decision=decision, comment=str(comment or ""),
                otp_verified=False, created_at=_iso(ts),
                signature_meaning=meaning, signer_display_name=signer_name,
            )
            # TASK-118：先保存新记录 + 写事件账，二者都成功后才写审计
            _save_and_sync_event(data_dir, rec)
            _audit(data_dir, rec, ts)
            return rec
        finally:
            if acquired_lease:
                _release_ha_ac_lease(data_dir, lease_key, new_id)


def approve_ac_batch(
    data_dir: Path,
    *,
    engagement_id: str,
    decisions: list[dict[str, Any]],
    actor_email: str,
    actor_role: str,
    expected_snapshot_sha256: str,
    honesty_gaps_acknowledged: bool = False,
    signer_display_name: str = "",
    now: datetime | None = None,
) -> list[ApprovalRecord]:
    """真单事务/单锁原子批签多条 AC（v4.5.1）：
    - 强制锁定 expected_snapshot_sha256（防 TOCTOU）；
    - 严禁空列表、重复 ac_id、缺失显式 decision 或空驳回原因；
    - 存在未覆盖环境真伪维度且含 approved 决定时，必须显式传 honesty_gaps_acknowledged=True；
    - 任一条校验或写事件失败则全部回滚，绝不产生 Part 11 半签认撕裂状态。
    """
    from v2.fde import evidence_fidelity as fde_fidelity

    ts = _now(now)
    email = _check_actor(actor_email, actor_role)
    signer_name = _clean_signer_name(signer_display_name)
    if not isinstance(decisions, list) or not decisions:
        raise ApprovalError("invalid", "decisions 必须是非空数组")
    if len(decisions) > 200:
        raise ApprovalError("invalid", "单次批签最多包含 200 条 AC 决定")

    normalized: list[dict[str, str]] = []
    seen_acs: set[str] = set()
    has_any_approved = False
    for idx, item in enumerate(decisions):
        if not isinstance(item, dict):
            raise ApprovalError("invalid", f"decisions[{idx}] 必须是对象")
        ac_id = str(item.get("ac_id") or "").strip()
        if not ac_id:
            raise ApprovalError("invalid", f"decisions[{idx}].ac_id 不能为空")
        if ac_id in seen_acs:
            raise ApprovalError("invalid", f"decisions 包含重复 ac_id：{ac_id}")
        seen_acs.add(ac_id)
        raw_dec = item.get("decision")
        if not isinstance(raw_dec, str) or not raw_dec.strip():
            raise ApprovalError("decision_invalid", f"AC {ac_id} 缺少显式 decision（approved / rejected）")
        dec = raw_dec.strip().lower()
        _check_decision(dec)
        meaning = _check_signature_meaning(item.get("signature_meaning"), dec)
        comment = str(item.get("comment") or "")
        if dec == "rejected" and not comment.strip():
            raise ApprovalError("comment_required", f"AC {ac_id} 驳回必须填写原因")
        if dec == "approved":
            has_any_approved = True
        normalized.append(
            {
                "ac_id": ac_id,
                "decision": dec,
                "comment": comment,
                "signature_meaning": meaning,
            }
        )

    batch_lease_key = f"{engagement_id}:ac_batch:{expected_snapshot_sha256}"
    batch_owner = _new_approval_id(ts)
    with store.portal_process_lock(data_dir):
        acquired_lease = _acquire_ha_ac_lease(data_dir, engagement_id, batch_lease_key, batch_owner, ts=ts)
        try:
            snap = _require_current(data_dir, engagement_id, expected_snapshot_sha256)
            valid_acs = ac_ids_of(snap.payload)
            for row in normalized:
                if row["ac_id"] not in valid_acs:
                    raise ApprovalError("ac_not_found", f"AC 不存在于已发布版本：{row['ac_id']}")

            if has_any_approved:
                # 基于当前项目全量有效证据汇总检查是否存在未覆盖环境真伪缺口（绝不允许盲批）
                from v2.fde import api as fde_api

                all_ev = fde_api._evidence(data_dir, engagement_id)
                fid_summary = fde_fidelity.summarize_fidelity_gaps(all_ev)
                if bool(fid_summary.get("honesty_banner_required")) and not bool(honesty_gaps_acknowledged):
                    raise ApprovalError(
                        "honesty_ack_required",
                        "当前交付仍存在未覆盖的生产环境真伪维度或显式缺口，批量批准前必须显式勾选诚实边界确认",
                    )

            existing_all = [
                r
                for r in list_approvals(data_dir, engagement_id, kind="ac")
                if r.snapshot_sha256 == expected_snapshot_sha256
            ]
            by_ac: dict[str, list[ApprovalRecord]] = {}
            for rec_old in existing_all:
                by_ac.setdefault(rec_old.subject_id, []).append(rec_old)

            result_records: list[ApprovalRecord] = []
            created_records: list[ApprovalRecord] = []
            try:
                for row in normalized:
                    ac_id = row["ac_id"]
                    dec = row["decision"]
                    meaning = row["signature_meaning"]
                    current = by_ac.get(ac_id) or []
                    if current and current[-1].email == email and current[-1].decision == dec:
                        prev_meaning = current[-1].effective_signature_meaning()
                        if not meaning or prev_meaning == meaning:
                            result_records.append(current[-1])
                            continue
                    rec = ApprovalRecord(
                        approval_id=_new_approval_id(ts),
                        engagement_id=engagement_id,
                        kind="ac",
                        subject_id=ac_id,
                        snapshot_sha256=expected_snapshot_sha256,
                        step="ac",
                        email=email,
                        role=APPROVER_ROLE,
                        decision=dec,
                        comment=row["comment"],
                        otp_verified=False,
                        created_at=_iso(ts),
                        signature_meaning=meaning,
                        signer_display_name=signer_name,
                    )
                    _save_and_sync_event(data_dir, rec)
                    created_records.append(rec)
                    result_records.append(rec)
            except Exception:
                # 任一条写入或事件同步失败：全量回滚本次批次新建的所有审批记录
                for rec_new in reversed(created_records):
                    _rollback_new_record(data_dir, rec_new)
                raise

            for rec_new in created_records:
                _audit(data_dir, rec_new, ts)
            return result_records
        finally:
            if acquired_lease:
                _release_ha_ac_lease(data_dir, batch_lease_key, batch_owner)


# ---------------------------------------------------------------- Go-Live 双签

def _go_live_records(data_dir: Path, engagement_id: str, snapshot_sha256: str) -> list[ApprovalRecord]:
    return [r for r in list_approvals(data_dir, engagement_id, kind="go_live", subject_id="go_live")
            if r.snapshot_sha256 == snapshot_sha256]


def _first_by_step(records: list[ApprovalRecord], step: str) -> ApprovalRecord | None:
    for r in records:
        if r.step == step:
            return r
    return None


def _check_go_live_turn(records: list[ApprovalRecord], approval_role: str, email: str) -> None:
    """按该快照已有记录推导当前应签步骤，并校验：已拒绝 / 已双签 / 步骤不对 / 同邮箱占两步。"""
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


def request_go_live_otp(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    snapshot_sha256: str,
    step: str,
    now: datetime | None = None,
) -> IssuedOtp:
    """为 Go-Live 批准签发邮箱 OTP（purpose=go_live），绑定（快照, 步骤, 邮箱）。

    在 store.LOCK 内：快照必须是当前已发布版本（否则 SnapshotStale，不发布、不落 OTP 文件）；
    再按该快照的 Go-Live 现状校验步骤（already_rejected / already_approved / wrong_step / same_email）；
    全部通过才签发。
    """
    if step not in GO_LIVE_STEPS:
        raise OtpError("invalid", f"step 必须是 {GO_LIVE_STEPS} 之一")
    clean_email = str(email or "").strip().lower()
    with store.portal_process_lock(data_dir):
        sha = _check_current(data_dir, engagement_id, snapshot_sha256).sha256
        _check_go_live_turn(_go_live_records(data_dir, engagement_id, sha), step, clean_email)
        return request_otp(data_dir, engagement_id=engagement_id, email=email,
                           snapshot_sha256=sha, step=step, now=now)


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


def _governance_tier_mode(data_dir: Path, engagement_id: str) -> str:
    """读取项目治理档位（异常或缺失时 fail-closed 回退 enterprise_strict）。"""
    from v2.fde import governance_tier as fde_tier

    try:
        info = fde_tier.get_governance_tier(Path(data_dir), engagement_id)
        mode = str(info.get("mode") or fde_tier.DEFAULT_MODE)
        return mode if mode in fde_tier.VALID_MODES else fde_tier.DEFAULT_MODE
    except Exception:  # noqa: BLE001
        return fde_tier.DEFAULT_MODE


def _all_published_acs_approved(data_dir: Path, engagement_id: str, snap: Snapshot) -> bool:
    """核验当前已发布快照中所有 AC 是否均已批准（复用 readiness.resolve_ac_decision 单一真源）。"""
    from . import readiness as portal_readiness

    ac_ids = [ac_id for ac_id in ac_ids_of(snap.payload) if ac_id]
    if not ac_ids:
        return False
    records = list_approvals(data_dir, engagement_id, kind="ac")
    snap_cache: dict[str, Snapshot | None] = {}
    for ac_id in ac_ids:
        res = portal_readiness.resolve_ac_decision(
            data_dir,
            engagement_id,
            ac_id,
            [r for r in records if r.subject_id == ac_id],
            snap,
            snap_cache=snap_cache,
        )
        if str(res.get("state") or "") != "approved":
            return False
    return True


def approve_go_live_solo(
    data_dir: Path,
    *,
    engagement_id: str,
    actor_email: str,
    actor_role: str,
    snapshot_sha256: str,
    decision: str = "approved",
    comment: str = "",
    signature_meaning: str = "",
    signer_display_name: str = "",
    now: datetime | None = None,
) -> ApprovalRecord:
    """小微项目（solo_fast）单老板终验确认：
    - 严格限定 governance_tier == solo_fast，enterprise_strict 项目一律 fail-closed 403；
    - 仅允许 client_approver；批准前必须全部已发布 AC 均为 approved；
    - 锚定当前 snapshot_sha256 并写入不可篡改审批记录、事件账与审计链。
    """
    ts = _now(now)
    email = _check_actor(actor_email, actor_role)
    _check_decision(decision)
    meaning = _check_signature_meaning(signature_meaning, decision)
    signer_name = _clean_signer_name(signer_display_name)
    if decision == "rejected" and not str(comment or "").strip():
        raise ApprovalError("comment_required", "驳回必须填写原因")
    if _governance_tier_mode(data_dir, engagement_id) != "solo_fast":
        raise ApprovalError("solo_signoff_forbidden", "当前项目为企业严控档位，必须执行业务与风控双人双签")

    slot_key = f"{engagement_id}:go_live:{snapshot_sha256}:{SOLO_GO_LIVE_STEP}"
    with store.portal_process_lock(data_dir):
        snap = _require_current(data_dir, engagement_id, snapshot_sha256)
        records = _go_live_records(data_dir, engagement_id, snapshot_sha256)
        if any(r.decision == "rejected" for r in records):
            raise ApprovalError("already_rejected", "该快照的最终验收已被驳回")
        solo_existing = _first_by_step(records, SOLO_GO_LIVE_STEP)
        if solo_existing is not None and solo_existing.decision == "approved":
            if decision == "approved" and solo_existing.email == email:
                return solo_existing
            raise ApprovalError("already_approved", "该快照已完成最终验收确认")
        if _first_by_step(records, "business") and _first_by_step(records, "risk"):
            raise ApprovalError("already_approved", "该快照已完成最终验收确认")
        if decision == "approved" and not _all_published_acs_approved(data_dir, engagement_id, snap):
            raise ApprovalError("ac_not_all_approved", "尚有未批准的验收标准，请先逐条确认全部验收标准后再完成最终验收")

        new_id = _new_approval_id(ts)
        claimed_slot = _claim_ha_go_live_slot(data_dir, engagement_id, slot_key, new_id, email, ts=ts)
        try:
            rec = ApprovalRecord(
                approval_id=new_id,
                engagement_id=engagement_id,
                kind="go_live",
                subject_id="go_live",
                snapshot_sha256=snapshot_sha256,
                step=SOLO_GO_LIVE_STEP,
                email=email,
                role=APPROVER_ROLE,
                decision=decision,
                comment=str(comment or ""),
                otp_verified=False,
                created_at=_iso(ts),
                signature_meaning=meaning or ("rejection" if decision == "rejected" else "approval"),
                signer_display_name=signer_name,
            )
            _save_and_sync_event(data_dir, rec)
            if claimed_slot:
                _commit_ha_go_live_slot(data_dir, engagement_id, slot_key, new_id, email, ts)
            _audit(data_dir, rec, ts)
            return rec
        except Exception:
            if claimed_slot:
                _release_ha_go_live_slot_if_owner(data_dir, slot_key, new_id)
            raise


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
    auth_mode: str = "",
    offline_code_id: str = "",
    offline_code: str = "",
    totp_code: str = "",
    signature_meaning: str = "",
    signer_display_name: str = "",
    now: datetime | None = None,
) -> ApprovalRecord:
    """Go-Live 串行双签的一票（v3.3 HA 唯一槽位 `expected_version=0` + v4.4 绑定式离线核验码/TOTP + Part 11 三要素绑定）。"""
    if str(auth_mode or "").strip().lower() == "solo_owner_signoff":
        return approve_go_live_solo(
            data_dir,
            engagement_id=engagement_id,
            actor_email=actor_email,
            actor_role=actor_role,
            snapshot_sha256=snapshot_sha256,
            decision=decision,
            comment=comment,
            signature_meaning=signature_meaning,
            signer_display_name=signer_display_name,
            now=now,
        )
    from . import accounts as portal_accounts

    ts = _now(now)
    email = _check_actor(actor_email, actor_role)
    _check_decision(decision)
    meaning = _check_signature_meaning(signature_meaning, decision)
    signer_name = _clean_signer_name(signer_display_name)
    if approval_role not in GO_LIVE_STEPS:
        raise ApprovalError("approval_role_invalid", f"approval_role 必须是 {GO_LIVE_STEPS} 之一")
    if decision == "rejected" and not str(comment or "").strip():
        raise ApprovalError("comment_required", "拒绝必须填写原因")

    mode_clean = str(auth_mode or "").strip().lower()
    if not mode_clean:
        if offline_code_id or offline_code:
            mode_clean = "offline_code"
        elif totp_code and not otp_challenge_id:
            mode_clean = "totp"
        else:
            mode_clean = "email_otp"
    if mode_clean not in ("email_otp", "offline_code", "totp"):
        raise ApprovalError("invalid", "auth_mode 必须是 email_otp / offline_code / totp 之一")

    slot_key = f"{engagement_id}:go_live:{snapshot_sha256}:{approval_role}"
    with store.portal_process_lock(data_dir):
        _require_current(data_dir, engagement_id, snapshot_sha256)
        records = _go_live_records(data_dir, engagement_id, snapshot_sha256)
        _check_go_live_turn(records, approval_role, email)

        new_id = _new_approval_id(ts)
        if decision == "approved":
            if mode_clean == "email_otp" and (not otp_challenge_id or not otp_code):
                raise OtpError("invalid", "批准 Go-Live 必须提供邮箱验证码")
            if mode_clean == "offline_code" and (not offline_code_id or not offline_code):
                raise portal_accounts.AccountError("invalid", "离线核验码编号与核验码均不能为空")
            if mode_clean == "totp" and not totp_code:
                raise portal_accounts.AccountError("totp_invalid", "请输入 6 位离线 TOTP 验证码")

        # 先以 expected_version=0 唯一建槽抢占本步骤（每快照每步骤全局仅允许 1 个胜者，彻底消除跨 Pod 双占坑）
        claimed_slot = _claim_ha_go_live_slot(data_dir, engagement_id, slot_key, new_id, email, ts=ts)
        try:
            # 抢槽后再复查一次已有记录，确保在跨 Pod 窗口内未被另一步骤拒绝/占用
            _check_go_live_turn(_go_live_records(data_dir, engagement_id, snapshot_sha256), approval_role, email)
            otp_verified = False
            if decision == "approved":
                if mode_clean == "offline_code":
                    portal_accounts.verify_offline_go_live_code(
                        data_dir,
                        code_id=offline_code_id,
                        code=offline_code,
                        engagement_id=engagement_id,
                        email=email,
                        snapshot_sha256=snapshot_sha256,
                        step=approval_role,
                        now=ts,
                    )
                elif mode_clean == "totp":
                    portal_accounts.verify_account_totp_for_go_live(
                        data_dir,
                        engagement_id=engagement_id,
                        email=email,
                        totp_code=totp_code,
                        snapshot_sha256=snapshot_sha256,
                        step=approval_role,
                        now=ts,
                    )
                else:
                    # 失败抛 OtpError，自动释放槽位且不写批准记录；OTP 必须绑定同一快照 + 同一步骤 + 同一邮箱
                    verify_otp(data_dir, challenge_id=otp_challenge_id, code=otp_code,
                               engagement_id=engagement_id, email=email,
                               snapshot_sha256=snapshot_sha256, step=approval_role, now=ts)
                otp_verified = True

            rec = ApprovalRecord(
                approval_id=new_id, engagement_id=engagement_id, kind="go_live",
                subject_id="go_live", snapshot_sha256=snapshot_sha256, step=approval_role,
                email=email, role=APPROVER_ROLE, decision=decision, comment=str(comment or ""),
                otp_verified=otp_verified, created_at=_iso(ts),
                signature_meaning=meaning, signer_display_name=signer_name,
            )
            # TASK-118：先保存新记录 + 写事件账，二者都成功后才提交槽位与写审计
            _save_and_sync_event(data_dir, rec)
            if claimed_slot:
                _commit_ha_go_live_slot(data_dir, engagement_id, slot_key, new_id, email, ts)
            _audit(data_dir, rec, ts)
            return rec
        except Exception:
            if claimed_slot:
                _release_ha_go_live_slot_if_owner(data_dir, slot_key, new_id)
            raise


def go_live_status(
    data_dir: Path,
    *,
    engagement_id: str,
    snapshot_sha256: str,
    current_sha256: str | None = None,
) -> dict:
    """由审批记录推导 Go-Live 状态（不持久化）。current_sha256 缺省时取已发布版本 SHA（无发布 → ""）。"""
    if current_sha256 is None:
        current_sha256 = current_snapshot_sha(data_dir, engagement_id)
    records = _go_live_records(data_dir, engagement_id, snapshot_sha256)
    business = _first_by_step(records, "business")
    risk = _first_by_step(records, "risk")
    solo_owner = _first_by_step(records, SOLO_GO_LIVE_STEP)
    tier_mode = _governance_tier_mode(data_dir, engagement_id)
    is_current = snapshot_sha256 == current_sha256

    if not is_current:
        state = "outdated"
    elif any(r.decision == "rejected" for r in records):
        state = "rejected"
    elif tier_mode == "solo_fast" and solo_owner is not None and solo_owner.decision == "approved":
        state = "approved"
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
        "governance_tier_mode": tier_mode,
        "business": business.as_dict() if business else None,
        "risk": risk.as_dict() if risk else None,
        "solo_owner": solo_owner.as_dict() if solo_owner else None,
        # TASK-064：按步骤顺序 business → risk，邮箱唯一（不受文件/目录顺序影响）
        "approved_emails": _approved_emails_in_step_order(records),
    }


__all__ = [
    "APPROVER_ROLE",
    "DECISIONS",
    "GO_LIVE_STEPS",
    "SOLO_GO_LIVE_STEP",
    "SIGNATURE_MEANINGS",
    "SIGNATURE_MEANING_LABELS",
    "ApprovalError",
    "ApprovalRecord",
    "SnapshotStale",
    "OtpError",
    "approvals_dir",
    "list_approvals",
    "approve_ac",
    "request_go_live_otp",
    "approve_go_live",
    "approve_go_live_solo",
    "go_live_status",
]
