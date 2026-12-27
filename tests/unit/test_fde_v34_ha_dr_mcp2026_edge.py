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
        # 写入真实易失会话与邀请令牌（browser_auth / portal_invite）及本地 blobs/.sessions，绝不可进入离线逻辑备份 ZIP
        repo.put_document("browser_auth", "sess-live-secret", "__auth__", {"token_hash": "live-session-no-export"})
        repo.put_document("portal_invite", "inv-live-secret", "eng-v34-dr", {"invite_hash": "live-invite-no-export"})
        (data_dir / "fde" / ".sessions").mkdir(parents=True, exist_ok=True)
        (data_dir / "fde" / ".sessions" / "ephemeral.json").write_text('{"secret":"no-export"}', encoding="utf-8")
        (data_dir / "fde" / "blobs").mkdir(parents=True, exist_ok=True)
        (data_dir / "fde" / "blobs" / "large.bin").write_bytes(b"blob-data-excluded-from-logical-zip")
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

        # 断言真实易失会话、邀请令牌与 .sessions/blobs 绝未落入备份 ZIP
        with zipfile.ZipFile(out_zip, "r") as zf:
            names_in_zip = set(zf.namelist())
            kv_raw = zf.read("ha_logical/bandi_kv_documents.jsonl").decode("utf-8")
            assert "live-session-no-export" not in kv_raw
            assert "live-invite-no-export" not in kv_raw
            assert "browser_auth" not in kv_raw
            assert "portal_invite" not in kv_raw
            assert not any(n.startswith("fde/.sessions/") or n.startswith("fde/blobs/") for n in names_in_zip)

        # 沙箱恢复演练必须全绿
        drill = airgap_ops.verify_and_restore_drill(out_zip, tmp_path / "sandbox_ok")
        assert drill["drill_passed"] is True
        assert drill["format_version"] == 2
        assert "eng-v34-dr" in drill["restored_engagements"]
        assert drill["corrupt_items"] == []

        # Rust bandi-edge verify-backup 与纯 Python 回退同构离线验真（双引擎必须均含 kv_rows_verified / events_verified）
        ver = edge_bridge.verify_backup_archive(out_zip)
        assert ver["ok"] is True
        assert ver["format_version"] == 2
        assert ver["kv_rows_verified"] >= 2
        assert ver["events_verified"] >= 2
        ver_py = edge_bridge.verify_backup_archive(out_zip, prefer_rust=False)
        assert ver_py["ok"] is True
        assert ver_py["engine"] == "python_fallback"
        assert ver_py["kv_rows_verified"] >= 2
        assert ver_py["events_verified"] >= 2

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

        # 阴性对照 2：HA 逻辑备份降级伪装为 format_version=1 或浮点 2.0 -> Python 演练与 Rust 验真均必须 fail-closed
        for bad_tag, bad_fmt in (("v1_downgrade", 1), ("float_downgrade", 2.0)):
            dg_zip = tmp_path / f"ha_backup_{bad_tag}.zip"
            with zipfile.ZipFile(out_zip, "r") as src_zf:
                dg_members = {n: src_zf.read(n) for n in src_zf.namelist()}
            dg_man = json.loads(dg_members[airgap_ops.BACKUP_MANIFEST].decode("utf-8"))
            dg_man["format_version"] = bad_fmt
            dg_members[airgap_ops.BACKUP_MANIFEST] = json.dumps(dg_man, ensure_ascii=False, sort_keys=True).encode("utf-8")
            with zipfile.ZipFile(dg_zip, "w", compression=zipfile.ZIP_DEFLATED) as dst_zf:
                for k, v in dg_members.items():
                    dst_zf.writestr(k, v)
            with pytest.raises(airgap_ops.AirgapOpsError) as exc_info:
                airgap_ops.verify_and_restore_drill(dg_zip, tmp_path / f"sandbox_{bad_tag}")
            assert exc_info.value.code == "corrupt"
            assert edge_bridge.verify_backup_archive(dg_zip)["ok"] is False

        # 阴性对照 3：仅篡改 event_chain 外层 event_payload_json（不动 payload_json）-> Python 演练与 Rust 验真均必须拒绝
        ev_outer_zip = tmp_path / "ha_backup_ev_outer.zip"
        with zipfile.ZipFile(out_zip, "r") as src_zf:
            eo_members = {n: src_zf.read(n) for n in src_zf.namelist()}
        eo_man = json.loads(eo_members[airgap_ops.BACKUP_MANIFEST].decode("utf-8"))
        eo_lines = eo_members["ha_logical/bandi_event_chain.jsonl"].decode("utf-8").splitlines()
        eo_row = json.loads(eo_lines[0])
        eo_row["event_payload_json"] = json.dumps({"forged": True}, separators=(",", ":"))
        eo_lines[0] = json.dumps(eo_row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        new_eo_bytes = ("\n".join(eo_lines) + "\n").encode("utf-8")
        eo_members["ha_logical/bandi_event_chain.jsonl"] = new_eo_bytes
        eo_man["files"]["ha_logical/bandi_event_chain.jsonl"] = {
            "sha256": hashlib.sha256(new_eo_bytes).hexdigest(),
            "bytes": len(new_eo_bytes),
        }
        eo_man["bundle_sha256"] = hashlib.sha256(
            json.dumps(eo_man["files"], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        eo_members[airgap_ops.BACKUP_MANIFEST] = json.dumps(eo_man, ensure_ascii=False, sort_keys=True).encode("utf-8")
        with zipfile.ZipFile(ev_outer_zip, "w", compression=zipfile.ZIP_DEFLATED) as dst_zf:
            for k, v in eo_members.items():
                dst_zf.writestr(k, v)
        eo_drill = airgap_ops.verify_and_restore_drill(ev_outer_zip, tmp_path / "sandbox_ev_outer")
        assert eo_drill["drill_passed"] is False
        assert edge_bridge.verify_backup_archive(ev_outer_zip)["ok"] is False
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

    # 4) scripts/bandi.py CLI 闭环：doctor（有原生二进制时在 target 内验证 Rust 写探针；CI 无 Rust 构建产物时自动验证 python_fallback）/ verify
    repo_root = Path(__file__).resolve().parents[2]
    has_rust_bin = edge_bridge.locate_bandi_edge_binary(repo_root=repo_root) is not None
    expected_engine = "rust_bandi_edge" if has_rust_bin else "python_fallback"
    probe_dir = (
        repo_root / "rust" / "bandi-edge" / "target" / f".tmp_v34_doc_{os.getpid()}"
        if has_rust_bin
        else tmp_path / "doc_probe"
    )
    probe_dir.mkdir(parents=True, exist_ok=True)
    try:
        r_doc = subprocess.run(
            [sys.executable, str(repo_root / "scripts" / "bandi.py"), "doctor", "--data-dir", str(probe_dir), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_doc.returncode == 0
        doc_json = json.loads(r_doc.stdout)
        assert doc_json["ok"] is True
        assert doc_json["engine"] == expected_engine
    finally:
        if has_rust_bin:
            shutil.rmtree(probe_dir, ignore_errors=True)

    r_cli_vf = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "bandi.py"), "verify", str(bk_zip), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_cli_vf.returncode == 0
    assert json.loads(r_cli_vf.stdout)["ok"] is True

    # 5) scripts/bandi.py up --profile enterprise --dry-run（实跑 run_preflight）与 backup 异常码实测（闭合双模型红队发现 #1/#5）
    r_pre = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "bandi.py"),
            "up",
            "--profile",
            "enterprise",
            "--data-dir",
            str(tmp_path),
            "--dry-run",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_pre.returncode in (0, 2)
    pre_payload = json.loads(r_pre.stdout)
    assert pre_payload.get("profile") == "enterprise"
    if r_pre.returncode == 2:
        assert pre_payload.get("error") == "enterprise_preflight_failed"
        assert "checks" in (pre_payload.get("preflight") or {})

    empty_dir = tmp_path / "empty_no_fde"
    empty_dir.mkdir()
    r_bk_err = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "bandi.py"), "backup", "--data-dir", str(empty_dir), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_bk_err.returncode == 2
    assert json.loads(r_bk_err.stdout)["ok"] is False


def test_v34_redteam_hardening_rfc8707_rbac_ssrf_pem_helm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """双模型红队全闭环专项回归：纯 RFC 8707 JWT 隔离、只读角色阻断、SIEM 重定向拦截、跨 32K PEM 脱敏与 Helm 契约。"""
    _seed_ha_engagement(tmp_path, "eng-rt34")
    tok_path = tmp_path / "console" / "token"
    tok_path.parent.mkdir(parents=True, exist_ok=True)
    tok_path.write_text("tok-rt34-master", encoding="utf-8")

    hs_secret = "unit-test-hs256-secret-key-for-rt34-32b"
    monkeypatch.setenv("BANDI_SSO_MODE", "oidc_hs256")
    monkeypatch.setenv("BANDI_SSO_HS256_SECRET", hs_secret)
    monkeypatch.setenv("BANDI_SSO_ISSUER", "https://idp.pharma.example")
    monkeypatch.setenv("BANDI_SSO_AUDIENCE", "bandi-fde-console")
    monkeypatch.setenv(fde_mcp_http.MCP_RESOURCE_URL_ENV, "https://bandi.pharma.example/mcp")

    app = http_app.FdeApp(data_dir=tmp_path, token_path=tok_path, require_read_auth=True)
    client = TestClient(asgi_app.create_asgi_app(app, portal_only=False))

    # 1) 纯 RFC 8707 MCP 受众 JWT（不带 X-Console-Token）可直通 /mcp，而普通 Console 受众 JWT 被严格 401 隔离
    mcp_only_jwt = sso_oidc.mint_hs256_jwt(
        {
            "sub": "u-mcp-only",
            "email": "lead@pharma.example",
            "role": "fde_lead",
            "iss": "https://idp.pharma.example",
            "aud": "https://bandi.pharma.example/mcp",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    console_only_jwt = sso_oidc.mint_hs256_jwt(
        {
            "sub": "u-console-only",
            "email": "lead@pharma.example",
            "role": "fde_lead",
            "iss": "https://idp.pharma.example",
            "aud": "bandi-fde-console",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    reviewer_mcp_jwt = sso_oidc.mint_hs256_jwt(
        {
            "sub": "u-rev-mcp",
            "email": "reviewer@pharma.example",
            "role": "reviewer",
            "iss": "https://idp.pharma.example",
            "aud": "https://bandi.pharma.example/mcp",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )

    r_mcp_ok = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {mcp_only_jwt}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert r_mcp_ok.status_code == 200

    r_console_denied = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {console_only_jwt}"},
        json={"jsonrpc": "2.0", "id": 2, "method": "ping"},
    )
    assert r_console_denied.status_code == 401

    # 2) 非 tools/call 方法携带 Mcp-Name 路由头必须 400 阻断
    r_bad_name_hdr = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {mcp_only_jwt}", "Mcp-Method": "ping", "Mcp-Name": "bandi_propose_delivery_action"},
        json={"jsonrpc": "2.0", "id": 3, "method": "ping"},
    )
    assert r_bad_name_hdr.status_code == 400

    # 3) 只读 reviewer 角色调用 bandi_propose_delivery_action 必须 403 阻断；同时验证 /api/fde/system/verify-archive 403 门禁
    r_rev_prop = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {reviewer_mcp_jwt}"},
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "bandi_propose_delivery_action",
                "arguments": {"engagement_id": "eng-rt34", "action_type": "request_go_live_review", "summary": "test"},
            },
        },
    )
    assert r_rev_prop.status_code == 403

    r_rev_verify = client.post(
        "/api/fde/system/verify-archive",
        headers={"Authorization": f"Bearer {console_only_jwt}"},
        json={"filename": "x.zip", "content_base64": base64.b64encode(b"notazip").decode("ascii")},
    )
    # console_only_jwt 是 fde_lead 可通过；reviewer 角色不可通过
    assert r_rev_verify.status_code == 200
    reviewer_console_jwt = sso_oidc.mint_hs256_jwt(
        {
            "sub": "u-rev-con",
            "email": "reviewer@pharma.example",
            "role": "reviewer",
            "iss": "https://idp.pharma.example",
            "aud": "bandi-fde-console",
            "exp": int(time.time()) + 300,
        },
        hs_secret,
    )
    r_rev_verify_403 = client.post(
        "/api/fde/system/verify-archive",
        headers={"Authorization": f"Bearer {reviewer_console_jwt}"},
        json={"filename": "x.zip", "content_base64": base64.b64encode(b"notazip").decode("ascii")},
    )
    assert r_rev_verify_403.status_code == 403

    # 4) SIEM Webhook 302 重定向拦截（防 SSRF 跳转）
    redirect_hits: list[str] = []

    class _RedirectHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            redirect_hits.append(self.path)
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/secret-target")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()

    rsrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    rport = rsrv.server_address[1]
    rth = threading.Thread(target=rsrv.serve_forever, daemon=True)
    rth.start()
    try:
        siem_sink._DISPATCHER.reset_for_tests()
        ok = siem_sink.emit_siem_event(
            {"action": "v34.ssrf.redirect"},
            env={"BANDI_SIEM_WEBHOOK_URL": f"http://127.0.0.1:{rport}/start", "BANDI_SIEM_ASYNC": "0"},
        )
        assert ok is False
        assert redirect_hits and all(p == "/start" for p in redirect_hits)
        assert "/secret-target" not in redirect_hits
    finally:
        rsrv.shutdown()
        rsrv.server_close()

    # 5) Python fallback 支持包跨 32 KiB 截断窗 PEM 回溯脱敏 + scan_log_stream 键名与非 UTF-8 兼容性
    pem_dir = tmp_path / "pem32k"
    pem_dir.mkdir()
    pem_begin = "-----BEGIN " + "PRIVATE KEY-----"
    pem_end = "-----END " + "PRIVATE KEY-----"
    huge_pem = [f"INFO start\n{pem_begin}\n"]
    for idx in range(700):
        huge_pem.append(f"MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj{idx:04d}oIBAQC\n")
    huge_pem.append(f"{pem_end}\nINFO safe_tail_ok\n")
    (pem_dir / "huge.log").write_text("".join(huge_pem), encoding="utf-8")
    out_py_sb = tmp_path / "py_sb.zip"
    py_sb = edge_bridge.build_edge_support_bundle(pem_dir, out_py_sb, prefer_rust=False)
    assert py_sb["ok"] is True
    with zipfile.ZipFile(out_py_sb, "r") as zf:
        cleaned = zf.read("logs/huge.log").decode("utf-8")
        assert "INFO safe_tail_ok" in cleaned
        assert "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj" not in cleaned

    bin_log = tmp_path / "mixed_bin.log"
    bin_log.write_bytes(b"WARN \xff\xfe bob@pharma.example 13812345678\n" + (b"X" * 100_000) + b"\nINFO end\n")
    py_scan = edge_bridge.scan_log_stream(bin_log, prefer_rust=False)
    rs_scan = edge_bridge.scan_log_stream(bin_log, prefer_rust=True)
    assert py_scan["ok"] is True and rs_scan["ok"] is True
    assert py_scan["counts"].get("email") == 1 and rs_scan["counts"].get("email") == 1
    assert py_scan["counts"].get("cn_mobile") == 1 and rs_scan["counts"].get("cn_mobile") == 1

    # 6) Helm v3.4 零破坏默认与 HA 生产预设契约静态核验
    repo_root = Path(__file__).resolve().parents[2]
    helm_root = repo_root / "deploy" / "helm" / "bandi-fde"
    default_vals = (helm_root / "values.yaml").read_text(encoding="utf-8")
    ha_vals = (helm_root / "values-ha-postgres.yaml").read_text(encoding="utf-8")
    netpol_tpl = (helm_root / "templates" / "networkpolicy.yaml").read_text(encoding="utf-8")
    pdb_tpl = (helm_root / "templates" / "poddisruptionbudget.yaml").read_text(encoding="utf-8")
    con_tpl = (helm_root / "templates" / "deployment-console.yaml").read_text(encoding="utf-8")
    cron_tpl = (helm_root / "templates" / "cronjobs.yaml").read_text(encoding="utf-8")
    assert 'storageBackend: "file"' in default_vals
    assert 'storageBackend: "postgres"' in ha_vals
    assert 'backend: "s3"' in ha_vals
    assert "backupStorage:" in ha_vals and "enabled: true" in ha_vals
    assert "cronjobs-net" in netpol_tpl and "5432" in netpol_tpl and "9000" in netpol_tpl
    assert "hasKey .Values.pdb" in pdb_tpl
    assert "BANDI_SUPPORT_BUNDLE_HMAC_KEY" in con_tpl and "fail " in con_tpl
    assert "bandi-fde.backupClaimName" in cron_tpl and "app.kubernetes.io/component: cronjob" in cron_tpl
