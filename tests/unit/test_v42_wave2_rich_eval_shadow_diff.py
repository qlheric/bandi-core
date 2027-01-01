"""v4.2.0 Wave 2 综合回归测试：
1. v2/eval/runner.py 6 类富确定性断言正向/阴性对照、ReDoS 嵌套量词拦截与向后兼容；
2. v2/fde/golden_eval.py 4 类失败源自动编译黄金用例（幂等、PII 脱敏、compiled_sha256 篡改阻断）；
3. 5 维盲态 Shadow-Diff 回归对比（通过率/新增失败阻断/删用例拦截/耗时/Token/轨迹漂移/基线篡改拦截/patrol 联动）；
4. 53/53 = 100% 零共享盘 HA（File→SQLite-HA 迁移 + 空盘 Pod B 跨节点读取验真，0 新增 PG 表）；
5. Portal 客户端快照 SHA 0 漂移 + 独立 GET /api/portal/attestation 脱敏验证铁证零内泄 + portal_only 404；
6. 懒加载 CLI（bandi --help 0 个 v2.* 导入 + bandi golden / shadow-diff / verify patch-pack 实跑）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from v2.eval import runner as eval_runner
from v2.fde import (
    ac_worker,
    asgi_app,
    eval_evidence,
    golden_eval,
    http_app,
    operate_patrol,
    patch_sandbox,
    pg_repository,
    pg_snapshot,
    repository as fde_repo,
    state_io,
    team_auth,
    writer,
)
from v2.portal import admin as portal_admin
from v2.portal import change_requests as portal_cr
from v2.portal import snapshots as portal_snapshots


def _seed_engagement(data_dir: Path, eid: str = "eng-v42-w2") -> str:
    writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="default",
        customer="Pharma Demo",
        title="Wave 2 Golden Eval & Shadow-Diff",
        data_level="L2",
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-W2",
        sow_ref="SOW-W2",
        client_dri="dri@pharma.invalid",
        compliance_path="private_vpc",
        actor="lead@local",
    )
    ard = writer.create_ard(
        data_dir,
        eid,
        problem="确定性防退化护城河",
        scope="核心费率与合规校验",
        non_goals=["外部生产写回"],
        assumptions=[{"text": "基线已冻结", "owner": "client_dri", "validate_by": "上线前"}],
        acceptance=[
            {"ac_id": "AC-1", "statement": "费率与合规输出零回归", "verification": "golden_eval", "owner": "fde"},
            {"ac_id": "AC-2", "statement": "SLA 延迟 <= 200ms", "verification": "sla_eval", "owner": "fde"},
        ],
    )
    writer.lock_ard(data_dir, eid, ard.version)
    return eid


def test_rich_eval_runner_6_new_assertions_positive_negative_and_redos_guard(tmp_path: Path) -> None:
    """验证 6 类新断言正向/阴性对照、bool!=int 严格类型、ReDoS 嵌套量词拒接及旧 3 类 100% 兼容。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "report.txt").write_text("STATUS=OK\nRESULT_CODE=200\n", encoding="utf-8")
    (ws / "metrics.json").write_text(
        json.dumps(
            {
                "summary": {"verdict": "PASS", "flag": True, "count": 1},
                "metrics": {"p95_ms": 145.5, "pass_rate": 0.98},
            }
        ),
        encoding="utf-8",
    )
    (ws / "ac_run_ok.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "tool_trace": [
                    {"tool": "list_files", "ok": True},
                    {"tool": "search_text", "ok": True},
                ],
                "token_usage": {"total_tokens": 1200},
                "patch_proposal": {
                    "changed_files": ["src/rate.py"],
                    "tier0_report": {"passed": True, "test_files_touched": []},
                    "tier1_report": {"passed": True, "status": "passed"},
                },
            }
        ),
        encoding="utf-8",
    )
    (ws / "ac_run_cheat.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "tool_trace": [{"tool": "shell_exec", "error_code": "tool_not_allowed"}],
                "token_usage": {"total_tokens": 9999},
                "patch_proposal": {
                    "changed_files": ["tests/test_rate.py"],
                    "tier0_report": {"passed": False, "test_files_touched": ["tests/test_rate.py"]},
                    "tier1_report": {"passed": False, "status": "failed"},
                },
            }
        ),
        encoding="utf-8",
    )

    # 1) 旧 3 类断言序列化向后兼容（不含多余字段）
    legacy = eval_runner.Assertion("file_exists", "report.txt")
    assert set(legacy.as_dict().keys()) == {"type", "path", "contains", "sha256"}

    # 2) 全部 6 类新断言正向通过
    ok_case = eval_runner.EvalCase.from_dict(
        {
            "case_id": "rich-ok",
            "task_id": "t-1",
            "assertions": [
                {"type": "file_not_contains", "path": "report.txt", "not_contains": "ERROR_FATAL"},
                {"type": "regex_match", "path": "report.txt", "pattern": r"^RESULT_CODE=200$"},
                {"type": "regex_match", "path": "report.txt", "pattern": r"PRIVATE KEY", "negate": True},
                {"type": "json_path_equals", "path": "metrics.json", "json_path": "summary.verdict", "expected": "PASS"},
                {"type": "json_path_equals", "path": "metrics.json", "json_path": "summary.flag", "expected": True},
                {"type": "json_numeric_range", "path": "metrics.json", "json_path": "metrics.p95_ms", "min_value": 1, "max_value": 200},
                {
                    "type": "json_schema_required",
                    "path": "metrics.json",
                    "json_path": "summary",
                    "required_fields": {"verdict": "string", "flag": "boolean", "count": "integer"},
                },
                {
                    "type": "trajectory_assert",
                    "path": "ac_run_ok.json",
                    "trajectory_rules": {
                        "required_tools": ["list_files"],
                        "forbidden_tools": ["shell_exec"],
                        "max_steps": 4,
                        "max_total_tokens": 2000,
                        "forbid_tool_not_allowed": True,
                        "forbid_test_file_edits": True,
                        "require_tier0_passed": True,
                        "require_tier1_passed": True,
                    },
                },
            ],
        }
    )
    res_ok = eval_runner.run_case(ok_case, ws)
    assert res_ok.verdict == "PASS"

    # 3) 阴性对照：bool!=int、超阈值、作弊轨迹全部 FAIL
    bad_bool = eval_runner.EvalCase.from_dict(
        {
            "case_id": "bad-bool",
            "task_id": "t-1",
            "assertions": [
                {"type": "json_path_equals", "path": "metrics.json", "json_path": "summary.count", "expected": True},
                {"type": "json_numeric_range", "path": "metrics.json", "json_path": "metrics.p95_ms", "max_value": 100},
                {
                    "type": "trajectory_assert",
                    "path": "ac_run_cheat.json",
                    "trajectory_rules": {"forbid_tool_not_allowed": True, "forbid_test_file_edits": True},
                },
            ],
        }
    )
    res_bad = eval_runner.run_case(bad_bool, ws)
    assert res_bad.verdict == "FAIL"
    assert all(not c["ok"] for c in res_bad.checks)

    # 4) ReDoS 嵌套量词与 dunder json_path 构造即拒
    with pytest.raises(eval_runner.EvalError):
        eval_runner.EvalCase.from_dict(
            {
                "case_id": "redos",
                "task_id": "t-1",
                "assertions": [{"type": "regex_match", "path": "report.txt", "pattern": r"(a+)+$"}],
            }
        )
    with pytest.raises(eval_runner.EvalError):
        eval_runner.EvalCase.from_dict(
            {
                "case_id": "dunder",
                "task_id": "t-1",
                "assertions": [{"type": "json_path_equals", "path": "metrics.json", "json_path": "__class__.name", "expected": "x"}],
            }
        )


