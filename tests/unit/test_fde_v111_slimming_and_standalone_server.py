"""v1.11.0 架构减肥、零旧依赖独立 fde_server 运行时与合规包 L3 诚实联动回归测试。"""

from __future__ import annotations

import hashlib
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import zipfile

import pytest

from v2.fde import change_quota_realism, handover_bundle, http_app, writer

REPO_ROOT = Path(__file__).resolve().parents[2]
BANNED_LEGACY_MODULES = (
    "v2.console.server",
    "v2.console.orca",
    "v2.console.orca_watch",
    "v2.console.jobs",
    "v2.console.executors",
    "v2.console.executors_adapters",
    "v2.console.schedules",
    "v2.console.board",
    "v2.console.agenthub",
    "v2.console.orchestrator",
    "v2.console.artifacts",
    "v2.touch",
    "v2.bridge",
    "v2.chain",
    "v2.approval",
    "v2.domain",
    "lark_oapi",
)


def _req(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict | None = None,
) -> tuple[int, dict, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        try:
            parsed = json.loads(data.decode("utf-8")) if data else {}
        except ValueError:
            parsed = {"_raw": data.decode("utf-8", errors="replace")}
        return resp.status, parsed, resp_headers
    finally:
        conn.close()


def test_fde_http_app_imports_zero_legacy_modules_in_clean_subprocess() -> None:
    """硬门禁：干净子进程加载 v2.fde.http_app 严禁拉入任何前 FDE 1.0 遗留模块或飞书 SDK。"""
    code = (
        "import json, sys; "
        "import v2.fde.http_app; "
        "print(json.dumps(sorted(sys.modules.keys())))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    loaded = set(json.loads(proc.stdout))
    violations = [
        mod
        for mod in BANNED_LEGACY_MODULES
        if mod in loaded or any(m.startswith(mod + ".") for m in loaded)
    ]
    assert not violations, f"独立 FDE 运行时意外导入了前 FDE 遗留模块：{violations}"


def test_standalone_fde_server_full_and_portal_only_modes(tmp_path: Path) -> None:
    """实跑独立 FdeApp：验证鉴权、CRUD、/healthz、/readyz 排空、/metrics、413 与 portal-only 404 隔离。"""
    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    token = app.get_token()
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. /healthz & /readyz & / -> 302 /fde/
        code, body, _ = _req(port, "GET", "/healthz")
        assert code == 200 and body["service"] == "bandi-fde-server" and body["ok"] is True

        code, body, _ = _req(port, "GET", "/readyz")
        assert code == 200 and body["ready"] is True

        code, _, hdrs = _req(port, "GET", "/")
        assert code == 302 and hdrs.get("location") == "/fde/"

        # 2. /metrics 强鉴权
        code, _, _ = _req(port, "GET", "/metrics")
        assert code == 401
        code, body, _ = _req(port, "GET", "/metrics", headers={"X-Console-Token": token})
        assert code == 200 and "bandi_" in body.get("_raw", "")

        # 3. /api/auth/check
        code, _, _ = _req(port, "POST", "/api/auth/check", body={"token": "wrong-token"})
        assert code == 401
        code, body, _ = _req(port, "POST", "/api/auth/check", headers={"X-Console-Token": token}, body={})
        assert code == 200 and body["ok"] is True and body["can_write"] is True

        # 4. 内部 /api/fde/* 未鉴权 401 -> 鉴权后可读写
        code, _, _ = _req(port, "GET", "/api/fde/engagements")
        assert code == 401
        code, body, _ = _req(
            port,
            "POST",
            "/api/fde/engagements",
            headers={"X-Console-Token": token},
            body={
                "tenant_id": "t1",
                "engagement_id": "pure-fde-01",
                "customer": "Acme",
                "title": "Standalone Runtime Test",
                "data_level": "L2",
            },
        )
        assert code == 201 and body["engagement"]["engagement_id"] == "pure-fde-01"

        code, body, _ = _req(port, "GET", "/api/fde/engagements", headers={"X-Console-Token": token})
        assert code == 200 and len(body["items"]) == 1

        # 5. 超 3 MiB 外部回执请求头直接 413
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.putrequest("POST", "/api/fde/engagements/pure-fde-01/external-receipts")
            conn.putheader("Host", f"127.0.0.1:{port}")
            conn.putheader("X-Console-Token", token)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(3 * 1024 * 1024 + 128))
            conn.endheaders()
            resp = conn.getresponse()
            assert resp.status == 413
        finally:
            conn.close()

        # 6. 非规范目标拒绝 400
        code, _, _ = _req(port, "GET", "//api/fde/engagements")
        assert code == 400

        # 7. 优雅排空态 /readyz 返回 503 且 ready=False
        srv.begin_drain()
        code, body, _ = _req(port, "GET", "/readyz")
        assert code == 503 and body["ready"] is False
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)

    # 8. portal_only=True 严格物理隔离
    portal_srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    pport = portal_srv.server_address[1]
    pt = threading.Thread(target=portal_srv.serve_forever, daemon=True)
    pt.start()
    try:
        code, body, _ = _req(pport, "GET", "/portal/healthz")
        assert code == 200 and body["ok"] is True
        for forbidden_path in ("/healthz", "/fde/", "/api/fde/engagements"):
            code, _, _ = _req(pport, "GET", forbidden_path, headers={"X-Console-Token": token})
            assert code == 404, forbidden_path
        code, _, _ = _req(
            pport,
            "POST",
            "/api/fde/engagements",
            headers={"X-Console-Token": token},
            body={"engagement_id": "x"},
        )
        assert code == 404
    finally:
        portal_srv.shutdown()
        portal_srv.server_close()
        pt.join(timeout=3)


