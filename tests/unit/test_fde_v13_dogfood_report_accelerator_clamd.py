"""v1.3.0 综合验证测试：
1. ClamAV 守护进程提速（clamdscan --fdpass 与纯标准库 TCP clamd zINSTREAM/zPING + SSRF 硬防 + Portal 上传集成）；
2. 单文件离线 HTML 客户交付/验收报告（零外链、脱敏剥离内部证据/邮箱/路径、防 XSS、SHA-256 离线验真与篡改检出、坏事件账 fail-closed、scope 隔离）；
3. 第二个内置只读诊断加速器模板（日志与 SLA 漂移诊断引擎 + 诚实 pattern 模板种子）；
4. 零外部客户数据内部 Shadow Dogfooding 15 步全链路自举演练。
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import socket
import struct
import threading
from typing import Any

import pytest

from scripts import fde as fde_cli
from v2.console import server as console_server
from v2.fde import events as fde_events
from v2.fde import handover_bundle
from v2.fde import handover_report
from v2.fde import shadow_dogfood
from v2.fde import sla_triage_accelerator
from v2.fde import team_auth
from v2.fde import template_catalog
from v2.fde import template_store
from v2.fde import writer as fde_writer
from v2.portal import admin as portal_admin
from v2.portal import auth as portal_auth
from v2.portal import clamd_scanner
from v2.portal import http_api as portal_http
from v2.portal import scanner as portal_scanner

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@contextmanager
def _fake_clamd_tcp_server():
    """纯标准库本地回环模拟 clamd（实现 zPING 与 zINSTREAM 二进制帧协议）。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _handle_conn(conn: socket.socket) -> None:
        try:
            conn.settimeout(5.0)
            cmd = bytearray()
            while len(cmd) < 64:
                b = conn.recv(1)
                if not b or b == b"\x00":
                    break
                cmd.extend(b)
            text_cmd = cmd.decode("ascii", errors="replace")
            if text_cmd == "zPING":
                conn.sendall(b"PONG\x00")
                return
            if text_cmd == "zINSTREAM":
                body = bytearray()
                while True:
                    hdr = b""
                    while len(hdr) < 4:
                        part = conn.recv(4 - len(hdr))
                        if not part:
                            return
                        hdr += part
                    size = struct.unpack("!I", hdr)[0]
                    if size == 0:
                        break
                    rem = size
                    while rem > 0:
                        chunk = conn.recv(min(rem, 4096))
                        if not chunk:
                            return
                        body.extend(chunk)
                        rem -= len(chunk)
                if b"SYNTHETIC-VIRUS-MARKER" in body:
                    conn.sendall(b"stream: Synthetic.Test.Signature FOUND\x00")
                elif b"SYNTHETIC-ERR-MARKER" in body:
                    conn.sendall(b"stream: SECRET-DAEMON-ERR-DETAIL ERROR\x00")
                else:
                    conn.sendall(b"stream: OK\x00")
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _serve() -> None:
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=_handle_conn, args=(conn,), daemon=True).start()

    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    try:
        yield "127.0.0.1", port
    finally:
        stop.set()
        try:
            srv.close()
        except OSError:
            pass
        th.join(timeout=3)


@contextmanager
def _running_server(data_dir: Path, *, portal_only: bool = False, require_read_auth: bool = True):
    app = console_server.ConsoleApp(
        data_dir=data_dir,
        token_path=data_dir / "console" / "token",
        require_read_auth=require_read_auth,
    )
    httpd = console_server.make_server(app, host="127.0.0.1", port=0, portal_only=portal_only)
    host, port = httpd.server_address[:2]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        yield host, port, app
    finally:
        httpd.shutdown()
        httpd.server_close()
        th.join(timeout=3)


def _http_call(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, str, bytes, list[tuple[str, str]]]:
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        hdrs = dict(headers or {})
        raw = b""
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw if body is not None else None, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, resp.getheader("Content-Type") or "", data, resp.getheaders()
    finally:
        conn.close()


# ================================================================ 1. ClamAV clamdscan & clamd INSTREAM


