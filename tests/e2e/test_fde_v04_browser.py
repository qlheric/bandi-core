"""v0.4-b：覆盖 v0.3/v0.4 新面板（POC/Shadow/Data Opportunity/Scorecard/Operators Scope）真浏览器 E2E。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from v2.console import server as console
from v2.fde import writer as fde_writer

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FDE_DIR = REPO_ROOT / "fde-ui"
FDE_DIST = FDE_DIR / "dist"
E2E_SCRIPT = REPO_ROOT / "tests" / "e2e" / "test_fde_v04_browser.mjs"


def _find_browser() -> str:
    candidates = [
        os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("msedge"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    return ""


def _ensure_ui_built() -> None:
    if (FDE_DIST / "index.html").is_file():
        return
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm:
        pytest.skip("缺少 npm，跳过浏览器 E2E")
    cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", npm, "run", "build"] if os.name == "nt" else [npm, "run", "build"]
    cp = subprocess.run(cmd, cwd=str(FDE_DIR), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    assert cp.returncode == 0, f"fde-ui build failed: {cp.stderr}"


def test_fde_v04_panels_browser_e2e(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("缺少 node，跳过浏览器 E2E")
    browser = _find_browser()
    if not browser:
        pytest.skip("缺少 Chrome/Edge，跳过浏览器 E2E")
    _ensure_ui_built()

    eid = "e-v04-browser"
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="tenant-e2e",
        engagement_id=eid,
        customer="E2E浏览器客户",
        title="v0.4 面板闭环验证",
        data_level="L2",
    )
    fde_writer.activate_engagement(
        tmp_path,
        eid,
        nda_ref="NDA-E2E",
        sow_ref="SOW-E2E",
        client_dri="dri@e2e.local",
        compliance_path="脱敏离线",
    )

    app = console.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    token = app.get_token()
    httpd = console.make_server(app, host="127.0.0.1", port=0, portal_only=False)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        env = {**os.environ, "CHROME_PATH": browser}
        proc = subprocess.run(
            [node, str(E2E_SCRIPT), "--base-url", base_url, "--timeout-ms", "90000"],
            input=json.dumps({"token": token, "engagement_id": eid}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=110,
        )
        assert proc.returncode == 0, f"v0.4 browser E2E failed ({proc.returncode}): {proc.stderr}"
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        summary = json.loads(lines[-1])
        assert summary["ok"] is True
        assert summary["checks"] == {
            "overview_panels_rendered": True,
            "data_opportunity_created_in_ui": True,
            "scorecard_saved_in_ui": True,
            "persisted_after_reload": True,
            "admin_scoped_operator_created": True,
            "no_js_or_console_errors": True,
        }
    finally:
        httpd.shutdown()
        httpd.server_close()
