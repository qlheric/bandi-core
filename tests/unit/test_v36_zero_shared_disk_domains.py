"""v3.6.0 Phase 2 单元测试：全量 18 个原本地盘域在严格零共享盘双 Pod（Pod A / Pod B）下的跨副本读写与验真。"""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import pytest

from v2.fde import (
    ac_worker,
    agent_routing,
    blob_store,
    change_quota_realism,
    context_ledger,
    data_lifecycle,
    data_opportunity,
    discovery,
    eval_evidence,
    external_receipts,
    index_review,
    operate_patrol,
    pg_repository as fde_pg_repo,
    plugin_mount,
    poc_shadow,
    repository as fde_repo,
    solution_manifest,
    template_lifecycle,
    template_store,
    value_operate,
    vendor_governance,
    writer as fde_writer,
)


class _InMemS3Server:
    """纯标准库本地内存 S3 兼容服务，用于验证双 Pod 零共享盘 S3CompatBlobStore 真读写与篡改检测。"""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.lock = threading.Lock()
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_PUT(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else b""
                with server_ref.lock:
                    server_ref.objects[self.path] = body
                self.send_response(200)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                with server_ref.lock:
                    blob = server_ref.objects.get(self.path)
                if blob is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)

            def do_HEAD(self) -> None:  # noqa: N802
                with server_ref.lock:
                    exists = self.path in server_ref.objects
                self.send_response(200 if exists else 404)
                self.end_headers()

            def do_DELETE(self) -> None:  # noqa: N802
                with server_ref.lock:
                    server_ref.objects.pop(self.path, None)
                self.send_response(204)
                self.end_headers()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def _build_valid_dq_receipt() -> bytes:
    doc = {
        "schema_version": "1.0",
        "receipt_type": "DataQualityReceipt",
        "verdict": "PASS",
        "tool": {"name": "zhclean", "version": "0.9.0"},
        "generated_at": "2026-12-28T00:00:00Z",
        "policy": {"preset": "pharma_gxp", "strict_compliance": True, "auto_fix_threshold": 0.98},
        "input": {"path": "batch.csv", "format": "csv", "sha256": "a" * 64, "rows": 100, "columns": 5},
        "output": {"dry_run": False, "sha256": "b" * 64, "backup_checksum": "c" * 64},
        "counts": {
            "green": 500,
            "yellow": 0,
            "red": 0,
            "total_cells": 500,
            "auto_fixed": 10,
            "flagged": 0,
            "blocked": 0,
            "cross_column_violations": 0,
        },
        "cross_column_findings": [],
        "profile_summary": [],
        "rollback_commands": [],
    }
    return json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")


