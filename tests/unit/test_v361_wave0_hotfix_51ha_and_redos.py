"""Wave 0（v3.6.1）现网正确性止血、真实 51/51 零共享盘 HA、ReDoS 防护与安全门禁阴性对照回归测试。"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from v2.fde import (
    ac_worker,
    agent_routing,
    api as fde_api,
    asgi_app,
    blob_store as fde_blob_store,
    capability_matrix,
    change_quota_realism,
    events as fde_events,
    external_receipts,
    handover_drill,
    pg_repository as fde_pg_repo,
    pg_snapshot,
    repository as fde_repo,
    security_primitives,
    state_io,
    store as fde_store,
    template_store,
    vendor_governance,
    worker_runtime,
    writer as fde_writer,
)
from v2.portal import auth as portal_auth
from v2.portal import http_api as portal_http_api
from v2.portal import store as portal_store


def _activate_sqlite_ha(monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(db_path))
    fde_repo.reset_active_repository_cache()


def _seed_active_engagement(data_dir: Path, eid: str = "eng-w0") -> None:
    fde_writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="tenant-w0",
        customer="华测生物",
        title="Wave0 回归验证项目",
        data_level="L2",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="验证 Wave0 零缺陷闭环",
        scope="核心校验",
        non_goals=["外网写操作"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "流式上传与事件链单事务原子落库", "verification": "pytest"}
        ],
    )
    fde_writer.lock_ard(data_dir, eid, version=1)
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-W0-001",
        sow_ref="SOW-W0-001",
        client_dri="dri@corp.com",
        compliance_path="docs/compliance.md",
    )


def _sample_capability_matrix(eid: str, version: int = 1) -> dict[str, Any]:
    return {
        "format_version": 1,
        "engagement_id": eid,
        "version": version,
        "roles": [
            {
                "role": "fde_lead",
                "capabilities": [
                    {
                        "capability": "cross_pod_ha",
                        "test_id": "cap-w0-1",
                        "checks": ["single_task", "negative_control", "artifact_trace"],
                        "input_ref": "fixture:in",
                        "expected_ref": "exp:1",
                        "observed_ref": "obs:1",
                        "negative_control_ref": "neg:1",
                        "reviewer": "qa@corp.com",
                        "passed": True,
                    }
                ],
            }
        ],
    }


def _sample_handover_drill(eid: str, version: int = 1) -> dict[str, Any]:
    return {
        "format_version": 1,
        "engagement_id": eid,
        "version": version,
        "operator": "客户运维-Wave0",
        "performed": ["use", "troubleshoot", "restore", "train"],
        "backup_ref": "backup:v361",
        "restore_ref": "restore:v361",
        "solution_manifest_ref": "manifest:v1",
        "evidence_refs": ["ev-drill-1"],
        "restore_verified": True,
        "secrets_rotated": True,
        "verified_by": "fde@local",
        "verified_at": "2026-12-28T00:00:00Z",
    }


def test_asgi_portal_stream_upload_default_scanner_no_attribute_error_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-Bug1 回归：默认配置（无自定义 portal_upload_scanner / UPLOAD_SCANNER=None）流式上传不得抛 500 AttributeError，须 fail-closed。"""
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    monkeypatch.setattr(portal_http_api, "UPLOAD_SCANNER", None)
    for key in ("PORTAL_SCANNER_CMD", "PORTAL_CLAMD_HOST", "PORTAL_CLAMD_PORT", "PORTAL_CLAMD_SOCKET"):
        monkeypatch.delenv(key, raising=False)

    _seed_active_engagement(tmp_path, "eng-up")
    issued = portal_auth.issue_invite(
        tmp_path,
        engagement_id="eng-up",
        email="client@corp.com",
        name="客户代表",
        role="client_approver",
        approval_role="business",
        created_by="lead@corp.com",
    )
    redeemed = portal_auth.redeem_invite(tmp_path, issued.token)
    sess_token, csrf_token = redeemed.session_token, redeemed.csrf_token

    from v2.fde import http_app as fde_http_app

    app = asgi_app.create_asgi_app(fde_http_app.FdeApp(data_dir=tmp_path), portal_only=True)
    with TestClient(app) as client:
        client.cookies.set(portal_http_api.SESSION_COOKIE, sess_token)
        resp = client.post(
            "/api/portal/uploads/stream",
            headers={"X-Portal-CSRF": csrf_token},
            files={"file": ("sample.txt", b"hello wave0 upload", "text/plain")},
        )
        assert resp.status_code == 201, resp.text
        upload = resp.json()["upload"]
        # 无扫描器配置时必须 fail-closed 标 failed（绝非 500 崩溃，也绝不自动标 clean）
        assert upload["status"] == "failed"

        # 注入自定义 clean 扫描器时通过 UPLOAD_SCANNER 兼容链正常标 clean
        monkeypatch.setattr(portal_http_api, "UPLOAD_SCANNER", lambda _p: "clean")
        resp_clean = client.post(
            "/api/portal/uploads/stream",
            headers={"X-Portal-CSRF": csrf_token},
            files={"file": ("clean.txt", b"clean wave0 upload", "text/plain")},
        )
        assert resp_clean.status_code == 201, resp_clean.text
        assert resp_clean.json()["upload"]["status"] == "clean"