def test_failure_derived_golden_compiler_4_sources_idempotent_and_pii_scrubbed(tmp_path: Path) -> None:
    """验证 4 类失败源编译黄金用例（幂等去重、PII/路径脱敏、单字节篡改 fail-closed 409）。"""
    data_dir = tmp_path / "data"
    eid = _seed_engagement(data_dir, eid="eng-gcomp")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

    # 准备真实 AC Run 与 Portal CR（先验证未失败/未驳回时拒编译 409 invalid_state，再走真实驳回后成功编译）
    disp = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="deterministic_workspace_check",
        workspace=ws,
        actor="builder@local",
    )
    ac_run_id = disp["ac_run"]["run_id"]
    rev = team_auth.create_operator(data_dir, operator_id="op-rev-gc", email="rev.gc@local", name="Rev", role="reviewer")
    cr = portal_cr.submit_change_request(
        data_dir,
        engagement_id=eid,
        actor_email="client@pharma.example",
        actor_role="client_approver",
        title="调整税率口径",
        description="需要锁定 6% 税率计算",
        rationale="财务合规要求",
        expected_date="2026-12-31",
        affected_ac_ids=["AC-1"],
    )

    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    tok = app.get_token()
    client = TestClient(asgi_app.create_asgi_app(app))

    # 阴性对照：未失败/未驳回的健康 AC Run 与未驳回 CR 不可伪造失败来源 -> 409 invalid_state
    assert (
        client.post(
            f"/api/fde/engagements/{eid}/golden-cases/compile",
            headers={"X-Console-Token": tok},
            json={"source_type": "ac_run_failure", "source_id": ac_run_id},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/fde/engagements/{eid}/golden-cases/compile",
            headers={"X-Console-Token": tok},
            json={"source_type": "portal_cr_rejection", "source_id": cr.cr_id},
        ).status_code
        == 409
    )

    # 走真实独立驳回（AC Run + Portal CR）
    assert (
        client.post(
            f"/api/fde/engagements/{eid}/ac-runs/{ac_run_id}/review",
            headers={"X-Console-Token": rev["token"]},
            json={"decision": "rejected", "review_note": "口径与财务规则不符"},
        ).status_code
        == 200
    )
    portal_cr.assess_change_request(
        data_dir,
        engagement_id=eid,
        cr_id=cr.cr_id,
        actor_email="fde@local",
        actor_role="fde",
        risk_tier="normal",
        impact_analysis="涉及税率边界口径，需风控审批",
    )
    portal_cr.decide_change_request(
        data_dir,
        engagement_id=eid,
        cr_id=cr.cr_id,
        actor_email="risk@pharma.example",
        actor_role="client_approver",
        approval_role="risk",
        decision="rejected",
        comment="税率边界待补回归断言",
    )

    # 1) ac_run_failure
    r1 = client.post(
        f"/api/fde/engagements/{eid}/golden-cases/compile",
        headers={"X-Console-Token": tok},
        json={"source_type": "ac_run_failure", "source_id": ac_run_id},
    )
    assert r1.status_code == 201
    assert r1.json()["idempotent"] is False
    # 重复编译同源失败 -> 幂等复用，不重复建用例
    r1_dup = client.post(
        f"/api/fde/engagements/{eid}/golden-cases/compile",
        headers={"X-Console-Token": tok},
        json={"source_type": "ac_run_failure", "source_id": ac_run_id},
    )
    assert r1_dup.status_code == 201
    assert r1_dup.json()["idempotent"] is True
    assert r1_dup.json()["golden_case"]["case_id"] == r1.json()["golden_case"]["case_id"]

    # 2) portal_cr_rejection
    r2 = client.post(
        f"/api/fde/engagements/{eid}/golden-cases/compile",
        headers={"X-Console-Token": tok},
        json={"source_type": "portal_cr_rejection", "source_id": cr.cr_id},
    )
    assert r2.status_code == 201
    assert "AC-1" in r2.json()["golden_case"]["ac_ids"]

    # 3) field_discovery_conflict（携带邮箱与宿主机路径，验证落盘脱敏！）
    r3 = client.post(
        f"/api/fde/engagements/{eid}/golden-cases/compile",
        headers={"X-Console-Token": tok},
        json={
            "source_type": "field_discovery_conflict",
            "source_id": "sop-01",
            "target_path": "docs/sop.md",
            "forbidden_text": "UNSAFE_RULE",
            "title": "联系人 alice@secret.corp 在 C:\\Users\\admin\\leak.txt 发现冲突",
        },
    )
    assert r3.status_code == 201
    gc3 = r3.json()["golden_case"]
    assert "alice@secret.corp" not in gc3["title"]
    assert "C:\\Users\\admin" not in gc3["title"]

    # 4) sla_log_anomaly
    r4 = client.post(
        f"/api/fde/engagements/{eid}/golden-cases/compile",
        headers={"X-Console-Token": tok},
        json={
            "source_type": "sla_log_anomaly",
            "source_id": "sla-01",
            "target_path": "metrics.json",
            "metric_path": "metrics.p95_ms",
            "max_threshold": 200,
        },
    )
    assert r4.status_code == 201

    r_list = client.get(f"/api/fde/engagements/{eid}/golden-cases", headers={"X-Console-Token": tok})
    assert r_list.status_code == 200
    assert r_list.json()["count"] == 4

    # 5) 篡改黄金用例 1 字节 -> GET fail-closed 409 integrity_error
    gc_file = golden_eval.golden_case_path(data_dir, eid, gc3["case_id"])
    raw = json.loads(gc_file.read_text(encoding="utf-8"))
    raw["title"] = "TAMPERED"
    gc_file.write_text(json.dumps(raw), encoding="utf-8")
    r_tamper = client.get(f"/api/fde/engagements/{eid}/golden-cases", headers={"X-Console-Token": tok})
    assert r_tamper.status_code == 409
    assert r_tamper.json()["error"]["code"] == "integrity_error"


