"""Client Portal 结构化 Change Request 测试（TASK-065 判据 1/3）。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth  # noqa: E402
from v2.portal import change_requests as crm  # noqa: E402
from v2.portal.change_requests import ChangeRequestError  # noqa: E402
from v2.portal.models import PortalError  # noqa: E402

NOW = datetime(2026, 12, 15, 1, 0, 0, tzinfo=timezone.utc)
EID = "e1"
CLIENT = "Rev@Client.com "          # 故意带大小写和空格，校验 trim/lower
CLIENT_NORM = "rev@client.com"
APPROVER = "client_approver"
BIZ = "biz@client.com"
RISK = "risk@client.com"
FDE = "fde@vendor.com"
LEAD = "lead@vendor.com"
CATALOG_VERSION = "2026.1"
CATALOG_REF = "std-export"


# ---------------------------------------------------------------- 夹具（TASK-085：创建型入口需 Engagement 已存在）

@pytest.fixture(autouse=True)
def _seed_engagement(tmp_path: Path) -> None:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id=EID, customer="客户A", title="试点", stage="prove"))


@pytest.fixture(autouse=True)
def _seed_standard_catalog(tmp_path: Path) -> None:
    """TASK-087：standard 预授权需要合法目录 + catalog_ref/version。"""
    path = tmp_path / "fde" / "portal" / "standard-catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": CATALOG_VERSION,
        "entries": [{"id": CATALOG_REF, "title": "标准导出变更", "enabled": True}],
    }, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- 工具

def _submit(tmp_path: Path, **kw) -> crm.ChangeRequest:
    args = dict(engagement_id=EID, actor_email=CLIENT, actor_role="client_reviewer",
                title="增加 CSV 导出", description="报表页需要导出 CSV", now=NOW)
    args.update(kw)
    return crm.submit_change_request(tmp_path, **args)


def _assess(tmp_path: Path, cr_id: str, tier: str, **kw) -> crm.ChangeRequest:
    args = dict(engagement_id=EID, cr_id=cr_id, actor_email=FDE, actor_role="fde",
                risk_tier=tier, impact_analysis="影响 AC-1，+2 人日", now=NOW + timedelta(minutes=1))
    args.update(kw)
    return crm.assess_change_request(tmp_path, **args)


def _decide(tmp_path: Path, cr_id: str, email: str, role: str = APPROVER, **kw) -> crm.ChangeRequest:
    args = dict(engagement_id=EID, cr_id=cr_id, actor_email=email, actor_role=role,
                now=NOW + timedelta(minutes=2))
    args.update(kw)
    return crm.decide_change_request(tmp_path, **args)


def _pending(tmp_path: Path, tier: str) -> crm.ChangeRequest:
    cr = _submit(tmp_path)
    return _assess(tmp_path, cr.cr_id, tier)


def _actions(tmp_path: Path) -> list[str]:
    return [r["action"] for r in auth.read_audit(tmp_path)]


def _code(exc_info) -> str:
    return exc_info.value.code


# ---------------------------------------------------------------- 提交

def test_submit_creates_requested_and_persists(tmp_path):
    cr = _submit(tmp_path, affected_ac_ids=["AC-2", "AC-1", "AC-2", " AC-1 ", ""],
                 rationale="合规要求", expected_date="2027-01-10")
    assert cr.status == "requested"
    assert cr.risk_tier == ""
    assert cr.submitted_by_email == CLIENT_NORM
    assert cr.affected_ac_ids == ("AC-2", "AC-1")       # 去重保序
    assert cr.cr_id.startswith("cr_") and len(cr.cr_id) >= 3 + 16
    assert cr.created_at == cr.updated_at == NOW.isoformat()

    path = tmp_path / "fde" / "engagements" / EID / "portal" / "change-requests" / f"{cr.cr_id}.json"
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "requested" and data["affected_ac_ids"] == ["AC-2", "AC-1"]
    assert crm.load_change_request(tmp_path, EID, cr.cr_id) == cr

    audit = auth.read_audit(tmp_path)
    assert audit[-1]["action"] == "change_request_submitted"
    assert audit[-1]["actor_role"] == "client_reviewer"
    assert audit[-1]["object_id"] == cr.cr_id


def test_submit_by_client_approver_allowed(tmp_path):
    cr = _submit(tmp_path, actor_role=APPROVER)
    assert cr.status == "requested"


@pytest.mark.parametrize("role", ["fde", "fde_lead", "", "admin"])
def test_submit_forbidden_for_non_client(tmp_path, role):
    with pytest.raises(ChangeRequestError) as ei:
        _submit(tmp_path, actor_role=role)
    assert _code(ei) == "forbidden"


@pytest.mark.parametrize("field,value", [("title", "  "), ("description", ""), ("actor_email", "  ")])
def test_submit_requires_fields(tmp_path, field, value):
    with pytest.raises(ChangeRequestError) as ei:
        _submit(tmp_path, **{field: value})
    assert _code(ei) == "invalid"


def test_error_is_portal_error(tmp_path):
    with pytest.raises(PortalError):
        _submit(tmp_path, title="")


def test_cr_ids_unique(tmp_path):
    ids = {_submit(tmp_path).cr_id for _ in range(20)}
    assert len(ids) == 20


# ---------------------------------------------------------------- 评估

def test_assess_standard_preapproves(tmp_path):
    cr = _submit(tmp_path)
    cr = _assess(tmp_path, cr.cr_id, "standard",
                 catalog_ref=CATALOG_REF, catalog_version=CATALOG_VERSION)
    assert cr.status == "approved"
    assert cr.risk_tier == "standard"
    assert cr.catalog_ref == CATALOG_REF and cr.catalog_version == CATALOG_VERSION
    assert cr.approvals[0]["catalog_ref"] == CATALOG_REF
    assert cr.approvals[0]["catalog_version"] == CATALOG_VERSION
    assert cr.assessed_by == FDE
    assert cr.impact_analysis == "影响 AC-1，+2 人日"
    assert len(cr.approvals) == 1
    assert cr.approvals[0]["step"] == "preauthorized" and cr.approvals[0]["role"] == "fde"
    assert cr.approvals[0]["decision"] == "approved"
    assert _actions(tmp_path)[-1] == "change_request_preapproved"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "approved"


@pytest.mark.parametrize("tier", ["normal", "high", "emergency"])
def test_assess_non_standard_goes_pending(tmp_path, tier):
    cr = _pending(tmp_path, tier)
    assert cr.status == "pending_approval"
    assert cr.risk_tier == tier
    assert cr.approvals == ()
    assert cr.updated_at == (NOW + timedelta(minutes=1)).isoformat()
    audit = auth.read_audit(tmp_path)[-1]
    assert audit["action"] == "change_request_assessed" and audit["actor_role"] == "fde"


@pytest.mark.parametrize("role", ["fde_lead", APPROVER, "client_reviewer"])
def test_assess_only_fde(tmp_path, role):
    cr = _submit(tmp_path)
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "normal", actor_role=role)
    assert _code(ei) == "forbidden"


def test_assess_validation(tmp_path):
    cr = _submit(tmp_path)
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "low")
    assert _code(ei) == "risk_tier_invalid"
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "")
    assert _code(ei) == "risk_tier_invalid"
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "normal", impact_analysis="  ")
    assert _code(ei) == "invalid"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "requested"


def test_assess_only_from_requested(tmp_path):
    cr = _pending(tmp_path, "normal")
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, cr.cr_id, "high")
    assert _code(ei) == "invalid_state"


def test_assess_not_found(tmp_path):
    with pytest.raises(ChangeRequestError) as ei:
        _assess(tmp_path, "cr_missing", "normal")
    assert _code(ei) == "not_found"


# ---------------------------------------------------------------- normal

def test_normal_single_approver_approves(tmp_path):
    cr = _pending(tmp_path, "normal")
    cr = _decide(tmp_path, cr.cr_id, BIZ, comment="同意")
    assert cr.status == "approved"
    a = cr.approvals[-1]
    assert a["step"] == "approver" and a["email"] == BIZ and a["role"] == APPROVER
    assert a["decision"] == "approved" and a["comment"] == "同意"
    assert a["at"] == (NOW + timedelta(minutes=2)).isoformat()
    audit = auth.read_audit(tmp_path)[-1]
    assert audit["action"] == "change_request_decision" and audit["result"] == "approved"


def test_normal_reject_terminal(tmp_path):
    cr = _pending(tmp_path, "normal")
    cr = _decide(tmp_path, cr.cr_id, BIZ, decision="rejected", comment="超预算")
    assert cr.status == "rejected"
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, RISK)
    assert _code(ei) == "already_decided"


def test_normal_requires_client_approver(tmp_path):
    cr = _pending(tmp_path, "normal")
    for role in ("client_reviewer", "fde", "fde_lead"):
        with pytest.raises(ChangeRequestError) as ei:
            _decide(tmp_path, cr.cr_id, BIZ, role=role)
        assert _code(ei) == "forbidden"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).approvals == ()


def test_decision_invalid(tmp_path):
    cr = _pending(tmp_path, "normal")
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, BIZ, decision="maybe")
    assert _code(ei) == "decision_invalid"


def test_decide_requires_pending(tmp_path):
    cr = _submit(tmp_path)
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, BIZ)
    assert _code(ei) == "invalid_state"


def test_decide_after_standard_preapproval_already_decided(tmp_path):
    cr = _submit(tmp_path)
    _assess(tmp_path, cr.cr_id, "standard",
            catalog_ref=CATALOG_REF, catalog_version=CATALOG_VERSION)
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, BIZ)
    assert _code(ei) == "already_decided"


# ---------------------------------------------------------------- 自批

@pytest.mark.parametrize("tier", ["normal", "high", "emergency"])
def test_self_approval_forbidden(tmp_path, tier):
    cr = _submit(tmp_path, actor_role=APPROVER)      # 提交人本身就是 approver
    _assess(tmp_path, cr.cr_id, tier)
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, CLIENT_NORM.upper(), approval_role="business")
    assert _code(ei) == "self_approval_forbidden"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "pending_approval"


# ---------------------------------------------------------------- high

def test_high_serial_business_then_risk(tmp_path):
    cr = _pending(tmp_path, "high")
    cr = _decide(tmp_path, cr.cr_id, BIZ, approval_role="business")
    assert cr.status == "pending_approval"
    cr = _decide(tmp_path, cr.cr_id, RISK, approval_role="risk")
    assert cr.status == "approved"
    assert [a["step"] for a in cr.approvals] == ["business", "risk"]
    assert [a["email"] for a in cr.approvals] == [BIZ, RISK]
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, "third@client.com", approval_role="risk")
    assert _code(ei) == "already_decided"


def test_high_risk_first_is_wrong_step(tmp_path):
    cr = _pending(tmp_path, "high")
    for role in ("risk", ""):
        with pytest.raises(ChangeRequestError) as ei:
            _decide(tmp_path, cr.cr_id, RISK, approval_role=role)
        assert _code(ei) == "wrong_step"


def test_high_repeat_business_is_wrong_step(tmp_path):
    cr = _pending(tmp_path, "high")
    _decide(tmp_path, cr.cr_id, BIZ, approval_role="business")
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, "other@client.com", approval_role="business")
    assert _code(ei) == "wrong_step"


def test_high_same_email_rejected(tmp_path):
    cr = _pending(tmp_path, "high")
    _decide(tmp_path, cr.cr_id, BIZ, approval_role="business")
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, BIZ.upper(), approval_role="risk")
    assert _code(ei) == "same_email"
    assert crm.load_change_request(tmp_path, EID, cr.cr_id).status == "pending_approval"


def test_high_requires_client_approver(tmp_path):
    cr = _pending(tmp_path, "high")
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead", approval_role="business")
    assert _code(ei) == "forbidden"


@pytest.mark.parametrize("reject_at", ["business", "risk"])
def test_high_reject_any_step_terminates(tmp_path, reject_at):
    cr = _pending(tmp_path, "high")
    if reject_at == "business":
        cr = _decide(tmp_path, cr.cr_id, BIZ, approval_role="business", decision="rejected")
    else:
        _decide(tmp_path, cr.cr_id, BIZ, approval_role="business")
        cr = _decide(tmp_path, cr.cr_id, RISK, approval_role="risk", decision="rejected")
    assert cr.status == "rejected"
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, "x@client.com", approval_role="risk")
    assert _code(ei) == "already_decided"


# ---------------------------------------------------------------- emergency

def test_emergency_lead_then_client(tmp_path):
    cr = _pending(tmp_path, "emergency")
    cr = _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead")
    assert cr.status == "pending_approval"
    cr = _decide(tmp_path, cr.cr_id, BIZ)
    assert cr.status == "approved"
    assert [a["step"] for a in cr.approvals] == ["fde_lead", "client"]
    assert [a["role"] for a in cr.approvals] == ["fde_lead", APPROVER]
    roles = [r["actor_role"] for r in auth.read_audit(tmp_path) if r["action"] == "change_request_decision"]
    assert roles == ["fde_lead", APPROVER]


def test_emergency_client_first_is_wrong_step(tmp_path):
    cr = _pending(tmp_path, "emergency")
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, BIZ)
    assert _code(ei) == "wrong_step"


def test_emergency_lead_twice_is_wrong_step(tmp_path):
    cr = _pending(tmp_path, "emergency")
    _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead")
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, "lead2@vendor.com", role="fde_lead")
    assert _code(ei) == "wrong_step"


def test_emergency_same_email_rejected(tmp_path):
    cr = _pending(tmp_path, "emergency")
    _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead")
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, LEAD)
    assert _code(ei) == "same_email"


def test_emergency_other_roles_forbidden(tmp_path):
    cr = _pending(tmp_path, "emergency")
    for role in ("fde", "client_reviewer"):
        with pytest.raises(ChangeRequestError) as ei:
            _decide(tmp_path, cr.cr_id, BIZ, role=role)
        assert _code(ei) == "forbidden"


@pytest.mark.parametrize("reject_at", ["lead", "client"])
def test_emergency_reject_terminates(tmp_path, reject_at):
    cr = _pending(tmp_path, "emergency")
    if reject_at == "lead":
        cr = _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead", decision="rejected")
    else:
        _decide(tmp_path, cr.cr_id, LEAD, role="fde_lead")
        cr = _decide(tmp_path, cr.cr_id, BIZ, decision="rejected")
    assert cr.status == "rejected"
    with pytest.raises(ChangeRequestError) as ei:
        _decide(tmp_path, cr.cr_id, RISK)
    assert _code(ei) == "already_decided"


# ---------------------------------------------------------------- load / list

def test_load_not_found_and_bad_id(tmp_path):
    for bad in ("cr_nope", "../etc", ""):
        with pytest.raises(ChangeRequestError) as ei:
            crm.load_change_request(tmp_path, EID, bad)
        assert _code(ei) == "not_found"


def test_list_sorted_and_filtered(tmp_path):
    later = _submit(tmp_path, now=NOW + timedelta(hours=2))
    first = _submit(tmp_path, now=NOW)
    mid = _submit(tmp_path, now=NOW + timedelta(hours=1))
    _assess(tmp_path, mid.cr_id, "normal")
    # 写一个坏文件：应被跳过
    (crm.change_requests_dir(tmp_path, EID) / "cr_broken.json").write_text("{bad", encoding="utf-8")

    rows = crm.list_change_requests(tmp_path, EID)
    assert [r.cr_id for r in rows] == [first.cr_id, mid.cr_id, later.cr_id]
    assert [r.cr_id for r in crm.list_change_requests(tmp_path, EID, status="requested")] == \
        [first.cr_id, later.cr_id]
    assert [r.cr_id for r in crm.list_change_requests(tmp_path, EID, status="pending_approval")] == [mid.cr_id]
    assert crm.list_change_requests(tmp_path, "e-empty") == []
    with pytest.raises(ChangeRequestError):
        crm.list_change_requests(tmp_path, EID, status="weird")


def test_list_same_created_at_sorted_by_id(tmp_path):
    ids = [_submit(tmp_path).cr_id for _ in range(5)]
    assert [r.cr_id for r in crm.list_change_requests(tmp_path, EID)] == sorted(ids)


def test_files_have_no_token_fields(tmp_path):
    cr = _pending(tmp_path, "high")
    _decide(tmp_path, cr.cr_id, BIZ, approval_role="business")
    folder = crm.change_requests_dir(tmp_path, EID)
    for path in folder.glob("*.json"):
        text = path.read_text(encoding="utf-8").lower()
        assert "token" not in text and "otp" not in text
    assert not list(folder.glob("*.tmp"))       # 原子写无残留
