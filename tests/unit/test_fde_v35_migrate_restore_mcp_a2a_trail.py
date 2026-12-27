"""v3.5.0 核心回归测试：File→PG 无损迁移、三道硬锁真恢复、MCP 提案四眼审批、Part 11 周期留痕复核与极薄 A2A。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time
import zipfile

from fastapi.testclient import TestClient
import pytest

from v2.fde import airgap_ops
from v2.fde import asgi_app
from v2.fde import edge_bridge
from v2.fde import events as fde_events
from v2.fde import governance_tier
from v2.fde import handover_bundle
from v2.fde import http_app
from v2.fde import ledger_review
from v2.fde import mcp_streamable_http as fde_mcp_http
from v2.fde import pg_repository as fde_pg_repo
from v2.fde import pg_snapshot
from v2.fde import repository as fde_repo
from v2.fde import sso_oidc
from v2.fde import team_auth
from v2.fde import writer as fde_writer
from v2.portal import snapshots as portal_snapshots


def _seed_full_file_first_engagement(data_dir: Path, eid: str) -> str:
    """在 File-First 模式下构造覆盖 11+ 热状态域的完整项目，返回已发布快照 SHA。"""
    fde_writer.create_engagement(
        data_dir,
        tenant_id="tenant-v35",
        engagement_id=eid,
        customer="合成生物制药 v3.5",
        title="File 到 HA 无损迁移与真恢复验证",
        data_level="L2",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="建立从 File-First 平滑升配至 PG Active-Active 并支持毁库真恢复的能力",
        scope="核心质检与灾备恢复",
        non_goals=["不接公网"],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "无损迁移与毁库真恢复全通",
                "verification": "migrate_and_restore_drill",
                "owner": "qa-lead",
                "csa_risk_tier": "direct_gxp_high",
            }
        ],
    )
    fde_writer.lock_ard(data_dir, eid, 1)
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-v35-01",
        ac_ids=["AC-1"],
        kind="eval_report",
        ref="reports/v35-eval.json",
        sha256="a" * 64,
    )
    fde_writer.upsert_packet(
        data_dir,
        eid,
        evidence_ids=["ev-v35-01"],
        status="ready",
    )
    from v2.portal import admin as portal_admin

    portal_admin.set_evidence_visibility(
        data_dir,
        engagement_id=eid,
        evidence_id="ev-v35-01",
        visibility="client",
        actor_email="fde@pharma.example",
    )
    # 写入 Portal 上传元数据 + 本地上传字节 + 历史 MCP 只读调用流水 + 冷资产，验证 100% 迁恢无丢失
    up_meta_dir = data_dir / "fde" / "engagements" / eid / "portal" / "uploads"
    up_meta_dir.mkdir(parents=True, exist_ok=True)
    (up_meta_dir / "up_v35_01.json").write_text(
        json.dumps(
            {
                "upload_id": "up_v35_01",
                "engagement_id": eid,
                "filename": "qa-evidence.txt",
                "sha256": hashlib.sha256(b"v35-upload-blob-payload").hexdigest(),
                "bytes": len(b"v35-upload-blob-payload"),
                "scan_status": "clean",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    up_blob_dir = data_dir / "fde" / "portal" / "uploads"
    up_blob_dir.mkdir(parents=True, exist_ok=True)
    (up_blob_dir / "up_v35_01.bin").write_bytes(b"v35-upload-blob-payload")
    (data_dir / "fde" / ".mcp-invocations.jsonl").write_text(
        json.dumps(
            {
                "ts": "2026-12-27T10:00:00+00:00",
                "engagement_id": eid,
                "tool_name": "bandi_engagement_health_summary",
                "operator_id": "op-qa-lead",
                "status": "ok",
                "duration_ms": 12,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    snap = portal_snapshots.publish_release(data_dir, eid, published_by="fde@pharma.example")
    governance_tier.set_governance_tier(data_dir, eid, mode="enterprise_strict", updated_by="fde@pharma.example")
    team_auth.create_operator(
        data_dir,
        operator_id="op-qa-lead",
        name="QA 负责人",
        email="qa.lead@pharma.example",
        role="fde_lead",
    )
    fde_events.append_event(
        data_dir,
        eid,
        "decision.recorded",
        {"decision": "continue", "reason": "准备迁移至 HA", "owner": "qa.lead@pharma.example"},
        actor="qa.lead@pharma.example",
    )
    ledger_review.record_trail_review(
        data_dir,
        eid,
        reviewer_actor="qa.lead@pharma.example",
        reviewer_role="fde_lead",
        reviewer_display_name="QA 负责人",
        signature_meaning="qa_release",
        note="迁移前全链留痕已核对无篡改",
    )
    return snap.sha256


def test_file_to_ha_migration_and_real_target_restore_with_empty_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 File→HA 无损迁移（含 Portal 快照/操作员/留痕复核）、非空硬锁、备份与空库真恢复全闭环。"""
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    src_dir = tmp_path / "src_file"
    src_dir.mkdir()
    eid = "eng-v35-mig"
    snap_sha = _seed_full_file_first_engagement(src_dir, eid)

    # 1) dry-run 迁移预演（零 DDL、零写入验证）
    ha_db_1 = tmp_path / "ha_target_1.sqlite3"
    repo_1 = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db_1)
    try:
        dry = pg_snapshot.migrate_file_to_ha_repository(src_dir, repo_1, dry_run=True)
        assert dry["ok"] is True and dry["dry_run"] is True
        assert eid in dry["migrated_engagements"]
        assert dry["migrated_counts_by_namespace"]["packet"] == 1
        assert dry["migrated_counts_by_namespace"]["portal_snapshot"] == 1
        assert dry["migrated_counts_by_namespace"]["portal_release_pointer"] == 1
        assert dry["migrated_counts_by_namespace"]["portal_upload"] == 1
        assert dry["migrated_counts_by_namespace"]["team_operators"] == 1
        assert dry["migrated_counts_by_namespace"]["trail_review"] == 1
        assert dry["run_events_migrated"] == 1
        assert dry["cold_files_skipped_count"] >= 1 and dry["cold_files_warning"]
        # 确认 dry-run 未在目标库建表（零 DDL）
        import sqlite3 as _sqlite3

        with _sqlite3.connect(str(ha_db_1)) as chk_conn:
            tbls = [r[0] for r in chk_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            assert tbls == []

        # 2) 真迁移（含 --target-data-dir 同步上传字节与冷产物）并迁后复验
        repo_1.ensure_schema()
        mig_cold_dir = tmp_path / "ha_cold_1"
        mig = pg_snapshot.migrate_file_to_ha_repository(
            src_dir, repo_1, target_data_dir=mig_cold_dir, dry_run=False, verify=True
        )
        assert mig["ok"] is True and mig["post_verify_passed"] is True
        assert repo_1.load_engagement(eid).customer == "合成生物制药 v3.5"
        assert repo_1.load_packet(eid).evidence_ids == ("ev-v35-01",)
        assert repo_1.get_document("portal_release_pointer", eid)["snapshot_sha256"] == snap_sha
        assert len(repo_1.load_event_chain(eid)) >= 2
        assert len(repo_1.read_recent_run_events("__mcp__", "invocations", limit=10)) == 1
        assert (mig_cold_dir / "fde" / "blobs" / "portal_uploads" / "up_v35_01.bin").read_bytes() == b"v35-upload-blob-payload"

        # 3) 阴性对照：对非空目标库二次迁移必须 fail-closed target_not_empty
        with pytest.raises(fde_pg_repo.HaStorageError) as exc_non_empty:
            pg_snapshot.migrate_file_to_ha_repository(src_dir, repo_1, dry_run=False)
        assert exc_non_empty.value.code == "target_not_empty"
    finally:
        repo_1.close()

    # 3b) 回归：在已配置 HA 环境变量（sqlite_ha）下对 v1 File-First 备份执行恢复，沙箱验真绝不串读 HA 目标库
    bk_v1 = tmp_path / "file_v1_backup.zip"
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    airgap_ops.create_data_backup(src_dir, bk_v1)

    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(ha_db_1))
    fde_repo.reset_active_repository_cache()
    v1_to_ha_db = tmp_path / "v1_to_ha.sqlite3"
    repo_v1_ha = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=v1_to_ha_db)
    repo_v1_ha.ensure_schema()
    v1_cold_dir = tmp_path / "v1_to_ha_cold"
    try:
        res_v1 = pg_snapshot.restore_backup_to_target(
            bk_v1, target_repo=repo_v1_ha, target_data_dir=v1_cold_dir, dry_run=False
        )
        assert res_v1["ok"] is True and res_v1["post_verify_passed"] is True
        assert repo_v1_ha.load_packet(eid).evidence_ids == ("ev-v35-01",)
        assert (v1_cold_dir / "fde" / "blobs" / "portal_uploads" / "up_v35_01.bin").read_bytes() == b"v35-upload-blob-payload"
    finally:
        repo_v1_ha.close()
        fde_repo.reset_active_repository_cache()

    # 4) 从迁移后的 HA 库（含本地上传字节冷目录）做 v2 流式逻辑备份 -> 恢复进全新空 HA 库 ha_target_2
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(ha_db_1))
    fde_repo.reset_active_repository_cache()
    bk_v2 = tmp_path / "ha_v2_backup.zip"
    try:
        bk_meta = airgap_ops.create_data_backup(mig_cold_dir, bk_v2)
        assert bk_meta["format_version"] == 2
    finally:
        fde_repo.reset_active_repository_cache()

    ha_db_2 = tmp_path / "ha_target_2.sqlite3"
    repo_2 = fde_pg_repo.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db_2)
    repo_2.ensure_schema()
    cold_restore_dir = tmp_path / "restored_cold"
    try:
        res = pg_snapshot.restore_backup_to_target(
            bk_v2, target_repo=repo_2, target_data_dir=cold_restore_dir, dry_run=False
        )
        assert res["ok"] is True and res["post_verify_passed"] is True
        assert eid in res["restored_engagements"]
        assert repo_2.load_engagement(eid).title == "File 到 HA 无损迁移与真恢复验证"
        assert repo_2.load_packet(eid).evidence_ids == ("ev-v35-01",)
        assert repo_2.get_document("portal_release_pointer", eid)["snapshot_sha256"] == snap_sha
        assert fde_events.verify_events(repo_2.load_event_chain(eid), eid) is True
        assert (cold_restore_dir / "fde" / "blobs" / "portal_uploads" / "up_v35_01.bin").read_bytes() == b"v35-upload-blob-payload"

        # 5) 阴性对照：非空库恢复必须 fail-closed target_not_empty
        with pytest.raises(fde_pg_repo.HaStorageError) as exc_r_non_empty:
            pg_snapshot.restore_backup_to_target(bk_v2, target_repo=repo_2)
        assert exc_r_non_empty.value.code == "target_not_empty"
    finally:
        repo_2.close()

    # 6) CLI 端到端验证：scripts/bandi.py migrate & restore（带 --target-sqlite）
    repo_root = Path(__file__).resolve().parents[2]
    cli_db_mig = tmp_path / "cli_mig.sqlite3"
    r_mig = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "bandi.py"),
            "migrate",
            "--source-data-dir",
            str(src_dir),
            "--target-sqlite",
            str(cli_db_mig),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_mig.returncode == 0
    assert json.loads(r_mig.stdout)["post_verify_passed"] is True

    cli_db_res = tmp_path / "cli_restore.sqlite3"
    r_res = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "bandi.py"),
            "restore",
            str(bk_v2),
            "--target-sqlite",
            str(cli_db_res),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_res.returncode == 0
    assert json.loads(r_res.stdout)["post_verify_passed"] is True


