"""Read-only FDE API projection tests.

TASK-073：readiness（Portal 双签派生）是内部“可进运营”的唯一权威；
raw GoLivePacket.status == "signed" 不得冒充客户已签。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api, models, store  # noqa: E402
from v2.portal import approvals, otp, snapshots  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"
FAKE_CODE = "135790"   # 测试假码（monkeypatch 注入），非真实 OTP
APP_TSX = REPO_ROOT / "fde-ui" / "src" / "App.tsx"
TYPES_TS = REPO_ROOT / "fde-ui" / "src" / "types.ts"


def _seed(tmp_path: Path) -> None:
    store.save_engagement(tmp_path, models.Engagement(
        tenant_id="t", engagement_id="e1", customer="客户", title="试点", stage="design", data_level="L2",
    ))
    store.save_ard(tmp_path, models.ARD(
        engagement_id="e1", version=1, problem="p", scope="s", non_goals=(),
        acceptance=(models.AcceptanceCriterion("AC-1", "s", "v"),), status="locked",
    ))
    store.save_evidence(tmp_path, models.Evidence(
        evidence_id="ev1", engagement_id="e1", ac_ids=("AC-1",), kind="eval", ref="eval/1.json",
    ))


def _packet_path(tmp_path: Path) -> Path:
    return store.engagement_dir(tmp_path, "e1") / "go-live-packet.json"


def test_list_and_detail_cover_acceptance(tmp_path: Path) -> None:
    _seed(tmp_path)
    items = api.list_engagements(tmp_path)
    assert len(items) == 1
    assert items[0]["ac_total"] == 1
    assert items[0]["ac_covered"] == 1
    detail = api.engagement_detail(tmp_path, "e1")
    assert detail["acceptance"][0]["covered"] is True
    assert detail["acceptance"][0]["evidence_ids"] == ["ev1"]
    # TASK-073：列表 / 详情都带 readiness 且一致
    assert items[0]["readiness"] == detail["readiness"]
    assert items[0]["packet_status"] == "missing"
    assert items[0]["next_action"] == "生成 GoLivePacket"


def test_missing_engagement_raises_key_error(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        api.engagement_detail(tmp_path, "nope")


def test_manual_signed_packet_is_not_client_signed(tmp_path: Path) -> None:
    """packet 手工写 signed + signoffs，但无 Portal 批准 → 不 ready、不进运营、列表不显示 signed。"""
    _seed(tmp_path)
    store.save_packet(tmp_path, models.GoLivePacket(
        engagement_id="e1", status="signed", evidence_ids=("ev1",),
        signoffs=({"name": "内部人员", "role": "fde"},),
    ))
    # 未发布
    detail = api.engagement_detail(tmp_path, "e1")
    item = api.list_engagements(tmp_path)[0]
    assert detail["packet"]["status"] == "signed"          # raw 材料原样保留
    assert detail["readiness"]["ready"] is False
    assert detail["readiness"]["go_live_state"] == "unpublished"
    assert item["next_action"] == "发布客户版本"
    assert item["packet_status"] == "ready"                 # 手工签降级
    assert item["readiness"] == detail["readiness"]

    # 已发布但客户未批准
    snapshots.publish_release(tmp_path, "e1", published_by="fde@corp.com", now=NOW)
    detail = api.engagement_detail(tmp_path, "e1")
    item = api.list_engagements(tmp_path)[0]
    assert detail["readiness"]["published"] is True
    assert detail["readiness"]["ready"] is False
    assert item["next_action"] == "等待客户验收签字"
    assert item["next_action"] != "进入运营复查"
    assert item["packet_status"] != "signed"
    assert item["readiness"] == detail["readiness"]


def test_portal_dual_signoff_is_the_only_authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """packet 文件保持 ready，但当前发布上 AC 全批 + Go-Live 双签 → ready / 进入运营复查 / signed；
    raw packet 文件、发布 SHA 均未被改动。"""
    monkeypatch.setattr(otp, "_generate_code", lambda: FAKE_CODE)
    _seed(tmp_path)
    store.save_packet(tmp_path, models.GoLivePacket(
        engagement_id="e1", status="ready", evidence_ids=("ev1",),
    ))
    sha = snapshots.publish_release(tmp_path, "e1", published_by="fde@corp.com", now=NOW).sha256
    packet_before = _packet_path(tmp_path).read_bytes()

    approvals.approve_ac(tmp_path, engagement_id="e1", ac_id="AC-1", actor_email="biz@client.com",
                         actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    item = api.list_engagements(tmp_path)[0]
    assert item["readiness"]["ac_ready"] is True
    assert item["next_action"] == "等待客户验收签字"       # AC 全批但未双签
    assert item["packet_status"] == "ready"

    for email, step in (("biz@client.com", "business"), ("risk@client.com", "risk")):
        issued = approvals.request_go_live_otp(tmp_path, engagement_id="e1", email=email,
                                               snapshot_sha256=sha, step=step, now=NOW)
        approvals.approve_go_live(
            tmp_path, engagement_id="e1", actor_email=email, actor_role=APPROVER,
            approval_role=step, snapshot_sha256=sha,
            otp_challenge_id=issued.challenge_id, otp_code=issued.code, now=NOW,
        )

    detail = api.engagement_detail(tmp_path, "e1")
    item = api.list_engagements(tmp_path)[0]
    assert detail["readiness"]["ready"] is True
    assert detail["readiness"]["go_live_state"] == "approved"
    assert detail["readiness"]["snapshot_sha256"] == sha
    assert item["next_action"] == "进入运营复查"
    assert item["packet_status"] == "signed"
    assert item["readiness"] == detail["readiness"]
    assert item["ac_total"] == 1 and item["ac_covered"] == 1       # coverage 断言不放松
    # 不回写 packet、不改发布
    assert _packet_path(tmp_path).read_bytes() == packet_before
    assert json.loads(packet_before)["status"] == "ready"
    assert detail["packet"]["status"] == "ready"
    assert snapshots.current_snapshot_sha(tmp_path, "e1") == sha


def test_list_and_detail_include_lifecycle_projection(tmp_path: Path) -> None:
    """TASK-089：列表 / 详情带 lifecycle（design → phase1 / requirements），旧字段与 raw engagement 不变。"""
    _seed(tmp_path)
    item = api.list_engagements(tmp_path)[0]
    detail = api.engagement_detail(tmp_path, "e1")
    for proj in (item["lifecycle"], detail["lifecycle"]):
        assert proj["source"] == "legacy_stage_mapping"
        assert proj["legacy_stage"] == "design"
        assert proj["internal_phase"]["key"] == "phase1"
        assert proj["customer_step"]["key"] == "requirements"
        assert proj["internal_index"] == 1 and proj["customer_index"] == 0
        assert len(proj["internal_phases"]) == 5 and len(proj["customer_steps"]) == 4
    assert set(detail["engagement"]) == {"tenant_id", "engagement_id", "customer", "title", "stage", "data_level", "created_at"}
    assert "lifecycle" not in detail["engagement"]
    assert item["stage"] == detail["engagement"]["stage"] == "design"


def test_fde_ui_consumes_lifecycle_static_guard() -> None:
    """TASK-089：fde-ui 消费 lifecycle 投影；旧七段 STAGES 标签数组已移除。"""
    app = APP_TSX.read_text(encoding="utf-8")
    types = TYPES_TS.read_text(encoding="utf-8")
    assert "interface LifecycleStep" in types and "interface LifecycleProjection" in types
    assert "lifecycle: LifecycleProjection" in types
    for needle in ("lifecycle.internal_phases", "lifecycle.internal_index",
                   "lifecycle.customer_step"):
        assert needle in app, needle
    assert "const STAGES" not in app
    for legacy in ("'草稿'", "'发现'", "'构建'", "'验证'", "'上线'", "'运营'"):
        assert legacy not in app, legacy


def test_fde_ui_consumes_readiness_static_guard() -> None:
    """前端静态守护：sign-off 不再看 raw packet.status；eval/shadow 存在不显示 PASS；types 有 Readiness。"""
    app = APP_TSX.read_text(encoding="utf-8")
    types = TYPES_TS.read_text(encoding="utf-8")
    assert "packet?.status === 'signed'" not in app
    assert "packet.status === 'signed'" not in app
    assert "signoffs.length" not in app
    assert "'PASS'" not in app
    assert "readiness.ready" in app
    assert "interface Readiness" in types
    assert "readiness: Readiness" in types
