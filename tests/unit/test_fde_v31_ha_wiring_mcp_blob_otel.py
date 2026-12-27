"""v3.1.0 端到端契约自证：
1. File vs Active-Active HA（6 大核心热状态跨 Pod 零脑裂：store/api/events/browser_auth/portal/worker SSE/governance_tier）；
2. 极薄大文件 BlobStore（Local 路径囚禁 + 零外部依赖 S3 SigV4 签名与防公网/防明文阴性拦截）；
3. 标准受控只读 MCP Streamable HTTP (`POST /mcp` & `DELETE /mcp`) 四重安全闸门正反例；
4. OpenTelemetry GenAI (`gen_ai.*` + `bandi_mcp_*` + `bandi_wasm_*` + `bandi_storage_*`) 低基数 Prometheus `/metrics`；
5. 容器内置 Rust `bandi-edge` 定位与 HA Compose 供应链基线。
"""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from scripts import check_supply_chain
from v2.fde import api as fde_api
from v2.fde import asgi_app as fde_asgi
from v2.fde import blob_store as fde_blob
from v2.fde import browser_auth as fde_bauth
from v2.fde import edge_bridge as fde_edge
from v2.fde import events as fde_events
from v2.fde import governance_tier as fde_tier
from v2.fde import http_app as fde_http_app
from v2.fde import mcp_streamable_http as fde_mcp_http
from v2.fde import otel_genai_metrics
from v2.fde import pg_repository as fde_pg_repo
from v2.fde import portal_events as fde_portal_events
from v2.fde import repository as fde_repo
from v2.fde import store as fde_store
from v2.fde import worker_runtime as fde_wr
from v2.fde.models import ARD, AcceptanceCriterion, Engagement, Evidence, GoLivePacket
from v2.fde.team_auth import ActorContext
from v2.portal import models as portal_models
from v2.portal import store as portal_store


@pytest.fixture(autouse=True)
def _clean_ha_cache_and_metrics(monkeypatch: pytest.MonkeyPatch) -> Any:
    fde_repo.reset_active_repository_cache()
    otel_genai_metrics.METRICS.reset()
    monkeypatch.delenv(fde_pg_repo.STORAGE_BACKEND_ENV, raising=False)
    monkeypatch.delenv(fde_pg_repo.POSTGRES_DSN_ENV, raising=False)
    monkeypatch.delenv(fde_repo.SQLITE_HA_PATH_ENV, raising=False)
    yield
    fde_repo.reset_active_repository_cache()


def _sample_engagement(eid: str = "eng-v31") -> Engagement:
    return Engagement(
        tenant_id="tenant-acme",
        engagement_id=eid,
        customer="ACME Pharma",
        title="GxP Intake Pipeline",
        stage="discovery",
        data_level="L2",
    )


def _sample_ard(eid: str = "eng-v31") -> ARD:
    return ARD(
        engagement_id=eid,
        version=1,
        problem="自动化文档解析与证据留痕",
        scope="只读目录挂载与脱敏校验",
        non_goals=("不写客户生产库",),
        acceptance=(
            AcceptanceCriterion(
                ac_id="AC-01",
                statement="完成零 PII 脱敏校验",
                verification="pytest",
            ),
        ),
    )


def _make_fde_app(data_dir: Path, token: str) -> fde_http_app.FdeApp:
    app = fde_http_app.FdeApp(data_dir=data_dir, require_read_auth=True)
    app._token = token
    return app


# ================================================================ 1. File vs Active-Active HA 双后端同测 + 跨 Pod 零脑裂


