"""TASK-082：FDE Portal 最小操作面（admin 内核封装 + 本地 CLI）测试。

覆盖：
    a. 发布预览 / 存量首次发布 / 证据可见性（只改候选不自动发布）
    b. 邀请签发（role/approval_role 校验、raw token 不落盘、列表无 hash、撤销后兑换失败）
    c. CR CLI（提交→列表→FDE 评估→紧急 FDE Lead 首签；actor_role 固定；错误参数不动状态）
    d. status 只读投影
    e. CLI --help 与经 CLI 真入口的 JSON 主流程 / 错误退出

注意：raw token 绝不写进断言失败输出（只断言布尔 / 路径列表）；不打印 invite_url。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import fde_portal_admin as cli  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import admin, auth  # noqa: E402
from v2.portal import change_requests as crm  # noqa: E402
from v2.portal import snapshots  # noqa: E402
from v2.portal.models import InviteError, PortalError  # noqa: E402
from v2.portal.snapshots import SnapshotError  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)
EID = "e1"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
TOP_KEYS = {"engagement", "ard", "acceptance", "evidence", "packet"}
INVITE_FORBIDDEN_KEYS = {"token", "token_hash", "invite_url"}


# ---------------------------------------------------------------- 夹具 / 工具

def _seed(data_dir: Path, eid: str = EID) -> None:
    """存量项目样例：locked ARD(assumptions + acceptance) + internal/client evidence + ready packet(signoffs)。"""
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer="客户A", title="试点", stage="prove"))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=2, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测", owner="owner-secret"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        assumptions=({"text": "ASSUMPTION-SECRET"},),
        status="locked",
    ))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id="ev-cli", engagement_id=eid, ac_ids=("AC-1",), kind="report",
        ref="reports/ev-cli.md", sha256="a" * 64, visibility="client"))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id="ev-int", engagement_id=eid, ac_ids=("AC-1", "AC-2"), kind="eval",
        ref="eval/ev-int.json", sha256="b" * 64, invalidated_by="", visibility="internal"))
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(
        engagement_id=eid, status="ready", evidence_ids=("ev-cli", "ev-int"),
        signoffs=({"by": "pm@corp.com", "note": "SIGNOFF-SECRET"},)))


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _files_containing(root: Path, needle: str) -> list[str]:
    """返回含 needle 的文件路径（只返回路径，不回显内容）。"""
    raw = needle.encode("utf-8")
    return [str(p) for p in root.rglob("*") if p.is_file() and raw in p.read_bytes()]


def _audit(data_dir: Path) -> list[dict]:
    return auth.read_audit(data_dir)


def _pointer_exists(data_dir: Path, eid: str = EID) -> bool:
    return snapshots.release_pointer_path(data_dir, eid).exists()


def _snapshot_names(data_dir: Path, eid: str = EID) -> list[str]:
    folder = snapshots.snapshots_dir(data_dir, eid)
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


def _run_cli(capsys: pytest.CaptureFixture, argv: list[str]) -> tuple[int, str, str]:
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


def _json(capsys: pytest.CaptureFixture, argv: list[str]) -> tuple[int, dict, str]:
    code, out, err = _run_cli(capsys, argv)
    return code, json.loads(out) if out.strip() else {}, err


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    return root


# ---------------------------------------------------------------- a. 发布预览 / 存量首次发布

def test_release_preview_unpublished_stock_and_read_only(data_dir: Path) -> None:
    _seed(data_dir)
    before = _tree_bytes(data_dir)

    pv = admin.release_preview(data_dir, EID)

    assert pv["published"] is None
    assert pv["changed"] is True
    assert _SHA_RE.match(pv["candidate_sha256"])
    cand = pv["candidate"]
    assert set(cand) == TOP_KEYS
    assert cand["ard"]["status"] == "locked" and cand["ard"]["version"] == 2
    assert [e["evidence_id"] for e in cand["evidence"]] == ["ev-cli"]   # internal 不进候选
    assert cand["packet"]["evidence_ids"] == ["ev-cli"]                 # 只留客户可见证据
    dumped = json.dumps(cand, ensure_ascii=False)
    assert "assumptions" not in cand["ard"] and "ASSUMPTION-SECRET" not in dumped
    assert "signoffs" not in cand["packet"] and "SIGNOFF-SECRET" not in dumped
    assert "owner-secret" not in dumped
    # canonical sha 与 snapshots 同口径
    assert pv["candidate_sha256"] == hashlib.sha256(
        snapshots.canonical_json(cand).encode("utf-8")).hexdigest()

    # 只读：不写指针/快照/outbox，整个数据目录字节不变
    assert _pointer_exists(data_dir) is False
    assert _snapshot_names(data_dir) == []
    assert _tree_bytes(data_dir) == before


def test_visibility_change_only_changes_candidate_then_explicit_publish(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    pv_before = admin.release_preview(data_dir, EID)
    audit_before = len(_audit(data_dir))
    old_bytes = (fde_store.engagement_dir(data_dir, EID) / "evidence" / "ev-int.json").read_bytes()

    updated = admin.set_evidence_visibility(
        data_dir, engagement_id=EID, evidence_id="ev-int", visibility="client",
        actor_email="x@vendor.com", now=NOW)

    # 返回 Evidence：仅 visibility 变，其余字段原样
    old_ev = fde_store.load_evidence(data_dir, EID, "ev-int")
    assert isinstance(updated, fde_models.Evidence)
    assert updated.visibility == "client"
    old_dict, new_dict = old_ev.as_dict(), updated.as_dict()
    assert old_dict.pop("visibility") == "client"
    new_dict.pop("visibility")
    assert old_dict == new_dict
    assert old_dict["ac_ids"] == ["AC-1", "AC-2"] and old_dict["sha256"] == "b" * 64
    assert isinstance(old_dict["created_at"], str) and old_dict["created_at"]
    assert old_dict["invalidated_by"] == ""
    # 审核记录 1 条
    rows = _audit(data_dir)
    assert len(rows) == audit_before + 1
    rec = rows[-1]
    assert rec["action"] == "evidence_visibility_changed"
    assert rec["actor_role"] == "fde" and rec["actor_email"] == "x@vendor.com"
    assert rec["object_type"] == "evidence" and rec["object_id"] == "ev-int"
    assert rec["engagement_id"] == EID and rec["result"] == "client"
    assert rec["detail"] == {"from": "internal", "to": "client", "ac_ids": ["AC-1", "AC-2"]}

    # 不自动发布：已发布指针/快照仍为空，但候选变化
    assert _pointer_exists(data_dir) is False and _snapshot_names(data_dir) == []
    pv_after = admin.release_preview(data_dir, EID)
    assert pv_after["candidate_sha256"] != pv_before["candidate_sha256"]
    assert [e["evidence_id"] for e in pv_after["candidate"]["evidence"]] == ["ev-cli", "ev-int"]
    assert pv_after["candidate"]["packet"]["evidence_ids"] == ["ev-cli", "ev-int"]

    # 同值重设幂等：不写、不增审计
    ev_bytes = (fde_store.engagement_dir(data_dir, EID) / "evidence" / "ev-int.json").read_bytes()
    n_audit = len(_audit(data_dir))
    again = admin.set_evidence_visibility(data_dir, engagement_id=EID, evidence_id="ev-int",
                                          visibility="client", now=NOW)
    assert again.visibility == "client"
    assert (fde_store.engagement_dir(data_dir, EID) / "evidence" / "ev-int.json").read_bytes() == ev_bytes
    assert len(_audit(data_dir)) == n_audit

    # CLI 显式 release publish 写指针
    code, out, err = _json(capsys, ["--json", "--data-dir", str(data_dir),
                                    "release", "publish", EID, "--published-by", "fde@local"])
    assert code == 0 and err == ""
    assert _SHA_RE.match(out["snapshot_sha256"])
    assert out["snapshot_sha256"] == pv_after["candidate_sha256"]
    assert _pointer_exists(data_dir) is True

    pv_pub = admin.release_preview(data_dir, EID)
    assert pv_pub["changed"] is False
    assert pv_pub["published"]["snapshot_sha256"] == pv_pub["candidate_sha256"]
    assert pv_pub["published"]["published_by"] == "fde@local"
    assert pv_pub["published"]["published_at"] and pv_pub["published"]["captured_at"]

    # 把已发布证据改回 internal：已发布快照/指针不变，再 publish 才生成新 sha
    pub_sha = pv_pub["candidate_sha256"]
    snap_file = snapshots.snapshots_dir(data_dir, EID) / f"{pub_sha}.json"
    snap_bytes = snap_file.read_bytes()
    ptr_bytes = snapshots.release_pointer_path(data_dir, EID).read_bytes()
    admin.set_evidence_visibility(data_dir, engagement_id=EID, evidence_id="ev-int",
                                  visibility="internal", now=NOW)
    assert snap_file.read_bytes() == snap_bytes
    assert snapshots.release_pointer_path(data_dir, EID).read_bytes() == ptr_bytes
    assert snapshots.current_snapshot_sha(data_dir, EID) == pub_sha
    pv_after_back = admin.release_preview(data_dir, EID)
    assert pv_after_back["published"]["snapshot_sha256"] == pub_sha
    assert pv_after_back["changed"] is True
    assert pv_after_back["candidate_sha256"] != pub_sha

    code, out2, _ = _json(capsys, ["--json", "--data-dir", str(data_dir), "release", "publish", EID])
    assert code == 0
    assert out2["snapshot_sha256"] != pub_sha
    assert snapshots.current_snapshot_sha(data_dir, EID) == out2["snapshot_sha256"]
    assert old_bytes != ev_bytes   # 确认磁盘确实变过


def test_set_visibility_rejects_invalid_and_missing(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    with pytest.raises(ValueError):
        admin.set_evidence_visibility(data_dir, engagement_id=EID, evidence_id="ev-int",
                                      visibility="public")
    with pytest.raises(ValueError):
        admin.set_evidence_visibility(data_dir, engagement_id=EID, evidence_id="ev-int",
                                      visibility="")
    with pytest.raises(ValueError):
        admin.set_evidence_visibility(data_dir, engagement_id="nope", evidence_id="ev-int",
                                      visibility="client")
    with pytest.raises(ValueError):
        admin.set_evidence_visibility(data_dir, engagement_id=EID, evidence_id="ev-missing",
                                      visibility="client")
    assert fde_store.load_evidence(data_dir, EID, "ev-int").visibility == "internal"
    assert _audit(data_dir) == []

    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "evidence", "set-visibility",
                                     EID, "ev-int", "--visibility", "public"])
    assert code != 0 and err.strip() != ""


# ---------------------------------------------------------------- b. 邀请

def test_issue_client_invite_rejects_reviewer_with_approval_role(data_dir: Path) -> None:
    _seed(data_dir)
    with pytest.raises(InviteError) as exc:
        admin.issue_client_invite(data_dir, engagement_id=EID, email="r@client.com", name="R",
                                  role="client_reviewer", approval_role="business", now=NOW)
    assert exc.value.code == "approval_role_invalid"
    assert list(auth.store.iter_invites(data_dir)) == []
    assert _audit(data_dir) == []

    # approver + business 成功
    issued = admin.issue_client_invite(data_dir, engagement_id=EID, email="b@client.com", name="B",
                                       role="client_approver", approval_role="business", now=NOW)
    assert issued.invite.role == "client_approver" and issued.invite.approval_role == "business"
    assert issued.invite.token_hash == auth.hash_token(issued.token)
    assert [r["action"] for r in _audit(data_dir)] == ["invite_issued"]

    # reviewer 无 approval_role 可以
    r2 = admin.issue_client_invite(data_dir, engagement_id=EID, email="r2@client.com", name="R2",
                                   role="client_reviewer", now=NOW)
    assert r2.invite.approval_role == ""


def test_cli_invite_issue_list_redeem_revoke(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    code, out, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "invite", "issue", EID,
                                    "--email", "a@client.com", "--name", "张三",
                                    "--role", "client_approver", "--approval-role", "risk"])
    assert code == 0 and err == ""
    invite_url = out["invite_url"]
    assert "/portal/?" in invite_url and "token=" in invite_url
    invite_id = out["invite_id"]
    assert out["role"] == "client_approver" and out["approval_role"] == "risk"
    assert "token" not in out and "token_hash" not in out

    # 从 URL 取出 raw token（只在内存里用于兑换；绝不打印）
    token = urllib.parse.parse_qs(urllib.parse.urlparse(invite_url).query)["token"][0]
    assert len(token) >= 43

    # 数据目录内任何文件都不含 raw token
    assert _files_containing(data_dir, token) == []

    # 邀请可用该 token 兑换成功
    redeemed = auth.redeem_invite(data_dir, token, now=NOW)
    assert redeemed.session.email == "a@client.com"
    assert redeemed.session.approval_role == "risk"

    # list --json：元数据白名单，无 token / token_hash / invite_url；used_at 可见
    code, listed, _ = _json(capsys, ["--data-dir", str(data_dir), "invite", "list", EID, "--json"])
    assert code == 0
    rows = listed["invites"]
    assert len(rows) == 1
    row = rows[0]
    assert not (INVITE_FORBIDDEN_KEYS & set(row))
    assert row["invite_id"] == invite_id and row["used_at"] != "" and row["revoked_at"] == ""
    assert "token_hash" not in json.dumps(listed)

    # 再签一张并 CLI revoke --json → 原邀请兑换失败 revoked；list 可见 revoked_at
    code, out2, _ = _json(capsys, ["--json", "--data-dir", str(data_dir), "invite", "issue", EID,
                                   "--email", "z@client.com", "--name", "Z", "--role", "client_reviewer"])
    assert code == 0
    url2 = out2["invite_url"]
    token2 = urllib.parse.parse_qs(urllib.parse.urlparse(url2).query)["token"][0]
    assert _files_containing(data_dir, token2) == []
    code, revoked, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "invite", "revoke",
                                        out2["invite_id"], "--reason", "误发"])
    assert code == 0 and err == ""
    assert revoked["revoked_at"] != "" and "token_hash" not in revoked
    with pytest.raises(InviteError) as exc:
        auth.redeem_invite(data_dir, token2, now=NOW)
    assert exc.value.code == "revoked"

    code, listed2, _ = _json(capsys, ["--data-dir", str(data_dir), "invite", "list", EID, "--json"])
    assert code == 0
    by_id = {r["invite_id"]: r for r in listed2["invites"]}
    assert by_id[out2["invite_id"]]["revoked_at"] != ""
    assert by_id[out2["invite_id"]]["used_at"] == ""
    assert by_id[invite_id]["used_at"] != ""
    # 人类可读输出也不含 token 字段
    code, text, _ = _run_cli(capsys, ["--data-dir", str(data_dir), "invite", "list", EID])
    assert code == 0 and "token_hash" not in text


def test_list_invites_requires_engagement_and_sorts(data_dir: Path) -> None:
    _seed(data_dir)
    with pytest.raises(SnapshotError):
        admin.list_invites(data_dir, "nope")
    a = admin.issue_client_invite(data_dir, engagement_id=EID, email="a@client.com", name="A",
                                  role="client_reviewer", now=NOW)
    b = admin.issue_client_invite(data_dir, engagement_id=EID, email="b@client.com", name="B",
                                  role="client_reviewer", now=NOW)
    rows = admin.list_invites(data_dir, EID)
    assert [r["invite_id"] for r in rows] == sorted(
        [a.invite.invite_id, b.invite.invite_id], key=lambda i: (NOW.isoformat(), i))
    assert all("token_hash" not in r and "token" not in r for r in rows)


# ---------------------------------------------------------------- c. CR CLI

def test_cli_cr_flow_assess_and_emergency_lead(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    cr = crm.submit_change_request(data_dir, engagement_id=EID, actor_email="rev@client.com",
                                   actor_role="client_reviewer", title="加导出", description="CSV",
                                   now=NOW)
    cr2 = crm.submit_change_request(data_dir, engagement_id=EID, actor_email="rev@client.com",
                                    actor_role="client_reviewer", title="加字段", description="字段",
                                    now=NOW)

    code, out, _ = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "list", EID])
    assert code == 0
    assert {r["cr_id"] for r in out["change_requests"]} == {cr.cr_id, cr2.cr_id}

    code, assessed, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "assess", EID,
                                         cr.cr_id, "--risk-tier", "emergency",
                                         "--impact-analysis", "影响 AC-1，+2 人日"])
    assert code == 0 and err == ""
    assert assessed["status"] == "pending_approval" and assessed["risk_tier"] == "emergency"
    assert assessed["assessed_by"] == "fde@local"

    code, decided, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "emergency-lead",
                                        EID, cr.cr_id, "--decision", "approved",
                                        "--comment", "紧急放行", "--actor-email", "lead@vendor.com"])
    assert code == 0 and err == ""
    ap = decided["approvals"]
    assert len(ap) == 1
    assert ap[0]["step"] == "fde_lead" and ap[0]["role"] == "fde_lead"
    assert ap[0]["decision"] == "approved" and ap[0]["email"] == "lead@vendor.com"
    assert ap[0]["approval_role"] == ""
    # 只完成 FDE Lead 首签，仍需客户批准
    assert decided["status"] == "pending_approval"

    # 审计里 actor_role 固定
    audit = [r for r in _audit(data_dir) if r["object_id"] == cr.cr_id]
    assert any(r["action"] == "change_request_assessed" and r["actor_role"] == "fde" for r in audit)
    assert any(r["action"] == "change_request_decision" and r["actor_role"] == "fde_lead"
               and r["detail"]["step"] == "fde_lead" for r in audit)

    # 普通 normal 评估也可以
    code, assessed2, _ = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "assess", EID,
                                        cr2.cr_id, "--risk-tier", "normal",
                                        "--impact-analysis", "影响小", "--actor-email", "fde2@local"])
    assert code == 0
    assert assessed2["status"] == "pending_approval" and assessed2["risk_tier"] == "normal"
    assert assessed2["assessed_by"] == "fde2@local"


def test_cli_cr_errors_do_not_change_state_and_roles_fixed(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    cr = crm.submit_change_request(data_dir, engagement_id=EID, actor_email="rev@client.com",
                                   actor_role="client_reviewer", title="T", description="D", now=NOW)
    cr_path = crm.change_requests_dir(data_dir, EID) / f"{cr.cr_id}.json"
    before = cr_path.read_bytes()

    # 非法 risk tier → 非 0 且不改状态
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "assess", EID, cr.cr_id,
                                     "--risk-tier", "extreme", "--impact-analysis", "x"])
    assert code != 0 and err.strip() != ""
    assert cr_path.read_bytes() == before

    # 不存在的 CR → 非 0 不改状态
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "assess", EID, "cr_nope",
                                     "--risk-tier", "high", "--impact-analysis", "x"])
    assert code != 0 and err.strip() != ""
    assert cr_path.read_bytes() == before

    # actor_role 固定：CLI 没有 actor-role/approval-role 选项（传了被 argparse 拒）
    code, _, _ = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "assess", EID, cr.cr_id,
                                   "--risk-tier", "high", "--impact-analysis", "x",
                                   "--actor-role", "client_approver"])
    assert code != 0
    code, _, _ = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "emergency-lead", EID,
                                   cr.cr_id, "--actor-role", "client_approver"])
    assert code != 0
    assert cr_path.read_bytes() == before

    # 未评估前 emergency-lead 不能越步；评估后 actor_role 只能是 fde_lead（内核拒绝 client 决定）
    with pytest.raises(crm.ChangeRequestError) as exc:
        admin.emergency_lead_decide(data_dir, engagement_id=EID, cr_id=cr.cr_id)
    assert exc.value.code == "invalid_state"

    assessed = admin.assess_change_request_as_fde(
        data_dir, engagement_id=EID, cr_id=cr.cr_id, risk_tier="emergency",
        impact_analysis="影响", actor_email="fde@local", now=NOW)
    assert assessed.status == "pending_approval"
    # 客户端再次投票不经过本 CLI；内核本身要求 client_approver
    with pytest.raises(crm.ChangeRequestError) as exc2:
        crm.decide_change_request(data_dir, engagement_id=EID, cr_id=cr.cr_id,
                                  actor_email="lead@vendor.com", actor_role="fde",
                                  decision="approved", now=NOW)
    assert exc2.value.code == "forbidden"

    # 评估命令没有 --approval-role / --actor-role，approvals 里 assessor 角色一定是 fde
    code, decided, _ = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "emergency-lead",
                                      EID, cr.cr_id, "--decision", "rejected", "--comment", "风险大"])
    assert code == 0
    assert decided["status"] == "rejected"
    assert decided["approvals"][0]["role"] == "fde_lead"


# ---------------------------------------------------------------- d. status

def test_portal_status_unpublished_then_published_read_only(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    before = _tree_bytes(data_dir)
    st = admin.portal_status(data_dir, EID)
    assert st["snapshot_sha256"] == ""
    r = st["readiness"]
    assert r["published"] is False and r["go_live_state"] == "unpublished" and r["ready"] is False
    assert _tree_bytes(data_dir) == before

    code, out, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "status", EID])
    assert code == 0 and err == ""
    assert out["snapshot_sha256"] == "" and out["readiness"]["published"] is False

    admin.publish_release(data_dir, EID, published_by="fde@local", now=NOW)
    after_pub = _tree_bytes(data_dir)
    st2 = admin.portal_status(data_dir, EID)
    assert _SHA_RE.match(st2["snapshot_sha256"]) and st2["published_at"]
    assert st2["readiness"]["published"] is True
    assert st2["readiness"]["snapshot_sha256"] == st2["snapshot_sha256"]
    assert _tree_bytes(data_dir) == after_pub   # 只读：调用 status 不改任何字节

    code, out2, _ = _json(capsys, ["--json", "--data-dir", str(data_dir), "status", EID])
    assert code == 0 and out2["snapshot_sha256"] == st2["snapshot_sha256"]

    with pytest.raises(SnapshotError):
        admin.portal_status(data_dir, "nope")
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "status", "nope"])
    assert code != 0 and err.strip() != ""


# ---------------------------------------------------------------- e. CLI --help 与入口行为

def test_cli_help_lists_all_subcommands(capsys) -> None:
    code, out, _ = _run_cli(capsys, ["--help"])
    assert code == 0
    for word in ("release", "invite", "evidence", "cr", "status"):
        assert word in out
    code, out2, _ = _run_cli(capsys, ["invite", "--help"])
    assert code == 0 and "issue" in out2 and "list" in out2 and "revoke" in out2


def test_cli_missing_data_dir_and_bad_engagement(data_dir: Path, capsys, tmp_path: Path) -> None:
    missing = tmp_path / "no-such-dir"
    code, _, err = _run_cli(capsys, ["--data-dir", str(missing), "status", EID])
    assert code != 0 and err.strip() != "" and "Traceback" not in err

    _seed(data_dir)
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "release", "preview", "nope"])
    assert code != 0 and err.strip() != "" and "Traceback" not in err

    # 人类可读 release preview 只出摘要，不打印内部字段
    code, out, _ = _run_cli(capsys, ["--data-dir", str(data_dir), "release", "preview", EID])
    assert code == 0 and "ASSUMPTION-SECRET" not in out and "SIGNOFF-SECRET" not in out
    assert "候选" in out


def test_cli_json_flag_after_subcommand(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    code, out, err = _json(capsys, ["--data-dir", str(data_dir), "release", "preview", EID, "--json"])
    assert code == 0 and err == ""
    assert out["published"] is None and out["changed"] is True
    assert set(out) == {"published", "candidate_sha256", "changed", "candidate",
                        "publish_blockers", "publish_warnings"}


# ---------------------------------------------------------------- f. TASK-088：标准预授权目录 / 紧急 24h 复盘 / 发布阻塞

PAST = datetime(2020, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
CATALOG_REL = Path("fde") / "portal" / "standard-catalog.json"
VALID_CATALOG = {
    "version": "2026.1",
    "entries": [
        {"id": "std-export", "title": "标准导出变更", "enabled": True},
        {"id": "std-off", "title": "已停用条目", "enabled": False},
    ],
}


def _write_catalog(data_dir: Path, payload: dict) -> Path:
    path = data_dir / CATALOG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _approved_emergency(data_dir: Path, *, approve_at: datetime = NOW) -> crm.ChangeRequest:
    """提交 → emergency 评估 → Lead 首签 → 客户批准（approve_at 为最终批准时刻）。"""
    cr = crm.submit_change_request(
        data_dir, engagement_id=EID, actor_email="rev@client.com", actor_role="client_reviewer",
        title="紧急热修", description="线上故障热修", now=approve_at - timedelta(hours=1))
    admin.assess_change_request_as_fde(
        data_dir, engagement_id=EID, cr_id=cr.cr_id, risk_tier="emergency",
        impact_analysis="热修", now=approve_at - timedelta(minutes=30))
    admin.emergency_lead_decide(
        data_dir, engagement_id=EID, cr_id=cr.cr_id, decision="approved", comment="同意",
        now=approve_at - timedelta(minutes=20))
    return crm.decide_change_request(
        data_dir, engagement_id=EID, cr_id=cr.cr_id, actor_email="biz@client.com",
        actor_role="client_approver", decision="approved", now=approve_at)


def test_cli_standard_assess_requires_catalog_and_preauthorizes(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    cr = crm.submit_change_request(data_dir, engagement_id=EID, actor_email="rev@client.com",
                                   actor_role="client_reviewer", title="标准导出", description="CSV",
                                   now=NOW)
    cr_path = crm.change_requests_dir(data_dir, EID) / f"{cr.cr_id}.json"
    before = cr_path.read_bytes()

    # 无目录文件 + standard ⇒ 非 0、无 traceback、不改状态
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "assess", EID, cr.cr_id,
                                     "--risk-tier", "standard", "--impact-analysis", "标准变更",
                                     "--catalog-ref", "std-export", "--catalog-version", "2026.1"])
    assert code != 0 and "standard_not_preauthorized" in err and "Traceback" not in err
    assert cr_path.read_bytes() == before

    _write_catalog(data_dir, VALID_CATALOG)
    # 合法目录：错误 ref / 错误 version / disabled 条目都被拒
    for ref, ver in (("std-nope", "2026.1"), ("std-export", "1999.1"), ("std-off", "2026.1")):
        code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "assess", EID, cr.cr_id,
                                         "--risk-tier", "standard", "--impact-analysis", "标准变更",
                                         "--catalog-ref", ref, "--catalog-version", ver])
        assert code != 0 and "standard_not_preauthorized" in err and "Traceback" not in err
        assert cr_path.read_bytes() == before

    # 合法目录 + 正确 ref/version ⇒ approved 且字段落盘
    code, out, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "assess", EID,
                                    cr.cr_id, "--risk-tier", "standard",
                                    "--impact-analysis", "标准变更",
                                    "--catalog-ref", "std-export", "--catalog-version", "2026.1"])
    assert code == 0 and err == ""
    assert out["status"] == "approved" and out["risk_tier"] == "standard"
    assert out["catalog_ref"] == "std-export" and out["catalog_version"] == "2026.1"
    assert out["approvals"][0]["step"] == "preauthorized"
    disk = json.loads(cr_path.read_text(encoding="utf-8"))
    assert disk["status"] == "approved"
    assert disk["catalog_ref"] == "std-export" and disk["catalog_version"] == "2026.1"


def test_admin_assess_rejects_non_string_catalog_params(data_dir: Path) -> None:
    _seed(data_dir)
    cr = crm.submit_change_request(data_dir, engagement_id=EID, actor_email="rev@client.com",
                                   actor_role="client_reviewer", title="T", description="D", now=NOW)
    for bad_ref, bad_ver in ((123, "2026.1"), ("std-export", ["2026.1"]), (None, "v")):
        with pytest.raises(crm.ChangeRequestError) as exc:
            admin.assess_change_request_as_fde(
                data_dir, engagement_id=EID, cr_id=cr.cr_id, risk_tier="normal",
                impact_analysis="x", catalog_ref=bad_ref, catalog_version=bad_ver, now=NOW)
        assert exc.value.code == "invalid"
    assert crm.load_change_request(data_dir, EID, cr.cr_id).status == "requested"


def test_cli_emergency_post_review_clears_overdue_and_no_duplicate(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    approved = _approved_emergency(data_dir, approve_at=NOW)
    assert approved.status == "approved" and approved.risk_tier == "emergency"
    due = NOW + timedelta(hours=24)
    parsed_due = datetime.fromisoformat(approved.post_review_due_at.replace("Z", "+00:00"))
    assert parsed_due == due

    # 到期前：pending，无 blockers
    pv_before = admin.release_preview(data_dir, EID, now=NOW + timedelta(hours=1))
    assert pv_before["publish_blockers"] == []
    state_before = crm.emergency_post_review_state(data_dir, EID, now=NOW + timedelta(hours=1))
    assert state_before["pending"] == [approved.cr_id] and state_before["overdue"] == []

    # 逾期：blockers 列出 cr_id
    pv_over = admin.release_preview(data_dir, EID, now=NOW + timedelta(hours=25))
    assert pv_over["publish_blockers"] == [f"emergency_post_review_overdue:{approved.cr_id}"]

    # CLI post-review 成功登记（--evidence-ref 可重复）
    code, out, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "post-review",
                                    EID, approved.cr_id, "--summary", "已回滚并复盘",
                                    "--evidence-ref", "incident-42",
                                    "--evidence-ref", "postmortem-7"])
    assert code == 0 and err == ""
    pr = out["post_review"]
    assert pr["summary"] == "已回滚并复盘"
    assert pr["evidence_refs"] == ["incident-42", "postmortem-7"]
    assert pr["reviewed_by"] == "fde@local" and pr["reviewed_at"]
    assert out["status"] == "approved" and out["risk_tier"] == "emergency"

    # 补复盘后：overdue 清空、blockers 清空、completed 记录
    pv_after = admin.release_preview(data_dir, EID, now=NOW + timedelta(hours=25))
    assert pv_after["publish_blockers"] == []
    state_after = crm.emergency_post_review_state(data_dir, EID, now=NOW + timedelta(hours=25))
    assert state_after["overdue"] == [] and state_after["completed"] == [approved.cr_id]

    # 重复登记失败且不改文件
    cr_path = crm.change_requests_dir(data_dir, EID) / f"{approved.cr_id}.json"
    before = cr_path.read_bytes()
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "post-review",
                                     EID, approved.cr_id, "--summary", "再记一次",
                                     "--evidence-ref", "incident-42"])
    assert code != 0 and "invalid_state" in err and "Traceback" not in err
    assert cr_path.read_bytes() == before


def test_admin_record_post_review_role_guard(data_dir: Path) -> None:
    _seed(data_dir)
    approved = _approved_emergency(data_dir, approve_at=NOW)
    with pytest.raises(crm.ChangeRequestError) as exc:
        admin.record_emergency_post_review(
            data_dir, engagement_id=EID, cr_id=approved.cr_id, summary="s",
            evidence_refs=["e"], actor_role="client_approver", now=NOW)
    assert exc.value.code == "forbidden"
    # CLI 选项层面拒绝非 fde/fde_lead 角色
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["cr", "post-review", EID, approved.cr_id,
                                       "--summary", "s", "--evidence-ref", "e",
                                       "--actor-role", "client_approver"])
    # fde_lead 允许；单个字符串 evidence_refs 按一条引用处理
    done = admin.record_emergency_post_review(
        data_dir, engagement_id=EID, cr_id=approved.cr_id, summary="s",
        evidence_refs="single-ref", actor_role="fde_lead", actor_email="lead@vendor.com", now=NOW)
    assert done.post_review["reviewed_by"] == "lead@vendor.com"
    assert done.post_review["evidence_refs"] == ["single-ref"]
    # 缺少 --evidence-ref ⇒ argparse 拒绝
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["cr", "post-review", EID, approved.cr_id, "--summary", "s"])


def test_cli_release_publish_blocked_when_overdue(data_dir: Path, capsys) -> None:
    _seed(data_dir)
    # 用内核时间注入把批准时间设在很久以前 ⇒ due 早已过期（不改真实时钟）
    approved = _approved_emergency(data_dir, approve_at=PAST)
    assert approved.post_review_due_at

    # preview（真实 now）：JSON 有 blockers，human 列出阻塞项
    code, out, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "release", "preview", EID])
    assert code == 0 and err == ""
    assert out["publish_blockers"] == [f"emergency_post_review_overdue:{approved.cr_id}"]
    code, text, _ = _run_cli(capsys, ["--data-dir", str(data_dir), "release", "preview", EID])
    assert code == 0 and f"emergency_post_review_overdue:{approved.cr_id}" in text

    # publish 被拒：非 0 + 清晰错误 + 无 traceback + 不写指针/快照
    before = _tree_bytes(data_dir)
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "release", "publish", EID])
    assert code != 0 and "emergency_post_review_overdue" in err and "Traceback" not in err
    assert _pointer_exists(data_dir) is False and _snapshot_names(data_dir) == []
    assert _tree_bytes(data_dir) == before

    # 补登记复盘后 ⇒ blockers 清空，publish 成功
    code, _, err = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "post-review",
                                     EID, approved.cr_id, "--summary", "已复盘",
                                     "--evidence-ref", "incident-42"])
    assert code == 0 and err == ""
    code, out2, _ = _json(capsys, ["--json", "--data-dir", str(data_dir), "release", "preview", EID])
    assert code == 0 and out2["publish_blockers"] == []
    code, pub, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "release", "publish", EID])
    assert code == 0 and err == ""
    assert _SHA_RE.match(pub["snapshot_sha256"]) and _pointer_exists(data_dir) is True


def test_cli_cr_list_json_has_new_fields_and_human_shows_review_state(
        data_dir: Path, capsys) -> None:
    _seed(data_dir)
    approved = _approved_emergency(data_dir, approve_at=NOW)
    code, out, err = _json(capsys, ["--json", "--data-dir", str(data_dir), "cr", "list", EID])
    assert code == 0 and err == ""
    row = out["change_requests"][0]
    for key in ("catalog_ref", "catalog_version", "post_review_due_at", "post_review"):
        assert key in row
    assert row["post_review_due_at"] and row["post_review"] == {}

    # human 摘要：展示 due 与已复盘，不回显复盘正文
    admin.record_emergency_post_review(
        data_dir, engagement_id=EID, cr_id=approved.cr_id, summary="SENSITIVE-SUMMARY-TEXT",
        evidence_refs=["SENSITIVE-EVIDENCE-REF"], now=NOW)
    code, text, _ = _run_cli(capsys, ["--data-dir", str(data_dir), "cr", "list", EID])
    assert code == 0
    assert "post_review_due_at=" in text and "已复盘" in text
    assert "SENSITIVE-SUMMARY-TEXT" not in text and "SENSITIVE-EVIDENCE-REF" not in text
