"""v2.0.0 回归与双跨族安全复审清零守卫：
覆盖 Claude Opus 5.5 + DeepSeek Harness V4.1-Flash 全部实证 P0/P1/P2 阴性与阳性用例。
"""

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

from v2.fde import (
    ac_worker,
    api as fde_api,
    context_ledger,
    events as fde_events,
    http_app,
    repo_intake,
    store as fde_store,
    team_auth,
    writer as fde_writer,
)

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
                    "verification": "运行囚禁只读核查与独立复核",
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


def test_context_ledger_lifecycle_write_policy_impact_and_item_corruption(tmp_path: Path) -> None:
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
        recorded_by="fde@bandi.test",
        summary="列表页需先展示待补信息订单再进入审批",
        decision_impact="调整 AC-1 验收路径",
        promote_to_confirmed=True,
        linked_ac_ids=["AC-1"],
    )
    assert fb["confirmed_record"]["recorded_by"] == "fde@bandi.test"
    assert fb["prototype"]["status"] == "reviewed"

    # 5) DSH P2-11：条目子字段损坏必须 fail-closed 暴露 corrupt（而非 500/字符迭代）
    ledger_path = context_ledger.context_ledger_path(tmp_path, "e-ctx")
    raw_doc = json.loads(ledger_path.read_text(encoding="utf-8"))
    raw_doc["prototypes"][0]["feedback_notes"] = "corrupted-string"
    ledger_path.write_text(json.dumps(raw_doc, ensure_ascii=False), encoding="utf-8")
    detail = fde_api.engagement_detail(tmp_path, "e-ctx")
    assert detail["context_ledger"]["status"] == "corrupt"


