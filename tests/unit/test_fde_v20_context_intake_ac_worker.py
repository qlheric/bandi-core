"""v2.0.0 回归守卫：结构化上下文四层台账、只读仓库摄取、AC 级 AI 员工执行复核晋升闭环与零遗留独立服务测试。"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from v2.fde import ac_worker, api as fde_api, context_ledger, events as fde_events, http_app, repo_intake, writer as fde_writer

REPO_ROOT = Path(__file__).resolve().parents[2]


def _setup_active_engagement(
    data_dir: Path,
    *,
    eid: str = "e-v20",
    data_level: str = "L2",
    with_ard: bool = True,
) -> None:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t-v20",
        engagement_id=eid,
        customer="测试客户",
        title="v2.0 上下文与 AC 执行测试",
        data_level=data_level,
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-2026-V20",
        sow_ref="SOW-2026-V20",
        client_dri="dri@client.test",
        compliance_path="私有化只读隔离",
        actor="lead@bandi.test",
    )
    if with_ard:
        fde_writer.create_ard(
            data_dir,
            eid,
            problem="手工抄表与裸提示词导致业务口径漂移",
            scope="只读仓库接入与 AC 级受控 AI 执行复核",
            non_goals=["不自动写生产库"],
            acceptance=[
                {
                    "ac_id": "AC-1",
                    "statement": "核心订单状态口径与回测零前视泄漏验证通过",
                    "verification": "运行囚禁只读核查与跨家族复核",
                    "owner": "dri@client.test",
                },
                {
                    "ac_id": "AC-2",
                    "statement": "外部系统接口均已标注只读或审批门禁",
                    "verification": "核对 context-ledger 接口清单",
                    "owner": "dri@client.test",
                },
            ],
        )


def test_context_ledger_lifecycle_write_policy_and_impact_backcheck(tmp_path: Path) -> None:
    _setup_active_engagement(tmp_path, eid="e-ctx")

    # 1) write_action 接口无审批策略必须 fail-closed
    with pytest.raises(context_ledger.ContextLedgerError) as exc_info:
        context_ledger.add_system_interface(
            tmp_path,
            "e-ctx",
            system_name="ERP",
            interface_ref="POST /api/orders/approve",
            protocol="rest",
            access_mode="write_action",
            approval_policy="",
        )
    assert exc_info.value.code == "approval_policy_required"

    ok_ifc = context_ledger.add_system_interface(
        tmp_path,
        "e-ctx",
        system_name="ERP",
        interface_ref="POST /api/orders/approve",
        protocol="mcp",
        access_mode="write_action",
        approval_policy="需业务 DRI + 风控双签后执行",
    )
    assert ok_ifc["system_interface"]["access_mode"] == "write_action"

    # 2) 登记事实 → 订正事实自动触发关联 AC-1 影响回查提醒
    fact_res = context_ledger.add_business_fact(
        tmp_path,
        "e-ctx",
        category="terminology",
        statement="order_status 字段指实时状态",
        source_refs=["docs/PRD.md"],
        linked_ac_ids=["AC-1"],
    )
    fid = fact_res["business_fact"]["fact_id"]
    rev_res = context_ledger.revise_business_fact(
        tmp_path,
        "e-ctx",
        fid,
        new_statement="order_status 字段指业务发生时点快照，非实时状态",
        reason="财务口径复核订正",
    )
    assert rev_res["previous_fact"]["status"] == "superseded"
    assert rev_res["business_fact"]["revision"] == 2
    alert = rev_res["impact_alert"]
    assert alert is not None and "AC-1" in alert["impacted_ac_ids"]

    # 3) 登记待确认问题与暂时推测并闭环转正
    q = context_ledger.add_open_question(
        tmp_path,
        "e-ctx",
        question="历史退单是否计入 T+1 汇总？",
        severity="high",
        linked_ac_ids=["AC-1"],
    )["open_question"]
    asm = context_ledger.add_assumption(
        tmp_path,
        "e-ctx",
        statement="默认按 UTC+8 切日",
        verification_plan="核对数据库时区配置",
    )["assumption"]

    summary_before = context_ledger.summarize_context_ledger(tmp_path, "e-ctx")
    assert summary_before["status"] == "valid"
    assert summary_before["high_severity_open_questions"] == 1
    assert summary_before["open_assumptions_count"] == 1
    assert summary_before["open_impact_alerts_count"] == 1
    assert len(summary_before["pre_lock_warnings"]) >= 3

    context_ledger.resolve_open_question(
        tmp_path,
        "e-ctx",
        q["question_id"],
        resolution="退单单独列示不冲减 T+1 汇总",
        promote_to_fact=True,
        record_confirmed=True,
    )
    context_ledger.resolve_assumption(tmp_path, "e-ctx", asm["assumption_id"], action="promote", note="已核对")
    context_ledger.clear_impact_alert(tmp_path, "e-ctx", alert["alert_id"], actor="fde@bandi.test", note="已核对 AC-1")

    # 4) 快速交互原型登记 + 客户反馈沉淀为确认记录
    proto = context_ledger.add_prototype(
        tmp_path,
        "e-ctx",
        title="订单履约交互原型 v1",
        artifact_ref="prototypes/order-v1.html",
        artifact_sha256="a" * 64,
    )["prototype"]
    fb = context_ledger.add_prototype_feedback(
        tmp_path,
        "e-ctx",
        proto["prototype_id"],
        reviewer="dri@client.test",
        summary="列表页需先展示待补信息订单再进入审批",
        decision_impact="调整 AC-1 验收路径",
        promote_to_confirmed=True,
        linked_ac_ids=["AC-1"],
    )
    assert fb["confirmed_record"] is not None
    assert fb["prototype"]["status"] == "reviewed"

    summary_after = context_ledger.summarize_context_ledger(tmp_path, "e-ctx")
    assert summary_after["confirmed_records_count"] >= 2
    assert summary_after["open_questions_count"] == 0
    assert summary_after["open_assumptions_count"] == 0
    assert summary_after["prototypes_count"] == 1

    # 5) 损坏 context-ledger.json 时 engagement_detail 必须 fail-closed 暴露 corrupt 而不崩溃
    context_ledger.context_ledger_path(tmp_path, "e-ctx").write_text("{broken json", encoding="utf-8")
    detail = fde_api.engagement_detail(tmp_path, "e-ctx")
    assert detail["context_ledger"]["status"] == "corrupt"


def test_repo_intake_read_only_secret_and_symlink_jail(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    _setup_active_engagement(data_dir, eid="e-intake", with_ard=False)

    # 构造带敏感文件、SDD 目录、evals、JUnit XML 与 zhclean 回执的目标只读仓库
    repo = tmp_path / "target_repo"
    (repo / "docs" / "specs" / "F001-order").mkdir(parents=True)
    (repo / "evals").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / "README.md").write_text("# Target Repo\nAC-1: 支持只读接入并校验哈希\n- 待确认：是否保留 90 天快照？\n", encoding="utf-8")
    (repo / "docs" / "PRD.md").write_text("# PRD\n- AC-2: 零生产写操作\n", encoding="utf-8")
    (repo / "docs" / "specs" / "F001-order" / "spec.md").write_text("#### Scenario: Reject secret files\n", encoding="utf-8")
    (repo / "evals" / "F001.json").write_text(json.dumps({"suite": "F001", "cases": []}), encoding="utf-8")
    (repo / "openapi.json").write_text(json.dumps({"openapi": "3.1.0", "paths": {}}), encoding="utf-8")
    (repo / "pytest-junit.xml").write_text('<testsuite tests="12" failures="0" errors="0" skipped="1"></testsuite>', encoding="utf-8")
    (repo / "zhclean-receipt.json").write_text(
        json.dumps({"schema_version": "1.0", "tool": "zhclean", "quality_gate": "PASS", "input_sha256": "b" * 64}),
        encoding="utf-8",
    )
    # 敏感陷阱文件与目录
    (repo / ".env").write_text("API_KEY=SUPER_SECRET_VALUE\n", encoding="utf-8")
    (repo / "prod.key").write_text("PRIVATE KEY DATA", encoding="utf-8")
    (repo / "secret_config.json").write_text('{"password":"bad"}', encoding="utf-8")
    (repo / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    # 尝试构造越界符号链接（Windows 无特权时跳过符号链接创建，不影响其它断言）
    outside = tmp_path / "outside_secret.md"
    outside.write_text("OUTSIDE SECRET", encoding="utf-8")
    symlink_created = False
    try:
        os.symlink(outside, repo / "README_escape.md")
        symlink_created = True
    except OSError:
        symlink_created = False

    # 1) 仅预览模式：零落盘
    preview = repo_intake.intake_repo(data_dir, "e-intake", repo, apply=False)
    assert preview["read_only"] is True
    assert preview["applied"] is False
    assert preview["skipped_sensitive_count"] >= 4
    if symlink_created:
        assert preview["skipped_symlink_count"] >= 1
    source_refs = {s["ref"] for s in preview["raw_sources_draft"]}
    assert "README.md" in source_refs
    assert "docs/PRD.md" in source_refs
    assert "docs/specs/F001-order/spec.md" in source_refs
    assert "evals/F001.json" in source_refs
    assert not any(".env" in r or "prod.key" in r or "secret" in r or "escape" in r for r in source_refs)
    assert any(ev["kind"] == "eval" and ev["passed"] == 11 for ev in preview["evidence_drafts"])
    assert any(rc["receipt_kind"] == "data_quality" for rc in preview["external_receipt_candidates"])
    assert any(ifc["interface_ref"] == "openapi.json" for ifc in preview["system_interface_candidates"])
    assert not context_ledger.context_ledger_path(data_dir, "e-intake").exists()

    # 2) apply=True：只写 context-ledger.json（二次执行幂等），绝不自动建 ARD / 改目标仓
    applied_1 = repo_intake.intake_repo(data_dir, "e-intake", repo, apply=True)
    assert applied_1["applied"] is True
    assert applied_1["applied_summary"]["raw_sources_added"] >= 4
    applied_2 = repo_intake.intake_repo(data_dir, "e-intake", repo, apply=True)
    assert applied_2["applied_summary"]["raw_sources_added"] == 0
    detail = fde_api.engagement_detail(data_dir, "e-intake")
    assert detail["ard"] is None
    assert detail["context_ledger"]["raw_sources_count"] >= 4


def test_ac_worker_dispatch_sod_review_tamper_guard_and_promote(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    # 1) Draft 态禁止派单
    fde_writer.create_engagement(
        data_dir,
        tenant_id="t1",
        engagement_id="e-draft",
        customer="Draft",
        title="Draft",
        data_level="L2",
    )
    fde_writer.create_ard(
        data_dir,
        "e-draft",
        problem="p",
        scope="s",
        non_goals=["ng"],
        acceptance=[{"ac_id": "AC-1", "statement": "st", "verification": "v", "owner": "o"}],
    )
    with pytest.raises(ac_worker.AcWorkerError) as exc_draft:
        ac_worker.dispatch_ac_run(data_dir, "e-draft", ac_id="AC-1")
    assert exc_draft.value.code == "draft_engagement_dispatch_forbidden"

    # 2) L2 激活项目禁止 external_cli_receipt，必须走本地隔离执行器
    _setup_active_engagement(data_dir, eid="e-l2", data_level="L2")
    context_ledger.add_business_fact(
        data_dir,
        "e-l2",
        category="business_rule",
        statement="回测必须使用 PIT 快照表，禁止使用修正后财报",
        source_refs=["PRD.md"],
        linked_ac_ids=["AC-1"],
    )
    with pytest.raises(ac_worker.AcWorkerError) as exc_l2_ext:
        ac_worker.dispatch_ac_run(
            data_dir,
            "e-l2",
            ac_id="AC-1",
            mode="external_cli_receipt",
            external_receipt={
                "summary": "external",
                "artifact_ref": "a.md",
                "artifact_sha256": "c" * 64,
            },
        )
    assert exc_l2_ext.value.code == "data_level_blocked"

    # 3) L2 确定性囚禁工作区核查成功，且严格命中 worker:local-*
    ws = tmp_path / "readonly_ws"
    ws.mkdir()
    (ws / "notes.md").write_text("AC-1 PIT snapshot verified\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
    dispatched = ac_worker.dispatch_ac_run(
        data_dir,
        "e-l2",
        ac_id="AC-1",
        mode="deterministic_workspace_check",
        workspace=ws,
        actor="builder@bandi.test",
    )
    run = dispatched["ac_run"]
    assert run["status"] == "completed"
    assert run["executor"].startswith("worker:local-")
    assert len(run["context_sha256"]) == 64
    assert len(run["artifact_sha256"]) == 64
    assert len(run["findings"]["facts_cited"]) >= 1

    # 4) 未复核前禁止晋升证据
    with pytest.raises(ac_worker.AcWorkerError) as exc_norev:
        ac_worker.promote_ac_run_to_evidence(data_dir, "e-l2", run["run_id"])
    assert exc_norev.value.code == "review_required"

    # 5) SoD 校验：同人自审硬拒；同家族模型复核硬拒
    with pytest.raises(ac_worker.AcWorkerError) as exc_self:
        ac_worker.review_ac_run(
            data_dir,
            "e-l2",
            run["run_id"],
            decision="approved",
            review_note="self",
            reviewer_actor="builder@bandi.test",
        )
    assert exc_self.value.code == "self_review_forbidden"

    with pytest.raises(ac_worker.AcWorkerError) as exc_same_fam:
        ac_worker.review_ac_run(
            data_dir,
            "e-l2",
            run["run_id"],
            decision="approved",
            review_note="same family",
            reviewer_actor="reviewer@bandi.test",
            reviewer_agent_id=run["builder_agent_id"],
        )
    assert exc_same_fam.value.code == "same_family_review_forbidden"

    # 6) 合法跨家族独立复核通过 → 写入 events.jsonl 并同步新待确认问题到上下文台账
    reviewed = ac_worker.review_ac_run(
        data_dir,
        "e-l2",
        run["run_id"],
        decision="approved",
        review_note="独立复核通过，证据与业务事实一致",
        reviewer_actor="reviewer@bandi.test",
        new_open_questions=["需确认跨年财报重述处理口径"],
    )
    assert reviewed["review"]["cross_family_verified"] is True
    assert reviewed["review"]["reviewer_model_family"] != run["builder_model_family"]
    assert reviewed["synced_questions"] == 1
    assert fde_events.verify_events(fde_events.load_events(data_dir, "e-l2"), "e-l2") is True

    # 7) 篡改磁盘 artifact_sha256 必须触发 integrity_error
    run_file = ac_worker._run_path(data_dir, "e-l2", run["run_id"])
    raw_saved = json.loads(run_file.read_text(encoding="utf-8"))
    tampered = dict(raw_saved, artifact_sha256="f" * 64)
    run_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ac_worker.AcWorkerError) as exc_tamper:
        ac_worker.promote_ac_run_to_evidence(data_dir, "e-l2", run["run_id"])
    assert exc_tamper.value.code == "integrity_error"

    # 恢复原文件并晋升为内部 AC 绑定 Evidence
    run_file.write_text(json.dumps(raw_saved, ensure_ascii=False), encoding="utf-8")
    promoted = ac_worker.promote_ac_run_to_evidence(data_dir, "e-l2", run["run_id"], actor="lead@bandi.test")
    assert promoted["evidence"]["visibility"] == "internal"
    assert "AC-1" in promoted["evidence"]["ac_ids"]
    detail = fde_api.engagement_detail(data_dir, "e-l2")
    ac1 = next(a for a in detail["acceptance"] if a["ac_id"] == "AC-1")
    assert ac1["covered"] is True
    assert detail["ac_runs_summary"]["promoted_count"] == 1

    # 8) L1 项目允许 external_cli_receipt 模式
    _setup_active_engagement(data_dir, eid="e-l1", data_level="L1")
    ext_run = ac_worker.dispatch_ac_run(
        data_dir,
        "e-l1",
        ac_id="AC-1",
        mode="external_cli_receipt",
        external_receipt={
            "summary": "跨家族 CLI 分析通过",
            "artifact_ref": "reports/cli-ac1.md",
            "artifact_sha256": hashlib.sha256(b"cli-artifact").hexdigest(),
            "facts_cited": ["引用 PRD 2.1"],
            "cli_source": "claude-code",
        },
        actor="fde@bandi.test",
    )["ac_run"]
    assert ext_run["mode"] == "external_cli_receipt"


def test_v20_standalone_http_portal_isolation_zero_legacy_and_cli(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    _setup_active_engagement(data_dir, eid="e-http", data_level="L2")

    repo = tmp_path / "sample_repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Sample\nAC-1: HTTP intake ok\n", encoding="utf-8")

    # 1) 独立零遗留 FDE Server 完整跑通 v2.0 HTTP 闭环
    app = http_app.FdeApp(data_dir=data_dir)
    token = app.get_token()
    server = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    def _req(method: str, path: str, payload: dict[str, Any] | None = None, *, srv_port: int = port) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", srv_port, timeout=10)
        headers = {"X-Console-Token": token}
        body = b""
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, json.loads(raw) if raw else {}

    try:
        st, ir = _req("POST", "/api/fde/engagements/e-http/intake-repo", {"repo_path": str(repo), "apply": True})
        assert st == 200 and ir["intake_result"]["applied"] is True

        st, fc = _req(
            "POST",
            "/api/fde/engagements/e-http/context-ledger/facts",
            {"category": "business_rule", "statement": "HTTP 事实测试", "linked_ac_ids": ["AC-1"]},
        )
        assert st == 201 and fc["business_fact"]["fact_id"].startswith("fact_")

        st, dp = _req(
            "POST",
            "/api/fde/engagements/e-http/ac-runs/dispatch",
            {"ac_id": "AC-1", "mode": "deterministic_workspace_check", "workspace": str(repo), "actor": "a@test"},
        )
        assert st == 201
        rid = dp["ac_run"]["run_id"]

        st, rv = _req(
            "POST",
            f"/api/fde/engagements/e-http/ac-runs/{rid}/review",
            {"decision": "approved", "review_note": "HTTP 复核通过", "reviewer_actor": "b@test"},
        )
        assert st == 200 and rv["review"]["cross_family_verified"] is True

        st, pr = _req("POST", f"/api/fde/engagements/e-http/ac-runs/{rid}/promote", {"kind": "report"})
        assert st == 201 and pr["evidence"]["visibility"] == "internal"

        st, det = _req("GET", "/api/fde/engagements/e-http")
        assert st == 200
        assert det["context_ledger"]["active_facts_count"] == 1
        assert det["ac_runs_summary"]["promoted_count"] == 1
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)

    # 2) portal_only=True 必须对全部 v2.0 内部接口返回 404
    portal_srv = http_app.make_fde_server(http_app.FdeApp(data_dir=data_dir), host="127.0.0.1", port=0, portal_only=True)
    p_port = portal_srv.server_address[1]
    pt = threading.Thread(target=portal_srv.serve_forever, daemon=True)
    pt.start()
    try:
        st, _ = _req("GET", "/api/fde/engagements/e-http/context-ledger", srv_port=p_port)
        assert st == 404
        st, _ = _req("POST", "/api/fde/engagements/e-http/intake-repo", {"repo_path": str(repo)}, srv_port=p_port)
        assert st == 404
        st, _ = _req("GET", "/api/fde/engagements/e-http/ac-runs", srv_port=p_port)
        assert st == 404
    finally:
        portal_srv.shutdown()
        portal_srv.server_close()
        pt.join(timeout=5)

    # 3) 干净子进程导入守卫：挂载 v2.0 路由后仍零导入任何前 FDE 1.0 遗留模块
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, sys; import v2.fde.http_app; "
                "banned = ['v2.console.server','v2.console.orca','v2.console.jobs','v2.touch','v2.bridge','v2.chain','lark_oapi']; "
                "print(json.dumps([m for m in banned if m in sys.modules]))"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(probe.stdout.strip()) == []

    # 4) CLI 端到端冒烟
    cli_out = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "fde.py"), "--data-dir", str(data_dir), "--json", "context-show", "e-http"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(cli_out.stdout)["context_ledger"]["active_facts_count"] == 1