def test_mcp_proposal_four_eyes_approval_cas_and_a2a_readonly_views(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 MCP 提案四眼审批闭环（防自审/防并发双批/写事件账/零改交付态）与只读 A2A Agent Card / Task 投影。"""
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    eid = "eng-v35-mcp"
    _seed_full_file_first_engagement(tmp_path, eid)
    tok_path = tmp_path / "console" / "token"
    tok_path.parent.mkdir(parents=True, exist_ok=True)
    tok_path.write_text("tok-v35-master", encoding="utf-8")

    hs_secret = f"v35-hs256-{secrets.token_hex(16)}"
    monkeypatch.setenv("BANDI_SSO_MODE", "oidc_hs256")
    monkeypatch.setenv("BANDI_SSO_HS256_SECRET", hs_secret)
    monkeypatch.setenv("BANDI_SSO_ISSUER", "https://idp.pharma.example")
    monkeypatch.setenv("BANDI_SSO_AUDIENCE", "bandi-fde-console")
    monkeypatch.setenv(fde_mcp_http.MCP_RESOURCE_URL_ENV, "https://bandi.pharma.example/mcp")

    app = http_app.FdeApp(data_dir=tmp_path, token_path=tok_path, require_read_auth=True)
    client = TestClient(asgi_app.create_asgi_app(app, portal_only=False))
    portal_client = TestClient(asgi_app.create_asgi_app(app, portal_only=True))

    # 1) A2A /.well-known/agent-card.json：portal_only 严格 404；Console 端零客户/项目泄露
    assert portal_client.get("/.well-known/agent-card.json").status_code == 404
    r_card = client.get("/.well-known/agent-card.json")
    assert r_card.status_code == 200
    card = r_card.json()
    assert card["schemaVersion"] == "a2a-agent-card/1.0"
    assert card["honestBoundaries"]["mutatesCoreDeliveryState"] is False
    assert card["honestBoundaries"]["secondStateMachine"] is False
    assert eid not in json.dumps(card)
    assert "合成生物制药" not in json.dumps(card)

    # 2) Lead A 提交 MCP 提案
    lead_a_mcp = sso_oidc.mint_hs256_jwt(
        {
            "sub": "lead-a",
            "email": "alice.lead@pharma.example",
            "role": "fde_lead",
            "iss": "https://idp.pharma.example",
            "aud": "https://bandi.pharma.example/mcp",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    lead_a_con = sso_oidc.mint_hs256_jwt(
        {
            "sub": "lead-a",
            "email": "alice.lead@pharma.example",
            "role": "fde_lead",
            "iss": "https://idp.pharma.example",
            "aud": "bandi-fde-console",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    lead_b_con = sso_oidc.mint_hs256_jwt(
        {
            "sub": "lead-b",
            "email": "bob.lead@pharma.example",
            "role": "fde_lead",
            "iss": "https://idp.pharma.example",
            "aud": "bandi-fde-console",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    r_prop = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {lead_a_mcp}"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "bandi_propose_delivery_action",
                "arguments": {
                    "engagement_id": eid,
                    "action_type": "request_go_live_review",
                    "summary": "请求第二位负责人复核上线准备",
                },
            },
        },
    )
    assert r_prop.status_code == 200
    pid = r_prop.json()["result"]["structuredContent"]["proposal_id"]

    # 3) 阴性对照：Lead A 自批自己的提案 -> 409 sod_violation
    r_self = client.post(
        f"/api/fde/system/mcp-proposals/{pid}/decide",
        headers={"Authorization": f"Bearer {lead_a_con}"},
        json={"decision": "approved", "note": "试图自审"},
    )
    assert r_self.status_code == 409
    assert r_self.json()["error"]["code"] == "sod_violation"

    # 4) Lead B 独立批准 -> 200 + 写入 events.jsonl + mutated_delivery_state=False
    before_ev_cnt = len(fde_events.load_events(tmp_path, eid))
    r_ok = client.post(
        f"/api/fde/system/mcp-proposals/{pid}/decide",
        headers={"Authorization": f"Bearer {lead_b_con}"},
        json={"decision": "approved", "note": "已复核证据与门禁，准予进入人工发布台"},
    )
    assert r_ok.status_code == 200
    decided = r_ok.json()["proposal"]
    assert decided["status"] == "approved"
    assert decided["mutated_delivery_state"] is False
    assert decided["decision_event_id"]
    assert len(fde_events.load_events(tmp_path, eid)) == before_ev_cnt + 1

    # 5) 阴性对照：已裁决提案再次审批 -> 409 already_decided
    r_dup = client.post(
        f"/api/fde/system/mcp-proposals/{pid}/decide",
        headers={"Authorization": f"Bearer {lead_b_con}"},
        json={"decision": "rejected", "note": "重复审批应拒绝"},
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["error"]["code"] == "already_decided"

    # 6) 只读 A2A Task 投影（HTTP + MCP tasks/get，零第二状态机）
    ac_dir = tmp_path / "fde" / "engagements" / eid / "ac-runs"
    ac_dir.mkdir(parents=True, exist_ok=True)
    run_id = "run_v35_demo01"
    (ac_dir / f"{run_id}.job.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "engagement_id": eid,
                "ac_id": "AC-1",
                "status": "awaiting_review",
                "updated_at": "2026-12-28T00:00:00Z",
                "execution_sha256": "b" * 64,
            }
        ),
        encoding="utf-8",
    )
    r_a2a = client.get(f"/api/fde/a2a/tasks/{eid}/{run_id}", headers={"Authorization": f"Bearer {lead_b_con}"})
    assert r_a2a.status_code == 200
    t_view = r_a2a.json()["task"]
    assert t_view["status"]["state"] == "input-required"
    assert t_view["status"]["requiresHumanReview"] is True
    assert t_view["readOnlyProjection"] is True

    r_mcp_task = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {lead_a_mcp}"},
        json={"jsonrpc": "2.0", "id": 9, "method": "tasks/get", "params": {"engagement_id": eid, "run_id": run_id}},
    )
    assert r_mcp_task.status_code == 200
    assert r_mcp_task.json()["result"]["task"]["status"]["state"] == "input-required"


def test_part11_trail_review_eu_ai_act_compliance_pack_and_rust_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Part 11 周期留痕复核 HTTP/API（reviewer 允许、链损坏 409 拒签）、ALCOA+ 合规包与 Rust 离线核验。"""
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "file")
    fde_repo.reset_active_repository_cache()
    eid = "eng-v35-p11"
    _seed_full_file_first_engagement(tmp_path, eid)
    tok_path = tmp_path / "console" / "token"
    tok_path.parent.mkdir(parents=True, exist_ok=True)
    tok_path.write_text("tok-v35-p11", encoding="utf-8")

    hs_secret = f"v35-p11-{secrets.token_hex(16)}"
    monkeypatch.setenv("BANDI_SSO_MODE", "oidc_hs256")
    monkeypatch.setenv("BANDI_SSO_HS256_SECRET", hs_secret)
    monkeypatch.setenv("BANDI_SSO_ISSUER", "https://idp.pharma.example")
    monkeypatch.setenv("BANDI_SSO_AUDIENCE", "bandi-fde-console")

    app = http_app.FdeApp(data_dir=tmp_path, token_path=tok_path, require_read_auth=True)
    client = TestClient(asgi_app.create_asgi_app(app, portal_only=False))

    # 独立只读 QA reviewer 可签署周期留痕复核，但普通 fde 成员禁止越权
    reviewer_jwt = sso_oidc.mint_hs256_jwt(
        {
            "sub": "qa-rev",
            "email": "qa.reviewer@pharma.example",
            "role": "reviewer",
            "iss": "https://idp.pharma.example",
            "aud": "bandi-fde-console",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    fde_jwt = sso_oidc.mint_hs256_jwt(
        {
            "sub": "fde-dev",
            "email": "dev@pharma.example",
            "role": "fde",
            "iss": "https://idp.pharma.example",
            "aud": "bandi-fde-console",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    assert (
        client.post(
            f"/api/fde/engagements/{eid}/trail-reviews",
            headers={"Authorization": f"Bearer {fde_jwt}"},
            json={"signature_meaning": "review", "note": "普通研发不应允许签署"},
        ).status_code
        == 403
    )

    r_rev = client.post(
        f"/api/fde/engagements/{eid}/trail-reviews",
        headers={"Authorization": f"Bearer {reviewer_jwt}"},
        json={"signature_meaning": "review", "reviewer_display_name": "独立质量审阅员", "note": "季度复核事件哈希链完整"},
    )
    assert r_rev.status_code == 201
    rev_doc = r_rev.json()["review"]
    assert rev_doc["chain_verified"] is True
    assert rev_doc["regulatory_certification"] is False
    assert len(rev_doc["event_head_hash"]) == 64

    r_list = client.get(f"/api/fde/engagements/{eid}/trail-reviews", headers={"Authorization": f"Bearer {reviewer_jwt}"})
    assert r_list.status_code == 200
    assert r_list.json()["count"] >= 2

    # 导出 client 受众 ALCOA+ 合规证据包 -> 必须含 part11_trail_reviews & eu_ai_act_annex_iv_crosswalk 且零邮箱泄露，Rust 离线验真通过
    pack_zip = tmp_path / "alcoa_v35.zip"
    handover_bundle.export_compliance_pack(tmp_path, eid, pack_zip, audience="client")
    with zipfile.ZipFile(pack_zip, "r") as zf:
        ev_doc = json.loads(zf.read("compliance-evidence.json").decode("utf-8"))
        html_doc = zf.read("compliance-report.html").decode("utf-8")
        assert len(ev_doc["part11_trail_reviews"]) >= 2
        assert ev_doc["eu_ai_act_annex_iv_crosswalk"]["regulatory_certification"] is False
        assert "EU AI Act Annex IV" in html_doc
        assert "qa.reviewer@pharma.example" not in json.dumps(ev_doc)
    ver_pack = edge_bridge.verify_bundle_fast(pack_zip)
    assert ver_pack["valid"] is True and ver_pack["ok"] is True

    # 阴性对照集合：无论走 Rust 还是 Python 降级，以下 4 种高级伪造均必须硬拦截！
    def _repack_ce(mutator_fn, out_name: str) -> Path:
        out_p = tmp_path / out_name
        with zipfile.ZipFile(pack_zip, "r") as src_zf:
            mems_local = {n: src_zf.read(n) for n in src_zf.namelist()}
        ce_local = json.loads(mems_local["compliance-evidence.json"].decode("utf-8"))
        es_local = json.loads(mems_local["events-summary.json"].decode("utf-8"))
        mutator_fn(ce_local, es_local)
        new_ce = json.dumps(ce_local, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        mems_local["compliance-evidence.json"] = new_ce
        man_local = json.loads(mems_local[handover_bundle.MANIFEST_FILENAME].decode("utf-8"))
        for entry in man_local["files"]:
            if entry["path"] == "compliance-evidence.json":
                entry["sha256"] = hashlib.sha256(new_ce).hexdigest()
                entry["bytes"] = len(new_ce)
        man_local["files"].sort(key=lambda x: x["path"])
        man_local["bundle_sha256"] = hashlib.sha256(
            json.dumps(man_local["files"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        mems_local[handover_bundle.MANIFEST_FILENAME] = json.dumps(
            man_local, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        with zipfile.ZipFile(out_p, "w", compression=zipfile.ZIP_DEFLATED) as dst_zf:
            for k, v in mems_local.items():
                dst_zf.writestr(k, v)
        return out_p

    def _assert_both_engines_reject(zip_file: Path) -> None:
        assert edge_bridge.verify_bundle_fast(zip_file, prefer_rust=False)["valid"] is False
        if edge_bridge.locate_bandi_edge_binary() is not None:
            assert edge_bridge.verify_bundle_fast(zip_file, prefer_rust=True)["valid"] is False

    # (a) 伪造不存在的 event_id
    _assert_both_engines_reject(
        _repack_ce(
            lambda ce_d, _es: ce_d["part11_trail_reviews"][0].__setitem__("event_id", "evt_forged_not_in_chain"),
            "alcoa_v35_forged_tr_missing.zip",
        )
    )
    # (b) 偷换链上真实非签认事件（decision.recorded）的 event_id
    _assert_both_engines_reject(
        _repack_ce(
            lambda ce_d, es_d: ce_d["part11_trail_reviews"][0].__setitem__(
                "event_id",
                next(n["event_id"] for n in es_d["timeline"] if n["event_type"] != "signoff.recorded"),
            ),
            "alcoa_v35_forged_tr_wrong_type.zip",
        )
    )
    # (c) 保留合法 signoff.recorded event_id 但篡改 event_head_hash
    _assert_both_engines_reject(
        _repack_ce(
            lambda ce_d, _es: ce_d["part11_trail_reviews"][0].__setitem__("event_head_hash", "f" * 64),
            "alcoa_v35_forged_tr_head.zip",
        )
    )
    # (d) 负数/缺失/布尔型 event_seq_from 与篡改嵌套 regulatory_certification=true
    _assert_both_engines_reject(
        _repack_ce(
            lambda ce_d, _es: ce_d["part11_trail_reviews"][0].__setitem__("event_seq_from", -1),
            "alcoa_v35_forged_tr_negseq.zip",
        )
    )
    _assert_both_engines_reject(
        _repack_ce(
            lambda ce_d, _es: ce_d["part11_trail_reviews"][0].__setitem__("event_seq_from", True),
            "alcoa_v35_forged_tr_boolseq.zip",
        )
    )
    _assert_both_engines_reject(
        _repack_ce(
            lambda ce_d, _es: ce_d["eu_ai_act_annex_iv_crosswalk"].__setitem__("regulatory_certification", True),
            "alcoa_v35_forged_nested_reg.zip",
        )
    )

    # 阴性对照：空事件链项目禁止签署周期性留痕复核
    empty_eid = "eng-v35-empty-chain"
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="tenant-v35",
        engagement_id=empty_eid,
        customer="空链检验",
        title="无事件不得签认",
        data_level="L2",
    )
    r_empty = client.post(
        f"/api/fde/engagements/{empty_eid}/trail-reviews",
        headers={"Authorization": f"Bearer {reviewer_jwt}"},
        json={"signature_meaning": "review", "note": "空链应被拒"},
    )
    assert r_empty.status_code == 400
    assert r_empty.json()["error"]["code"] == "invalid"

    # 阴性对照：磁盘篡改 events.jsonl 后尝试签署留痕复核 -> 必须 409 corrupt 硬阻断
    ev_path = fde_events.event_log_path(tmp_path, eid)
    orig_text = ev_path.read_text(encoding="utf-8")
    tampered_text = orig_text.replace("准备迁移至 HA", "已被非法篡改")
    assert tampered_text != orig_text
    ev_path.write_text(tampered_text, encoding="utf-8")
    r_corrupt = client.post(
        f"/api/fde/engagements/{eid}/trail-reviews",
        headers={"Authorization": f"Bearer {reviewer_jwt}"},
        json={"signature_meaning": "review", "note": "应因链损坏被拒"},
    )
    assert r_corrupt.status_code == 409
    assert r_corrupt.json()["error"]["code"] == "corrupt"