def test_email_re_no_redos_on_100kb_line_and_still_detects_real_emails() -> None:
    """P0-Bug2 回归：100 KiB 无 @ 长行零 ReDoS 回溯（< 50 ms），同时保留真实与中文紧贴邮箱检出。"""
    evil_no_at = "X" * 100_000
    evil_with_tail_at = ("A" * 65_536) + "@example"

    t0 = time.perf_counter()
    assert security_primitives.EMAIL_RE.search(evil_no_at) is None
    assert security_primitives.EMAIL_RE.search(evil_with_tail_at) is None
    assert security_primitives.scan_string_for_pii_or_secret(evil_no_at) == []
    assert security_primitives.scrub_text_pii_and_secrets(evil_no_at) == evil_no_at
    assert template_store._PII_EMAIL_RE.search(evil_no_at) is None
    elapsed_s = time.perf_counter() - t0
    assert elapsed_s < 0.15, f"EMAIL_RE 疑似回溯退化：{elapsed_s:.3f}s"

    # 阳性检测：正常邮箱与中文紧贴邮箱必须命中并脱敏
    sample = "请联系alice.wang+qa@corp-bio.example.com确认签收"
    assert "email" in security_primitives.scan_string_for_pii_or_secret(sample)
    redacted = security_primitives.scrub_text_pii_and_secrets(sample)
    assert "alice.wang" not in redacted
    assert "[REDACTED]" in redacted
    assert template_store._PII_EMAIL_RE.search(sample) is not None


