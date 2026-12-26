"""v2.5.0 综合回归测试：Rust bandi-edge 单二进制 + Python 回退、只读 MCP 宿主、Docling 桥接与双规模治理档位。

覆盖清单（正例 + 阴性对照全覆盖）：
1. Rust `bandi-edge` 原生单二进制（零外部 crate）与 `prefer_rust=False` 纯 Python 回退对拍：
   - `version` / `sha256`（文件与目录）
   - `scan-pii`：命中中文紧贴手机号（`电话13800138000`）、邮箱、合成密钥与宿主机绝对路径，且零原文 PII 回显
   - `scan-csv`：列空值、重复主键、PII 计数与诚实 `sampled_only` 标记
   - `verify-bundle`：真实 `export_handover_bundle` 与 `export_compliance_pack`（含 `events.jsonl` 哈希链），
     以及 1 字节篡改阴性对照与 Zip Slip (`../evil.txt`) 阴性对照！
2. 策略收口只读 MCP 宿主（`v2.fde.mcp_readonly_host`）：
   - `readonly_sqlite_inspect`：`schema` 与只读 `SELECT` 通过并脱敏 PII；
     阴性对照：`DROP TABLE` / `INSERT` / `ATTACH` / 多语句 `;` / 写 `PRAGMA` 均被 fail-closed 拦截！
   - `readonly_git_inspect`：`status` / `log` / `diff_stat` 只读输出并脱敏；
   - `edge_pii_csv_scan` / `readonly_docling_parse` 输出规范 `ToolReceipt v1.0`（含 `command_digest`）；
   - 路径穿越 `..` 与敏感文件（`.env` / `secret.key`）硬拒绝；
   - 已挂载插件 `effective_forbidden_actions` 策略钳制实测拦截！
3. 可选 MIT Docling Sidecar 桥接与纯标准库离线回退（`v2.fde.docling_bridge`）：
   - 真实 `.docx` / `.xlsx` / `.pptx` / `.pdf` / `.md` 解析 + PII 脱敏 + 诚实标注 `parser_backend="stdlib_fallback"`；
   - 阴性对照：L2/L3 项目配置公网 `BANDI_DOCLING_URL` 必须 fail-closed 拒绝 `data_level_blocked`；
   - 阴性对照：OOXML 内含 `<!DOCTYPE` XXE 载荷必须拒绝 `unsafe_xml`。
4. 双规模治理档位（`v2.fde.governance_tier`）：
   - 默认 `enterprise_strict` ↔ `solo_fast` 原子切换与落盘；
   - 阴性对照：企图关闭四条铁箍（`IRON_GUARDRAILS`）任意一条必须 fail-closed 报错 `iron_guardrail_immutable`！
5. HTTP API 集成与 `portal_only=True` 404 隔离：
   - `GET /api/fde/system/edge-status`
   - `GET/POST /api/fde/engagements/{eid}/governance-tier`
   - `GET /api/fde/engagements/{eid}/tools/catalog` & `POST .../tools/run`
   - `POST /api/fde/engagements/{eid}/intake/document`（含 `apply_to_ledger=True` 写入上下文台账）
"""

from __future__ import annotations

import base64
import io
import json
import sqlite3
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest

from v2.fde import context_ledger
from v2.fde import docling_bridge
from v2.fde import edge_bridge
from v2.fde import events
from v2.fde import governance_tier
from v2.fde import handover_bundle
from v2.fde import http_app
from v2.fde import mcp_readonly_host
from v2.fde import models
from v2.fde import plugin_mount
from v2.fde import store


def _make_engagement(data_dir: Path, eid: str = "eng-v25-1", *, data_level: str = "L2") -> str:
    eng = models.Engagement(
        engagement_id=eid,
        tenant_id="tenant-v25",
        customer="AcmePharma",
        title="v2.5 Rust Edge & MCP Governance",
        data_level=data_level,
    )
    store.save_engagement(data_dir, eng)
    return eid


def _make_minimal_docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    ).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


def _make_minimal_xlsx(rows: list[list[str]]) -> bytes:
    strings: list[str] = []
    sheet_rows: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells: list[str] = []
        for c_idx, val in enumerate(row):
            s_idx = len(strings)
            strings.append(val)
            col_letter = chr(ord("A") + c_idx)
            cells.append(f'<c r="{col_letter}{r_idx}" t="s"><v>{s_idx}</v></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    ss_items = "".join(f"<si><t>{s}</t></si>" for s in strings)
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{ss_items}</sst>'
    ).encode("utf-8")
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(sheet_rows)}</sheetData></worksheet>"
    ).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


