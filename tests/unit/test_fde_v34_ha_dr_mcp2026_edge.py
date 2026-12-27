"""v3.4.0 后端核心与边缘单二进制回归测试（零外部客户数据）。

覆盖：
1. HA 流式逻辑备份（bandi_ha_logical_backup/2.0）+ 易失会话命名空间剔除 + 沙箱恢复演练 + 篡改阴性对照；
2. 异步非阻塞 SIEM Webhook 队列（黑洞超时绝不阻塞主调用 + 指标计数 + 凭据/PII 脱敏）；
3. MCP 2026 双模无状态核心 + Mcp-Method/Mcp-Name 走私拦截 + RFC 8707 aud 校验 + 受 PEP 门控 Elicitation 零写提案；
4. Rust bandi-edge v2.2.0 HMAC-SHA256 诊断包签名 + verify-backup + scan-log + HTTP 接口安全边界（防任意环境变量名 oracle）；
5. scripts/bandi.py 统一小微/企业入口（solo dry-run、doctor、backup --drill、verify）。
"""

from __future__ import annotations

import base64
from contextlib import suppress
import hmac
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
import zipfile

from fastapi.testclient import TestClient
import pytest

from v2.fde import airgap_ops
from v2.fde import asgi_app
from v2.fde import edge_bridge
from v2.fde import events as fde_events
from v2.fde import http_app
from v2.fde import mcp_streamable_http as fde_mcp_http
from v2.fde import otel_genai_metrics
from v2.fde import pg_repository as fde_pg_repo
from v2.fde import repository as fde_repo
from v2.fde import siem_sink
from v2.fde import sso_oidc
from v2.fde import writer as fde_writer


def _seed_ha_engagement(data_dir: Path, eid: str) -> None:
    fde_writer.create_engagement(
        data_dir,
        tenant_id="tenant-v34",
        engagement_id=eid,
        customer="合成药企客户",
        title="v3.4 HA 灾备与 MCP 2026 测试",
        data_level="L2",
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="建立多副本高可用与灾备恢复能力",
        scope="核心质检与逻辑灾备",
        non_goals=["不接外部公网"],
        acceptance=[
            {
                "ac_id": "AC-1",
                "statement": "灾备演练通过",
                "verification": "offline_drill",
                "owner": "fde-qa",
                "csa_risk_tier": "direct_gxp_high",
            }
        ],
    )


