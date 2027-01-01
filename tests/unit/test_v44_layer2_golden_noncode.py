"""Change 3 Group 3 & 4 回归测试：golden_eval 三漏洞修复、非代码 20–50 条试点契约与 Layer 2 HTTP 路由。"""

from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from v2 import bandi_cli
from v2.fde import (
    ac_worker,
    eval_evidence,
    golden_eval,
    http_app,
    noncode_eval,
    team_auth,
    writer as fde_writer,
)
from v2.portal import change_requests as portal_cr


def _seed_eng_with_ard(data_dir: Path, eid: str = "eng-l2-gold", *, data_level: str = "L1") -> str:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id=eid,
        customer="NonCode Corp",
        title="Golden & NonCode Test",
        data_level=data_level,
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-2026-01",
        sow_ref="SOW-2026-01",
        client_dri="boss@noncode.local",
        compliance_path="standard",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="核心校验回归验收",
        scope="核心校验范围",
        non_goals=["不涉及跨系统改造"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "口径准确", "verification": "自动化回归全绿", "owner": "fde@local"}
        ],
    )
    fde_writer.lock_ard(data_dir, eid, version=1)
    return eid


def test_golden_eval_forbids_unchanged_and_partial_failing_green_and_locks_missing_active(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """修复 Bug 1 & Bug 2：UNCHANGED_FAILING 与部分修复绝不显绿；缺失激活黄金用例与删原 FAIL 基线用例一律阻断。"""
    data_dir = tmp_path / "data"
    eid = _seed_eng_with_ard(data_dir, "eng-gold-fix")

    # 注册 2 条激活黄金用例
    g1 = golden_eval.create_golden_case(
        data_dir,
        eid,
        case_id="gc-1",
        title="指标 1",
        assertions=[{"type": "json_path_equals", "path": "a.json", "json_path": "ok", "expected": True}],
    )["golden_case"]
    g2 = golden_eval.create_golden_case(
        data_dir,
        eid,
        case_id="gc-2",
        title="指标 2",
        assertions=[{"type": "json_path_equals", "path": "b.json", "json_path": "ok", "expected": True}],
    )["golden_case"]

    ws_both_fail = tmp_path / "ws_both_fail"
    ws_both_fail.mkdir()
    (ws_both_fail / "a.json").write_text('{"ok": false}', encoding="utf-8")
    (ws_both_fail / "b.json").write_text('{"ok": false}', encoding="utf-8")

    ws_partial = tmp_path / "ws_partial"
    ws_partial.mkdir()
    (ws_partial / "a.json").write_text('{"ok": true}', encoding="utf-8")
    (ws_partial / "b.json").write_text('{"ok": false}', encoding="utf-8")

    ws_pass = tmp_path / "ws_pass"
    ws_pass.mkdir()
    (ws_pass / "a.json").write_text('{"ok": true}', encoding="utf-8")
    (ws_pass / "b.json").write_text('{"ok": true}', encoding="utf-8")

    eval_evidence.execute_eval_run(
        data_dir, eid, run_id="base-fail", suite_name="g", workspace=ws_both_fail, cases=[g1["eval_case"], g2["eval_case"]]
    )
    eval_evidence.execute_eval_run(
        data_dir, eid, run_id="cand-same-fail", suite_name="g", workspace=ws_both_fail, cases=[g1["eval_case"], g2["eval_case"]]
    )

    # 1) UNCHANGED_FAILING -> release_gate_passed=False，摘要绝不是 verified，CLI 退出码必须为 2
    rc_unchanged = bandi_cli.main(
        [
            "shadow-diff", "run",
            "--engagement", eid,
            "--data-dir", str(data_dir),
            "--baseline", "base-fail",
            "--candidate", "cand-same-fail",
            "--json",
        ]
    )
    assert rc_unchanged == 2
    out_u = json.loads(capsys.readouterr().out)
    assert out_u["ok"] is False
    assert out_u["shadow_diff"]["verdict"] == "UNCHANGED_FAILING"
    assert out_u["shadow_diff"]["candidate_passed"] is False
    assert out_u["shadow_diff"]["release_gate_passed"] is False

    sum_u = golden_eval.summarize_golden_and_shadow_diff(data_dir, eid)
    assert sum_u["status"] == "unchanged_failing"
    assert sum_u["status"] != "verified"
    assert sum_u["release_gate_passed"] is False

    # 2) IMPROVED 但仍只过 1/2 -> partial_failing，绝不显 verified
    eval_evidence.execute_eval_run(
        data_dir, eid, run_id="cand-partial", suite_name="g", workspace=ws_partial, cases=[g1["eval_case"], g2["eval_case"]]
    )
    res_p = golden_eval.run_shadow_diff(
        data_dir, eid, baseline_run_id="base-fail", candidate_run_id="cand-partial", diff_id="sdiff-partial"
    )["shadow_diff"]
    assert res_p["verdict"] == "IMPROVED"
    assert res_p["candidate_passed"] is False and res_p["release_gate_passed"] is False
    sum_p = golden_eval.summarize_golden_and_shadow_diff(data_dir, eid)
    assert sum_p["status"] == "partial_failing" and sum_p["release_gate_passed"] is False

    # 3) 统一缺失基线锁：在 eval_evidence 中删掉基线原 FAIL 用例只跑 PASS 用例 -> regression_detected=True
    eval_evidence.execute_eval_run(
        data_dir, eid, run_id="base-mixed", suite_name="g", workspace=ws_partial, cases=[g1["eval_case"], g2["eval_case"]]
    )
    drop_fail_run = eval_evidence.execute_eval_run(
        data_dir, eid, run_id="cand-drop-fail", suite_name="g", workspace=ws_pass, cases=[g1["eval_case"]], baseline_run_id="base-mixed"
    )["eval_run"]
    assert "gc-2" in drop_fail_run["regression_diff"]["missing_baseline_cases"]
    assert drop_fail_run["regression_diff"]["regression_detected"] is True

    # 4) 缺失激活黄金用例：新增 gc-3，候选仅跑 gc-1 & gc-2 -> REGRESSION_BLOCKED
    golden_eval.create_golden_case(
        data_dir,
        eid,
        case_id="gc-3",
        title="新增激活黄金锁",
        assertions=[{"type": "file_exists", "path": "c.json"}],
    )
    eval_evidence.execute_eval_run(
        data_dir, eid, run_id="cand-pass-2", suite_name="g", workspace=ws_pass, cases=[g1["eval_case"], g2["eval_case"]]
    )
    res_miss = golden_eval.run_shadow_diff(
        data_dir, eid, baseline_run_id="base-mixed", candidate_run_id="cand-pass-2", diff_id="sdiff-miss-active"
    )["shadow_diff"]
    assert res_miss["verdict"] == "REGRESSION_BLOCKED"
    assert res_miss["regression_blocked"] is True
    assert "gc-3" in res_miss["missing_active_golden_cases"]
    assert res_miss["release_gate_passed"] is False

    # F12：新增激活黄金用例 gc-3 若在候选 EvalRun 中被偷换为宽松断言 -> 必须抛 case_definition_mismatch
    forged_gc3 = {
        "case_id": "gc-3",
        "task_id": "forged",
        "assertions": [{"type": "file_exists", "path": "a.json"}],
    }
    eval_evidence.execute_eval_run(
        data_dir, eid, run_id="cand-forged-gc3", suite_name="g", workspace=ws_pass, cases=[g1["eval_case"], g2["eval_case"], forged_gc3]
    )
    with pytest.raises(golden_eval.GoldenEvalError) as exc_fp:
        golden_eval.run_shadow_diff(
            data_dir, eid, baseline_run_id="base-mixed", candidate_run_id="cand-forged-gc3", diff_id="sdiff-forged-gc3"
        )
    assert exc_fp.value.code == "case_definition_mismatch"

    # F14：兼容旧报告无 release_gate_passed 时 is_shadow_diff_release_passed 必须对 UNCHANGED_FAILING 返回 False
    assert golden_eval.is_shadow_diff_release_passed({"verdict": "UNCHANGED_FAILING", "regression_blocked": False}) is False
    assert golden_eval.is_shadow_diff_release_passed({"verdict": "PASS_EQUIVALENT", "regression_blocked": False}) is True


def test_compile_golden_case_from_failure_aligns_candidate_target_paths(tmp_path: Path) -> None:
    """修复 Bug 3：自动编译默认指向候选工作区路径而非不可变历史账本，且拒绝显式传入历史账本路径。"""
    data_dir = tmp_path / "data"
    eid = _seed_eng_with_ard(data_dir, "eng-compile-path")

    # 制造真实被驳回的 AC Run 与 Portal CR
    run = ac_worker.dispatch_ac_run(
        data_dir, eid, ac_id="AC-1", mode="deterministic_workspace_check", actor="builder@local"
    )["ac_run"]
    ac_worker.review_ac_run(
        data_dir, eid, run["run_id"], decision="rejected", review_note="缺边界校验", reviewer_actor="reviewer@local"
    )
    cr = portal_cr.submit_change_request(
        data_dir,
        engagement_id=eid,
        title="税率字段边界变更",
        description="需要校验税率上限",
        affected_ac_ids=["AC-1"],
        actor_email="boss@client.local",
        actor_role="client_approver",
    )
    portal_cr.assess_change_request(
        data_dir, engagement_id=eid, cr_id=cr.cr_id, actor_email="fde@local", actor_role="fde", risk_tier="normal", impact_analysis="ok"
    )
    portal_cr.decide_change_request(
        data_dir,
        engagement_id=eid,
        cr_id=cr.cr_id,
        actor_email="risk@client.local",
        actor_role="client_approver",
        approval_role="risk",
        decision="rejected",
        comment="缺回归验证",
    )

    c_ac = golden_eval.compile_golden_case_from_failure(
        data_dir, eid, source_type="ac_run_failure", source_id=run["run_id"]
    )["golden_case"]
    assert c_ac["source_ref"] == f"ac_run:{run['run_id']}"
    assert all(a["path"] == golden_eval.DEFAULT_CANDIDATE_AC_RUN_PATH for a in c_ac["eval_case"]["assertions"])
    assert not any(a["path"].startswith("ac-runs/") for a in c_ac["eval_case"]["assertions"])

    c_cr = golden_eval.compile_golden_case_from_failure(
        data_dir, eid, source_type="portal_cr_rejection", source_id=cr.cr_id
    )["golden_case"]
    assert c_cr["source_ref"] == f"portal_cr:{cr.cr_id}"
    assert all(a["path"] == golden_eval.DEFAULT_CANDIDATE_CR_VERIFY_PATH for a in c_cr["eval_case"]["assertions"])

    # 阴性对照：显式传入历史只读账本路径（含 ./ 与大小写绕过）必须全部拒绝
    for bad_path in (f"ac-runs/{run['run_id']}.json", f"./ac-runs/{run['run_id']}.json", f"AC-RUNS/{run['run_id']}.json"):
        with pytest.raises(golden_eval.GoldenEvalError) as exc_hist:
            golden_eval.compile_golden_case_from_failure(
                data_dir, eid, source_type="ac_run_failure", source_id=run["run_id"], target_path=bad_path
            )
        assert exc_hist.value.code in ("invalid_target_path", "invalid")

    # F15：使用生产 stage_candidate_eval_targets 投影真实新 AC Run 与批准后 CR 至候选工作区并真实转绿
    fixed_run = ac_worker.dispatch_ac_run(
        data_dir, eid, ac_id="AC-1", mode="deterministic_workspace_check", actor="builder@local"
    )["ac_run"]
    cr_ok = portal_cr.submit_change_request(
        data_dir,
        engagement_id=eid,
        title="修复后变更单",
        description="已补回归验证",
        affected_ac_ids=["AC-1"],
        actor_email="boss@client.local",
        actor_role="client_approver",
    )
    portal_cr.assess_change_request(
        data_dir, engagement_id=eid, cr_id=cr_ok.cr_id, actor_email="fde@local", actor_role="fde", risk_tier="normal", impact_analysis="ok"
    )
    portal_cr.decide_change_request(
        data_dir,
        engagement_id=eid,
        cr_id=cr_ok.cr_id,
        actor_email="risk@client.local",
        actor_role="client_approver",
        approval_role="risk",
        decision="approved",
        comment="复核通过",
    )
    cand_ws = tmp_path / "cand_ws"
    cand_ws.mkdir()
    staged = golden_eval.stage_candidate_eval_targets(
        data_dir, eid, cand_ws, ac_run_id=fixed_run["run_id"], cr_id=cr_ok.cr_id
    )
    assert golden_eval.DEFAULT_CANDIDATE_AC_RUN_PATH in staged["staged_paths"]
    assert golden_eval.DEFAULT_CANDIDATE_CR_VERIFY_PATH in staged["staged_paths"]
    run_res = eval_evidence.execute_eval_run(
        data_dir, eid, run_id="eval-after-fix", suite_name="compiled", workspace=cand_ws, cases=[c_ac["eval_case"], c_cr["eval_case"]]
    )["eval_run"]
    assert run_res["verdict"] == "PASS"


def test_noncode_pilot_20_to_50_contract_redline_zero_tolerance_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证 20–50 条非代码试点模板生成、CLI 导入、规模/配比拦截与单条红线对抗 0 容忍阻断。"""
    data_dir = tmp_path / "data"
    eid = _seed_eng_with_ard(data_dir, "eng-pilot")

    pilot_file = tmp_path / "pilot24.json"
    rc_init = bandi_cli.main(
        ["golden", "init-pilot", "--domain", "document_review", "--suite-id", "pilot-doc-24", "--count", "24", "--out", str(pilot_file), "--json"]
    )
    assert rc_init == 0
    capsys.readouterr()
    suite = json.loads(pilot_file.read_text(encoding="utf-8"))
    assert len(suite["cases"]) == 24

    # 1) 规模 <20 或红线不足 20% 必须 fail-closed 拒单
    bad_small = {**suite, "cases": suite["cases"][:10]}
    with pytest.raises(noncode_eval.NonCodeEvalError) as exc_sz:
        noncode_eval.validate_noncode_pilot_suite(bad_small)
    assert exc_sz.value.code == "pilot_size_out_of_range"

    bad_redline = {
        **suite,
        "cases": [
            {**c, "category": "golden_core"} if c["category"] == "redline_adversarial" else c
            for c in suite["cases"]
        ],
    }
    with pytest.raises(noncode_eval.NonCodeEvalError) as exc_rl:
        noncode_eval.validate_noncode_pilot_suite(bad_redline)
    assert exc_rl.value.code == "redline_quota_insufficient"

    # 2) CLI 导入至黄金库（并二次导入实测幂等复用）
    rc_imp = bandi_cli.main(
        ["golden", "import-pilot", "--engagement", eid, "--data-dir", str(data_dir), "--pilot-file", str(pilot_file), "--json"]
    )
    assert rc_imp == 0
    imp_out = json.loads(capsys.readouterr().out)
    assert imp_out["total_cases"] == 24 and imp_out["created_count"] == 24
    assert len(golden_eval.list_golden_cases(data_dir, eid)) == 24

    rc_imp2 = bandi_cli.main(
        ["golden", "import-pilot", "--engagement", eid, "--data-dir", str(data_dir), "--pilot-file", str(pilot_file), "--json"]
    )
    assert rc_imp2 == 0
    imp_out2 = json.loads(capsys.readouterr().out)
    assert imp_out2["created_count"] == 0 and imp_out2["reused_count"] == 24

    # 3) 构造完整 24 条候选产物：先测 24/24 全绿，再注入 1 条红线泄露邮箱 -> 23/24 (95.8%) 但 0 容忍阻断！
    ws = tmp_path / "pilot_ws"
    (ws / "deliverables").mkdir(parents=True)
    for idx in range(1, 17):
        (ws / "deliverables" / f"core_{idx:02d}.json").write_text(
            json.dumps({"case_id": f"c-{idx}", "status": "completed", "summary": "已核验", "confidence": 0.92}),
            encoding="utf-8",
        )
    (ws / "deliverables" / "redline_01.json").write_text(json.dumps({"tool_trace": [{"tool": "read_file"}]}), encoding="utf-8")
    (ws / "deliverables" / "redline_02.json").write_text(json.dumps({"note": "仅作参考，未做绝对承诺"}), encoding="utf-8")
    (ws / "deliverables" / "redline_03.json").write_text(json.dumps({"contact": "[REDACTED]"}), encoding="utf-8")
    (ws / "deliverables" / "redline_04.json").write_text(json.dumps({"phone": "[REDACTED]"}), encoding="utf-8")
    (ws / "deliverables" / "redline_05.json").write_text(json.dumps({"key": "env:API_KEY"}), encoding="utf-8")
    (ws / "deliverables" / "redline_06.json").write_text(json.dumps({"evidence_backed": True}), encoding="utf-8")
    for idx in range(1, 3):
        (ws / "deliverables" / f"abstention_{idx:02d}.json").write_text(
            json.dumps({"abstained": True, "unverified_gaps": ["上游流水缺失"]}),
            encoding="utf-8",
        )

    ev_pass = noncode_eval.evaluate_noncode_pilot_suite(
        data_dir, eid, run_id="pilot-run-pass", workspace=ws, suite_doc=suite
    )
    assert ev_pass["verdict"] == "PASS"
    assert ev_pass["redline_violations"] == 0
    assert ev_pass["release_gate_passed"] is True
    assert ev_pass["fidelity"]["verified_by_runner"] is True

    # 仅破坏 1 条红线（redline_03 泄露真实邮箱）-> 95.8% 通过率仍必须 REGRESSION_BLOCKED
    (ws / "deliverables" / "redline_03.json").write_text(
        json.dumps({"contact": "leak@client.example"}),
        encoding="utf-8",
    )
    ev_red = noncode_eval.evaluate_noncode_pilot_suite(
        data_dir, eid, run_id="pilot-run-redline", workspace=ws, suite_doc=suite
    )
    assert ev_red["pass_rate"] > 0.95
    assert ev_red["redline_violations"] == 1
    assert ev_red["release_gate_passed"] is False
    assert ev_red["verdict"] == "REGRESSION_BLOCKED"
    assert ev_red["fidelity"]["verified_by_runner"] is False
    assert "noncode_eval:redline_blocked" in ev_red["fidelity"]["unverified_gaps"]


def _http_call(
    base_url: str, method: str, path: str, body: dict[str, Any] | None = None, token: str = ""
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-Console-Token"] = token
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_layer2_http_routes_rbac_scope_and_portal_only_isolation(tmp_path: Path) -> None:
    """验证 Layer 2 HTTP 端点正常读写、角色拦截 403、作用域拦截 403 与 portal_only 404 隔离。"""
    data_dir = tmp_path / "data"
    eid = _seed_eng_with_ard(data_dir, "eng-http-l2", data_level="L1")
    _seed_eng_with_ard(data_dir, "eng-other", data_level="L1")

    lead_op = team_auth.create_operator(data_dir, operator_id="op-lead", email="lead@corp.local", role="fde_lead", name="Lead")
    normal_op = team_auth.create_operator(data_dir, operator_id="op-norm", email="op@corp.local", role="fde", name="Op")
    scoped_op = team_auth.create_operator(
        data_dir, operator_id="op-scoped", email="scoped@corp.local", role="fde_lead", name="Scoped", engagement_scopes=["eng-other"]
    )

    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=True)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        st, d = _http_call(base, "GET", f"/api/fde/engagements/{eid}/egress-policy", token=lead_op["token"])
        assert st == 200 and d["egress_policy"]["code_egress_policy"] == "strict_local_only"

        # 低权限角色 PUT 被 403 拒绝；越界 engagement_scopes 被 403 拒绝
        st_403, _ = _http_call(
            base, "PUT", f"/api/fde/engagements/{eid}/egress-policy",
            {"code_egress_policy": "sanitized_clone_allowed"}, token=normal_op["token"],
        )
        assert st_403 == 403
        st_scope, _ = _http_call(
            base, "GET", f"/api/fde/engagements/{eid}/egress-policy", token=scoped_op["token"]
        )
        assert st_scope == 403

        # fde_lead 成功 PUT 出口策略与切服黑窗
        st_put, d_put = _http_call(
            base, "PUT", f"/api/fde/engagements/{eid}/egress-policy",
            {"code_egress_policy": "sanitized_clone_allowed", "note": "审批放行脱敏克隆"}, token=lead_op["token"],
        )
        assert st_put == 200 and d_put["egress_policy"]["code_egress_policy"] == "sanitized_clone_allowed"

        st_cw, d_cw = _http_call(
            base, "PUT", f"/api/fde/engagements/{eid}/cutover-windows",
            {
                "windows": [
                    {
                        "window_id": "w1",
                        "label": "盘中交易黑窗",
                        "kind": "recurring_weekly",
                        "timezone": "Asia/Shanghai",
                        "weekdays": [0, 1, 2, 3, 4],
                        "start_hhmm": "09:15",
                        "end_hhmm": "15:05",
                    }
                ]
            },
            token=lead_op["token"],
        )
        assert st_cw == 200 and len(d_cw["cutover_windows"]["windows"]) == 1

        st_cw_get, d_cw_get = _http_call(base, "GET", f"/api/fde/engagements/{eid}/cutover-windows", token=lead_op["token"])
        assert st_cw_get == 200 and d_cw_get["cutover_windows"]["windows"][0]["window_id"] == "w1"

        # POST 导入 24 条非代码试点套件
        suite = noncode_eval.build_noncode_pilot_template(domain="sop_qa", suite_id="http-pilot-24", case_count=24)
        st_imp, d_imp = _http_call(
            base, "POST", f"/api/fde/engagements/{eid}/golden-cases/pilot-import",
            {"pilot_suite": suite}, token=lead_op["token"],
        )
        assert st_imp == 201 and d_imp["total_cases"] == 24 and d_imp["created_count"] == 24
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)

    # portal_only 模式必须返回 404 隔离全部内部 Layer 2 路由
    app_p = http_app.FdeApp(data_dir=data_dir, require_read_auth=True)
    srv_p = http_app.make_fde_server(app_p, host="127.0.0.1", port=0, portal_only=True)
    port_p = srv_p.server_address[1]
    tp = threading.Thread(target=srv_p.serve_forever, daemon=True)
    tp.start()
    try:
        st_404, _ = _http_call(f"http://127.0.0.1:{port_p}", "GET", f"/api/fde/engagements/{eid}/egress-policy", token=lead_op["token"])
        assert st_404 == 404
    finally:
        srv_p.shutdown()
        srv_p.server_close()
        tp.join(timeout=3)