def test_clamdscan_fdpass_mode_and_clamd_instream_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A) clamdscan --fdpass 命令自动识别与显式模式
    cfg_auto = portal_scanner.ScannerConfig.from_env({"PORTAL_SCANNER_EXECUTABLE": "/usr/bin/clamdscan"})
    assert cfg_auto.mode == "clamdscan"
    cmd_auto = portal_scanner.build_clamav_command(cfg_auto, "/tmp/sample.bin")
    assert cmd_auto == ["/usr/bin/clamdscan", "--fdpass", "--no-summary", "--infected", "--", "/tmp/sample.bin"]

    cfg_explicit = portal_scanner.ScannerConfig.from_env(
        {"PORTAL_SCANNER_EXECUTABLE": "my-wrapper", "PORTAL_SCANNER_MODE": "clamdscan"}
    )
    assert "--fdpass" in portal_scanner.build_clamav_command(cfg_explicit, "a.bin")

    with pytest.raises(portal_scanner.ScannerError) as ei:
        portal_scanner.ScannerConfig.from_env(
            {"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_MODE": "badmode"}
        )
    assert ei.value.code == "invalid_config"

    # B) SSRF 防护红队：拒绝公网、云元数据、IPv4-mapped IPv6 与未授权私网
    for bad_addr in (
        "8.8.8.8:3310",
        "169.254.169.254:3310",
        "[::ffff:169.254.169.254]:3310",
        "10.0.0.5:3310",
        "evil.example.com:3310",
        "0.0.0.0:3310",
    ):
        with pytest.raises(portal_scanner.ScannerError) as bad_ei:
            clamd_scanner.ClamdConfig.from_env({"PORTAL_SCANNER_CLAMD_ADDR": bad_addr})
        assert bad_ei.value.code == "invalid_config", bad_addr

    # 显式允许私网后放行 RFC1918 与内网 cluster.local，但依然硬拒 169.254 元数据
    priv_cfg = clamd_scanner.ClamdConfig.from_env(
        {
            "PORTAL_SCANNER_CLAMD_ADDR": "10.0.0.5:3310",
            "PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET": "1",
        }
    )
    assert priv_cfg.is_configured() is True
    with pytest.raises(portal_scanner.ScannerError):
        clamd_scanner.ClamdConfig.from_env(
            {
                "PORTAL_SCANNER_CLAMD_ADDR": "169.254.169.254:3310",
                "PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET": "1",
            }
        )

    # C) 真 TCP loopback clamd zPING + zINSTREAM 实测（clean / rejected / error fail-closed）
    with _fake_clamd_tcp_server() as (chost, cport):
        addr = f"{chost}:{cport}"
        cfg = clamd_scanner.ClamdConfig.from_env({"PORTAL_SCANNER_CLAMD_ADDR": addr})
        assert clamd_scanner.ping_clamd(cfg) is True

        f_clean = tmp_path / "clean.txt"
        f_clean.write_bytes(b"hello clean payload\n")
        assert clamd_scanner.run_clamd_instream_scan(cfg, f_clean) == "clean"

        f_bad = tmp_path / "infected.txt"
        f_bad.write_bytes(b"prefix SYNTHETIC-VIRUS-MARKER suffix")
        assert clamd_scanner.run_clamd_instream_scan(cfg, f_bad) == "rejected"

        f_err = tmp_path / "err.txt"
        f_err.write_bytes(b"SYNTHETIC-ERR-MARKER")
        with pytest.raises(portal_scanner.ScannerError) as err_ei:
            clamd_scanner.run_clamd_instream_scan(cfg, f_err)
        assert err_ei.value.code == "scan_failed"
        assert "SECRET-DAEMON-ERR-DETAIL" not in str(err_ei.value)

        # D) 端到端 Portal HTTP 上传集成：仅配 PORTAL_SCANNER_CLAMD_ADDR 无需 clamscan 子进程
        monkeypatch.delenv("PORTAL_SCANNER_EXECUTABLE", raising=False)
        monkeypatch.setenv("PORTAL_SCANNER_CLAMD_ADDR", addr)
        monkeypatch.setattr(portal_http, "UPLOAD_SCANNER", None)

        fde_writer.create_engagement(
            tmp_path,
            tenant_id="t1",
            engagement_id="e-clamd",
            customer="Clamd测试",
            title="守护进程上传扫描",
            data_level="L2",
        )
        fde_writer.activate_engagement(
            tmp_path, "e-clamd", nda_ref="N", sow_ref="S", client_dri="dri@c.local", compliance_path="offline",
        )
        ard = fde_writer.create_ard(
            tmp_path, "e-clamd", problem="p", scope="s", non_goals=["n"],
            acceptance=[{"ac_id": "AC-1", "statement": "ok", "verification": "v"}],
        )
        fde_writer.lock_ard(tmp_path, "e-clamd", version=ard.version)
        portal_admin.publish_release(tmp_path, "e-clamd", published_by="fde@local")
        inv = portal_auth.issue_invite(
            tmp_path, engagement_id="e-clamd", email="rev@client.local", name="Rev", role="client_reviewer",
            created_by="fde@local",
        )

        with _running_server(tmp_path, portal_only=True, require_read_auth=False) as (host, port, _app):
            st, _ct, raw, hdrs = _http_call(
                host, port, "POST", "/api/portal/auth/redeem", body={"token": inv.token},
            )
            assert st == 200
            csrf = json.loads(raw.decode("utf-8"))["csrf_token"]
            cookie_parts = [v.split(";", 1)[0] for k, v in hdrs if k.lower() == "set-cookie"]
            auth_hdrs = {"Cookie": "; ".join(cookie_parts), "X-Portal-CSRF": csrf}

            st1, _ct1, r1, _ = _http_call(
                host, port, "POST", "/api/portal/uploads", headers=auth_hdrs,
                body={
                    "filename": "report.txt",
                    "content_type": "text/plain",
                    "content_base64": base64.b64encode(b"clean text payload").decode("ascii"),
                },
            )
            assert st1 == 201 and json.loads(r1.decode("utf-8"))["upload"]["status"] == "clean"

            st2, _ct2, r2, _ = _http_call(
                host, port, "POST", "/api/portal/uploads", headers=auth_hdrs,
                body={
                    "filename": "bad.txt",
                    "content_type": "text/plain",
                    "content_base64": base64.b64encode(b"SYNTHETIC-VIRUS-MARKER").decode("ascii"),
                },
            )
            assert st2 == 201 and json.loads(r2.decode("utf-8"))["upload"]["status"] == "rejected"


