"""TASK-087：CR 标准预授权目录 + 紧急变更 24h 复盘内核 / readiness / 发布闸测试。

覆盖：
A. standard：目录缺失/空/无匹配/版本不符/条目 disabled → standard_not_preauthorized（不写盘/不审计）；
   合法目录+ref+version → approved 且 catalog_ref/version 落 CR/entry；目录损坏各类 → corrupt；
   目录不存在时 preview/assess 不创建目录文件；旧 CR JSON 缺新字段可读且默认空。
B. emergency：评估/首签不设 due；最终批准时 due_at == 完成时刻 now+24h；rejected 不设 due；
   now=due 前 1s pending；now==due overdue；readiness client_approved True / ready False；
   publish_release 抛 emergency_post_review_overdue 且不写快照/不改指针；
   record_post_review 后 completed / ready 恢复 / publish 成功；重复登记 invalid_state；
   缺 summary / 无 refs / 字符串 refs / 角色 forbidden / 非 emergency / 未 approved 均拒绝。
C. fde_api._next_action：逾期 → “补紧急变更复盘（逾期）”；补齐后 → “进入运营复查”。

全部冻结 now；走真实内核调用（不直接改 JSON 模拟结果，旧数据兼容用 write_text 落旧格式文件）。
OTP 用 monkeypatch 固定假码（断言不回显）。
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
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import approvals, auth, otp, snapshots  # noqa: E402
from v2.portal import change_requests as crm  # noqa: E402
from v2.portal.change_requests import ChangeRequestError  # noqa: E402
from v2.portal.models import PortalError  # noqa: E402
from v2.portal.readiness import client_readiness  # noqa: E402
from v2.portal.snapshots import SnapshotError  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)
EID = "e1"
REV = "rev@client.com"
BIZ = "biz@client.com"
RISK = "risk@client.com"
FDE = "fde@vendor.com"
LEAD = "lead@vendor.com"
APPROVER = "client_approver"
FAKE_CODE = "864209"   # 测试假码（monkeypatch 注入），非真实 OTP
CATALOG_VERSION = "2026.1"
CATALOG_REF = "std-export"
CATALOG_REF_NO_ENABLED = "std-auto"
CATALOG_REL = Path("fde") / "portal" / "standard-catalog.json"


# ---------------------------------------------------------------- 夹具

@pytest.fixture(autouse=True)
def _fixed_otp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)


def _write_catalog(data_dir: Path, payload) -> Path:
    path = data_dir / CATALOG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


VALID_CATALOG = {
    "version": CATALOG_VERSION,
    "entries": [
        {"id": CATALOG_REF, "title": "标准导出变更", "enabled": True},
        {"id": CATALOG_REF_NO_ENABLED, "title": "缺省 enabled 条目"},   # enabled 缺省 ⇒ 视作 true
        {"id": "std-off", "title": "已停用条目", "enabled": False},
    ],
    "unknown_field": {"ignored": True},
}


@pytest.fixture(autouse=True)
def _seed_engagement(tmp_path: Path) -> None:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id=EID, customer="客户A", title="试点", stage="prove"))


@pytest.fixture()
def catalog_data_dir(tmp_path: Path) -> Path:
    """带合法目录文件的 data_dir（用于 standard 通过路径）。"""
    _write_catalog(tmp_path, VALID_CATALOG)
    return tmp_path


@pytest.fixture()
def ready_data_dir(tmp_path: Path) -> Path:
    """完整可发布 fixture：engagement + locked ARD(2 AC) + client 证据 + packet。"""
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id=EID, customer="客户A", title="试点", stage="prove"))
    fde_store.save_ard(tmp_path, fde_models.ARD(
        engagement_id=EID, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
                    fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归")),
        status="locked",
    ))
    fde_store.save_evidence(tmp_path, fde_models.Evidence(
        evidence_id="ev1", engagement_id=EID, ac_ids=("AC-1", "AC-2"), kind="report",
        ref="reports/ev1.md", sha256="a" * 64, visibility="client",
    ))
    fde_store.save_packet(tmp_path, fde_models.GoLivePacket(
        engagement_id=EID, status="ready", evidence_ids=("ev1",)))
    return tmp_path


# ---------------------------------------------------------------- 工具

def _submit(data_dir: Path, **kw) -> crm.ChangeRequest:
    args = dict(engagement_id=EID, actor_email=REV, actor_role="client_reviewer",
                title="加导出", description="需要 CSV", now=NOW)
    args.update(kw)
    return crm.submit_change_request(data_dir, **args)


def _assess(data_dir: Path, cr_id: str, tier: str, **kw) -> crm.ChangeRequest:
    args = dict(engagement_id=EID, cr_id=cr_id, actor_email=FDE, actor_role="fde",
                risk_tier=tier, impact_analysis="影响 AC-1，+2 人日", now=NOW)
    args.update(kw)
    return crm.assess_change_request(data_dir, **args)


def _decide(data_dir: Path, cr_id: str, email: str, role: str = APPROVER, **kw) -> crm.ChangeRequest:
    args = dict(engagement_id=EID, cr_id=cr_id, actor_email=email, actor_role=role, now=NOW)
    args.update(kw)
    return crm.decide_change_request(data_dir, **args)


def _approved_emergency(data_dir: Path, *, approve_at: datetime) -> crm.ChangeRequest:
    """提交 → 评估 emergency → Lead 首签 → 客户票批准（approve_at 为完成时刻）。"""
    cr = _submit(data_dir)
    _assess(data_dir, cr.cr_id, "emergency")
    _decide(data_dir, cr.cr_id, LEAD, role="fde_lead", now=approve_at - timedelta(minutes=10))
    return _decide(data_dir, cr.cr_id, BIZ, now=approve_at)


def _record(data_dir: Path, cr_id: str, **kw) -> crm.ChangeRequest:
    args = dict(engagement_id=EID, cr_id=cr_id, actor_email=FDE, actor_role="fde",
                summary="复盘完成：影响已在 2h 内回滚", evidence_refs=["incident-42", "postmortem-7"],
                now=NOW)
    args.update(kw)
    return crm.record_post_review(data_dir, **args)


def _audit_actions(data_dir: Path) -> list[str]:
    return [r["action"] for r in auth.read_audit(data_dir)]


def _cr_file(data_dir: Path, cr_id: str) -> Path:
    return crm.change_requests_dir(data_dir, EID) / f"{cr_id}.json"


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _code(exc_info) -> str:
    return exc_info.value.code


def _publish_and_approve_all(data_dir: Path, sha: str | None = None) -> str:
    """发布（若未发布）并走完 AC 全批 + Go-Live 双签。"""
    if sha is None:
        sha = snapshots.publish_release(data_dir, EID, published_by="fde@corp.com", now=NOW).sha256
    for ac_id in ("AC-1", "AC-2"):
        approvals.approve_ac(data_dir, engagement_id=EID, ac_id=ac_id, actor_email=BIZ,
                             actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    for email, step in ((BIZ, "business"), (RISK, "risk")):
        issued = approvals.request_go_live_otp(
            data_dir, engagement_id=EID, email=email, snapshot_sha256=sha, step=step, now=NOW)
        approvals.approve_go_live(
            data_dir, engagement_id=EID, actor_email=email, actor_role=APPROVER,
            approval_role=step, snapshot_sha256=sha, decision="approved", comment="",
            otp_challenge_id=issued.challenge_id, otp_code=issued.code, now=NOW)
    return sha


# ================================================================ A. standard 预授权

def test_standard_no_catalog_file_rejected_and_no_write(tmp_path: Path) -> None:
    cr = _submit(tmp_path)
    before = _cr_file(tmp_path, cr.cr_id).read_bytes()
    audit_before = len(auth.read_audit(tmp_path))
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "standard", catalog_ref=CATALOG_REF, catalog_version=CATALOG_VERSION)
    assert _code(ei) == "standard_not_preauthorized"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "requested"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).approvals == ()
    assert _cr_file(tmp_path, cr.cr_id).read_bytes() == before
    assert len(auth.read_audit(tmp_path)) == audit_before
    # 目录不存在时不得创建目录文件
    assert not (tmp_path / CATALOG_REL).exists()


def test_standard_missing_ref_or_version_rejected(tmp_path: Path) -> None:
    _write_catalog(tmp_path, VALID_CATALOG)
    cr = _submit(tmp_path)
    for ref, ver in (("", CATALOG_VERSION), ("  ", CATALOG_VERSION),
                     (CATALOG_REF, ""), (CATALOG_REF, "   "), ("", "")):
        with pytest.raises(ChangeRequestError) as ei:
            _assess(tmp_path, cr.cr_id, "standard", catalog_ref=ref, catalog_version=ver)
        assert _code(ei) == "standard_not_preauthorized"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "requested"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).approvals == ()


def test_standard_empty_entries_rejected(tmp_path: Path) -> None:
    _write_catalog(tmp_path, {"version": CATALOG_VERSION, "entries": []})
    cr = _submit(tmp_path)
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "standard", catalog_ref=CATALOG_REF, catalog_version=CATALOG_VERSION)
    assert _code(ei) == "standard_not_preauthorized"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "requested"


def test_standard_unmatched_ref_or_wrong_version_rejected(tmp_path: Path) -> None:
    _write_catalog(tmp_path, VALID_CATALOG)
    cr = _submit(tmp_path)
    # 无匹配 ref
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "standard", catalog_ref="no-such-ref",
                catalog_version=CATALOG_VERSION)
    assert _code(ei) == "standard_not_preauthorized"
    # 版本不符
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "standard", catalog_ref=CATALOG_REF, catalog_version="2025.9")
    assert _code(ei) == "standard_not_preauthorized"
    # 条目 enabled=false
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "standard", catalog_ref="std-off", catalog_version=CATALOG_VERSION)
    assert _code(ei) == "standard_not_preauthorized"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "requested"
    assert _audit_actions(tmp_path)[-1] == "change_request_submitted"


def test_standard_valid_catalog_preapproves_and_records_refs(catalog_data_dir: Path) -> None:
    cr = _submit(catalog_data_dir)
    done = _assess(catalog_data_dir, cr.cr_id, "standard", catalog_ref=f"  {CATALOG_REF} ",
                   catalog_version=f" {CATALOG_VERSION} ")
    assert done.status == "approved"
    assert done.risk_tier == "standard"
    assert done.catalog_ref == CATALOG_REF and done.catalog_version == CATALOG_VERSION
    assert done.approvals[-1]["step"] == "preauthorized"
    assert done.approvals[-1]["catalog_ref"] == CATALOG_REF
    assert done.approvals[-1]["catalog_version"] == CATALOG_VERSION
    assert _audit_actions(catalog_data_dir)[-1] == "change_request_preapproved"
    stored = crm.load_change_request(catalog_data_dir, EID, cr.cr_id)
    assert stored == done
    # 磁盘 JSON 也落了 catalog_ref/version 与 entry 字段
    raw = json.loads(_cr_file(catalog_data_dir, cr.cr_id).read_text(encoding="utf-8"))
    assert raw["catalog_ref"] == CATALOG_REF and raw["catalog_version"] == CATALOG_VERSION
    assert raw["approvals"][-1]["catalog_ref"] == CATALOG_REF


def test_standard_entry_enabled_default_true_allowed(catalog_data_dir: Path) -> None:
    cr = _submit(catalog_data_dir)
    done = _assess(catalog_data_dir, cr.cr_id, "standard", catalog_ref=CATALOG_REF_NO_ENABLED,
                   catalog_version=CATALOG_VERSION)
    assert done.status == "approved"


def test_standard_other_tiers_ignore_catalog_params(tmp_path: Path) -> None:
    """其它档忽略目录参数：目录损坏也不影响 normal/high/emergency，且不写入 catalog 字段。"""
    _write_catalog(tmp_path, "{not json")
    for tier in ("normal", "high", "emergency"):
        item = _submit(tmp_path)
        done = _assess(tmp_path, item.cr_id, tier, catalog_ref=CATALOG_REF,
                       catalog_version=CATALOG_VERSION)
        assert done.status == "pending_approval"
        assert done.catalog_ref == "" and done.catalog_version == ""


@pytest.mark.parametrize("payload", [
    "{bad json",
    "[]",
    {"version": "", "entries": []},
    {"version": 123, "entries": []},
    {"entries": []},
    {"version": CATALOG_VERSION},
    {"version": CATALOG_VERSION, "entries": {}},
    {"version": CATALOG_VERSION, "entries": ["not-dict"]},
    {"version": CATALOG_VERSION, "entries": [{"title": "缺 id"}]},
    {"version": CATALOG_VERSION, "entries": [{"id": "", "title": "空 id"}]},
    {"version": CATALOG_VERSION, "entries": [{"id": "a", "title": ""}]},
    {"version": CATALOG_VERSION, "entries": [{"id": "a"}]},
    {"version": CATALOG_VERSION, "entries": [{"id": "a", "title": "t", "enabled": "true"}]},
    {"version": CATALOG_VERSION, "entries": [{"id": "a", "title": "t1"},
                                             {"id": "a", "title": "t2"}]},
])
def test_standard_corrupt_catalog_fail_closed(tmp_path: Path, payload) -> None:
    _write_catalog(tmp_path, payload)
    with pytest.raises(ChangeRequestError) as ei:
        crm.load_standard_catalog(tmp_path)
    assert _code(ei) == "corrupt"
    cr = _submit(tmp_path)
    with pytest.raises(ChangeRequestError) as ei2:
        _assess(tmp_path, cr.cr_id, "standard", catalog_ref="a", catalog_version=CATALOG_VERSION)
    assert _code(ei2) == "corrupt"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "requested"


def test_load_standard_catalog_missing_returns_none(tmp_path: Path) -> None:
    assert crm.load_standard_catalog(tmp_path) is None
    assert not (tmp_path / CATALOG_REL).exists()


def test_preview_and_readiness_do_not_create_catalog(tmp_path: Path) -> None:
    """目录不存在时 preview / assess(standard) 不创建目录文件；readiness 只读。"""
    snap = snapshots.publish_release(tmp_path, EID, now=NOW)
    assert snap.sha256
    cr = _submit(tmp_path)
    assert crm.load_standard_catalog(tmp_path) is None
    before = _tree_bytes(tmp_path)
    assert crm.load_standard_catalog(tmp_path) is None
    snapshots.build_snapshot_payload(tmp_path, EID)        # preview 底层
    client_readiness(tmp_path, EID, now=NOW)
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "standard", catalog_ref=CATALOG_REF, catalog_version=CATALOG_VERSION)
    assert _code(ei) == "standard_not_preauthorized"
    assert not (tmp_path / CATALOG_REL).exists()
    assert crm.load_standard_catalog(tmp_path) is None
    assert _tree_bytes(tmp_path) == before                 # 全树字节不变（不写盘、不审计）


def test_old_cr_json_without_new_fields_loads_with_defaults(tmp_path: Path) -> None:
    """旧 CR JSON 缺 catalog_ref/catalog_version/post_review_due_at/post_review 仍可 load，默认空。"""
    legacy = {
        "cr_id": "cr_legacy0000000000000000001", "engagement_id": EID,
        "title": "旧单", "description": "旧描述", "status": "approved", "risk_tier": "standard",
        "impact_analysis": "旧评估", "assessed_by": FDE, "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(), "approvals": [],
    }
    folder = crm.change_requests_dir(tmp_path, EID)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{legacy['cr_id']}.json").write_text(
        json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    cr = crm.load_change_request(tmp_path, EID, legacy["cr_id"])
    assert cr.catalog_ref == "" and cr.catalog_version == ""
    assert cr.post_review_due_at == "" and cr.post_review == {}
    d = cr.as_dict()
    for key in ("catalog_ref", "catalog_version", "post_review_due_at", "post_review"):
        assert key in d
    assert d["catalog_ref"] == "" and d["post_review"] == {}


def test_old_approved_emergency_without_due_not_retroactive(tmp_path: Path) -> None:
    """旧已批准 emergency 无 post_review_due_at：不追溯 overdue，不阻止发布。"""
    legacy = {
        "cr_id": "cr_legacy_emergency_0001", "engagement_id": EID,
        "title": "旧紧急单", "description": "d", "status": "approved", "risk_tier": "emergency",
        "created_at": NOW.isoformat(), "updated_at": NOW.isoformat(),
        "approvals": [{"step": "fde_lead", "decision": "approved"},
                      {"step": "client", "decision": "approved"}],
    }
    folder = crm.change_requests_dir(tmp_path, EID)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{legacy['cr_id']}.json").write_text(json.dumps(legacy), encoding="utf-8")
    later = NOW + timedelta(days=30)
    state = crm.emergency_post_review_state(tmp_path, EID, now=later)
    assert state == {"pending": [], "overdue": [], "completed": []}
    snapshots.publish_release(tmp_path, EID, now=later)   # 不被旧无 due 单阻止
    r = client_readiness(tmp_path, EID, now=later)
    assert r["emergency_overdue"] is False
    assert r["emergency_post_review_overdue"] == []
    # 旧无 due 单不可登记复盘（invalid_state）
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, legacy["cr_id"], now=later)
    assert _code(ei) == "invalid_state"


# ================================================================ B. emergency 24h 复盘

def test_emergency_due_not_set_while_pending_or_partial(tmp_path: Path) -> None:
    cr = _submit(tmp_path)
    assessed = _assess(tmp_path, cr.cr_id, "emergency", now=NOW)
    assert assessed.post_review_due_at == ""
    lead_done = _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead", now=NOW + timedelta(minutes=5))
    assert lead_done.status == "pending_approval"
    assert lead_done.post_review_due_at == ""


def test_emergency_final_approval_sets_due_plus_24h_and_rejected_does_not(tmp_path: Path) -> None:
    cr = _submit(tmp_path)
    _assess(tmp_path, cr.cr_id, "emergency", now=NOW)
    _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead", now=NOW + timedelta(minutes=1))
    t_final = NOW + timedelta(hours=2)
    approved = _decide(tmp_path, cr.cr_id, BIZ, now=t_final)
    assert approved.status == "approved"
    assert approved.post_review_due_at == (t_final + timedelta(hours=24)).isoformat()
    assert approved.updated_at == t_final.isoformat()
    assert approved.post_review == {}

    # rejected 不设 due
    cr2 = _submit(tmp_path)
    _assess(tmp_path, cr2.cr_id, "emergency", now=NOW)
    _decide(tmp_path, cr2.cr_id, LEAD, role="fde_lead", now=NOW + timedelta(minutes=1))
    rej = _decide(tmp_path, cr2.cr_id, BIZ, decision="rejected", now=t_final)
    assert rej.status == "rejected" and rej.post_review_due_at == ""

    # Lead 拒绝不设 due
    cr3 = _submit(tmp_path)
    _assess(tmp_path, cr3.cr_id, "emergency", now=NOW)
    rej3 = _decide(tmp_path, cr3.cr_id, LEAD, role="fde_lead", decision="rejected", now=NOW)
    assert rej3.status == "rejected" and rej3.post_review_due_at == ""


def test_normal_high_do_not_set_due(tmp_path: Path) -> None:
    cr = _submit(tmp_path)
    _assess(tmp_path, cr.cr_id, "normal", now=NOW)
    done = _decide(tmp_path, cr.cr_id, BIZ, now=NOW)
    assert done.status == "approved" and done.post_review_due_at == ""
    cr2 = _submit(tmp_path)
    _assess(tmp_path, cr2.cr_id, "high", now=NOW)
    _decide(tmp_path, cr2.cr_id, BIZ, approval_role="business", now=NOW)
    done2 = _decide(tmp_path, cr2.cr_id, RISK, approval_role="risk", now=NOW)
    assert done2.status == "approved" and done2.post_review_due_at == ""


def test_emergency_state_pending_then_overdue_boundaries(tmp_path: Path) -> None:
    t_final = NOW + timedelta(hours=2)
    cr = _approved_emergency(tmp_path, approve_at=t_final)
    due = t_final + timedelta(hours=24)
    assert cr.post_review_due_at == due.isoformat()
    cr_id = cr.cr_id

    # due 前 1 秒：pending，不 overdue
    before_state = crm.emergency_post_review_state(tmp_path, EID, now=due - timedelta(seconds=1))
    assert before_state == {"pending": [cr_id], "overdue": [], "completed": []}
    r_before = client_readiness(tmp_path, EID, now=due - timedelta(seconds=1))
    assert r_before["emergency_post_review_pending"] == [cr_id]
    assert r_before["emergency_post_review_overdue"] == []
    assert r_before["emergency_overdue"] is False

    # now == due：overdue
    at_due = crm.emergency_post_review_state(tmp_path, EID, now=due)
    assert at_due == {"pending": [], "overdue": [cr_id], "completed": []}
    after_due = crm.emergency_post_review_state(tmp_path, EID, now=due + timedelta(days=1))
    assert after_due["overdue"] == [cr_id]
    # 多单排序稳定
    cr2 = _approved_emergency(tmp_path, approve_at=t_final)
    assert crm.emergency_post_review_state(tmp_path, EID, now=due)["overdue"] == sorted([cr_id, cr2.cr_id])


def test_emergency_overdue_readiness_keeps_client_approved_but_not_ready(ready_data_dir: Path) -> None:
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(ready_data_dir, approve_at=t_final)
    due = t_final + timedelta(hours=24)
    sha = _publish_and_approve_all(ready_data_dir, sha=snapshots.publish_release(
        ready_data_dir, EID, published_by="fde@corp.com", now=NOW).sha256)

    # 逾期前：ready True
    r_ok = client_readiness(ready_data_dir, EID, now=due - timedelta(seconds=1))
    assert r_ok["ready"] is True and r_ok["client_approved"] is True
    assert r_ok["emergency_post_review_pending"] == [cr.cr_id]
    assert r_ok["emergency_overdue"] is False

    # 逾期：client_approved 保持 True；emergency_overdue True；ready False
    r = client_readiness(ready_data_dir, EID, now=due)
    assert r["client_approved"] is True
    assert r["emergency_overdue"] is True
    assert r["emergency_post_review_overdue"] == [cr.cr_id]
    assert r["emergency_post_review_pending"] == []
    assert r["ready"] is False
    assert r["snapshot_sha256"] == sha
    # 不撤销已批准 CR / 不改审批历史
    stored = crm.load_change_request(ready_data_dir, EID, cr.cr_id)
    assert stored.status == "approved"
    assert stored.approvals == cr.approvals


def test_emergency_overdue_blocks_publish_release_without_writing(tmp_path: Path) -> None:
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(tmp_path, approve_at=t_final)
    due = t_final + timedelta(hours=24)
    sha1 = snapshots.publish_release(tmp_path, EID, published_by="fde@corp.com", now=NOW).sha256

    # 改动 live 数据让下一版候选 sha 不同，模拟“下一次发布”
    fde_store.save_ard(tmp_path, fde_models.ARD(
        engagement_id=EID, version=2, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 1s", "压测"),),
        status="locked",
    ))
    before = _tree_bytes(tmp_path)
    with pytest.raises(SnapshotError) as ei:
        snapshots.publish_release(tmp_path, EID, published_by="fde@corp.com",
                                  now=due + timedelta(seconds=1))
    assert ei.value.code == "emergency_post_review_overdue"
    assert cr.cr_id in str(ei.value)
    # 不写快照 / 不更新指针 / 全树字节不变
    assert _tree_bytes(tmp_path) == before
    assert snapshots.current_snapshot_sha(tmp_path, EID) == sha1
    snaps = list(snapshots.snapshots_dir(tmp_path, EID).glob("*.json"))
    assert len(snaps) == 1 and snaps[0].name == f"{sha1}.json"

    # pending（未到 24h）不阻止发布
    sha2 = snapshots.publish_release(tmp_path, EID, published_by="fde@corp.com",
                                     now=due - timedelta(seconds=1)).sha256
    assert sha2 != sha1
    assert snapshots.current_snapshot_sha(tmp_path, EID) == sha2


def test_publish_not_blocked_when_completed_after_overdue(tmp_path: Path) -> None:
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(tmp_path, approve_at=t_final)
    due = t_final + timedelta(hours=24)
    snapshots.publish_release(tmp_path, EID, now=NOW)
    fde_store.save_ard(tmp_path, fde_models.ARD(
        engagement_id=EID, version=2, problem="慢", scope="首页", non_goals=(),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 1s", "压测"),), status="locked"))
    with pytest.raises(SnapshotError) as ei:
        snapshots.publish_release(tmp_path, EID, now=due + timedelta(hours=5))
    assert ei.value.code == "emergency_post_review_overdue"

    record_at = due + timedelta(hours=6)
    done = _record(tmp_path, cr.cr_id, now=record_at)
    assert done.post_review["reviewed_at"] == record_at.isoformat()
    assert crm.emergency_post_review_state(tmp_path, EID, now=due + timedelta(days=9)) == {
        "pending": [], "overdue": [], "completed": [cr.cr_id]}
    new_snap = snapshots.publish_release(tmp_path, EID, now=record_at + timedelta(minutes=1))
    assert new_snap.sha256


def test_record_post_review_full_flow_recovers_ready_and_publish(ready_data_dir: Path) -> None:
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(ready_data_dir, approve_at=t_final)
    due = t_final + timedelta(hours=24)
    sha = _publish_and_approve_all(ready_data_dir)
    assert client_readiness(ready_data_dir, EID, now=due)["ready"] is False

    # 逾期后登记复盘
    record_at = due + timedelta(hours=2)
    done = _record(ready_data_dir, cr.cr_id, actor_role="fde_lead", actor_email=" Lead@Vendor.com ",
                   summary="  复盘结论：影响范围可控  ",
                   evidence_refs=["incident-42", " ", "incident-42", "postmortem-7"],
                   now=record_at)
    assert done.status == "approved"
    assert done.post_review_due_at == cr.post_review_due_at        # 不改期限
    assert done.approvals == cr.approvals                          # 不改批准历史
    assert done.post_review == {
        "summary": "复盘结论：影响范围可控",
        "evidence_refs": ["incident-42", "postmortem-7"],          # 去空、去重保序
        "reviewed_by": "lead@vendor.com",
        "reviewed_at": record_at.isoformat(),
    }
    stored = crm.load_change_request(ready_data_dir, EID, cr.cr_id)
    assert stored == done
    audit = auth.read_audit(ready_data_dir)[-1]
    assert audit["action"] == "emergency_post_review_recorded" and audit["result"] == "ok"
    assert audit["detail"]["evidence_ref_count"] == 2
    assert audit["detail"]["post_review_due_at"] == cr.post_review_due_at
    assert audit["detail"]["overdue"] is True
    # detail 不写原始证据内容/摘要
    detail_text = json.dumps(audit["detail"], ensure_ascii=False)
    assert "incident-42" not in detail_text and "复盘结论" not in detail_text

    assert crm.emergency_post_review_state(ready_data_dir, EID, now=record_at + timedelta(days=3)) == {
        "pending": [], "overdue": [], "completed": [cr.cr_id]}
    r = client_readiness(ready_data_dir, EID, now=record_at + timedelta(days=3))
    assert r["client_approved"] is True and r["emergency_overdue"] is False and r["ready"] is True
    assert r["emergency_post_review_overdue"] == [] and r["emergency_post_review_pending"] == []
    # 发布恢复
    fde_store.save_ard(ready_data_dir, fde_models.ARD(
        engagement_id=EID, version=2, problem="慢", scope="首页", non_goals=(),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 1s", "压测"),), status="locked"))
    new_snap = snapshots.publish_release(ready_data_dir, EID, published_by="fde@corp.com",
                                         now=record_at + timedelta(minutes=1))
    assert new_snap.sha256 != sha


def test_record_post_review_rejects_duplicate_and_invalid_state(tmp_path: Path) -> None:
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(tmp_path, approve_at=t_final)
    record_at = t_final + timedelta(hours=25)
    first = _record(tmp_path, cr.cr_id, now=record_at)
    before = _cr_file(tmp_path, cr.cr_id).read_bytes()
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, cr.cr_id, summary="第二次覆盖", now=record_at + timedelta(minutes=1))
    assert _code(ei) == "invalid_state"
    assert _cr_file(tmp_path, cr.cr_id).read_bytes() == before
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).post_review == first.post_review

    # 非 emergency（normal 已批）→ invalid_state
    n = _submit(tmp_path)
    _assess(tmp_path, n.cr_id, "normal", now=NOW)
    _decide(tmp_path, n.cr_id, BIZ, now=NOW)
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, n.cr_id, now=record_at)
    assert _code(ei) == "invalid_state"

    # emergency 未批准（pending / rejected）→ invalid_state
    p = _submit(tmp_path)
    _assess(tmp_path, p.cr_id, "emergency", now=NOW)
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, p.cr_id, now=record_at)
    assert _code(ei) == "invalid_state"
    r = _submit(tmp_path)
    _assess(tmp_path, r.cr_id, "emergency", now=NOW)
    _decide(tmp_path, r.cr_id, LEAD, role="fde_lead", decision="rejected", now=NOW)
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, r.cr_id, now=record_at)
    assert _code(ei) == "invalid_state"

    # 不存在 / 非法 engagement / CR → 沿用内核错误
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, "cr_missing", now=record_at)
    assert _code(ei) == "not_found"
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, cr.cr_id, engagement_id="../x", now=record_at)
    assert _code(ei) in ("invalid", "not_found")


def test_record_post_review_validation_and_roles(tmp_path: Path) -> None:
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(tmp_path, approve_at=t_final)
    before = _cr_file(tmp_path, cr.cr_id).read_bytes()

    # 角色只许 fde / fde_lead
    for role in ("client_approver", "client_reviewer", "", "admin"):
        with pytest.raises(ChangeRequestError) as ei:
            _record(tmp_path, cr.cr_id, actor_role=role)
        assert _code(ei) == "forbidden"
    # 非法邮箱
    with pytest.raises(ChangeRequestError) as ei:
        _record(tmp_path, cr.cr_id, actor_email="not-an-email")
    assert _code(ei) == "invalid"
    # summary 空 / 空白
    for bad in ("", "   ", None):
        with pytest.raises(ChangeRequestError) as ei:
            _record(tmp_path, cr.cr_id, summary=bad)
        assert _code(ei) == "invalid"
    # refs 非法：空列表 / 全空串 / 非字符串元素 / 非法类型
    for bad in ([], ["", "   "], [1], ["ok", {"a": 1}], None, 123, {"a": "b"}):
        with pytest.raises(ChangeRequestError) as ei:
            _record(tmp_path, cr.cr_id, evidence_refs=bad)
        assert _code(ei) == "invalid"
    # 以上均不落盘
    assert _cr_file(tmp_path, cr.cr_id).read_bytes() == before
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).post_review == {}

    # 单个 str 作为一条引用（不拆字符）
    done = _record(tmp_path, cr.cr_id, evidence_refs="incident-99", now=t_final + timedelta(hours=2))
    assert done.post_review["evidence_refs"] == ["incident-99"]
    assert done.post_review["reviewed_by"] == FDE
    assert done.post_review["reviewed_at"] == (t_final + timedelta(hours=2)).isoformat()


def test_record_post_review_error_is_portal_error(tmp_path: Path) -> None:
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(tmp_path, approve_at=t_final)
    with pytest.raises(PortalError):
        _record(tmp_path, cr.cr_id, actor_role="client_approver")


# ================================================================ C. fde_api._next_action

def test_next_action_overdue_then_recovered(ready_data_dir: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """冻结 now：用真实 client_readiness 内核，只替换 fde_api 模块里的时钟入参。"""
    t_final = NOW + timedelta(hours=1)
    cr = _approved_emergency(ready_data_dir, approve_at=t_final)
    due = t_final + timedelta(hours=24)
    sha = _publish_and_approve_all(ready_data_dir)
    assert sha

    # 逾期前 1 秒：ready → 进入运营复查
    before_due = due - timedelta(seconds=1)
    monkeypatch.setattr(fde_api, "client_readiness",
                        lambda data_dir, engagement_id: client_readiness(
                            data_dir, engagement_id, now=before_due))
    item_ok = fde_api.list_engagements(ready_data_dir)[0]
    assert item_ok["readiness"]["ready"] is True
    assert item_ok["next_action"] == "进入运营复查"

    # now == due：emergency_overdue True、client_approved True、ready False → 补紧急变更复盘（逾期）
    monkeypatch.setattr(fde_api, "client_readiness",
                        lambda data_dir, engagement_id: client_readiness(
                            data_dir, engagement_id, now=due))
    item = fde_api.list_engagements(ready_data_dir)[0]
    assert item["readiness"]["emergency_overdue"] is True
    assert item["readiness"]["client_approved"] is True
    assert item["readiness"]["ready"] is False
    assert item["next_action"] == "补紧急变更复盘（逾期）"
    assert item["next_action"] != "进入运营复查"

    detail = fde_api.engagement_detail(ready_data_dir, EID)
    assert detail["readiness"]["emergency_overdue"] is True

    # 补齐复盘后回“进入运营复查”
    record_at = due + timedelta(hours=2)
    _record(ready_data_dir, cr.cr_id, now=record_at)
    monkeypatch.setattr(fde_api, "client_readiness",
                        lambda data_dir, engagement_id: client_readiness(
                            data_dir, engagement_id, now=record_at + timedelta(minutes=1)))
    item2 = fde_api.list_engagements(ready_data_dir)[0]
    assert item2["readiness"]["emergency_overdue"] is False
    assert item2["readiness"]["ready"] is True
    assert item2["next_action"] == "进入运营复查"
    assert item2["packet_status"] == "signed"


def test_next_action_preconditions_unchanged_when_not_ready(ready_data_dir: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    t_final = NOW + timedelta(hours=1)
    _approved_emergency(ready_data_dir, approve_at=t_final)
    due = t_final + timedelta(hours=24)
    monkeypatch.setattr(fde_api, "client_readiness",
                        lambda data_dir, engagement_id: client_readiness(
                            data_dir, engagement_id, now=due))
    # 未发布：仍“发布客户版本”，不提前显示逾期
    item = fde_api.list_engagements(ready_data_dir)[0]
    assert item["next_action"] == "发布客户版本"
