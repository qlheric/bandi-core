"""v0.9.0 单元与安全红队集成测试（D-011 / D-012 / D-028 / D-035 / D-037 / D-048 / D-049）：
1. Operate 自动回归巡检（operate_patrol）：
   - 工作区囚禁（拒绝 .. / 盘符 / 绝对路径）
   - 健康巡检与回归漂移告警（验证只通过 portal_notifier 发送纯脱敏元数据，绝不泄露客户名/文件内容）
   - 批量组合巡检严格遵循 allowed_engagements 权限隔离
   - 配置文件损坏时 fail-closed（corrupt + alert_active=True）
2. 多项目经营驾驶舱（portfolio）：
   - 聚合阶段/密级/三段门禁/风险计数/l3_real_acceptance_count=0 与 P0>P1>P2 行动队列
   - 单项目损坏 fail-isolated 不拖垮全局
   - engagement_scopes 严格隔离不泄露越权项目
3. 模板复用记账、产品回流与人审单步升格（template_lifecycle）：
   - 绝不覆写旧版（要求递增 SemVer）
   - customer_ref 脱敏守卫（拒绝邮箱/手机号/空白）
   - 复用与回流绝不自动改 level
   - 升格强制单步、强制契约门禁（evaluate_template.eligible）与独立复核人（禁自审）
4. HTTP API RBAC/Scope 红队与 CLI 端到端冒烟。
"""

from __future__ import annotations

import hashlib
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts import fde as fde_cli
from v2.console import server as console_server
from v2.fde import (
    operate_patrol,
    portfolio,
    store,
    team_auth,
    template_extract,
    template_lifecycle,
    template_store,
    value_operate,
    writer,
)
from v2.portal import notifier as portal_notifier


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


def _seed_active_engagement(
    data_dir: Path,
    eid: str,
    *,
    customer: str = "机密客户名XYZ",
    data_level: str = "L3",
) -> Path:
    writer.create_engagement(
        data_dir,
        tenant_id="t-v09",
        engagement_id=eid,
        customer=customer,
        title=f"项目-{eid}",
        data_level=data_level,
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-09",
        sow_ref="SOW-09",
        client_dri="dri@secret-client.example",
        compliance_path="脱敏离线",
    )
    writer.create_ard(
        data_dir,
        eid,
        problem="需要持续回归监控与多项目经营视角",
        scope="巡检+驾驶舱+模板演进",
        non_goals=["不接真实客户业务"],
        acceptance=[{"ac_id": "AC-1", "statement": "回归巡检正常", "verification": "patrol"}],
    )
    writer.lock_ard(data_dir, eid)
    return store.engagement_dir(data_dir, eid)


# ---------------------------------------------------------------- 1. Operate 自动回归巡检