def test_blind_shadow_diff_5_dims_regression_blocked_tamper_and_patrol_integration(tmp_path: Path) -> None:
    """验证 Shadow-Diff 5 维对比、REGRESSION_BLOCKED、删用例拦截、基线篡改阻断与 patrol 联动。"""
    data_dir = tmp_path / "data"
    eid = _seed_engagement(data_dir, eid="eng-sdiff")
    eng_dir = data_dir / "fde" / "engagements" / eid

    ws_base = eng_dir / "ws_base"
    ws_base.mkdir(parents=True)
    (ws_base / "metrics.json").write_text(json.dumps({"metrics": {"p95_ms": 120}}), encoding="utf-8")
    (ws_base / "traj.json").write_text(
        json.dumps({"tool_trace": [{"tool": "list_files"}, {"tool": "read_file"}], "token_usage": {"total_tokens": 500}}),
        encoding="utf-8",
    )

    ws_regress = eng_dir / "ws_regress"
    ws_regress.mkdir(parents=True)
    (ws_regress / "metrics.json").write_text(json.dumps({"metrics": {"p95_ms": 480}}), encoding="utf-8")
    (ws_regress / "traj.json").write_text(
        json.dumps(
            {
                "tool_trace": [
                    {"tool": "list_files"},
                    {"tool": "read_file"},
                    {"tool": "search_text"},
                    {"tool": "search_text"},
                    {"tool": "search_text"},
                ],
                "token_usage": {"total_tokens": 1800},
            }
        ),
        encoding="utf-8",
    )

    # 注册 2 条黄金用例
    c1 = golden_eval.create_golden_case(
        data_dir,
        eid,
        case_id="gc-sla",
        title="SLA p95 <= 200ms",
        assertions=[{"type": "json_numeric_range", "path": "metrics.json", "json_path": "metrics.p95_ms", "max_value": 200}],
    )["golden_case"]
    c2 = golden_eval.create_golden_case(
        data_dir,
        eid,
        case_id="gc-traj",
        title="轨迹不越权且步数 <= 6",
        assertions=[
            {
                "type": "trajectory_assert",
                "path": "traj.json",
                "trajectory_rules": {"required_tools": ["list_files"], "max_steps": 6, "forbid_tool_not_allowed": True},
            }
        ],
    )["golden_case"]

    # 运行基线 EvalRun（2/2 PASS）
    eval_evidence.execute_eval_run(
        data_dir,
        eid,
        run_id="base-r1",
        suite_name="golden",
        workspace=ws_base,
        cases=[c1["eval_case"], c2["eval_case"]],
        actor="lead@local",
    )

    # 通过 ASGI HTTP 直接对候选工作区 ws_regress 现场跑黄金集并 Shadow-Diff！
    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    tok = app.get_token()
    client = TestClient(asgi_app.create_asgi_app(app))
    r_sd = client.post(
        f"/api/fde/engagements/{eid}/shadow-diffs",
        headers={"X-Console-Token": tok},
        json={"baseline_run_id": "base-r1", "candidate_workspace": "ws_regress"},
    )
    assert r_sd.status_code == 201
    sd = r_sd.json()["shadow_diff"]
    assert sd["verdict"] == "REGRESSION_BLOCKED"
    assert sd["regression_blocked"] is True
    assert sd["pass_rate_before"] == 1.0
    assert sd["pass_rate_after"] == 0.5
    assert sd["pass_rate_delta"] == -0.5
    assert sd["newly_failed_cases"] == ["gc-sla"]
    assert sd["token_cost_before"] == 500 and sd["token_cost_after"] == 1800 and sd["token_cost_delta"] == 1300
    drift_kinds = {d["kind"] for d in sd["trajectory_drift_findings"]}
    assert "tool_set_drift" in drift_kinds and "step_inflation" in drift_kinds

    # operate_patrol 态势自动感知 shadow_diff_regression_blocked 并触发告警！
    p_sum = operate_patrol.summarize_patrol(data_dir, eid)
    assert p_sum["alert_active"] is True
    assert p_sum["golden_shadow_diff"]["regression_blocked"] is True

    # 阴性对照：篡改基线 EvalRun 1 字节 -> Shadow-Diff 必须 fail-closed 409 integrity_error
    base_file = eval_evidence.eval_run_path(data_dir, eid, "base-r1")
    base_file.write_bytes(base_file.read_bytes() + b" ")
    r_bad = client.post(
        f"/api/fde/engagements/{eid}/shadow-diffs",
        headers={"X-Console-Token": tok},
        json={"baseline_run_id": "base-r1", "candidate_run_id": sd["candidate_run_id"]},
    )
    assert r_bad.status_code == 409
    assert r_bad.json()["error"]["code"] == "integrity_error"