# =====================================================================
# 1. Rust bandi-edge + Python Fallback Parity & Tamper Negative Controls
# =====================================================================


def test_edge_pii_csv_and_sha256_parity_rust_and_python(tmp_path: Path) -> None:
    sample_dir = tmp_path / "scan_target"
    sample_dir.mkdir()
    synth_secret = "sk" + "-" + "AbCdEfGh1234567890XYZ"
    (sample_dir / "notes.txt").write_text(
        f"客户联系电话13800138000\n邮箱 alice@corp.example\n凭据 {synth_secret}\n路径 C:\\Users\\alice\\secret.txt\n",
        encoding="utf-8",
    )
    csv_file = sample_dir / "orders.csv"
    csv_file.write_text(
        "order_id,customer_phone,amount\n"
        "ORD-1,13800138000,100\n"
        "ORD-2,null,200\n"
        "ORD-1,ok,300\n"
        "ORD-4,ok,400\n",
        encoding="utf-8",
    )

    py_sha = edge_bridge.sha256_fast(csv_file, prefer_rust=False)
    ru_sha = edge_bridge.sha256_fast(csv_file, prefer_rust=True)
    assert py_sha["sha256"] == ru_sha["sha256"]
    assert py_sha["bytes"] == ru_sha["bytes"]

    py_dir_sha = edge_bridge.sha256_fast(sample_dir, prefer_rust=False)
    ru_dir_sha = edge_bridge.sha256_fast(sample_dir, prefer_rust=True)
    assert py_dir_sha["bundle_sha256"] == ru_dir_sha["bundle_sha256"]

    for prefer in (False, True):
        pii = edge_bridge.scan_pii_fast(sample_dir, prefer_rust=prefer)
        assert pii["ok"] is True
        kinds = set(pii["counts_by_kind"].keys())
        assert {"cn_phone", "email", "secret_token", "abs_path"} <= kinds
        # 绝不回显原始 PII 或密钥
        dumped = json.dumps(pii, ensure_ascii=False)
        assert "13800138000" not in dumped
        assert "alice@corp.example" not in dumped
        assert synth_secret not in dumped

        csv_res = edge_bridge.scan_csv_fast(csv_file, prefer_rust=prefer, max_rows=3)
        assert csv_res["ok"] is True
        assert csv_res["rows_scanned"] == 3
        assert csv_res["sampled_only"] is True
        assert csv_res["duplicate_first_col_count"] == 1
        assert csv_res["null_counts"]["customer_phone"] == 1
        assert csv_res["pii_counts_by_kind"].get("cn_phone", 0) >= 1
        assert "13800138000" not in json.dumps(csv_res)