def test_operate_patrol_jail_regression_sanitized_alert_and_corrupt_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    eng_dir = _seed_active_engagement(tmp_path, "eng-patrol-1", customer="秘密金融客户A")
    ws = eng_dir / "patrol_assets"
    ws.mkdir(parents=True, exist_ok=True)
    target = ws / "output.txt"
    target.write_text("EXPECTED_OK_TOKEN_SECRET_CONTENT\n", encoding="utf-8")

    # 1) 工作区路径穿越被拦截
    for bad in ("../escape", "C:\\Windows", "/etc", "a/../b"):
        with pytest.raises(operate_patrol.OperatePatrolError) as exc_ws:
            operate_patrol.save_patrol_config(
                tmp_path,
                "eng-patrol-1",
                suite_name="daily-check",
                workspace_subdir=bad,
                cases=[{"case_id": "c1", "assertions": [{"type": "file_exists", "path": "output.txt"}]}],
            )
        assert exc_ws.value.code == "invalid_workspace"

    # 2) 保存合法配置并跑健康巡检（不发告警）
    sent_events: list[dict[str, Any]] = []
    monkeypatch.setattr(portal_notifier, "NOTIFY_SENDER", lambda ev: (sent_events.append(ev) or True))

    operate_patrol.save_patrol_config(
        tmp_path,
        "eng-patrol-1",
        suite_name="daily-check",
        workspace_subdir="patrol_assets",
        schedule="daily",
        min_pass_rate=1.0,
        cases=[
            {
                "case_id": "c-ok",
                "assertions": [{"type": "file_contains", "path": "output.txt", "contains": "EXPECTED_OK_TOKEN"}],
            }
        ],
    )
    r1 = operate_patrol.run_engagement_patrol(tmp_path, "eng-patrol-1", patrol_id="p-001")
    assert r1["patrol_run"]["status"] == "healthy"
    assert r1["patrol_run"]["pass_rate"] == 1.0
    assert r1["patrol_run"]["alert_sent"] is False
    assert sent_events == []

    # 3) 破坏输出制造回归 → 检出告警且仅推送纯脱敏载荷（绝不含客户真名/文件内容）
    target.write_text("BROKEN_CONTENT_LEAK_GUARD\n", encoding="utf-8")
    r2 = operate_patrol.run_engagement_patrol(tmp_path, "eng-patrol-1", patrol_id="p-002")
    pr2 = r2["patrol_run"]
    assert pr2["status"] == "alert"
    assert pr2["regression_detected"] is True
    assert any(d.startswith("eval_below_threshold") for d in pr2["drift_reasons"])
    assert "eval_regression_detected" in pr2["drift_reasons"]
    assert pr2["alert_sent"] is True
    assert len(sent_events) == 1
    ev_blob = json.dumps(sent_events[0], ensure_ascii=False)
    assert sent_events[0]["engagement_id"] == "eng-patrol-1"
    assert sent_events[0]["action"] == "operate_patrol_alert"
    assert "秘密金融客户A" not in ev_blob
    assert "BROKEN_CONTENT_LEAK_GUARD" not in ev_blob

    # 4) 重复 patrol_id 拒写
    with pytest.raises(operate_patrol.OperatePatrolError) as exc_dup:
        operate_patrol.run_engagement_patrol(tmp_path, "eng-patrol-1", patrol_id="p-002")
    assert exc_dup.value.code == "already_exists"

    # 5) 巡检配置损坏 → summarize_patrol fail-closed
    operate_patrol.patrol_config_path(tmp_path, "eng-patrol-1").write_text("{broken-json", encoding="utf-8")
    summary = operate_patrol.summarize_patrol(tmp_path, "eng-patrol-1")
    assert summary["status"] == "corrupt"
    assert summary["alert_active"] is True


# ---------------------------------------------------------------- 2. 多项目经营驾驶舱与权限隔离


def test_portfolio_aggregation_fault_isolation_and_scope_filtering(tmp_path: Path) -> None:
    # 项目 A：健康 + patrol 健康
    dir_a = _seed_active_engagement(tmp_path, "eng-a", customer="客户A", data_level="L2")
    (dir_a / "ok.txt").write_text("green", encoding="utf-8")
    operate_patrol.save_patrol_config(
        tmp_path,
        "eng-a",
        suite_name="s-a",
        cases=[{"case_id": "c1", "assertions": [{"type": "file_contains", "path": "ok.txt", "contains": "green"}]}],
    )
    operate_patrol.run_engagement_patrol(tmp_path, "eng-a", patrol_id="pa-1", notify=False)

    # 项目 B：巡检告警 + Operate 漂移复盘
    dir_b = _seed_active_engagement(tmp_path, "eng-b", customer="客户B", data_level="L3")
    (dir_b / "ok.txt").write_text("bad", encoding="utf-8")
    operate_patrol.save_patrol_config(
        tmp_path,
        "eng-b",
        suite_name="s-b",
        cases=[{"case_id": "c1", "assertions": [{"type": "file_contains", "path": "ok.txt", "contains": "green"}]}],
    )
    operate_patrol.run_engagement_patrol(tmp_path, "eng-b", patrol_id="pb-1", notify=False)
    value_operate.record_post_launch_review(
        tmp_path,
        "eng-b",
        review_id="rev-30d",
        window="30d",
        actual_adoption_rate=0.4,
        value_summary="发现漂移",
        regression_passed=False,
        drift_detected=True,
        decision="tune",
    )

    # 项目 C：Draft 待激活
    writer.create_engagement(
        tmp_path, tenant_id="t-v09", engagement_id="eng-c", customer="客户C", title="草稿项目", data_level="L1",
    )

    # 项目 D：engagement.json 损坏（验证 fail-isolated）
    broken_dir = store.engagements_root(tmp_path) / "eng-d"
    broken_dir.mkdir(parents=True, exist_ok=True)
    (broken_dir / "engagement.json").write_text("{corrupt", encoding="utf-8")

    # 1) 全盘经营视图
    pf = portfolio.build_portfolio_summary(tmp_path)
    assert pf["total_engagements"] == 4
    assert pf["healthy_engagements"] == 3
    assert pf["corrupt_count"] == 1
    assert pf["corrupt_engagements"][0]["engagement_id"] == "eng-d"
    assert pf["l3_real_acceptance_count"] == 0
    assert pf["by_data_level"] == {"L1": 1, "L2": 1, "L3": 1}
    assert pf["risk_counters"]["patrol_alert_count"] == 1
    assert pf["risk_counters"]["drift_review_count"] == 1

    # 校验行动队列按 P0 > P1 > P2 稳定排序
    severities = [item["severity"] for item in pf["attention_queue"]]
    rank = {"P0": 0, "P1": 1, "P2": 2}
    assert [rank[s] for s in severities] == sorted(rank[s] for s in severities)
    assert any(i["engagement_id"] == "eng-b" and i["code"] == "operate_patrol_alert" and i["severity"] == "P0" for i in pf["attention_queue"])
    assert any(i["engagement_id"] == "eng-d" and i["code"] == "engagement_corrupt" and i["severity"] == "P0" for i in pf["attention_queue"])

    # 2) Scope 权限隔离：只允许访问 eng-a 时绝不泄露 eng-b / eng-c / eng-d
    scoped_pf = portfolio.build_portfolio_summary(tmp_path, allowed_engagements=["eng-a"])
    assert scoped_pf["scoped"] is True
    assert scoped_pf["total_engagements"] == 1
    assert scoped_pf["corrupt_count"] == 0
    blob = json.dumps(scoped_pf, ensure_ascii=False)
    for forbidden in ("eng-b", "eng-c", "eng-d", "客户B", "客户C"):
        assert forbidden not in blob