@pytest.mark.parametrize("backend", ["file", "sqlite_ha"])
def test_dual_backend_parity_six_hot_state_domains(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
) -> None:
    """同一套核心业务行为在 file 与关系型 Active-Active 模式下结果完全等价。"""
    data_dir = tmp_path / f"pod_{backend}"
    data_dir.mkdir(parents=True, exist_ok=True)
    if backend == "sqlite_ha":
        shared_db = tmp_path / "shared_ha.sqlite3"
        monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
        monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(shared_db))
    fde_repo.reset_active_repository_cache()

    # 1) store + api（Engagement / ARD / Evidence / Packet / list / detail）
    eng = _sample_engagement("eng-parity")
    fde_store.save_engagement(data_dir, eng)
    assert fde_store.load_engagement(data_dir, "eng-parity").title == "GxP Intake Pipeline"

    ard = _sample_ard("eng-parity")
    fde_store.save_ard(data_dir, ard)
    loaded_ard = fde_store.load_ard(data_dir, "eng-parity", 1)
    assert isinstance(loaded_ard.acceptance, tuple) and loaded_ard.acceptance[0].ac_id == "AC-01"

    ev = Evidence(
        evidence_id="ev-01",
        engagement_id="eng-parity",
        ac_ids=("AC-01",),
        kind="report",
        ref="reports/ev-01.json",
        sha256="a" * 64,
        ard_version=1,
    )
    fde_store.save_evidence(data_dir, ev)
    assert fde_store.load_evidence(data_dir, "eng-parity", "ev-01").ac_ids == ("AC-01",)

    pkt = GoLivePacket(
        engagement_id="eng-parity",
        evidence_ids=("ev-01",),
        status="ready",
    )
    fde_store.save_packet(data_dir, pkt)
    assert fde_store.load_packet(data_dir, "eng-parity").evidence_ids == ("ev-01",)

    listed = fde_api.list_engagements(data_dir, q="GxP")
    assert len(listed) == 1 and listed[0]["engagement_id"] == "eng-parity"
    assert listed[0]["ac_total"] == 1 and listed[0]["ac_covered"] == 1

    detail = fde_api.engagement_detail(data_dir, "eng-parity")
    assert detail["engagement"]["engagement_id"] == "eng-parity"
    assert detail["ard"]["version"] == 1
    assert len(detail["evidence"]) == 1

    # 2) events 哈希链 + 语义校验 + portal_events.select_lifecycle
    r1 = fde_events.append_event(
        data_dir,
        "eng-parity",
        "evidence.recorded",
        {"evidence_id": "ev-chain-1", "ac_ids": ["AC-01"], "kind": "report", "ref": "r.md"},
    )
    assert r1["sequence"] == 1
    with pytest.raises(fde_events.EventError) as dup_exc:
        fde_events.append_event(
            data_dir,
            "eng-parity",
            "evidence.recorded",
            {"evidence_id": "ev-chain-1", "ac_ids": ["AC-01"], "kind": "report", "ref": "r.md"},
        )
    assert dup_exc.value.code == "duplicate_evidence"
    loaded_events = fde_events.load_events(data_dir, "eng-parity")
    assert len(loaded_events) == 1 and fde_events.verify_events(loaded_events, "eng-parity") is True
    lc = fde_portal_events.select_lifecycle(data_dir, "eng-parity", "discovery")
    assert lc["shadow"]["event_log_present"] is True

    # 3) governance_tier（含企图豁免四铁箍 fail-closed 阴性对照）
    assert fde_tier.get_governance_tier(data_dir, "eng-parity")["mode"] == "enterprise_strict"
    t_set = fde_tier.set_governance_tier(data_dir, "eng-parity", "solo_fast", updated_by="lead@bandi.local")
    assert t_set["mode"] == "solo_fast"
    assert fde_tier.get_governance_tier(data_dir, "eng-parity")["mode"] == "solo_fast"
    with pytest.raises(fde_tier.GovernanceTierError) as iron_exc:
        fde_tier.set_governance_tier(
            data_dir,
            "eng-parity",
            "solo_fast",
            updated_by="lead@bandi.local",
            guardrail_overrides={"data_level_fail_closed": False},
        )
    assert iron_exc.value.code == "iron_guardrail_immutable"

    # 4) browser_auth（HttpOnly Cookie 会话、CSRF 轮换、吊销、一次性引导码）
    actor = ActorContext("op-1", "op@bandi.local", "fde_lead", "browser_cookie", ())
    mint = fde_bauth.mint_browser_session(data_dir, actor)
    hdrs = {"Cookie": f"{fde_bauth.FDE_SESSION_COOKIE}={mint.session_token}", fde_bauth.FDE_CSRF_HEADER: mint.csrf_token}
    resolved = fde_bauth.resolve_browser_session(data_dir, hdrs, require_csrf=True)
    assert resolved is not None and resolved.operator_id == "op-1"
    rot = fde_bauth.rotate_browser_csrf(data_dir, {"Cookie": hdrs["Cookie"]})
    assert rot is not None and rot[1] != mint.csrf_token
    assert fde_bauth.revoke_browser_session(data_dir, {"Cookie": hdrs["Cookie"]}) is True
    assert fde_bauth.resolve_browser_session(data_dir, {"Cookie": hdrs["Cookie"]}) is None

    boot_tok = fde_bauth.issue_loopback_bootstrap_token(data_dir)
    boot_mint = fde_bauth.redeem_loopback_bootstrap_token(data_dir, boot_tok)
    assert boot_mint.actor.auth_kind == "loopback_bootstrap"
    with pytest.raises(fde_bauth.BrowserAuthError):
        fde_bauth.redeem_loopback_bootstrap_token(data_dir, boot_tok)

    # 5) portal store（邀请、会话、顺序日志与补写队列）
    inv = portal_models.Invite(
        invite_id="inv-01",
        engagement_id="eng-parity",
        email="client@acme.example",
        name="Alice Sponsor",
        role="client_approver",
        token_hash="h" * 64,
        created_at="2026-12-26T00:00:00+00:00",
        expires_at="2099-01-01T00:00:00+00:00",
    )
    portal_store.save_invite(data_dir, inv)
    found_inv = portal_store.find_invite_by_hash(data_dir, "h" * 64)
    assert found_inv is not None and found_inv.invite_id == "inv-01"

    psess = portal_models.Session(
        session_id="ps-01",
        invite_id="inv-01",
        engagement_id="eng-parity",
        email="client@acme.example",
        name="Alice Sponsor",
        role="client_approver",
        token_hash="s" * 64,
        csrf_token_hash="c" * 64,
        created_at="2026-12-26T00:00:00+00:00",
        last_seen_at="2026-12-26T00:00:00+00:00",
        absolute_expires_at="2099-01-01T00:00:00+00:00",
        idle_expires_at="2099-01-01T00:00:00+00:00",
    )
    portal_store.save_session(data_dir, psess)
    found_sess = portal_store.find_session_by_hash(data_dir, "s" * 64)
    assert found_sess is not None and found_sess.session_id == "ps-01"

    portal_store.append_audit_line(data_dir, {"event_id": "pevt_1", "action": "login"})
    assert "pevt_1" in portal_store.read_event_ids(data_dir)


