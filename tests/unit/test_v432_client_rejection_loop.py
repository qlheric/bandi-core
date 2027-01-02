"""v4.3.2 客户打回闭环与门户细粒度重审回归测试（D-036 / D-037 / D-039 / D-040 / D-041 / D-042 / D-043 / D-044）。"""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import api as fde_api  # noqa: E402
from v2.fde import handover_report  # noqa: E402
from v2.fde import http_app  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import portfolio as fde_portfolio  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import approvals, http_api as portal_http_api, snapshots  # noqa: E402
from v2.portal.readiness import client_ac_feedback, client_readiness  # noqa: E402

NOW = datetime(2026, 12, 30, 4, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"
BOSS_EMAIL = "boss@stocktool.local"
READINESS_KEYS = {
    "published", "snapshot_sha256", "ac_total", "ac_approved", "ac_rejected", "ac_pending",
    "ac_outdated", "ac_ready", "go_live_state", "client_approved",
    "emergency_post_review_pending", "emergency_post_review_overdue", "emergency_overdue",
    "ready",
}


def _seed_three_ac_project(data_dir: Path, eid: str = "e-rework") -> None:
    fde_store.save_engagement(
        data_dir,
        fde_models.Engagement(
            tenant_id="t1",
            engagement_id=eid,
            customer="股票工具老板",
            title="stock-tool 一期改造",
            stage="prove",
            data_level="L2",
        ),
    )
    fde_store.save_ard(
        data_dir,
        fde_models.ARD(
            engagement_id=eid,
            version=2,
            problem="团队版隔离与红标停推",
            scope="一期交付",
            non_goals=("不改老库",),
            acceptance=(
                fde_models.AcceptanceCriterion("AC-1", "停更时彻底停推", "pytest b2"),
                fde_models.AcceptanceCriterion("AC-2", "隐私 A 白名单", "pytest a7"),
                fde_models.AcceptanceCriterion("AC-3", "三角色侧挂库", "pytest w1"),
            ),
            status="locked",
        ),
    )
    for ac_id, ev_id, digest_char in (("AC-1", "ev-ac1-v1", "1"), ("AC-2", "ev-ac2-v1", "2"), ("AC-3", "ev-ac3-v1", "3")):
        fde_store.save_evidence(
            data_dir,
            fde_models.Evidence(
                evidence_id=ev_id,
                engagement_id=eid,
                ac_ids=(ac_id,),
                kind="report",
                ref=f"reports/{ev_id}.md",
                sha256=digest_char * 64,
                visibility="client",
            ),
        )
    fde_store.save_packet(
        data_dir,
        fde_models.GoLivePacket(
            engagement_id=eid,
            status="ready",
            evidence_ids=("ev-ac1-v1", "ev-ac2-v1", "ev-ac3-v1"),
        ),
    )


def test_d043_per_ac_fingerprint_preserves_untouched_approvals_and_rejections(tmp_path: Path) -> None:
    eid = "e-rework"
    _seed_three_ac_project(tmp_path, eid)
    sha_a = snapshots.publish_release(tmp_path, eid, published_by="fde@local", now=NOW).sha256

    # 客户批准 AC-2，驳回 AC-1 和 AC-3
    approvals.approve_ac(
        tmp_path, engagement_id=eid, ac_id="AC-2", actor_email=BOSS_EMAIL,
        actor_role=APPROVER, snapshot_sha256=sha_a, decision="approved",
        comment="隐私 A 6/6 通过", signer_display_name="老板", now=NOW,
    )
    approvals.approve_ac(
        tmp_path, engagement_id=eid, ac_id="AC-1", actor_email=BOSS_EMAIL,
        actor_role=APPROVER, snapshot_sha256=sha_a, decision="rejected",
        comment="首页今日决策仍显示平安银行候选，要求整块停推", signer_display_name="老板", now=NOW,
    )
    approvals.approve_ac(
        tmp_path, engagement_id=eid, ac_id="AC-3", actor_email=BOSS_EMAIL,
        actor_role=APPROVER, snapshot_sha256=sha_a, decision="rejected",
        comment="需要补充停用秒踢记录", signer_display_name="老板", now=NOW,
    )

    # FDE 仅重修 AC-1（作废旧证据并写入新证据），AC-2/AC-3 与 ARD v2 均未改动 -> 重发布快照 B
    fde_writer.invalidate_evidence(tmp_path, eid, "ev-ac1-v1", invalidated_by="fde@local", reason="B2 整改")
    fde_store.save_evidence(
        tmp_path,
        fde_models.Evidence(
            evidence_id="ev-ac1-v2",
            engagement_id=eid,
            ac_ids=("AC-1",),
            kind="report",
            ref="reports/ev-ac1-v2.md",
            sha256="9" * 64,
            visibility="client",
        ),
    )
    fde_store.save_packet(
        tmp_path,
        fde_models.GoLivePacket(
            engagement_id=eid, status="ready", evidence_ids=("ev-ac1-v2", "ev-ac2-v1", "ev-ac3-v1"),
        ),
    )
    sha_b = snapshots.publish_release(
        tmp_path, eid, published_by="fde@local", now=NOW + timedelta(minutes=10),
    ).sha256
    assert sha_b != sha_a

    # 1) readiness 键集合 100% 保持不变，且 AC-2 保持 approved、AC-1 变 outdated、AC-3 绝不被洗白仍为 rejected
    r = client_readiness(tmp_path, eid)
    assert set(r) == READINESS_KEYS
    assert (r["ac_total"], r["ac_approved"], r["ac_rejected"], r["ac_outdated"], r["ac_pending"]) == (3, 1, 1, 1, 0)
    assert r["ac_ready"] is False and r["ready"] is False

    # 2) Portal engagement_view 与 FDE client_ac_feedback 口径一致且带回 comment（D-041）
    pv = portal_http_api.engagement_view(tmp_path, eid)
    ac_st = pv["approvals"]["ac_statuses"]
    assert ac_st["AC-1"]["state"] == "outdated" and ac_st["AC-1"]["current"] is False
    assert ac_st["AC-1"]["latest"]["comment"] == "首页今日决策仍显示平安银行候选，要求整块停推"
    assert ac_st["AC-2"]["state"] == "approved" and ac_st["AC-2"]["current"] is True
    assert ac_st["AC-2"]["inherited"] is True and ac_st["AC-2"]["inherited_from_snapshot"] == sha_a
    assert ac_st["AC-3"]["state"] == "rejected" and ac_st["AC-3"]["inherited"] is True

    # 3) 若 ARD 升版到 v3，所有旧审批必须整体 outdated（契约基线变化不可继承）
    fde_store.save_ard(
        tmp_path,
        fde_models.ARD(
            engagement_id=eid,
            version=3,
            problem="团队版隔离与红标停推",
            scope="一期交付",
            non_goals=("不改老库",),
            acceptance=(
                fde_models.AcceptanceCriterion("AC-1", "停更时彻底停推", "pytest b2"),
                fde_models.AcceptanceCriterion("AC-2", "隐私 A 白名单", "pytest a7"),
                fde_models.AcceptanceCriterion("AC-3", "三角色侧挂库", "pytest w1"),
            ),
            status="locked",
        ),
    )
    sha_c = snapshots.publish_release(
        tmp_path, eid, published_by="fde@local", now=NOW + timedelta(minutes=20),
    ).sha256
    assert sha_c != sha_b
    r_c = client_readiness(tmp_path, eid)
    assert (r_c["ac_approved"], r_c["ac_rejected"], r_c["ac_outdated"]) == (0, 0, 3)


def test_d039_fde_detail_and_portfolio_surface_client_rejections(tmp_path: Path) -> None:
    eid = "e-rework"
    _seed_three_ac_project(tmp_path, eid)
    sha_a = snapshots.publish_release(tmp_path, eid, published_by="fde@local", now=NOW).sha256
    reject_note = "B2 不通过：stale 状态下 daily-brief conclusion 仍含建议仓位40%"
    approvals.approve_ac(
        tmp_path, engagement_id=eid, ac_id="AC-1", actor_email=BOSS_EMAIL,
        actor_role=APPROVER, snapshot_sha256=sha_a, decision="rejected",
        comment=reject_note, signer_display_name="股票工具老板", now=NOW,
    )

    detail = fde_api.engagement_detail(tmp_path, eid)
    assert "client_ac_rejected" in detail["delivery_gates"]["release_blockers"]
    assert detail["readiness"]["ac_rejected"] == 1
    assert detail["client_ac_feedback"]["AC-1"]["state"] == "rejected"
    assert detail["client_ac_feedback"]["AC-1"]["comment"] == reject_note
    ac1 = next(row for row in detail["acceptance"] if row["ac_id"] == "AC-1")
    assert ac1["client_state"] == "rejected"
    assert ac1["client_comment"] == reject_note
    assert "驳回" in fde_api.list_engagements(tmp_path)[0]["next_action"]

    # 组合收件箱必须以 P0 顶置该驳回
    summary = fde_portfolio.build_portfolio_summary(tmp_path)
    p0_rej = [a for a in summary["attention_queue"] if a["code"] == "client_ac_rejected"]
    assert len(p0_rej) == 1
    assert p0_rej[0]["severity"] == "P0"
    assert "AC-1" in p0_rej[0]["reason"]
    assert "建议仓位40%" in p0_rej[0]["reason"]


def test_d040_and_d037_http_prepare_rework_and_solo_portal_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    eid = "e-rework"
    _seed_three_ac_project(tmp_path, eid)
    sha_a = snapshots.publish_release(tmp_path, eid, published_by="fde@local", now=NOW).sha256
    reject_note = "当天决策台仍显示早盘宝2只，要求彻底清空"
    approvals.approve_ac(
        tmp_path, engagement_id=eid, ac_id="AC-1", actor_email=BOSS_EMAIL,
        actor_role=APPROVER, snapshot_sha256=sha_a, decision="rejected",
        comment=reject_note, signer_display_name="老板", now=NOW,
    )

    monkeypatch.setenv("BANDI_PORTAL_BASE_URL", "http://127.0.0.1:18086")
    app = http_app.FdeApp(
        repo_root=tmp_path,
        data_dir=tmp_path,
        token_path=tmp_path / "console" / "token",
        require_read_auth=True,
    )
    token = app.get_token()
    httpd = http_app.make_fde_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://{httpd.server_address[0]}:{httpd.server_address[1]}"

        def post(path: str, payload: dict) -> dict:
            req = urllib.request.Request(
                base + path,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Console-Token": token},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))

        # D-040：一键作废 AC-1 旧证据并带客户驳回原因生成重修指令（不误伤 AC-2）
        res = post(f"/api/fde/engagements/{eid}/ac/AC-1/prepare-rework", {})
        rework = res["rework"]
        assert rework["ac_id"] == "AC-1"
        assert rework["invalidated_evidence_ids"] == ["ev-ac1-v1"]
        assert rework["client_comment"] == reject_note
        assert reject_note in rework["suggested_instruction"]
        assert "AC-1" in rework["suggested_instruction"]
        assert fde_store.load_evidence(tmp_path, eid, "ev-ac1-v1").invalidated_by != ""
        assert fde_store.load_evidence(tmp_path, eid, "ev-ac2-v1").invalidated_by == ""

        # 幂等复调不报错
        res2 = post(f"/api/fde/engagements/{eid}/ac/AC-1/prepare-rework", {})
        assert res2["rework"]["invalidated_evidence_ids"] == []

        # D-037：solo 同端口下默认邀请链接使用 BANDI_PORTAL_BASE_URL (18086) 而非硬编码 18087
        inv = post(
            f"/api/fde/engagements/{eid}/invites",
            {"email": "boss2@stocktool.local", "name": "老板", "role": "client_approver", "approval_role": "business"},
        )
        assert inv["invite_url"].startswith("http://127.0.0.1:18086/portal/?token=")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_d044_handover_report_splits_valid_and_invalidated_client_evidence(tmp_path: Path) -> None:
    eid = "e-rework"
    _seed_three_ac_project(tmp_path, eid)
    fde_writer.invalidate_evidence(tmp_path, eid, "ev-ac1-v1", invalidated_by="fde@local", reason="B2 重修作废")
    fde_store.save_evidence(
        tmp_path,
        fde_models.Evidence(
            evidence_id="ev-ac1-v2",
            engagement_id=eid,
            ac_ids=("AC-1",),
            kind="report",
            ref="reports/ev-ac1-v2.md",
            sha256="8" * 64,
            visibility="client",
        ),
    )
    rendered = handover_report.render_handover_report_html(tmp_path, eid)
    assert rendered["client_valid_evidence_count"] == 3
    assert rendered["client_invalidated_evidence_count"] == 1
    assert rendered["client_evidence_count"] == 4
    assert "当前有效 3 条 · 历史已作废 1 条 · 合计 4 条" in rendered["html"]
    verified = handover_report.verify_handover_report_html(rendered["html"])
    assert verified["verified"] is True


def test_d036_d041_d042_frontend_contracts() -> None:
    portal_app = (REPO_ROOT / "fde-portal" / "src" / "App.tsx").read_text(encoding="utf-8")
    portal_pages = (
        (REPO_ROOT / "fde-portal" / "src" / "portalPages.tsx").read_text(encoding="utf-8")
        + "\n"
        + (REPO_ROOT / "fde-portal" / "src" / "portalRoutePages.tsx").read_text(encoding="utf-8")
    )
    next_bar = (REPO_ROOT / "fde-ui" / "src" / "components" / "NextActionBar.tsx").read_text(encoding="utf-8")
    release_panel = (REPO_ROOT / "fde-ui" / "src" / "components" / "ReleasePanel.tsx").read_text(encoding="utf-8")
    overview_view = (REPO_ROOT / "fde-ui" / "src" / "views" / "OverviewView.tsx").read_text(encoding="utf-8")

    # D-041：Portal 弹窗不截断备注，且卡片回显 comment
    portal_combined = portal_app + "\n" + portal_pages
    assert ".slice(0, 80)" not in portal_combined
    assert "ac-comment-" in portal_combined
    # D-042：已决 AC 禁用按钮 + 概览红标已驳回 KPI
    assert "isDecided" in portal_combined
    assert "portal-metric-rejected" in portal_pages
    # D-036 / D-039 / D-040：FDE 控制台不假绿、展示客户驳回并带一键重修
    assert "client_ac_rejected" in next_bar
    assert "内部覆盖·待发" in next_bar
    assert "release-zero-client-evidence-warn" in release_panel
    assert "module-client-rejections" in overview_view
    assert "prepare-rework-btn-" in overview_view