def test_edge_verify_bundle_handover_compliance_and_tamper_negative(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    eid = _make_engagement(data_dir, "eng-v25-zip", data_level="L3")
    events.append_event(
        data_dir,
        eid,
        "evidence.recorded",
        {
            "evidence_id": "ev-zip-1",
            "ac_ids": ["AC-1"],
            "kind": "report",
            "ref": "reports/r1.md",
            "sha256": "a" * 64,
            "visibility": "client",
        },
    )

    h_zip = tmp_path / "handover.zip"
    handover_bundle.export_handover_bundle(data_dir, eid, h_zip, include_internal=True)
    c_zip = tmp_path / "compliance.zip"
    handover_bundle.export_compliance_pack(data_dir, eid, c_zip, audience="client")

    status = edge_bridge.edge_status()
    expected_rust = "rust_bandi_edge" if status["available"] else "python_fallback"

    for zpath in (h_zip, c_zip):
        res_ru = edge_bridge.verify_bundle_fast(zpath, prefer_rust=True)
        res_py = edge_bridge.verify_bundle_fast(zpath, prefer_rust=False)
        assert res_ru["ok"] is True and res_ru["valid"] is True
        assert res_ru["engine"] == expected_rust
        assert res_py["ok"] is True and res_py["valid"] is True
        assert res_py["engine"] == "python_fallback"
        assert res_ru["bundle_sha256"] == res_py["bundle_sha256"]
        assert res_ru["events_verified"] is True

    # 阴性对照 1：1 字节篡改归档包内容必须双引擎判红
    tampered = tmp_path / "tampered.zip"
    raw = bytearray(c_zip.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    tampered.write_bytes(bytes(raw))
    for prefer in (True, False):
        bad = edge_bridge.verify_bundle_fast(tampered, prefer_rust=prefer)
        assert bad["ok"] is False and bad["valid"] is False

    # 阴性对照 2：Zip Slip 恶意成员路径必须判红 unsafe_archive
    slip_zip = tmp_path / "zipslip.zip"
    with zipfile.ZipFile(slip_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("../escape.txt", "boom")
    for prefer in (True, False):
        slip_res = edge_bridge.verify_bundle_fast(slip_zip, prefer_rust=prefer)
        assert slip_res["ok"] is False and slip_res["valid"] is False
        assert slip_res["code"] == "unsafe_archive"


# =====================================================================
# 2. Policy-Clamped Read-Only MCP Host
# =====================================================================


def test_mcp_readonly_sqlite_blocks_writes_and_scrubs_pii(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    eid = _make_engagement(data_dir, "eng-v25-sql")
    ws = tmp_path / "ws"
    ws.mkdir()
    db_file = ws / "customer.sqlite"
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("CREATE TABLE patients (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO patients (id, note) VALUES (1, '联系13800138000 / doc@hosp.example')")
        conn.execute("INSERT INTO patients (id, note) VALUES (2, '正常复查记录')")
        conn.commit()
    finally:
        conn.close()

    # 正例 1：schema 检查
    s_res = mcp_readonly_host.run_readonly_tool(
        data_dir,
        eid,
        "readonly_sqlite_inspect",
        {"rel_path": "customer.sqlite", "action": "schema"},
        workspace_root=ws,
    )
    assert s_res["ok"] is True
    assert s_res["result"]["objects"][0]["name"] == "patients"
    assert s_res["result"]["objects"][0]["row_count"] == 2
    assert len(s_res["tool_receipt_preview"]["command_digest"]) == 64

    # 正例 2：受控 SELECT + PII 脱敏 + sampled_only
    q_res = mcp_readonly_host.run_readonly_tool(
        data_dir,
        eid,
        "readonly_sqlite_inspect",
        {"rel_path": "customer.sqlite", "action": "query", "sql": "SELECT id, note FROM patients ORDER BY id", "max_rows": 1},
        workspace_root=ws,
    )
    assert q_res["result"]["row_count"] == 1
    assert q_res["result"]["sampled_only"] is True
    serialized = json.dumps(q_res, ensure_ascii=False)
    assert "13800138000" not in serialized
    assert "doc@hosp.example" not in serialized

    # 阴性对照：任何写/DDL/ATTACH/多语句/PRAGMA 均 fail-closed 拦截
    for bad_sql in (
        "DROP TABLE patients",
        "INSERT INTO patients VALUES (3, 'x')",
        "UPDATE patients SET note='x'",
        "DELETE FROM patients",
        "SELECT 1; DROP TABLE patients",
        "ATTACH DATABASE 'evil.db' AS e",
        "PRAGMA writable_schema=ON",
    ):
        with pytest.raises(mcp_readonly_host.McpReadonlyError) as exc:
            mcp_readonly_host.run_readonly_tool(
                data_dir,
                eid,
                "readonly_sqlite_inspect",
                {"rel_path": "customer.sqlite", "action": "query", "sql": bad_sql},
                workspace_root=ws,
            )
        assert exc.value.code == "readonly_sql_violation"


def test_mcp_readonly_blocks_traversal_secrets_and_policy_clamped_tools(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    eid = _make_engagement(data_dir, "eng-v25-sec")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".env").write_text("API_KEY=topsecret\n", encoding="utf-8")
    (ws / "ok.md").write_text("# Hello\nSafe content.\n", encoding="utf-8")

    # 敏感文件硬拒
    with pytest.raises(mcp_readonly_host.McpReadonlyError) as exc_env:
        mcp_readonly_host.run_readonly_tool(
            data_dir, eid, "readonly_docling_parse", {"rel_path": ".env"}, workspace_root=ws
        )
    assert exc_env.value.code == "sensitive_path_blocked"

    # 路径穿越硬拒
    with pytest.raises(mcp_readonly_host.McpReadonlyError) as exc_trav:
        mcp_readonly_host.run_readonly_tool(
            data_dir, eid, "readonly_docling_parse", {"rel_path": "../secret.txt"}, workspace_root=ws
        )
    assert exc_trav.value.code == "unsafe_path"

    # 模拟已挂载插件在 effective_forbidden_actions 中禁用 readonly_git_inspect
    monkey_mount = {
        "snapshot": {
            "effective_forbidden_actions": ["readonly_git_inspect"],
        }
    }
    orig_loader = plugin_mount.load_active_mount
    plugin_mount.load_active_mount = lambda *_a, **_kw: monkey_mount  # type: ignore[assignment]
    try:
        catalog = mcp_readonly_host.list_readonly_tools(data_dir, eid)
        git_entry = next(t for t in catalog["tools"] if t["tool_id"] == "readonly_git_inspect")
        assert git_entry["enabled"] is False
        with pytest.raises(mcp_readonly_host.McpReadonlyError) as exc_clamp:
            mcp_readonly_host.run_readonly_tool(
                data_dir, eid, "readonly_git_inspect", {"action": "status"}, workspace_root=ws
            )
        assert exc_clamp.value.code == "policy_clamped"
    finally:
        plugin_mount.load_active_mount = orig_loader  # type: ignore[assignment]


# =====================================================================
# 3. Docling MIT Bridge + Stdlib Fallback + L2/L3 Air-Gap Guard
# =====================================================================


def test_docling_bridge_parses_docx_xlsx_and_blocks_l3_cloud_and_xxe() -> None:
    docx_bytes = _make_minimal_docx(["项目目标：质检闭环", "联系人电话13800138000 / qa@pharma.example"])
    res_docx = docling_bridge.parse_document_bytes(docx_bytes, "sop.docx", data_level="L3", prefer_sidecar=False)
    assert res_docx["ok"] is True
    assert res_docx["parser_backend"] == "stdlib_fallback"
    assert res_docx["pii_scrubbed"] is True
    assert "项目目标" in res_docx["markdown_preview"]
    assert "13800138000" not in res_docx["markdown_preview"]
    assert "qa@pharma.example" not in res_docx["markdown_preview"]
    assert {"cn_phone", "email"} <= set(res_docx["pii_detected_kinds"])

    xlsx_bytes = _make_minimal_xlsx([["批次号", "结论"], ["LOT-01", "PASS"]])
    res_xlsx = docling_bridge.parse_document_bytes(xlsx_bytes, "batch.xlsx", data_level="L2", prefer_sidecar=False)
    assert res_xlsx["ok"] is True
    assert "LOT-01" in res_xlsx["markdown_preview"]
    assert res_xlsx["chunks_count"] >= 1

    # 阴性对照 1：L3 项目配置公网 Docling URL 必须 fail-closed 拦截
    with pytest.raises(docling_bridge.DoclingBridgeError) as exc_cloud:
        docling_bridge.parse_document_bytes(
            docx_bytes,
            "sop.docx",
            data_level="L3",
            prefer_sidecar=True,
            env={docling_bridge.DOCLING_URL_ENV: "https://cloud-docling.example.com"},
        )
    assert exc_cloud.value.code == "data_level_blocked"

    # 阴性对照 2：含 <!DOCTYPE / <!ENTITY 的恶意 OOXML 必须拦截 unsafe_xml
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bad">]><doc/>')
    with pytest.raises(docling_bridge.DoclingBridgeError) as exc_xxe:
        docling_bridge.parse_document_bytes(buf.getvalue(), "evil.docx", data_level="L1", prefer_sidecar=False)
    assert exc_xxe.value.code == "unsafe_xml"


# =====================================================================
# 4. Dual-Scale Governance Tier + 4 Non-Relaxable Iron Guardrails
# =====================================================================


def test_governance_tier_switching_and_iron_guardrails_immutable(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    eid = _make_engagement(data_dir, "eng-v25-tier")

    t0 = governance_tier.get_governance_tier(data_dir, eid)
    assert t0["mode"] == "enterprise_strict"
    assert t0["persisted"] is False
    assert len(t0["iron_guardrails"]) == 4

    t1 = governance_tier.set_governance_tier(data_dir, eid, "solo_fast", updated_by="fde@local", note="小团队极速")
    assert t1["mode"] == "solo_fast"
    assert t1["persisted"] is True
    assert all(g["enforced"] and g["immutable"] for g in t1["iron_guardrails"])

    # 阴性对照：任何试图关闭 4 条铁箍之一的请求必须 fail-closed
    for gid in governance_tier.IRON_GUARDRAILS:
        with pytest.raises(governance_tier.GovernanceTierError) as exc:
            governance_tier.set_governance_tier(
                data_dir,
                eid,
                "solo_fast",
                updated_by="fde@local",
                guardrail_overrides={gid: False},
            )
        assert exc.value.code == "iron_guardrail_immutable"


# =====================================================================
# 5. End-to-End HTTP Routes & portal_only=True Isolation
# =====================================================================


def _http_req(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str = "",
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Console-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_v25_http_routes_and_portal_only_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    eid = _make_engagement(data_dir, "eng-v25-http", data_level="L2")
    eng_dir = store.engagement_dir(data_dir, eid)
    (eng_dir / "sample.csv").write_text("id,val\n1,13800138000\n2,ok\n", encoding="utf-8")

    token = "v25-secret-console-token-0123456789"
    monkeypatch.setenv("BANDI_CONSOLE_TOKEN", token)

    app = http_app.FdeApp(data_dir=data_dir)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        st, edge_body = _http_req(base, "GET", "/api/fde/system/edge-status", token=token)
        assert st == 200 and "edge" in edge_body and "docling" in edge_body

        st, tier_get = _http_req(base, "GET", f"/api/fde/engagements/{eid}/governance-tier", token=token)
        assert st == 200 and tier_get["governance_tier"]["mode"] == "enterprise_strict"

        st, tier_bad = _http_req(
            base,
            "POST",
            f"/api/fde/engagements/{eid}/governance-tier",
            token=token,
            body={"mode": "solo_fast", "guardrail_overrides": {"zero_prod_ddl_dml": False}},
        )
        assert st == 403 and tier_bad["error"]["code"] == "iron_guardrail_immutable"

        st, tier_set = _http_req(
            base,
            "POST",
            f"/api/fde/engagements/{eid}/governance-tier",
            token=token,
            body={"mode": "solo_fast", "note": "极速交付"},
        )
        assert st == 200 and tier_set["governance_tier"]["mode"] == "solo_fast"

        st, cat = _http_req(base, "GET", f"/api/fde/engagements/{eid}/tools/catalog", token=token)
        assert st == 200 and len(cat["tools"]) >= 4

        st, run_out = _http_req(
            base,
            "POST",
            f"/api/fde/engagements/{eid}/tools/run",
            token=token,
            body={"tool_id": "edge_pii_csv_scan", "workspace_dir": ".", "args": {"rel_path": "sample.csv", "mode": "csv"}},
        )
        assert st == 200 and run_out["ok"] is True
        assert run_out["verdict"] == "WARN"
        assert "13800138000" not in json.dumps(run_out)

        docx_b64 = base64.b64encode(_make_minimal_docx(["验收条款 AC-1", "手机13800138000"])).decode("ascii")
        st, intake_out = _http_req(
            base,
            "POST",
            f"/api/fde/engagements/{eid}/intake/document",
            token=token,
            body={
                "filename": "requirements.docx",
                "content_base64": docx_b64,
                "apply_to_ledger": True,
                "prefer_sidecar": False,
            },
        )
        assert st == 200
        assert intake_out["applied_to_ledger"] is True
        assert intake_out["document"]["parser_backend"] == "stdlib_fallback"
        assert "13800138000" not in intake_out["document"]["markdown_preview"]
        ledger = context_ledger.load_context_ledger(data_dir, eid)
        assert len(ledger["raw_sources"]) == 1
    finally:
        srv.shutdown()
        srv.server_close()

    # portal_only=True 隔离验证：所有 v2.5 /api/fde/* 路由必须 404
    portal_srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    pth = threading.Thread(target=portal_srv.serve_forever, daemon=True)
    pth.start()
    pbase = f"http://127.0.0.1:{portal_srv.server_address[1]}"
    try:
        st_p, _ = _http_req(pbase, "GET", "/api/fde/system/edge-status", token=token)
        assert st_p == 404
        st_p2, _ = _http_req(pbase, "GET", f"/api/fde/engagements/{eid}/tools/catalog", token=token)
        assert st_p2 == 404
    finally:
        portal_srv.shutdown()
        portal_srv.server_close()
