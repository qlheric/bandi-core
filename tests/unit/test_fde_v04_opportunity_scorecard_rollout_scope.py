"""v0.4 端到端单测与 HTTP/CLI 集成测试：
1. D-029 Data Opportunity Map（缺省 L3 fail-closed、排序、阻塞、损坏 fail-closed、版本递增）
2. D-035/D-033/D-037 七维验收记分卡 + E0-E4 + Goodhart 护栏 + Adoption + Operate 30/60/90 天复盘
3. D-046 四段渐进灰度晋级防跳段与高风险不可逆动作禁自动 Full Cutover
4. D-012 操作员 Engagement 级数据范围硬隔离（跨项目 GET/POST 403、列表过滤、空范围兼容）
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from v2.console import server as console_server
from v2.fde import api as fde_api
from v2.fde import change_quota_realism, data_opportunity, poc_shadow, team_auth, value_operate, writer
from v2.portal import change_requests as portal_cr

REPO_ROOT = Path(__file__).resolve().parents[2]
FDE_CLI = REPO_ROOT / "scripts" / "fde.py"


def _sample_dimensions(score: int = 85) -> dict[str, dict[str, Any]]:
    return {
        "ac": {"score": score, "evidence_level": "E3", "gate_type": "hard_gate", "note": "AC 覆盖"},
        "dod": {"score": score, "evidence_level": "E3", "gate_type": "hard_gate", "note": "门禁齐备"},
        "adoption": {"score": score, "evidence_level": "E2", "gate_type": "scorecard", "note": "周审嵌入"},
        "value": {"score": score, "evidence_level": "E1", "gate_type": "post_launch_review", "note": "30/60/90 追踪"},
        "risk_compliance": {"score": score, "evidence_level": "E3", "gate_type": "hard_gate", "note": "脱敏隔离"},
        "operability": {"score": score, "evidence_level": "E3", "gate_type": "scorecard", "note": "监控回滚"},
        "economics": {"score": score, "evidence_level": "E2", "gate_type": "scorecard", "note": "算力可控"},
    }


def _http_json(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={
            "X-Console-Token": token,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {"raw": raw}
        return exc.code, payload


def _seed_engagements(data_dir: Path, ids: tuple[str, ...] = ("eng-a", "eng-b")) -> None:
    for eid in ids:
        writer.create_engagement(
            data_dir,
            tenant_id="tenant-v04",
            engagement_id=eid,
            customer=f"Customer-{eid}",
            title=f"Title-{eid}",
            data_level="L2",
        )


# ---------------------------------------------------------------- 1. D-029 Data Opportunity Map


def test_data_opportunity_defaults_missing_level_to_l3_and_ranks(tmp_path: Path) -> None:
    _seed_engagements(tmp_path, ("eng-opp",))
    saved = data_opportunity.save_data_opportunity_map(
        tmp_path,
        "eng-opp",
        summary="进场首周数据源盘点",
        assessed_by="fde@local",
        sources=[
            {
                "source_id": "src-low",
                "name": "历史工单导出",
                "system_type": "spreadsheet",
                "data_level": "L1",
                "access_mode": "desensitized_export",
                "quality_score": 3,
                "opportunity_score": 2,
                "pain_point": "手工归类慢",
                "proposed_use_case": "自动标签",
            },
            {
                "source_id": "src-high",
                "name": "生产慢查询脱敏包",
                "system_type": "database",
                # 故意省略 data_level，验证 D-007/D-029 默认 L3 fail-closed
                "access_mode": "readonly_replica",
                "quality_score": 5,
                "opportunity_score": 5,
                "pain_point": "核心表全表扫描",
                "proposed_use_case": "只读索引优化顾问",
            },
            {
                "source_id": "src-blocked",
                "name": "未授权核心账务库",
                "system_type": "database",
                "data_level": "L3",
                "access_mode": "blocked",
                "quality_score": 5,
                "opportunity_score": 5,
                "pain_point": "无只读账号",
                "proposed_use_case": "暂缓",
                "blockers": ["安全评审未批"],
            },
        ],
    )
    assert saved["version"] == 1
    assert saved["status"] == "ready"
    assert saved["ready_for_ard"] is True
    assert saved["highest_data_level"] == "L3"
    assert saved["accessible_count"] == 2
    assert saved["blocked_sources"] == ["src-blocked"]
    assert saved["top_opportunities"][0]["source_id"] == "src-high"
    assert saved["top_opportunities"][0]["data_level"] == "L3"
    assert saved["top_opportunities"][0]["priority_score"] == 25

    # 第二次保存自动递增 version
    v2 = data_opportunity.save_data_opportunity_map(
        tmp_path,
        "eng-opp",
        summary="所有源均阻塞",
        sources=[
            {
                "source_id": "src-only-blocked",
                "name": "受限源",
                "system_type": "api",
                "data_level": "L2",
                "access_mode": "blocked",
                "quality_score": 4,
                "opportunity_score": 4,
                "pain_point": "无权限",
                "proposed_use_case": "等待开通",
            }
        ],
    )
    assert v2["version"] == 2
    assert v2["ready_for_ard"] is False
    assert v2["status"] == "blocked"
    assert "all_sources_blocked" in v2["blocked_reasons"]

    # 损坏文件 fail-closed
    data_opportunity.data_opportunity_path(tmp_path, "eng-opp").write_text("{corrupt", encoding="utf-8")
    loaded = data_opportunity.load_data_opportunity_map(tmp_path, "eng-opp")
    assert loaded is not None
    assert loaded["status"] == "corrupt"
    assert loaded["ready_for_ard"] is False
    assert loaded["highest_data_level"] == "L3"
    assert loaded["error"] == "data_opportunity_corrupt"


# ---------------------------------------------------------------- 2. D-035/D-033/D-037 七维记分卡与复盘


def test_scorecard_goodhart_operate_readiness_and_post_launch_reviews(tmp_path: Path) -> None:
    _seed_engagements(tmp_path, ("eng-sc",))

    # 缺 Goodhart 护栏必须被拒
    with pytest.raises(value_operate.ValueOperateError) as exc_info:
        value_operate.save_scorecard(
            tmp_path,
            "eng-sc",
            dimensions=_sample_dimensions(),
            goodhart_guardrails=[],
            adoption_plan={"stage": "assisted", "embedded_workflow": "周审", "target_rate": 0.7},
            operate_config={
                "monitoring_enabled": True,
                "regression_suite_ref": "tests/reg.py",
                "drift_check_enabled": True,
                "sla_target": "99.5%",
                "rollback_runbook_ref": "docs/runbook.md",
            },
        )
    assert exc_info.value.code == "invalid"

    # 缺监控与回归时 operate_readiness 必须为 False（D-037：没有监控/回归不算生产级）
    sc_not_ready = value_operate.save_scorecard(
        tmp_path,
        "eng-sc",
        dimensions=_sample_dimensions(80),
        goodhart_guardrails=["禁止仅以推荐数量考核，必须抽样核对误报率 <= 5%"],
        adoption_plan={"stage": "assisted", "embedded_workflow": "DBA 工单流", "target_rate": 0.7},
        operate_config={
            "monitoring_enabled": False,
            "regression_suite_ref": "",
            "drift_check_enabled": True,
            "sla_target": "99.5%",
            "rollback_runbook_ref": "docs/runbook.md",
        },
    )
    assert sc_not_ready["operate_readiness"] is False
    assert "monitoring_disabled" in sc_not_ready["operate_missing"]
    assert "regression_suite_missing" in sc_not_ready["operate_missing"]

    # 补齐全部 D-037 生产级配置后 operate_readiness=True
    sc_ready = value_operate.save_scorecard(
        tmp_path,
        "eng-sc",
        dimensions=_sample_dimensions(90),
        goodhart_guardrails=["误报率 <= 5%"],
        adoption_plan={"stage": "supervised", "embedded_workflow": "DBA 工单流", "target_rate": 0.8, "current_rate": 0.65},
        operate_config={
            "monitoring_enabled": True,
            "regression_suite_ref": "tests/unit/test_fde_index_advisor.py",
            "drift_check_enabled": True,
            "sla_target": "P95 < 5s",
            "rollback_runbook_ref": "docs/runbook.md#rollback",
        },
    )
    assert sc_ready["operate_readiness"] is True
    assert sc_ready["average_score"] == 90.0

    # P0 事故或回归失败时禁止 decision=continue
    with pytest.raises(value_operate.ValueOperateError) as exc_p0:
        value_operate.record_post_launch_review(
            tmp_path,
            "eng-sc",
            review_id="rev-bad",
            window="30d",
            actual_adoption_rate=0.72,
            value_summary="有 P0 故障",
            regression_passed=True,
            drift_detected=False,
            incidents={"p0": 1, "p1": 0, "p2": 0, "p3": 0},
            decision="continue",
        )
    assert exc_p0.value.code == "invalid"

    # 正常追加 30d 与 60d 复盘
    r30 = value_operate.record_post_launch_review(
        tmp_path,
        "eng-sc",
        review_id="rev-30d",
        window="30d",
        actual_adoption_rate=0.78,
        value_summary="慢查询分析耗时下降 55%",
        regression_passed=True,
        drift_detected=False,
        decision="continue",
    )
    assert r30["window"] == "30d"

    summary = value_operate.summarize_value_operate(tmp_path, "eng-sc")
    assert summary is not None
    assert summary["status"] == "valid"
    assert summary["operate_readiness"] is True
    assert summary["windows_completed"] == ["30d"]
    assert summary["post_launch_count"] == 1

    # 损坏 post-launch-reviews.jsonl → fail-closed
    value_operate.post_launch_reviews_path(tmp_path, "eng-sc").write_text("not-json\n", encoding="utf-8")
    corrupt_summary = value_operate.summarize_value_operate(tmp_path, "eng-sc")
    assert corrupt_summary is not None
    assert corrupt_summary["status"] == "corrupt"
    assert corrupt_summary["post_launch_status"] == "corrupt"


# ---------------------------------------------------------------- 3. D-046 四段渐进灰度与不可逆硬门


def test_four_stage_rollout_prevents_skip_and_blocks_irreversible_full_cutover(tmp_path: Path) -> None:
    _seed_engagements(tmp_path, ("eng-roll", "eng-irrev"))

    # 禁止直接跳进 canary（未过 shadow）
    with pytest.raises(poc_shadow.PocShadowError) as exc_skip_canary:
        poc_shadow.record_shadow_run(
            tmp_path,
            "eng-roll",
            run_id="c-skip",
            stage="canary",
            canary_pct=5,
            sample_count=100,
            divergence_count=0,
            rollback_tested=True,
            verdict="pass",
            evidence_ref="ev/c.json",
        )
    assert exc_skip_canary.value.code == "stage_prerequisite_unmet"

    # 1) sandbox_replay → 2) shadow → 3) canary (5%) → 4) full_cutover 顺序晋级
    poc_shadow.record_shadow_run(
        tmp_path, "eng-roll", run_id="r-sbx", stage="sandbox_replay",
        sample_count=100, divergence_count=1, rollback_tested=True, verdict="pass", evidence_ref="ev/sbx.json",
    )
    poc_shadow.record_shadow_run(
        tmp_path, "eng-roll", run_id="r-sh", stage="shadow",
        sample_count=200, divergence_count=0, rollback_tested=True, verdict="pass", evidence_ref="ev/sh.json",
    )
    # canary_pct > 25 必须被拒（D-046 上限 25%）
    with pytest.raises(poc_shadow.PocShadowError) as exc_pct:
        poc_shadow.record_shadow_run(
            tmp_path, "eng-roll", run_id="r-c-bad", stage="canary", canary_pct=50,
            sample_count=200, divergence_count=0, rollback_tested=True, verdict="pass", evidence_ref="ev/c.json",
        )
    assert exc_pct.value.code == "invalid"

    # 禁止跳过 canary 直接 full_cutover
    with pytest.raises(poc_shadow.PocShadowError) as exc_skip_full:
        poc_shadow.record_shadow_run(
            tmp_path, "eng-roll", run_id="r-full-skip", stage="full_cutover",
            sample_count=200, divergence_count=0, rollback_tested=True, verdict="pass", evidence_ref="ev/f.json",
        )
    assert exc_skip_full.value.code == "stage_prerequisite_unmet"

    poc_shadow.record_shadow_run(
        tmp_path, "eng-roll", run_id="r-can", stage="canary", canary_pct=10,
        sample_count=300, divergence_count=0, rollback_tested=True, verdict="pass",
        evidence_ref="ev/can.json", stop_conditions=["error_rate > 0.01"],
    )
    poc_shadow.record_shadow_run(
        tmp_path, "eng-roll", run_id="r-full", stage="full_cutover",
        sample_count=500, divergence_count=0, rollback_tested=True, verdict="pass", evidence_ref="ev/full.json",
    )
    summary = poc_shadow.summarize_shadow_readiness(tmp_path, "eng-roll")
    assert summary["rollout"]["stages_passed"] == ["sandbox_replay", "shadow", "canary", "full_cutover"]
    assert summary["rollout"]["next_stage"] == "completed"
    assert summary["rollout"]["full_cutover_passed"] is True

    # 高风险不可逆动作：即使 shadow + canary 全过，仍硬阻断自动 full_cutover
    poc_shadow.record_shadow_run(
        tmp_path, "eng-irrev", run_id="ir-sh", stage="shadow",
        sample_count=100, divergence_count=0, rollback_tested=True,
        high_risk_irreversible=True, verdict="pass", evidence_ref="ev/ir-sh.json",
    )
    poc_shadow.record_shadow_run(
        tmp_path, "eng-irrev", run_id="ir-can", stage="canary", canary_pct=5,
        sample_count=100, divergence_count=0, rollback_tested=True,
        high_risk_irreversible=True, verdict="pass", evidence_ref="ev/ir-can.json",
    )
    with pytest.raises(poc_shadow.PocShadowError) as exc_irrev:
        poc_shadow.record_shadow_run(
            tmp_path, "eng-irrev", run_id="ir-full", stage="full_cutover",
            sample_count=100, divergence_count=0, rollback_tested=True,
            verdict="pass", evidence_ref="ev/ir-full.json",
        )
    assert exc_irrev.value.code == "irreversible_full_cutover_forbidden"
    irrev_sum = poc_shadow.summarize_shadow_readiness(tmp_path, "eng-irrev")
    assert irrev_sum["rollout"]["high_risk_irreversible"] is True
    assert irrev_sum["rollout"]["full_cutover_allowed"] is False
    assert irrev_sum["rollout"]["full_cutover_blocked_reason"] == "high_risk_irreversible"


# ---------------------------------------------------------------- 4. D-012 Engagement 级权限隔离 + HTTP/CLI 闭环


def test_http_engagement_scope_isolation_and_v04_endpoints(tmp_path: Path) -> None:
    _seed_engagements(tmp_path, ("eng-a", "eng-b"))
    app = console_server.ConsoleApp(
        m1_base_url="http://127.0.0.1:18080",
        data_dir=tmp_path,
        require_read_auth=True,
    )
    master_token = app.get_token()
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    import threading
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 1) 创建仅授权 eng-a 的命名 FDE 操作员
        st, op_res = _http_json(
            base_url,
            "POST",
            "/api/fde/operators",
            token=master_token,
            body={
                "operator_id": "fde-only-a",
                "email": "a@team.local",
                "name": "仅A项目FDE",
                "role": "fde",
                "engagement_scopes": ["eng-a"],
            },
        )
        assert st == 201
        assert op_res["operator"]["engagement_scopes"] == ["eng-a"]
        scoped_token = op_res["token"]

        # 2) 列表仅返回 eng-a，绝不泄露 eng-b
        st, lst = _http_json(base_url, "GET", "/api/fde/engagements", token=scoped_token)
        assert st == 200
        assert [row["engagement_id"] for row in lst["items"]] == ["eng-a"]

        # 3) 访问 eng-b GET 与 POST 全部 fail-closed 403 engagement_scope_forbidden
        st_get_b, err_get_b = _http_json(base_url, "GET", "/api/fde/engagements/eng-b", token=scoped_token)
        assert st_get_b == 403
        assert err_get_b["error"]["code"] == "engagement_scope_forbidden"

        st_post_b, err_post_b = _http_json(
            base_url,
            "POST",
            "/api/fde/engagements/eng-b/data-opportunity",
            token=scoped_token,
            body={
                "sources": [
                    {
                        "source_id": "s1",
                        "name": "x",
                        "system_type": "database",
                        "access_mode": "desensitized_export",
                        "quality_score": 4,
                        "opportunity_score": 4,
                        "pain_point": "p",
                        "proposed_use_case": "u",
                    }
                ]
            },
        )
        assert st_post_b == 403
        assert err_post_b["error"]["code"] == "engagement_scope_forbidden"

        # 4) 在授权的 eng-a 上打通 Data Opportunity + Scorecard + 30d Review HTTP 写与详情聚合读
        st_opp, opp_body = _http_json(
            base_url,
            "POST",
            "/api/fde/engagements/eng-a/data-opportunity",
            token=scoped_token,
            body={
                "summary": "A客户数据源评估",
                "sources": [
                    {
                        "source_id": "pg-orders",
                        "name": "订单库脱敏导出",
                        "system_type": "database",
                        "data_level": "L2",
                        "access_mode": "desensitized_export",
                        "quality_score": 4,
                        "opportunity_score": 5,
                        "pain_point": "大表慢查询",
                        "proposed_use_case": "索引优化顾问",
                    }
                ],
            },
        )
        assert st_opp == 200
        assert opp_body["data_opportunity"]["ready_for_ard"] is True

        st_sc, sc_body = _http_json(
            base_url,
            "POST",
            "/api/fde/engagements/eng-a/scorecard",
            token=scoped_token,
            body={
                "dimensions": _sample_dimensions(88),
                "goodhart_guardrails": ["抽检人工复核误报率 <= 5%"],
                "adoption_plan": {"stage": "supervised", "embedded_workflow": "周审", "target_rate": 0.75},
                "operate_config": {
                    "monitoring_enabled": True,
                    "regression_suite_ref": "tests/unit/test_fde_index_advisor.py",
                    "drift_check_enabled": True,
                    "sla_target": "P95 < 5s",
                    "rollback_runbook_ref": "docs/runbook.md",
                },
            },
        )
        assert st_sc == 200
        assert sc_body["scorecard"]["operate_readiness"] is True

        st_plr, plr_body = _http_json(
            base_url,
            "POST",
            "/api/fde/engagements/eng-a/post-launch-review",
            token=scoped_token,
            body={
                "review_id": "rev-30d-a",
                "window": "30d",
                "actual_adoption_rate": 0.8,
                "value_summary": "首月稳定运行",
                "regression_passed": True,
                "drift_detected": False,
                "decision": "continue",
            },
        )
        assert st_plr == 201
        assert plr_body["review"]["window"] == "30d"

        # 5) 详情投影包含 data_opportunity 与 value_operate
        st_det, det = _http_json(base_url, "GET", "/api/fde/engagements/eng-a", token=scoped_token)
        assert st_det == 200
        assert det["data_opportunity"]["ready_for_ard"] is True
        assert det["value_operate"]["operate_readiness"] is True
        assert det["value_operate"]["windows_completed"] == ["30d"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_fde_cli_v04_subcommands(tmp_path: Path) -> None:
    _seed_engagements(tmp_path, ("eng-cli",))
    opp_file = tmp_path / "opp.json"
    opp_file.write_text(
        json.dumps(
            {
                "summary": "CLI 盘点",
                "sources": [
                    {
                        "source_id": "s-cli",
                        "name": "CLI 慢查询源",
                        "system_type": "logs",
                        "data_level": "L2",
                        "access_mode": "desensitized_export",
                        "quality_score": 4,
                        "opportunity_score": 4,
                        "pain_point": "手工 grep",
                        "proposed_use_case": "自动聚合",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    sc_file = tmp_path / "sc.json"
    sc_file.write_text(
        json.dumps(
            {
                "dimensions": _sample_dimensions(86),
                "goodhart_guardrails": ["人工复核抽样"],
                "adoption_plan": {"stage": "assisted", "embedded_workflow": "周例会", "target_rate": 0.6},
                "operate_config": {
                    "monitoring_enabled": True,
                    "regression_suite_ref": "tests/reg.py",
                    "drift_check_enabled": True,
                    "sla_target": "99%",
                    "rollback_runbook_ref": "docs/runbook.md",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def _run(*args: str) -> dict[str, Any]:
        cp = subprocess.run(
            [sys.executable, str(FDE_CLI), "--data-dir", str(tmp_path), "--json", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert cp.returncode == 0, f"CLI failed: {cp.stderr}"
        return json.loads(cp.stdout)

    out_opp = _run("data-opportunity-save", "eng-cli", "--input", str(opp_file))
    assert out_opp["data_opportunity"]["ready_for_ard"] is True

    out_sc = _run("scorecard-save", "eng-cli", "--input", str(sc_file))
    assert out_sc["scorecard"]["operate_readiness"] is True

    out_plr = _run(
        "post-launch-review-add",
        "eng-cli",
        "--review-id",
        "cli-rev-30d",
        "--window",
        "30d",
        "--adoption-rate",
        "0.72",
        "--value-summary",
        "CLI 验证通过",
        "--regression-passed",
        "--decision",
        "continue",
    )
    assert out_plr["review"]["review_id"] == "cli-rev-30d"

    out_op = _run(
        "operator-add",
        "--id",
        "cli-scoped",
        "--email",
        "scoped@team.local",
        "--name",
        "受限成员",
        "--role",
        "reviewer",
        "--scope",
        "eng-cli",
    )
    assert out_op["operator"]["engagement_scopes"] == ["eng-cli"]

    # 直接核对 fde_api.engagement_detail 聚合读
    detail = fde_api.engagement_detail(tmp_path, "eng-cli")
    assert detail["data_opportunity"]["source_count"] == 1
    assert detail["value_operate"]["windows_completed"] == ["30d"]


# ---------------------------------------------------------------- 5. D-004 10% 变更配额 + D-019 真实度阶梯


def test_change_quota_renegotiation_and_realism_ladder_honesty(tmp_path: Path) -> None:
    _seed_engagements(tmp_path, ("eng-qr",))
    writer.activate_engagement(
        tmp_path,
        "eng-qr",
        nda_ref="NDA-QR",
        sow_ref="SOW-QR",
        client_dri="dri@qr.local",
        compliance_path="脱敏离线",
    )
    writer.create_ard(
        tmp_path,
        "eng-qr",
        problem="慢查询排查慢",
        scope="只读索引建议",
        non_goals=["不执行DDL"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "写SQL拒绝率=100%", "verification": "pytest 只读护栏"},
            {"ac_id": "AC-2", "statement": "复核命中>=80%", "verification": "DBA 回放复核"},
        ],
    )
    writer.lock_ard(tmp_path, "eng-qr")
    writer.record_evidence(
        tmp_path,
        "eng-qr",
        evidence_id="ev-1",
        ac_ids=["AC-1"],
        kind="eval",
        ref="reports/eval.md",
    )
    data_opportunity.save_data_opportunity_map(
        tmp_path,
        "eng-qr",
        sources=[
            {
                "source_id": "s1",
                "name": "慢查询日志",
                "system_type": "logs",
                "data_level": "L2",
                "access_mode": "desensitized_export",
                "quality_score": 4,
                "opportunity_score": 5,
                "pain_point": "慢",
                "proposed_use_case": "索引顾问",
            }
        ],
    )
    # 即使 ShadowRun 已通过，在无真实 L3 签认前，D-019 真实度阶梯绝不可越过 L3 跳到 L4！
    poc_shadow.record_shadow_run(
        tmp_path,
        "eng-qr",
        run_id="sh-qr-1",
        stage="shadow",
        sample_count=100,
        divergence_count=0,
        rollback_tested=True,
        verdict="pass",
        evidence_ref="reports/sh.json",
    )
    detail = fde_api.engagement_detail(tmp_path, "eng-qr")
    ladder = detail["realism_ladder"]
    assert ladder["current_level"] == "L2"
    assert ladder["next_level"] == "L3"
    assert ladder["l3_acceptance"] is False
    assert ladder["shadow_ready_independent"] is True

    # D-004 10% 变更配额：2 条 AC → 上限 ceil(2 * 0.10) = 1；提交 2 个变更单即超限
    for idx in (1, 2):
        portal_cr.submit_change_request(
            tmp_path,
            engagement_id="eng-qr",
            actor_email="dri@qr.local",
            actor_role="client_reviewer",
            title=f"范围调整 {idx}",
            description=f"新增范围 {idx}",
            rationale="业务变更",
            expected_date="2026-12-30",
            affected_ac_ids=[f"AC-{idx}"],
        )
    quota_over = change_quota_realism.evaluate_change_quota(tmp_path, "eng-qr", ac_total=2)
    assert quota_over["quota_limit"] == 1
    assert quota_over["used_count"] == 2
    assert quota_over["exceeded"] is True
    assert quota_over["renegotiation_required"] is True

    # 通过 HTTP 路由测试：普通 fde 禁止签认重谈（403），fde_lead / master_token 可重谈并恢复
    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    master_token = app.get_token()
    fde_op = team_auth.create_operator(
        tmp_path, operator_id="fde-no-reneg", email="fde@qr.local", name="普通FDE", role="fde",
    )
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    import threading
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        st_deny, err_deny = _http_json(
            base,
            "POST",
            "/api/fde/engagements/eng-qr/change-quota/renegotiate",
            token=fde_op["token"],
            body={"baseline_points": 20, "note": "尝试越权重谈"},
        )
        assert st_deny == 403 and err_deny["error"]["code"] == "forbidden"

        st_ok, res_ok = _http_json(
            base,
            "POST",
            "/api/fde/engagements/eng-qr/change-quota/renegotiate",
            token=master_token,
            body={"baseline_points": 20, "approved_by": "lead@qr.local", "note": "双方签认新 SOW 基线"},
        )
        assert st_ok == 200
        assert res_ok["change_quota"]["baseline_points"] == 20
        assert res_ok["change_quota"]["quota_limit"] == 2
        assert res_ok["change_quota"]["renegotiation_required"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()

    # 损坏 change-quota.json → fail-closed 要求重谈
    change_quota_realism.change_quota_path(tmp_path, "eng-qr").write_text("{bad", encoding="utf-8")
    corrupt_q = change_quota_realism.evaluate_change_quota(tmp_path, "eng-qr", ac_total=20)
    assert corrupt_q["status"] == "corrupt"
    assert corrupt_q["renegotiation_required"] is True