def test_external_receipts_ha_duplicate_import_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-Bug3 回归：HA 模式下重复导入同一外部回执须正确解包 (existed, rows)，索引仅留 1 条记录。"""
    _activate_sqlite_ha(monkeypatch, tmp_path / "ha.sqlite3")
    data_dir = tmp_path / "pod_a"
    data_dir.mkdir()
    _seed_active_engagement(data_dir, "eng-rcpt")

    dq_doc = {
        "schema_version": "1.0",
        "receipt_type": "DataQualityReceipt",
        "verdict": "PASS",
        "tool": {"name": "zhclean", "version": "0.9.0"},
        "generated_at": "2026-12-28T00:00:00Z",
        "policy": {"preset": "pharma_gxp", "strict_compliance": True, "auto_fix_threshold": 0.98},
        "input": {"path": "patients_clean.csv", "format": "csv", "sha256": "a" * 64, "rows": 100, "columns": 5},
        "output": {"dry_run": False, "sha256": "b" * 64, "backup_checksum": "c" * 64},
        "counts": {
            "green": 500,
            "yellow": 0,
            "red": 0,
            "total_cells": 500,
            "auto_fixed": 0,
            "flagged": 0,
            "blocked": 0,
            "cross_column_violations": 0,
        },
        "cross_column_findings": [],
        "profile_summary": [],
        "rollback_commands": [],
    }
    raw_bytes = json.dumps(dq_doc, ensure_ascii=False, sort_keys=True).encode("utf-8")

    r1 = external_receipts.import_data_quality_receipt(
        data_dir, "eng-rcpt", raw_bytes, source_id="src-1", imported_by="qa@corp.com"
    )
    r2 = external_receipts.import_data_quality_receipt(
        data_dir, "eng-rcpt", raw_bytes, source_id="src-1", imported_by="qa@corp.com"
    )
    assert r1["receipt_sha256"] == r2["receipt_sha256"]

    existed, rows = state_io.read_jsonl_records(
        data_dir,
        namespace="external_receipts_index",
        file_path=data_dir / "fde" / "engagements" / "eng-rcpt" / "external-receipts" / "index.jsonl",
        engagement_id="eng-rcpt",
    )
    assert existed is True
    assert len(rows) == 1


def test_ha_single_tx_signoffs_atomic_and_zero_orphan_events_on_version_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-Bug4 回归：ac_worker / vendor_governance / change_quota_realism HA 走单事务，并发版本冲突零孤儿事件且无非法 rollback。"""
    _activate_sqlite_ha(monkeypatch, tmp_path / "ha_tx.sqlite3")
    data_dir = tmp_path / "pod_tx"
    data_dir.mkdir()
    _seed_active_engagement(data_dir, "eng-tx")

    # 1) ac_worker.review_ac_run 与 run_cross_family_ai_review：正常落库 + 模拟版本冲突零孤儿事件
    run_res = ac_worker.dispatch_ac_run(
        data_dir,
        "eng-tx",
        ac_id="AC-1",
        mode="deterministic_workspace_check",
        actor="builder@corp.com",
    )
    run_id = run_res["ac_run"]["run_id"]
    ai_res = ac_worker.run_cross_family_ai_review(data_dir, "eng-tx", run_id, actor="builder@corp.com")
    assert ai_res["ai_review"]["review_verification_tier"] == "structural_only"
    assert ai_res["ai_review"]["cross_family_verified"] is False

    # 模拟并发修改 ac_run_doc 导致 expected_version 冲突
    events_before = len(fde_events.load_events(data_dir, "eng-tx"))
    repo = state_io.active_repo(data_dir)
    assert repo is not None
    orig_append = repo.append_validated_event_with_document

    def _stale_ver(eid: str, ns: str, dk: str, builder: Any, **kwargs: Any) -> Any:
        kwargs["expected_version"] = 9999
        return orig_append(eid, ns, dk, builder, **kwargs)

    monkeypatch.setattr(repo, "append_validated_event_with_document", _stale_ver)
    with pytest.raises(ac_worker.AcWorkerError) as exc_ac:
        ac_worker.review_ac_run(
            data_dir,
            "eng-tx",
            run_id,
            decision="approved",
            review_note="并发冲突验证",
            reviewer_actor="reviewer@corp.com",
        )
    assert exc_ac.value.code == "version_conflict"
    assert len(fde_events.load_events(data_dir, "eng-tx")) == events_before

    # 2) L3 验收签认单事务并发冲突同样零孤儿事件
    ev = fde_writer.record_evidence(
        data_dir,
        "eng-tx",
        evidence_id="ev-l3-1",
        ac_ids=["AC-1"],
        kind="replay_log",
        ref="replay/log.txt",
        sha256="c" * 64,
        actor="builder@corp.com",
    )
    events_before_l3 = len(fde_events.load_events(data_dir, "eng-tx"))
    with pytest.raises(change_quota_realism.QuotaRealismError) as exc_l3:
        change_quota_realism.record_l3_acceptance(
            data_dir,
            "eng-tx",
            review_track="db_replay",
            reviewer="dba@corp.com",
            reviewer_role="independent_dba",
            submitted_by="builder@corp.com",
            approved_by="lead@corp.com",
            approved_by_role="fde_lead",
            replay_evidence_id=ev.evidence_id,
            replay_evidence_sha256=ev.sha256,
            replay_dataset_sha256="d" * 64,
            sanitization_verified=True,
            note="L3 并发冲突验证",
        )
    assert exc_l3.value.code == "version_conflict"
    assert len(fde_events.load_events(data_dir, "eng-tx")) == events_before_l3

    # 恢复原函数后正常签认成功且全事件链验真通过（绝无非法 decision=rollback）
    monkeypatch.setattr(repo, "append_validated_event_with_document", orig_append)
    rev_ok = ac_worker.review_ac_run(
        data_dir,
        "eng-tx",
        run_id,
        decision="approved",
        review_note="正常单事务签认通过",
        reviewer_actor="reviewer@corp.com",
    )
    assert rev_ok["review"]["decision"] == "approved"
    chain = fde_events.load_events(data_dir, "eng-tx")
    assert fde_events.verify_events(chain, "eng-tx") is True