def test_ha_streaming_logical_backup_restore_drill_and_tamper_negative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HA 模式下流式逻辑快照导出 4 张核心表，排除易失会话，沙箱可完整恢复且篡改行必 fail-closed。"""
    db_file = tmp_path / "ha_state.sqlite3"
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(db_file))
    fde_repo.reset_active_repository_cache()

    try:
        data_dir = tmp_path / "pod_data"
        data_dir.mkdir()
        _seed_ha_engagement(data_dir, "eng-v34-dr")
        fde_events.append_event(
            data_dir,
            "eng-v34-dr",
            "decision.recorded",
            {"decision": "continue", "reason": "允许进入灾备演练", "owner": "qa@pharma.example"},
            actor="qa@pharma.example",
        )
        fde_events.append_event(
            data_dir,
            "eng-v34-dr",
            "decision.recorded",
            {"decision": "adjust", "reason": "微调演练参数", "owner": "qa@pharma.example"},
            actor="qa@pharma.example",
        )

        repo = fde_repo.active_ha_repository(data_dir)
        assert repo is not None
        # 写入一条易失会话（绝不可进入离线逻辑备份 ZIP）
        repo.put_document("browser_session", "sess-live-secret", "__auth__", {"secret_marker": "live-session-no-export"})
        repo.enqueue_job(
            "eng-v34-dr",
            "drill",
            {"kind": "drill"},
            job_id="job-dr-001",
        )
        repo.append_run_event("eng-v34-dr", "run-dr-1", {"step": "ok", "seq_note": "clean"})

        out_zip = tmp_path / "ha_backup_v2.zip"
        bk = airgap_ops.create_data_backup(data_dir, out_zip)
        assert bk["format_version"] == 2
        assert bk["schema_version"] == airgap_ops.HA_LOGICAL_BACKUP_SCHEMA
        assert bk["table_counts"]["bandi_kv_documents"] >= 2
        assert bk["table_counts"]["bandi_event_chain"] >= 2
        assert bk["table_counts"]["bandi_distributed_jobs"] == 1
        assert bk["table_counts"]["bandi_run_events"] == 1

        # 断言易失会话绝未落入备份 ZIP
        with zipfile.ZipFile(out_zip, "r") as zf:
            kv_raw = zf.read("ha_logical/bandi_kv_documents.jsonl").decode("utf-8")
            assert "live-session-no-export" not in kv_raw
            assert "browser_session" not in kv_raw

        # 沙箱恢复演练必须全绿
        drill = airgap_ops.verify_and_restore_drill(out_zip, tmp_path / "sandbox_ok")
        assert drill["drill_passed"] is True
        assert drill["format_version"] == 2
        assert "eng-v34-dr" in drill["restored_engagements"]
        assert drill["corrupt_items"] == []

        # Rust bandi-edge verify-backup 离线验真（在 target/ 之外只读完全可用）
        ver = edge_bridge.verify_backup_archive(out_zip)
        assert ver["ok"] is True
        assert ver["format_version"] == 2
        assert ver["events_verified"] >= 2

        # 阴性对照：篡改 kv JSONL 内 payload_json 并重签 manifest -> 沙箱演练与 Rust 验真均必须失败
        tampered_zip = tmp_path / "ha_backup_tampered.zip"
        with zipfile.ZipFile(out_zip, "r") as src_zf:
            members = {n: src_zf.read(n) for n in src_zf.namelist()}
        manifest = json.loads(members[airgap_ops.BACKUP_MANIFEST].decode("utf-8"))
        lines = members["ha_logical/bandi_kv_documents.jsonl"].decode("utf-8").splitlines()
        first_obj = json.loads(lines[0])
        first_obj["payload_json"] = first_obj["payload_json"].replace("合成药企客户", "被篡改客户")
        if "被篡改客户" not in first_obj["payload_json"]:
            first_obj["payload_json"] = '{"tampered":true}'
        lines[0] = json.dumps(first_obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        new_kv_bytes = ("\n".join(lines) + "\n").encode("utf-8")
        members["ha_logical/bandi_kv_documents.jsonl"] = new_kv_bytes
        manifest["files"]["ha_logical/bandi_kv_documents.jsonl"] = {
            "sha256": hashlib.sha256(new_kv_bytes).hexdigest(),
            "bytes": len(new_kv_bytes),
        }
        manifest["bundle_sha256"] = hashlib.sha256(
            json.dumps(manifest["files"], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        members[airgap_ops.BACKUP_MANIFEST] = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
        with zipfile.ZipFile(tampered_zip, "w", compression=zipfile.ZIP_DEFLATED) as dst_zf:
            for k, v in members.items():
                dst_zf.writestr(k, v)

        bad_drill = airgap_ops.verify_and_restore_drill(tampered_zip, tmp_path / "sandbox_bad")
        assert bad_drill["drill_passed"] is False
        assert bad_drill["corrupt_items"]
        bad_ver = edge_bridge.verify_backup_archive(tampered_zip)
        assert bad_ver["ok"] is False
    finally:
        fde_repo.reset_active_repository_cache()


def test_async_siem_webhook_non_blocking_under_slow_endpoint() -> None:
    """异步 SIEM Webhook 面对慢/黑洞接收端绝不阻塞主调用线程，并正确记录指标与脱敏载荷。"""
    received: list[dict[str, Any]] = []

    class _SlowReceiver(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            time.sleep(0.15)
            received.append(json.loads(raw))
            self.send_response(200)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowReceiver)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        siem_sink._DISPATCHER.reset_for_tests()
        t0 = time.monotonic()
        ok = siem_sink.emit_siem_event(
            {"action": "v34.siem.test", "token": "must-strip", "note": "电话13800138000"},
            env={"BANDI_SIEM_WEBHOOK_URL": f"http://127.0.0.1:{port}/ingest", "BANDI_SIEM_ASYNC": "1"},
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert ok is True
        # 异步入队必须瞬间返回（远小于服务端 150ms 延迟）
        assert elapsed_ms < 80.0
        assert siem_sink.flush_siem_queue(timeout_s=3.0) is True
        assert len(received) == 1
        assert "token" not in received[0]
        assert "13800138000" not in str(received[0])
        metrics = siem_sink.siem_queue_metrics()
        assert metrics["delivered"] >= 1
        prom_text = otel_genai_metrics.METRICS.render_prometheus()
        assert "bandi_siem_webhook_events_total" in prom_text
    finally:
        srv.shutdown()
        srv.server_close()


def test_mcp_2026_stateless_header_guard_aud_and_pep_elicitation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP 2026 无状态直调、防路由头走私、RFC 8707 aud 拒绝错误受众与受 PEP 门控 Elicitation 零写验证。"""
    _seed_ha_engagement(tmp_path, "eng-mcp26")
    tok_path = tmp_path / "console" / "token"
    tok_path.parent.mkdir(parents=True, exist_ok=True)
    tok_path.write_text("tok-mcp26-master", encoding="utf-8")

    # 配置 HS256 OIDC + RFC 8707 Resource URL 验证受众硬闸
    hs_secret = "unit-test-hs256-secret-key-for-aud-check-32b"
    monkeypatch.setenv("BANDI_SSO_MODE", "oidc_hs256")
    monkeypatch.setenv("BANDI_SSO_HS256_SECRET", hs_secret)
    monkeypatch.setenv("BANDI_SSO_ISSUER", "https://idp.pharma.example")
    monkeypatch.setenv("BANDI_SSO_AUDIENCE", "bandi-fde-console")
    monkeypatch.setenv(fde_mcp_http.MCP_RESOURCE_URL_ENV, "https://bandi.pharma.example/mcp")

    app = http_app.FdeApp(data_dir=tmp_path, token_path=tok_path, require_read_auth=True)
    client = TestClient(asgi_app.create_asgi_app(app, portal_only=False))

    # 1) RFC 9728 发现元数据声明 stateless_core & elicitation_supported
    meta = client.get("/.well-known/oauth-protected-resource").json()
    assert meta["stateless_core"] is True
    assert meta["elicitation_supported"] is True
    assert "2026-07-28" in meta["supported_protocol_versions"]

    # 2) 无状态直调（不带 Mcp-Session-Id，直接 tools/call）成功并返回路由头
    hdrs = {
        "X-Console-Token": "tok-mcp26-master",
        "Mcp-Method": "tools/call",
        "Mcp-Name": "bandi_engagement_health_summary",
    }
    r_stateless = client.post(
        "/mcp",
        headers=hdrs,
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "bandi_engagement_health_summary", "arguments": {"engagement_id": "eng-mcp26"}},
        },
    )
    assert r_stateless.status_code == 200
    assert r_stateless.headers.get("X-Bandi-Mcp-Mode") == "stateless"
    assert r_stateless.headers.get("Mcp-Method") == "tools/call"
    assert r_stateless.headers.get("Mcp-Name") == "bandi_engagement_health_summary"
    assert r_stateless.json()["result"]["structuredContent"]["engagement_id"] == "eng-mcp26"

    # 3) 阴性对照：路由头走私（声称 tools/list 实际发 tools/call）必须 400 拦截
    r_smuggle = client.post(
        "/mcp",
        headers={"X-Console-Token": "tok-mcp26-master", "Mcp-Method": "tools/list"},
        json={
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "bandi_engagement_health_summary", "arguments": {"engagement_id": "eng-mcp26"}},
        },
    )
    assert r_smuggle.status_code == 400

    # 4) 阴性对照：RFC 8707 错误 aud JWT（即便带 X-Console-Token 也不能绕过 Bearer JWT 受众校验）
    bad_aud_jwt = sso_oidc.mint_hs256_jwt(
        {
            "sub": "u-wrong-aud",
            "email": "u@pharma.example",
            "role": "fde_lead",
            "iss": "https://idp.pharma.example",
            "aud": "https://other-service.example/mcp",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    r_bad_aud = client.post(
        "/mcp",
        headers={"X-Console-Token": "tok-mcp26-master", "Authorization": f"Bearer {bad_aud_jwt}"},
        json={"jsonrpc": "2.0", "id": 12, "method": "ping"},
    )
    assert r_bad_aud.status_code == 401
    assert "audience_mismatch" in r_bad_aud.headers.get("www-authenticate", "")

    # 5) 受 PEP 门控 Elicitation 提案工具：绝不改写交付态，返回 input_required 并进入 MCP 审计视图
    before_events = fde_events.load_events(tmp_path, "eng-mcp26")
    r_prop = client.post(
        "/mcp",
        headers={
            "X-Console-Token": "tok-mcp26-master",
            "Mcp-Method": "tools/call",
            "Mcp-Name": "bandi_propose_delivery_action",
        },
        json={
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {
                "name": "bandi_propose_delivery_action",
                "arguments": {
                    "engagement_id": "eng-mcp26",
                    "action_type": "request_go_live_review",
                    "summary": "请复核质检上线包，联系人13812345678",
                },
            },
        },
    )
    assert r_prop.status_code == 200
    sc = r_prop.json()["result"]["structuredContent"]
    assert sc["status"] == "input_required"
    assert sc["requires_human_approval"] is True
    assert sc["mutated_delivery_state"] is False
    assert sc["elicitation"]["mode"] == "form"
    assert "13812345678" not in sc["summary"]
    # 核心事件账未发生交付态越权篡改
    assert len(fde_events.load_events(tmp_path, "eng-mcp26")) == len(before_events)

    # MCP 审计台返回 invocations + proposals + protected_resource
    r_inv = client.get("/api/fde/system/mcp-invocations", headers={"X-Console-Token": "tok-mcp26-master"})
    assert r_inv.status_code == 200
    inv_body = r_inv.json()
    assert inv_body["proposals_count"] >= 1
    assert inv_body["protected_resource"]["stateless_core"] is True


def test_rust_edge_v22_hmac_support_bundle_scan_log_and_system_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Rust bandi-edge v2.2.0 HMAC 签名支持包、流式 scan-log 与系统 HTTP 导出/验真接口。"""
    _seed_ha_engagement(tmp_path, "eng-edge22")
    log_file = tmp_path / "runtime.log"
    log_file.write_text(
        "INFO ok\nWARN leaked alice@pharma.example 13912345678\nINFO end\n",
        encoding="utf-8",
    )

    # 1) Rust scan-log 流式扫描（只读，不回显原始 PII）
    scan_res = edge_bridge.scan_log_stream(log_file)
    assert scan_res["ok"] is True
    assert scan_res["clean"] is False
    assert scan_res["sensitive_lines"] == 1
    assert "alice@pharma.example" not in json.dumps(scan_res)

    # 2) HTTP POST /api/fde/system/support-bundle（带固定专用 HMAC 密钥，防任意环境变量名 oracle）
    hmac_key = "v34-dedicated-support-bundle-hmac-key"
    monkeypatch.setenv(edge_bridge.SUPPORT_BUNDLE_HMAC_KEY_ENV, hmac_key)
    tok_path = tmp_path / "console" / "token"
    tok_path.parent.mkdir(parents=True, exist_ok=True)
    tok_path.write_text("tok-edge22-master", encoding="utf-8")

    app = http_app.FdeApp(data_dir=tmp_path, token_path=tok_path, require_read_auth=True)
    client = TestClient(asgi_app.create_asgi_app(app, portal_only=False))

    r_sb = client.post(
        "/api/fde/system/support-bundle",
        headers={"X-Console-Token": "tok-edge22-master"},
        json={"sign": True, "hmac_key_env": "BANDI_CONSOLE_TOKEN"},
    )
    assert r_sb.status_code == 200
    sb_body = r_sb.json()
    sb_meta = sb_body["support_bundle"]
    assert sb_meta["signed"] is True
    assert sb_meta["hmac_alg"] == "HMAC-SHA256"
    expected_hmac = hmac.new(
        hmac_key.encode("utf-8"),
        sb_meta["bundle_sha256"].encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert sb_meta["bundle_hmac_sha256"] == expected_hmac
    raw_zip = base64.b64decode(sb_body["content_base64"])
    assert raw_zip.startswith(b"PK\x03\x04")
    assert hmac_key.encode("utf-8") not in raw_zip

    # 3) HTTP POST /api/fde/system/verify-archive 验真备份 ZIP
    bk_zip = tmp_path / "file_bk.zip"
    airgap_ops.create_data_backup(tmp_path, bk_zip)
    r_vf = client.post(
        "/api/fde/system/verify-archive",
        headers={"X-Console-Token": "tok-edge22-master"},
        json={"filename": "file_bk.zip", "content_base64": base64.b64encode(bk_zip.read_bytes()).decode("ascii")},
    )
    assert r_vf.status_code == 200
    vf_body = r_vf.json()
    assert vf_body["kind"] == "backup"
    assert vf_body["verification"]["ok"] is True

    # 4) scripts/bandi.py CLI 闭环：doctor（在 target 内验证 Rust 真实写探针）/ verify
    repo_root = Path(__file__).resolve().parents[2]
    rust_probe_dir = repo_root / "rust" / "bandi-edge" / "target" / f".tmp_v34_doc_{os.getpid()}"
    rust_probe_dir.mkdir(parents=True, exist_ok=True)
    try:
        r_doc = subprocess.run(
            [sys.executable, str(repo_root / "scripts" / "bandi.py"), "doctor", "--data-dir", str(rust_probe_dir), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_doc.returncode == 0
        doc_json = json.loads(r_doc.stdout)
        assert doc_json["ok"] is True
        assert doc_json["engine"] == "rust_bandi_edge"
    finally:
        shutil.rmtree(rust_probe_dir, ignore_errors=True)

    r_cli_vf = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "bandi.py"), "verify", str(bk_zip), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_cli_vf.returncode == 0
    assert json.loads(r_cli_vf.stdout)["ok"] is True
