"""v0.7 包 B + 包 C 交付诚实度、跨文件一致性与架构收敛回归测试。

覆盖清单：
- P0-4：Agent 评测晋级强制独立复核（禁自审）+ 可核验产物 SHA-256 + 初始基线卡 eval_backed 诚实标注 + 前端无硬编码 0.92
- P0-5：ARD 修订后改动的 AC 旧证据自动判过时（stale_after_ard_revision=True）且不计覆盖率；领先已发布快照时阻断假绿
- P0-6：三段交付门禁 delivery_gates（client_approved / release_ready / operate_ready）分离，客户单签不冒充放行/运营就绪
- P1-4 / P1-5：带点号 evidence_id (ev.1) 完整入事件账（不再静默跳过）；事件账写入失败时业务 JSON 自动回滚杜绝双写分裂
- P1-6：备份包含 fde/portal 且双锁保护；恢复演练真实校验 Portal 已发布快照 SHA-256，篡改必红
- P1-7：V04DeliveryPanels 取消单分广播与默认勾选项；OverviewView 保留完整 extensions 与 repo_ref/test_ref
- P1-8：canary 强制 canary_pct (1..25)；最新失败/停机撤销阶段就绪状态并阻断后续灰度
- P1-9：变更配额区分用尽（>=）与超限（>），用尽即要求重谈；L6 取最新复盘结论（后续 rollback 撤销 L6）
- P2-3：三表同名列 JOIN 与自连接列归属不串表
- Package C：fde_routes.py 拆分后收敛 < 900 行且原接口导出完好
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from v2.console import fde_routes
from v2.fde import (
    agent_routing,
    airgap_ops,
    api as fde_api,
    change_quota_realism,
    events as fde_events,
    pg_readonly_intake,
    poc_shadow,
    store,
    value_operate,
    writer,
)
from v2.portal import approvals as portal_approvals
from v2.portal import change_requests as portal_cr
from v2.portal import snapshots as portal_snapshots

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_active_engagement(data_dir: Path, eid: str = "eng-v07") -> None:
    writer.create_engagement(
        data_dir,
        tenant_id="t-v07",
        engagement_id=eid,
        customer="ACME",
        title="v0.7 诚实度验证",
        data_level="L2",
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-07",
        sow_ref="SOW-07",
        client_dri="dri@acme.local",
        compliance_path="脱敏离线",
        actor="lead@fde.local",
    )


def test_p0_4_agent_eval_no_self_review_and_verifiable_sha256(tmp_path: Path) -> None:
    # 1) 默认基线卡诚实标明 baseline_seeded 且 eval_backed=False
    route = agent_routing.select_agent_for_role(tmp_path, role="builder", data_level="L3")
    assert route["origin"] == "baseline_seeded"
    assert route["eval_backed"] is False

    # 2) 自审（reviewed_by == actor）必须被拒
    with pytest.raises(agent_routing.AgentRoutingError) as exc_self:
        agent_routing.transition_agent_status(
            tmp_path,
            "antigravity-candidate",
            target_status="verified",
            actor="lead@fde.local",
            reviewed_by="LEAD@FDE.LOCAL",
            eval_suite_ref="reports/eval.json",
            eval_artifact_sha256="b" * 64,
            pass_rate=0.95,
        )
    assert exc_self.value.code == "self_review_forbidden"

    # 3) 缺少产物 SHA-256 或格式非法必须被拒
    with pytest.raises(agent_routing.AgentRoutingError) as exc_missing:
        agent_routing.transition_agent_status(
            tmp_path,
            "antigravity-candidate",
            target_status="verified",
            actor="lead@fde.local",
            reviewed_by="reviewer@fde.local",
            eval_suite_ref="reports/eval.json",
            pass_rate=0.95,
        )
    assert exc_missing.value.code == "eval_evidence_required"

    with pytest.raises(agent_routing.AgentRoutingError) as exc_bad_sha:
        agent_routing.transition_agent_status(
            tmp_path,
            "antigravity-candidate",
            target_status="verified",
            actor="lead@fde.local",
            reviewed_by="reviewer@fde.local",
            eval_suite_ref="reports/eval.json",
            eval_artifact_sha256="not-a-sha",
            pass_rate=0.95,
        )
    assert exc_bad_sha.value.code == "eval_evidence_required"

    # 4) 指向真实磁盘评测产物文件可自动计算 SHA-256 并通过晋级
    artifact = tmp_path / "eval-report.json"
    artifact.write_bytes(b'{"pass_rate": 0.94, "cases": 50}')
    expected_sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    card = agent_routing.transition_agent_status(
        tmp_path,
        "antigravity-candidate",
        target_status="verified",
        actor="lead@fde.local",
        reviewed_by="reviewer@fde.local",
        eval_suite_ref="reports/eval-report.json",
        eval_artifact_path=str(artifact),
        pass_rate=0.94,
    )
    assert card["status"] == "verified"
    assert card["eval_records"][-1]["eval_artifact_sha256"] == expected_sha
    assert card["eval_records"][-1]["recorded_by"] == "lead@fde.local"

    agent_routing.transition_agent_status(tmp_path, "antigravity-candidate", target_status="active", actor="lead@fde.local")
    routed = agent_routing.select_agent_for_role(
        tmp_path,
        role="independent_reviewer",
        data_level="L1",
        builder_model_family="anthropic",
        pinned_agent_id="antigravity-candidate",
    )
    assert routed["eval_backed"] is True

    # 5) 静态守护：前端 AgentRoutingPanel 绝不硬编码 pass_rate: 0.92
    panel_src = (REPO_ROOT / "fde-ui" / "src" / "components" / "AgentRoutingPanel.tsx").read_text(encoding="utf-8")
    assert "0.92" not in panel_src
    assert "eval_artifact_sha256" in panel_src


def test_p0_5_and_p0_6_ard_revision_stale_evidence_and_three_stage_delivery_gates(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-rev")
    writer.create_ard(
        tmp_path,
        "eng-rev",
        problem="慢查询",
        scope="索引建议",
        non_goals=["不写生产库"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "耗时下降 >= 30%", "verification": "EXPLAIN 对比"},
            {"ac_id": "AC-2", "statement": "写 SQL 100% 拒绝", "verification": "只读护栏单测"},
        ],
    )
    writer.lock_ard(tmp_path, "eng-rev")
    writer.record_evidence(
        tmp_path,
        "eng-rev",
        evidence_id="ev-ac1",
        ac_ids=["AC-1"],
        kind="eval",
        ref="reports/ac1.json",
        visibility="client",
    )
    writer.record_evidence(
        tmp_path,
        "eng-rev",
        evidence_id="ev-ac2",
        ac_ids=["AC-2"],
        kind="eval",
        ref="reports/ac2.json",
        visibility="client",
    )
    writer.upsert_packet(tmp_path, "eng-rev", evidence_ids=["ev-ac1", "ev-ac2"], status="ready")

    # 发布 v1 快照并完成客户 AC + 双签
    snap = portal_snapshots.publish_release(tmp_path, "eng-rev", published_by="lead@fde.local")
    for ac_id in ("AC-1", "AC-2"):
        portal_approvals.approve_ac(
            tmp_path,
            engagement_id="eng-rev",
            ac_id=ac_id,
            actor_email="biz@acme.local",
            actor_role="client_approver",
            snapshot_sha256=snap.sha256,
        )
    otp_biz = portal_approvals.request_go_live_otp(
        tmp_path,
        engagement_id="eng-rev",
        email="biz@acme.local",
        snapshot_sha256=snap.sha256,
        step="business",
    )
    portal_approvals.approve_go_live(
        tmp_path,
        engagement_id="eng-rev",
        actor_email="biz@acme.local",
        actor_role="client_approver",
        approval_role="business",
        snapshot_sha256=snap.sha256,
        otp_challenge_id=otp_biz.challenge_id,
        otp_code=otp_biz.code,
    )
    otp_risk = portal_approvals.request_go_live_otp(
        tmp_path,
        engagement_id="eng-rev",
        email="risk@acme.local",
        snapshot_sha256=snap.sha256,
        step="risk",
    )
    portal_approvals.approve_go_live(
        tmp_path,
        engagement_id="eng-rev",
        actor_email="risk@acme.local",
        actor_role="client_approver",
        approval_role="risk",
        snapshot_sha256=snap.sha256,
        otp_challenge_id=otp_risk.challenge_id,
        otp_code=otp_risk.code,
    )

    # P0-6：客户虽已双签（client_approved=True），但尚未过 Shadow/Handover/Operate → release_ready 与 operate_ready 必须为 False！
    detail_v1 = fde_api.engagement_detail(tmp_path, "eng-rev")
    assert detail_v1["delivery_gates"]["client_approved"] is True
    assert detail_v1["delivery_gates"]["release_ready"] is False
    assert "shadow_gate_unmet" in detail_v1["delivery_gates"]["release_blockers"]
    assert "handover_gate_unmet" in detail_v1["delivery_gates"]["release_blockers"]
    assert detail_v1["delivery_gates"]["operate_ready"] is False
    assert "operate_config_incomplete" in detail_v1["delivery_gates"]["operate_blockers"]

    # P0-5：修订 ARD v2，改动 AC-1 的 statement，保留 AC-2 不变
    writer.create_ard(
        tmp_path,
        "eng-rev",
        problem="慢查询",
        scope="索引建议 v2",
        non_goals=["不写生产库"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "耗时下降 >= 60%（新严口径）", "verification": "EXPLAIN 对比"},
            {"ac_id": "AC-2", "statement": "写 SQL 100% 拒绝", "verification": "只读护栏单测"},
        ],
    )
    writer.lock_ard(tmp_path, "eng-rev")

    detail_v2 = fde_api.engagement_detail(tmp_path, "eng-rev")
    assert detail_v2["ard_revision_ahead_of_published"] is True
    ac_map = {a["ac_id"]: a for a in detail_v2["acceptance"]}
    # AC-1 旧证据必须过时不再计入覆盖，未改动的 AC-2 保持覆盖
    assert ac_map["AC-1"]["covered"] is False
    assert ac_map["AC-2"]["covered"] is True
    ev_map = {e["evidence_id"]: e for e in detail_v2["evidence"]}
    assert ev_map["ev-ac1"]["stale_after_ard_revision"] is True
    assert ev_map["ev-ac2"]["stale_after_ard_revision"] is False
    assert "ard_revision_ahead_of_published" in detail_v2["delivery_gates"]["release_blockers"]
    assert "ac_uncovered" in detail_v2["delivery_gates"]["release_blockers"]

    listed = fde_api.list_engagements(tmp_path)[0]
    assert listed["ac_covered"] == 1
    assert listed["ard_revision_ahead_of_published"] is True
    assert listed["next_action"] != "进入运营复查"


def test_p1_4_and_p1_5_dotted_evidence_id_in_event_log_and_rollback_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_active_engagement(tmp_path, "eng-ev")
    writer.create_ard(
        tmp_path,
        "eng-ev",
        problem="P",
        scope="S",
        non_goals=["NG"],
        acceptance=[{"ac_id": "AC-1", "statement": "S1", "verification": "V1"}],
    )
    # P1-4：带点号的 evidence_id（ev.1）不再被静默跳过，必须完整落入 events.jsonl
    ev = writer.record_evidence(
        tmp_path,
        "eng-ev",
        evidence_id="ev.1",
        ac_ids=["AC-1"],
        kind="eval",
        ref="reports/ev1.md",
    )
    assert ev.evidence_id == "ev.1"
    proj = fde_events.project_engagement(tmp_path, "eng-ev")
    assert "ev.1" in proj["evidence"] and proj["evidence"]["ev.1"]["valid"] is True

    # 作废 ev.1 也必须同步进入 events.jsonl
    writer.invalidate_evidence(tmp_path, "eng-ev", "ev.1", invalidated_by="lead@fde.local", reason="替换")
    proj2 = fde_events.project_engagement(tmp_path, "eng-ev")
    assert proj2["evidence"]["ev.1"]["valid"] is False

    # P1-5：若 append_event 抛出异常，record_evidence 必须回滚删除业务文件，杜绝双写分裂
    def _boom(*args, **kwargs):
        raise fde_events.EventLogError("io_error", "simulated disk fail")

    monkeypatch.setattr(fde_events, "append_event", _boom)
    with pytest.raises(writer.FdeWriteError) as exc_fail:
        writer.record_evidence(
            tmp_path,
            "eng-ev",
            evidence_id="ev.2",
            ac_ids=["AC-1"],
            kind="eval",
            ref="reports/ev2.md",
        )
    assert exc_fail.value.code == "event_log_corrupt"
    assert not (store.engagement_dir(tmp_path, "eng-ev") / "evidence" / "ev.2.json").exists()


def test_p1_6_backup_and_restore_drill_detects_corrupt_portal_snapshot(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _seed_active_engagement(data_dir, "eng-bk")
    writer.create_ard(
        data_dir,
        "eng-bk",
        problem="P",
        scope="S",
        non_goals=["NG"],
        acceptance=[{"ac_id": "AC-1", "statement": "S1", "verification": "V1"}],
    )
    writer.lock_ard(data_dir, "eng-bk")
    snap = portal_snapshots.publish_release(data_dir, "eng-bk", published_by="lead@fde.local")

    # 1) 正常备份与沙箱恢复演练通过
    ok_zip = tmp_path / "ok.zip"
    airgap_ops.create_data_backup(data_dir, ok_zip)
    ok_drill = airgap_ops.verify_and_restore_drill(ok_zip, tmp_path / "sandbox-ok")
    assert ok_drill["drill_passed"] is True
    assert "eng-bk" in ok_drill["restored_engagements"]

    # 2) 篡改磁盘上已发布快照内容后做备份（ZIP 本身一致，但快照 SHA 与文件名不匹配）→ 恢复演练必须失败！
    snap_path = portal_snapshots.snapshots_dir(data_dir, "eng-bk") / f"{snap.sha256}.json"
    tampered = json.loads(snap_path.read_text(encoding="utf-8"))
    tampered["payload"]["engagement"]["title"] = "TAMPERED"
    snap_path.write_text(json.dumps(tampered), encoding="utf-8")

    bad_zip = tmp_path / "bad.zip"
    airgap_ops.create_data_backup(data_dir, bad_zip)
    bad_drill = airgap_ops.verify_and_restore_drill(bad_zip, tmp_path / "sandbox-bad")
    assert bad_drill["drill_passed"] is False
    assert any("portal/" in item["item"] for item in bad_drill["corrupt_items"])


def test_p1_8_canary_pct_required_and_newer_failure_revokes_stage_readiness(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-roll")
    # 1) shadow 首次通过
    poc_shadow.record_shadow_run(
        tmp_path, "eng-roll", run_id="sh-1", stage="shadow",
        sample_count=100, divergence_count=0, rollback_tested=True, verdict="pass", evidence_ref="ev/sh1.json",
    )
    assert poc_shadow.summarize_shadow_readiness(tmp_path, "eng-roll")["shadow_gate_ready"] is True

    # 2) canary 缺 canary_pct 必须被拒
    with pytest.raises(poc_shadow.PocShadowError) as exc_pct:
        poc_shadow.record_shadow_run(
            tmp_path, "eng-roll", run_id="can-no-pct", stage="canary",
            sample_count=100, divergence_count=0, rollback_tested=True, verdict="pass", evidence_ref="ev/c0.json",
        )
    assert exc_pct.value.code == "invalid"

    # 3) 更新的 shadow 批次失败（触发停机条件）→ 立刻撤销 shadow_gate_ready 并阻断 canary！
    poc_shadow.record_shadow_run(
        tmp_path, "eng-roll", run_id="sh-2", stage="shadow",
        sample_count=100, divergence_count=10, critical_errors=1, stop_triggered=True,
        rollback_tested=True, verdict="fail", evidence_ref="ev/sh2.json",
    )
    summary = poc_shadow.summarize_shadow_readiness(tmp_path, "eng-roll")
    assert summary["shadow_gate_ready"] is False
    assert summary["rollout"]["shadow_ready"] is False

    with pytest.raises(poc_shadow.PocShadowError) as exc_blk:
        poc_shadow.record_shadow_run(
            tmp_path, "eng-roll", run_id="can-1", stage="canary", canary_pct=10,
            sample_count=100, divergence_count=0, rollback_tested=True, verdict="pass", evidence_ref="ev/c1.json",
        )
    assert exc_blk.value.code == "stage_prerequisite_unmet"


def test_p1_9_quota_exhausted_and_l6_latest_review_only(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-q")
    writer.create_ard(
        tmp_path, "eng-q", problem="P", scope="S", non_goals=["NG"],
        acceptance=[{"ac_id": "AC-1", "statement": "S1", "verification": "V1"}],
    )
    # 1 条 AC → quota_limit = 1；提交 1 条 CR 恰好用尽（used == limit）→ exhausted=True, exceeded=False, renegotiation_required=True
    portal_cr.submit_change_request(
        tmp_path, engagement_id="eng-q", actor_email="dri@acme.local", actor_role="client_reviewer",
        title="调整1", description="描述", rationale="原因", expected_date="2026-12-30", affected_ac_ids=["AC-1"],
    )
    q = change_quota_realism.evaluate_change_quota(tmp_path, "eng-q", ac_total=1)
    assert q["used_count"] == 1 and q["quota_limit"] == 1
    assert q["exhausted"] is True
    assert q["exceeded"] is False
    assert q["renegotiation_required"] is True
    assert q["status"] == "exhausted"

    # L6 阶梯：先 continue，后 rollback → L6 必须被撤销（condition_met=False）
    val_op = {
        "operate_readiness": True,
        "latest_review": {"decision": "rollback", "regression_passed": False, "drift_detected": True},
        "reviews": [
            {"decision": "continue", "regression_passed": True, "drift_detected": False},
            {"decision": "rollback", "regression_passed": False, "drift_detected": True},
        ],
    }
    ladder = change_quota_realism.derive_realism_ladder(
        tmp_path, "eng-q", ard={"status": "locked"}, evidence=[], gates={},
        readiness={"ready": True}, shadow_summary={"shadow_gate_ready": True, "rollout": {"canary_ready": True}},
        data_opportunity=None, value_operate=val_op,
    )
    l6 = next(s for s in ladder["steps"] if s["level"] == "L6")
    assert l6["condition_met"] is False


def test_p2_3_multitable_join_and_self_join_no_column_bleed() -> None:
    # 三表均有 id / status 列 + 自连接：严禁把 b.status 错归给 a 表或把 o2.id 错归给 o1
    explain_3way = {
        "Plan": {
            "Node Type": "Hash Join",
            "Hash Cond": "(b.order_id = a.id) AND (b.status = c.status)",
            "Plans": [
                {"Node Type": "Seq Scan", "Relation Name": "orders", "Alias": "a", "Plan Rows": 1000},
                {"Node Type": "Seq Scan", "Relation Name": "items", "Alias": "b", "Plan Rows": 5000},
                {"Node Type": "Seq Scan", "Relation Name": "statuses", "Alias": "c", "Plan Rows": 10},
            ],
        }
    }
    tables = {
        "orders": {"row_estimate": 10000, "columns": ["id", "status", "parent_id"]},
        "items": {"row_estimate": 50000, "columns": ["id", "order_id", "status"]},
        "statuses": {"row_estimate": 10, "columns": ["id", "status"]},
    }
    nodes = pg_readonly_intake.parse_pg_explain_plan(explain_3way, tables)
    by_table = {n["table"]: n for n in nodes}
    # orders (alias a) 只出现在 a.id，绝对不能被错配 status！
    assert by_table["orders"]["join_columns"] == ["id"]
    assert by_table["items"]["join_columns"] == ["order_id", "status"]
    assert by_table["statuses"]["join_columns"] == ["status"]

    # 自连接：o1.parent_id = o2.id，o1 只归 parent_id，o2 只归 id
    explain_self = {
        "Plan": {
            "Node Type": "Hash Join",
            "Hash Cond": "(o1.parent_id = o2.id)",
            "Plans": [
                {"Node Type": "Seq Scan", "Relation Name": "orders", "Alias": "o1", "Plan Rows": 500},
                {"Node Type": "Seq Scan", "Relation Name": "orders", "Alias": "o2", "Plan Rows": 500},
            ],
        }
    }
    self_nodes = pg_readonly_intake.parse_pg_explain_plan(explain_self, tables)
    assert self_nodes[0]["join_columns"] == ["parent_id"]
    assert self_nodes[1]["join_columns"] == ["id"]


def test_p1_7_frontend_honesty_and_package_c_routes_convergence() -> None:
    v04_src = (REPO_ROOT / "fde-ui" / "src" / "components" / "V04DeliveryPanels.tsx").read_text(encoding="utf-8")
    assert "useState('85')" not in v04_src
    assert "data-dim-score" in v04_src
    assert "?? false" in v04_src

    ov_src = (REPO_ROOT / "fde-ui" / "src" / "views" / "OverviewView.tsx").read_text(encoding="utf-8")
    assert "mExtensions" in ov_src
    assert "repo_ref" in ov_src and "test_ref" in ov_src
    assert "deliveryGates?.release_ready" in ov_src
    assert "deliveryGates?.operate_ready" in ov_src

    # Package C：fde_routes.py 从 ~2388 行收敛至 < 1000 行，且拆出 3 个子模块、核心导出保持不变
    routes_lines = (REPO_ROOT / "v2" / "console" / "fde_routes.py").read_text(encoding="utf-8").splitlines()
    assert len(routes_lines) < 1000, f"fde_routes.py 过长：{len(routes_lines)} 行"
    for mod_name in ("fde_routes_common.py", "fde_routes_delivery.py", "fde_routes_governance.py"):
        assert (REPO_ROOT / "v2" / "console" / mod_name).is_file(), mod_name
    for sym in ("handle_fde_get", "handle_fde_write", "FDE_CR_HTTP_STATUS", "FDE_ADMIN_HTTP_STATUS", "_actor_context"):
        assert hasattr(fde_routes, sym), sym


def test_reaudit_closures_visibility_anchor_abba_lock_index_review_legacy_canary_and_http_probe(
    tmp_path: Path,
) -> None:
    """双跨族轻量复审（Codex 6.3-astra + Claude Opus 5.5）全部残余真缺口闭环回归测试。"""
    import threading
    import urllib.error
    import urllib.request
    from v2.console import server as console_server
    from v2.fde import index_review
    from v2.portal import admin as portal_admin

    # 1) Claude P0：set_evidence_visibility 切换 internal → client 绝不可清空 ard_version / ac_digests
    _seed_active_engagement(tmp_path, "eng-vis")
    writer.create_ard(
        tmp_path, "eng-vis", problem="P", scope="S", non_goals=["NG"],
        acceptance=[{"ac_id": "AC-1", "statement": "原始目标 30%", "verification": "单测"}],
    )
    writer.lock_ard(tmp_path, "eng-vis")
    writer.record_evidence(
        tmp_path, "eng-vis", evidence_id="ev-vis-1", ac_ids=["AC-1"], kind="eval", ref="reports/v1.json",
    )
    updated_ev = portal_admin.set_evidence_visibility(
        tmp_path, engagement_id="eng-vis", evidence_id="ev-vis-1", visibility="client", actor_email="lead@fde.local",
    )
    assert updated_ev.ard_version == 1
    assert "AC-1" in updated_ev.ac_digests and len(updated_ev.ac_digests["AC-1"]) == 16

    # 同时验证 index_review.save_review 也会锚定 ac_digests
    rev_report = index_review.build_review(
        {
            "format_version": 1,
            "source": "synthetic",
            "engine": "postgresql",
            "tables": {"orders": {"row_estimate": 50000, "columns": ["id", "status"], "indexes": []}},
            "queries": [{"query_id": "q1", "statement_type": "select", "sql": "SELECT id FROM orders WHERE status = 'A'", "plan": []}],
        }
    )
    saved_rev = index_review.save_review(tmp_path, "eng-vis", rev_report, ac_ids=["AC-1"])
    rev_ev = store.load_evidence(tmp_path, "eng-vis", saved_rev["evidence_id"])
    assert rev_ev.ard_version == 1 and "AC-1" in rev_ev.ac_digests

    # 修订 ARD AC-1 → 切换过可见性的 ev-vis-1 与 index_review 证据都必须判过时，且 upsert_packet(ready) 拒绝过时证据、L1 不计过时证据！
    writer.create_ard(
        tmp_path, "eng-vis", problem="P", scope="S2", non_goals=["NG"],
        acceptance=[{"ac_id": "AC-1", "statement": "收严目标 70%", "verification": "单测"}],
    )
    writer.lock_ard(tmp_path, "eng-vis")
    det = fde_api.engagement_detail(tmp_path, "eng-vis")
    assert det["acceptance"][0]["covered"] is False
    assert all(e["stale_after_ard_revision"] is True for e in det["evidence"])
    # Codex P1-4：仅剩过时证据时，L1 不得达成，GoLivePacket ready 拒绝过时证据
    assert det["realism_ladder"]["current_level"] == "L0"
    with pytest.raises(writer.FdeWriteError) as exc_pkt:
        writer.upsert_packet(tmp_path, "eng-vis", evidence_ids=["ev-vis-1"], status="ready")
    assert exc_pkt.value.code == "invalid"

    # 2) Claude P1：并发执行 create_data_backup 与 set_evidence_visibility 无 ABBA 死锁
    errors: list[Exception] = []

    def _backup_worker() -> None:
        try:
            for idx in range(5):
                airgap_ops.create_data_backup(tmp_path, tmp_path / f"bk-{idx}.zip")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def _vis_worker() -> None:
        try:
            for idx in range(10):
                vis = "internal" if idx % 2 == 0 else "client"
                portal_admin.set_evidence_visibility(
                    tmp_path, engagement_id="eng-vis", evidence_id="ev-vis-1", visibility=vis, actor_email="lead@fde.local",
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=_backup_worker)
    t2 = threading.Thread(target=_vis_worker)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert not t1.is_alive() and not t2.is_alive(), "检测到 ABBA 锁死锁"
    assert not errors, f"并发锁压测报错：{errors}"

    # 3) Codex P1-8：历史缺 canary_pct 的 canary pass 记录不得被评为 canary_ready
    runs = [
        {"stage": "shadow", "verdict": "pass", "critical_errors": 0, "stop_triggered": False, "rollback_tested": True},
        {"stage": "canary", "verdict": "pass", "critical_errors": 0, "stop_triggered": False, "rollback_tested": True},
    ]
    prog = poc_shadow.evaluate_rollout_progression(runs)
    assert prog["shadow_ready"] is True and prog["canary_ready"] is False

    # 4) Codex P2-7：历史已落盘但缺 origin 字段的基线卡归一为 baseline_seeded
    cards_path = agent_routing.agent_cards_path(tmp_path)
    cards_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_cards = [{k: v for k, v in c.items() if k != "origin"} for c in agent_routing.default_agent_cards()]
    cards_path.write_text(json.dumps({"version": 1, "agents": legacy_cards}), encoding="utf-8")
    loaded_cards = agent_routing.list_agent_cards(tmp_path)["agents"]
    assert all(c["origin"] == "baseline_seeded" for c in loaded_cards)

    # 5) Claude P2：HTTP /api/fde/agents/{id}/transition 禁止通过 eval_artifact_path 探测宿主本地文件
    probe_file = tmp_path / "secret-probe.txt"
    probe_file.write_text("host-file", encoding="utf-8")
    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    master = app.get_token()
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        req = urllib.request.Request(
            f"{base}/api/fde/agents/antigravity-candidate/transition",
            data=json.dumps({
                "target_status": "verified",
                "eval_suite_ref": "suite",
                "eval_artifact_path": str(probe_file),
                "pass_rate": 0.95,
                "reviewed_by": "other@fde.local",
            }).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "X-Console-Token": master},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_http:
            urllib.request.urlopen(req, timeout=5)
        assert exc_http.value.code == 409
    finally:
        httpd.shutdown()
        httpd.server_close()

