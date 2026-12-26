"""v0.2-b：SolutionManifest 领域对象、CLI 与内部 HTTP API 测试（D-014 / D-015 / D-038）。"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde.http_app import FdeApp, make_fde_server  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import solution_manifest as fde_manifest  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402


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


def test_solution_manifest_validation_tiers_and_l3_upgrade_rule(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e1", customer="ACME", title="索引顾问",
    )
    # 尚未配置时 load 返回 None，detail 投影为 None
    assert fde_manifest.load_solution_manifest(tmp_path, "e1") is None
    assert fde_api.engagement_detail(tmp_path, "e1")["solution_manifest"] is None

    # L0 合法保存 → upgrade_supported=True
    m0 = fde_manifest.save_solution_manifest(
        tmp_path,
        "e1",
        version="0.1.0",
        core_version="0.2.0",
        customization_tier="L0",
        deliverable_kind="agent_app",
        rollback_ref="git:v0.1.0",
        runbook_ref="docs/runbook.md",
    )
    assert m0["upgrade_supported"] is True
    loaded = fde_api.engagement_detail(tmp_path, "e1")["solution_manifest"]
    assert loaded is not None and loaded["status"] == "valid" and loaded["version"] == "0.1.0"

    # L2 缺扩展 → 拒绝
    with pytest.raises(fde_manifest.ManifestError) as exc_l2:
        fde_manifest.save_solution_manifest(
            tmp_path, "e1", version="0.2.0", core_version="0.2.0",
            customization_tier="L2", rollback_ref="git:v0.1.0",
        )
    assert exc_l2.value.code == "invalid"

    # L3 Fork → upgrade_supported 恒为 False（即使 validate 输入伪造 True）
    validated_l3 = fde_manifest.validate_solution_manifest(
        {
            "engagement_id": "e1",
            "version": "1.0.0-rc.1",
            "core_version": "0.2.0",
            "customization_tier": "L3",
            "deliverable_kind": "agent_app",
            "rollback_ref": "git:v0.1.0",
            "upgrade_supported": True,
        }
    )
    assert validated_l3["upgrade_supported"] is False

    # 非 SemVer 版本被拒
    with pytest.raises(fde_manifest.ManifestError) as exc_ver:
        fde_manifest.save_solution_manifest(
            tmp_path, "e1", version="v1", core_version="0.2.0",
            customization_tier="L0", rollback_ref="git:v0.1.0",
        )
    assert exc_ver.value.code == "invalid"


def test_solution_manifest_corrupt_file_fails_closed_without_breaking_detail(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e-bad", customer="ACME", title="坏清单",
    )
    path = fde_manifest.manifest_path(tmp_path, "e-bad")
    path.write_text("{not-json", encoding="utf-8")

    detail = fde_api.engagement_detail(tmp_path, "e-bad")
    sm = detail["solution_manifest"]
    assert sm is not None
    assert sm["present"] is True
    assert sm["status"] == "corrupt"
    assert sm["upgrade_supported"] is False
    assert sm["error"] == "manifest_corrupt"


def test_solution_manifest_cli_and_http_routes_with_portal_only_isolation(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e-http", customer="ACME", title="HTTP清单",
    )
    cli = str(REPO_ROOT / "scripts" / "fde.py")
    r_save = subprocess.run(
        [
            sys.executable, cli, "--data-dir", str(tmp_path), "--json",
            "manifest-save", "e-http",
            "--version", "0.2.0",
            "--core-version", "0.2.0",
            "--tier", "L1",
            "--rollback-ref", "scripts/rollback.ps1",
        ],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert r_save.returncode == 0, r_save.stderr
    assert json.loads(r_save.stdout)["solution_manifest"]["customization_tier"] == "L1"

    r_show = subprocess.run(
        [sys.executable, cli, "--data-dir", str(tmp_path), "--json", "manifest-show", "e-http"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert r_show.returncode == 0, r_show.stderr
    assert json.loads(r_show.stdout)["solution_manifest"]["status"] == "valid"

    app = FdeApp(data_dir=tmp_path, require_read_auth=True)
    token = app.get_token()
    internal = make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    portal = make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    t1 = threading.Thread(target=internal.serve_forever, daemon=True)
    t2 = threading.Thread(target=portal.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        base = f"http://127.0.0.1:{internal.server_address[1]}"
        pbase = f"http://127.0.0.1:{portal.server_address[1]}"
        body = {
            "version": "0.3.0",
            "core_version": "0.2.0",
            "customization_tier": "L2",
            "deliverable_kind": "agent_app",
            "extensions": [{"name": "pg-idx", "version": "0.1.0"}],
            "rollback_ref": "git:v0.2.0",
            "runbook_ref": "docs/runbook.md",
        }
        # 无 token → 401
        st_no_auth, _ = _http_post(f"{base}/api/fde/engagements/e-http/manifest", body)
        assert st_no_auth == 401
        # portal-only → 404
        st_portal, _ = _http_post(f"{pbase}/api/fde/engagements/e-http/manifest", body, token=token)
        assert st_portal == 404
        # 内部带 token → 200
        st_ok, resp_ok = _http_post(f"{base}/api/fde/engagements/e-http/manifest", body, token=token)
        assert st_ok == 200
        assert resp_ok["solution_manifest"]["version"] == "0.3.0"
        assert resp_ok["solution_manifest"]["upgrade_supported"] is True
    finally:
        internal.shutdown()
        portal.shutdown()
        internal.server_close()
        portal.server_close()