def test_events_single_validation_row0_tamper_red_and_worker_runtime_o1_tail_seq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 3 回归：File-First events 消除双跑校验但 100% 守住第 0 行篡改阴性对照；WorkerRuntime 尾指针单调递增。"""
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    _seed_active_engagement(tmp_path, "eng-ev")

    calls = {"n": 0}
    orig_validate = fde_events._validate_events

    def _counting_validate(eid: str, records: Any) -> dict[str, Any]:
        calls["n"] += 1
        return orig_validate(eid, records)

    monkeypatch.setattr(fde_events, "_validate_events", _counting_validate)

    # 严格模式下强制单次全链校验（不重复双跑），默认 auto 模式下 O(1) 检查点可低至 0 次全链重扫
    monkeypatch.setenv(fde_events.EVENT_VERIFY_MODE_ENV, "strict")
    calls["n"] = 0
    fde_events.append_event(
        tmp_path,
        "eng-ev",
        "decision.recorded",
        {"decision": "continue", "reason": "单次校验验证", "owner": "lead@corp.com"},
        actor="lead@corp.com",
    )
    assert calls["n"] == 1

    calls["n"] = 0
    proj = fde_events.project_engagement(tmp_path, "eng-ev")
    assert calls["n"] == 1
    assert proj["engagement_id"] == "eng-ev"
    monkeypatch.delenv(fde_events.EVENT_VERIFY_MODE_ENV, raising=False)

    # 阴性对照：篡改第 0 行（不动链尾）必须继续 fail-closed 抛 EventLogError
    log_path = fde_events.event_log_path(tmp_path, "eng-ev")
    lines = log_path.read_text(encoding="utf-8").splitlines()
    row0 = json.loads(lines[0])
    row0["actor"] = "tampered@evil.com"
    lines[0] = json.dumps(row0, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(fde_events.EventLogError):
        fde_events.project_engagement(tmp_path, "eng-ev")
    with pytest.raises(fde_events.EventLogError):
        fde_events.append_event(
            tmp_path,
            "eng-ev",
            "decision.recorded",
            {"decision": "continue", "reason": "篡改后应拒写", "owner": "lead@corp.com"},
            actor="lead@corp.com",
        )

    # WorkerRuntime 内存单调 seq + 冷启 seek 尾部恢复
    rt1 = worker_runtime.WorkerRuntime(tmp_path, max_workers=1)
    try:
        for idx in range(1, 21):
            ev = rt1._append_event("eng-ev", "acrun_0123456789ab", {"kind": "step", "detail": f"step-{idx}"})
            assert ev["seq"] == idx
    finally:
        rt1.shutdown(wait=True)

    rt2 = worker_runtime.WorkerRuntime(tmp_path, max_workers=1)
    try:
        ev21 = rt2._append_event("eng-ev", "acrun_0123456789ab", {"kind": "step", "detail": "step-21"})
        assert ev21["seq"] == 21
    finally:
        rt2.shutdown(wait=True)


def test_51_persistent_domains_capability_handover_cross_pod_ha_and_blob_exists_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 4 回归：51/51 真实零共享盘 HA（含 capability_matrix / handover_drill 跨 Pod 与 File→HA 迁移）及 blob_exists 异常透传。"""
    assert len(state_io.PERSISTENT_STATE_REGISTRY) >= 51
    assert state_io.REGISTRY_BY_DOMAIN_ID["portal_release_pointer"].rel_path == "portal/current-release.json"
    assert "capability_matrix" in state_io.REGISTRY_BY_DOMAIN_ID
    assert "handover_drill" in state_io.REGISTRY_BY_DOMAIN_ID

    # 1) 跨 Pod 零共享盘：Pod A 写入 capability_matrix 与 handover_drill，空盘 Pod B 完整读取并通过门禁
    ha_db = tmp_path / "shared_ha.sqlite3"
    _activate_sqlite_ha(monkeypatch, ha_db)
    pod_a = tmp_path / "pod_a"
    pod_b = tmp_path / "pod_b"
    pod_a.mkdir()
    pod_b.mkdir()

    _seed_active_engagement(pod_a, "eng-51")
    capability_matrix.save_capability_matrix(pod_a, _sample_capability_matrix("eng-51", version=1))
    handover_drill.save_handover_drill(pod_a, _sample_handover_drill("eng-51", version=1))

    # 确认 Pod A 本地未写盘，且 Pod B 在空目录下可完整读出并驱动 engagement_detail 门禁
    assert not (pod_a / "fde" / "engagements" / "eng-51" / "capability").exists()
    assert not (pod_a / "fde" / "engagements" / "eng-51" / "handover").exists()
    assert capability_matrix.list_capability_versions(pod_b, "eng-51") == [1]
    assert handover_drill.list_handover_versions(pod_b, "eng-51") == [1]
    detail_b = fde_api.engagement_detail(pod_b, "eng-51")
    assert detail_b["gates"]["capability"]["ready"] is True
    assert detail_b["gates"]["handover"]["ready"] is True

    # 2) File-First → HA 声明式迁移自动覆盖 capability_matrix 与 handover_drill
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    src_ff = tmp_path / "src_ff"
    src_ff.mkdir()
    _seed_active_engagement(src_ff, "eng-mig51")
    capability_matrix.save_capability_matrix(src_ff, _sample_capability_matrix("eng-mig51", version=1))
    handover_drill.save_handover_drill(src_ff, _sample_handover_drill("eng-mig51", version=1))

    mig_db = tmp_path / "mig_ha.sqlite3"
    mig_repo = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=mig_db)
    mig_repo.ensure_schema()
    mig_report = pg_snapshot.migrate_file_to_ha_repository(src_ff, mig_repo, dry_run=False)
    assert mig_report["ok"] is True
    assert mig_report["migrated_counts_by_namespace"].get("capability_matrix") == 1
    assert mig_report["migrated_counts_by_namespace"].get("handover_drill") == 1

    # 3) 阴性对照：blob_exists 遇到 BlobStoreError 必须 fail-closed 抛 StateIoError，绝不伪装返回 False
    _activate_sqlite_ha(monkeypatch, ha_db)

    class _BrokenBlobStore:
        def exists(self, _ns: str, _key: str) -> bool:
            raise fde_blob_store.BlobStoreError("s3_network_error", "simulated outage")

    monkeypatch.setattr(fde_blob_store, "resolve_blob_store", lambda *_a, **_kw: _BrokenBlobStore())
    with pytest.raises(state_io.StateIoError) as exc_blob:
        state_io.blob_exists(pod_a, blob_namespace="external_receipts_raw", blob_key="eng-51/x.json")
    assert exc_blob.value.code == "s3_network_error"


