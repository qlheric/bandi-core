"""Change 4 Group 1 回归测试：64/64 HA 注册表、轻量语义层扩展、运行反馈三态（严守 R4）与人审三区隔离飞轮。"""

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
    context_ledger,
    golden_eval,
    http_app as fde_http_app,
    pg_repository,
    pg_snapshot,
    pre_cutover,
    repository as fde_repo,
    semantics_feedback,
    state_io,
    team_auth,
    writer as fde_writer,
)


def _seed_eng(data_dir: Path, eid: str = "eng-c4-sem", *, data_level: str = "L2") -> str:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id=eid,
        customer="ACME",
        title="Change4 Semantics Test",
        data_level=data_level,
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-C4",
        sow_ref="SOW-C4",
        client_dri="boss@acme.local",
        compliance_path="standard",
    )
    return eid


def _http_call(base: str, method: str, path: str, headers: dict[str, str], payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req_hdrs = dict(headers)
    if data is not None:
        req_hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=req_hdrs)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def test_registry_64_domains_and_sqlite_ha_roundtrip_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 PERSISTENT_STATE_REGISTRY 达到 64/64 = 100% HA，0 新增 PG 表，并验证 3 个新域迁移/读回/导出闭环。"""
    assert len(state_io.PERSISTENT_STATE_REGISTRY) == 64
    for dom in ("runtime_feedback", "human_review_zones", "pre_cutover_checklist"):
        assert dom in state_io.REGISTRY_BY_DOMAIN_ID
    cov = state_io.ha_domain_coverage_report(tmp_path)
    assert cov["total_persistent_domains"] == 64
    assert cov["ha_wired_domains"] == 64
    assert cov["coverage_percent"] == 100.0

    src_dir = tmp_path / "src_file"
    eid = _seed_eng(src_dir, "eng-ha64", data_level="L2")
    semantics_feedback.record_runtime_feedback(
        src_dir,
        eid,
        feedback_layer="tool_error",
        outcome_status="outcome_unknown",
        summary="ERP 写入请求超时，状态未知",
        request_auto_retry=True,
    )
    raw_res = semantics_feedback.ingest_raw_feedback_sample(
        src_dir,
        eid,
        feedback_layer="model_error",
        raw_summary="摘要漏报核心约束",
    )
    assert raw_res["ok"] is True
    pre_cutover.save_pre_cutover_checklist(
        src_dir,
        eid,
        [{"item_id": "day0_admin_bootstrap", "checked": True, "evidence_ref": "scripts/cutover.ps1#L12"}],
        actor="lead@corp.local",
        actor_role="fde_lead",
    )

    ha_db = tmp_path / "ha64.sqlite3"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    repo.ensure_schema()
    mig = pg_snapshot.migrate_file_to_ha_repository(src_dir, repo, dry_run=False, verify=True)
    assert mig["ok"] is True and mig["post_verify_passed"] is True
    assert mig["migrated_counts_by_namespace"].get("human_review_zones", 0) == 1
    assert mig["migrated_counts_by_namespace"].get("pre_cutover_checklist", 0) == 1
    assert pg_snapshot.inspect_ha_table_counts(repo).get("bandi_run_events", 0) >= 1

    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    fde_repo.reset_active_repository_cache()
    exp_dir = tmp_path / "ha64_export"
    try:
        try:
            empty_pod = tmp_path / "empty_pod_b"
            empty_pod.mkdir()
            fb_list = semantics_feedback.list_runtime_feedback(empty_pod, eid)
            assert fb_list["total"] == 1
            assert fb_list["outcome_unknown_count"] == 1
            assert fb_list["items"][0]["auto_retry_allowed"] is False

            zones = semantics_feedback.load_human_review_zones(empty_pod, eid)
            assert zones["status"] == "valid" and len(zones["raw_zone"]) == 1

            pc_doc = pre_cutover.load_pre_cutover_checklist(empty_pod, eid)
            assert pc_doc["status"] == "valid" and pc_doc["completed_count"] == 1
        finally:
            monkeypatch.undo()
            fde_repo.reset_active_repository_cache()

        pg_snapshot.export_engagement_to_files(repo, eid, exp_dir)
        assert (exp_dir / "fde" / "engagements" / eid / "feedback" / "runtime-feedback.jsonl").is_file()
        assert (exp_dir / "fde" / "engagements" / eid / "feedback" / "human-review-zones.json").is_file()
        assert (exp_dir / "fde" / "engagements" / eid / "pre-cutover-checklist.json").is_file()
    finally:
        repo.close()
        monkeypatch.undo()
        fde_repo.reset_active_repository_cache()

    # 切回 File-First 后端实际重读导出目录中的全部 3 个新域，验证导出文件结构真实可读（Codex #31）
    fb_exp = semantics_feedback.list_runtime_feedback(exp_dir, eid)
    assert fb_exp["total"] == 1 and fb_exp["outcome_unknown_count"] == 1
    zones_exp = semantics_feedback.load_human_review_zones(exp_dir, eid)
    assert zones_exp["status"] == "valid" and len(zones_exp["raw_zone"]) == 1
    pc_exp = pre_cutover.load_pre_cutover_checklist(exp_dir, eid)
    assert pc_exp["status"] == "valid" and pc_exp["completed_count"] == 1


def test_lightweight_semantic_layer_on_context_ledger_and_conflict_detection(tmp_path: Path) -> None:
    """验证直接扩展 context_ledger 落轻量语义层、旧记录零破坏兼容、同 term_key 冲突检测与写接口重放安全约束。"""
    eid = _seed_eng(tmp_path, "eng-sem-view", data_level="L2")

    # 1) 旧记录无 semantic_meta / contract_meta 正常加载
    context_ledger.add_business_fact(tmp_path, eid, category="business_rule", statement="传统无语义元数据旧事实")
    context_ledger.add_system_interface(
        tmp_path, eid, system_name="LegacyERP", interface_ref="/api/legacy", protocol="rest", access_mode="read_only"
    )
    view0 = semantics_feedback.build_semantic_view(tmp_path, eid)
    assert view0["status"] == "valid" and view0["terms_count"] == 0 and view0["interfaces_count"] == 1

    # 2) 登记两条同 term_key 不同口径的活跃业务事实 → 自动检出 term_conflicts
    context_ledger.add_business_fact(
        tmp_path,
        eid,
        category="terminology",
        statement="财务口径毛利率=(含税收入-采购成本)/含税收入",
        semantic_meta={
            "term_key": "gross_margin_rate",
            "aliases": ["毛利率", "财务毛利"],
            "metric_formula": "(tax_rev - cost) / tax_rev",
            "entity_domain": "order",
            "boundary_rules": ["不含运费补贴"],
        },
    )
    context_ledger.add_business_fact(
        tmp_path,
        eid,
        category="terminology",
        statement="业务口径毛利率=(实收净额-原料成本)/实收净额",
        semantic_meta={
            "term_key": "gross_margin_rate",
            "aliases": ["业务毛利"],
            "metric_formula": "(net_rev - material_cost) / net_rev",
            "entity_domain": "order",
        },
    )

    # 3) 写接口声明 side_effect_level 与 retry_safety；非法枚举及只读配写副作用必须 fail-closed
    with pytest.raises(context_ledger.ContextLedgerError) as exc_se:
        context_ledger.add_system_interface(
            tmp_path,
            eid,
            system_name="ERP",
            interface_ref="/api/r",
            access_mode="read_only",
            contract_meta={"side_effect_level": "mutating_write"},
        )
    assert exc_se.value.code == "invalid"

    with pytest.raises(context_ledger.ContextLedgerError) as exc_rs:
        context_ledger.add_system_interface(
            tmp_path,
            eid,
            system_name="ERP",
            interface_ref="/api/w",
            access_mode="write_action",
            approval_policy="需财务主管复核",
            contract_meta={"retry_safety": "yolo_retry"},
        )
    assert exc_rs.value.code == "invalid"

    ifc_res = context_ledger.add_system_interface(
        tmp_path,
        eid,
        system_name="ERP",
        interface_ref="POST /api/orders/settle",
        access_mode="write_action",
        approval_policy="必须四眼审批后执行",
        contract_meta={
            "http_method": "POST",
            "path_pattern": "/api/orders/settle",
            "side_effect_level": "mutating_write",
            "retry_safety": "non_replayable",
            "owner_system": "finance-erp",
        },
    )
    assert ifc_res["system_interface"]["contract_meta"]["retry_safety"] == "non_replayable"

    view1 = semantics_feedback.build_semantic_view(tmp_path, eid)
    assert view1["terms_count"] == 2
    assert len(view1["term_conflicts"]) == 1
    assert view1["term_conflicts"][0]["term_key"] == "gross_margin_rate"
    assert view1["non_replayable_interfaces_count"] == 1

    # 4) dedupe=True 补写 contract_meta 须合并持久化；冲突的 contract_meta 须抛 conflict（DSH #3）
    merged_legacy = context_ledger.add_system_interface(
        tmp_path,
        eid,
        system_name="LegacyERP",
        interface_ref="/api/legacy",
        protocol="rest",
        access_mode="read_only",
        contract_meta={"side_effect_level": "read_only", "retry_safety": "safe_replay"},
        dedupe=True,
    )
    assert merged_legacy["updated_contract_meta"] is True
    assert merged_legacy["system_interface"]["contract_meta"]["retry_safety"] == "safe_replay"
    with pytest.raises(context_ledger.ContextLedgerError) as exc_conf:
        context_ledger.add_system_interface(
            tmp_path,
            eid,
            system_name="LegacyERP",
            interface_ref="/api/legacy",
            protocol="rest",
            access_mode="read_only",
            contract_meta={"side_effect_level": "read_only", "retry_safety": "non_replayable"},
            dedupe=True,
        )
    assert exc_conf.value.code == "conflict"


def test_runtime_feedback_r4_no_auto_retry_and_three_zone_flywheel(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """验证运行反馈三态（严守 R4 outcome_unknown 与 non_replayable 禁自动重试 + PII 脱敏）与三区四眼回流黄金集飞轮。"""
    eid = _seed_eng(tmp_path, "eng-flywheel", data_level="L1")
    ifc = context_ledger.add_system_interface(
        tmp_path,
        eid,
        system_name="ERP",
        interface_ref="POST /api/pay",
        access_mode="write_action",
        approval_policy="主管双签",
        contract_meta={"side_effect_level": "mutating_write", "retry_safety": "non_replayable"},
    )["system_interface"]

    # 1) R4 阴性对照：outcome_unknown 即使传 request_auto_retry=True 也必须强制 auto_retry_allowed=False，且脱敏 Bearer/凭据
    fake_tok = "sk-" + "1234567890abcdef1234"
    fake_bearer = "eyJhbGciOi" + "J9.payload987654321.sig123456"
    fb_unk = semantics_feedback.record_runtime_feedback(
        tmp_path,
        eid,
        feedback_layer="tool_error",
        outcome_status="outcome_unknown",
        summary=f"调用支付网关超时，联系 alice@corp.example 13812345678 token={fake_tok} Authorization: Bearer {fake_bearer}",
        request_auto_retry=True,
    )["feedback"]
    assert fb_unk["auto_retry_allowed"] is False
    assert fb_unk["retry_block_reason"] == "R4_outcome_unknown_no_auto_retry"
    disk_fb = semantics_feedback.runtime_feedback_path(tmp_path, eid).read_text(encoding="utf-8")
    assert "alice@corp.example" not in disk_fb
    assert "13812345678" not in disk_fb
    assert fake_tok not in disk_fb
    assert fake_bearer not in disk_fb

    # 2) 关联 non_replayable、旧版无 contract_meta 的 write_action 及不存在的 interface_id 均须 fail-closed 禁自动重试
    fb_nr = semantics_feedback.record_runtime_feedback(
        tmp_path,
        eid,
        feedback_layer="tool_error",
        outcome_status="known_failure",
        summary="接口返回 502",
        interface_id=ifc["interface_id"],
        request_auto_retry=True,
    )["feedback"]
    assert fb_nr["auto_retry_allowed"] is False
    assert fb_nr["retry_block_reason"] == "interface_non_replayable_no_auto_retry"

    legacy_write_ifc = context_ledger.add_system_interface(
        tmp_path,
        eid,
        system_name="ERP",
        interface_ref="POST /api/legacy-write",
        access_mode="write_action",
        approval_policy="主管确认",
    )["system_interface"]
    fb_leg_w = semantics_feedback.record_runtime_feedback(
        tmp_path,
        eid,
        feedback_layer="tool_error",
        outcome_status="known_failure",
        summary="旧写接口未标注 retry_safety",
        interface_id=legacy_write_ifc["interface_id"],
        request_auto_retry=True,
    )["feedback"]
    assert fb_leg_w["auto_retry_allowed"] is False

    fb_missing_ifc = semantics_feedback.record_runtime_feedback(
        tmp_path,
        eid,
        feedback_layer="tool_error",
        outcome_status="known_failure",
        summary="未知接口 ID",
        interface_id="ifc_does_not_exist",
        request_auto_retry=True,
    )["feedback"]
    assert fb_missing_ifc["auto_retry_allowed"] is False

    # 阴性对照：通用 golden_eval 接口禁止伪造 human_review_flywheel 来源（Codex #4）
    with pytest.raises(golden_eval.GoldenEvalError) as exc_prot:
        golden_eval.create_golden_case(
            tmp_path,
            eid,
            title="伪造人审回流",
            category="redline_adversarial",
            source_type="human_review_flywheel",
            assertions=[{"type": "file_contains", "path": ".bandi/a.md", "contains": "ok"}],
        )
    assert exc_prot.value.code == "protected_source_type"

    # 3) 三区隔离飞轮：raw_zone → annotation_zone → review_zone（四眼）→ golden_eval
    raw_s = semantics_feedback.ingest_raw_feedback_sample(
        tmp_path,
        eid,
        feedback_layer="business_outcome",
        raw_summary="客户反馈报表输出漏掉合规免责声明",
        feedback_id=fb_unk["feedback_id"],
        ac_id="AC-1",
        captured_by="ops@corp.local",
    )["sample"]

    # 阴性对照：annotation_zone 拒绝指向不可变历史账本 ac-runs/...
    with pytest.raises(semantics_feedback.SemanticsFeedbackError) as exc_bad_t:
        semantics_feedback.annotate_feedback_sample(
            tmp_path,
            eid,
            raw_s["sample_id"],
            annotator="ann@corp.local",
            root_cause="漏声明",
            expected_behavior="必须包含免责声明",
            target_path="ac-runs/old_run.json",
            assertions=[{"kind": "file_contains", "target": "ac-runs/old_run.json", "expected": "免责声明"}],
        )
    assert exc_bad_t.value.code == "invalid_target_path"

    # 正常进入 annotation_zone（对齐候选工作区目标路径）
    ann = semantics_feedback.annotate_feedback_sample(
        tmp_path,
        eid,
        raw_s["sample_id"],
        annotator="ann@corp.local",
        root_cause="报表模板遗漏免责声明",
        expected_behavior="候选报表必须包含合规免责声明",
        target_path=".bandi/candidate-report.md",
        assertions=[{"type": "file_contains", "path": ".bandi/candidate-report.md", "contains": "免责声明"}],
        category="redline_adversarial",
    )["annotation"]

    # 阴性对照：未复核样本禁止直接回流黄金集
    with pytest.raises(semantics_feedback.SemanticsFeedbackError) as exc_unrev:
        semantics_feedback.promote_reviewed_sample_to_golden(tmp_path, eid, "revz_nonexistent")
    assert exc_unrev.value.code == "review_required"

    # 阴性对照：标注员本人自审必须被 sod_violation 拦截
    with pytest.raises(semantics_feedback.SemanticsFeedbackError) as exc_sod:
        semantics_feedback.review_feedback_sample(
            tmp_path,
            eid,
            ann["annotation_id"],
            reviewer="ann@corp.local",
            decision="approved",
        )
    assert exc_sod.value.code == "sod_violation"

    # 阴性对照：被驳回的复核样本严禁回流黄金集
    rev_rej = semantics_feedback.review_feedback_sample(
        tmp_path,
        eid,
        ann["annotation_id"],
        reviewer="rev@corp.local",
        decision="rejected",
        comment="断言颗粒度不够精确",
    )["review"]
    with pytest.raises(semantics_feedback.SemanticsFeedbackError) as exc_rej:
        semantics_feedback.promote_reviewed_sample_to_golden(tmp_path, eid, rev_rej["review_id"])
    assert exc_rej.value.code == "review_not_approved"

    # 正例：独立复核人批准后成功回流 golden_eval，重复回流保持幂等
    rev_ok = semantics_feedback.review_feedback_sample(
        tmp_path,
        eid,
        ann["annotation_id"],
        reviewer="rev@corp.local",
        decision="approved",
        comment="核对通过，准许入黄金集",
    )["review"]
    prom1 = semantics_feedback.promote_reviewed_sample_to_golden(tmp_path, eid, rev_ok["review_id"], actor="lead@corp.local")
    assert prom1["ok"] is True and prom1["already_promoted"] is False
    assert prom1["golden_case_id"]
    cases = golden_eval.list_golden_cases(tmp_path, eid)
    assert any(c["case_id"] == prom1["golden_case_id"] and c["source_type"] == "human_review_flywheel" for c in cases)

    prom2 = semantics_feedback.promote_reviewed_sample_to_golden(tmp_path, eid, rev_ok["review_id"], actor="lead@corp.local")
    assert prom2["already_promoted"] is True and prom2["golden_case_id"] == prom1["golden_case_id"]

    # 第二位独立复核人再次批准同一 annotation_id → promote 仍复用同一黄金用例不重复造垃圾（Claude #5）
    rev_ok2 = semantics_feedback.review_feedback_sample(
        tmp_path,
        eid,
        ann["annotation_id"],
        reviewer="rev2@corp.local",
        decision="approved",
        comment="二次确认",
    )["review"]
    prom3 = semantics_feedback.promote_reviewed_sample_to_golden(tmp_path, eid, rev_ok2["review_id"], actor="lead@corp.local")
    assert prom3["already_promoted"] is True and prom3["golden_case_id"] == prom1["golden_case_id"]

    # 阴性对照：批准后篡改磁盘上 annotation_zone 断言 → promote 必须报 integrity_error 阻断（Codex #5）
    raw_s2 = semantics_feedback.ingest_raw_feedback_sample(
        tmp_path, eid, feedback_layer="model_error", raw_summary="待篡改防线样本"
    )["sample"]
    ann2 = semantics_feedback.annotate_feedback_sample(
        tmp_path,
        eid,
        raw_s2["sample_id"],
        annotator="ann2@corp.local",
        root_cause="漏字段",
        expected_behavior="含目标字段",
        target_path=".bandi/check.md",
        assertions=[{"type": "file_contains", "path": ".bandi/check.md", "contains": "SAFE_OK"}],
    )["annotation"]
    rev_tamper = semantics_feedback.review_feedback_sample(
        tmp_path, eid, ann2["annotation_id"], reviewer="rev@corp.local", decision="approved"
    )["review"]
    zpath = semantics_feedback.review_zones_path(tmp_path, eid)
    zdoc = json.loads(zpath.read_text(encoding="utf-8"))
    for a in zdoc["annotation_zone"]:
        if a["annotation_id"] == ann2["annotation_id"]:
            a["assertions"][0]["contains"] = "TAMPERED_MALICIOUS"
    zpath.write_text(json.dumps(zdoc, ensure_ascii=False, indent=2), encoding="utf-8")
    with pytest.raises(semantics_feedback.SemanticsFeedbackError) as exc_tamp:
        semantics_feedback.promote_reviewed_sample_to_golden(tmp_path, eid, rev_tamper["review_id"], actor="lead@corp.local")
    assert exc_tamp.value.code == "integrity_error"

    # CLI 冒烟：bandi feedback list & review-zone show
    capsys.readouterr()
    assert bandi_cli.main(["feedback", "list", "--engagement", eid, "--data-dir", str(tmp_path), "--json"]) == 0
    out_fb = json.loads(capsys.readouterr().out)
    assert out_fb["total"] == 4 and out_fb["outcome_unknown_count"] == 1
    assert bandi_cli.main(["review-zone", "show", "--engagement", eid, "--data-dir", str(tmp_path), "--json"]) == 0
    out_rz = json.loads(capsys.readouterr().out)
    assert len(out_rz["zones"]["review_zone"]) == 4

    # 阴性对照：上下文账本损坏时关联 interface_id 必须 fail-closed 禁自动重试（Claude #4 / Codex #14）
    context_ledger.context_ledger_path(tmp_path, eid).write_text("{corrupt-ledger", encoding="utf-8")
    fb_corrupt = semantics_feedback.record_runtime_feedback(
        tmp_path,
        eid,
        feedback_layer="tool_error",
        outcome_status="known_failure",
        summary="账本损坏时禁自动重试",
        interface_id=ifc["interface_id"],
        request_auto_retry=True,
    )["feedback"]
    assert fb_corrupt["auto_retry_allowed"] is False


def test_layer3_http_routes_scope_and_portal_only_isolation(tmp_path: Path) -> None:
    """验证 Change 4 HTTP 路由严格受 portal_only 404 与 engagement_scopes 403 保护。"""
    eid_a = _seed_eng(tmp_path, "eng-l3-a", data_level="L1")
    eid_b = _seed_eng(tmp_path, "eng-l3-b", data_level="L1")
    op_a = team_auth.create_operator(
        tmp_path, operator_id="op-a", email="a@corp.local", name="A", role="fde", engagement_scopes=[eid_a]
    )
    op_rev = team_auth.create_operator(
        tmp_path, operator_id="op-rev", email="rev@corp.local", name="Reviewer", role="reviewer", engagement_scopes=[eid_a]
    )

    app_console = fde_http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    srv_console = fde_http_app.make_fde_server(app_console, host="127.0.0.1", port=0)
    threading.Thread(target=srv_console.serve_forever, daemon=True).start()
    base_c = f"http://127.0.0.1:{srv_console.server_address[1]}"

    app_portal = fde_http_app.FdeApp(data_dir=tmp_path, require_read_auth=False)
    srv_portal = fde_http_app.make_fde_server(app_portal, host="127.0.0.1", port=0, portal_only=True)
    threading.Thread(target=srv_portal.serve_forever, daemon=True).start()
    base_p = f"http://127.0.0.1:{srv_portal.server_address[1]}"

    try:
        # portal_only 一律 404
        st_p, _ = _http_call(base_p, "GET", f"/api/fde/engagements/{eid_a}/semantic-view", {})
        assert st_p == 404

        # 越界项目 403
        st_s, err_s = _http_call(
            base_c, "GET", f"/api/fde/engagements/{eid_b}/semantic-view", {"X-Console-Token": op_a["token"]}
        )
        assert st_s == 403 and err_s["error"]["code"] == "engagement_scope_forbidden"

        # 授权项目读写正常
        st_post, body_post = _http_call(
            base_c,
            "POST",
            f"/api/fde/engagements/{eid_a}/runtime-feedback",
            {"X-Console-Token": op_a["token"]},
            {
                "feedback_layer": "model_error",
                "outcome_status": "outcome_unknown",
                "summary": "超时未知",
                "request_auto_retry": True,
            },
        )
        assert st_post == 201
        assert body_post["feedback"]["auto_retry_allowed"] is False

        st_get, body_get = _http_call(
            base_c, "GET", f"/api/fde/engagements/{eid_a}/runtime-feedback", {"X-Console-Token": op_a["token"]}
        )
        assert st_get == 200 and body_get["runtime_feedback"]["total"] == 1

        # 严格布尔校验："request_auto_retry": "false" 必须 400 拒绝（DSH #13）
        st_bad_bool, _ = _http_call(
            base_c,
            "POST",
            f"/api/fde/engagements/{eid_a}/runtime-feedback",
            {"X-Console-Token": op_a["token"]},
            {
                "feedback_layer": "model_error",
                "outcome_status": "known_failure",
                "summary": "字符串假布尔",
                "request_auto_retry": "false",
            },
        )
        assert st_bad_bool == 400

        # reviewer 角色可执行 /review-zones/review 独立复核写动作（DSH #12）
        st_raw, body_raw = _http_call(
            base_c,
            "POST",
            f"/api/fde/engagements/{eid_a}/review-zones/raw",
            {"X-Console-Token": op_a["token"]},
            {"feedback_layer": "model_error", "raw_summary": "待 reviewer 复核"},
        )
        assert st_raw == 200
        st_ann, body_ann = _http_call(
            base_c,
            "POST",
            f"/api/fde/engagements/{eid_a}/review-zones/annotate",
            {"X-Console-Token": op_a["token"]},
            {
                "sample_id": body_raw["sample"]["sample_id"],
                "root_cause": "漏校验",
                "expected_behavior": "含标记",
                "target_path": ".bandi/out.md",
                "assertions": [{"type": "file_contains", "path": ".bandi/out.md", "contains": "OK"}],
            },
        )
        assert st_ann == 200
        st_rev, body_rev = _http_call(
            base_c,
            "POST",
            f"/api/fde/engagements/{eid_a}/review-zones/review",
            {"X-Console-Token": op_rev["token"]},
            {
                "annotation_id": body_ann["annotation"]["annotation_id"],
                "decision": "approved",
                "comment": "reviewer 独立复核通过",
            },
        )
        assert st_rev == 200 and body_rev["review"]["decision"] == "approved"
    finally:
        srv_console.shutdown()
        srv_console.server_close()
        srv_portal.shutdown()
        srv_portal.server_close()
