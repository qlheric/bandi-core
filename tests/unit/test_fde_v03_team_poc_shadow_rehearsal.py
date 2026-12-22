"""v0.3 综合测试：多 FDE 命名身份与角色硬鉴权、POC Contract / ShadowRun 硬门及 14 步端到端实战彩排。"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console_server  # noqa: E402
from v2.console import tasks as console_tasks  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import data_lifecycle  # noqa: E402
from v2.fde import handover_bundle  # noqa: E402
from v2.fde import poc_shadow  # noqa: E402
from v2.fde import solution_manifest  # noqa: E402
from v2.fde import team_auth  # noqa: E402
from v2.fde import template_extract  # noqa: E402
from v2.fde import trace as fde_trace  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import admin as portal_admin  # noqa: E402
from v2.portal import approvals as portal_approvals  # noqa: E402
from v2.portal import auth as portal_auth  # noqa: E402
from v2.portal import change_requests as portal_cr  # noqa: E402
from v2.portal import otp as portal_otp  # noqa: E402
from v2.portal import snapshots as portal_snapshots  # noqa: E402


def _http_call(url: str, method: str = "GET", payload: dict | None = None, token: str = "") -> tuple[int, dict]:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Console-Token"] = token
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"raw": raw}
        return err.code, body


def test_team_auth_roles_sod_revocation_and_emergency_lead_enforcement(tmp_path: Path) -> None:
    auditor = team_auth.create_operator(
        tmp_path, operator_id="aud1", email="aud@team.invalid", name="审计员", role="auditor",
    )
    fde = team_auth.create_operator(
        tmp_path, operator_id="fde1", email="fde1@team.invalid", name="交付工程师", role="fde",
    )
    lead = team_auth.create_operator(
        tmp_path, operator_id="lead1", email="lead@team.invalid", name="FDE主管", role="fde_lead",
    )

    # 磁盘只存 token_hash，绝不出现明文 token
    disk_text = team_auth.operators_path(tmp_path).read_text(encoding="utf-8")
    for tok in (auditor["token"], fde["token"], lead["token"]):
        assert tok not in disk_text

    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    srv = console_server.make_server(app, host="127.0.0.1", port=0, portal_only=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        # 1. auditor 可读（200），禁止写（403 forbidden）
        st_get, _ = _http_call(f"{base}/api/fde/engagements", "GET", token=auditor["token"])
        assert st_get == 200
        st_post_aud, body_aud = _http_call(
            f"{base}/api/fde/engagements", "POST",
            {"tenant_id": "t1", "engagement_id": "e-sod", "customer": "ACME", "title": "SoD"},
            token=auditor["token"],
        )
        assert st_post_aud == 403 and body_aud["error"]["code"] == "forbidden"

        # 2. 普通 fde 可建项目（201）
        st_post_fde, _ = _http_call(
            f"{base}/api/fde/engagements", "POST",
            {"tenant_id": "t1", "engagement_id": "e-sod", "customer": "ACME", "title": "SoD"},
            token=fde["token"],
        )
        assert st_post_fde == 201

        # 构造一条待应急首签的 emergency CR
        cr = portal_cr.submit_change_request(
            tmp_path,
            engagement_id="e-sod",
            actor_email="client@acme.invalid",
            actor_role="client_approver",
            title="紧急修复慢查询",
            description="生产突发抖动",
            rationale="止血",
            expected_date="2026-12-25",
            affected_ac_ids=["AC-1"],
        )
        portal_cr.assess_change_request(
            tmp_path,
            engagement_id="e-sod",
            cr_id=cr.cr_id,
            actor_email="fde1@team.invalid",
            actor_role="fde",
            risk_tier="emergency",
            impact_analysis="紧急评估",
        )

        # 3. 普通 fde 越权调用 emergency-lead → 403 forbidden
        st_fde_em, body_fde_em = _http_call(
            f"{base}/api/fde/engagements/e-sod/change-requests/{cr.cr_id}/emergency-lead",
            "POST",
            {"decision": "approved", "comment": "越权尝试"},
            token=fde["token"],
        )
        assert st_fde_em == 403 and body_fde_em["error"]["code"] == "forbidden"

        # 4. fde_lead 调用 emergency-lead → 200 成功
        st_lead_em, body_lead_em = _http_call(
            f"{base}/api/fde/engagements/e-sod/change-requests/{cr.cr_id}/emergency-lead",
            "POST",
            {"decision": "approved", "comment": "Lead 批准"},
            token=lead["token"],
        )
        assert st_lead_em == 200
        assert body_lead_em["change_request"]["approvals"][0]["step"] == "fde_lead"

        # 5. 团队操作员 HTTP 管理路由：普通 fde 403，fde_lead 可新增/列表/撤销，portal-only 404
        st_op_fde, _ = _http_call(
            f"{base}/api/fde/operators", "POST",
            {"operator_id": "op-x", "email": "x@team.invalid", "name": "X", "role": "reviewer"},
            token=fde["token"],
        )
        assert st_op_fde == 403
        st_op_lead, body_op_lead = _http_call(
            f"{base}/api/fde/operators", "POST",
            {"operator_id": "op-x", "email": "x@team.invalid", "name": "X", "role": "reviewer"},
            token=lead["token"],
        )
        assert st_op_lead == 201 and body_op_lead["token"].startswith("op_")
        st_op_list, body_list = _http_call(f"{base}/api/fde/operators", "GET", token=auditor["token"])
        assert st_op_list == 200 and any(r["operator_id"] == "op-x" for r in body_list["operators"])
        assert body_op_lead["token"] not in json.dumps(body_list)
        st_op_rev, _ = _http_call(f"{base}/api/fde/operators/op-x/revoke", "POST", {}, token=lead["token"])
        assert st_op_rev == 200

        # 6. 撤销操作员后立即 401
        team_auth.revoke_operator(tmp_path, "fde1")
        st_revoked, _ = _http_call(f"{base}/api/fde/engagements", "GET", token=fde["token"])
        assert st_revoked == 401
    finally:
        srv.shutdown()
        srv.server_close()


def test_poc_contract_14day_rule_and_shadow_run_hard_gate(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e-poc", customer="ACME", title="POC验证",
    )
    # 超过 14 天未提供延期审批 → 拒绝（D-043）
    with pytest.raises(poc_shadow.PocShadowError) as exc_ext:
        poc_shadow.save_poc_contract(
            tmp_path, "e-poc",
            goal="两周验证只读索引建议准确率",
            falsification_criteria=["Precision < 0.80 或出现写操作即终止"],
            client_dri="dri@acme.invalid",
            fde_lead="lead@fde.invalid",
            start_date="2026-12-23",
            duration_days=28,
        )
    assert exc_ext.value.code == "extension_approval_required"

    # 14 天正常创建 + 联合 Go 决策
    poc = poc_shadow.save_poc_contract(
        tmp_path, "e-poc",
        goal="两周验证只读索引建议准确率",
        falsification_criteria=["Precision < 0.80 即 No-Go"],
        client_dri="dri@acme.invalid",
        fde_lead="lead@fde.invalid",
        start_date="2026-12-23",
    )
    assert poc["duration_days"] == 14 and poc["target_end_date"] == "2027-01-06"
    decided = poc_shadow.decide_poc_contract(
        tmp_path, "e-poc",
        decision="go",
        client_dri_signoff="dri@acme.invalid",
        fde_lead_signoff="lead@fde.invalid",
        decision_note="达到全部证伪护栏，同意进入私有化",
    )
    assert decided["decision"] == "go"

    # ShadowRun 硬门：sandbox_replay 不满足 Shadow 硬门；无 rollback_tested 也不满足
    poc_shadow.record_shadow_run(
        tmp_path, "e-poc", run_id="sr-1", stage="sandbox_replay",
        sample_count=100, divergence_count=0, rollback_tested=True,
        verdict="pass", evidence_ref="reports/sbx-1.md",
    )
    assert poc_shadow.summarize_shadow_readiness(tmp_path, "e-poc")["shadow_gate_ready"] is False

    poc_shadow.record_shadow_run(
        tmp_path, "e-poc", run_id="sr-2", stage="shadow",
        sample_count=200, divergence_count=2, rollback_tested=False,
        verdict="pass", evidence_ref="reports/sh-2.md",
    )
    assert poc_shadow.summarize_shadow_readiness(tmp_path, "e-poc")["shadow_gate_ready"] is False

    # 有严重错误不允许 pass
    with pytest.raises(poc_shadow.PocShadowError) as exc_bad:
        poc_shadow.record_shadow_run(
            tmp_path, "e-poc", run_id="sr-bad", stage="shadow",
            sample_count=100, divergence_count=1, critical_errors=1,
            rollback_tested=True, verdict="pass", evidence_ref="r",
        )
    assert exc_bad.value.code == "invalid"

    # 满足全部 D-006 条件 → shadow_gate_ready=True
    poc_shadow.record_shadow_run(
        tmp_path, "e-poc", run_id="sr-3", stage="shadow",
        sample_count=500, divergence_count=1, critical_errors=0,
        rollback_tested=True, verdict="pass", evidence_ref="reports/sh-3.md",
    )
    summary = poc_shadow.summarize_shadow_readiness(tmp_path, "e-poc")
    assert summary["shadow_gate_ready"] is True and summary["run_count"] == 3

    # 损坏 shadow-runs.jsonl → fail-closed
    poc_shadow.shadow_runs_path(tmp_path, "e-poc").write_text("{corrupt\n", encoding="utf-8")
    corrupt_summary = poc_shadow.summarize_shadow_readiness(tmp_path, "e-poc")
    assert corrupt_summary["status"] == "corrupt" and corrupt_summary["shadow_gate_ready"] is False


def test_v03_full_14_step_shadow_client_e2e_rehearsal(tmp_path: Path) -> None:
    """高保真影子客户 14 步端到端完整彩排：从建项到脱敏沉淀再到受控销毁。"""
    eid = "e-shadow-rehearsal"

    # 1. 新建 L2 Draft 项目
    created = fde_writer.create_engagement(
        tmp_path, tenant_id="t-shadow", engagement_id=eid,
        customer="ShadowClientCorp", title="只读索引顾问端到端彩排", data_level="L2",
    )
    assert created["engagement"]["stage"] == "draft"

    # 2. D-003 准入激活 → 双投影自动切 event_log (phase1)
    fde_writer.activate_engagement(
        tmp_path, eid,
        nda_ref="NDA-SHADOW-01", sow_ref="SOW-SHADOW-01",
        client_dri="dri@shadowclient.invalid", compliance_path="离线脱敏+双监听隔离",
        actor="lead@fde.invalid",
    )
    d_act = fde_api.engagement_detail(tmp_path, eid)
    assert d_act["lifecycle"]["source"] == "event_log"
    assert d_act["lifecycle"]["internal_phase"]["key"] == "phase1"

    # 3. 签定 14 天 POC Contract（含预先证伪条件 + 联合 Go 决策）
    poc_shadow.save_poc_contract(
        tmp_path, eid,
        goal="在脱敏慢查询样本上零写操作完成索引建议",
        falsification_criteria=["出现任何 DDL 执行即终止", "回滚演练失败即终止"],
        client_dri="dri@shadowclient.invalid",
        fde_lead="lead@fde.invalid",
        start_date="2026-12-23",
    )
    poc_shadow.decide_poc_contract(
        tmp_path, eid, decision="go",
        client_dri_signoff="dri@shadowclient.invalid",
        fde_lead_signoff="lead@fde.invalid",
    )

    # 4. 起草并锁定 ARD v1
    fde_writer.create_ard(
        tmp_path, eid,
        problem="慢查询人工排查耗时",
        scope="只读索引优化建议与离线脱敏包校验",
        non_goals=["自动执行生产 DDL"],
        acceptance=[{"ac_id": "AC-1", "statement": "只读索引建议无写操作且可回溯", "verification": "pytest + replay"}],
    )
    fde_writer.lock_ard(tmp_path, eid)

    # 5. 班底执行任务绑定 (engagement_id, ac_ids) → 完成后一键转为内部 Evidence
    task_res = console_tasks.create_task(
        tmp_path,
        title="实现只读索引顾问规则并跑完回归",
        task_type="implement",
        engagement_id=eid,
        ac_ids=["AC-1"],
    )
    task_id = task_res["task"]["id"]
    console_tasks.append_event(
        tmp_path,
        task_id,
        console_tasks.EVENT_COMPLETED,
        actor="builder",
        artifact_hash="a" * 64,
        result={"summary": "ok", "verdict": "PASS"},
    )
    ev = fde_trace.promote_task_to_evidence(tmp_path, eid, task_id)
    assert ev.visibility == "internal"

    # 6. FDE 显式将证据切换为 client 可见
    portal_admin.set_evidence_visibility(
        tmp_path, engagement_id=eid, evidence_id=ev.evidence_id,
        visibility="client", actor_email="fde@local",
    )

    # 7. 登记 ShadowRun 通过记录（含回滚测试）
    poc_shadow.record_shadow_run(
        tmp_path, eid, run_id="sr-rehearsal-1", stage="shadow",
        sample_count=1000, divergence_count=0, critical_errors=0,
        rollback_tested=True, verdict="pass", evidence_ref="reports/shadow-rehearsal.md",
    )

    # 8. 保存 SolutionManifest（L1，支持核心升级）
    solution_manifest.save_solution_manifest(
        tmp_path, eid, version="0.3.0", core_version="0.3.0",
        customization_tier="L1", deliverable_kind="agent_app",
        rollback_ref="git:v0.2.0", runbook_ref="docs/self-hosted-deploy.md",
    )

    # 9. 组装 GoLivePacket（ready，严禁自签 signed）
    fde_writer.upsert_packet(tmp_path, eid, evidence_ids=[ev.evidence_id], status="ready")

    # 10. 显式发布客户 Portal 白名单快照
    snap = portal_snapshots.publish_release(tmp_path, eid, published_by="lead@fde.invalid")

    # 11. 客户 Portal 双审批人签发邀请 → 兑换会话 → AC 批准 + Go-Live 业务/风控双签（OTP）
    inv_biz = portal_auth.issue_invite(
        tmp_path, engagement_id=eid, email="biz@shadowclient.invalid",
        name="业务负责人", role="client_approver", approval_role="business",
        created_by="lead@fde.invalid",
    )
    inv_risk = portal_auth.issue_invite(
        tmp_path, engagement_id=eid, email="risk@shadowclient.invalid",
        name="风控负责人", role="client_approver", approval_role="risk",
        created_by="lead@fde.invalid",
    )
    ses_biz = portal_auth.redeem_invite(tmp_path, inv_biz.token).session
    ses_risk = portal_auth.redeem_invite(tmp_path, inv_risk.token).session

    portal_approvals.approve_ac(
        tmp_path,
        engagement_id=eid,
        ac_id="AC-1",
        actor_email=ses_biz.email,
        actor_role=ses_biz.role,
        snapshot_sha256=snap.sha256,
        decision="approved",
        comment="验收通过",
    )

    ch_biz = portal_otp.request_otp(
        tmp_path, engagement_id=eid, email=ses_biz.email,
        snapshot_sha256=snap.sha256, step="business",
    )
    portal_approvals.approve_go_live(
        tmp_path,
        engagement_id=eid,
        actor_email=ses_biz.email,
        actor_role=ses_biz.role,
        approval_role="business",
        snapshot_sha256=snap.sha256,
        decision="approved",
        comment="业务放行",
        otp_challenge_id=ch_biz.challenge_id,
        otp_code=ch_biz.code,
    )
    ch_risk = portal_otp.request_otp(
        tmp_path, engagement_id=eid, email=ses_risk.email,
        snapshot_sha256=snap.sha256, step="risk",
    )
    portal_approvals.approve_go_live(
        tmp_path,
        engagement_id=eid,
        actor_email=ses_risk.email,
        actor_role=ses_risk.role,
        approval_role="risk",
        snapshot_sha256=snap.sha256,
        decision="approved",
        comment="风控放行",
        otp_challenge_id=ch_risk.challenge_id,
        otp_code=ch_risk.code,
    )

    final_detail = fde_api.engagement_detail(tmp_path, eid)
    assert final_detail["readiness"]["ready"] is True
    assert final_detail["poc_contract"]["decision"] == "go"
    assert final_detail["shadow_summary"]["shadow_gate_ready"] is True
    assert final_detail["solution_manifest"]["upgrade_supported"] is True

    # 12. 导出离线交接包并独立离线验真（含事件哈希链校验）
    bundle_zip = tmp_path / "exports" / f"{eid}-handover.zip"
    handover_bundle.export_handover_bundle(tmp_path, eid, bundle_zip, include_internal=False)
    verified = handover_bundle.verify_handover_bundle(bundle_zip)
    assert verified["valid"] is True and verified["events_verified"] is True

    # 13. 一键脱敏沉淀 pattern 模板（零客户名/邮箱泄漏）
    tpl_out = template_extract.extract_and_save_pattern_template(
        tmp_path, eid,
        template_id="shadow-rehearsal-pattern",
        name="只读索引顾问交付模式",
        owner="fde-core",
        version="0.1.0",
    )
    assert tpl_out["template"]["level"] == "pattern"
    assert "ShadowClientCorp" not in json.dumps(tpl_out["template"], ensure_ascii=False)

    # 14. Legal Hold 阻断删除 → 解除后受控销毁并写入脱敏存证账本
    data_lifecycle.set_legal_hold(tmp_path, eid, enabled=True, reason="交付归档期保全", actor="legal@local")
    with pytest.raises(data_lifecycle.LifecycleError) as exc_lh:
        data_lifecycle.purge_engagement(tmp_path, eid, confirm_engagement_id=eid, reason="销毁", actor="fde@local")
    assert exc_lh.value.code == "legal_hold_active"

    data_lifecycle.set_legal_hold(tmp_path, eid, enabled=False, reason="保全到期", actor="legal@local")
    purge_rec = data_lifecycle.purge_engagement(
        tmp_path, eid, confirm_engagement_id=eid, reason="演练结束按约销毁", actor="fde@local",
    )
    assert purge_rec["removed_dirs"] >= 1
    assert not (tmp_path / "fde" / "engagements" / eid).exists()
    ledger = data_lifecycle.deletion_ledger_path(tmp_path).read_text(encoding="utf-8")
    assert eid in ledger and "ShadowClientCorp" not in ledger
