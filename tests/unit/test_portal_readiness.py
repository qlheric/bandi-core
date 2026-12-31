"""TASK-073：Portal 双签 readiness 只读派生投影测试。

唯一权威 = Portal append-only 审批记录（锚定当前已发布快照）；GoLivePacket 不参与。
OTP 用 monkeypatch 把 otp._generate_code 固定成假码（不真发信；断言里不回显验证码）。
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import approvals, otp, snapshots  # noqa: E402
from v2.portal.readiness import client_readiness  # noqa: E402
from v2.portal.snapshots import SnapshotError  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"
BIZ = "biz@client.com"
RISK = "risk@client.com"
FAKE_CODE = "246810"   # 测试假码（monkeypatch 注入），非真实 OTP

READINESS_KEYS = {
    "published", "snapshot_sha256", "ac_total", "ac_approved", "ac_rejected", "ac_pending",
    "ac_outdated", "ac_ready", "go_live_state", "client_approved",
    "emergency_post_review_pending", "emergency_post_review_overdue", "emergency_overdue",
    "ready",
}


# ---------------------------------------------------------------- 夹具 / 工具

def _ard(version: int = 1, statement: str = "首屏 < 2s") -> fde_models.ARD:
    return fde_models.ARD(
        engagement_id="e1", version=version, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", statement, "压测"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        status="locked",
    )


@pytest.fixture(autouse=True)
def _fixed_otp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点", stage="prove",
    ))
    fde_store.save_ard(tmp_path, _ard())
    fde_store.save_evidence(tmp_path, fde_models.Evidence(
        evidence_id="ev1", engagement_id="e1", ac_ids=("AC-1", "AC-2"), kind="report",
        ref="reports/ev1.md", sha256="a" * 64, visibility="client",
    ))
    fde_store.save_packet(tmp_path, fde_models.GoLivePacket(
        engagement_id="e1", status="ready", evidence_ids=("ev1",),
    ))
    return tmp_path


def _publish(data_dir: Path) -> str:
    return snapshots.publish_release(data_dir, "e1", published_by="fde@corp.com", now=NOW).sha256


def _approve_ac(data_dir: Path, sha: str, ac_id: str, decision: str = "approved", comment: str = "") -> None:
    if decision == "rejected" and not comment:
        comment = "验收项未闭环"
    approvals.approve_ac(data_dir, engagement_id="e1", ac_id=ac_id, actor_email=BIZ,
                         actor_role=APPROVER, snapshot_sha256=sha, decision=decision,
                         comment=comment, now=NOW)


def _go_live(data_dir: Path, sha: str, *, email: str, step: str, decision: str = "approved") -> None:
    cid, code, comment = "", "", ""
    if decision == "approved":
        issued = approvals.request_go_live_otp(data_dir, engagement_id="e1", email=email,
                                               snapshot_sha256=sha, step=step, now=NOW)
        cid, code = issued.challenge_id, issued.code
    else:
        comment = "风险未闭环"
    approvals.approve_go_live(
        data_dir, engagement_id="e1", actor_email=email, actor_role=APPROVER,
        approval_role=step, snapshot_sha256=sha, decision=decision, comment=comment,
        otp_challenge_id=cid, otp_code=code, now=NOW,
    )


def _approve_all(data_dir: Path, sha: str) -> None:
    _approve_ac(data_dir, sha, "AC-1")
    _approve_ac(data_dir, sha, "AC-2")
    _go_live(data_dir, sha, email=BIZ, step="business")
    _go_live(data_dir, sha, email=RISK, step="risk")


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# ---------------------------------------------------------------- 用例

def test_unpublished_is_safe_empty_state(data_dir: Path) -> None:
    r = client_readiness(data_dir, "e1")
    assert set(r) == READINESS_KEYS
    assert r["published"] is False
    assert r["snapshot_sha256"] == ""
    assert r["go_live_state"] == "unpublished"
    assert r["ac_total"] == 0
    assert r["ac_ready"] is False and r["client_approved"] is False and r["ready"] is False
    assert r["emergency_post_review_pending"] == []
    assert r["emergency_post_review_overdue"] == []
    assert r["emergency_overdue"] is False


def test_progressive_flow_and_no_self_invalidation(data_dir: Path) -> None:
    sha = _publish(data_dir)
    snap_file = snapshots.snapshots_dir(data_dir, "e1") / f"{sha}.json"
    pointer = snapshots.release_pointer_path(data_dir, "e1")
    packet_file = fde_store.engagement_dir(data_dir, "e1") / "go-live-packet.json"
    snap_before, pointer_before, packet_before = (
        snap_file.read_bytes(), pointer.read_bytes(), packet_file.read_bytes())

    r = client_readiness(data_dir, "e1")
    assert (r["published"], r["snapshot_sha256"], r["ac_total"]) == (True, sha, 2)
    assert (r["ac_approved"], r["ac_pending"], r["ac_ready"], r["ready"]) == (0, 2, False, False)
    assert r["go_live_state"] == "pending_business"

    _approve_ac(data_dir, sha, "AC-1")
    r = client_readiness(data_dir, "e1")
    assert (r["ac_approved"], r["ac_pending"], r["ac_ready"], r["ready"]) == (1, 1, False, False)

    _approve_ac(data_dir, sha, "AC-2")
    r = client_readiness(data_dir, "e1")
    assert (r["ac_approved"], r["ac_ready"]) == (2, True)
    assert r["go_live_state"] == "pending_business"
    assert r["client_approved"] is False and r["ready"] is False   # AC 全批但未双签

    _go_live(data_dir, sha, email=BIZ, step="business")
    r = client_readiness(data_dir, "e1")
    assert r["go_live_state"] == "pending_risk" and r["ready"] is False

    _go_live(data_dir, sha, email=RISK, step="risk")
    r = client_readiness(data_dir, "e1")
    assert r["go_live_state"] == "approved"
    assert r["client_approved"] is True and r["ready"] is True
    assert r["snapshot_sha256"] == sha

    # Portal 批准不自失效 / 不回写：当前 SHA、快照文件、指针、packet 文件字节均不变
    assert snapshots.current_snapshot_sha(data_dir, "e1") == sha
    assert snap_file.read_bytes() == snap_before
    assert pointer.read_bytes() == pointer_before
    assert packet_file.read_bytes() == packet_before


def test_ac_rejected_is_not_ready(data_dir: Path) -> None:
    sha = _publish(data_dir)
    _approve_ac(data_dir, sha, "AC-1")
    _approve_ac(data_dir, sha, "AC-2", decision="rejected")
    _go_live(data_dir, sha, email=BIZ, step="business")
    _go_live(data_dir, sha, email=RISK, step="risk")
    r = client_readiness(data_dir, "e1")
    assert r["go_live_state"] == "approved"
    assert (r["ac_approved"], r["ac_rejected"]) == (1, 1)
    assert r["ac_ready"] is False and r["client_approved"] is False and r["ready"] is False


def test_go_live_rejected_is_not_ready(data_dir: Path) -> None:
    sha = _publish(data_dir)
    _approve_ac(data_dir, sha, "AC-1")
    _approve_ac(data_dir, sha, "AC-2")
    _go_live(data_dir, sha, email=BIZ, step="business")
    _go_live(data_dir, sha, email=RISK, step="risk", decision="rejected")
    r = client_readiness(data_dir, "e1")
    assert r["ac_ready"] is True
    assert r["go_live_state"] == "rejected"
    assert r["client_approved"] is False and r["ready"] is False


def test_new_release_does_not_inherit_old_approvals(data_dir: Path) -> None:
    sha_a = _publish(data_dir)
    _approve_all(data_dir, sha_a)
    assert client_readiness(data_dir, "e1")["ready"] is True

    # FDE 改 AC 并显式发布 B：A 上的全量批准不得计入 B
    fde_store.save_ard(data_dir, _ard(version=2, statement="首屏 < 1s"))
    sha_b = _publish(data_dir)
    assert sha_b != sha_a
    r = client_readiness(data_dir, "e1")
    assert r["snapshot_sha256"] == sha_b
    assert (r["ac_total"], r["ac_approved"], r["ac_outdated"]) == (2, 0, 2)
    assert r["ac_ready"] is False
    assert r["go_live_state"] == "pending_business"
    assert r["client_approved"] is False and r["ready"] is False

    # 旧 SHA 的 Go-Live 投影只能是 outdated，不能冒充当前
    old = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha_a,
                                   current_sha256=sha_b)
    assert old["state"] == "outdated" and old["current"] is False


def test_readiness_is_read_only(data_dir: Path) -> None:
    sha = _publish(data_dir)
    _approve_all(data_dir, sha)
    before = _tree_bytes(data_dir)
    for _ in range(3):
        client_readiness(data_dir, "e1")
    assert _tree_bytes(data_dir) == before


def test_corrupt_release_raises(data_dir: Path) -> None:
    sha = _publish(data_dir)
    (snapshots.snapshots_dir(data_dir, "e1") / f"{sha}.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(SnapshotError) as info:
        client_readiness(data_dir, "e1")
    assert info.value.code == "corrupt"