# ================================================================ 2. 单文件离线 HTML 交付报告


def test_offline_html_handover_report_desensitization_xss_verify_and_corrupt_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    eid = "eng-report-01"
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="t-rep",
        engagement_id=eid,
        customer='ACME <script>alert("xss")</script>',
        title='索引交付 <img src=x onerror=alert(1)>',
        data_level="L3",
    )
    fde_writer.activate_engagement(
        tmp_path,
        eid,
        nda_ref="NDA-REP-01",
        sow_ref="SOW-REP-01",
        client_dri="secret-dri-email@bank.example",
        compliance_path="气隙离线",
    )
    ard = fde_writer.create_ard(
        tmp_path,
        eid,
        problem="离线验收",
        scope="全量验收报告",
        non_goals=["外部网络"],
        acceptance=[{"ac_id": "AC-1", "statement": "离线可读", "verification": "SHA-256 验真"}],
    )
    fde_writer.lock_ard(tmp_path, eid, version=ard.version)
    fde_writer.record_evidence(
        tmp_path,
        eid,
        evidence_id="ev-internal-secret-999",
        ac_ids=["AC-1"],
        kind="eval",
        ref="C:/secret/server/internal-trace.log",
        sha256="a" * 64,
    )
    fde_writer.record_evidence(
        tmp_path,
        eid,
        evidence_id="ev-client-public-001",
        ac_ids=["AC-1"],
        kind="verification",
        ref="C:/secret/server/client-summary.md",
        sha256="b" * 64,
    )
    portal_admin.set_evidence_visibility(
        tmp_path,
        engagement_id=eid,
        evidence_id="ev-client-public-001",
        visibility="client",
        actor_email="fde@local",
    )

    out_html = tmp_path / "handover-report.html"
    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "handover-report", eid, "--out", str(out_html)]) == 0
    cli_out = json.loads(capsys.readouterr().out)["handover_report"]
    assert cli_out["client_evidence_count"] == 1
    assert cli_out["l3_acceptance"] is False and cli_out["dba_reviewed"] is False

    html_text = out_html.read_text(encoding="utf-8")
    # 零外链 / 零未转义 XSS / 零内部证据 / 零明文邮箱 / 零绝对路径
    assert "http://" not in html_text and "https://" not in html_text
    assert "<script>" not in html_text and "<img src=x" not in html_text
    assert "&lt;script&gt;" in html_text
    assert "ev-internal-secret-999" not in html_text
    assert "ev-client-public-001" in html_text
    assert "secret-dri-email@bank.example" not in html_text
    assert "C:/secret/server" not in html_text
    assert "client-summary.md" in html_text

    # CLI 离线验真通过；篡改正文任意字符必判红
    assert fde_cli.main(["--json", "handover-report-verify", str(out_html)]) == 0
    ver = json.loads(capsys.readouterr().out)["verification"]
    assert ver["verified"] is True

    tampered = html_text.replace("气隙离线", "已篡改内容")
    with pytest.raises(handover_report.HandoverReportError) as tamper_ei:
        handover_report.verify_handover_report_html(tampered)
    assert tamper_ei.value.code == "integrity_error"

    # HTTP GET 路由 + engagement_scopes 权限隔离
    scoped_op = team_auth.create_operator(
        tmp_path,
        operator_id="op-other",
        email="other@team.local",
        name="Other",
        role="fde",
        engagement_scopes=["eng-other-only"],
    )
    with _running_server(tmp_path, portal_only=False, require_read_auth=True) as (host, port, app):
        # 越权操作员 403
        st_deny, _ct, _raw, _ = _http_call(
            host, port, "GET", f"/api/fde/engagements/{eid}/handover-report",
            headers={"X-Console-Token": scoped_op["token"]},
        )
        assert st_deny == 403

        # 合法主令牌返回 JSON 与 ?format=html（两次调用可能跨秒导致 generated_at 变化，校验摘要格式与核心字段一致）
        hdr = {"X-Console-Token": app.get_token()}
        st_j, _ct_j, raw_j, _ = _http_call(
            host, port, "GET", f"/api/fde/engagements/{eid}/handover-report", headers=hdr,
        )
        http_rep = json.loads(raw_j.decode("utf-8"))["handover_report"]
        assert st_j == 200
        assert len(http_rep["report_sha256"]) == 64
        assert http_rep["engagement_id"] == cli_out["engagement_id"]
        assert http_rep["client_evidence_count"] == cli_out["client_evidence_count"]
        assert http_rep["l3_acceptance"] is False and http_rep["dba_reviewed"] is False

        st_h, ct_h, raw_h, _ = _http_call(
            host, port, "GET", f"/api/fde/engagements/{eid}/handover-report?format=html", headers=hdr,
        )
        assert st_h == 200 and "text/html" in ct_h
        assert handover_report.verify_handover_report_html(raw_h.decode("utf-8"))["verified"] is True

        # 篡改 events.jsonl 后 fail-closed 409 拒绝导出
        ev_log = fde_events.event_log_path(tmp_path, eid)
        ev_log.write_text("{corrupt-event-log\n", encoding="utf-8")
        st_bad, _ct_b, raw_b, _ = _http_call(
            host, port, "GET", f"/api/fde/engagements/{eid}/handover-report", headers=hdr,
        )
        assert st_bad == 409 and json.loads(raw_b.decode("utf-8"))["error"]["code"] == "event_log_corrupt"