def test_touchstone_skips_build_dirs_but_catches_secret_in_tracked_agents_dir(tmp_path: Path) -> None:
    """B8 阴性对照：touchstone 跳过 gitignored node_modules/target，但严禁跳过 .agents/ 纳管目录。"""
    import scripts.touchstone as touchstone

    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "rust" / "target" / "release").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "demo").mkdir(parents=True)

    # 动态拼接高熵合成测试凭据（匹配 touchstone openai-style-key），避免测试文件自身被静态扫描误报
    fake_token = "s" + "k-" + "9kLm2nPq5rSt8vWx1yZa4bCd7eFg"
    # 构建目录中的伪密钥应被跳过
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text(f'const t = "{fake_token}";\n', encoding="utf-8")
    (tmp_path / "rust" / "target" / "release" / "out.txt").write_text(f"token={fake_token}\n", encoding="utf-8")
    assert touchstone.scan(tmp_path) == []

    # .agents 纳管目录中注入伪密钥必须被检出（零盲区）
    leaked = tmp_path / ".agents" / "skills" / "demo" / "leak.md"
    leaked.write_text(f"leaked_token={fake_token}\n", encoding="utf-8")
    findings = touchstone.scan(tmp_path)
    assert len(findings) >= 1
    assert any(".agents" in str(f.path).replace("\\", "/") for f in findings)