def test_repo_intake_jails_secrets_intra_symlinks_xml_and_multi_spec_dedupe(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    _setup_active_engagement(data_dir, eid="e-intake", with_ard=False)

    repo = tmp_path / "target_repo"
    (repo / "docs" / "specs" / "F001-order").mkdir(parents=True)
    (repo / "docs" / "specs" / "F002-billing").mkdir(parents=True)
    (repo / ".github").mkdir(parents=True)
    (repo / "evals").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / "README.md").write_text("# Target Repo\nAC-1: 支持只读接入并校验哈希\n- 待确认：是否保留 90 天快照？\n", encoding="utf-8")
    (repo / "docs" / "PRD.md").write_text("# PRD\n- AC-2: 零生产写操作\n", encoding="utf-8")
    # DSH P1-5：多份 spec.md 均含 Scenario，验证跨文档 AC 编号全局唯一且可直接创建 ARD
    (repo / "docs" / "specs" / "F001-order" / "spec.md").write_text("#### Scenario: Reject secret files\n", encoding="utf-8")
    (repo / "docs" / "specs" / "F002-billing" / "spec.md").write_text("#### Scenario: Verify billing accuracy\n", encoding="utf-8")
    (repo / "evals" / "F001.json").write_text(json.dumps({"suite": "F001", "cases": []}), encoding="utf-8")
    (repo / "openapi.json").write_text(json.dumps({"openapi": "3.1.0", "paths": {}}), encoding="utf-8")
    (repo / "pytest-junit.xml").write_text('<testsuite tests="12" failures="0" errors="0" skipped="1"></testsuite>', encoding="utf-8")
    # Claude/DSH P2：>4KB 前导注释 + DOCTYPE 的恶意 XML 必须被拦截
    padded_xxe = ("<!-- " + "x" * 5000 + " -->\n<!DOCTYPE foo><testsuite tests=\"1\"></testsuite>").encode("utf-8")
    (repo / "evil-junit.xml").write_bytes(padded_xxe)
    (repo / "zhclean-receipt.json").write_text(
        json.dumps({"schema_version": "1.0", "tool": "zhclean", "quality_gate": "PASS", "input_sha256": "b" * 64}),
        encoding="utf-8",
    )
    # 敏感陷阱文件
    (repo / ".env").write_text("API_KEY=SUPER_SECRET_LEAK_TOKEN\n", encoding="utf-8")
    (repo / "prod.key").write_text("PRIVATE KEY DATA", encoding="utf-8")
    (repo / "secret_config.json").write_text('{"password":"bad"}', encoding="utf-8")
    (repo / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    # Claude P0-2：构造仓库内符号链接 docs/leak.md -> ../.env，验证绝对不能读出 .env
    intra_link_created = False
    try:
        os.symlink(repo / ".env", repo / "docs" / "leak.md")
        intra_link_created = True
    except OSError:
        intra_link_created = False

    outside = tmp_path / "outside_secret.md"
    outside.write_text("OUTSIDE SECRET", encoding="utf-8")
    ext_link_created = False
    try:
        os.symlink(outside, repo / "README_escape.md")
        ext_link_created = True
    except OSError:
        ext_link_created = False

    preview = repo_intake.intake_repo(data_dir, "e-intake", repo, apply=False)
    assert preview["read_only"] is True
    assert preview["applied"] is False
    if ext_link_created:
        assert preview["skipped_symlink_count"] >= 1
    if intra_link_created:
        assert not any("leak.md" in s["ref"] or "SUPER_SECRET_LEAK_TOKEN" in s["excerpt"] for s in preview["raw_sources_draft"])

    # 验证恶意填充 XML 被拦截，仅合法 pytest-junit.xml 入选
    ev_refs = [ev["ref"] for ev in preview["evidence_drafts"]]
    assert "pytest-junit.xml" in ev_refs
    assert "evil-junit.xml" not in ev_refs

    # DSH P1-5：跨多份 spec 抽取的 AC 编号必须全局唯一，可直接交给 writer.create_ard
    ac_ids = [a["ac_id"] for a in preview["ard_ac_drafts"]]
    assert len(ac_ids) >= 4
    assert len(ac_ids) == len(set(ac_ids))
    ard = fde_writer.create_ard(
        data_dir,
        "e-intake",
        problem="多 spec 仓库摄取测试",
        scope="验证 AC 全局唯一编号",
        non_goals=["不自动写生产"],
        acceptance=[{**a, "owner": "dri"} for a in preview["ard_ac_drafts"]],
    )
    assert ard.version == 1


def test_ac_worker_real_workspace_findings_sod_tamper_guards_and_promote(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    _setup_active_engagement(data_dir, eid="e-l2", data_level="L2")

    # 1) 不添加任何 context_ledger 事实，验证 DSH P1-4/P1-9：工作区文件数与命中文本真实来自 workspace 而非台账复读
    ws = tmp_path / "readonly_ws"
    ws.mkdir()
    (ws / "notes.md").write_text("AC-1 PIT snapshot verified strictly\n", encoding="utf-8")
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
    assert run["tool_trace"][0]["tool"] == "list_files"
    assert run["tool_trace"][0]["count"] >= 1
    assert any("notes.md:1" in f and "PIT snapshot verified strictly" in f for f in run["findings"]["facts_cited"])
    # 确认目标工作区零污染（未写入 .bandi/）
    assert not (ws / ".bandi").exists()

    # 2) NFKC / 邮箱本地别名 SoD 校验（DSH P0-2）
    with pytest.raises(ac_worker.AcWorkerError) as exc_alias:
        ac_worker.review_ac_run(
            data_dir,
            "e-l2",
            run["run_id"],
            decision="approved",
            review_note="alias spoof",
            reviewer_actor="BUILDER",
        )
    assert exc_alias.value.code == "self_review_forbidden"

    # 3) 先 approve 再 reject，然后篡改 run JSON 指向旧 approved 事件 → 必须触发 integrity_error（Claude P1-1）
    rev1 = ac_worker.review_ac_run(
        data_dir,
        "e-l2",
        run["run_id"],
        decision="approved",
        review_note="初审通过",
        reviewer_actor="reviewer1@bandi.test",
    )["review"]
    assert rev1["review_mode"] == "human_independent_signoff"
    assert len(rev1["review_sha256"]) == 64

    ac_worker.review_ac_run(
        data_dir,
        "e-l2",
        run["run_id"],
        decision="rejected",
        review_note="二审发现缺口驳回",
        reviewer_actor="reviewer2@bandi.test",
    )
    run_file = ac_worker._run_path(data_dir, "e-l2", run["run_id"])
    saved_rej = json.loads(run_file.read_text(encoding="utf-8"))
    # 尝试把整个旧 rev1（含合法 review_sha256）塞回 JSON，借旧 approved event_id 偷渡晋升
    forged_rollback = dict(saved_rej, review=rev1)
    run_file.write_text(json.dumps(forged_rollback, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ac_worker.AcWorkerError) as exc_stale_evt:
        ac_worker.promote_ac_run_to_evidence(data_dir, "e-l2", run["run_id"])
    assert exc_stale_evt.value.code == "integrity_error"

    # 恢复并在最新一次复核中正式批准
    run_file.write_text(json.dumps(saved_rej, ensure_ascii=False), encoding="utf-8")
    ac_worker.review_ac_run(
        data_dir,
        "e-l2",
        run["run_id"],
        decision="approved",
        review_note="补齐后复核通过",
        reviewer_actor="reviewer2@bandi.test",
    )
    assert fde_events.verify_events(fde_events.load_events(data_dir, "e-l2"), "e-l2") is True

    # 4) DSH P1-3：篡改磁盘 artifact.md 正文后晋升必须被重算哈希拦截
    art_abs = fde_store.engagement_dir(data_dir, "e-l2") / run["artifact_ref"]
    orig_art = art_abs.read_bytes()
    art_abs.write_bytes(orig_art + b"\nTAMPERED\n")
    with pytest.raises(ac_worker.AcWorkerError) as exc_art_tamper:
        ac_worker.promote_ac_run_to_evidence(data_dir, "e-l2", run["run_id"])
    assert exc_art_tamper.value.code == "integrity_error"

    # 恢复 artifact 并正式晋升
    art_abs.write_bytes(orig_art)
    promoted = ac_worker.promote_ac_run_to_evidence(data_dir, "e-l2", run["run_id"], actor="lead@bandi.test")
    assert promoted["evidence"]["visibility"] == "internal"

    # 5) L1 external_cli_receipt 拒绝宿主机绝对路径并清洗摘要中的 PII/邮箱（DSH P1-3）
    _setup_active_engagement(data_dir, eid="e-l1", data_level="L1")
    with pytest.raises(ac_worker.AcWorkerError) as exc_abs:
        ac_worker.dispatch_ac_run(
            data_dir,
            "e-l1",
            ac_id="AC-1",
            mode="external_cli_receipt",
            external_receipt={
                "summary": "ok",
                "artifact_ref": r"C:\Users\alice\ac1.md",
                "artifact_sha256": "d" * 64,
            },
        )
    assert exc_abs.value.code == "invalid"

    ext_run = ac_worker.dispatch_ac_run(
        data_dir,
        "e-l1",
        ac_id="AC-1",
        mode="external_cli_receipt",
        external_receipt={
            "summary": "联系 alice@client.com 核对 C:\\secret\\path 通过",
            "artifact_ref": "reports/cli-ac1.md",
            "artifact_sha256": hashlib.sha256(b"cli-artifact").hexdigest(),
            "facts_cited": ["引用 PRD 2.1"],
        },
        actor="fde@bandi.test",
    )["ac_run"]
    assert ext_run["artifact_verification"] == "declared_external_unverified"
    assert "alice@client.com" not in ext_run["summary"]
    assert "C:\\secret" not in ext_run["summary"]


def test_v20_http_path_jailing_true_named_sod_bool_int_and_zero_legacy(tmp_path: Path) -> None:
    data_dir = tmp_path / "var"
    _setup_active_engagement(data_dir, eid="e-http", data_level="L2")
    _setup_active_engagement(data_dir, eid="e-other", data_level="L2")

    # 在 e-http 项目目录内部准备受管只读子目录
    eng_repo = fde_store.engagement_dir(data_dir, "e-http") / "repo"
    eng_repo.mkdir(parents=True)
    (eng_repo / "README.md").write_text("# Managed Repo\nAC-1: HTTP intake ok\n", encoding="utf-8")

    # 另一项目目录（跨项目越权攻击目标）
    other_dir = fde_store.engagement_dir(data_dir, "e-other")

    # 创建两个真实命名操作员：普通 fde（派单）与独立 reviewer（只读角色但允许批复 /ac-runs/*/review）
    op_fde = team_auth.create_operator(
        data_dir,
        operator_id="op-builder",
        email="builder@team.test",
        name="Builder",
        role="fde",
        engagement_scopes=["e-http"],
    )
    op_rev = team_auth.create_operator(
        data_dir,
        operator_id="op-reviewer",
        email="reviewer@team.test",
        name="Reviewer",
        role="reviewer",
        engagement_scopes=["e-http"],
    )

    app = http_app.FdeApp(data_dir=data_dir)
    master_token = app.get_token()
    server = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    def _req(
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        tok: str = master_token,
        srv_port: int = port,
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", srv_port, timeout=10)
        headers = {"X-Console-Token": tok}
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
        # 1) Claude P0-1 + DSH #1：HTTP 禁止任意宿主机绝对路径与跨项目路径穿越
        st_abs, _ = _req("POST", "/api/fde/engagements/e-http/intake-repo", {"repo_path": str(other_dir)}, tok=op_fde["token"])
        assert st_abs == 403
        st_trav, _ = _req("POST", "/api/fde/engagements/e-http/intake-repo", {"repo_path": "../e-other"}, tok=op_fde["token"])
        assert st_trav == 403
        st_ws_abs, _ = _req(
            "POST",
            "/api/fde/engagements/e-http/ac-runs/dispatch",
            {"ac_id": "AC-1", "workspace": str(other_dir)},
            tok=op_fde["token"],
        )
        assert st_ws_abs == 403

        # 2) DSH P2-10：字符串 "false" 必须解析为 False（绝不落盘），非法整数返回 400 而非 500
        st_str_false, res_sf = _req(
            "POST",
            "/api/fde/engagements/e-http/intake-repo",
            {"repo_path": "repo", "apply": "false"},
            tok=op_fde["token"],
        )
        assert st_str_false == 200 and res_sf["intake_result"]["applied"] is False
        st_bad_int, _ = _req(
            "POST",
            "/api/fde/engagements/e-http/intake-repo",
            {"repo_path": "repo", "max_files": "not-an-int"},
            tok=op_fde["token"],
        )
        assert st_bad_int == 400

        # 3) 合法相对子目录 apply=True 成功
        st_ok, ir = _req("POST", "/api/fde/engagements/e-http/intake-repo", {"repo_path": "repo", "apply": True}, tok=op_fde["token"])
        assert st_ok == 200 and ir["intake_result"]["applied"] is True

        # 4) DSH P0-2：单主令牌即使在请求体伪造 actor/reviewer_actor 也绝不可自审通过！
        st_m_dp, m_dp = _req(
            "POST",
            "/api/fde/engagements/e-http/ac-runs/dispatch",
            {"ac_id": "AC-1", "workspace": "repo", "actor": "fake-builder@spoof"},
            tok=master_token,
        )
        assert st_m_dp == 201 and m_dp["ac_run"]["dispatched_by"] == "fde@local"
        assert m_dp["ac_run"]["dispatched_by"] != "fake-builder@spoof"
        st_m_rv, _ = _req(
            "POST",
            f"/api/fde/engagements/e-http/ac-runs/{m_dp['ac_run']['run_id']}/review",
            {"decision": "approved", "review_note": "spoof", "reviewer_actor": "fake-reviewer@spoof"},
            tok=master_token,
        )
        assert st_m_rv == 409

        # 5) 真实双操作员 SoD：op-builder 派单 → op-builder 批复被 403 → 只读 reviewer 批复通过（200）→ lead/fde 晋升（201）
        st_dp, dp = _req(
            "POST",
            "/api/fde/engagements/e-http/ac-runs/dispatch",
            {"ac_id": "AC-1", "mode": "deterministic_workspace_check", "workspace": "repo"},
            tok=op_fde["token"],
        )
        assert st_dp == 201 and dp["ac_run"]["dispatched_by"] == "builder@team.test"
        rid = dp["ac_run"]["run_id"]

        # 普通 fde 不可批复独立复核（403）
        st_fde_rv, _ = _req(
            "POST",
            f"/api/fde/engagements/e-http/ac-runs/{rid}/review",
            {"decision": "approved", "review_note": "self"},
            tok=op_fde["token"],
        )
        assert st_fde_rv == 403

        # reviewer 在普通写路由仍被 403 拒绝，但在 /ac-runs/{rid}/review 上放行并绑定真实邮箱
        st_rev_fact, _ = _req(
            "POST",
            "/api/fde/engagements/e-http/context-ledger/facts",
            {"category": "business_rule", "statement": "should fail"},
            tok=op_rev["token"],
        )
        assert st_rev_fact == 403

        st_rv, rv = _req(
            "POST",
            f"/api/fde/engagements/e-http/ac-runs/{rid}/review",
            {"decision": "approved", "review_note": "独立只读复核人核验通过"},
            tok=op_rev["token"],
        )
        assert st_rv == 200 and rv["review"]["reviewer_actor"] == "reviewer@team.test"

        st_pr, pr = _req("POST", f"/api/fde/engagements/e-http/ac-runs/{rid}/promote", {"kind": "report"}, tok=op_fde["token"])
        assert st_pr == 201 and pr["evidence"]["visibility"] == "internal"
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)

    # 6) portal_only=True 对全部 v2.0 路由返回 404
    portal_srv = http_app.make_fde_server(http_app.FdeApp(data_dir=data_dir), host="127.0.0.1", port=0, portal_only=True)
    p_port = portal_srv.server_address[1]
    pt = threading.Thread(target=portal_srv.serve_forever, daemon=True)
    pt.start()
    try:
        for method, pth in (
            ("GET", "/api/fde/engagements/e-http/context-ledger"),
            ("POST", "/api/fde/engagements/e-http/intake-repo"),
            ("GET", "/api/fde/engagements/e-http/ac-runs"),
        ):
            st, _ = _req(method, pth, {} if method == "POST" else None, srv_port=p_port)
            assert st == 404
    finally:
        portal_srv.shutdown()
        portal_srv.server_close()
        pt.join(timeout=5)

    # 7) 零遗留导入守卫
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


def test_allowed_workspaces_endpoint_defaults_desensitization_auth_and_jailing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 0：验证 GET /api/fde/allowed-workspaces 未配置默认行为、脱敏格式、鉴权/Scope 隔离与不透明标识越界拦截。"""
    data_dir = tmp_path / "var"
    _setup_active_engagement(data_dir, eid="e-ws", data_level="L2")
    _setup_active_engagement(data_dir, eid="e-ws-other", data_level="L2")

    # 在 e-ws 内放一个受管 repo 子目录，以及测试用外部白名单目录（父目录含敏感词用于验证不泄露）
    eng_repo = fde_store.engagement_dir(data_dir, "e-ws") / "repo"
    eng_repo.mkdir(parents=True)
    (eng_repo / "README.md").write_text("# Managed\nAC-1: relative repo ok\n", encoding="utf-8")

    secret_parent = tmp_path / "secret_host_user_profile_999"
    allowed_dir = secret_parent / "client_repo_alpha"
    allowed_dir.mkdir(parents=True)
    (allowed_dir / "README.md").write_text("# Alpha\nAC-1: allowed workspace intake ok\n", encoding="utf-8")
    outside_dir = secret_parent / "forbidden_sibling"
    outside_dir.mkdir(parents=True)
    (outside_dir / "SECRET.md").write_text("TOP SECRET SIBLING\n", encoding="utf-8")

    op_scoped = team_auth.create_operator(
        data_dir,
        operator_id="op-ws",
        email="ws@team.test",
        name="WS Operator",
        role="fde",
        engagement_scopes=["e-ws"],
    )

    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=True)
    master_token = app.get_token()
    server = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    def _req(
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        tok: str | None = master_token,
        srv_port: int = port,
    ) -> tuple[int, str, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", srv_port, timeout=10)
        headers: dict[str, str] = {}
        if tok is not None:
            headers["X-Console-Token"] = tok
        body = b""
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, raw, json.loads(raw) if raw else {}

    try:
        # 1) 无令牌必须 401 unauthorized
        st_unauth, _, _ = _req("GET", "/api/fde/allowed-workspaces", tok=None)
        assert st_unauth == 401

        # 2) 未配置 BANDI_ALLOWED_INTAKE_ROOTS 时默认仅返回项目受管目录（及合法非保留子目录）
        monkeypatch.delenv("BANDI_ALLOWED_INTAKE_ROOTS", raising=False)
        st_def, raw_def, body_def = _req("GET", "/api/fde/allowed-workspaces?engagement_id=e-ws", tok=op_scoped["token"])
        assert st_def == 200
        assert body_def["configured"] is False
        assert body_def["allowed_roots_count"] == 0
        ws_ids_def = [w["workspace_id"] for w in body_def["workspaces"]]
        assert "." in ws_ids_def and "repo" in ws_ids_def
        assert "ards" not in ws_ids_def and "evidence" not in ws_ids_def
        assert str(data_dir) not in raw_def

        # 3) 越权 engagement_id scope 必须 403；非法 engagement_id 必须 400
        st_scope, _, _ = _req("GET", "/api/fde/allowed-workspaces?engagement_id=e-ws-other", tok=op_scoped["token"])
        assert st_scope == 403
        st_bad_eid, _, _ = _req("GET", "/api/fde/allowed-workspaces?engagement_id=..%2Fbad", tok=op_scoped["token"])
        assert st_bad_eid == 400

        # 4) 配置 BANDI_ALLOWED_INTAKE_ROOTS（含重复与不存在目录）：去重、仅返回脱敏名称和不透明标识，绝不泄露父目录/盘符
        nonexistent = secret_parent / "does_not_exist"
        monkeypatch.setenv(
            "BANDI_ALLOWED_INTAKE_ROOTS",
            os.pathsep.join([str(allowed_dir), str(allowed_dir), str(nonexistent)]),
        )
        st_cfg, raw_cfg, body_cfg = _req("GET", "/api/fde/allowed-workspaces?engagement_id=e-ws", tok=op_scoped["token"])
        assert st_cfg == 200
        assert body_cfg["configured"] is True
        assert body_cfg["allowed_roots_count"] == 1
        assert "secret_host_user_profile_999" not in raw_cfg
        assert str(allowed_dir) not in raw_cfg
        assert ":\\" not in raw_cfg and ":/" not in raw_cfg
        allowed_items = [w for w in body_cfg["workspaces"] if w["scope"] == "allowed_root"]
        assert len(allowed_items) == 1
        ws_item = allowed_items[0]
        assert ws_item["name"] == "client_repo_alpha"
        assert ws_item["workspace_id"].startswith("allowed:1:")
        assert ws_item["readonly"] is True

        # 5) 用返回的不透明 workspace_id 调 intake-repo 与 ac-runs/dispatch 全部成功
        st_in, _, in_res = _req(
            "POST",
            "/api/fde/engagements/e-ws/intake-repo",
            {"repo_path": ws_item["workspace_id"], "apply": False},
            tok=op_scoped["token"],
        )
        assert st_in == 200 and in_res["intake_result"]["scanned_files_count"] >= 1
        st_dp, _, dp_res = _req(
            "POST",
            "/api/fde/engagements/e-ws/ac-runs/dispatch",
            {"ac_id": "AC-1", "mode": "deterministic_workspace_check", "workspace": ws_item["workspace_id"]},
            tok=op_scoped["token"],
        )
        assert st_dp == 201 and dp_res["ac_run"]["status"] == "completed"

        # 6) 伪造不透明标识与目录穿越一律 403 unsafe_workspace
        for bad_ws in (
            "allowed:1:00000000",
            "allowed:9:deadbeef",
            f"{ws_item['workspace_id']}/../forbidden_sibling",
            str(outside_dir),
        ):
            st_bad, _, err_body = _req(
                "POST",
                "/api/fde/engagements/e-ws/intake-repo",
                {"repo_path": bad_ws, "apply": False},
                tok=op_scoped["token"],
            )
            assert st_bad == 403, (bad_ws, st_bad, err_body)
            assert err_body["error"]["code"] == "unsafe_workspace"
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)

    # 7) portal_only=True 必须 404
    portal_srv = http_app.make_fde_server(http_app.FdeApp(data_dir=data_dir), host="127.0.0.1", port=0, portal_only=True)
    p_port = portal_srv.server_address[1]
    pt = threading.Thread(target=portal_srv.serve_forever, daemon=True)
    pt.start()
    try:
        st_p404, _, _ = _req("GET", "/api/fde/allowed-workspaces", tok=master_token, srv_port=p_port)
        assert st_p404 == 404
    finally:
        portal_srv.shutdown()
        portal_srv.server_close()
        pt.join(timeout=5)