# ================================================================ 3. 第二个内置只读加速器模板


def test_second_readonly_sla_triage_accelerator_and_honest_template_seeding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    sample_payload = {
        "baseline_samples": [
            {"service": "order-api", "endpoint": "/v1/orders", "latency_ms": 80, "status_code": 200},
            {"service": "order-api", "endpoint": "/v1/orders", "latency_ms": 95, "status_code": 200},
            {"service": "order-api", "endpoint": "/v1/orders", "latency_ms": 110, "status_code": 200},
        ],
        "current_samples": [
            {"service": "order-api", "endpoint": "/v1/orders", "latency_ms": 1800, "status_code": 504, "error_code": "UPSTREAM_TIMEOUT"},
            {"service": "order-api", "endpoint": "/v1/orders", "latency_ms": 1650, "status_code": 504, "error_code": "UPSTREAM_TIMEOUT"},
            {"service": "order-api", "endpoint": "/v1/orders", "latency_ms": 220, "status_code": 200},
        ],
    }
    in_file = tmp_path / "sla-samples.json"
    in_file.write_text(json.dumps(sample_payload), encoding="utf-8")

    assert fde_cli.main(["--json", "sla-triage", "--input", str(in_file)]) == 0
    diag = json.loads(capsys.readouterr().out)["sla_triage"]
    assert diag["readonly_only"] is True
    assert diag["l3_acceptance"] is False and diag["dba_reviewed"] is False
    assert diag["severity"] == "critical"
    assert diag["latency_drift_detected"] is True and diag["error_spike_detected"] is True
    assert diag["failure_clusters"][0]["signature"] == "UPSTREAM_TIMEOUT"
    assert diag["failure_clusters"][0]["hits"] == 2

    # 幂等写入内置双只读 pattern 模板草案（不伪造客户复用）
    assert fde_cli.main(["--data-dir", str(tmp_path), "--json", "template-seed-builtins"]) == 0
    seeded1 = json.loads(capsys.readouterr().out)["seeded"]
    assert seeded1["seeded_count"] == 2
    ids = {row["template_id"] for row in seeded1["templates"]}
    assert ids == {"pg-readonly-index-advisor", "readonly-log-sla-triage"}
    for row in seeded1["templates"]:
        assert row["level"] == "pattern"

    # 再次执行严格幂等
    seeded2 = sla_triage_accelerator.seed_builtin_templates(tmp_path)
    assert all(row["idempotent"] for row in seeded2["templates"])

    # 从目录回读验证契约合法且绝无伪造 reuse_evidence
    stored = template_store.list_templates(tmp_path)
    assert len(stored) == 2
    for item in stored:
        detail = template_store.get_template(tmp_path, item["template_id"], item["version"])
        template_catalog.validate_template(detail)
        assert detail["reuse_evidence"] == []