def test_cross_pod_zero_split_brain_and_cross_pod_sse_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模拟无共享磁盘的双 Pod（pod_a_dir 与 pod_b_dir 完全隔离，仅共享关系型 HA 库）：
    Pod A 写入项目、事件链、浏览器会话、Worker 作业事件，Pod B 零延迟读到并通过 ASGI SSE 推送。
    """
    pod_a = tmp_path / "pod_a_disk"
    pod_b = tmp_path / "pod_b_disk"
    pod_a.mkdir()
    pod_b.mkdir()
    shared_db = tmp_path / "cluster_shared.sqlite3"
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(shared_db))
    fde_repo.reset_active_repository_cache()

    # Pod A 写入项目、事件与浏览器会话（Pod B 本地目录完全为空）
    fde_store.save_engagement(pod_a, _sample_engagement("eng-ha-cross"))
    fde_events.append_event(
        pod_a,
        "eng-ha-cross",
        "evidence.recorded",
        {"evidence_id": "ev-pod-a", "ac_ids": ["AC-01"], "kind": "report", "ref": "a.md"},
    )
    mint_a = fde_bauth.mint_browser_session(
        pod_a,
        ActorContext("op-ha", "ha@bandi.local", "fde_lead", "browser_cookie", ()),
    )

    # Pod B 立即零脑裂可见（无需共享文件卷）
    assert not (pod_b / "fde" / "engagements" / "eng-ha-cross").exists()
    assert fde_store.load_engagement(pod_b, "eng-ha-cross").customer == "ACME Pharma"
    listed_b = fde_api.list_engagements(pod_b)
    assert [row["engagement_id"] for row in listed_b] == ["eng-ha-cross"]
    assert len(fde_events.load_events(pod_b, "eng-ha-cross")) == 1
    actor_on_b = fde_bauth.resolve_browser_session(
        pod_b, {"Cookie": f"{fde_bauth.FDE_SESSION_COOKIE}={mint_a.session_token}"}
    )
    assert actor_on_b is not None and actor_on_b.operator_id == "op-ha"

    # Pod A 写 Worker 作业与步进事件；Pod B 启动 ASGI 并经 SSE 实时推送
    repo = fde_repo.active_ha_repository(pod_a)
    assert repo is not None
    run_id = "acrun_crosspod01"
    repo.put_document(
        "worker_job",
        f"eng-ha-cross:{run_id}",
        "eng-ha-cross",
        {"run_id": run_id, "engagement_id": "eng-ha-cross", "status": "completed", "phase": "completed"},
    )
    repo.append_run_event(
        "eng-ha-cross",
        run_id,
        {"type": "step.progress", "phase": "running", "title": "Pod A 步进事件", "detail": "跨节点验证"},
    )

    app_b = _make_fde_app(pod_b, "tok-pod-b")
    client_b = TestClient(fde_asgi.create_asgi_app(app_b, portal_only=False))
    resp = client_b.get(
        f"/api/fde/engagements/eng-ha-cross/ac-runs/jobs/{run_id}/stream",
        headers={"X-Console-Token": "tok-pod-b"},
    )
    assert resp.status_code == 200
    assert "event: step" in resp.text
    assert "Pod A 步进事件" in resp.text
    assert "event: done" in resp.text


# ================================================================ 2. 极薄 BlobStore（Local + 零依赖 S3 SigV4 正反例）


def test_blob_store_local_and_s3_sigv4_with_negative_controls(tmp_path: Path) -> None:
    local = fde_blob.LocalBlobStore(tmp_path / "blobs")
    meta = local.put_bytes("uploads", "eng-1/sample.bin", b"hello-blob-v31")
    assert meta.size_bytes == 14 and len(meta.sha256) == 64
    assert local.exists("uploads", "eng-1/sample.bin") is True
    assert local.get_bytes("uploads", "eng-1/sample.bin") == b"hello-blob-v31"
    assert local.delete("uploads", "eng-1/sample.bin") is True
    assert local.exists("uploads", "eng-1/sample.bin") is False

    # 阴性对照 1：路径穿越拦截
    with pytest.raises(fde_blob.BlobStoreError) as trav:
        local.put_bytes("uploads", "../escape.bin", b"bad")
    assert trav.value.code == "invalid_key"

    synth_ak = "_".join(("ak", "demo"))
    synth_sk = "_".join(("fixture", "sigv4", "val"))
    # 阴性对照 2：S3 默认拦截未授权公网与明文 http 公网端点
    with pytest.raises(fde_blob.BlobStoreError) as pub_exc:
        fde_blob.S3CompatBlobStore(
            endpoint="https://s3.public.example",
            bucket="bandi-bucket",
            access_key=synth_ak,
            secret_key=synth_sk,
        )
    assert pub_exc.value.code == "public_endpoint_blocked"

    with pytest.raises(fde_blob.BlobStoreError) as http_exc:
        fde_blob.S3CompatBlobStore(
            endpoint="http://s3.public.example",
            bucket="bandi-bucket",
            access_key=synth_ak,
            secret_key=synth_sk,
            allow_public_endpoint=True,
        )
    assert http_exc.value.code == "insecure_endpoint"

    # 离线 S3 SigV4 正常签名 + 往返校验
    captured_reqs: list[tuple[str, str, dict[str, str], bytes]] = []
    mem_objects: dict[str, bytes] = {}

    class _FakeResp:
        def __init__(self, status: int, body: bytes = b"") -> None:
            self.status = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

    def _fake_opener(req: Any, timeout: float = 10.0) -> _FakeResp:
        assert timeout > 0
        m = req.get_method()
        url = req.full_url
        hdrs = {k.lower(): v for k, v in req.header_items()}
        body = bytes(req.data or b"")
        captured_reqs.append((m, url, hdrs, body))
        if m == "PUT":
            mem_objects[url] = body
            return _FakeResp(200)
        if m == "GET":
            return _FakeResp(200, mem_objects[url])
        if m == "HEAD":
            return _FakeResp(200 if url in mem_objects else 404)
        if m == "DELETE":
            mem_objects.pop(url, None)
            return _FakeResp(204)
        return _FakeResp(405)

    priv_ak = "_".join(("ak", "private"))
    priv_sk = "_".join(("fixture", "private", "redacted"))
    s3 = fde_blob.S3CompatBlobStore(
        endpoint="http://127.0.0.1:9000",
        bucket="bandi-gxp",
        access_key=priv_ak,
        secret_key=priv_sk,
        opener=_fake_opener,
    )
    s3_meta = s3.put_bytes("handover", "eng-1/pack.zip", b"PK\x03\x04demo")
    assert s3_meta.backend == "s3" and s3_meta.locator == "s3://bandi-gxp/bandi/handover/eng-1/pack.zip"
    assert s3.exists("handover", "eng-1/pack.zip") is True
    assert s3.get_bytes("handover", "eng-1/pack.zip") == b"PK\x03\x04demo"
    assert s3.delete("handover", "eng-1/pack.zip") is True
    put_hdrs = captured_reqs[0][2]
    assert put_hdrs["authorization"].startswith(f"AWS4-HMAC-SHA256 Credential={priv_ak}/")
    assert "x-amz-content-sha256" in put_hdrs and "x-amz-date" in put_hdrs
    # 态势摘要绝不泄露凭据
    st_json = json.dumps(s3.status())
    assert priv_sk not in st_json and priv_ak not in st_json


# ================================================================ 3. 标准 MCP Streamable HTTP (`POST /mcp`) + 四重安全闸


def test_mcp_streamable_http_protocol_and_four_security_gates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "ws"
    data_dir.mkdir()
    ws_dir.mkdir()
    (ws_dir / "sample.csv").write_text("id,name\n1,alice\n2,bob\n", encoding="utf-8")
    monkeypatch.setenv("BANDI_ALLOWED_WORKSPACES", str(ws_dir))

    fde_store.save_engagement(data_dir, _sample_engagement("eng-mcp"))
    fde_store.save_ard(data_dir, _sample_ard("eng-mcp"))

    app = _make_fde_app(data_dir, "tok-mcp-secret")
    client = TestClient(fde_asgi.create_asgi_app(app, portal_only=False))
    portal_client = TestClient(fde_asgi.create_asgi_app(app, portal_only=True))

    # 安全闸 1：portal_only=True 严格 404
    assert portal_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404

    # 安全闸 2：恶意跨站 Origin 直接 403（防 DNS Rebinding）
    bad_origin = client.post(
        "/mcp",
        headers={"X-Console-Token": "tok-mcp-secret", "Origin": "https://evil.example"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert bad_origin.status_code == 403 and bad_origin.json()["error"]["code"] == "forbidden_origin"

    # 安全闸 3：未鉴权直接 401
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).status_code == 401

    # 正常握手 + tools/list + tools/call
    hdrs = {"X-Console-Token": "tok-mcp-secret", "Origin": "http://127.0.0.1:5173"}
    init_r = client.post("/mcp", headers=hdrs, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_r.status_code == 200
    sid = init_r.headers.get(fde_mcp_http.MCP_SESSION_HEADER)
    assert sid and sid.startswith("mcp_")
    assert init_r.json()["result"]["protocolVersion"] == fde_mcp_http.MCP_PROTOCOL_VERSION

    hdrs_sess = {**hdrs, fde_mcp_http.MCP_SESSION_HEADER: sid}
    assert client.post("/mcp", headers=hdrs_sess, json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert client.post("/mcp", headers=hdrs_sess, json={"jsonrpc": "2.0", "id": 2, "method": "ping"}).json()["result"] == {}

    list_r = client.post("/mcp", headers=hdrs_sess, json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = list_r.json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"bandi_engagement_health_summary", "edge_pii_csv_scan", "wasm_sandbox_exec"} <= names
    assert all(t["annotations"]["destructiveHint"] is False for t in tools)
    assert all(
        t["annotations"]["readOnlyHint"] is (t["name"] != "bandi_propose_delivery_action")
        for t in tools
    )

    health_r = client.post(
        "/mcp",
        headers=hdrs_sess,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "bandi_engagement_health_summary", "arguments": {"engagement_id": "eng-mcp"}},
        },
    )
    assert health_r.status_code == 200
    h_res = health_r.json()["result"]
    assert h_res["isError"] is False
    assert h_res["structuredContent"]["engagement_id"] == "eng-mcp"
    assert h_res["structuredContent"]["ac_total"] == 1

    csv_r = client.post(
        "/mcp",
        headers=hdrs_sess,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "edge_pii_csv_scan",
                "arguments": {
                    "engagement_id": "eng-mcp",
                    "workspace_dir": str(ws_dir),
                    "rel_path": "sample.csv",
                    "mode": "csv",
                },
            },
        },
    )
    assert csv_r.status_code == 200 and csv_r.json()["result"]["isError"] is False

    # 安全闸 4：未知/写工具被拒绝 (-32601)
    write_r = client.post(
        "/mcp",
        headers=hdrs_sess,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "delete_engagement", "arguments": {"engagement_id": "eng-mcp"}},
        },
    )
    assert write_r.json()["error"]["code"] == -32601

    # DELETE /mcp 销毁会话后旧 Session ID 失效
    assert client.delete("/mcp", headers=hdrs_sess).status_code == 204
    after_del = client.post("/mcp", headers=hdrs_sess, json={"jsonrpc": "2.0", "id": 7, "method": "ping"})
    assert after_del.status_code == 404


# ================================================================ 4. OpenTelemetry GenAI 低基数 /metrics + 隐私阴性对照


def test_otel_genai_metrics_exposed_on_prometheus_endpoint_and_no_pii_leak(tmp_path: Path) -> None:
    data_dir = tmp_path / "metrics_data"
    data_dir.mkdir()
    otel_genai_metrics.METRICS.record_genai_operation(
        system="local_vllm",
        operation="chat",
        status="ok",
        duration_s=0.42,
        input_tokens=120,
        output_tokens=45,
    )
    otel_genai_metrics.METRICS.record_wasm_execution(status="ok", fuel_consumed=350, duration_s=0.015)
    # 故意喂入高基数/带 PII 的脏输入：必须被规范化或降级，绝不泄露原文
    otel_genai_metrics.METRICS.record_genai_operation(
        system="secret-customer@corp.com/C:\\Users\\boss",
        operation="DROP TABLE users",
        status="custom_stack_trace",
        duration_s=0.05,
    )

    app = _make_fde_app(data_dir, "tok-metrics")
    client = TestClient(fde_asgi.create_asgi_app(app, portal_only=False))
    resp = client.get("/metrics", headers={"X-Console-Token": "tok-metrics"})
    assert resp.status_code == 200
    body = resp.text
    assert 'bandi_otel_genai_info{semconv="otel-genai/1.28",capture_content="NO_CONTENT"} 1' in body
    assert 'gen_ai_client_operations_total{gen_ai_system="local_vllm",gen_ai_operation_name="chat",status="ok"} 1' in body
    assert 'gen_ai_client_token_usage_total{gen_ai_system="local_vllm",gen_ai_operation_name="chat",gen_ai_token_type="input"} 120' in body
    assert "bandi_wasm_sandbox_fuel_consumed_total 350" in body
    assert "DROP TABLE" not in body
    assert "C:\\Users" not in body
    assert "@" not in body


# ================================================================ 5. 容器内置 bandi-edge 与供应链基线


def test_v31_dockerfile_ha_compose_and_supply_chain_baseline() -> None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    report = check_supply_chain.run_supply_chain_audit(repo_root)
    assert report["ok"] is True and report["passed"] == report["total"] == 5

    df = (repo_root / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "AS rust-builder" in df and "/app/bin/bandi-edge" in df and "BANDI_EDGE_BIN=/app/bin/bandi-edge" in df

    ha_compose = (repo_root / "deploy" / "docker-compose.ha.yml").read_text(encoding="utf-8")
    assert "bandi-postgres:" in ha_compose and "BANDI_STORAGE_BACKEND: \"postgres\"" in ha_compose
    assert "profiles: [\"docling\"]" in ha_compose and "profiles: [\"observability\"]" in ha_compose
    assert (repo_root / "deploy" / "prometheus.yml").is_file()

    # HA 状态接口返回全量热状态接线与 BlobStore/OTel 摘要
    st = fde_repo.storage_backend_status(repo_root / "var")
    assert "v2.fde.events" in st["wired_modules"]
    assert "blob_store" in st and "otel_genai" in st