def test_all_18_domains_roam_across_zero_shared_disk_pods_with_s3_blob_offload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pod A 在空目录写入全部 18 域 -> Pod B 在完全独立的空目录读取/核验/续写，零本地共享文件。"""
    s3 = _InMemS3Server()
    s3.start()
    ha_db = tmp_path / "cluster_ha.sqlite3"
    pod_a = tmp_path / "pod_a"
    pod_b = tmp_path / "pod_b"
    pod_a.mkdir()
    pod_b.mkdir()

    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(ha_db))
    monkeypatch.setenv(blob_store.BLOB_BACKEND_ENV, "s3")
    monkeypatch.setenv(blob_store.S3_ENDPOINT_ENV, f"http://127.0.0.1:{s3.port}")
    monkeypatch.setenv(blob_store.S3_BUCKET_ENV, "bandi-zsd")
    monkeypatch.setenv(blob_store.S3_PREFIX_ENV, "zsdtest")
    monkeypatch.setenv(blob_store.S3_ACCESS_KEY_ENV, "test-ak")
    monkeypatch.setenv(blob_store.S3_SECRET_KEY_ENV, "test-sk")
    fde_repo.reset_active_repository_cache()

    eid = "eng-zsd-18"
    try:
        # 基础设施：Pod A 建项目 + 锁 ARD + 登记 1 条证据
        fde_writer.create_engagement(
            pod_a,
            tenant_id="t-zsd",
            engagement_id=eid,
            customer="零共享盘测试药企",
            title="全量 18 域跨 Pod 漫游验证",
            data_level="L1",
        )
        fde_writer.activate_engagement(
            pod_a,
            eid,
            nda_ref="NDA-2026-001",
            sow_ref="SOW-2026-001",
            client_dri="dri@client.example",
            compliance_path="alcoa_plus",
            actor="lead@zsd.example",
        )
        fde_writer.create_ard(
            pod_a,
            eid,
            problem="消除全部剩余本地盘依赖",
            scope="全量 18 域多副本 Active-Active 漫游",
            non_goals=["不修改 vendor/** 契约"],
            acceptance=[{"ac_id": "AC-1", "statement": "全量域跨 Pod 可读可写", "verification": "自动化混沌断言"}],
        )
        fde_writer.lock_ard(pod_a, eid, 1)
        ev_sha = hashlib.sha256(b"replay-proof").hexdigest()
        fde_writer.record_evidence(
            pod_a,
            eid,
            evidence_id="ev-replay-01",
            ac_ids=["AC-1"],
            kind="report",
            ref="reports/replay.md",
            sha256=ev_sha,
            visibility="internal",
            actor="builder@zsd.example",
        )

        # 1) solution_manifest
        solution_manifest.save_solution_manifest(
            pod_a,
            eid,
            version="1.2.0",
            core_version="3.6.0",
            customization_tier="L1",
            rollback_ref="git:tag/v3.5.0",
            updated_by="lead@zsd.example",
        )
        assert solution_manifest.load_solution_manifest(pod_b, eid)["version"] == "1.2.0"

        # 2) context_ledger
        context_ledger.add_business_fact(
            pod_a,
            eid,
            category="terminology",
            statement="零共享盘部署强制开启 S3 BlobStore",
            source_refs=["docs/ha.md"],
            linked_ac_ids=["AC-1"],
            actor="lead@zsd.example",
        )
        led_b = context_ledger.load_context_ledger(pod_b, eid)
        assert led_b is not None and len(led_b["business_facts"]) == 1

        # 3) vendor_governance (operating-profile + submissions)
        vendor_governance.save_operating_profile(
            pod_a,
            eid,
            operating_mode="hybrid",
            compliance_profile="alcoa_plus",
            vendor_gate_required=False,
            actor="lead@zsd.example",
        )
        assert vendor_governance.load_operating_profile(pod_b, eid)["operating_mode"] == "hybrid"

        # 4) plugin_mount (global trusted-plugins + active-mount + immutable snapshot SHA-256)
        plugin_manifest = {
            "plugin_id": "disc.zsd-core",
            "version": "1.0.0",
            "plugin_kind": "discipline",
            "content_sha256": "1" * 64,
            "package_sha256": "2" * 64,
            "allowed_data_levels": ["L1", "L2"],
            "requires_local_only": False,
            "allowed_local_tools": ["list_files", "search_text"],
            "declared_tools": [{"tool_id": "lint_check", "tool_version": "1.0.0", "readonly": True}],
            "negative_controls": [
                {"control_id": "nc-1", "fixture_sha256": "3" * 64, "expected_failure_code": "corrupt"}
            ],
        }
        plugin_mount.register_trusted_plugin(
            pod_a,
            plugin_manifest,
            actor="lead@zsd.example",
            reviewed_by="qa@zsd.example",
        )
        assert plugin_mount.get_trusted_plugin(pod_b, "disc.zsd-core", "1.0.0") is not None
        mounted = plugin_mount.mount_plugins(
            pod_a,
            eid,
            {"plugins": [{**plugin_manifest, "forbidden_actions": [], "redlines": [], "rubrics": []}]},
            actor="lead@zsd.example",
        )
        loaded_m = plugin_mount.load_active_mount(pod_b, eid)
        assert loaded_m is not None and loaded_m["active_bundle_sha256"] == mounted["active_bundle_sha256"]

        # 5) change_quota_realism (change-quota + l3-acceptance)
        change_quota_realism.record_quota_renegotiation(
            pod_a,
            eid,
            baseline_points=20,
            approved_by="lead@zsd.example",
            note="对齐新基线",
        )
        assert change_quota_realism.evaluate_change_quota(pod_b, eid)["baseline_points"] == 20
        change_quota_realism.record_l3_acceptance(
            pod_a,
            eid,
            review_track="db_replay",
            replay_evidence_id="ev-replay-01",
            replay_evidence_sha256=ev_sha,
            replay_dataset_sha256="4" * 64,
            submitted_by="builder@zsd.example",
            reviewer="dba@independent.example",
            reviewer_role="independent_dba",
            approved_by="lead@zsd.example",
            note="独立 DBA 已核验脱敏历史回放",
            sanitization_verified=True,
        )
        l3_ok, dba_ok, _note, _meta = change_quota_realism.verify_l3_acceptance_file(pod_b, eid)
        assert l3_ok is True and dba_ok is True

        # 6) poc_shadow (poc-contract + shadow-runs stream)
        poc_shadow.save_poc_contract(
            pod_a,
            eid,
            goal="2 周验证核心场景",
            falsification_criteria=["P95 延迟超过 5s"],
            client_dri="dri@client.example",
            fde_lead="lead@zsd.example",
            start_date="2026-12-01",
        )
        assert poc_shadow.load_poc_contract(pod_b, eid)["goal"] == "2 周验证核心场景"
        poc_shadow.record_shadow_run(
            pod_a,
            eid,
            run_id="sr-zsd-1",
            stage="shadow",
            sample_count=50,
            divergence_count=0,
            critical_errors=0,
            rollback_tested=True,
            stop_triggered=False,
            verdict="pass",
            evidence_ref="shadow/sr-1.json",
        )
        assert poc_shadow.summarize_shadow_readiness(pod_b, eid)["shadow_gate_ready"] is True

        # 7) data_opportunity
        data_opportunity.save_data_opportunity_map(
            pod_a,
            eid,
            sources=[
                {
                    "source_id": "src-lims",
                    "name": "LIMS 只读备库",
                    "system_type": "database",
                    "data_level": "L2",
                    "access_mode": "readonly_replica",
                    "quality_score": 4,
                    "opportunity_score": 5,
                    "pain_point": "批记录手工核对慢",
                    "proposed_use_case": "自动偏差初筛",
                }
            ],
        )
        assert data_opportunity.load_data_opportunity_map(pod_b, eid)["ready_for_ard"] is True

        # 8) value_operate (scorecard + post-launch-reviews)
        dims = {
            k: {"score": 90, "evidence_level": "E3", "gate_type": "scorecard", "note": "实测通过"}
            for k in value_operate.SCORECARD_DIMENSIONS
        }
        value_operate.save_scorecard(
            pod_a,
            eid,
            dimensions=dims,
            goodhart_guardrails=["禁止只看吞吐忽略偏差率"],
            adoption_plan={"stage": "supervised", "embedded_workflow": "QA复核", "target_rate": 0.8},
            operate_config={
                "monitoring_enabled": True,
                "regression_suite_ref": "eval/suite.json",
                "drift_check_enabled": True,
                "sla_target": "99.9%",
                "rollback_runbook_ref": "docs/rollback.md",
            },
        )
        value_operate.record_post_launch_review(
            pod_a,
            eid,
            review_id="rev-30d",
            window="30d",
            actual_adoption_rate=0.82,
            value_summary="首月节约工时 40%",
            regression_passed=True,
            drift_detected=False,
            decision="continue",
        )
        vo_b = value_operate.summarize_value_operate(pod_b, eid)
        assert vo_b is not None and vo_b["operate_readiness"] is True and vo_b["post_launch_count"] == 1

        # 9) eval_evidence + 10) operate_patrol
        ws_sample = tmp_path / "ws_eval"
        ws_sample.mkdir()
        (ws_sample / "ok.txt").write_text("READY_OK\n", encoding="utf-8")
        eval_res = eval_evidence.execute_eval_run(
            pod_a,
            eid,
            run_id="eval-zsd-1",
            suite_name="smoke",
            workspace=ws_sample,
            cases=[
                {
                    "case_id": "c1",
                    "task_id": "t1",
                    "assertions": [{"type": "file_exists", "path": "ok.txt"}],
                }
            ],
        )
        assert eval_evidence.verify_eval_run_artifact(pod_b, eid, "eval-zsd-1")["artifact_sha256"] == eval_res["eval_run"]["artifact_sha256"]
        operate_patrol.save_patrol_config(
            pod_a,
            eid,
            suite_name="patrol-smoke",
            cases=[{"case_id": "p1", "task_id": "t1", "assertions": [{"type": "file_exists", "path": "ok.txt"}]}],
        )
        assert operate_patrol.load_patrol_config(pod_b, eid)[0] == "valid"

        # 11) agent_routing (global)
        agent_routing.register_agent_card(
            pod_a,
            agent_id="zsd-local-worker",
            display_name="零共享盘测试员工",
            model_family="local_zsd",
            deployment="local",
            max_data_level="L3",
            capabilities=["discovery_ard"],
            readonly_only=True,
            executor_ref="worker:local-zsd",
        )
        assert any(a["agent_id"] == "zsd-local-worker" for a in agent_routing.list_agent_cards(pod_b)["agents"])

        # 12) template_store + 13) template_lifecycle (global)
        tpl = {
            "format_version": 1,
            "template_id": "tpl.zsd.check",
            "name": "零共享盘检查模板",
            "level": "pattern",
            "owner": "fde-platform",
            "version": "1.0.0",
            "measured_at": "2026-12-28",
            "limitations": ["仅适用于只读核验"],
            "evaluation_ref": "eval:zsd-1",
            "upgrade_policy": "语义化版本升级",
            "deprecation_policy": "弃用前提前一版公告",
            "reuse_evidence": [
                {"engagement_id": "e1", "customer_ref": "cust-alpha", "success": True, "evidence_ref": "ev-1", "verified_by": "qa1"},
                {"engagement_id": "e2", "customer_ref": "cust-beta", "success": True, "evidence_ref": "ev-2", "verified_by": "qa2"},
            ],
            "product_feedback": {"knowledge_refs": ["kb-1"], "component_refs": [], "lesson_refs": []},
        }
        template_store.save_template(pod_a, tpl)
        assert template_store.get_template(pod_b, "tpl.zsd.check", "1.0.0")["name"] == "零共享盘检查模板"
        att = template_lifecycle.record_promotion_review(
            pod_a,
            template_id="tpl.zsd.check",
            base_version="1.0.0",
            target_level="accelerator",
            reviewer="reviewer@zsd.example",
        )
        assert att["attestation_sha256"]
        prom = template_lifecycle.promote_template_level(
            pod_b,
            template_id="tpl.zsd.check",
            base_version="1.0.0",
            new_version="1.1.0",
            target_level="accelerator",
            actor="lead@zsd.example",
            reviewed_by="reviewer@zsd.example",
            require_verified_review=True,
        )
        assert prom["template"]["level"] == "accelerator"

        # 14) external_receipts (PG summary + S3 BlobStore raw payload + SHA-256 tamper rejection!)
        dq_bytes = _build_valid_dq_receipt()
        dq_res = external_receipts.import_data_quality_receipt(
            pod_a,
            eid,
            dq_bytes,
            imported_by="lead@zsd.example",
            source_id="src-lims",
        )
        assert external_receipts.verify_external_receipt_integrity(pod_b, eid, dq_res["receipt_sha256"], source_id="src-lims")["verdict"] == "PASS"
        # 确认 raw 字节真的落在 S3 对象存储而非 Pod 本地盘！
        assert any(dq_res["receipt_sha256"] in k for k in s3.objects)
        assert not (pod_a / "fde" / "engagements" / eid / "external-receipts" / "raw").exists()
        # 篡改 S3 里的原始回执字节 -> Pod B 必须 fail-closed 报错 corrupt!
        s3_key = next(k for k in s3.objects if dq_res["receipt_sha256"] in k)
        orig_raw = s3.objects[s3_key]
        s3.objects[s3_key] = orig_raw + b" "
        with pytest.raises(external_receipts.ExternalReceiptError) as exc_corrupt:
            external_receipts.verify_external_receipt_integrity(pod_b, eid, dq_res["receipt_sha256"], source_id="src-lims")
        assert exc_corrupt.value.code == "corrupt"
        s3.objects[s3_key] = orig_raw

        # 15) ac_worker (PG run doc + S3 BlobStore artifact + Pod B cross-family AI review + human review + promote!)
        disp = ac_worker.dispatch_ac_run(
            pod_a,
            eid,
            ac_id="AC-1",
            mode="deterministic_workspace_check",
            workspace=ws_sample,
            actor="builder@zsd.example",
        )
        rid = disp["ac_run"]["run_id"]
        assert ac_worker.summarize_ac_runs(pod_b, eid)["total_count"] == 1
        ai_rev = ac_worker.run_cross_family_ai_review(pod_b, eid, rid, actor="qa@zsd.example")
        assert ai_rev["ai_review"]["review_verification_tier"] == "structural_only"
        assert ai_rev["ai_review"]["cross_family_verified"] is False
        hum_rev = ac_worker.review_ac_run(
            pod_b,
            eid,
            rid,
            decision="approved",
            review_note="跨 Pod 复核通过",
            reviewer_actor="qa@zsd.example",
        )
        assert hum_rev["review"]["review_mode"] == "human_independent_signoff"
        promoted = ac_worker.promote_ac_run_to_evidence(pod_a, eid, rid, actor="lead@zsd.example")
        assert promoted["ac_run"]["promoted_evidence_id"].startswith("ev-")

        # 16) discovery + 17) index_review
        brief = {
            "format_version": 1,
            "engagement_id": eid,
            "version": 1,
            "problem": {
                "statement": "零共享盘架构验证",
                "target_user": "FDE",
                "task": "多副本零共享盘演练",
                "frequency": "每日",
                "consequence": "状态漂移",
            },
            "maps": {
                "stakeholders": [
                    {"role": "business_owner", "name": "业务甲", "responsibility": "结果负责"},
                    {"role": "real_user", "name": "使用乙", "responsibility": "日常使用"},
                    {"role": "data_owner", "name": "数据丙", "responsibility": "数据解释"},
                    {"role": "decision_maker", "name": "裁决丁", "responsibility": "最终裁决"},
                ],
                "process": {"steps": ["采集", "复核"], "exceptions": [], "pain_points": ["慢"]},
                "systems_data": {
                    "systems": [{"name": "LIMS", "interface": "只读视图", "owner": "平台组"}],
                    "data_sources": [
                        {
                            "name": "批记录",
                            "authoritative": True,
                            "fields": ["batch_id"],
                            "quality": "高",
                            "access_owner": "平台组",
                            "update_mode": "每日同步",
                        }
                    ],
                },
                "risk_permissions": {
                    "data_level": "L1",
                    "allowed_scope": "脱敏样本",
                    "prohibited": ["写库"],
                    "human_review": "独立复核",
                    "rollback": "关闭同步",
                },
                "value_decision": {
                    "metrics": [
                        {
                            "name": "耗时",
                            "baseline": "60m",
                            "target": "10m",
                            "source": "日志",
                            "window": "每周",
                            "decision_owner": "裁决丁",
                        }
                    ],
                    "decision_owner": "裁决丁",
                    "continue_criteria": ["达标"],
                    "stop_conditions": ["高危风险"],
                    "pause_conditions": [],
                },
            },
            "psf": {
                "specific": {"who": "FDE", "task": "多副本零共享盘演练", "frequency": "每日", "consequence": "状态漂移"},
                "valuable": {"time": "节省 50m", "quality": "", "revenue": "", "risk": "", "adoption": ""},
                "feasible": {"data": True, "technology": True, "system": True, "security": True, "people": True, "time": True},
                "ai_fit": "suitable",
                "ai_fit_reason": "结构清晰",
            },
        }
        discovery.save_brief(pod_a, brief)
        assert discovery.list_brief_versions(pod_b, eid) == [1]
        assert discovery.load_brief(pod_b, eid, 1)["problem"]["statement"] == "零共享盘架构验证"

        rev_report = index_review.build_review(
            {
                "format_version": 1,
                "source": "synthetic",
                "engine": "postgresql",
                "tables": {
                    "orders": {
                        "row_estimate": 500_000,
                        "columns": ["id", "customer_id", "status", "created_at"],
                        "indexes": [{"name": "orders_pkey", "columns": ["id"], "unique": True}],
                    }
                },
                "queries": [
                    {
                        "query_id": "q-1",
                        "sql": "-- synthetic -- SELECT id FROM orders WHERE customer_id = 1 AND status = 'paid'",
                        "statement_type": "select",
                        "plan": [{"node_type": "Seq Scan", "table": "orders", "rows": 500_000, "filter": "status = 'paid'"}],
                    }
                ],
            }
        )
        saved_ir = index_review.save_review(pod_a, eid, rev_report, ac_ids=["AC-1"])
        assert saved_ir["saved"] is True

        # 红队回归（DSH #10）：HA 重复导入相同外部回执不膨胀 external_receipts_index
        from v2.fde import state_io

        idx_before = state_io.read_jsonl_records(
            pod_b,
            namespace="external_receipts_index",
            file_path=pod_b / "fde" / "engagements" / eid / "external-receipts" / "index.jsonl",
            engagement_id=eid,
        )
        external_receipts.import_data_quality_receipt(
            pod_b,
            eid,
            dq_bytes,
            imported_by="lead@zsd.example",
            source_id="src-lims",
        )
        idx_after = state_io.read_jsonl_records(
            pod_b,
            namespace="external_receipts_index",
            file_path=pod_b / "fde" / "engagements" / eid / "external-receipts" / "index.jsonl",
            engagement_id=eid,
        )
        assert len(idx_after) == len(idx_before)

        # 红队回归（DSH #6）：template_store.import_template_pack 在 HA 模式跨 Pod 写入并可见
        # 用独立源目录生成合法模板资产包，再在 HA 模式经 Pod A 导入、Pod B 实时读到
        pack_src = tmp_path / "pack_src_file"
        pack_src.mkdir()
        monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
        fde_repo.reset_active_repository_cache()
        tpl_imp = {**tpl, "template_id": "tpl.zsd.imported", "version": "2.0.0", "name": "HA 跨Pod导入模板", "reuse_evidence": []}
        template_store.save_template(pack_src, tpl_imp)
        pack_zip = tmp_path / "tpl_pack_ha.zip"
        template_store.export_template_pack(pack_src, pack_zip, template_id="tpl.zsd.imported")
        monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
        fde_repo.reset_active_repository_cache()
        imp_res = template_store.import_template_pack(pod_a, pack_zip, imported_by="lead@zsd.example")
        assert imp_res["imported_count"] == 1
        assert template_store.get_template(pod_b, "tpl.zsd.imported", "2.0.0")["name"] == "HA 跨Pod导入模板"

        # 红队回归（Claude #3 / DSH #2）：HA v2 备份打包 S3 重型载荷 + 恢复到全新空库与全新 S3 前缀后验真通过！
        from v2.fde import airgap_ops, pg_snapshot

        bk_zip = tmp_path / "ha_with_s3_blobs.zip"
        airgap_ops.create_data_backup(pod_a, bk_zip)
        dr_db = tmp_path / "dr_restore_blobs.db"
        dr_repo = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=dr_db)
        monkeypatch.setenv("BANDI_S3_PREFIX", "zsd-dr-fresh-prefix")
        try:
            dr_res = pg_snapshot.restore_backup_to_target(bk_zip, target_repo=dr_repo, target_data_dir=None)
            assert dr_res["ok"] is True and dr_res["blobs_restored_to_s3"] >= 2, dr_res
            assert any("zsd-dr-fresh-prefix/external_receipts_raw/" in k for k in s3.objects)
            assert any("zsd-dr-fresh-prefix/ac_run_artifacts/" in k for k in s3.objects)
        finally:
            dr_repo.close()
            monkeypatch.setenv("BANDI_S3_PREFIX", "zsdtest")

        # 18) data_lifecycle (legal-hold + purge across Pod A & Pod B + global deletion-ledger + S3 Blob 彻底清理！)
        assert any(f"zsdtest/external_receipts_raw/{eid}/" in k for k in s3.objects)
        assert any(f"zsdtest/ac_run_artifacts/{eid}/" in k for k in s3.objects)
        data_lifecycle.set_legal_hold(pod_a, eid, enabled=True, reason="审计保全", actor="legal@zsd.example")
        assert data_lifecycle.get_legal_hold(pod_b, eid)["enabled"] is True
        with pytest.raises(data_lifecycle.LifecycleError) as exc_hold:
            data_lifecycle.purge_engagement(pod_b, eid, confirm_engagement_id=eid, reason="测试清理", actor="admin@zsd.example")
        assert exc_hold.value.code == "legal_hold_active"
        data_lifecycle.set_legal_hold(pod_b, eid, enabled=False, reason="解除保全", actor="legal@zsd.example")
        purged = data_lifecycle.purge_engagement(pod_a, eid, confirm_engagement_id=eid, reason="归档清理", actor="admin@zsd.example")
        assert purged["engagement_id"] == eid
        assert purged["purged_blobs_count"] >= 2
        assert purged["blob_cleanup_warnings"] == []
        # 红队回归（Claude #2 / DSH #2）：确认 S3 中该 engagement 的全部重型载荷已 0 残留！
        assert not any(f"zsdtest/external_receipts_raw/{eid}/" in k for k in s3.objects)
        assert not any(f"zsdtest/ac_run_artifacts/{eid}/" in k for k in s3.objects)
        ledger_b = data_lifecycle.list_deletion_ledger(pod_b)
        assert len(ledger_b) == 1 and ledger_b[0]["engagement_id"] == eid
    finally:
        fde_repo.reset_active_repository_cache()
        s3.stop()
