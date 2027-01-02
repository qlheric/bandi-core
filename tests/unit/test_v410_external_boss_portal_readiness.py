"""v4.10.0 外部老板验收端后端增量能力单测与阴性对照。

覆盖：
1. GET /api/portal/engagement 顶层投影（governance_tier_mode / solo_signoff_allowed / evidence_previews）与 snapshots.py 哈希零漂移；
2. GET /api/portal/evidence/{id}/preview 路径囚禁、MIME 白名单、安全响应头与越权/穿越/SVG/HTML 阻断；
3. solo_fast 单人老板终验（solo_owner_signoff）vs enterprise_strict 强双签隔离；
4. 离线验收包（.bandi-review.zip）导出验真、1 字节篡改拒收、快照漂移 409、非审批人 403 与合法回执原子入账（含 CLI 与 HTTP）；
5. bandi up --portal-only --lan --dry-run 四项安全自检与可复制 cloudflared/Nginx 配置片段；
6. portal_only=True 物理 404 隔离阴性对照。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from v2 import bandi_cli
from v2.fde import asgi_app, governance_tier, http_app as fde_http_app, store as fde_store, writer as fde_writer
from v2.fde.models import Evidence
from v2.portal import admin as portal_admin
from v2.portal import approvals as portal_approvals
from v2.portal import offline_review_pack as orp
from v2.portal import readiness as portal_readiness
from v2.portal import snapshots as portal_snapshots

# 最小合法 1x1 PNG 字节
_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _seed_project(
    tmp_path: Path,
    *,
    eid: str = "eng-manju-test",
    tier_mode: str = "solo_fast",
    with_assets: bool = True,
) -> dict[str, Any]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    fde_writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id=eid,
        customer="漫剧工作室",
        title="漫剧创作工作台重构",
        data_level="L1",
    )
    fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-01",
        sow_ref="SOW-01",
        client_dri="boss@manju.local",
        compliance_path="l1",
    )
    governance_tier.set_governance_tier(data_dir, eid, tier_mode, updated_by="fde@local")
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="旧演示页易丢库",
        scope="重构防崩工作台与精修卡片",
        non_goals=["不做视频剪辑"],
        acceptance=[
            {"ac_id": "AC-01", "statement": "数据防崩落盘", "verification": "自动化测试通过"},
            {"ac_id": "AC-02", "statement": "一键精修前后对比", "verification": "实图前后对比验收"},
        ],
    )
    fde_writer.lock_ard(data_dir, eid)

    eng_dir = fde_store.engagement_dir(data_dir, eid)
    assets_dir = eng_dir / "deliverables"
    assets_dir.mkdir(parents=True, exist_ok=True)

    if with_assets:
        png_file = assets_dir / "refine-compare.png"
        png_file.write_bytes(_PNG_1X1)
        md_file = assets_dir / "summary.md"
        md_file.write_text("# 精修对比说明\n控油去油腻感对比完成。\n", encoding="utf-8")
        svg_file = assets_dir / "bad.svg"
        svg_file.write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", encoding="utf-8")
        html_file = assets_dir / "bad.html"
        html_file.write_text("<html><body><script>alert(1)</script></body></html>", encoding="utf-8")
        spoof_png = assets_dir / "spoof.png"
        spoof_png.write_bytes(b"<svg onload=alert(1)></svg>")
        internal_png = assets_dir / "internal-only.png"
        internal_png.write_bytes(_PNG_1X1)

        outside_png = tmp_path / "outside-secret.png"
        outside_png.write_bytes(_PNG_1X1)

        for ev in (
            Evidence("ev-img", eid, ("AC-02",), "report", "deliverables/refine-compare.png", "a" * 64, "", "2027-01-01T00:00:00+00:00", "client"),
            Evidence("ev-md", eid, ("AC-01",), "report", "deliverables/summary.md", "b" * 64, "", "2027-01-01T00:00:00+00:00", "client"),
            Evidence("ev-svg", eid, ("AC-02",), "report", "deliverables/bad.svg", "c" * 64, "", "2027-01-01T00:00:00+00:00", "client"),
            Evidence("ev-html", eid, ("AC-02",), "report", "deliverables/bad.html", "d" * 64, "", "2027-01-01T00:00:00+00:00", "client"),
            Evidence("ev-spoof", eid, ("AC-02",), "report", "deliverables/spoof.png", "e" * 64, "", "2027-01-01T00:00:00+00:00", "client"),
            Evidence("ev-traversal", eid, ("AC-01",), "report", "../../outside-secret.png", "f" * 64, "", "2027-01-01T00:00:00+00:00", "client"),
            Evidence("ev-outside", eid, ("AC-01",), "report", str(outside_png), "1" * 64, "", "2027-01-01T00:00:00+00:00", "client"),
            Evidence("ev-internal", eid, ("AC-01",), "report", "deliverables/internal-only.png", "2" * 64, "", "2027-01-01T00:00:00+00:00", "internal"),
        ):
            fde_store.save_evidence(data_dir, ev)

    snap = portal_admin.publish_release(data_dir, eid, published_by="fde@local")
    inv_boss = portal_admin.issue_client_invite(
        data_dir,
        engagement_id=eid,
        email="boss@manju.local",
        name="漫剧老板",
        role="client_approver",
        created_by="fde@local",
        ttl_hours=72.0,
    )
    inv_viewer = portal_admin.issue_client_invite(
        data_dir,
        engagement_id=eid,
        email="viewer@manju.local",
        name="旁观同事",
        role="client_reviewer",
        created_by="fde@local",
        ttl_hours=72.0,
    )
    return {
        "data_dir": data_dir,
        "eid": eid,
        "snap": snap,
        "inv_boss": inv_boss,
        "inv_viewer": inv_viewer,
    }


def _redeem_portal(client: TestClient, token: str) -> str:
    resp = client.post("/api/portal/auth/redeem", json={"token": token})
    assert resp.status_code == 200, resp.text
    return str(resp.json()["csrf_token"])


def test_evidence_preview_security_and_snapshot_hash_stability(tmp_path: Path) -> None:
    ctx = _seed_project(tmp_path, tier_mode="solo_fast")
    data_dir: Path = ctx["data_dir"]
    eid: str = ctx["eid"]
    expected_sha = ctx["snap"].sha256

    # 快照白名单字段零变更
    assert portal_snapshots.EVIDENCE_FIELDS == ("evidence_id", "ac_ids", "kind", "ref", "sha256")
    assert portal_snapshots.current_snapshot_sha(data_dir, eid) == expected_sha

    app = asgi_app.create_asgi_app(fde_http_app.FdeApp(data_dir=data_dir), portal_only=True)
    client = TestClient(app)

    # 阴性对照 1：portal_only=True 物理隔离 /fde/ 与 /api/fde/
    assert client.get("/fde/").status_code == 404
    assert client.get("/api/fde/engagements").status_code == 404

    # 阴性对照 2：未登录访问成果预览 -> 401
    assert client.get("/api/portal/evidence/ev-img/preview").status_code == 401

    _redeem_portal(client, ctx["inv_boss"].token)

    # 顶层增量投影存在且不改变快照 SHA
    eng_resp = client.get("/api/portal/engagement")
    assert eng_resp.status_code == 200
    body = eng_resp.json()
    assert body["snapshot_sha256"] == expected_sha
    assert body["governance_tier_mode"] == "solo_fast"
    assert body["solo_signoff_allowed"] is True
    previews = body["evidence_previews"]
    assert previews["ev-img"]["preview_kind"] == "image"
    assert previews["ev-img"]["preview_url"] == "/api/portal/evidence/ev-img/preview"
    assert previews["ev-md"]["preview_kind"] == "text"
    assert "控油去油腻感" in previews["ev-md"]["text_excerpt"]
    # 危险/越权文件在投影中不提供可预览 URL
    assert previews["ev-svg"]["preview_url"] == ""
    assert previews["ev-html"]["preview_url"] == ""
    assert previews["ev-traversal"]["preview_url"] == ""
    assert previews["ev-outside"]["preview_url"] == ""
    assert "ev-internal" not in previews

    # 合法 PNG 预览：200 + 强安全响应头
    png_resp = client.get("/api/portal/evidence/ev-img/preview")
    assert png_resp.status_code == 200
    assert png_resp.content == _PNG_1X1
    assert png_resp.headers["content-type"].startswith("image/png")
    assert png_resp.headers["x-content-type-options"].lower() == "nosniff"
    assert "default-src 'none'" in png_resp.headers["content-security-policy"].lower()
    assert "no-store" in png_resp.headers["cache-control"].lower()

    # 合法 Markdown 预览
    md_resp = client.get("/api/portal/evidence/ev-md/preview")
    assert md_resp.status_code == 200
    assert "精修对比说明" in md_resp.text

    # 阴性对照：未公开 internal 证据 -> 404
    assert client.get("/api/portal/evidence/ev-internal/preview").status_code == 404
    # 阴性对照：SVG / HTML / 伪装 PNG -> 415
    assert client.get("/api/portal/evidence/ev-svg/preview").status_code == 415
    assert client.get("/api/portal/evidence/ev-html/preview").status_code == 415
    assert client.get("/api/portal/evidence/ev-spoof/preview").status_code == 415
    # 阴性对照：路径穿越与越出受控根目录 -> 403
    assert client.get("/api/portal/evidence/ev-traversal/preview").status_code == 403
    assert client.get("/api/portal/evidence/ev-outside/preview").status_code == 403


def test_solo_fast_single_owner_signoff_vs_enterprise_strict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 模拟零公网 SMTP 环境
    monkeypatch.delenv("PORTAL_SMTP_HOST", raising=False)

    # 1) solo_fast：允许单老板终验（无 approval_role、无 SMTP），但前提是全部 AC 已批准
    ctx_solo = _seed_project(tmp_path / "solo", eid="eng-solo", tier_mode="solo_fast", with_assets=False)
    app_solo = asgi_app.create_asgi_app(fde_http_app.FdeApp(data_dir=ctx_solo["data_dir"]), portal_only=True)
    client_solo = TestClient(app_solo)
    csrf = _redeem_portal(client_solo, ctx_solo["inv_boss"].token)
    sha = ctx_solo["snap"].sha256

    # AC 尚未全批准时尝试单人终验 -> 409 ac_not_all_approved
    r_premature = client_solo.post(
        "/api/portal/approvals/go-live",
        headers={"X-Portal-CSRF": csrf},
        json={"snapshot_sha256": sha, "decision": "approved", "auth_mode": "solo_owner_signoff"},
    )
    assert r_premature.status_code == 409
    assert r_premature.json()["error"]["code"] == "ac_not_all_approved"

    # 批准全部 AC（批签含诚实确认）
    r_batch = client_solo.post(
        "/api/portal/ac-approvals/batch",
        headers={"X-Portal-CSRF": csrf},
        json={
            "expected_snapshot_sha256": sha,
            "honesty_gaps_acknowledged": True,
            "decisions": [
                {"ac_id": "AC-01", "decision": "approved", "comment": "认可"},
                {"ac_id": "AC-02", "decision": "approved", "comment": "效果图满意"},
            ],
        },
    )
    assert r_batch.status_code == 200, r_batch.text

    # 全部 AC 批准后单人终验一步成功
    r_final = client_solo.post(
        "/api/portal/approvals/go-live",
        headers={"X-Portal-CSRF": csrf},
        json={
            "snapshot_sha256": sha,
            "decision": "approved",
            "auth_mode": "solo_owner_signoff",
            "comment": "本期交付确认完成",
        },
    )
    assert r_final.status_code == 200, r_final.text
    assert r_final.json()["status"]["state"] == "approved"
    assert r_final.json()["status"]["solo_owner"]["decision"] == "approved"
    rd = portal_readiness.client_readiness(ctx_solo["data_dir"], "eng-solo")
    assert rd["ready"] is True
    assert rd["go_live_state"] == "approved"

    # 阴性对照：client_reviewer 无法提交 solo_owner_signoff -> 403
    client_viewer = TestClient(app_solo)
    csrf_v = _redeem_portal(client_viewer, ctx_solo["inv_viewer"].token)
    r_viewer = client_viewer.post(
        "/api/portal/approvals/go-live",
        headers={"X-Portal-CSRF": csrf_v},
        json={"snapshot_sha256": sha, "decision": "approved", "auth_mode": "solo_owner_signoff"},
    )
    assert r_viewer.status_code == 403

    # 2) enterprise_strict：严禁 solo_owner_signoff -> 403 solo_signoff_forbidden，且无 SMTP 保持 503
    ctx_ent = _seed_project(tmp_path / "ent", eid="eng-ent", tier_mode="enterprise_strict", with_assets=False)
    app_ent = asgi_app.create_asgi_app(fde_http_app.FdeApp(data_dir=ctx_ent["data_dir"]), portal_only=True)
    client_ent = TestClient(app_ent)
    csrf_e = _redeem_portal(client_ent, ctx_ent["inv_boss"].token)
    sha_e = ctx_ent["snap"].sha256

    r_ent_solo = client_ent.post(
        "/api/portal/approvals/go-live",
        headers={"X-Portal-CSRF": csrf_e},
        json={"snapshot_sha256": sha_e, "decision": "approved", "auth_mode": "solo_owner_signoff"},
    )
    assert r_ent_solo.status_code == 403
    assert r_ent_solo.json()["error"]["code"] == "solo_signoff_forbidden"

    r_ent_default = client_ent.post(
        "/api/portal/approvals/go-live",
        headers={"X-Portal-CSRF": csrf_e},
        json={"snapshot_sha256": sha_e, "decision": "approved"},
    )
    assert r_ent_default.status_code == 503
    assert r_ent_default.json()["error"]["code"] == "smtp_not_configured"


def test_offline_review_pack_export_tamper_detection_and_atomic_receipt_import(tmp_path: Path) -> None:
    ctx = _seed_project(tmp_path, tier_mode="solo_fast", with_assets=True)
    data_dir: Path = ctx["data_dir"]
    eid: str = ctx["eid"]
    sha = ctx["snap"].sha256

    # 通过 FDE 内部 HTTP 导出离线验收包（仅包含安全白名单成品图与文本，不含 SVG/HTML/内部图）
    fde_app = fde_http_app.FdeApp(data_dir=data_dir)
    console_token = fde_app.get_token()
    app = asgi_app.create_asgi_app(fde_app, portal_only=False)
    client = TestClient(app)
    hdrs = {"X-Console-Token": console_token}

    r_export = client.get(f"/api/fde/engagements/{eid}/portal/review-pack", headers=hdrs)
    assert r_export.status_code == 200
    assert r_export.headers["content-type"].startswith("application/zip")
    assert r_export.headers["x-bandi-snapshot-sha256"] == sha

    pack_bytes = r_export.content
    verified = orp.verify_offline_review_pack(pack_bytes)
    assert verified["ok"] is True
    assert verified["snapshot_sha256"] == sha
    with zipfile.ZipFile(io.BytesIO(pack_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "portal-view.json" in names
        assert "attestation.json" in names
        assert "assets/ev-img.png" in names
        assert "assets/ev-md.md" in names
        assert not any(n.endswith(".svg") or n.endswith(".html") or "internal" in n for n in names)

    # 阴性对照 1：篡改验收包内成品图 1 字节 -> fail-closed pack_tampered
    tampered_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(pack_bytes), "r") as zin, zipfile.ZipFile(tampered_buf, "w") as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "assets/ev-img.png":
                raw = raw[:-1] + bytes([raw[-1] ^ 0x01])
            zout.writestr(item, raw)
    with pytest.raises(orp.OfflineReviewPackError) as exc_pack:
        orp.verify_offline_review_pack(tampered_buf.getvalue())
    assert exc_pack.value.code == "pack_tampered"

    # 构造合法签收回执
    valid_receipt = orp.build_signed_receipt_payload(
        engagement_id=eid,
        snapshot_sha256=sha,
        signer_email="boss@manju.local",
        signer_name="漫剧老板",
        governance_tier_mode="solo_fast",
        ac_decisions=[
            {"ac_id": "AC-01", "decision": "approved", "comment": "数据库防崩确认", "signature_meaning": "approval"},
            {"ac_id": "AC-02", "decision": "approved", "comment": "精修对比图满意", "signature_meaning": "approval"},
        ],
        final_signoff={"decision": "approved", "comment": "离线终验确认通过", "signature_meaning": "approval"},
        honesty_gaps_acknowledged=True,
    )

    # 阴性对照 2：篡改回执 1 字节（未重算摘要）-> HTTP 409 receipt_tampered，零条落盘
    tampered_receipt = dict(valid_receipt)
    tampered_receipt["signer_name"] = "漫剧老板X"
    r_bad_sig = client.post(
        f"/api/fde/engagements/{eid}/portal/import-receipt",
        headers=hdrs,
        json={"receipt": tampered_receipt},
    )
    assert r_bad_sig.status_code == 409
    assert r_bad_sig.json()["error"]["code"] == "receipt_tampered"
    assert portal_approvals.list_approvals(data_dir, eid) == []

    # 阴性对照 3：非审批人（client_reviewer）签署回执 -> HTTP 403 signer_forbidden
    viewer_receipt = orp.build_signed_receipt_payload(
        engagement_id=eid,
        snapshot_sha256=sha,
        signer_email="viewer@manju.local",
        signer_name="旁观同事",
        governance_tier_mode="solo_fast",
        ac_decisions=[{"ac_id": "AC-01", "decision": "approved", "comment": "ok"}],
        honesty_gaps_acknowledged=True,
    )
    r_bad_signer = client.post(
        f"/api/fde/engagements/{eid}/portal/import-receipt",
        headers=hdrs,
        json={"receipt": viewer_receipt},
    )
    assert r_bad_signer.status_code == 403
    assert r_bad_signer.json()["error"]["code"] == "signer_forbidden"

    # 阴性对照 4：快照哈希漂移 -> HTTP 409 snapshot_stale
    stale_receipt = orp.build_signed_receipt_payload(
        engagement_id=eid,
        snapshot_sha256="0" * 64,
        signer_email="boss@manju.local",
        signer_name="漫剧老板",
        governance_tier_mode="solo_fast",
        ac_decisions=[{"ac_id": "AC-01", "decision": "approved", "comment": "ok"}],
        honesty_gaps_acknowledged=True,
    )
    r_stale = client.post(
        f"/api/fde/engagements/{eid}/portal/import-receipt",
        headers=hdrs,
        json={"receipt": stale_receipt},
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "snapshot_stale"

    # 正向闭环：合法回执原子导入入账
    r_ok = client.post(
        f"/api/fde/engagements/{eid}/portal/import-receipt",
        headers=hdrs,
        json={"receipt": valid_receipt},
    )
    assert r_ok.status_code == 200, r_ok.text
    imp = r_ok.json()["import_result"]
    assert imp["ac_imported_count"] == 2
    assert imp["final_signoff_recorded"] is True
    assert imp["readiness"]["ready"] is True

    # CLI 冒烟：bandi portal export-review-pack & import-receipt
    out_zip = tmp_path / "cli-export.bandi-review.zip"
    rc_exp = bandi_cli.main([
        "portal", "export-review-pack", eid, "--data-dir", str(data_dir), "--out", str(out_zip), "--json",
    ])
    assert rc_exp == 0
    assert out_zip.is_file()
    assert orp.verify_offline_review_pack(out_zip)["ok"] is True

    rcpt_file = tmp_path / "boss.bandi-receipt.json"
    rcpt_file.write_text(json.dumps(valid_receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    rc_imp = bandi_cli.main([
        "portal", "import-receipt", eid, "--data-dir", str(data_dir), "--receipt", str(rcpt_file), "--json",
    ])
    assert rc_imp == 0


def test_bandi_up_portal_only_lan_dry_run_outputs_checklist_and_snippets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "up-data"
    for key in (
        "PORTAL_TLS_CERTFILE",
        "PORTAL_TLS_KEYFILE",
        "PORTAL_TRUST_PROXY",
        "PORTAL_TRUSTED_PROXIES",
        "PORTAL_COOKIE_SECURE",
        "PORTAL_PUBLIC_BASE_URL",
        "PORTAL_ALLOWED_HOSTS",
        "PORTAL_ALLOWED_ORIGINS",
    ):
        monkeypatch.delenv(key, raising=False)

    # 1) 缺前提 -> exit 2 但带 4 项自检清单、隔离声明与最小配置模板
    rc_fail = bandi_cli.main([
        "up", "--portal-only", "--lan", "--dry-run", "--data-dir", str(data_dir), "--port", "18087", "--json",
    ])
    assert rc_fail == 2
    fail_out = json.loads(capsys.readouterr().out)
    assert fail_out["ok"] is False
    assert len(fail_out["exposure_checklist"]) == 4
    assert any(not item["passed"] for item in fail_out["exposure_checklist"])
    assert "404" in fail_out["isolation_guarantee"]
    assert "cloudflared tunnel" in fail_out["snippets"]["cloudflared"]
    assert "location /fde/" in fail_out["snippets"]["nginx_https"]

    # 2) 配齐 4 项前提 -> exit 0 且 4 项全 PASS
    monkeypatch.setenv("PORTAL_TRUST_PROXY", "1")
    monkeypatch.setenv("PORTAL_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("PORTAL_COOKIE_SECURE", "1")
    monkeypatch.setenv("PORTAL_PUBLIC_BASE_URL", "https://review.manju.example.com")
    monkeypatch.setenv("PORTAL_ALLOWED_HOSTS", "review.manju.example.com")
    monkeypatch.setenv("PORTAL_ALLOWED_ORIGINS", "https://review.manju.example.com")

    rc_ok = bandi_cli.main([
        "up", "--portal-only", "--lan", "--dry-run", "--data-dir", str(data_dir), "--port", "18087", "--json",
    ])
    assert rc_ok == 0
    ok_out = json.loads(capsys.readouterr().out)
    assert ok_out["ok"] is True
    assert len(ok_out["exposure_checklist"]) == 4
    assert all(item["passed"] for item in ok_out["exposure_checklist"])
    assert "404" in ok_out["isolation_guarantee"]
    assert "review.manju.example.com" in ok_out["snippets"]["nginx_https"]


def test_portal_desktop_physical_isolation_and_rust_python_receipt_roundtrip(tmp_path: Path) -> None:
    """验证 portal-desktop/ 物理不含任何内部 /fde/ 源码，并用真实编译的 bandi-portal.exe 跑通 Python<->Rust 离线验真签收闭环。"""
    import subprocess

    repo_root = Path(__file__).resolve().parent.parent.parent
    desktop_dir = repo_root / "portal-desktop"
    assert (desktop_dir / "src-tauri" / "Cargo.toml").is_file()
    assert (desktop_dir / "src-tauri" / "tauri.conf.json").is_file()

    # 1) 物理零 /fde/ 隔离守卫：portal-desktop/src-tauri/src 下不引用任何内部工作台路由或源码
    for rs_file in (desktop_dir / "src-tauri" / "src").rglob("*.rs"):
        src = rs_file.read_text(encoding="utf-8")
        assert "/api/fde/" not in src, f"portal-desktop 违规包含 /api/fde/: {rs_file}"
        assert "fde-ui" not in src, f"portal-desktop 违规引用 fde-ui: {rs_file}"

    # 2) 若本机已构建真实 Windows 可执行文件 bandi-portal.exe，则执行跨语言验真 + 1 字节篡改拒收 + 签收互导闭环
    exe = desktop_dir / "src-tauri" / "target" / "release" / "bandi-portal.exe"
    if not exe.is_file():
        pytest.skip("bandi-portal.exe 尚未构建（执行 scripts/build_portal_desktop.ps1 后自动覆盖）")

    ctx = _seed_project(tmp_path, eid="eng-rust-py-rt", tier_mode="solo_fast", with_assets=True)
    data_dir: Path = ctx["data_dir"]
    eid: str = ctx["eid"]

    pack_zip = tmp_path / "manju.bandi-review.zip"
    exported = orp.export_offline_review_pack(data_dir, eid, out_path=pack_zip)
    assert pack_zip.is_file()

    # Rust 端校验 Python 导出的合法离线包 -> exit 0
    v_ok = subprocess.run([str(exe), "--verify-pack", str(pack_zip)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert v_ok.returncode == 0, v_ok.stderr
    v_payload = json.loads(v_ok.stdout)
    assert v_payload["ok"] is True
    assert v_payload["snapshot_sha256"] == exported["snapshot_sha256"]

    # 阴性对照：1 字节篡改 zip 内交付图片 -> Rust 端必须非 0 拒绝
    tampered_zip = tmp_path / "tampered.bandi-review.zip"
    with zipfile.ZipFile(pack_zip, "r") as zin, zipfile.ZipFile(tampered_zip, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename.startswith("assets/"):
                raw = raw[:-1] + bytes([raw[-1] ^ 0xFF])
            zout.writestr(info, raw)
    v_bad = subprocess.run([str(exe), "--verify-pack", str(tampered_zip)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert v_bad.returncode != 0

    # Rust 端签发 canonical SHA-256 防篡改签收回执 (.bandi-receipt.json)
    receipt_input = tmp_path / "receipt-input.json"
    receipt_input.write_text(
        json.dumps(
            {
                "schema_version": orp.OFFLINE_RECEIPT_SCHEMA,
                "engagement_id": eid,
                "snapshot_sha256": exported["snapshot_sha256"],
                "signer_email": "boss@manju.local",
                "signer_name": "漫剧老板",
                "governance_tier_mode": "solo_fast",
                "honesty_gaps_acknowledged": True,
                "signed_at": "2027-01-02T09:00:00+00:00",
                "ac_decisions": [
                    {"ac_id": "AC-01", "decision": "approved", "comment": "Rust 离线核验通过"},
                    {"ac_id": "AC-02", "decision": "approved", "comment": "精修对比图满意"},
                ],
                "final_signoff": {
                    "decision": "approved",
                    "comment": "双击客户端离线确认终验通过",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    receipt_out = tmp_path / "rust-signed.bandi-receipt.json"
    s_ok = subprocess.run(
        [
            str(exe),
            "--sign-receipt",
            str(receipt_input),
            "--out",
            str(receipt_out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert s_ok.returncode == 0, s_ok.stderr
    assert receipt_out.is_file()

    # Python 端验真并原子回导入账 Rust 签出的回执 -> readiness.ready == True
    rust_receipt = json.loads(receipt_out.read_text(encoding="utf-8"))
    imp = orp.import_offline_review_receipt(data_dir, eid, rust_receipt)
    assert imp["ac_imported_count"] == 2
    assert imp["final_signoff_recorded"] is True
    assert imp["readiness"]["ready"] is True
    assert imp["readiness"]["go_live_state"] == "approved"

    # 阴性对照：篡改 Rust 签出回执中的任意 1 个字 -> Python 端必须拒收
    bad_receipt = json.loads(receipt_out.read_text(encoding="utf-8"))
    bad_receipt["final_signoff"]["comment"] = "被恶意篡改后的意见"
    with pytest.raises(orp.OfflineReviewPackError) as exc_info:
        orp.import_offline_review_receipt(data_dir, eid, bad_receipt)
    assert exc_info.value.code == "receipt_tampered"