def _seed_engaged_with_evidence(data_dir: Path, eid: str = "l3-pack-01") -> tuple[str, str]:
    writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="t1",
        customer="QuantLab",
        title="L3 Compliance Pack Linkage",
        data_level="L2",
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-1",
        sow_ref="SOW-1",
        client_dri="owner@client.example",
        compliance_path="L2-isolated",
    )
    writer.create_ard(
        data_dir,
        eid,
        problem="Need deterministic replay verification",
        scope="Readonly replay + L3 signoff",
        non_goals=["No auto DDL"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "Replay verified", "verification": "pytest", "owner": "dri"}
        ],
    )
    writer.lock_ard(data_dir, eid, 1)
    ev_sha = hashlib.sha256(b"quant-lens-replay-report-v1").hexdigest()
    writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-replay-01",
        ac_ids=["AC-1"],
        kind="report",
        ref="reports/replay-01.md",
        sha256=ev_sha,
    )
    return eid, ev_sha


def test_compliance_pack_honest_l3_linkage_and_forgery_rejection(tmp_path: Path) -> None:
    """合规包实时联动 verify_l3_acceptance_file，并严拒伪造 l3_acceptance=true / 假 event_id。"""
    eid, ev_sha = _seed_engaged_with_evidence(tmp_path)
    ds_sha = hashlib.sha256(b"desensitized-dataset-v1").hexdigest()

    # 1. 未签认 L3 前：导出与验真均为 False
    pre_zip = tmp_path / "pre-l3.zip"
    res_pre = handover_bundle.export_compliance_pack(tmp_path, eid, pre_zip, audience="internal_review")
    assert res_pre["l3_acceptance"] is False and res_pre["dba_reviewed"] is False
    ver_pre = handover_bundle.verify_compliance_pack(pre_zip)
    assert ver_pre["valid"] is True and ver_pre["l3_acceptance"] is False and ver_pre["dba_reviewed"] is False

    # 2. 登记 domain_replay L3 独立复核（诚实保持 dba_reviewed=False）
    change_quota_realism.record_l3_acceptance(
        tmp_path,
        eid,
        review_track="domain_replay",
        replay_evidence_id="ev-replay-01",
        replay_evidence_sha256=ev_sha,
        replay_dataset_sha256=ds_sha,
        submitted_by="builder@fde.local",
        reviewer="qa@independent.local",
        reviewer_role="independent_domain_reviewer",
        approved_by="lead@fde.local",
        approved_by_role="fde_lead",
        sanitization_verified=True,
        note="Domain replay verified honestly without DBA claim",
    )

    # 3. 导出 internal_review 与 client 双包，均诚实反映 l3_acceptance=True, dba_reviewed=False
    int_zip = tmp_path / "post-l3-internal.zip"
    cli_zip = tmp_path / "post-l3-client.zip"
    res_int = handover_bundle.export_compliance_pack(tmp_path, eid, int_zip, audience="internal_review")
    res_cli = handover_bundle.export_compliance_pack(tmp_path, eid, cli_zip, audience="client")
    assert res_int["l3_acceptance"] is True and res_int["dba_reviewed"] is False
    assert res_int["regulatory_certification"] is False
    assert res_cli["l3_acceptance"] is True and res_cli["dba_reviewed"] is False

    ver_int = handover_bundle.verify_compliance_pack(int_zip)
    ver_cli = handover_bundle.verify_compliance_pack(cli_zip)
    assert ver_int["valid"] is True and ver_int["l3_acceptance"] is True and ver_int["dba_reviewed"] is False
    assert ver_cli["valid"] is True and ver_cli["l3_acceptance"] is True and ver_cli["dba_reviewed"] is False

    # 4. 阴性对照：篡改 pre-l3.zip 裸置 l3_acceptance=true 必被 verify_compliance_pack 拒收
    forged_zip = tmp_path / "forged-l3.zip"
    with zipfile.ZipFile(pre_zip, "r") as zin:
        members = {info.filename: zin.read(info.filename) for info in zin.infolist()}
    ev_doc = json.loads(members["compliance-evidence.json"].decode("utf-8"))
    ev_doc["l3_acceptance"] = True
    members["compliance-evidence.json"] = json.dumps(ev_doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
    man_name = handover_bundle.MANIFEST_FILENAME
    man = json.loads(members[man_name].decode("utf-8"))
    man["l3_acceptance"] = True
    for entry in man["files"]:
        if entry["path"] == "compliance-evidence.json":
            entry["sha256"] = hashlib.sha256(members["compliance-evidence.json"]).hexdigest()
            entry["bytes"] = len(members["compliance-evidence.json"])
    man["bundle_sha256"] = handover_bundle._compute_bundle_sha256(man["files"])
    members[man_name] = json.dumps(man, ensure_ascii=False, sort_keys=True).encode("utf-8")
    with zipfile.ZipFile(forged_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in members.items():
            zout.writestr(k, v)
    with pytest.raises(handover_bundle.BundleError) as exc_info:
        handover_bundle.verify_compliance_pack(forged_zip)
    assert exc_info.value.code == "integrity_error"

    # 5. 阴性对照：伪造不存在于 events.jsonl 哈希链中的 event_id 必被拒收
    forged_evt_zip = tmp_path / "forged-event-l3.zip"
    with zipfile.ZipFile(int_zip, "r") as zin:
        members2 = {info.filename: zin.read(info.filename) for info in zin.infolist()}
    ev_doc2 = json.loads(members2["compliance-evidence.json"].decode("utf-8"))
    ev_doc2["l3_signoff"]["event_id"] = "evt_forged_not_in_chain_0000"
    members2["compliance-evidence.json"] = json.dumps(ev_doc2, ensure_ascii=False, sort_keys=True).encode("utf-8")
    man2 = json.loads(members2[man_name].decode("utf-8"))
    for entry in man2["files"]:
        if entry["path"] == "compliance-evidence.json":
            entry["sha256"] = hashlib.sha256(members2["compliance-evidence.json"]).hexdigest()
            entry["bytes"] = len(members2["compliance-evidence.json"])
    man2["bundle_sha256"] = handover_bundle._compute_bundle_sha256(man2["files"])
    members2[man_name] = json.dumps(man2, ensure_ascii=False, sort_keys=True).encode("utf-8")
    with zipfile.ZipFile(forged_evt_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in members2.items():
            zout.writestr(k, v)
    with pytest.raises(handover_bundle.BundleError) as exc_info2:
        handover_bundle.verify_compliance_pack(forged_evt_zip)
    assert exc_info2.value.code == "integrity_error"


def test_v111_cleanup_dockerfile_and_changelog_version_sync() -> None:
    """架构清理、容器入口与 README/CHANGELOG 版本同步防漂移守卫。"""
    # L0 死包袱已清除
    assert not (REPO_ROOT / "console" / "tauri").exists()
    assert not (REPO_ROOT / "scripts" / "repair_duplicate_run_tasks.py").exists()
    assert (REPO_ROOT / "docs" / "archive").is_dir()

    # deploy/Dockerfile 使用纯净 scripts/fde_server.py 且不安装旧飞书 SDK lark-oapi
    df = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert 'ENTRYPOINT ["python", "scripts/fde_server.py"]' in df
    assert "lark-oapi" not in df

    # CHANGELOG.md 与 README.md / docs/README.md 最新版本号一致（根治版本漂移）
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(r"^## \[(v\d+\.\d+\.\d+)\]", changelog, flags=re.M)
    assert m, "CHANGELOG.md 缺少标准版本号标题"
    latest_ver = m.group(1)
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    docs_readme = (REPO_ROOT / "docs" / "README.md").read_text(encoding="utf-8")
    assert latest_ver in readme, f"README.md 版本漂移：未包含 {latest_ver}"
    assert latest_ver in docs_readme, f"docs/README.md 版本漂移：未包含 {latest_ver}"
