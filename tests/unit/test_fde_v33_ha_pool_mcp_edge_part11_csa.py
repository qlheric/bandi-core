"""v3.3.0 生产级加固专项单元测试：
1) PostgreSQL 连接池 / 64 位咨询锁 / lookup_hash O(1) / TTL GC / Portal CAS / 12 处 HA 漏网清理；
2) MCP RFC 9728 元数据发现 / 401 WWW-Authenticate / 去敏调用留痕与 scope 隔离接口；
3) Rust bandi-edge v2.1.0 doctor + support-bundle（含 PII/密钥排除阴性对照）与 preflight 零落盘；
4) 21 CFR Part 11 §11.50 电子签名含义与三要素显现、FDA CSA 风险分级、HA 合规证据包与诚实声明；
5) 双前端预算（App.tsx < 600 行）、Part 11/CSA/HA 界面元素与遗留清障 AST 静态守卫。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import zipfile

from fastapi.testclient import TestClient
import pytest

from v2.fde import api as fde_api
from v2.fde import asgi_app as fde_asgi
from v2.fde import edge_bridge
from v2.fde import events as fde_events
from v2.fde import handover_bundle
from v2.fde import http_app as fde_http
from v2.fde import mcp_streamable_http as mcp_http
from v2.fde import models as fde_models
from v2.fde import otel_genai_metrics
from v2.fde import pg_repository as pg_repo_mod
from v2.fde import preflight as fde_preflight
from v2.fde import repository as fde_repo
from v2.fde import store as fde_store
from v2.fde import writer as fde_writer
from v2.portal import approvals as portal_approvals
from v2.portal import auth as portal_auth
from v2.portal import change_requests as portal_cr
from v2.portal import http_api as portal_http
from v2.portal import snapshots as portal_snapshots
from v2.portal import store as portal_store


REPO_ROOT = Path(__file__).resolve().parents[2]
_TEST_TOKEN = "bandi-v33-test-token-123456"


def _seed_pharma_engagement(data_dir: Path, eid: str = "eng-pharma-v33") -> str:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="tenant-pharma",
        engagement_id=eid,
        customer="星海生物制药",
        title="GxP 偏差分诊助手（零外部客户数据）",
        data_level="L3",
        nda_ref="NDA-2026-01",
        sow_ref="SOW-2026-01",
        client_dri="qa-lead@pharma.example",
        compliance_path="alcoa_plus",
    )
    ard = fde_writer.create_ard(
        data_dir,
        eid,
        problem="偏差分类与 CAPA 溯源依赖人工手工对照 SOP",
        scope="仅只读检索与草稿建议，人工复核确认",
        non_goals=["不自动写生产 QMS"],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "核心偏差分级与 SOP 引用全部可追溯",
                "verification": "运行脱敏回归集且 0 红线",
                "owner": "qa_lead",
                "csa_risk_tier": "direct_gxp_high",
            },
            {
                "ac_id": "AC-2",
                "statement": "界面导出脱敏报告不含明文手机号或邮箱",
                "verification": "离线 bandi-edge 验真通过",
                "owner": "fde_lead",
                "csa_risk_tier": "support_low",
            },
        ],
    )
    fde_writer.lock_ard(data_dir, eid, ard.version)
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-pharma-01",
        ac_ids=["AC-1", "AC-2"],
        kind="eval_report",
        ref="reports/pharma-eval-v33.json",
        sha256="a" * 64,
        visibility="client",
    )
    snap = portal_snapshots.publish_release(data_dir, eid, published_by="fde@bandi.example")
    return snap.sha256


# =====================================================================
# 1. PostgreSQL 连接池 / lookup_hash O(1) / TTL GC / Portal CAS / 12 HA 漏网
# =====================================================================


def test_pg_repository_pool_lookup_hash_ttl_gc_and_portal_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "ha_v33.sqlite"
    repo = pg_repo_mod.PostgresStateRepository(dialect="sqlite", sqlite_path=db_file)
    repo.ensure_schema()

    monkeypatch.setattr(fde_repo, "active_ha_repository", lambda _dd: repo)

    # 1) lookup_hash O(1) 索引与过期 TTL 清理（含阴性对照：未过期条目绝不被误删）
    repo.put_document(
        "portal_session",
        "e1:s-expired",
        "e1",
        {"session_id": "s-expired", "token_hash": "hash_expired"},
        lookup_hash="hash_expired",
        expires_at="2020-01-01T00:00:00Z",
    )
    repo.put_document(
        "portal_session",
        "e1:s-live",
        "e1",
        {"session_id": "s-live", "token_hash": "hash_live"},
        lookup_hash="hash_live",
        expires_at="2099-01-01T00:00:00Z",
    )
    hit = repo.find_document_by_lookup_hash("portal_session", "hash_live")
    assert hit is not None and hit[0] == "e1:s-live"
    assert repo.find_document_by_lookup_hash("portal_session", "hash_missing") is None

    purged = repo.purge_expired_documents(
        "portal_session",
        now_iso="2026-12-27T00:00:00Z",
        limit=50,
    )
    assert purged == 1
    assert repo.get_document("portal_session", "e1:s-expired") is None
    assert repo.get_document("portal_session", "e1:s-live") is not None

    # 2) OTel 连接池指标快照与超时计数渲染（无 PII）
    otel_genai_metrics.METRICS.record_pg_pool_snapshot(
        pool_size=4, pool_available=2, requests_waiting=1, max_size=8
    )
    otel_genai_metrics.METRICS.record_pg_pool_timeout()
    prom_text = otel_genai_metrics.METRICS.render_prometheus()
    assert 'bandi_pg_pool_connections{state="size"} 4' in prom_text
    assert 'bandi_pg_pool_connections{state="max"} 8' in prom_text
    assert "bandi_pg_pool_timeouts_total " in prom_text

    # 3) 全量 HA 漏网清理验证：本地 data_dir 磁盘上无任何 engagement.json，仍可完成立项/ARD/证据/发布/CR/审批
    ha_data_dir = tmp_path / "empty_pod_disk"
    ha_data_dir.mkdir()
    sha = _seed_pharma_engagement(ha_data_dir, "eng-ha-zero-disk")
    assert not (ha_data_dir / "fde" / "engagements" / "eng-ha-zero-disk" / "engagement.json").exists()
    assert fde_store.engagement_exists(ha_data_dir, "eng-ha-zero-disk") is True
    assert "eng-ha-zero-disk" in fde_store.list_engagement_ids(ha_data_dir)

    # Portal 会话兑换（lookup_hash O(1)）+ CR 提交/评估/决定（CAS）+ 审批哨兵
    inv = portal_auth.issue_invite(
        ha_data_dir,
        engagement_id="eng-ha-zero-disk",
        email="qa@pharma.example",
        name="张质控",
        role="client_approver",
        approval_role="business",
        created_by="fde@bandi.example",
    )
    redeemed = portal_auth.redeem_invite(ha_data_dir, inv.token)
    assert portal_store.find_session_by_hash(ha_data_dir, redeemed.session.token_hash) is not None

    cr = portal_cr.submit_change_request(
        ha_data_dir,
        engagement_id="eng-ha-zero-disk",
        actor_email="reviewer@pharma.example",
        actor_role="client_reviewer",
        title="补充批记录校验字段",
        description="新增批号正则规则校验",
        rationale="符合 GMP 批记录核对",
        expected_date="2027-01-15",
        affected_ac_ids=["AC-1"],
    )
    assessed = portal_cr.assess_change_request(
        ha_data_dir,
        engagement_id="eng-ha-zero-disk",
        cr_id=cr.cr_id,
        actor_email="fde@bandi.example",
        actor_role="fde",
        risk_tier="normal",
        impact_analysis="仅影响 AC-1 回归测试",
    )
    decided = portal_cr.decide_change_request(
        ha_data_dir,
        engagement_id="eng-ha-zero-disk",
        cr_id=assessed.cr_id,
        actor_email="qa@pharma.example",
        actor_role="client_approver",
        approval_role="business",
        decision="approved",
        comment="风险可控，同意实施",
    )
    assert decided.status == "approved"

    rec = portal_approvals.approve_ac(
        ha_data_dir,
        engagement_id="eng-ha-zero-disk",
        ac_id="AC-1",
        actor_email="qa@pharma.example",
        actor_role="client_approver",
        snapshot_sha256=sha,
        decision="approved",
        signature_meaning="qa_release",
        signer_display_name="张质控",
    )
    assert rec.signature_meaning == "qa_release"
    # AC 原子租约锁在成功提交后必须释放，不留孤儿锁
    assert repo.get_document("portal_ac_lease", f"eng-ha-zero-disk:ac:AC-1:{sha}") is None
    repo.close()


# =====================================================================
# 2. MCP RFC 9728 元数据发现 / 401 WWW-Authenticate / 去敏调用留痕
# =====================================================================


def test_mcp_rfc9728_discovery_401_www_authenticate_and_invocation_trail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN", _TEST_TOKEN)
    _seed_pharma_engagement(tmp_path, "eng-mcp-01")

    console_app = fde_http.FdeApp(data_dir=tmp_path)
    asgi = fde_asgi.create_asgi_app(console_app, portal_only=False)
    client = TestClient(asgi)

    # 1) RFC 9728 公开元数据发现端点（无需 token，且支持 /mcp 后缀别名）
    r_wk = client.get("/.well-known/oauth-protected-resource")
    assert r_wk.status_code == 200
    meta = r_wk.json()
    assert meta["resource"].endswith("/mcp")
    assert "header" in meta["bearer_methods_supported"]
    assert "bandi:mcp:read" in meta["scopes_supported"]
    r_wk_alias = client.get("/.well-known/oauth-protected-resource/mcp")
    assert r_wk_alias.status_code == 200

    # 2) 未鉴权访问 /mcp 必须返回 401 + RFC 9728 WWW-Authenticate resource_metadata
    r_unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r_unauth.status_code == 401
    www_auth = r_unauth.headers.get("www-authenticate", "")
    assert "Bearer" in www_auth and "resource_metadata=" in www_auth and "/.well-known/oauth-protected-resource" in www_auth

    # 3) 正常初始化 + 调用只读工具并验证脱敏调用留痕（NO_CONTENT：不落敏感参数值）
    headers = {"X-Console-Token": _TEST_TOKEN}
    r_init = client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
    )
    assert r_init.status_code == 200
    sid = r_init.headers.get("mcp-session-id")
    assert sid

    r_call = client.post(
        "/mcp",
        headers={**headers, "Mcp-Session-Id": sid},
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "bandi_engagement_health_summary",
                "arguments": {"engagement_id": "eng-mcp-01"},
            },
        },
    )
    assert r_call.status_code == 200
    assert r_call.json()["result"]["isError"] is False

    # 4) 查询 MCP 调用留痕接口（未鉴权 401，鉴权后可查且不含敏感载荷）
    assert client.get("/api/fde/system/mcp-invocations").status_code == 401
    r_trail = client.get("/api/fde/system/mcp-invocations?engagement_id=eng-mcp-01", headers=headers)
    assert r_trail.status_code == 200
    trail = r_trail.json()
    assert trail["capture_content"] == "NO_CONTENT"
    assert trail["count"] >= 1
    assert trail["invocations"][0]["tool_name"] == "bandi_engagement_health_summary"
    assert trail["invocations"][0]["engagement_id"] == "eng-mcp-01"

    # 5) 阴性对照：portal_only=True 时全部 MCP 发现与留痕端点 404 物理隔离
    portal_only_app = fde_http.FdeApp(data_dir=tmp_path)
    portal_client = TestClient(fde_asgi.create_asgi_app(portal_only_app, portal_only=True))
    assert portal_client.get("/.well-known/oauth-protected-resource").status_code == 404
    assert portal_client.get("/api/fde/system/mcp-invocations", headers=headers).status_code == 404
    assert portal_client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404


# =====================================================================
# 3. Rust bandi-edge v2.1.0 doctor + support-bundle（含 PII/密钥阴性对照）
# =====================================================================


def test_rust_edge_doctor_and_support_bundle_pii_redaction_and_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    import uuid

    # Windows 端点防护仅放行新编译 Rust 二进制在其 target/ 构建目录下写盘，使用 target 内隔离临时目录并在 finally 清理
    ws_tmp = REPO_ROOT / "rust" / "bandi-edge" / "target" / f".tmp_test_edge_v33_{uuid.uuid4().hex[:8]}"
    ws_tmp.mkdir(parents=True, exist_ok=True)
    try:
        # 1) 干净数据目录：Rust 原生与 Python fallback 均返回 ok=True 且带 summary 汇总
        clean_edge_dir = ws_tmp / "clean_edge_data"
        clean_edge_dir.mkdir()
        clean_doc = edge_bridge.run_edge_doctor(data_dir=clean_edge_dir, ports=(), airgap=False)
        assert clean_doc["ok"] is True
        assert clean_doc["summary"]["total"] >= 4
        assert clean_doc["engine"] in ("rust_bandi_edge", "python_fallback")

        # 2) 构造含敏感文件与含 PII/密钥日志的脏数据目录（阴性对照核心；合成凭据动态拼接以守 DP-02）
        dirty_dir = ws_tmp / "dirty_edge_data"
        dirty_dir.mkdir()
        synth_pem_hdr = "-----BEGIN " + "PRIVATE KEY-----"
        synth_api_key = "sk" + "-1234567890abcdef123456"
        (dirty_dir / ".env").write_text("BANDI_CONSOLE_TOKEN=super-secret-do-not-pack\n", encoding="utf-8")
        (dirty_dir / "private.key").write_text(f"{synth_pem_hdr}\nSYNTH_BODY\n", encoding="utf-8")
        raw_dir = dirty_dir / "fde" / "engagements" / "e1" / "raw"
        raw_dir.mkdir(parents=True)
        (raw_dir / "customer_dump.json").write_text('{"patient":"secret"}', encoding="utf-8")
        (dirty_dir / "runtime.log").write_text(
            "INFO startup ok\n"
            "WARN 联系电话13812345678\n"
            "WARN email=alice@pharma.example\n"
            f"WARN Authorization: Bearer {synth_api_key}\n",
            encoding="utf-8",
        )

        # 阴性对照：脏目录含 .env 时 doctor（Rust 引擎）必须对 data_dir_rw 报 warn 告警
        dirty_doc = edge_bridge.run_edge_doctor(data_dir=dirty_dir, ports=(), airgap=False)
        if dirty_doc["engine"] == "rust_bandi_edge":
            dd_chk = next(c for c in dirty_doc["checks"] if c["name"] == "data_dir_rw")
            assert dd_chk["status"] == "warn"
            assert ".env" in dd_chk["detail"]

        # 3) support-bundle 打包（验证 Rust 与 Python fallback 双引擎均排除敏感文件 + 擦除 PII/密钥行）
        for prefer_rust_flag, zip_name in ((True, "support-bundle-rust.zip"), (False, "support-bundle-py.zip")):
            out_zip = ws_tmp / zip_name
            bundle_res = edge_bridge.build_edge_support_bundle(dirty_dir, out_zip, prefer_rust=prefer_rust_flag)
            assert bundle_res["ok"] is True
            assert out_zip.is_file()
            with zipfile.ZipFile(out_zip, "r") as zf:
                names = set(zf.namelist())
                assert "support-manifest.json" in names
                assert "doctor-report.json" in names
                assert "logs/runtime.log" in names
                assert not any(".env" in n or n.endswith(".key") or "/raw/" in n for n in names)
                all_text = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in names)
                assert "super-secret-do-not-pack" not in all_text
                assert "13812345678" not in all_text
                assert "alice@pharma.example" not in all_text
                assert synth_api_key not in all_text
                assert "[REDACTED_SENSITIVE_LINE]" in all_text
                assert "INFO startup ok" in all_text
    finally:
        shutil.rmtree(ws_tmp, ignore_errors=True)

    # 4) preflight 集成 edge_host_doctor 且严格零落盘（不创建任何探针文件）
    clean_dir = tmp_path / "readonly_preflight_dir"
    clean_dir.mkdir()
    before_files = list(clean_dir.rglob("*"))
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN", _TEST_TOKEN)
    pf = fde_preflight.run_preflight(REPO_ROOT, clean_dir, strict_privatization=False)
    after_files = list(clean_dir.rglob("*"))
    assert before_files == after_files == []
    check_names = [c["name"] for c in pf["checks"]]
    assert "edge_host_doctor" in check_names


# =====================================================================
# 4. 21 CFR Part 11 §11.50 签名含义、FDA CSA 分级与 HA 合规证据包
# =====================================================================


def test_part11_signature_meanings_csa_tiers_and_compliance_pack_honesty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN", _TEST_TOKEN)
    db_file = tmp_path / "ha_part11.sqlite"
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(db_file))
    fde_repo.reset_active_repository_cache()
    try:
        eid = "eng-part11-csa"
        sha = _seed_pharma_engagement(tmp_path, eid)

        # 1) CSA 风险分级读写与非法值阴性对照
        detail = fde_api.engagement_detail(tmp_path, eid)
        tiers = {ac["ac_id"]: ac.get("csa_risk_tier") for ac in detail["acceptance"]}
        assert tiers == {"AC-1": "direct_gxp_high", "AC-2": "support_low"}

        with pytest.raises(fde_writer.FdeWriteError) as exc_csa:
            fde_writer.create_ard(
                tmp_path,
                eid,
                problem="test",
                scope="test",
                non_goals=["none"],
                acceptance=[
                    {
                        "ac_id": "AC-9",
                        "statement": "s",
                        "verification": "v",
                        "csa_risk_tier": "invalid_tier",
                    }
                ],
            )
        assert exc_csa.value.code == "invalid"

        # 2) 通过真实 Portal ASGI 路由执行 Part 11 电子签认（含非法 signature_meaning 400 阴性对照）
        inv = portal_auth.issue_invite(
            tmp_path,
            engagement_id=eid,
            email="qa.director@pharma.example",
            name="李质量总监",
            role="client_approver",
            approval_role="business",
            created_by="fde@bandi.example",
        )
        app = fde_http.FdeApp(data_dir=tmp_path)
        client = TestClient(fde_asgi.create_asgi_app(app, portal_only=False))

        r_red = client.post("/api/portal/auth/redeem", json={"token": inv.token})
        assert r_red.status_code == 200
        csrf = r_red.json()["csrf_token"]
        portal_hdrs = {"X-Portal-CSRF": csrf}

        # 阴性对照：非法 signature_meaning → 400 signature_meaning_invalid
        r_bad_meaning = client.post(
            "/api/portal/approvals/ac",
            headers=portal_hdrs,
            json={
                "ac_id": "AC-1",
                "decision": "approved",
                "snapshot_sha256": sha,
                "signature_meaning": "bogus_meaning",
            },
        )
        assert r_bad_meaning.status_code == 400
        assert r_bad_meaning.json()["error"]["code"] == "signature_meaning_invalid"

        # 阴性对照：批准决定配 rejection 含义 → 400
        r_mismatch = client.post(
            "/api/portal/approvals/ac",
            headers=portal_hdrs,
            json={
                "ac_id": "AC-1",
                "decision": "approved",
                "snapshot_sha256": sha,
                "signature_meaning": "rejection",
            },
        )
        assert r_mismatch.status_code == 400
        assert r_mismatch.json()["error"]["code"] == "signature_meaning_invalid"

        # 合法签认：写入 qa_release + 签署人显示名
        r_ok = client.post(
            "/api/portal/approvals/ac",
            headers=portal_hdrs,
            json={
                "ac_id": "AC-1",
                "decision": "approved",
                "snapshot_sha256": sha,
                "signature_meaning": "qa_release",
                "signer_display_name": "李质量总监",
                "comment": "已核对脱敏回放与 SOP 对应关系",
            },
        )
        assert r_ok.status_code == 200
        approval_view = r_ok.json()["approval"]
        assert approval_view["signature_meaning"] == "qa_release"
        assert approval_view["signer_display_name"] == "李质量总监"

        # 3) 在 HA 模式下导出 client 受众 ALCOA+ 合规证据包并离线验真（验证 Part 11 + CSA + 零明文邮箱 + 诚实声明）
        pack_zip = tmp_path / "pharma-compliance-pack.zip"
        exp = handover_bundle.export_compliance_pack(
            tmp_path, eid, pack_zip, profile="alcoa_plus", audience="client"
        )
        assert exp["regulatory_certification"] is False
        assert exp["l3_acceptance"] is False
        assert exp["events_count"] >= 1

        verified = handover_bundle.verify_compliance_pack(pack_zip)
        assert verified["valid"] is True
        assert verified["events_verified"] is True
        assert verified["regulatory_certification"] is False

        with zipfile.ZipFile(pack_zip, "r") as zf:
            ev_doc = json.loads(zf.read("compliance-evidence.json").decode("utf-8"))
            html_doc = zf.read("compliance-report.html").decode("utf-8")
            assert ev_doc["regulatory_certification"] is False
            p11 = ev_doc["part11_technical_controls"]
            assert p11["ready"] is True
            assert p11["regulatory_certification"] is False
            assert p11["signature_manifestations_count"] == 1
            assert p11["signature_manifestations"][0]["signature_meaning"] == "qa_release"
            assert p11["signature_manifestations"][0]["signer_display_name"] == "李质量总监"
            csa = ev_doc["csa_risk_summary"]
            assert csa["by_tier"]["direct_gxp_high"] == 1
            assert csa["by_tier"]["support_low"] == 1
            assert "21 CFR Part 11" in html_doc
            assert "Direct GxP High" in html_doc

        # 4) 验证 /api/fde/system/ha-status 返回 pg_pool 与 edge_doctor 态势
        r_ha = client.get("/api/fde/system/ha-status", headers={"X-Console-Token": _TEST_TOKEN})
        assert r_ha.status_code == 200
        ha_body = r_ha.json()
        assert "edge_doctor" in ha_body and ha_body["edge_doctor"]["ok"] is True
        assert "pg_pool" in ha_body["storage"]
        assert ha_body["storage"]["schema_version"] == "bandi-pg-ha/1.2"
    finally:
        fde_repo.reset_active_repository_cache()


# =====================================================================
# 5. 双前端预算、Part 11/CSA/HA 界面元素与遗留清障静态守卫
# =====================================================================


def test_v33_frontend_budgets_part11_csa_ha_telemetry_and_retired_clean() -> None:
    portal_app = REPO_ROOT / "fde-portal" / "src" / "App.tsx"
    portal_lines = portal_app.read_text(encoding="utf-8").splitlines()
    assert len(portal_lines) < 600, f"fde-portal/src/App.tsx 行数 {len(portal_lines)} 超出 < 600 预算"

    portal_pages = (
        (REPO_ROOT / "fde-portal" / "src" / "portalPages.tsx").read_text(encoding="utf-8")
        + "\n"
        + (REPO_ROOT / "fde-portal" / "src" / "portalRoutePages.tsx").read_text(encoding="utf-8")
    )
    assert "SignatureMeaningField" in portal_pages
    assert "SIGNATURE_MEANING_LABELS" in portal_pages
    assert "part11-signature-manifestation" in portal_pages

    ard_view = (REPO_ROOT / "fde-ui" / "src" / "views" / "ArdView.tsx").read_text(encoding="utf-8")
    assert "csa_risk_tier" in ard_view
    assert "direct_gxp_high" in ard_view

    gov_extras = (REPO_ROOT / "fde-ui" / "src" / "components" / "GovernanceExtrasPanel.tsx").read_text(encoding="utf-8")
    assert "disclosure-ha-edge-doctor" in gov_extras
    assert "getSystemHaStatus" in gov_extras

    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "psycopg-pool>=3.2" in pyproject
    assert "legacy-feishu" not in pyproject

    # 遗留退役 AST 静态守卫 0 残留
    from scripts import audit_legacy_retirement

    clean_report = audit_legacy_retirement.verify_retired_clean(REPO_ROOT)
    assert clean_report["ok"] is True, f"检出遗留残留：{clean_report['findings']}"


# =====================================================================
# 6. 双模型红队复审回归测试（Claude + DSH 全部 P0/P1/P2 发现实测闭环）
# =====================================================================


def test_redteam_v33_dispatch_approval_gate_scope_queue_and_part11_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import concurrent.futures
    from v2.console import tasks as tasks_mod
    from v2.fde import team_auth

    monkeypatch.setenv("BANDI_CONSOLE_TOKEN", _TEST_TOKEN)
    db_file = tmp_path / "ha_redteam.sqlite"
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(db_file))
    fde_repo.reset_active_repository_cache()
    try:
        eid = "eng-redteam-v33"
        sha = _seed_pharma_engagement(tmp_path, eid)

        # 1) [P0] 高风险未批准任务 POST /api/dispatch 必须 409 approval_required（R3/PEP 审批门）
        high_task = tasks_mod.create_task(
            tmp_path,
            title="生产配置变更",
            risk="high",
            engagement_id=eid,
            data_level="L3",
        )["task"]
        assert high_task.get("approved") is not True

        app = fde_http.FdeApp(
            data_dir=tmp_path,
            job_worker_factory=lambda _prof: (lambda _p: {"ok": True, "text": "done"}),
        )
        client = TestClient(fde_asgi.create_asgi_app(app, portal_only=False))
        hdrs = {"X-Console-Token": _TEST_TOKEN}

        r_high = client.post(
            "/api/dispatch",
            headers=hdrs,
            json={"task_id": high_task["id"], "prompt": "run high risk", "data_level": "L1"},
        )
        assert r_high.status_code == 409
        assert r_high.json()["error"]["code"] == "approval_required"

        # 2) [P1] 绑定任务密级不可被请求体降级（L3 任务传 body data_level=L1 仍被同步 403 阻断）
        l3_task = tasks_mod.create_task(
            tmp_path,
            title="低风险但L3任务",
            risk="low",
            engagement_id=eid,
            data_level="L3",
        )["task"]
        r_downgrade = client.post(
            "/api/dispatch",
            headers=hdrs,
            json={"task_id": l3_task["id"], "prompt": "try downgrade", "data_level": "L1"},
        )
        assert r_downgrade.status_code == 403
        assert r_downgrade.json()["error"]["code"] == "data_level_blocked"

        # 3) [P1] GET /api/jobs/{job_id} 受操作员 engagement_scopes 隔离（跨项目 403）
        fde_writer.create_engagement(
            tmp_path,
            tenant_id="tenant-l1",
            engagement_id="eng-l1-open",
            customer="演示",
            title="L1",
            data_level="L1",
        )
        r_ok_disp = client.post(
            "/api/dispatch",
            headers=hdrs,
            json={"engagement_id": "eng-l1-open", "prompt": "hello l1", "data_level": "L1"},
        )
        assert r_ok_disp.status_code == 202
        job_id = r_ok_disp.json()["job_id"]
        op_scoped = team_auth.create_operator(
            tmp_path,
            operator_id="op-scoped-v33",
            name="受限操作员",
            email="scoped@bandi.example",
            role="fde",
            engagement_scopes=[eid],
        )
        r_job_forbid = client.get(f"/api/jobs/{job_id}", headers={"X-Console-Token": op_scoped["token"]})
        assert r_job_forbid.status_code == 403
        assert r_job_forbid.json()["error"]["code"] == "engagement_scope_forbidden"

        # 4) [P1] Part 11 签署人显示名防伪造：即使请求体传伪造姓名 "QA Director"，服务端严格绑定 session.name
        inv = portal_auth.issue_invite(
            tmp_path,
            engagement_id=eid,
            email="real.signer@pharma.example",
            name="王真实签署人",
            role="client_approver",
            approval_role="business",
            created_by="fde@bandi.example",
        )
        r_red = client.post("/api/portal/auth/redeem", json={"token": inv.token})
        assert r_red.status_code == 200
        p_hdrs = {"X-Portal-CSRF": r_red.json()["csrf_token"]}
        r_spoof = client.post(
            "/api/portal/approvals/ac",
            headers=p_hdrs,
            json={
                "ac_id": "AC-1",
                "decision": "approved",
                "snapshot_sha256": sha,
                "signature_meaning": "approval",
                "signer_display_name": "伪造的质量总监",
            },
        )
        assert r_spoof.status_code == 200
        assert r_spoof.json()["approval"]["signer_display_name"] == "王真实签署人"

        # 5) [P1] 并发 Go-Live 槽位 `expected_version=0` 强互斥（2 个不同 business 审批人并发抢步，精确 1 胜 1 败）
        from v2.portal import otp as portal_otp

        otp_a = portal_otp.request_otp(
            tmp_path, engagement_id=eid, email="biz1@pharma.example", snapshot_sha256=sha, step="business"
        )
        otp_b = portal_otp.request_otp(
            tmp_path, engagement_id=eid, email="biz2@pharma.example", snapshot_sha256=sha, step="business"
        )

        def _try_gl(args: tuple[str, Any]) -> bool:
            em, issued = args
            try:
                portal_approvals.approve_go_live(
                    tmp_path,
                    engagement_id=eid,
                    actor_email=em,
                    actor_role="client_approver",
                    approval_role="business",
                    snapshot_sha256=sha,
                    decision="approved",
                    otp_challenge_id=issued.challenge_id,
                    otp_code=issued.code,
                    signature_meaning="approval",
                    signer_display_name=em.split("@")[0],
                )
                return True
            except (portal_approvals.ApprovalError, portal_otp.OtpError):
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            gl_wins = sum(1 for ok in pool.map(_try_gl, [("biz1@pharma.example", otp_a), ("biz2@pharma.example", otp_b)]) if ok)
        assert gl_wins == 1
        gl_records = [
            r for r in portal_approvals.list_approvals(tmp_path, eid, kind="go_live", subject_id="go_live")
            if r.snapshot_sha256 == sha and r.step == "business"
        ]
        assert len(gl_records) == 1

        # 6) [P1] Portal save_session 惰性触发过期 TTL 清理
        ha_repo = fde_repo.active_ha_repository(tmp_path)
        assert ha_repo is not None
        ha_repo.put_document(
            "portal_session",
            "ses_expired_gc_probe",
            eid,
            {"session_id": "ses_expired_gc_probe", "token_hash": "h_exp"},
            lookup_hash="h_exp",
            expires_at="2020-01-01T00:00:00+00:00",
        )
        inv2 = portal_auth.issue_invite(
            tmp_path,
            engagement_id=eid,
            email="gc.trigger@pharma.example",
            name="触发者",
            role="client_reviewer",
            created_by="fde@bandi.example",
        )
        assert ha_repo.get_document("portal_session", "ses_expired_gc_probe") is None
        _ = inv2

        # 7) [P1] RFC 9728 配置 BANDI_MCP_RESOURCE_URL 时免疫伪造 Host 头注入
        monkeypatch.setenv("BANDI_MCP_RESOURCE_URL", "https://trusted.bandi.internal/mcp")
        r_meta_host = client.get("/.well-known/oauth-protected-resource", headers={"Host": "evil.attacker.example"})
        assert r_meta_host.status_code == 200
        meta_body = r_meta_host.json()
        assert meta_body["resource"] == "https://trusted.bandi.internal/mcp"
        assert meta_body["resource_documentation"] == "https://trusted.bandi.internal/api/fde/openapi.json"
        r_401_host = client.post(
            "/mcp",
            headers={"Host": "evil.attacker.example"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert r_401_host.status_code == 401
        assert "https://trusted.bandi.internal/.well-known/oauth-protected-resource" in r_401_host.headers.get("www-authenticate", "")
        assert "evil.attacker.example" not in r_401_host.headers.get("www-authenticate", "")

        # 8) [P1] support-bundle 排除业务 events.jsonl 且擦除多行 PEM 私钥正文（Python 回退引擎实测）
        sb_root = tmp_path / "sb_redteam"
        sb_root.mkdir()
        eng_ev = sb_root / "fde" / "engagements" / "e1"
        eng_ev.mkdir(parents=True)
        (eng_ev / "events.jsonl").write_text('{"signer_display_name":"陈机密"}\n', encoding="utf-8")
        pem_b = "-----BEGIN " + "PRIVATE KEY-----"
        pem_e = "-----END " + "PRIVATE KEY-----"
        (sb_root / "diag.log").write_text(
            f"INFO start\n{pem_b}\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC\n{pem_e}\nINFO end\n",
            encoding="utf-8",
        )
        sb_zip = tmp_path / "sb_redteam.zip"
        edge_bridge.build_edge_support_bundle(sb_root, sb_zip, prefer_rust=False)
        with zipfile.ZipFile(sb_zip, "r") as zf:
            znames = set(zf.namelist())
            assert not any("events.jsonl" in n for n in znames)
            ztext = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in znames)
            assert "陈机密" not in ztext
            assert "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC" not in ztext
            assert "INFO end" in ztext
    finally:
        fde_repo.reset_active_repository_cache()