# ================================================================ 4. 零外部数据内部 Shadow Dogfooding


def test_internal_shadow_dogfood_end_to_end_and_sandbox_safety(tmp_path: Path) -> None:
    sandbox = tmp_path / "dogfood-run"
    report = shadow_dogfood.run_internal_shadow_dogfood(REPO_ROOT, sandbox)
    assert report["passed"] is True, report
    assert report["steps_passed"] == report["steps_total"] == 15
    assert report["zero_external_customer_data"] is True
    assert report["l3_acceptance"] is False
    assert report["dba_reviewed"] is False
    assert report["l3_real_acceptance_count"] == 0

    # 离线产物均真实落盘且独立验真通过
    html_path = Path(report["artifacts"]["html_report"])
    zip_path = Path(report["artifacts"]["handover_bundle"])
    assert html_path.is_file() and zip_path.is_file()
    assert handover_report.verify_handover_report_html(html_path.read_text(encoding="utf-8"))["verified"] is True
    assert handover_bundle.verify_handover_bundle(zip_path)["valid"] is True

    # 阴性对照：拒绝覆盖非空沙箱目录
    with pytest.raises(shadow_dogfood.DogfoodError) as ei:
        shadow_dogfood.run_internal_shadow_dogfood(REPO_ROOT, sandbox)
    assert ei.value.code == "sandbox_not_empty"
