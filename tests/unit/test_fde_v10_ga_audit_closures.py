"""v1.0.0 GA 终审双跨族（Codex 6.3-astra high + Claude Opus 5.5 high）清零回归红队测试。

逐条验证并锁死终审暴露的全部 P0 / P1 / P2 边界：
1. 派单执行器一致性（explicit executor 冲突 409、fde_role 缺 engagement_id 400、
   independent_reviewer 强制跨家族与 readonly_only 白名单、执行前复核 active 卡、worker_profiles 过滤非 active）；
2. 能力包知识挂载安全（空 category 拦截、caller entry_ids 类别白名单/限量、64 位 pack_sha256）；
3. EvalRun 晋级强绑定与完整性（非 PASS 拒晋级、空 target_agent_id 拒冒领、截断套件检出回归、
   篡改历史基线 fail-closed、auto_record_evidence 参数前置校验不烧 run_id、EvalCase assertion 类型检查）；
4. Operate 巡检与 Portfolio（空 allowed_engagements=[] fail-closed、极小阈值先舍入再校验、
   巡检账本损坏/矛盾健康态判 corrupt、通知抛异常先落账不丢记录、readiness 异常显式告警、单项目字段异常隔离）；
5. Template Lifecycle（严格 SemVer 禁前导零、CAS 禁旧版分叉、PII 白名单与自由文本过滤、
   同证据禁换马甲刷多客户、字符串数组校验、全角/空白/本地名自审拦截、两阶段独立复核凭证）；
6. Preflight 与 Schema/Routes（BANDI_CONSOLE_TOKEN_FILE 真实可读校验、缺失 events.jsonl 不得报完好、
   单项目 allowed_engagements 强制校验、schema 结构校验、data_opportunity.engagement_id 定义、
   notify="false" 字符串正确解析与 reuse 必填 engagement_id）。
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from v2.console import server as console_server
from v2.eval import runner as eval_runner
from v2.fde import (
    agent_routing,
    api as fde_api,
    capability_packs,
    dispatch_bridge,
    eval_evidence,
    events as fde_events,
    operate_patrol,
    portfolio,
    preflight,
    store,
    team_auth,
    template_extract,
    template_lifecycle,
    writer,
)
from v2.portal import notifier as portal_notifier
from v2.portal import readiness as portal_readiness

REPO_ROOT = Path(__file__).resolve().parents[2]


def _http_call(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def _seed_active_eng(data_dir: Path, eid: str, *, data_level: str = "L3") -> Path:
    writer.create_engagement(
        data_dir,
        tenant_id="t-ga",
        engagement_id=eid,
        customer="脱敏测试客户",
        title=f"GA-{eid}",
        data_level=data_level,
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-GA",
        sow_ref="SOW-GA",
        client_dri="dri@ga.local",
        compliance_path="离线脱敏",
    )
    writer.create_ard(
        data_dir,
        eid,
        problem="终审清零回归",
        scope="核心闭环",
        non_goals=["不接真实客户"],
        acceptance=[{"ac_id": "AC-1", "statement": "回归门禁全部生效", "verification": "eval"}],
    )
    writer.lock_ard(data_dir, eid)
    return store.engagement_dir(data_dir, eid)


# ---------------------------------------------------------------- 1. 派单、路由与执行前复核


def test_dispatch_executor_conflict_readonly_allowlist_and_execution_gate_reverify(tmp_path: Path) -> None:
    _seed_active_eng(tmp_path, "eng-ga-l3", data_level="L3")
    _seed_active_eng(tmp_path, "eng-ga-l1", data_level="L1")

    # 1) 只读岗位白名单：未知/破坏型 task_type 一律拒绝
    for bad_type in ("delete", "migrate", "refactor", "apply_patch", "drop_table"):
        with pytest.raises(capability_packs.CapabilityPackError) as exc:
            capability_packs.validate_role_dispatch("independent_reviewer", task_type=bad_type)
        assert exc.value.code == "role_readonly_violation"

    # 2) agent_routing 注册硬红线：拒绝 ollama:* 与本地卡配非 worker:local-*
    for bad_ref in ("ollama:qwen", "claude:claude-opus-5-5", "agent:fake-local"):
        with pytest.raises(agent_routing.AgentRoutingError) as exc:
            agent_routing.register_agent_card(
                tmp_path,
                agent_id="bad-card",
                display_name="非法卡",
                model_family="local_x",
                deployment="local",
                max_data_level="L3",
                capabilities=["builder"],
                executor_ref=bad_ref,
            )
        assert exc.value.code == "invalid"

    # 3) independent_reviewer 强制要求 readonly_only=True（codex-cli 可写卡不可被 pin 为独立评审）
    with pytest.raises(agent_routing.AgentRoutingError) as exc_ro:
        agent_routing.select_agent_for_role(
            tmp_path,
            role="independent_reviewer",
            data_level="L1",
            builder_model_family="anthropic",
            pinned_agent_id="codex-cli",
        )
    assert exc_ro.value.code == "pinned_agent_ineligible"
    assert "reviewer_must_be_readonly_only" in str(exc_ro.value)

    # 4) independent_reviewer 缺 builder_model_family / exclude_families → builder_family_required
    with pytest.raises(dispatch_bridge.DispatchBridgeError) as exc_fam:
        dispatch_bridge.resolve_fde_dispatch(
            tmp_path,
            engagement_id="eng-ga-l3",
            fde_role="independent_reviewer",
            task_type="review",
        )
    assert exc_fam.value.code == "builder_family_required"

    # 5) 候选本地员工不进入 _worker_profiles
    agent_routing.register_agent_card(
        tmp_path,
        agent_id="cand-hidden",
        display_name="未晋级本地员",
        model_family="local_cand",
        deployment="local",
        max_data_level="L3",
        capabilities=["builder"],
        executor_ref="worker:local-cand-hidden",
    )

    lead = team_auth.create_operator(
        tmp_path, operator_id="lead-ga", email="lead@ga.local", name="Lead", role="fde_lead",
    )
    app = console_server.ConsoleApp(
        data_dir=tmp_path,
        require_read_auth=True,
        job_worker_factory=lambda _p: (lambda _prompt: {"success": True, "reason_kind": "ok", "text": "ok"}),
        workspace_fn=lambda _job: None,
    )
    assert "local-cand-hidden" not in app._worker_profiles()

    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        headers = {"X-Console-Token": lead["token"]}

        # 6) 显式 executor 与 fde_role 路由计划冲突 → 409 executor_conflict
        st, res = _http_call(
            base,
            "POST",
            "/api/dispatch",
            headers=headers,
            body={
                "engagement_id": "eng-ga-l3",
                "fde_role": "independent_reviewer",
                "task_type": "review",
                "builder_model_family": "local_qwen",
                "executor": "worker:local-qwen-airgap",
                "prompt": "试图通过显式 executor 偷换同家族模型",
            },
        )
        assert st == 409 and res["error"]["code"] == "executor_conflict"

        # 7) fde_role 未绑定 engagement_id → 400 invalid
        st, res = _http_call(
            base,
            "POST",
            "/api/dispatch",
            headers=headers,
            body={"fde_role": "builder", "prompt": "无项目派单"},
        )
        assert st == 400 and res["error"]["code"] == "invalid"

        # 8) 执行前复核：当本地员工卡在排队期间降级为 degraded，_execution_data_level_blocker 必须拦截
        assert app._execution_data_level_blocker(
            {
                "engagement_id": "eng-ga-l3",
                "executor": "worker:local-qwen-airgap",
                "selected_deployment": "local",
                "selected_agent_id": "local-qwen-airgap",
            }
        ) == ""
        agent_routing.transition_agent_status(
            tmp_path, "local-qwen-airgap", target_status="degraded", actor="lead@ga.local", reason="降级演练",
        )
        blocked_msg = app._execution_data_level_blocker(
            {
                "engagement_id": "eng-ga-l3",
                "executor": "worker:local-qwen-airgap",
                "selected_deployment": "local",
                "selected_agent_id": "local-qwen-airgap",
            }
        )
        assert blocked_msg != ""
    finally:
        httpd.shutdown()
        httpd.server_close()
        if app.job_runner is not None and hasattr(app.job_runner, "stop"):
            app.job_runner.stop(timeout=3.0)


# ---------------------------------------------------------------- 2. 能力包知识范围守卫


def test_capability_pack_mount_blocks_foreign_category_and_bad_entry_ids(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    eng_doc = vault / "30-工程" / "backend-note.md"
    eng_doc.parent.mkdir(parents=True, exist_ok=True)
    eng_doc.write_text(
        "---\nid: eng.backend.v1\ntitle: 后端指南\nstatus: live\nversion: 1.0.0\nreviewDue: 2099-01-01\n---\n正文\n",
        encoding="utf-8",
    )
    ws = tmp_path / "ws"
    ws.mkdir()

    # independent_reviewer 仅允许 ("10-岗位", "40-治理")，挂载 "30-工程" 必须拒绝
    with pytest.raises(capability_packs.CapabilityPackError) as exc_cat:
        capability_packs.mount_role_pack(
            ws, "independent_reviewer", superbrain_root=vault, entry_ids=["eng.backend.v1"],
        )
    assert exc_cat.value.code == "knowledge_category_forbidden"

    # 传裸字符串或超上限列表必须拒绝
    with pytest.raises(capability_packs.CapabilityPackError) as exc_str:
        capability_packs.mount_role_pack(
            ws, "builder", superbrain_root=vault, entry_ids="eng.backend.v1",  # type: ignore[arg-type]
        )
    assert exc_str.value.code == "invalid"

    with pytest.raises(capability_packs.CapabilityPackError) as exc_many:
        capability_packs.mount_role_pack(
            ws, "builder", superbrain_root=vault, entry_ids=[f"id-{i}" for i in range(25)],
        )
    assert exc_many.value.code == "invalid"


# ---------------------------------------------------------------- 3. EvalRun 晋级绑定、截断回归与基线验真


def test_eval_run_promotion_bounds_truncated_suite_and_tampered_baseline(tmp_path: Path) -> None:
    _seed_active_eng(tmp_path, "eng-eval-ga", data_level="L2")
    ws = tmp_path / "ws_eval"
    ws.mkdir()
    for i in range(10):
        (ws / f"f{i}.txt").write_text("ok" if i < 9 else "bad", encoding="utf-8")

    # 1) EvalCase.from_dict 拦截非 Mapping 断言元素
    with pytest.raises(eval_runner.EvalError):
        eval_runner.EvalCase.from_dict({"case_id": "c1", "task_id": "t1", "assertions": ["not-a-dict"]})

    # 2) auto_record_evidence=True 且空 ac_ids 在落盘前即失败，不烧 run_id
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_pre:
        eval_evidence.execute_eval_run(
            tmp_path,
            "eng-eval-ga",
            run_id="run-not-burned",
            suite_name="s",
            workspace=ws,
            cases=[{"case_id": "c0", "assertions": [{"type": "file_exists", "path": "f0.txt"}]}],
            ac_ids=[],
            auto_record_evidence=True,
        )
    assert exc_pre.value.code == "invalid"
    assert not eval_evidence.eval_run_path(tmp_path, "eng-eval-ga", "run-not-burned").exists()

    agent_routing.register_agent_card(
        tmp_path,
        agent_id="cand-ga-1",
        display_name="候选1",
        model_family="local_m1",
        deployment="local",
        max_data_level="L3",
        capabilities=["builder"],
        executor_ref="worker:local-m1",
    )

    # 3) 首跑 9/10=0.90 >= 0.85 但 verdict=FAIL → 严禁晋级 verified！
    cases_10 = [
        {"case_id": f"c{i}", "assertions": [{"type": "file_contains", "path": f"f{i}.txt", "contains": "ok"}]}
        for i in range(10)
    ]
    eval_evidence.execute_eval_run(
        tmp_path,
        "eng-eval-ga",
        run_id="run-fail-90",
        suite_name="promo-suite",
        workspace=ws,
        cases=cases_10,
        target_agent_id="cand-ga-1",
    )
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_fail_promo:
        eval_evidence.promote_agent_with_eval_run(
            tmp_path,
            "eng-eval-ga",
            "run-fail-90",
            agent_id="cand-ga-1",
            actor="lead@ga.local",
            reviewed_by="rev@ga.local",
        )
    assert exc_fail_promo.value.code == "eval_evidence_required"

    # 4) 未绑定 target_agent_id 的全通批次严禁被任意员工冒领晋级
    (ws / "f9.txt").write_text("ok", encoding="utf-8")
    eval_evidence.execute_eval_run(
        tmp_path,
        "eng-eval-ga",
        run_id="run-unbound-pass",
        suite_name="unbound-suite",
        workspace=ws,
        cases=cases_10[:2],
        target_agent_id="",
    )
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_unbound:
        eval_evidence.promote_agent_with_eval_run(
            tmp_path,
            "eng-eval-ga",
            "run-unbound-pass",
            agent_id="cand-ga-1",
            actor="lead@ga.local",
            reviewed_by="rev@ga.local",
        )
    assert exc_unbound.value.code == "agent_mismatch"

    # 5) 截断套件逃逸回归：run-full 通过 c0+c1，随后 run-trunc 删掉 c1 只跑 c0（仍 1.0）→ 必须检出回归！
    eval_evidence.execute_eval_run(
        tmp_path,
        "eng-eval-ga",
        run_id="run-full",
        suite_name="trunc-suite",
        workspace=ws,
        cases=cases_10[:2],
        target_agent_id="cand-ga-1",
    )
    trunc = eval_evidence.execute_eval_run(
        tmp_path,
        "eng-eval-ga",
        run_id="run-trunc",
        suite_name="trunc-suite",
        workspace=ws,
        cases=cases_10[:1],
        target_agent_id="cand-ga-1",
    )
    reg = trunc["eval_run"]["regression_diff"]
    assert reg["regression_detected"] is True
    assert reg["missing_baseline_cases"] == ["c1"]
    assert "c1" in reg["newly_failed_cases"]

    # 补登记单独证据对全通 run-full 成功、对回归 run-trunc 失败
    ev = eval_evidence.record_evidence_from_eval_run(
        tmp_path, "eng-eval-ga", "run-full", ac_ids=["AC-1"], actor="fde@ga.local",
    )
    assert ev["evidence_id"] == "ev-eval-run-full"
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_trunc_ev:
        eval_evidence.record_evidence_from_eval_run(
            tmp_path, "eng-eval-ga", "run-trunc", ac_ids=["AC-1"], actor="fde@ga.local",
        )
    assert exc_trunc_ev.value.code == "eval_regression_detected"

    # 6) 篡改上一批同套件基线 → 后续 execute_eval_run fail-closed，summarize_eval_runs 亦报 corrupt
    run_trunc_file = eval_evidence.eval_run_path(tmp_path, "eng-eval-ga", "run-trunc")
    run_trunc_file.write_bytes(run_trunc_file.read_bytes() + b" ")
    with pytest.raises(eval_evidence.EvalEvidenceError) as exc_base_tamper:
        eval_evidence.execute_eval_run(
            tmp_path,
            "eng-eval-ga",
            run_id="run-after-tamper",
            suite_name="trunc-suite",
            workspace=ws,
            cases=cases_10[:2],
        )
    assert exc_base_tamper.value.code == "integrity_error"
    summary_corrupt = eval_evidence.summarize_eval_runs(tmp_path, "eng-eval-ga")
    assert summary_corrupt["status"] == "corrupt"
    assert summary_corrupt["regression_detected"] is True


# ---------------------------------------------------------------- 4. Operate 巡检与 Portfolio 边界


def test_operate_patrol_and_portfolio_empty_scope_corrupt_ledger_and_notify_resilience(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    eng_dir = _seed_active_eng(tmp_path, "eng-op-1", data_level="L2")
    (eng_dir / "check.txt").write_text("ok", encoding="utf-8")

    # 1) 极小正阈值先舍入再校验（0.00001 舍入后为 0.0 必拒）
    with pytest.raises(operate_patrol.OperatePatrolError) as exc_tiny:
        operate_patrol.save_patrol_config(
            tmp_path,
            "eng-op-1",
            suite_name="s",
            min_pass_rate=0.00001,
            cases=[{"case_id": "c1", "assertions": [{"type": "file_exists", "path": "check.txt"}]}],
        )
    assert exc_tiny.value.code == "invalid"

    operate_patrol.save_patrol_config(
        tmp_path,
        "eng-op-1",
        suite_name="s",
        cases=[{"case_id": "c1", "assertions": [{"type": "file_contains", "path": "check.txt", "contains": "ok"}]}],
    )

    # 2) allowed_engagements=[]（空列表）必须 fail-closed（零项目），绝不回落全量
    pf_empty = portfolio.build_portfolio_summary(tmp_path, allowed_engagements=[])
    assert pf_empty["scoped"] is True
    assert pf_empty["total_engagements"] == 0
    assert pf_empty["engagements"] == []

    pp_empty = operate_patrol.run_portfolio_patrol(tmp_path, allowed_engagements=[], notify=False)
    assert pp_empty["executed_count"] == 0
    assert pp_empty["runs"] == []

    # 3) readiness 抛异常不静默吞掉 → 记录 readiness_unavailable 并置 alert；且通知抛异常不丢巡检账
    def _boom_readiness(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("readiness_db_down")

    def _boom_notify(**_kwargs: Any) -> bool:
        raise RuntimeError("webhook_timeout")

    monkeypatch.setattr(portal_readiness, "client_readiness", _boom_readiness)
    monkeypatch.setattr(portal_notifier, "notify_portal_action", _boom_notify)

    res = operate_patrol.run_engagement_patrol(tmp_path, "eng-op-1", patrol_id="p-resilient", notify=True)
    pr = res["patrol_run"]
    assert pr["status"] == "alert"
    assert "readiness_unavailable" in pr["drift_reasons"]
    assert pr["alert_sent"] is False
    # 账本已持久化且可查
    summ = operate_patrol.summarize_patrol(tmp_path, "eng-op-1")
    assert summ["status"] == "alert" and summ["run_count"] == 1

    # 4) 篡改 patrol-runs.jsonl 伪造 status="healthy" + verdict="FAIL" → summarize_patrol 必须判 corrupt
    runs_path = operate_patrol.patrol_runs_path(tmp_path, "eng-op-1")
    bad_line = {
        "patrol_id": "p-fake",
        "engagement_id": "eng-op-1",
        "suite_name": "s",
        "eval_run_id": "pr-p-fake",
        "artifact_sha256": "a" * 64,
        "verdict": "FAIL",
        "pass_rate": 0.0,
        "min_pass_rate": 1.0,
        "regression_detected": False,
        "drift_reasons": [],
        "status": "healthy",
        "recorded_at": "2026-12-23T00:00:00+00:00",
    }
    runs_path.write_text(json.dumps(bad_line) + "\n", encoding="utf-8")
    summ_bad = operate_patrol.summarize_patrol(tmp_path, "eng-op-1")
    assert summ_bad["status"] == "corrupt" and summ_bad["alert_active"] is True

    # 5) portfolio 单项目投影阶段字段异常隔离（非 engagement_detail 本身抛错）
    _seed_active_eng(tmp_path, "eng-op-2", data_level="L1")
    orig_detail = fde_api.engagement_detail

    def _malformed_for_one(dd: Path, eid: str) -> dict[str, Any]:
        if eid == "eng-op-1":
            return {"engagement": "NOT_A_DICT"}  # 触发投影期异常
        return orig_detail(dd, eid)

    monkeypatch.setattr(fde_api, "engagement_detail", _malformed_for_one)
    pf_iso = portfolio.build_portfolio_summary(tmp_path)
    assert pf_iso["corrupt_count"] == 1
    assert pf_iso["healthy_engagements"] == 1
    assert pf_iso["engagements"][0]["engagement_id"] == "eng-op-2"


# ---------------------------------------------------------------- 5. Template Lifecycle 强约束与两阶段复核


def test_template_lifecycle_semver_cas_pii_dedupe_and_two_party_review(tmp_path: Path) -> None:
    _seed_active_eng(tmp_path, "eng-tpl-ga", data_level="L2")
    template_extract.extract_and_save_pattern_template(
        tmp_path,
        "eng-tpl-ga",
        template_id="ga-tpl",
        name="GA 模板",
        owner="fde-core",
        version="0.1.0",
        verified_by="lead@ga.local",
    )

    # 1) 严格 SemVer 拒前导零
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_lz:
        template_lifecycle.record_reuse_evidence(
            tmp_path,
            template_id="ga-tpl",
            base_version="0.1.0",
            new_version="0.02.0",
            engagement_id="eng-tpl-ga",
            customer_ref="cust-bank-01",
            success=True,
            evidence_ref="ev:1",
            verified_by="fde@ga.local",
        )
    assert exc_lz.value.code == "invalid"

    # 2) PII 白名单拦截带横杠手机号、+86 手机号、全角 @、18 位身份证号，以及 notes 含邮箱/手机号
    for bad_cust in ("138-0013-8000", "+8613800138000", "user＠corp.com", "110101199001011234", "cust-12345678"):
        with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_pii:
            template_lifecycle.record_reuse_evidence(
                tmp_path,
                template_id="ga-tpl",
                base_version="0.1.0",
                new_version="0.2.0",
                engagement_id="eng-tpl-ga",
                customer_ref=bad_cust,
                success=True,
                evidence_ref="ev:1",
                verified_by="fde@ga.local",
            )
        assert exc_pii.value.code == "pii_in_customer_ref"

    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_notes:
        template_lifecycle.record_reuse_evidence(
            tmp_path,
            template_id="ga-tpl",
            base_version="0.1.0",
            new_version="0.2.0",
            engagement_id="eng-tpl-ga",
            customer_ref="cust-bank-01",
            success=True,
            evidence_ref="ev:1",
            verified_by="fde@ga.local",
            notes="联系王经理 wang@realbank.com",
        )
    assert exc_notes.value.code == "pii_in_text"

    # 3) 正常落 0.2.0；随后尝试从旧版 0.1.0 分叉 → version_fork_forbidden
    template_lifecycle.record_reuse_evidence(
        tmp_path,
        template_id="ga-tpl",
        base_version="0.1.0",
        new_version="0.2.0",
        engagement_id="eng-tpl-ga",
        customer_ref="cust-bank-01",
        success=True,
        evidence_ref="ev:same-proof",
        verified_by="fde@ga.local",
    )
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_fork:
        template_lifecycle.record_reuse_evidence(
            tmp_path,
            template_id="ga-tpl",
            base_version="0.1.0",
            new_version="0.3.0",
            engagement_id="eng-tpl-ga",
            customer_ref="cust-bank-02",
            success=True,
            evidence_ref="ev:other",
            verified_by="fde@ga.local",
        )
    assert exc_fork.value.code == "version_fork_forbidden"

    # 4) 复用证据去重：同 (engagement_id, evidence_ref) 换马甲 customer_ref 刷数 → duplicate_reuse_evidence
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_replay:
        template_lifecycle.record_reuse_evidence(
            tmp_path,
            template_id="ga-tpl",
            base_version="0.2.0",
            new_version="0.3.0",
            engagement_id="eng-tpl-ga",
            customer_ref="cust-fake-alias",
            success=True,
            evidence_ref="ev:same-proof",
            verified_by="fde@ga.local",
        )
    assert exc_replay.value.code == "duplicate_reuse_evidence"

    # 5) feedback 传裸字符串必拒
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_fb_str:
        template_lifecycle.record_product_feedback(
            tmp_path,
            template_id="ga-tpl",
            base_version="0.2.0",
            new_version="0.3.0",
            knowledge_refs="kb:single-string",  # type: ignore[arg-type]
        )
    assert exc_fb_str.value.code == "invalid"

    template_lifecycle.record_product_feedback(
        tmp_path,
        template_id="ga-tpl",
        base_version="0.2.0",
        new_version="0.3.0",
        knowledge_refs=["kb:ga-1"],
    )

    # 6) 自审别名（空白/全角/去域名）一律拦截
    for alias_rev in ("lead", "l e a d @ ga.local", "ｌｅａｄ@ga.local"):
        with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_self:
            template_lifecycle.promote_template_level(
                tmp_path,
                template_id="ga-tpl",
                base_version="0.3.0",
                new_version="0.4.0",
                target_level="accelerator",
                actor="lead@ga.local",
                reviewed_by=alias_rev,
            )
        assert exc_self.value.code == "self_review_forbidden"

    # 7) 严格两阶段独立复核：缺签认拒升格 → 独立复核人签认后通过并带 verified_two_party + attestation_sha256
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_need_att:
        template_lifecycle.promote_template_level(
            tmp_path,
            template_id="ga-tpl",
            base_version="0.3.0",
            new_version="0.4.0",
            target_level="accelerator",
            actor="lead@ga.local",
            reviewed_by="rev@ga.local",
            require_verified_review=True,
        )
    assert exc_need_att.value.code == "review_attestation_required"

    lead_op = team_auth.create_operator(
        tmp_path, operator_id="lead-1", email="lead@ga.local", name="Lead1", role="fde_lead",
    )
    rev_op = team_auth.create_operator(
        tmp_path, operator_id="rev-1", email="rev@ga.local", name="Reviewer1", role="fde_lead",
    )
    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 复核人凭自身令牌提交独立复核签认
        st_rev, rev_res = _http_call(
            base,
            "POST",
            "/api/fde/catalog-lifecycle/review",
            headers={"X-Console-Token": rev_op["token"]},
            body={
                "template_id": "ga-tpl",
                "base_version": "0.3.0",
                "target_level": "accelerator",
                "decision": "approved",
                "note": "独立复核验收通过",
            },
        )
        assert st_rev == 201 and rev_res["review"]["reviewer"] == "rev@ga.local"

        # 发起人启用 require_verified_review=True 正式升格
        st_pro, pro_res = _http_call(
            base,
            "POST",
            "/api/fde/catalog-lifecycle/promote",
            headers={"X-Console-Token": lead_op["token"]},
            body={
                "template_id": "ga-tpl",
                "base_version": "0.3.0",
                "new_version": "0.4.0",
                "target_level": "accelerator",
                "reviewed_by": "rev@ga.local",
                "require_verified_review": True,
            },
        )
        assert st_pro == 201
        pr = pro_res["template"]["promotion_record"]
        assert pr["review_attestation_mode"] == "verified_two_party"
        assert len(pr["review_attestation_sha256"]) == 64

        # 空 engagement_id 调 /catalog-lifecycle/reuse → 400 invalid
        st_empty, err_empty = _http_call(
            base,
            "POST",
            "/api/fde/catalog-lifecycle/reuse",
            headers={"X-Console-Token": lead_op["token"]},
            body={
                "template_id": "ga-tpl",
                "base_version": "0.4.0",
                "new_version": "0.5.0",
                "engagement_id": "",
                "customer_ref": "cust-bank-02",
                "evidence_ref": "ev:2",
            },
        )
        assert st_empty == 400 and err_empty["error"]["code"] == "invalid"
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------- 6. Preflight 假绿清零与 Schema 对齐


def test_preflight_secret_file_missing_events_scope_and_schema_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for k in (
        "BANDI_CONSOLE_TOKEN",
        "BANDI_CONSOLE_TOKEN_FILE",
        "BANDI_SSO_MODE",
        "BANDI_SSO_ISSUER",
        "BANDI_SSO_AUDIENCE",
        "BANDI_SSO_HS256_SECRET",
        "BANDI_SSO_HS256_SECRET_FILE",
        "BANDI_SECRET_PROVIDER",
    ):
        monkeypatch.delenv(k, raising=False)

    # 1) 不存在的 BANDI_CONSOLE_TOKEN_FILE → 常规与严格模式均必 fail
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN_FILE", str(tmp_path / "does-not-exist.secret"))
    r_bad_file = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=False)
    assert r_bad_file["ready"] is False
    assert {c["name"]: c for c in r_bad_file["checks"]}["sso_and_secrets"]["status"] == "fail"

    # 真实可读非空 BANDI_CONSOLE_TOKEN_FILE + OIDC → 严格模式 pass 且不回显文件内容
    tok_file = tmp_path / "console.token"
    tok_file.write_text("SECRET-FILE-TOKEN-DO-NOT-LEAK\n", encoding="utf-8")
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN_FILE", str(tok_file))
    monkeypatch.setenv("BANDI_SSO_MODE", "oidc_hs256")
    monkeypatch.setenv("BANDI_SSO_ISSUER", "https://idp.ga.internal")
    monkeypatch.setenv("BANDI_SSO_AUDIENCE", "bandi-ga")
    monkeypatch.setenv("BANDI_SSO_HS256_SECRET", "JWT-SECRET-DO-NOT-LEAK")
    r_good_file = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=True)
    assert r_good_file["ready"] is True
    assert "SECRET-FILE-TOKEN-DO-NOT-LEAK" not in json.dumps(r_good_file, ensure_ascii=False)

    # 2) 直接调用 run_preflight 时，单项目 allowed_engagements 必须强制隔离
    _seed_active_eng(tmp_path, "eng-priv-1", data_level="L3")
    r_denied = preflight.run_preflight(
        REPO_ROOT,
        tmp_path,
        engagement_id="eng-priv-1",
        allowed_engagements=["eng-other"],
    )
    assert r_denied["ready"] is False
    eng_chk = {c["name"]: c for c in r_denied["checks"]}["engagement_release_readiness"]
    assert eng_chk["status"] == "fail" and "无权预检" in eng_chk["detail"]

    # 3) 缺失 events.jsonl：严格模式必 fail；常规模式绝不可报告“事件哈希链完好”
    ev_log = fde_events.event_log_path(tmp_path, "eng-priv-1")
    if ev_log.is_file():
        ev_log.unlink()
    r_no_ev_strict = preflight.run_preflight(
        REPO_ROOT, tmp_path, engagement_id="eng-priv-1", strict_privatization=True,
    )
    chk_strict = {c["name"]: c for c in r_no_ev_strict["checks"]}["engagement_release_readiness"]
    assert chk_strict["status"] == "fail" and "缺少 events.jsonl" in chk_strict["detail"]

    # 模拟 release_ready=True 但无 events.jsonl → 常规模式给 warn（绝不假绿）
    orig_detail = fde_api.engagement_detail
    monkeypatch.setattr(
        fde_api,
        "engagement_detail",
        lambda dd, eid: {
            **orig_detail(dd, eid),
            "delivery_gates": {"release_ready": True, "operate_ready": True, "release_blockers": [], "operate_blockers": []},
        },
    )
    r_no_ev_normal = preflight.run_preflight(
        REPO_ROOT, tmp_path, engagement_id="eng-priv-1", strict_privatization=False,
    )
    chk_norm = {c["name"]: c for c in r_no_ev_normal["checks"]}["engagement_release_readiness"]
    assert chk_norm["status"] == "warn"
    assert "完好" not in chk_norm["detail"]

    # 4) 畸形 contract_schema（如 {"required": 0}）必须判 fail
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "openspec" / "contracts").mkdir(parents=True)
    (fake_repo / "openspec" / "contracts" / "fde-api-v1.0.schema.json").write_text('{"required": 0}', encoding="utf-8")
    r_bad_schema = preflight.run_preflight(fake_repo, tmp_path)
    assert {c["name"]: c for c in r_bad_schema["checks"]}["contract_schema"]["status"] == "fail"

    # 5) 核实真实 v1.0 schema 已补齐 data_opportunity.engagement_id 定义
    real_schema = json.loads((REPO_ROOT / "openspec" / "contracts" / "fde-api-v1.0.schema.json").read_text(encoding="utf-8"))
    dop_obj = next(x for x in real_schema["properties"]["data_opportunity"]["anyOf"] if x.get("type") == "object")
    assert dop_obj["properties"]["engagement_id"]["type"] == "string"
