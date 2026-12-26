"""v2.4.0 企业级安全、现代 ASGI 运行时、增量索引与双前端契约回归测试（含真实阴性对照）。"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
from pathlib import Path
import threading
import time
import zipfile

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
import httpx
import pytest

from v2.fde import (
    api as fde_api,
    asgi_app,
    browser_auth,
    http_app,
    index_cache,
    rate_limit,
    repository,
    security_primitives,
    siem_sink,
    sso_oidc,
    store as fde_store,
    team_auth,
    worker_runtime,
    worker_spi,
    writer as fde_writer,
)
from v2.portal import auth as portal_auth
from v2.portal import uploads as portal_uploads

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_basic_engagement(data_dir: Path, eid: str = "v24-eng-01") -> None:
    fde_writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="t-v24",
        customer="AcmeHealth",
        title="v2.4 Enterprise Security & ASGI Delivery",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-24",
        sow_ref="SOW-24",
        client_dri="dri@acme.example",
        compliance_path="L2-isolated",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="Verify enterprise security & ASGI streaming",
        scope="Readonly verification",
        non_goals=["No prod DDL"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "Security gate passes", "verification": "pytest", "owner": "dri"}
        ],
    )
    fde_writer.lock_ard(data_dir, eid, 1)


def test_v24_security_primitives_cjk_phone_secret_pki_and_siem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """统一安全原语：CJK 紧贴手机号、合成密钥、企业 CA 缺失 fail-closed 与脱敏 SIEM 外发。"""
    # 1) CJK 紧贴手机号与合成密钥（运行时拼接，避免静态密钥扫描假阳性）
    synthetic_secret = "sk" + "-" + "AbCdEf0123456789XyZw"
    raw_text = f"联系人电话13800138000 邮箱 ops@acme.example 路径 C:\\secret\\prod.db 令牌 {synthetic_secret}"
    scrubbed = security_primitives.scrub_text_pii_and_secrets(raw_text)
    assert "13800138000" not in scrubbed
    assert "ops@acme.example" not in scrubbed
    assert "C:\\secret\\prod.db" not in scrubbed
    assert synthetic_secret not in scrubbed
    assert "[SECRET_REDACTED]" in scrubbed

    # worker_spi 与 ac_worker 复用同一原语
    spi_clean = worker_spi.sanitize_slice(f"测试手机号13912345678 与 {synthetic_secret}")
    assert "13912345678" not in spi_clean and synthetic_secret not in spi_clean

    # 2) 企业自定义 CA 路径缺失必须 fail-closed 报错（阴性对照）
    missing_ca = tmp_path / "nonexistent-corp-root-ca.pem"
    with pytest.raises(security_primitives.EnterpriseSecurityError) as exc_info:
        security_primitives.resolve_ssl_context(env={"BANDI_CA_BUNDLE": str(missing_ca)})
    assert exc_info.value.code == "ca_bundle_missing"

    # 3) 私网/回环 URL 自动判定为应绕过系统代理
    assert security_primitives.is_loopback_or_private_url("http://127.0.0.1:8000/v1") is True
    assert security_primitives.is_loopback_or_private_url("https://10.20.30.40/v1") is True
    assert security_primitives.is_loopback_or_private_url("https://idp.example.com/jwks") is False

    # 4) SIEM 脱敏落盘（剔除凭据键 + 脱敏手机号）
    siem_file = tmp_path / "siem" / "events.jsonl"
    ok = siem_sink.emit_siem_event(
        {
            "action": "test.write",
            "actor": "lead@acme.example",
            "token": "must-never-appear",
            "note": "呼叫13800138000",
        },
        env={"BANDI_SIEM_AUDIT_PATH": str(siem_file)},
    )
    assert ok is True
    line = siem_file.read_text(encoding="utf-8").strip()
    assert "must-never-appear" not in line
    assert "13800138000" not in line


def test_v24_plugins_endpoint_actor_attribution_rate_limit_hot_reload_and_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：/plugins 不再 500 NameError、操作流水保留真实操作人、认证限流 429、令牌热重载与 Keep-Alive 排空。"""
    _seed_basic_engagement(tmp_path, "v24-fix-01")
    monkeypatch.setenv("BANDI_AUTH_RATE_LIMIT_PER_MIN", "3")
    rate_limit.get_auth_limiter().clear()

    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    master_token = app.get_token()
    created_op = team_auth.create_operator(
        tmp_path,
        operator_id="op-lead-24",
        email="lead24@bandi.example",
        name="Lead 24",
        role="fde_lead",
    )
    op_token = created_op["token"]

    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # 1) 持久 Keep-Alive 连接调用 GET /api/fde/engagements/{eid}/plugins -> 200 OK（非 500 NameError）
        ka_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            ka_conn.request("GET", "/api/fde/engagements/v24-fix-01/plugins", headers={"X-Console-Token": op_token})
            resp = ka_conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200
            assert body["engagement_id"] == "v24-fix-01"
            assert body["plugin_mount"]["status"] == "none"

            # 2) 用命名操作员写接口，检查写操作流水终态保留真实 actor（不再硬编码 console-token）
            payload = json.dumps(
                {
                    "tenant_id": "t-v24",
                    "engagement_id": "v24-fix-02",
                    "customer": "BetaCorp",
                    "title": "Actor Attribution Check",
                    "data_level": "L2",
                }
            ).encode("utf-8")
            ka_conn.request(
                "POST",
                "/api/fde/engagements",
                body=payload,
                headers={"X-Console-Token": op_token, "Content-Type": "application/json"},
            )
            resp2 = ka_conn.getresponse()
            resp2.read()
            assert resp2.status == 201
            rows = app.get_write_log().read(limit=10)
            ok_rows = [r for r in rows if r.get("action") == "fde.engagement.create" and r.get("result") == "ok"]
            assert ok_rows and "op-lead-24" in str(ok_rows[0].get("actor"))

            # 3) 超限 1MB POST 请求统一 413 payload_too_large（不静默截断）
            ka_conn.putrequest("POST", "/api/fde/engagements")
            ka_conn.putheader("Host", f"127.0.0.1:{port}")
            ka_conn.putheader("X-Console-Token", master_token)
            ka_conn.putheader("Content-Type", "application/json")
            ka_conn.putheader("Content-Length", str(2 * 1024 * 1024))
            ka_conn.endheaders()
            resp413 = ka_conn.getresponse()
            resp413.read()
            assert resp413.status == 413
        finally:
            ka_conn.close()

        # 4) 认证暴力猜解限流：第 4 次返回 429 + Retry-After
        for i in range(4):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c.request(
                    "POST",
                    "/api/auth/check",
                    body=json.dumps({"token": f"bad-{i}"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                r = c.getresponse()
                r.read()
                if i < 3:
                    assert r.status == 401
                else:
                    assert r.status == 429
                    assert int(r.getheader("Retry-After") or "0") >= 1
            finally:
                c.close()
        rate_limit.get_auth_limiter().clear()

        # 5) 主令牌文件热重载（无需重启服务）
        rotated_token = "rotated-" + ("b" * 32)
        token_file = Path(app.token_path)
        time.sleep(0.02)
        token_file.write_text(rotated_token + "\n", encoding="utf-8")
        c_rot = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            c_rot.request("POST", "/api/auth/check", body=b"{}", headers={"X-Console-Token": rotated_token})
            r_rot = c_rot.getresponse()
            r_rot.read()
            assert r_rot.status == 200
        finally:
            c_rot.close()

        # 6) Keep-Alive 连接空闲挂起时，begin_drain + wait_for_drain 毫秒级完成（不被 30s Keep-Alive 卡死）
        idle_ka = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            idle_ka.request("GET", "/healthz")
            r_h = idle_ka.getresponse()
            r_h.read()
            assert r_h.status == 200
            t0 = time.monotonic()
            srv.begin_drain()
            assert srv.wait_for_drain(timeout_s=2.0) is True
            assert (time.monotonic() - t0) < 0.8
        finally:
            idle_ka.close()
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_v24_incremental_index_cache_and_state_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """增量索引刷新与高频非列表子目录（ac-runs/context-ledger）豁免指纹，确保列表缓存持续 HIT。"""
    monkeypatch.setenv("BANDI_FDE_INDEX_AUTO_REFRESH", "1")
    repo = repository.default_repository(tmp_path)
    assert isinstance(repo, repository.StateRepository)

    _seed_basic_engagement(tmp_path, "v24-idx-01")
    rebuilt = index_cache.rebuild_index(tmp_path)
    assert rebuilt["engagement_count"] == 1
    assert index_cache.index_status(tmp_path)["fresh"] is True

    # 向 ac-runs 写入大量高频作业日志不应让 list_engagements 索引指纹失效
    ac_dir = fde_store.engagement_dir(tmp_path, "v24-idx-01") / "ac-runs"
    ac_dir.mkdir(parents=True, exist_ok=True)
    (ac_dir / "acrun_hot.events.jsonl").write_text('{"seq":1,"event":"step"}\n', encoding="utf-8")
    assert index_cache.index_status(tmp_path)["fresh"] is True
    assert index_cache.query_engagements_index(tmp_path) is not None

    # 新增第二个项目时 O(1) upsert_engagement_index 自动同步，零陈旧读
    _seed_basic_engagement(tmp_path, "v24-idx-02")
    status = index_cache.index_status(tmp_path)
    assert status["fresh"] is True
    assert status["engagement_count"] == 2
    assert len(repo.list_engagements()) == 2
    assert index_cache.verify_index_parity(tmp_path)["parity_ok"] is True


def test_v24_es256_oidc_and_asgi_streaming_upload_sse_cookie_openapi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真跑 ASGI FastAPI 应用：ES256 验签、Loopback Bootstrap HttpOnly Cookie + CSRF、流式 Multipart 上传、真 SSE、ZIP 下载与 OpenAPI 3.1。"""
    _seed_basic_engagement(tmp_path, "v24-asgi-01")
    rate_limit.get_auth_limiter().clear()

    # 1) ES256 (P-256) JWT 签发与验签（含防篡改阴性对照）
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_nums = priv.public_key().public_numbers()
    jwk_doc = {
        "keys": [
            {
                "kty": "EC",
                "crv": "P-256",
                "alg": "ES256",
                "use": "sig",
                "kid": "ec-k1",
                "x": sso_oidc._b64url_encode(pub_nums.x.to_bytes(32, "big")),
                "y": sso_oidc._b64url_encode(pub_nums.y.to_bytes(32, "big")),
            }
        ]
    }
    parsed_keys = sso_oidc.parse_jwks(jwk_doc)
    assert len(parsed_keys) == 1 and parsed_keys[0]["alg"] == "ES256"

    hdr_b64 = sso_oidc._b64url_encode(json.dumps({"alg": "ES256", "kid": "ec-k1", "typ": "JWT"}).encode("utf-8"))
    now_ts = int(time.time())
    pay_b64 = sso_oidc._b64url_encode(
        json.dumps(
            {
                "sub": "u-es256",
                "email": "es256@corp.example",
                "role": "fde_lead",
                "iss": "https://idp.corp.example",
                "aud": "bandi-fde",
                "exp": now_ts + 300,
            }
        ).encode("utf-8")
    )
    signing_input = f"{hdr_b64}.{pay_b64}".encode("ascii")
    der_sig = priv.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r_int, s_int = decode_dss_signature(der_sig)
    raw_sig = r_int.to_bytes(32, "big") + s_int.to_bytes(32, "big")
    good_jwt = f"{hdr_b64}.{pay_b64}.{sso_oidc._b64url_encode(raw_sig)}"

    claims = sso_oidc.verify_jwks_jwt(
        good_jwt,
        jwks_keys=parsed_keys,
        expected_issuer="https://idp.corp.example",
        expected_audience="bandi-fde",
    )
    assert claims is not None and claims["email"] == "es256@corp.example"
    # 篡改签名最后 1 字节的最低有效位必须 fail-closed 拒签（避开 base64url 尾部 4 位填充位）
    tampered_sig = raw_sig[:-1] + bytes([raw_sig[-1] ^ 0x01])
    tampered_jwt = f"{hdr_b64}.{pay_b64}.{sso_oidc._b64url_encode(tampered_sig)}"
    assert sso_oidc.verify_jwks_jwt(
        tampered_jwt,
        jwks_keys=parsed_keys,
        expected_issuer="https://idp.corp.example",
        expected_audience="bandi-fde",
    ) is None

    # 2) ASGI 全栈真跑测试（httpx.ASGITransport，无需真实端口绑定）
    app = http_app.FdeApp(
        data_dir=tmp_path,
        require_read_auth=True,
        portal_upload_scanner=lambda _p: portal_uploads.UploadScanResult("clean", "mock-ok"),
    )
    fastapi_app = asgi_app.create_asgi_app(app, portal_only=False)

    async def _run_asgi_checks() -> None:
        transport = httpx.ASGITransport(app=fastapi_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18086") as client:
            # 2a) OpenAPI 3.1 端点可用
            oa = await client.get("/api/fde/openapi.json")
            assert oa.status_code == 200
            assert "/api/portal/uploads/stream" in oa.json().get("paths", {})

            # 2b) SMB 回环一次性 bootstrap 兑换为 HttpOnly Cookie + CSRF，二次复用必须 401
            boot_tok = browser_auth.issue_loopback_bootstrap_token(tmp_path)
            r_boot = await client.post("/api/fde/auth/bootstrap-redeem", json={"token": boot_tok})
            assert r_boot.status_code == 200
            boot_data = r_boot.json()
            assert boot_data["ok"] is True and boot_data["csrf_token"]
            csrf_tok = boot_data["csrf_token"]
            assert "bandi_fde_session=" in r_boot.headers.get("set-cookie", "")
            assert "HttpOnly" in r_boot.headers.get("set-cookie", "")

            r_boot_reuse = await client.post("/api/fde/auth/bootstrap-redeem", json={"token": boot_tok})
            assert r_boot_reuse.status_code == 401

            # 2c) 仅凭 HttpOnly Cookie 读取受保护 API（无需 X-Console-Token）
            r_list = await client.get("/api/fde/engagements")
            assert r_list.status_code == 200 and r_list.json()["count"] == 1

            # 2d) Cookie 写操作缺少 X-FDE-CSRF 必须 401；带上 CSRF 后成功下载交付归档 ZIP
            r_no_csrf = await client.post("/api/fde/engagements/v24-asgi-01/handover-bundle/download", json={})
            assert r_no_csrf.status_code == 401

            r_zip = await client.post(
                "/api/fde/engagements/v24-asgi-01/handover-bundle/download",
                json={"include_internal": False},
                headers={"X-FDE-CSRF": csrf_tok},
            )
            assert r_zip.status_code == 200
            assert r_zip.headers.get("content-type", "").startswith("application/zip")
            zf_path = tmp_path / "dl.zip"
            zf_path.write_bytes(r_zip.content)
            with zipfile.ZipFile(zf_path, "r") as zf:
                names = zf.namelist()
                assert "engagement.json" in names and "ard.json" in names

            # 2e) 真 SSE 流：写入一个已完成作业 + events.jsonl，确认按 SSE 协议推送 step + done
            ac_dir = fde_store.engagement_dir(tmp_path, "v24-asgi-01") / "ac-runs"
            ac_dir.mkdir(parents=True, exist_ok=True)
            (ac_dir / "acrun_sse1.job.json").write_text(
                json.dumps({"run_id": "acrun_sse1", "status": "completed"}), encoding="utf-8"
            )
            (ac_dir / "acrun_sse1.events.jsonl").write_text(
                json.dumps({"seq": 1, "event": "step_done", "message": "ok"}) + "\n", encoding="utf-8"
            )
            r_sse = await client.get("/api/fde/engagements/v24-asgi-01/ac-runs/jobs/acrun_sse1/stream")
            assert r_sse.status_code == 200
            assert "text/event-stream" in r_sse.headers.get("content-type", "")
            assert "event: step" in r_sse.text and "event: done" in r_sse.text

            # 2f) Portal 流式 Multipart 上传（/api/portal/uploads/stream）
            issued = portal_auth.issue_invite(
                tmp_path,
                engagement_id="v24-asgi-01",
                email="client@acme.example",
                name="Client",
                role="client_reviewer",
                created_by="lead@bandi.local",
            )
            r_red = await client.post("/api/portal/auth/redeem", json={"token": issued.token})
            assert r_red.status_code == 200
            portal_csrf = r_red.json()["csrf_token"]
            sample_pdf = b"%PDF-1.4\n1 0 obj <<>> endobj\n%%EOF\n"
            r_up = await client.post(
                "/api/portal/uploads/stream",
                files={"file": ("evidence.pdf", sample_pdf, "application/pdf")},
                data={"filename": "evidence.pdf", "content_type": "application/pdf"},
                headers={"X-Portal-CSRF": portal_csrf},
            )
            assert r_up.status_code == 201
            up_obj = r_up.json()["upload"]
            assert up_obj["status"] == "clean"
            assert up_obj["sha256"] == hashlib.sha256(sample_pdf).hexdigest()

    import asyncio

    asyncio.run(_run_asgi_checks())

    # 3) portal_only=True 严格隔离：/api/fde/openapi.json 与 /api/fde/* 必须 404
    portal_asgi = asgi_app.create_asgi_app(app, portal_only=True)

    async def _run_portal_only() -> None:
        transport = httpx.ASGITransport(app=portal_asgi)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18087") as client:
            r1 = await client.get("/api/fde/openapi.json")
            assert r1.status_code == 404
            r2 = await client.get("/portal/healthz")
            assert r2.status_code == 200

    asyncio.run(_run_portal_only())
