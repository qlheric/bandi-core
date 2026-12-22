"""TASK-118：Portal 新签认写事件账 + 生命周期双投影安全选源测试。

覆盖：
1. approve_ac 新 approved/rejected 写 signoff.recorded 事件（字段/哈希链/幂等/改票/不补录旧记录）；
2. approve_go_live business→risk 两条事件、reject 事件、OTP 失败不写、幂等不重复；
3. 事件账损坏 / append_event 抛错 → 新 ApprovalRecord 回滚、无成功审计、event_log_error；
   HTTP 映射为 503 event_log_error；Go-Live 失败后可重新申请 OTP 并成功；
4. 双投影选源：无账/空账/损坏/一致/不一致/旧项目后续阶段首条事件；FDE detail lifecycle+shadow；
   Portal engagement_view 选源一致且快照 payload/hash 不变；
5. 读 helper 不修改 events/approval 文件字节。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api as fde_api  # noqa: E402
from v2.fde import events as fde_events  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import portal_events  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import approvals, auth, http_api, otp, snapshots  # noqa: E402
from v2.portal.approvals import ApprovalError  # noqa: E402

NOW = datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"
BIZ = "biz@example.test"
RISK = "risk@example.test"
FAKE_CODE = "135790"   # 合成测试码（monkeypatch），非真实 OTP


# ---------------------------------------------------------------- 夹具

@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点", stage="prove",
    ))
    fde_store.save_ard(tmp_path, fde_models.ARD(
        engagement_id="e1", version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        status="locked",
    ))
    fde_store.save_evidence(tmp_path, fde_models.Evidence(
        evidence_id="ev-client", engagement_id="e1", ac_ids=("AC-1",), kind="report",
        ref="reports/ev-client.md", sha256="a" * 64, visibility="client",
    ))
    fde_store.save_packet(tmp_path, fde_models.GoLivePacket(
        engagement_id="e1", status="ready", evidence_ids=("ev-client",),
    ))
    return tmp_path


@pytest.fixture()
def sha(data_dir: Path) -> str:
    return snapshots.publish_release(data_dir, "e1", published_by="fde@example.test", now=NOW).sha256


def _approval_files(data_dir: Path, eid: str = "e1") -> list[Path]:
    folder = approvals.approvals_dir(data_dir, eid)
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def _audit_actions(data_dir: Path) -> list[str]:
    return [row["action"] for row in auth.read_audit(data_dir)]


def _log_path(data_dir: Path, eid: str = "e1") -> Path:
    return fde_events.event_log_path(data_dir, eid)


def _go_live(data_dir: Path, sha: str, *, email: str, step: str, decision: str = "approved",
             comment: str = "", now: datetime = NOW):
    cid, raw = "", ""
    if decision == "approved":
        issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=email,
                                               snapshot_sha256=sha, step=step, now=now)
        cid, raw = issued.challenge_id, issued.code
    return approvals.approve_go_live(
        data_dir, engagement_id="e1", actor_email=email, actor_role=APPROVER,
        approval_role=step, snapshot_sha256=sha, decision=decision, comment=comment,
        otp_challenge_id=cid, otp_code=raw, now=now,
    )


# ================================================================ 1. AC 写事件

def test_approve_ac_approved_writes_signoff_event(data_dir: Path, sha: str) -> None:
    rec = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                               actor_role=APPROVER, snapshot_sha256=sha, decision="approved",
                               comment="同意", now=NOW)
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 1
    ev = records[0]
    assert ev["event_type"] == "signoff.recorded"
    assert ev["actor"] == "portal"
    assert ev["occurred_at"] == rec.created_at
    assert ev["payload"] == {
        "scope": "ac", "target": "AC-1", "decision": "approved",
        "actor_email": BIZ, "comment": "同意",
        "evidence_ref": f"portal-approval:{rec.approval_id}",
    }
    assert fde_events.verify_events(records, "e1") is True
    proj = fde_events.project_events("e1", records)
    assert proj["internal_phase"]["key"] == "phase0"
    assert proj["signoff_count"] == 1


def test_approve_ac_rejected_writes_rejected_event(data_dir: Path, sha: str) -> None:
    rec = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-2", actor_email=BIZ,
                               actor_role=APPROVER, snapshot_sha256=sha, decision="rejected",
                               comment="不达标", now=NOW)
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 1
    payload = records[0]["payload"]
    assert payload["scope"] == "ac" and payload["target"] == "AC-2"
    assert payload["decision"] == "rejected" and payload["comment"] == "不达标"
    assert payload["evidence_ref"] == f"portal-approval:{rec.approval_id}"


def test_approve_ac_idempotent_retry_does_not_append_event(data_dir: Path, sha: str) -> None:
    first = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                                 actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    again = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                                 actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    assert again.approval_id == first.approval_id
    assert len(fde_events.load_events(data_dir, "e1")) == 1


def test_approve_ac_change_ticket_and_other_actor_append_distinct_events(data_dir: Path, sha: str) -> None:
    r1 = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                              actor_role=APPROVER, snapshot_sha256=sha, decision="approved", now=NOW)
    # 同邮箱改票
    r2 = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                              actor_role=APPROVER, snapshot_sha256=sha, decision="rejected",
                              comment="改票", now=NOW)
    # 他人追加
    r3 = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=RISK,
                              actor_role=APPROVER, snapshot_sha256=sha, decision="approved",
                              now=NOW)
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 3
    refs = [r["payload"]["evidence_ref"] for r in records]
    assert refs == [f"portal-approval:{r.approval_id}" for r in (r1, r2, r3)]
    assert len(set(refs)) == 3
    assert [r["payload"]["decision"] for r in records] == ["approved", "rejected", "approved"]
    assert fde_events.verify_events(records, "e1") is True


def test_legacy_approval_not_backfilled(data_dir: Path, sha: str) -> None:
    """存量旧 ApprovalRecord 不自动补录：手动放置旧记录后，新签认只写新的一条。"""
    old = approvals.ApprovalRecord(
        approval_id="apr_legacy_0001", engagement_id="e1", kind="ac", subject_id="AC-2",
        snapshot_sha256=sha, step="ac", email=BIZ, role=APPROVER, decision="approved",
        comment="旧", otp_verified=False, created_at="2026-12-01T00:00:00+00:00",
    )
    folder = approvals.approvals_dir(data_dir, "e1")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{old.approval_id}.json").write_text(json.dumps(old.as_dict()), encoding="utf-8")
    rec = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                               actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 1
    assert records[0]["payload"]["evidence_ref"] == f"portal-approval:{rec.approval_id}"
    assert all("apr_legacy_0001" not in r["payload"]["evidence_ref"] for r in records)


# ================================================================ 2. Go-Live 写事件

def test_go_live_business_then_risk_write_two_events(data_dir: Path, sha: str, monkeypatch) -> None:
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)
    rb = _go_live(data_dir, sha, email=BIZ, step="business", now=NOW)
    rr = _go_live(data_dir, sha, email=RISK, step="risk", now=NOW + timedelta(seconds=5))
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 2
    p0, p1 = records[0]["payload"], records[1]["payload"]
    assert p0["scope"] == "go_live" and p0["target"] == "business"
    assert p1["scope"] == "go_live" and p1["target"] == "risk"
    assert p0["decision"] == p1["decision"] == "approved"
    assert p0["actor_email"] == BIZ and p1["actor_email"] == RISK
    assert p0["evidence_ref"] == f"portal-approval:{rb.approval_id}"
    assert p1["evidence_ref"] == f"portal-approval:{rr.approval_id}"
    assert all(r["actor"] == "portal" for r in records)
    assert records[0]["occurred_at"] == rb.created_at and records[1]["occurred_at"] == rr.created_at
    assert fde_events.verify_events(records, "e1") is True


def test_go_live_reject_writes_rejected_event(data_dir: Path, sha: str) -> None:
    rec = _go_live(data_dir, sha, email=BIZ, step="business", decision="rejected", comment="风险")
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 1
    assert records[0]["payload"] == {
        "scope": "go_live", "target": "business", "decision": "rejected",
        "actor_email": BIZ, "comment": "风险",
        "evidence_ref": f"portal-approval:{rec.approval_id}",
    }


def test_go_live_otp_failure_writes_no_event(data_dir: Path, sha: str, monkeypatch) -> None:
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)
    issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                           snapshot_sha256=sha, step="business", now=NOW)
    with pytest.raises(otp.OtpError):
        approvals.approve_go_live(
            data_dir, engagement_id="e1", actor_email=BIZ, actor_role=APPROVER,
            approval_role="business", snapshot_sha256=sha, otp_challenge_id=issued.challenge_id,
            otp_code="000000" if issued.code != "000000" else "111111", now=NOW,
        )
    assert not _log_path(data_dir).exists()
    # 前置校验失败（wrong_step）也不写事件
    with pytest.raises(ApprovalError):
        _go_live(data_dir, sha, email=BIZ, step="risk")
    assert not _log_path(data_dir).exists()


def test_go_live_duplicate_does_not_duplicate_event(data_dir: Path, sha: str, monkeypatch) -> None:
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)
    _go_live(data_dir, sha, email=BIZ, step="business", now=NOW)
    # 已双签前的重复 business → wrong_step / already_approved，不写事件
    with pytest.raises(ApprovalError):
        _go_live(data_dir, sha, email=RISK, step="business", now=NOW + timedelta(seconds=5))
    assert len(fde_events.load_events(data_dir, "e1")) == 1
    _go_live(data_dir, sha, email=RISK, step="risk", now=NOW + timedelta(seconds=10))
    with pytest.raises(ApprovalError):
        _go_live(data_dir, sha, email=BIZ, step="risk", now=NOW + timedelta(seconds=70))
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 2
    assert [r["payload"]["target"] for r in records] == ["business", "risk"]


# ================================================================ 3. 失败回滚

def test_ac_event_failure_rolls_back_new_record_and_audit(data_dir: Path, sha: str, monkeypatch) -> None:
    before_files = _approval_files(data_dir)

    def boom(*args, **kwargs):
        raise fde_events.EventLogError("io_error", "写失败")

    monkeypatch.setattr(fde_events, "append_event", boom)
    with pytest.raises(ApprovalError) as ei:
        approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                             actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    assert ei.value.code == "event_log_error"
    assert _approval_files(data_dir) == before_files
    assert "approval_recorded" not in _audit_actions(data_dir)
    assert len(approvals.list_approvals(data_dir, "e1")) == 0


def test_go_live_event_failure_rolls_back_and_otp_can_be_reissued(data_dir: Path, sha: str, monkeypatch) -> None:
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)
    issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=BIZ,
                                           snapshot_sha256=sha, step="business", now=NOW)
    real_append = fde_events.append_event

    def boom(*args, **kwargs):
        raise fde_events.EventLogError("io_error", "写失败")

    monkeypatch.setattr(fde_events, "append_event", boom)
    with pytest.raises(ApprovalError) as ei:
        approvals.approve_go_live(
            data_dir, engagement_id="e1", actor_email=BIZ, actor_role=APPROVER,
            approval_role="business", snapshot_sha256=sha,
            otp_challenge_id=issued.challenge_id, otp_code=issued.code, now=NOW,
        )
    assert ei.value.code == "event_log_error"
    assert _approval_files(data_dir) == []
    assert "approval_recorded" not in _audit_actions(data_dir)
    # OTP 已消费不可恢复；等待冷却后重新申请（NOW + 61s）并成功
    monkeypatch.setattr(fde_events, "append_event", real_append)
    rec = _go_live(data_dir, sha, email=BIZ, step="business", now=NOW + timedelta(seconds=61))
    assert len(approvals.list_approvals(data_dir, "e1")) == 1
    records = fde_events.load_events(data_dir, "e1")
    assert len(records) == 1
    assert records[0]["payload"]["evidence_ref"] == f"portal-approval:{rec.approval_id}"


def test_event_failure_on_corrupt_log_rolls_back_new_record(data_dir: Path, sha: str) -> None:
    approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                         actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    log_path = _log_path(data_dir)
    log_path.write_text("{not json\n", encoding="utf-8")
    files_before = _approval_files(data_dir)
    with pytest.raises(ApprovalError) as ei:
        approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-2", actor_email=BIZ,
                             actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    assert ei.value.code == "event_log_error"
    assert _approval_files(data_dir) == files_before   # 旧记录保留，新记录被回滚
    assert log_path.read_text(encoding="utf-8") == "{not json\n"  # 损坏账不被覆盖/修复


def test_event_log_error_maps_to_safe_http_503() -> None:
    err = http_api._map_kernel_error(ApprovalError("event_log_error", "签认事件同步失败"))
    assert err.status == 503
    assert err.code == "event_log_error"
    assert "Traceback" not in str(err) and "events.jsonl" not in str(err)


# ================================================================ 4. 双投影选源

def _seed_design_only(tmp_path: Path) -> None:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t", engagement_id="e1", customer="客户", title="试点", stage="prove", data_level="L2",
    ))


def test_select_no_event_log_is_readonly(data_dir: Path) -> None:
    res = portal_events.select_lifecycle(data_dir, "e1", "prove")
    assert res["source"] == "legacy_stage_mapping"
    assert res["selected"]["internal_phase"]["key"] == "phase2"
    sh = res["shadow"]
    assert sh["status"] == "no_event_log" and sh["event_log_present"] is False
    assert sh["event_log"] is None and sh["phase_match"] is False and sh["error"] == ""
    assert not _log_path(data_dir).exists()
    assert not (fde_store.engagement_dir(data_dir, "e1") / "events.lock").exists()


def test_select_empty_event_log_is_empty(data_dir: Path) -> None:
    _log_path(data_dir).write_bytes(b"")
    res = portal_events.select_lifecycle(data_dir, "e1", "prove")
    assert res["source"] == "legacy_stage_mapping"
    assert res["shadow"]["status"] == "empty" and res["shadow"]["event_log_present"] is True
    assert res["shadow"]["event_log"] is None


def test_select_corrupt_event_log_falls_back_without_500(data_dir: Path) -> None:
    _log_path(data_dir).write_text("{bad\n", encoding="utf-8")
    res = portal_events.select_lifecycle(data_dir, "e1", "prove")
    assert res["source"] == "legacy_stage_mapping"
    assert res["selected"]["internal_phase"]["key"] == "phase2"
    assert res["shadow"]["status"] == "corrupt"
    assert res["shadow"]["error"] == "corrupt_log"
    # FDE detail 不再 500，且 shadow 显式暴露 corrupt
    detail = fde_api.engagement_detail(data_dir, "e1")
    assert detail["lifecycle"]["source"] == "legacy_stage_mapping"
    assert detail["lifecycle_shadow"]["status"] == "corrupt"
    # Portal 客户视图不暴露 shadow / 错误
    view = http_api.engagement_view(data_dir, "e1")
    assert view["lifecycle"]["source"] == "legacy_stage_mapping"
    assert "lifecycle_shadow" not in view


def test_select_mismatch_legacy_fallback_for_new_event_on_old_project(data_dir: Path, sha: str) -> None:
    """旧项目（stage=prove→phase2）第一条 Portal 新签认事件 → event phase0 ≠ legacy phase2 → mismatch，legacy 兜底。"""
    approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                         actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    res = portal_events.select_lifecycle(data_dir, "e1", "prove")
    sh = res["shadow"]
    assert sh["status"] == "mismatch"
    assert sh["phase_match"] is False
    assert sh["event_phase"] == "phase0" and sh["legacy_phase"] == "phase2"
    assert res["source"] == "legacy_stage_mapping"
    assert res["selected"]["internal_phase"]["key"] == "phase2"
    assert sh["event_log"]["internal_phase"]["key"] == "phase0"   # 保留供内部对照
    assert sh["event_log_present"] is True
    detail = fde_api.engagement_detail(data_dir, "e1")
    assert detail["lifecycle"]["internal_phase"]["key"] == "phase2"
    assert detail["lifecycle_shadow"]["status"] == "mismatch"


def test_select_phase_match_chooses_event_log(data_dir: Path) -> None:
    """legacy stage=design→phase1；事件推进到 phase1 → 一致 → 选 event_log。"""
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点", stage="design",
    ))
    fde_events.append_event(data_dir, "e1", "signoff.recorded",
                            {"scope": "phase", "target": "phase1", "decision": "approved"},
                            occurred_at="2026-12-17T08:00:00+00:00")
    res = portal_events.select_lifecycle(data_dir, "e1", "design")
    assert res["source"] == "event_log"
    assert res["selected"]["internal_phase"]["key"] == "phase1"
    assert res["shadow"]["status"] == "event_log_selected"
    assert res["shadow"]["phase_match"] is True
    detail = fde_api.engagement_detail(data_dir, "e1")
    assert detail["lifecycle"]["source"] == "event_log"
    assert detail["lifecycle_shadow"]["status"] == "event_log_selected"


def test_portal_view_uses_same_selection_and_snapshot_unchanged(data_dir: Path, sha: str) -> None:
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点", stage="design",
    ))
    current_sha = snapshots.publish_release(data_dir, "e1", published_by="fde@example.test", now=NOW).sha256
    before_payload = json.dumps(portal_snapshots_payload(data_dir, "e1"), sort_keys=True)
    fde_events.append_event(data_dir, "e1", "signoff.recorded",
                            {"scope": "phase", "target": "phase1", "decision": "approved"},
                            occurred_at="2026-12-17T08:00:00+00:00")
    view = http_api.engagement_view(data_dir, "e1")
    # 已发布快照 payload 的 legacy stage=design → phase1，与事件一致 → 选 event_log
    assert view["lifecycle"]["source"] == "event_log"
    assert view["lifecycle"]["internal_phase"]["key"] == "phase1"
    assert "lifecycle_shadow" not in view
    after_payload = json.dumps(portal_snapshots_payload(data_dir, "e1"), sort_keys=True)
    assert after_payload == before_payload
    assert view["snapshot_sha256"] == current_sha


def portal_snapshots_payload(data_dir: Path, eid: str) -> dict:
    snap = snapshots.published_snapshot(data_dir, eid)
    return snap.payload if snap is not None else {}


def test_read_helper_does_not_mutate_files(data_dir: Path, sha: str) -> None:
    approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email=BIZ,
                         actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    log_path = _log_path(data_dir)
    log_before = log_path.read_bytes()
    files_before = {p.name: p.read_bytes() for p in _approval_files(data_dir)}
    portal_events.select_lifecycle(data_dir, "e1", "prove")
    fde_api.engagement_detail(data_dir, "e1")
    http_api.engagement_view(data_dir, "e1")
    assert log_path.read_bytes() == log_before
    assert {p.name: p.read_bytes() for p in _approval_files(data_dir)} == files_before
