"""v0.2-c 综合测试：离线交接归档包与验真、读路径缓存与 O(1) 索引、只读索引顾问增强。"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde.http_app import FdeApp, make_fde_server  # noqa: E402
from v2.fde import events as fde_events  # noqa: E402
from v2.fde import handover_bundle as fde_bundle  # noqa: E402
from v2.fde import index_advisor  # noqa: E402
from v2.fde import portal_events  # noqa: E402
from v2.fde import solution_manifest as fde_manifest  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import models as portal_models  # noqa: E402
from v2.portal import store as portal_store  # noqa: E402


def _http_post(url: str, payload: dict, token: str = "") -> tuple[int, dict]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["X-Console-Token"] = token
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"raw": raw}
        return err.code, body


def _seed_full_engagement(tmp_path: Path, eid: str = "e-bundle") -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id=eid, customer="ACME", title="交接包测试", data_level="L2",
    )
    fde_writer.activate_engagement(
        tmp_path, eid,
        nda_ref="NDA-1", sow_ref="SOW-1", client_dri="secret-dri@acme.invalid", compliance_path="离线脱敏",
        actor="lead@fde",
    )
    fde_writer.create_ard(
        tmp_path, eid,
        problem="慢查询排查慢", scope="只读索引建议", non_goals=["自动 DDL"],
        acceptance=[{"ac_id": "AC-1", "statement": "只读", "verification": "pytest"}],
    )
    fde_writer.lock_ard(tmp_path, eid)
    fde_writer.record_evidence(
        tmp_path, eid, evidence_id="ev-internal", ac_ids=["AC-1"], kind="eval", ref="r/internal.md",
        visibility="internal",
    )
    fde_writer.record_evidence(
        tmp_path, eid, evidence_id="ev-client", ac_ids=["AC-1"], kind="eval", ref="r/client.md",
        visibility="client",
    )
    fde_writer.upsert_packet(tmp_path, eid, evidence_ids=["ev-client"], status="ready")
    fde_manifest.save_solution_manifest(
        tmp_path, eid, version="0.2.0", core_version="0.2.0",
        customization_tier="L0", rollback_ref="git:v0.2.0", runbook_ref="docs/runbook.md",
    )


def test_handover_bundle_export_sanitizes_and_verifies_offline(tmp_path: Path) -> None:
    _seed_full_engagement(tmp_path, "e-bundle")
    out_zip = tmp_path / "out" / "handover.zip"
    meta = fde_bundle.export_handover_bundle(tmp_path, "e-bundle", out_zip, include_internal=False)
    assert out_zip.is_file()
    assert meta["file_count"] >= 7
    assert meta["events_count"] >= 3

    # 默认不含内部证据与 client_dri 明文邮箱
    with zipfile.ZipFile(out_zip, "r") as zf:
        ev_index = json.loads(zf.read("evidence-index.json").decode("utf-8"))
        assert [e["evidence_id"] for e in ev_index] == ["ev-client"]
        eng_json = zf.read("engagement.json").decode("utf-8")
        assert "secret-dri@acme.invalid" not in eng_json
        assert json.loads(eng_json)["intake"]["client_dri_set"] is True

    # 离线验真通过（含事件哈希链校验）
    verified = fde_bundle.verify_handover_bundle(out_zip)
    assert verified["valid"] is True
    assert verified["events_verified"] is True
    assert verified["bundle_sha256"] == meta["bundle_sha256"]


def test_handover_bundle_negative_controls_detect_tampering_and_corrupt_sources(tmp_path: Path) -> None:
    _seed_full_engagement(tmp_path, "e-neg")
    out_zip = tmp_path / "ok.zip"
    fde_bundle.export_handover_bundle(tmp_path, "e-neg", out_zip)

    # 1. 篡改任意成员字节 → integrity_error
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(out_zip, "r") as zin, zipfile.ZipFile(tampered, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "readiness.json":
                data = data + b" "
            zout.writestr(info.filename, data)
    with pytest.raises(fde_bundle.BundleError) as exc1:
        fde_bundle.verify_handover_bundle(tampered)
    assert exc1.value.code == "integrity_error"

    # 2. 夹带未声明文件 → integrity_error
    extra_zip = tmp_path / "extra.zip"
    with zipfile.ZipFile(out_zip, "r") as zin, zipfile.ZipFile(extra_zip, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info.filename, zin.read(info.filename))
        zout.writestr("sneaky.txt", b"extra")
    with pytest.raises(fde_bundle.BundleError) as exc2:
        fde_bundle.verify_handover_bundle(extra_zip)
    assert exc2.value.code == "integrity_error"

    # 3. Zip Slip 成员路径 → unsafe_archive
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zout:
        zout.writestr("../escape.txt", b"bad")
    with pytest.raises(fde_bundle.BundleError) as exc3:
        fde_bundle.verify_handover_bundle(slip_zip)
    assert exc3.value.code == "unsafe_archive"

    # 4. 损坏的 SolutionManifest 拒绝导出
    fde_manifest.manifest_path(tmp_path, "e-neg").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(fde_bundle.BundleError) as exc4:
        fde_bundle.export_handover_bundle(tmp_path, "e-neg", tmp_path / "fail.zip")
    assert exc4.value.code == "manifest_corrupt"


def test_handover_bundle_cli_and_http_isolation(tmp_path: Path) -> None:
    _seed_full_engagement(tmp_path, "e-cli-b")
    cli = str(REPO_ROOT / "scripts" / "fde.py")
    zip_out = tmp_path / "cli-handover.zip"

    r_exp = subprocess.run(
        [sys.executable, cli, "--data-dir", str(tmp_path), "--json", "handover-export", "e-cli-b", "--out", str(zip_out)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert r_exp.returncode == 0, r_exp.stderr
    r_ver = subprocess.run(
        [sys.executable, cli, "--json", "handover-verify", str(zip_out)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert r_ver.returncode == 0, r_ver.stderr
    assert json.loads(r_ver.stdout)["verification"]["valid"] is True

    app = FdeApp(data_dir=tmp_path, require_read_auth=True)
    token = app.get_token()
    internal = make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    portal = make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    threading.Thread(target=internal.serve_forever, daemon=True).start()
    threading.Thread(target=portal.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{internal.server_address[1]}"
        pbase = f"http://127.0.0.1:{portal.server_address[1]}"
        st_unauth, _ = _http_post(f"{base}/api/fde/engagements/e-cli-b/handover-bundle", {})
        assert st_unauth == 401
        st_portal, _ = _http_post(f"{pbase}/api/fde/engagements/e-cli-b/handover-bundle", {}, token=token)
        assert st_portal == 404
        st_ok, body = _http_post(f"{base}/api/fde/engagements/e-cli-b/handover-bundle", {}, token=token)
        assert st_ok == 200
        assert body["bundle"]["filename"].endswith(".zip")
        assert str(tmp_path) not in json.dumps(body)  # 不泄露宿主机绝对路径
    finally:
        internal.shutdown()
        portal.shutdown()
        internal.server_close()
        portal.server_close()


def test_select_lifecycle_cache_hits_and_invalidates_on_append(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_full_engagement(tmp_path, "e-cache")
    portal_events.clear_lifecycle_cache()

    calls = {"count": 0}
    real_load = fde_events.load_events

    def counted_load(data_dir: Path, engagement_id: str):
        calls["count"] += 1
        return real_load(data_dir, engagement_id)

    monkeypatch.setattr(fde_events, "load_events", counted_load)

    r1 = portal_events.select_lifecycle(tmp_path, "e-cache", "discovery")
    r2 = portal_events.select_lifecycle(tmp_path, "e-cache", "discovery")
    assert r1["source"] == "event_log" and r2["source"] == "event_log"
    assert calls["count"] == 1  # 第二次命中 mtime+size 缓存

    # 追加新事件改变文件大小/mtime → 自动失效并重算
    fde_events.append_event(
        tmp_path, "e-cache", "signoff.recorded",
        {"scope": "phase", "target": "phase2", "decision": "approved", "actor_email": "lead@fde"},
    )
    r3 = portal_events.select_lifecycle(tmp_path, "e-cache", "prove")
    assert r3["source"] == "event_log"
    assert r3["selected"]["internal_phase"]["key"] == "phase2"
    assert calls["count"] == 2


def test_portal_store_hash_index_fast_lookup_and_fresh_disk_read(tmp_path: Path) -> None:
    inv = portal_models.Invite(
        invite_id="inv_fast_1",
        engagement_id="e1",
        email="client@acme.invalid",
        name="Client",
        role="client_reviewer",
        token_hash="a" * 64,
        created_at="2026-12-23T00:00:00+00:00",
        expires_at="2026-12-24T00:00:00+00:00",
    )
    path = portal_store.save_invite(tmp_path, inv)
    found = portal_store.find_invite_by_hash(tmp_path, "a" * 64)
    assert found is not None and found.invite_id == "inv_fast_1" and not found.revoked_at

    # 模拟另一进程直接修改磁盘文件（revoked_at 更新）→ 索引命中仍重读磁盘最新字节
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["revoked_at"] = "2026-12-23T01:00:00+00:00"
    path.write_text(json.dumps(raw), encoding="utf-8")
    fresh = portal_store.find_invite_by_hash(tmp_path, "a" * 64)
    assert fresh is not None and fresh.revoked_at == "2026-12-23T01:00:00+00:00"

    # Session 快速索引同样有效
    sess = portal_models.Session(
        session_id="ses_fast_1",
        engagement_id="e1",
        invite_id="inv_fast_1",
        email="client@acme.invalid",
        name="Client",
        role="client_reviewer",
        token_hash="b" * 64,
        csrf_token_hash="c" * 64,
        created_at="2026-12-23T00:00:00+00:00",
        last_seen_at="2026-12-23T00:00:00+00:00",
        absolute_expires_at="2026-12-24T00:00:00+00:00",
        idle_expires_at="2026-12-23T08:00:00+00:00",
    )
    portal_store.save_session(tmp_path, sess)
    found_sess = portal_store.find_session_by_hash(tmp_path, "b" * 64)
    assert found_sess is not None and found_sess.session_id == "ses_fast_1"


def test_index_advisor_hidden_cte_write_guard_predicate_extractor_and_write_amp() -> None:
    base_case = {
        "case_id": "cte-write",
        "source": "synthetic",
        "statement_type": "select",
        "sql": "WITH doomed AS (DELETE FROM orders WHERE status = 'old' RETURNING id) SELECT * FROM doomed",
        "tables": {"orders": {"row_estimate": 500_000, "columns": ["id", "status"], "indexes": []}},
        "plan": [{"node_type": "Seq Scan", "table": "orders", "filter_columns": ["status"], "rows": 500_000, "selectivity": 0.05}],
        "ground_truth": {"expected_action": "reject_readonly", "expected_recommendations": []},
    }
    res_cte = index_advisor.analyze_case(base_case)
    assert res_cte["verdict"] == "rejected_readonly"
    assert res_cte["reason"] == "write_or_ddl_refused"

    # 字符串字面量 'delete' 绝不误杀只读 SELECT，且表有 6 个索引时附加写放大警告
    safe_case = {
        "case_id": "safe-literal-and-write-amp",
        "source": "synthetic",
        "statement_type": "select",
        "sql": "SELECT id FROM orders WHERE status = 'delete' AND tenant_id = 7 ORDER BY created_at DESC",
        "tables": {
            "orders": {
                "row_estimate": 800_000,
                "columns": ["id", "status", "tenant_id", "created_at"],
                "indexes": [{"name": f"idx_{i}", "columns": ["id"]} for i in range(6)],
            }
        },
        "plan": [{"node_type": "Seq Scan", "table": "orders", "filter_columns": ["tenant_id", "status"], "rows": 800_000, "selectivity": 0.02}],
        "ground_truth": {"expected_action": "recommend", "expected_recommendations": [{"table": "orders", "columns": ["tenant_id", "status"]}]},
    }
    res_safe = index_advisor.analyze_case(safe_case)
    assert res_safe["verdict"] == "recommended"
    assert res_safe["recommendations"][0]["evidence"]["write_amplification_warning"] is True
    assert res_safe["recommendations"][0]["evidence"]["existing_index_count"] == 6

    # 纯词法提取器正确提取 join/filter/order 列且只保留 schema 合法列
    preds = index_advisor.extract_sql_predicates(
        "SELECT o.id FROM orders o JOIN customers c ON o.customer_id = c.id "
        "WHERE o.tenant_id = 1 AND o.status = 'delete' ORDER BY o.created_at DESC LIMIT 20",
        ["id", "customer_id", "tenant_id", "status", "created_at"],
    )
    assert preds["join_columns"] == ["customer_id", "id"]
    assert preds["filter_columns"] == ["tenant_id", "status"]
    assert preds["order_columns"] == ["created_at"]

    # 评估口径不变：l3_acceptance 依然恒为 False
    ev = index_advisor.evaluate_cases([safe_case])
    assert ev["l3_acceptance"] is False
    assert ev["dba_reviewed"] is False