def test_53_persistent_domains_ha_cross_pod_migration_and_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 ≥53 域（100% HA 注册表）、File→SQLite-HA 迁移及空盘 Pod B 跨节点读取验真（0 新增 PG 表）。"""
    total_domains = len(state_io.PERSISTENT_STATE_REGISTRY)
    assert total_domains >= 53
    assert "golden_eval_case" in state_io.REGISTRY_BY_DOMAIN_ID
    assert "shadow_diff_report" in state_io.REGISTRY_BY_DOMAIN_ID
    cov = state_io.ha_domain_coverage_report(tmp_path)
    assert cov["total_persistent_domains"] == total_domains
    assert cov["ha_wired_domains"] == total_domains
    assert cov["coverage_percent"] == 100.0
    assert cov["remaining_local_only_domains"] == []

    # 1) File-First 写入黄金用例 + Shadow-Diff
    src_dir = tmp_path / "src_file_first"
    eid = _seed_engagement(src_dir, eid="eng-ha53")
    ws = tmp_path / "ws_ha"
    ws.mkdir()
    (ws / "out.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    gc = golden_eval.create_golden_case(
        src_dir,
        eid,
        case_id="gc-ha1",
        title="HA 跨节点校验",
        assertions=[{"type": "json_path_equals", "path": "out.json", "json_path": "ok", "expected": True}],
    )["golden_case"]
    eval_evidence.execute_eval_run(src_dir, eid, run_id="r-base", suite_name="ha", workspace=ws, cases=[gc["eval_case"]])
    eval_evidence.execute_eval_run(src_dir, eid, run_id="r-cand", suite_name="ha", workspace=ws, cases=[gc["eval_case"]])
    sd = golden_eval.run_shadow_diff(src_dir, eid, baseline_run_id="r-base", candidate_run_id="r-cand")["shadow_diff"]

    # 2) 无损迁移至全新 SQLite-HA 库
    ha_db = tmp_path / "ha53.sqlite3"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    repo.ensure_schema()
    mig = pg_snapshot.migrate_file_to_ha_repository(src_dir, repo, dry_run=False, verify=True)
    assert mig["ok"] is True and mig["post_verify_passed"] is True
    assert mig["migrated_counts_by_namespace"]["golden_eval_case"] == 1
    assert mig["migrated_counts_by_namespace"]["shadow_diff_report"] == 1
    repo.close()

    # 3) 空盘 Pod B 挂载同一 HA 库，直接读取 golden_cases 与 shadow_diffs 全量通过验真
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    fde_repo.reset_active_repository_cache()
    try:
        pod_b = tmp_path / "empty_pod_b"
        pod_b.mkdir()
        cases_b = golden_eval.list_golden_cases(pod_b, eid)
        diffs_b = golden_eval.list_shadow_diffs(pod_b, eid)
        assert len(cases_b) == 1 and cases_b[0]["compiled_sha256"] == gc["compiled_sha256"]
        assert len(diffs_b) == 1 and diffs_b[0]["report_sha256"] == sd["report_sha256"]
    finally:
        monkeypatch.undo()
        fde_repo.reset_active_repository_cache()


def test_portal_attestation_delivery_verification_zero_snapshot_drift_and_zero_leak(tmp_path: Path) -> None:
    """验证甲方独立 /api/portal/attestation 暴露脱敏验证铁证、0% engagement 快照漂移、0 源码/路径内泄、portal_only 404。"""
    data_dir = tmp_path / "data"
    eid = _seed_engagement(data_dir, eid="eng-portal-att")

    # 1) 发布客户 Portal 快照并建立客户会话
    portal_snapshots.publish_release(data_dir, eid, published_by="lead@local")
    inv = portal_admin.issue_client_invite(
        data_dir,
        engagement_id=eid,
        email="buyer@client.example",
        name="Client Buyer",
        role="client_approver",
        approval_role="business",
        created_by="lead@local",
    )
    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    master_tok = app.get_token()
    client = TestClient(asgi_app.create_asgi_app(app))
    r_redeem = client.post("/api/portal/auth/redeem", json={"token": inv.token})
    assert r_redeem.status_code == 200
    snap_before = client.get("/api/portal/engagement").json()["snapshot_sha256"]
    assert len(snap_before) == 64

    # 2) 新增黄金集 + Shadow-Diff IMPROVED + 已批准验真代码补丁
    ws_repo = tmp_path / "secret_customer_repo"
    (ws_repo / "src").mkdir(parents=True)
    (ws_repo / "src" / "internal_algo.py").write_text("SECRET_CONST = 42\ndef calc(x):\n    return x + 1\n", encoding="utf-8")
    rev = team_auth.create_operator(data_dir, operator_id="op-rev-p", email="internal.rev@corp.local", name="Rev", role="reviewer")
    disp = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=ws_repo,
        patch_edits=[{"path": "src/internal_algo.py", "search": "return x + 1", "replace": "return x + 2"}],
        run_docker_tests=False,
        actor="internal.builder@corp.local",
    )
    ac_rid = disp["ac_run"]["run_id"]
    assert client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{ac_rid}/review",
        headers={"X-Console-Token": rev["token"]},
        json={"decision": "approved", "review_note": "approved"},
    ).status_code == 200

    ws_fail = tmp_path / "ws_f"
    ws_pass = tmp_path / "ws_p"
    ws_fail.mkdir()
    ws_pass.mkdir()
    (ws_fail / "m.json").write_text(json.dumps({"score": 0.4}), encoding="utf-8")
    (ws_pass / "m.json").write_text(json.dumps({"score": 0.99}), encoding="utf-8")
    gc = golden_eval.create_golden_case(
        data_dir,
        eid,
        case_id="gc-p1",
        title="准确率 >= 0.95",
        assertions=[{"type": "json_numeric_range", "path": "m.json", "json_path": "score", "min_value": 0.95}],
    )["golden_case"]
    eval_evidence.execute_eval_run(data_dir, eid, run_id="b-1", suite_name="s", workspace=ws_fail, cases=[gc["eval_case"]])
    eval_evidence.execute_eval_run(data_dir, eid, run_id="c-1", suite_name="s", workspace=ws_pass, cases=[gc["eval_case"]])
    golden_eval.run_shadow_diff(data_dir, eid, baseline_run_id="b-1", candidate_run_id="c-1")

    # 3) 校验 GET /api/portal/engagement 快照 SHA 0% 漂移！
    snap_after = client.get("/api/portal/engagement").json()["snapshot_sha256"]
    assert snap_after == snap_before

    # 4) 校验独立 GET /api/portal/attestation 暴露脱敏铁证且 0 源码/路径/内部邮箱泄露
    r_att = client.get("/api/portal/attestation")
    assert r_att.status_code == 200
    att_text = r_att.text
    dva = r_att.json()["delivery_verification_attestation"]
    assert dva["status"] == "verified"
    assert dva["golden_case_count"] == 1
    assert dva["latest_shadow_diff"]["verdict"] == "IMPROVED"
    assert dva["latest_shadow_diff"]["pass_rate_before"] == 0.0
    assert dva["latest_shadow_diff"]["pass_rate_after"] == 1.0
    assert dva["latest_shadow_diff"]["newly_failed_count"] == 0
    assert dva["verified_patch_count"] == 1
    assert dva["verified_patches"][0]["sod_approved"] is True
    assert dva["verified_patches"][0]["tier0_passed"] is True
    assert "SECRET_CONST" not in att_text
    assert "internal_algo.py" not in att_text
    assert "internal.builder@corp.local" not in att_text
    assert "internal.rev@corp.local" not in att_text
    assert "secret_customer_repo" not in att_text

    # 5) portal_only=True 隔离：内部 golden-cases / shadow-diffs 端点物理 404
    portal_only_client = TestClient(asgi_app.create_asgi_app(app, portal_only=True))
    assert portal_only_client.get(f"/api/fde/engagements/{eid}/golden-cases", headers={"X-Console-Token": master_tok}).status_code == 404
    assert portal_only_client.get(f"/api/fde/engagements/{eid}/shadow-diffs", headers={"X-Console-Token": master_tok}).status_code == 404


def test_bandi_cli_lazy_golden_shadow_diff_and_zero_eager_v2_imports(tmp_path: Path) -> None:
    """验证 scripts/bandi.py 零急加载 v2.*、bandi golden / shadow-diff 实跑与回归退出码 2 阻断。"""
    repo_root = Path(__file__).resolve().parents[2]
    bandi_py = repo_root / "scripts" / "bandi.py"

    # 1) 干净子进程验证导入 scripts/bandi.py 与解析 --help 导入 0 个 v2.* 模块
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                f"import sys; sys.path.insert(0, {str(repo_root / 'scripts')!r}); "
                "import bandi; "
                "loaded = [m for m in sys.modules if m == 'v2' or m.startswith('v2.')]; "
                "assert not loaded, f'eager v2 imports: {loaded}'; "
                "print('ZERO_EAGER_V2_OK')"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert probe.returncode == 0, probe.stdout + probe.stderr
    assert "ZERO_EAGER_V2_OK" in probe.stdout

    # 2) 实跑 bandi golden compile / list 与 bandi shadow-diff run（含退出码 2 回归阻断）
    data_dir = tmp_path / "cli_data"
    eid = _seed_engagement(data_dir, eid="eng-cli")
    p_comp = subprocess.run(
        [
            sys.executable,
            str(bandi_py),
            "golden",
            "compile",
            "--engagement",
            eid,
            "--data-dir",
            str(data_dir),
            "--source-type",
            "sla_log_anomaly",
            "--source-id",
            "sla-cli-01",
            "--target-path",
            "sla.json",
            "--metric-path",
            "p95_ms",
            "--max-threshold",
            "150",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p_comp.returncode == 0, p_comp.stdout + p_comp.stderr
    comp_doc = json.loads(p_comp.stdout)
    assert comp_doc["ok"] is True

    ws_ok = tmp_path / "ws_ok"
    ws_bad = tmp_path / "ws_bad"
    ws_ok.mkdir()
    ws_bad.mkdir()
    (ws_ok / "sla.json").write_text(json.dumps({"p95_ms": 95}), encoding="utf-8")
    (ws_bad / "sla.json").write_text(json.dumps({"p95_ms": 320}), encoding="utf-8")
    eval_evidence.execute_eval_run(
        data_dir, eid, run_id="cli-base", suite_name="sla", workspace=ws_ok, cases=[comp_doc["golden_case"]["eval_case"]]
    )

    p_sd_fail = subprocess.run(
        [
            sys.executable,
            str(bandi_py),
            "shadow-diff",
            "run",
            "--engagement",
            eid,
            "--data-dir",
            str(data_dir),
            "--baseline",
            "cli-base",
            "--workspace",
            str(ws_bad),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p_sd_fail.returncode == 2
    assert json.loads(p_sd_fail.stdout)["shadow_diff"]["verdict"] == "REGRESSION_BLOCKED"

    p_sd_ok = subprocess.run(
        [
            sys.executable,
            str(bandi_py),
            "shadow-diff",
            "run",
            "--engagement",
            eid,
            "--data-dir",
            str(data_dir),
            "--baseline",
            "cli-base",
            "--workspace",
            str(ws_ok),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p_sd_ok.returncode == 0, p_sd_ok.stdout + p_sd_ok.stderr
    assert json.loads(p_sd_ok.stdout)["shadow_diff"]["verdict"] == "PASS_EQUIVALENT"


def test_codex_redteam_hardening_all_24_findings(tmp_path: Path) -> None:
    """全面锁死 Codex (GPT) 24 项审查发现（覆盖 Wave 1 残留 4 项与 Wave 2 全部 20 项）。"""
    import threading
    import urllib.request
    from v2.fde import patch_docker_runner, patch_handoff_pack, worker_spi

    # --- A. runner.py 加固 (#3, #4, #9, #10, #11, #21) ---
    ws = tmp_path / "ws_codex"
    ws.mkdir()
    # #3: 300 KiB 大文件（> 256 KiB）全量流式匹配，绝不截断误判；regex 超 256 KiB 返回 UNKNOWN
    big_payload = ("OK_LINE\n" * 35_000) + "TAIL_SECRET_MARKER\n"
    assert len(big_payload.encode("utf-8")) > 260_000
    (ws / "big.log").write_text(big_payload, encoding="utf-8")
    c_big_contains = eval_runner.EvalCase.from_dict(
        {"case_id": "big1", "task_id": "t", "assertions": [{"type": "file_contains", "path": "big.log", "contains": "TAIL_SECRET_MARKER"}]}
    )
    assert eval_runner.run_case(c_big_contains, ws).verdict == "PASS"
    c_big_not = eval_runner.EvalCase.from_dict(
        {"case_id": "big2", "task_id": "t", "assertions": [{"type": "file_not_contains", "path": "big.log", "not_contains": "TAIL_SECRET_MARKER"}]}
    )
    assert eval_runner.run_case(c_big_not, ws).verdict == "FAIL"
    c_big_re = eval_runner.EvalCase.from_dict(
        {"case_id": "big3", "task_id": "t", "assertions": [{"type": "regex_match", "path": "big.log", "pattern": "TAIL_SECRET", "negate": True}]}
    )
    assert eval_runner.run_case(c_big_re, ws).verdict == "UNKNOWN"

    # #4 & #21: NaN 拒绝、int64 无损 Decimal 比较、嵌套 JSON bool!=int
    (ws / "num.json").write_text(
        '{"nan_v": NaN, "big_int": 9007199254740993, "nested": {"enabled": true}}',
        encoding="utf-8",
    )
    c_nan = eval_runner.EvalCase.from_dict(
        {"case_id": "nan1", "task_id": "t", "assertions": [{"type": "json_numeric_range", "path": "num.json", "json_path": "nan_v", "max_value": 100}]}
    )
    assert eval_runner.run_case(c_nan, ws).verdict == "FAIL"
    c_int64 = eval_runner.EvalCase.from_dict(
        {
            "case_id": "i64",
            "task_id": "t",
            "assertions": [{"type": "json_numeric_range", "path": "num.json", "json_path": "big_int", "max_value": 9007199254740992}],
        }
    )
    assert eval_runner.run_case(c_int64, ws).verdict == "FAIL"
    c_nested_bool = eval_runner.EvalCase.from_dict(
        {"case_id": "nb", "task_id": "t", "assertions": [{"type": "json_path_equals", "path": "num.json", "json_path": "nested", "expected": {"enabled": 1}}]}
    )
    assert eval_runner.run_case(c_nested_bool, ws).verdict == "FAIL"
    with pytest.raises(eval_runner.EvalError):
        eval_runner.EvalCase.from_dict(
            {"case_id": "badnan", "task_id": "t", "assertions": [{"type": "json_numeric_range", "path": "num.json", "json_path": "big_int", "max_value": "NaN"}]}
        )

    # #9, #10, #11: 顶层 total_tokens 生效、未知规则字段拒绝、"false" 字符串拒绝、Unicode 数字不崩溃
    (ws / "traj_top.json").write_text(json.dumps({"tool_trace": ["list_files"], "total_tokens": 5000}), encoding="utf-8")
    c_top_tok = eval_runner.EvalCase.from_dict(
        {"case_id": "tok", "task_id": "t", "assertions": [{"type": "trajectory_assert", "path": "traj_top.json", "trajectory_rules": {"max_total_tokens": 1000}}]}
    )
    assert eval_runner.run_case(c_top_tok, ws).verdict == "FAIL"
    with pytest.raises(eval_runner.EvalError):
        eval_runner.EvalCase.from_dict(
            {"case_id": "unk", "task_id": "t", "assertions": [{"type": "trajectory_assert", "path": "traj_top.json", "trajectory_rules": {"max_stepz": 5}}]}
        )
    with pytest.raises(eval_runner.EvalError):
        eval_runner.EvalCase.from_dict(
            {"case_id": "strneg", "task_id": "t", "assertions": [{"type": "regex_match", "path": "big.log", "pattern": "OK", "negate": "false"}]}
        )
    (ws / "arr.json").write_text(json.dumps(["a", "b"]), encoding="utf-8")
    c_uni_idx = eval_runner.EvalCase.from_dict(
        {"case_id": "ui", "task_id": "t", "assertions": [{"type": "json_path_equals", "path": "arr.json", "json_path": "²", "expected": "a"}]}
    )
    assert eval_runner.run_case(c_uni_idx, ws).verdict == "FAIL"

    # --- B. golden_eval.py + 双栈 + Portal + HA 导出 (#1, #2, #5, #8, #12, #13, #14, #15, #16, #20, #22, #23) ---
    data_dir = tmp_path / "data_codex"
    eid = _seed_engagement(data_dir, eid="eng-codex")
    app = http_app.FdeApp(data_dir=data_dir, require_read_auth=False)
    tok = app.get_token()
    client = TestClient(asgi_app.create_asgi_app(app))

    # #15: 不存在项目返回 404 not_found
    r_nf = client.post(
        "/api/fde/engagements/nonexistent-eid/golden-cases",
        headers={"X-Console-Token": tok},
        json={"title": "x", "assertions": [{"type": "file_exists", "path": "a.txt"}]},
    )
    assert r_nf.status_code == 404 and r_nf.json()["error"]["code"] == "not_found"

    # #8: 断言字面量含 PII/宿主机路径直接拒收 pii_in_text (400)，绝不静默改写匹配值
    r_pii = client.post(
        f"/api/fde/engagements/{eid}/golden-cases",
        headers={"X-Console-Token": tok},
        json={"title": "pii-lit", "assertions": [{"type": "file_not_contains", "path": "a.txt", "not_contains": "alice@corp.com"}]},
    )
    assert r_pii.status_code == 400 and r_pii.json()["error"]["code"] == "pii_in_text"

    # #22: 规范化后算指纹（min vs min_value、200 vs 200.0 幂等去重）
    g_a = golden_eval.create_golden_case(
        data_dir, eid, title="norm-1", assertions=[{"type": "json_numeric_range", "path": "m.json", "json_path": "v", "min": 200}]
    )
    g_b = golden_eval.create_golden_case(
        data_dir, eid, title="norm-2", assertions=[{"type": "json_numeric_range", "path": "m.json", "json_path": "v", "min_value": 200.0}]
    )
    assert g_b["idempotent"] is True and g_b["golden_case"]["case_id"] == g_a["golden_case"]["case_id"]

    # #1, #2, #13, #14: 删基线失败用例阻断 + 定义指纹篡改阻断 + 重复 diff_id 409 + 单调 sequence 排序 + 候选源互斥
    ws_b = tmp_path / "ws_b"
    ws_b.mkdir()
    (ws_b / "m.json").write_text(json.dumps({"a": 1, "b": 999}), encoding="utf-8")
    c_a = eval_runner.EvalCase.from_dict({"case_id": "ca", "task_id": "t", "assertions": [{"type": "json_numeric_range", "path": "m.json", "json_path": "a", "max_value": 10}]})
    c_b = eval_runner.EvalCase.from_dict({"case_id": "cb", "task_id": "t", "assertions": [{"type": "json_numeric_range", "path": "m.json", "json_path": "b", "max_value": 10}]})
    c_a_loose = eval_runner.EvalCase.from_dict({"case_id": "ca", "task_id": "t", "assertions": [{"type": "json_numeric_range", "path": "m.json", "json_path": "a", "max_value": 9999}]})
    eval_evidence.execute_eval_run(data_dir, eid, run_id="b-ab", suite_name="s", workspace=ws_b, cases=[c_a, c_b])
    eval_evidence.execute_eval_run(data_dir, eid, run_id="c-only-a", suite_name="s", workspace=ws_b, cases=[c_a])
    eval_evidence.execute_eval_run(data_dir, eid, run_id="c-loose", suite_name="s", workspace=ws_b, cases=[c_a_loose, c_b])

    # 删掉基线失败用例 cb 妄图刷绿 -> 必须判 REGRESSION_BLOCKED！
    sd_del = golden_eval.run_shadow_diff(data_dir, eid, baseline_run_id="b-ab", candidate_run_id="c-only-a", diff_id="diff-fixed-1")["shadow_diff"]
    assert sd_del["verdict"] == "REGRESSION_BLOCKED" and "cb" in sd_del["missing_baseline_cases"]
    assert sd_del["sequence"] == 1
    assert isinstance(sd_del["latency_delta_ms"], int)

    # #1: 重复 diff_id 必须 409 already_exists 不覆盖
    with pytest.raises(golden_eval.GoldenEvalError) as exc_dup:
        golden_eval.run_shadow_diff(data_dir, eid, baseline_run_id="b-ab", candidate_run_id="c-only-a", diff_id="diff-fixed-1")
    assert exc_dup.value.code == "already_exists"

    # #2: 同 case_id 偷换宽松断言 -> case_definition_mismatch (409)
    with pytest.raises(golden_eval.GoldenEvalError) as exc_fp:
        golden_eval.run_shadow_diff(data_dir, eid, baseline_run_id="b-ab", candidate_run_id="c-loose")
    assert exc_fp.value.code == "case_definition_mismatch"

    # #13: candidate_run_id 与 candidate_workspace 互斥
    with pytest.raises(golden_eval.GoldenEvalError) as exc_mut:
        golden_eval.run_shadow_diff(data_dir, eid, baseline_run_id="b-ab", candidate_run_id="c-only-a", candidate_workspace=ws_b)
    assert exc_mut.value.code == "invalid"

    # #14: 同秒第二份报告（故意用字典序更小的 diff_id）仍按 sequence=2 排第一！
    sd2 = golden_eval.run_shadow_diff(data_dir, eid, baseline_run_id="b-ab", candidate_run_id="b-ab", diff_id="aaaa-second")["shadow_diff"]
    assert sd2["sequence"] == 2
    diffs_all = golden_eval.list_shadow_diffs(data_dir, eid)
    assert diffs_all[0]["diff_id"] == "aaaa-second" and diffs_all[1]["diff_id"] == "diff-fixed-1"

    # #24: 真实 run_engagement_patrol 联动 shadow_diff_regression_blocked
    sd_block = golden_eval.run_shadow_diff(data_dir, eid, baseline_run_id="b-ab", candidate_run_id="c-only-a", diff_id="diff-block-3")["shadow_diff"]
    assert sd_block["regression_blocked"] is True
    eng_ws = data_dir / "fde" / "engagements" / eid / "patrol_ws"
    eng_ws.mkdir(parents=True)
    (eng_ws / "ok.txt").write_text("ok\n", encoding="utf-8")
    operate_patrol.save_patrol_config(
        data_dir,
        eid,
        suite_name="p",
        workspace_subdir="patrol_ws",
        cases=[{"case_id": "p1", "task_id": "pt", "assertions": [{"type": "file_exists", "path": "ok.txt"}]}],
    )
    pr = operate_patrol.run_engagement_patrol(data_dir, eid, notify=False)["patrol_run"]
    assert pr["status"] == "alert" and "shadow_diff_regression_blocked" in pr["drift_reasons"]

    # #20: export_engagement_to_files 导出 golden_eval_case / shadow_diff_report / eval_run_doc
    ha_db = tmp_path / "exp20.sqlite3"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    repo.ensure_schema()
    pg_snapshot.migrate_file_to_ha_repository(data_dir, repo, dry_run=False, verify=True)
    exported_dir = tmp_path / "exported_eng"
    exp_res = pg_snapshot.export_engagement_to_files(repo, eid, exported_dir)
    repo.close()
    assert exp_res["eval_docs_exported"] >= 4
    assert len(golden_eval.list_golden_cases(exported_dir, eid)) == 1
    assert len(golden_eval.list_shadow_diffs(exported_dir, eid)) == 3

    # #5 & #23 & #18 & #24: 篡改已批准补丁文件 -> attestation 立即失效；disabled Docker 补丁包双引擎验真 + bandi verify
    ws_p = tmp_path / "ws_patch_c"
    (ws_p / "src").mkdir(parents=True)
    (ws_p / "src" / "x.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    rev = team_auth.create_operator(data_dir, operator_id="op-rev-c24", email="rev.c24@local", name="Rev", role="reviewer")
    disp_p = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_patch_proposal",
        workspace=ws_p,
        patch_edits=[{"path": "src/x.py", "search": "return 1", "replace": "return 2"}],
        run_docker_tests=True,  # 默认未开 BANDI_ENABLE_PATCH_DOCKER_VERIFIER -> tier1.status == "disabled"
        actor="builder.c24@local",
        env={},
    )
    prid = disp_p["ac_run"]["run_id"]
    assert client.post(
        f"/api/fde/engagements/{eid}/ac-runs/{prid}/review",
        headers={"X-Console-Token": rev["token"]},
        json={"decision": "approved", "review_note": "ok"},
    ).status_code == 200
    # #18: tier1.status == "disabled" 的交接包必须通过 Python & Rust & bandi verify！
    pack_zip = tmp_path / "disabled_t1_pack.zip"
    patch_handoff_pack.build_patch_handoff_pack(data_dir, eid, prid, out_zip=pack_zip, error_cls=patch_sandbox.PatchSandboxError)
    assert patch_handoff_pack.verify_patch_handoff_pack(pack_zip, prefer_rust=False)["ok"] is True
    assert patch_handoff_pack.verify_patch_handoff_pack(pack_zip, prefer_rust=True)["ok"] is True
    repo_root = Path(__file__).resolve().parents[2]
    p_vf = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "bandi.py"), "verify", str(pack_zip), "--json"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p_vf.returncode == 0, p_vf.stdout + p_vf.stderr
    assert json.loads(p_vf.stdout)["kind"] == "patch_handoff_pack"

    # 篡改磁盘上该补丁的 patch.diff -> Portal attestation 必须立刻撤销信任并标 degraded！
    att_ok = golden_eval.build_portal_delivery_verification_attestation(data_dir, eid)
    assert att_ok["verified_patch_count"] == 1 and att_ok["invalidated_patch_count"] == 0
    patch_disk = data_dir / "fde" / "engagements" / eid / disp_p["ac_run"]["patch_proposal"]["patch_ref"]
    patch_disk.write_bytes(patch_disk.read_bytes() + b"\n# tamper\n")
    att_bad = golden_eval.build_portal_delivery_verification_attestation(data_dir, eid)
    assert att_bad["verified_patch_count"] == 0 and att_bad["invalidated_patch_count"] == 1
    assert att_bad["patch_verification_status"] == "degraded"

    # #19: Node 测试全 skipped 时 parse_tests_executed_count 必须返回 0
    assert patch_docker_runner.parse_tests_executed_count("node_test", "# tests 3\n# pass 0\n# fail 0\n# skipped 3\n") == 0
    assert patch_docker_runner.parse_tests_executed_count("node_test", "# tests 3\n# pass 2\n# fail 0\n# skipped 1\n") == 2

    # #16: 真实 WSGI 服务器与 ASGI 双栈对照（GET /golden-cases 与 /shadow-diffs）
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/fde/engagements/{eid}/golden-cases",
            headers={"X-Console-Token": tok},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["count"] == 1
    finally:
        srv.shutdown()
        srv.server_close()

    # #17: TDRL 第 1 轮 Tier-0 阻断 -> 第 2 轮解析失败 -> 第 3 轮修对，绝不复用第 1 轮旧补丁误触发 stalled_duplicate_patch
    calls = {"n": 0}
    def _fake_tdrl_loop(prompt: str, **_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"success": True, "text": json.dumps({"summary": "bad", "edits": [{"path": "src/x.py", "search": "return 1", "replace": "return eval('1')"}]})}
        if calls["n"] == 2:
            return {"success": True, "text": "not valid json at all"}
        return {"success": True, "text": json.dumps({"summary": "fixed", "edits": [{"path": "src/x.py", "search": "return 1", "replace": "return 42"}]})}

    from v2.fde import local_executor
    orig_loop = local_executor.run_local_readonly_tool_loop
    local_executor.run_local_readonly_tool_loop = _fake_tdrl_loop  # type: ignore[assignment]
    try:
        adapter = worker_spi.LocalPatchProposalAdapter()
        spec = worker_spi.WorkerTaskSpec(
            run_id="acrun_tdrl17",
            engagement_id=eid,
            ac_id="AC-1",
            data_level="L2",
            mode="local_patch_proposal",
            fde_role="builder",
            builder_agent_id="ag-local",
            builder_model_family="qwen",
            executor="worker:local-qwen",
            instruction="fix",
            context_sha256="a" * 64,
            context_prompt="prompt",
            context_bundle={},
            workspace=ws_p,
            max_repair_rounds=2,
            run_docker_tests=False,
        )
        h = adapter.start(spec)
        rec = adapter.collect_receipt(h)
        assert rec["status"] == "completed"
        assert calls["n"] == 3
        assert len(rec["patch_proposal"]["attempt_history"]) == 3
        assert rec["patch_proposal"]["attempt_history"][1]["phase"] == "parse_or_anchor_error"
        assert rec["patch_proposal"]["tdrl_stopped_reason"] == ""
    finally:
        local_executor.run_local_readonly_tool_loop = orig_loop  # type: ignore[assignment]

    # #24: 真实 `bandi --help` 子进程零 v2.* 导入探针
    p_help = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                f"import sys; sys.path.insert(0, {str(repo_root / 'scripts')!r})\n"
                "import bandi\n"
                "try:\n bandi.main(['--help'])\nexcept SystemExit:\n pass\n"
                "loaded = [m for m in sys.modules if m == 'v2' or m.startswith('v2.')]; "
                "assert not loaded, f'eager v2 on --help: {loaded}'; "
                "print('HELP_ZERO_V2_OK')"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert p_help.returncode == 0 and "HELP_ZERO_V2_OK" in p_help.stdout
