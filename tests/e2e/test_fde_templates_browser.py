"""TASK-117：FDE 管理台 TEMPLATES 面板（Template Catalog 只读）真实 Chrome E2E。

驱动 `test_fde_templates_browser.mjs`：真起 ConsoleApp（require_read_auth=True + 临时 token），
用 `template_store.save_template` 合成 pattern / accelerator / 不合格 certified 三个模板，
验证管理页 TEMPLATES 面板：列表加载、过滤（level / eligible_only）、详情（JSON + blockers）、
只读无写按钮、URL 无 token、无 JS/console 错误。
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.fde import template_store as ts  # noqa: E402

FDE_DIR = REPO_ROOT / "fde-ui"
FDE_DIST = FDE_DIR / "dist"
E2E_SCRIPT = REPO_ROOT / "tests" / "e2e" / "test_fde_templates_browser.mjs"

EID = "e-tpl"
SUBPROCESS_TIMEOUT_S = 120

EXPECTED_CHECKS = [
    "tpl_panel_loads",
    "tpl_no_write_buttons",
    "tpl_filter_level",
    "tpl_filter_eligible_only",
    "tpl_detail_view",
    "token_absent_from_url",
    "no_js_or_console_errors",
]


def _find_browser() -> str:
    for path in (
        os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        shutil.which("google-chrome"), shutil.which("chromium"),
        shutil.which("chromium-browser"), shutil.which("chrome"), shutil.which("msedge"),
    ):
        if path and Path(path).is_file():
            return str(path)
    return ""


def _run_npm_build() -> None:
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm:
        pytest.skip("需要 npm 构建 fde-ui/dist，但本机 PATH 找不到 npm")
    cmd = [npm, "run", "build"]
    if os.name == "nt":
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", npm, "run", "build"]
    proc = subprocess.run(cmd, cwd=str(FDE_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)
    if proc.returncode != 0 or not (FDE_DIST / "index.html").is_file():
        tail = (proc.stdout or "")[-800:] + (proc.stderr or "")[-800:]
        pytest.fail(f"fde-ui npm run build 失败（exit={proc.returncode}）：{tail}", pytrace=False)


def _ensure_dist_fresh() -> None:
    index = FDE_DIST / "index.html"
    sources = [FDE_DIR / "index.html", FDE_DIR / "package.json", FDE_DIR / "vite.config.ts",
               FDE_DIR / "tsconfig.json"]
    src_dir = FDE_DIR / "src"
    if src_dir.is_dir():
        sources += [p for p in src_dir.rglob("*") if p.is_file()]
    if not index.is_file() or max((p.stat().st_mtime for p in sources if p.is_file()), default=0.0) > index.stat().st_mtime:
        _run_npm_build()


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "[redacted]")
    return out


def _tail(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else "…(截断)…" + text[-limit:]


def _ev(**overrides: Any) -> dict:
    base = {"engagement_id": "e1", "customer_ref": "cust-a", "success": True,
            "evidence_ref": "ev:1", "verified_by": "reviewer@local", "notes": ""}
    base.update(overrides)
    return base


def _tpl(**overrides: Any) -> dict:
    base = {
        "format_version": 1, "template_id": "tpl-pattern", "name": "E2E 模式模板",
        "level": "pattern", "owner": "product-owner@local", "version": "1.0.0",
        "measured_at": "2026-12-17", "limitations": ["仅适用于 E2E 合成场景"],
        "evaluation_ref": "eval:1", "upgrade_policy": "语义化版本",
        "deprecation_policy": "提前一个版本公告",
        "product_feedback": {"knowledge_refs": [], "component_refs": [], "lesson_refs": []},
        "reuse_evidence": [],
    }
    base.update(overrides)
    return base


def _seed(data_dir: Path) -> None:
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t-e2e", engagement_id=EID, customer="TPL E2E 客户", title="TPL E2E 试点",
        stage="prove", data_level="L1"))
    ts.save_template(data_dir, _tpl())
    ts.save_template(data_dir, _tpl(
        template_id="tpl-accelerator", name="E2E 加速器模板", level="accelerator", version="1.1.0",
        product_feedback={"knowledge_refs": ["kb:1"], "component_refs": [], "lesson_refs": []},
        reuse_evidence=[_ev()]))
    # 不合格 certified：无回流引用、无复用证据 → eligible=false + blockers
    ts.save_template(data_dir, _tpl(
        template_id="tpl-cert-blocked", name="E2E 阻塞认证方案", level="certified_solution",
        version="2.0.0", product_feedback={"knowledge_refs": [], "component_refs": [], "lesson_refs": []},
        reuse_evidence=[]))


@contextlib.contextmanager
def _running_fde(tmp_path: Path, data_dir: Path):
    app = console.ConsoleApp(
        client=object(), chain_log=tmp_path / "no-chain.jsonl", repo_root=tmp_path,
        data_dir=data_dir, token_path=tmp_path / "console" / "token",
        job_runner=object(), require_read_auth=True)
    token = app.get_token()
    httpd = console.make_server(app, host="127.0.0.1", port=0, portal_only=False)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", token
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_fde_templates_browser_e2e(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node 运行 tests/e2e/test_fde_templates_browser.mjs（本机 PATH 找不到 node）")
    browser = _find_browser()
    if not browser:
        pytest.skip("需要 Chrome/Edge 运行真实浏览器 E2E（未找到浏览器，可设 CHROME_PATH）")
    if not E2E_SCRIPT.is_file():
        pytest.fail(f"缺少 TEMPLATES E2E 脚本：{E2E_SCRIPT}", pytrace=False)
    _ensure_dist_fresh()

    data_dir = tmp_path / "var"
    data_dir.mkdir()
    _seed(data_dir)
    catalog_before = {str(p.relative_to(data_dir)): p.read_bytes()
                      for p in sorted((data_dir / "fde" / "template-catalog").rglob("*")) if p.is_file()}

    with _running_fde(tmp_path, data_dir) as (base_url, token):
        started = time.monotonic()
        payload = {"token": token, "engagement_id": EID}
        env = dict(os.environ)
        env["CHROME_PATH"] = browser
        try:
            proc = subprocess.run(
                [node, str(E2E_SCRIPT), "--base-url", base_url],
                cwd=str(REPO_ROOT), input=json.dumps(payload).encode("utf-8"),
                capture_output=True, timeout=SUBPROCESS_TIMEOUT_S, env=env)
        except subprocess.TimeoutExpired:
            pytest.fail(f"test_fde_templates_browser.mjs 超时（>{SUBPROCESS_TIMEOUT_S}s）", pytrace=False)
        elapsed = time.monotonic() - started

    raw_stdout = proc.stdout.decode("utf-8", errors="replace")
    raw_stderr = proc.stderr.decode("utf-8", errors="replace")
    if token and token in raw_stdout + raw_stderr:
        pytest.fail("E2E 脚本输出中出现 console token（契约违约，内容已隐藏）", pytrace=False)
    safe_stdout = _redact(raw_stdout, [token])
    safe_stderr = _redact(raw_stderr, [token])

    lines = [ln for ln in safe_stdout.splitlines() if ln.strip()]
    summary: dict[str, Any] = {}
    if lines:
        try:
            parsed = json.loads(lines[-1])
            if isinstance(parsed, dict):
                summary = parsed
        except ValueError:
            summary = {}

    context = (f"exit={proc.returncode} 用时={elapsed:.1f}s\n"
               f"summary={_tail(json.dumps(summary, ensure_ascii=False), 2000)}\n"
               f"stderr={_tail(safe_stderr, 1500)}")
    assert proc.returncode == 0, f"真实 Chrome TEMPLATES E2E 失败：\n{context}"
    assert summary.get("ok") is True, f"TEMPLATES E2E summary 未标记 ok：\n{context}"
    checks = summary.get("checks") or {}
    for name in EXPECTED_CHECKS:
        assert checks.get(name) is True, f"检查项 {name} 未通过：\n{context}"
    assert summary.get("errors") == [], f"浏览器出现 JS/console 错误：\n{context}"
    assert summary.get("unexpected_network_log_count", 0) == 0, context

    # 只读闭环：模板目录文件字节不变，且没有新增写入（不自动认证/不改 level）
    catalog_after = {str(p.relative_to(data_dir)): p.read_bytes()
                     for p in sorted((data_dir / "fde" / "template-catalog").rglob("*")) if p.is_file()}
    assert catalog_after == catalog_before
    log_path = data_dir / "console" / "audit.jsonl"
    assert not log_path.is_file() or "template" not in log_path.read_text(encoding="utf-8").lower()

    core = {
        "exit": proc.returncode, "elapsed_s": round(elapsed, 1), "browser": summary.get("browser"),
        "ok": summary.get("ok"), "checks": checks, "errors": summary.get("errors"),
        "unexpected_network_log_count": summary.get("unexpected_network_log_count"),
    }
    print(f"[fde-templates-browser-e2e] {json.dumps(core, ensure_ascii=False)}")