# ---------------------------------------------------------------- 3. 模板复用记账、回流与人审单步升格


def test_template_lifecycle_immutable_versions_pii_guard_and_stepwise_promotion(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-tpl-src", customer="某大型银行", data_level="L2")
    template_extract.extract_and_save_pattern_template(
        tmp_path,
        "eng-tpl-src",
        template_id="pg-advisor-tpl",
        name="只读索引顾问模板",
        owner="fde-core",
        version="0.1.0",
        verified_by="lead@corp.local",
    )
    v01_before = template_store.get_template(tmp_path, "pg-advisor-tpl", "0.1.0")
    v01_hash = hashlib.sha256(json.dumps(v01_before, sort_keys=True).encode("utf-8")).hexdigest()

    # 1) customer_ref 含 PII（邮箱 / 手机号 / 空白）必拒
    for bad_cust in ("zhang@bank.com", "13812345678", "cust bank"):
        with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_pii:
            template_lifecycle.record_reuse_evidence(
                tmp_path,
                template_id="pg-advisor-tpl",
                base_version="0.1.0",
                new_version="0.2.0",
                engagement_id="eng-tpl-src",
                customer_ref=bad_cust,
                success=True,
                evidence_ref="ev:1",
                verified_by="fde@corp.local",
            )
        assert exc_pii.value.code == "pii_in_customer_ref"

    # 2) 未递增版本必拒
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_ver:
        template_lifecycle.record_reuse_evidence(
            tmp_path,
            template_id="pg-advisor-tpl",
            base_version="0.1.0",
            new_version="0.1.0",
            engagement_id="eng-tpl-src",
            customer_ref="cust-fin-01",
            success=True,
            evidence_ref="ev:1",
            verified_by="fde@corp.local",
        )
    assert exc_ver.value.code == "version_not_incremented"

    # 3) 登记第 1 条脱敏成功复用 → 派生 0.2.0，不自动升格 level，旧版 0.1.0 纹丝不动
    r_reuse1 = template_lifecycle.record_reuse_evidence(
        tmp_path,
        template_id="pg-advisor-tpl",
        base_version="0.1.0",
        new_version="0.2.0",
        engagement_id="eng-tpl-src",
        customer_ref="cust-fin-01",
        success=True,
        evidence_ref="ev:eval-01",
        verified_by="fde@corp.local",
        notes="首次复验通过",
    )
    assert r_reuse1["template"]["level"] == "pattern"
    assert r_reuse1["report"]["successful_reuses"] == 1
    assert hashlib.sha256(
        json.dumps(template_store.get_template(tmp_path, "pg-advisor-tpl", "0.1.0"), sort_keys=True).encode("utf-8")
    ).hexdigest() == v01_hash

    # 4) 显式无产品回流的 pattern 尝试升格 accelerator → 硬拒 promotion_blocked (product_feedback_missing)
    template_store.save_template(
        tmp_path,
        {
            "format_version": 1,
            "template_id": "no-fb-tpl",
            "name": "无回流模板",
            "level": "pattern",
            "owner": "fde-core",
            "version": "0.1.0",
            "measured_at": "2026-12-23",
            "limitations": ["仅用于测试"],
            "evaluation_ref": "eval:1",
            "upgrade_policy": "semver",
            "deprecation_policy": "1-version",
            "product_feedback": {"knowledge_refs": [], "component_refs": [], "lesson_refs": []},
            "reuse_evidence": [
                {
                    "engagement_id": "eng-tpl-src",
                    "customer_ref": "cust-fin-01",
                    "success": True,
                    "evidence_ref": "ev:1",
                    "verified_by": "fde@corp.local",
                }
            ],
        },
    )
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_fb_missing:
        template_lifecycle.promote_template_level(
            tmp_path,
            template_id="no-fb-tpl",
            base_version="0.1.0",
            new_version="0.2.0",
            target_level="accelerator",
            actor="lead@corp.local",
            reviewed_by="reviewer@corp.local",
        )
    assert exc_fb_missing.value.code == "promotion_blocked"
    assert "product_feedback_missing" in str(exc_fb_missing.value)

    # 5) 追加产品回流 → 0.3.0（重复引用拒绝）
    r_fb = template_lifecycle.record_product_feedback(
        tmp_path,
        template_id="pg-advisor-tpl",
        base_version="0.2.0",
        new_version="0.3.0",
        knowledge_refs=["kb:pg-readonly-guide"],
        component_refs=["cmp:counterfactual-explain"],
    )
    assert r_fb["template"]["level"] == "pattern"
    assert r_fb["report"]["feedback_ref_count"] >= 2
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_dup_fb:
        template_lifecycle.record_product_feedback(
            tmp_path,
            template_id="pg-advisor-tpl",
            base_version="0.3.0",
            new_version="0.3.1",
            knowledge_refs=["kb:pg-readonly-guide"],
        )
    assert exc_dup_fb.value.code == "duplicate_feedback_ref"

    # 6) 禁止跳级（pattern → certified_solution）与禁止自审
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_skip:
        template_lifecycle.promote_template_level(
            tmp_path,
            template_id="pg-advisor-tpl",
            base_version="0.3.0",
            new_version="0.4.0",
            target_level="certified_solution",
            actor="lead@corp.local",
            reviewed_by="reviewer@corp.local",
        )
    assert exc_skip.value.code == "invalid_promotion_step"

    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_self:
        template_lifecycle.promote_template_level(
            tmp_path,
            template_id="pg-advisor-tpl",
            base_version="0.3.0",
            new_version="0.4.0",
            target_level="accelerator",
            actor="lead@corp.local",
            reviewed_by="lead@corp.local",
        )
    assert exc_self.value.code == "self_review_forbidden"

    # 7) 独立复核人单步升格至 accelerator@0.4.0
    p1 = template_lifecycle.promote_template_level(
        tmp_path,
        template_id="pg-advisor-tpl",
        base_version="0.3.0",
        new_version="0.4.0",
        target_level="accelerator",
        actor="lead@corp.local",
        reviewed_by="reviewer@corp.local",
        reason="1 客户复验 + 知识/组件回流齐全",
    )
    assert p1["template"]["level"] == "accelerator"
    assert p1["template"]["promotion_record"]["reviewed_by"] == "reviewer@corp.local"

    # 8) 仅 1 个不同客户时尝试升格 certified_solution → 拒绝 promotion_blocked
    with pytest.raises(template_lifecycle.TemplateLifecycleError) as exc_cert_blk:
        template_lifecycle.promote_template_level(
            tmp_path,
            template_id="pg-advisor-tpl",
            base_version="0.4.0",
            new_version="1.0.0",
            target_level="certified_solution",
            actor="lead@corp.local",
            reviewed_by="reviewer@corp.local",
        )
    assert exc_cert_blk.value.code == "promotion_blocked"

    # 9) 补第 2 个不同脱敏客户复用（0.5.0）后再人审升格 certified_solution@1.0.0 → 成功
    template_lifecycle.record_reuse_evidence(
        tmp_path,
        template_id="pg-advisor-tpl",
        base_version="0.4.0",
        new_version="0.5.0",
        engagement_id="eng-tpl-src",
        customer_ref="cust-telco-02",
        success=True,
        evidence_ref="ev:eval-02",
        verified_by="fde2@corp.local",
    )
    p2 = template_lifecycle.promote_template_level(
        tmp_path,
        template_id="pg-advisor-tpl",
        base_version="0.5.0",
        new_version="1.0.0",
        target_level="certified_solution",
        actor="lead@corp.local",
        reviewed_by="architect@corp.local",
    )
    assert p2["template"]["level"] == "certified_solution"
    assert p2["report"]["eligible"] is True
    assert p2["report"]["distinct_customers"] == ["cust-fin-01", "cust-telco-02"]


# ---------------------------------------------------------------- 4. HTTP RBAC/Scope 红队与 CLI 冒烟


def test_http_v09_routes_rbac_scope_isolation_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    dir_a = _seed_active_engagement(tmp_path, "eng-http-a", customer="客户Alpha", data_level="L2")
    dir_b = _seed_active_engagement(tmp_path, "eng-http-b", customer="客户Beta", data_level="L3")
    (dir_a / "m.txt").write_text("alpha-ok", encoding="utf-8")
    (dir_b / "m.txt").write_text("beta-ok", encoding="utf-8")

    template_extract.extract_and_save_pattern_template(
        tmp_path,
        "eng-http-a",
        template_id="http-tpl",
        name="HTTP测试模板",
        owner="fde-team",
        version="0.1.0",
        verified_by="lead@corp.local",
    )

    fde_scoped = team_auth.create_operator(
        tmp_path,
        operator_id="fde-a",
        email="fde-a@corp.local",
        name="A项目FDE",
        role="fde",
        engagement_scopes=["eng-http-a"],
    )
    lead_scoped = team_auth.create_operator(
        tmp_path,
        operator_id="lead-a",
        email="lead-a@corp.local",
        name="A项目主管",
        role="fde_lead",
        engagement_scopes=["eng-http-a"],
    )
    lead_global = team_auth.create_operator(
        tmp_path,
        operator_id="lead-all",
        email="lead-all@corp.local",
        name="全局主管",
        role="fde_lead",
    )

    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 1) scoped 操作员配置越界项目 patrol → 403 engagement_scope_forbidden
        st, res = _http_call(
            base, "POST", "/api/fde/engagements/eng-http-b/patrol/config",
            headers={"X-Console-Token": fde_scoped["token"]},
            body={"suite_name": "s", "cases": [{"case_id": "c1", "assertions": [{"type": "file_exists", "path": "m.txt"}]}]},
        )
        assert st == 403 and res["error"]["code"] == "engagement_scope_forbidden"

        # 2) 配置 A 与 B 的 patrol
        for eid, tok, text in (
            ("eng-http-a", fde_scoped["token"], "alpha-ok"),
            ("eng-http-b", lead_global["token"], "beta-ok"),
        ):
            st, _ = _http_call(
                base, "POST", f"/api/fde/engagements/{eid}/patrol/config",
                headers={"X-Console-Token": tok},
                body={
                    "suite_name": f"suite-{eid}",
                    "cases": [{"case_id": "c1", "assertions": [{"type": "file_contains", "path": "m.txt", "contains": text}]}],
                },
            )
            assert st == 200

        # 3) 普通 fde 触发全组合巡检 → 403 forbidden
        st, denied = _http_call(
            base, "POST", "/api/fde/portfolio/patrol",
            headers={"X-Console-Token": fde_scoped["token"]},
            body={"notify": False},
        )
        assert st == 403 and denied["error"]["code"] == "forbidden"

        # 4) scoped lead 触发组合巡检 → 仅跑 eng-http-a（绝不触碰 eng-http-b）
        st, pp = _http_call(
            base, "POST", "/api/fde/portfolio/patrol",
            headers={"X-Console-Token": lead_scoped["token"]},
            body={"notify": False},
        )
        assert st == 200
        assert pp["portfolio_patrol"]["executed_count"] == 1
        assert pp["portfolio_patrol"]["runs"][0]["engagement_id"] == "eng-http-a"

        # 5) GET /api/fde/portfolio：scoped 仅看 1 个，global 看 2 个
        st, pf_s = _http_call(base, "GET", "/api/fde/portfolio", headers={"X-Console-Token": fde_scoped["token"]})
        assert st == 200 and pf_s["portfolio"]["total_engagements"] == 1
        assert "eng-http-b" not in json.dumps(pf_s)

        st, pf_g = _http_call(base, "GET", "/api/fde/portfolio", headers={"X-Console-Token": lead_global["token"]})
        assert st == 200 and pf_g["portfolio"]["total_engagements"] == 2

        # 6) 模板生命周期 HTTP：越界 engagement_id 403、普通 fde 升格 403、lead 自审 409、lead 独立复核 201
        st, res = _http_call(
            base, "POST", "/api/fde/catalog-lifecycle/reuse",
            headers={"X-Console-Token": fde_scoped["token"]},
            body={
                "template_id": "http-tpl", "base_version": "0.1.0", "new_version": "0.2.0",
                "engagement_id": "eng-http-b", "customer_ref": "cust-x", "success": True, "evidence_ref": "ev:1",
            },
        )
        assert st == 403 and res["error"]["code"] == "engagement_scope_forbidden"

        st, _ = _http_call(
            base, "POST", "/api/fde/catalog-lifecycle/reuse",
            headers={"X-Console-Token": fde_scoped["token"]},
            body={
                "template_id": "http-tpl", "base_version": "0.1.0", "new_version": "0.2.0",
                "engagement_id": "eng-http-a", "customer_ref": "cust-alpha-01", "success": True, "evidence_ref": "ev:1",
            },
        )
        assert st == 201

        st, _ = _http_call(
            base, "POST", "/api/fde/catalog-lifecycle/feedback",
            headers={"X-Console-Token": fde_scoped["token"]},
            body={
                "template_id": "http-tpl", "base_version": "0.2.0", "new_version": "0.3.0",
                "knowledge_refs": ["kb:http-1"],
            },
        )
        assert st == 201

        st, res = _http_call(
            base, "POST", "/api/fde/catalog-lifecycle/promote",
            headers={"X-Console-Token": fde_scoped["token"]},
            body={
                "template_id": "http-tpl", "base_version": "0.3.0", "new_version": "0.4.0",
                "target_level": "accelerator", "reviewed_by": "other@corp.local",
            },
        )
        assert st == 403 and res["error"]["code"] == "forbidden"

        st, res = _http_call(
            base, "POST", "/api/fde/catalog-lifecycle/promote",
            headers={"X-Console-Token": lead_global["token"]},
            body={
                "template_id": "http-tpl", "base_version": "0.3.0", "new_version": "0.4.0",
                "target_level": "accelerator", "reviewed_by": "lead-all@corp.local",
            },
        )
        assert st == 409 and res["error"]["code"] == "self_review_forbidden"

        st, res = _http_call(
            base, "POST", "/api/fde/catalog-lifecycle/promote",
            headers={"X-Console-Token": lead_global["token"]},
            body={
                "template_id": "http-tpl", "base_version": "0.3.0", "new_version": "0.4.0",
                "target_level": "accelerator", "reviewed_by": "reviewer@corp.local",
            },
        )
        assert st == 201 and res["template"]["level"] == "accelerator"

        # 7) security-status 指向当前有效契约
        st, sec = _http_call(base, "GET", "/api/fde/system/security-status", headers={"X-Console-Token": lead_global["token"]})
        assert st == 200 and sec["contract_schema"]["version"] in ("v0.9", "v1.0") and sec["contract_schema"]["present"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()

    # 8) CLI 端到端冒烟
    cases_json = tmp_path / "cli_patrol_cases.json"
    cases_json.write_text(
        json.dumps([{"case_id": "cli-p1", "assertions": [{"type": "file_contains", "path": "m.txt", "contains": "beta-ok"}]}]),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "portfolio"]) == 0
    assert json.loads(capsys.readouterr().out)["portfolio"]["total_engagements"] == 2

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "patrol-config", "eng-http-b",
        "--suite", "cli-patrol", "--cases", str(cases_json), "--no-notify",
    ]) == 0
    capsys.readouterr()

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "patrol-run", "eng-http-b", "--patrol-id", "cli-pr-1", "--no-notify",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["patrol_run"]["status"] == "healthy"

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "patrol-portfolio", "--scope", "eng-http-b", "--no-notify",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["portfolio_patrol"]["executed_count"] == 1

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "template-reuse", "http-tpl",
        "--base-version", "0.4.0", "--new-version", "0.5.0",
        "--engagement", "eng-http-b", "--customer-ref", "cust-beta-02",
        "--evidence-ref", "ev:cli-2", "--verified-by", "fde-b@corp.local",
    ]) == 0
    capsys.readouterr()

    assert fde_cli.main([
        "--data-dir", str(tmp_path), "--json", "template-promote", "http-tpl",
        "--base-version", "0.5.0", "--new-version", "1.0.0",
        "--to", "certified_solution", "--actor", "lead@corp.local", "--reviewed-by", "arch@corp.local",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["template"]["level"] == "certified_solution"
