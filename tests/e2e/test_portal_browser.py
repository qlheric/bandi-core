"""TASK-084：真实浏览器 Client Portal E2E（Chrome/Edge CDP，经 scripts/portal_e2e_smoke.mjs 驱动）。

覆盖客户路径（全部在真 headless 浏览器 + 真 ConsoleApp portal-only 服务器上跑）：
1. 邀请兑换后 URL 去掉 token、localStorage/sessionStorage 不含 raw token；四页可达；
2. Reviewer 只读（无 AC 批准/驳回按钮；无可用 Go-Live 批准按钮）；Evidence 页不显示 internal 证据；
3. 真表单提交 CR 成功；未配置扫描器的上传经 UI 后状态 failed（显示「扫描失败 · 未放行」，不假装 clean）；
4. 两个标签页共享 Cookie 的跨项目场景：Tab A 在 e1 → Tab B 兑换 e2 邀请 → Tab A 仍显示 e1；
   Tab A 提交 CR 必须报 session_changed（当前登录会话已切换），不得成功，e1/e2 数据层均无该跨项目 CR。

安全约定：raw 邀请 token 只存在于内存与本进程 → Node 子进程的 stdin；**不写日志、不进命令行参数、
不进 pytest 断言消息、不落临时文件**。失败信息里的子进程输出经 token 脱敏 + 截断。

运行（仓根）：
    .venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider
环境变量：CHROME_PATH 可覆盖浏览器路径；node/npm 从 PATH 查找。
缺 node / 浏览器 / 构建工具时 skip（并写原因）；源码缺失或构建失败则 fail，绝不假绿。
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
from v2.portal import auth, change_requests, http_api, snapshots, uploads  # noqa: E402

PORTAL_DIR = REPO_ROOT / "fde-portal"
PORTAL_DIST = PORTAL_DIR / "dist"
SMOKE_SCRIPT = REPO_ROOT / "scripts" / "portal_e2e_smoke.mjs"

E1_CUSTOMER = "E2E客户-e1"
E1_TITLE = "E2E试点-e1"
E2_CUSTOMER = "E2E客户-e2"
E2_TITLE = "E2E试点-e2"
E1_CLIENT_EVIDENCE = "ev-client-e1"
E2_CLIENT_EVIDENCE = "ev-client-e2"
INTERNAL_MARKER = "ev-secret-internal-e1"
UPLOAD_FILENAME = "e2e-upload.txt"
UPLOAD_CONTENT = "hello e2e\n"
CR_OK_TITLE = "E2E-OK-E1"
CR_CROSS_TITLE = "E2E-CROSS-E1"
SUBPROCESS_TIMEOUT_S = 100


# ---------------------------------------------------------------- 环境探测

def _find_browser() -> str:
    """CHROME_PATH 优先；否则常见 Windows 路径 + PATH 里的 chrome/chromium。找不到返回 ""。"""
    candidates: list[str | None] = [
        os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("chrome"),
        shutil.which("msedge"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    return ""


def _run_npm_build() -> None:
    """在 fde-portal 下执行 npm run build（不联网）。缺 npm → skip；源码缺失/构建失败 → fail。"""
    if not (PORTAL_DIR / "src").is_dir() or not (PORTAL_DIR / "package.json").is_file():
        pytest.fail("fde-portal 前端源码或 package.json 缺失，无法构建 Portal 前端", pytrace=False)
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm:
        pytest.skip("需要 npm 构建 fde-portal/dist，但本机 PATH 找不到 npm")
    cmd = [npm, "run", "build"]
    if os.name == "nt":
        # Windows 上 npm 是 .cmd 批处理，经 cmd.exe /c 调用最稳
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", npm, "run", "build"]
    proc = subprocess.run(cmd, cwd=str(PORTAL_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)
    if proc.returncode != 0 or not (PORTAL_DIST / "index.html").is_file():
        tail = (proc.stdout or "")[-800:] + (proc.stderr or "")[-800:]
        pytest.fail(f"fde-portal npm run build 失败（exit={proc.returncode}）：{tail}", pytrace=False)


def _ensure_dist_fresh() -> None:
    """确保 fde-portal/dist 存在且不比前端源码旧；需要时 npm run build。"""
    index = PORTAL_DIST / "index.html"
    sources = [PORTAL_DIR / "index.html", PORTAL_DIR / "package.json", PORTAL_DIR / "vite.config.ts",
               PORTAL_DIR / "tsconfig.json"]
    src_dir = PORTAL_DIR / "src"
    if src_dir.is_dir():
        sources += [p for p in src_dir.rglob("*") if p.is_file()]
    if not index.is_file():
        _run_npm_build()
        return
    dist_mtime = index.stat().st_mtime
    newest_source = max((p.stat().st_mtime for p in sources if p.is_file()), default=0.0)
    if newest_source > dist_mtime:
        _run_npm_build()


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "[redacted]")
    return out


def _tail(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else "…(截断)…" + text[-limit:]


# ---------------------------------------------------------------- 数据夹具

def _seed_engagement(data_dir: Path, eid: str, *, customer: str, title: str,
                     client_evidence: str, internal_evidence: str) -> None:
    """种一个 locked ARD（AC-1/AC-2）+ 客户可见/内部证据各一条 + ready packet 的 Engagement。"""
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer=customer, title=title, stage="prove",
    ))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "导出可用", "手工"),
        ),
        status="locked",
    ))
    for evid, vis in ((client_evidence, "client"), (internal_evidence, "internal")):
        fde_store.save_evidence(data_dir, fde_models.Evidence(
            evidence_id=evid, engagement_id=eid, ac_ids=("AC-1",), kind="report",
            ref=f"reports/{evid}.md", sha256="a" * 64, visibility=vis,
        ))
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(
        engagement_id=eid, status="ready", evidence_ids=(client_evidence, internal_evidence),
    ))


@pytest.fixture()
def seeded(tmp_path: Path) -> dict[str, Any]:
    """两个 Engagement + 发布快照 + Reviewer 邀请（raw token 只活在内存里）+ 临时上传文件。"""
    data_dir = tmp_path / "var"
    data_dir.mkdir()
    _seed_engagement(data_dir, "e1", customer=E1_CUSTOMER, title=E1_TITLE,
                     client_evidence=E1_CLIENT_EVIDENCE, internal_evidence=INTERNAL_MARKER)
    _seed_engagement(data_dir, "e2", customer=E2_CUSTOMER, title=E2_TITLE,
                     client_evidence=E2_CLIENT_EVIDENCE, internal_evidence="ev-secret-internal-e2")
    snapshots.publish_release(data_dir, "e1", published_by="fde@corp.com")
    snapshots.publish_release(data_dir, "e2", published_by="fde@corp.com")
    inv_a = auth.issue_invite(data_dir, engagement_id="e1", email="rev-a@client.test", name="Rev A",
                              role="client_reviewer", created_by="fde@corp.com")
    inv_b = auth.issue_invite(data_dir, engagement_id="e2", email="rev-b@client.test", name="Rev B",
                              role="client_reviewer", created_by="fde@corp.com")
    upload_path = tmp_path / UPLOAD_FILENAME
    upload_path.write_text(UPLOAD_CONTENT, encoding="utf-8")
    return {
        "data_dir": data_dir,
        "token_a": inv_a.token,
        "token_b": inv_b.token,
        "upload_path": upload_path,
    }


@contextlib.contextmanager
def _running_portal(tmp_path: Path, data_dir: Path):
    """真起 ConsoleApp + portal-only 服务器（回环 + 随机端口），PORTAL_DIST 指向仓库 fde-portal/dist。"""
    app = console.ConsoleApp(
        client=object(),
        chain_log=tmp_path / "no-chain.jsonl",
        repo_root=tmp_path,
        data_dir=data_dir,
        token_path=tmp_path / "console" / "token",
        job_runner=object(),
    )
    old_dist = http_api.PORTAL_DIST
    old_scanner = http_api.UPLOAD_SCANNER
    http_api.PORTAL_DIST = PORTAL_DIST
    http_api.UPLOAD_SCANNER = None          # 未配置扫描器 ⇒ 后端 fail-closed 标 failed
    httpd = console.make_server(app, host="127.0.0.1", port=0, portal_only=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        http_api.PORTAL_DIST = old_dist
        http_api.UPLOAD_SCANNER = old_scanner


# ---------------------------------------------------------------- 测试主体

def test_portal_browser_e2e(tmp_path: Path, seeded: dict[str, Any]) -> None:
    # 环境检查：缺 node / 浏览器 → 明确 skip；缺 dist → 构建（缺构建工具 skip / 失败 fail）
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node 运行 scripts/portal_e2e_smoke.mjs（本机 PATH 找不到 node）")
    browser = _find_browser()
    if not browser:
        pytest.skip("需要 Chrome/Edge 运行真实浏览器 E2E（未找到浏览器，可设 CHROME_PATH）")
    if not SMOKE_SCRIPT.is_file():
        pytest.fail(f"缺少冒烟脚本：{SMOKE_SCRIPT}", pytrace=False)
    _ensure_dist_fresh()

    data_dir: Path = seeded["data_dir"]
    token_a, token_b = seeded["token_a"], seeded["token_b"]
    secrets = [token_a, token_b]
    upload_path: Path = seeded["upload_path"]

    started = time.monotonic()
    with _running_portal(tmp_path, data_dir) as base_url:
        payload = {
            "token_a": token_a,
            "token_b": token_b,
            "upload_path": str(upload_path),
            "customer_a": E1_CUSTOMER,
            "title_a": E1_TITLE,
            "customer_b": E2_CUSTOMER,
            "title_b": E2_TITLE,
            "client_evidence_marker": E1_CLIENT_EVIDENCE,
            "forbidden_evidence_marker": INTERNAL_MARKER,
        }
        env = dict(os.environ)
        env["CHROME_PATH"] = browser
        try:
            proc = subprocess.run(
                [node, str(SMOKE_SCRIPT), "--base-url", base_url],
                cwd=str(REPO_ROOT),
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT_S,
                env=env,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(f"portal_e2e_smoke.mjs 超时（>{SUBPROCESS_TIMEOUT_S}s）", pytrace=False)
    elapsed = time.monotonic() - started

    # 子进程输出：只保留脱敏后的摘要/stderr 尾部；**绝不回显 stdin/token**
    try:
        stdout_text = proc.stdout.decode("utf-8", errors="replace")
        stderr_text = proc.stderr.decode("utf-8", errors="replace")
    except AttributeError:  # pragma: no cover
        stdout_text, stderr_text = "", ""
    safe_stdout = _redact(stdout_text, secrets)
    safe_stderr = _redact(stderr_text, secrets)
    for secret in secrets:  # 防御：若脚本违约把 token 写进输出，直接判失败但不回显 token
        if secret and secret in stdout_text + stderr_text:
            pytest.fail("冒烟脚本输出中出现 raw token（契约违约，内容已隐藏）", pytrace=False)
    lines = [ln for ln in safe_stdout.splitlines() if ln.strip()]
    summary: dict[str, Any] = {}
    if lines:
        try:
            parsed = json.loads(lines[-1])
            if isinstance(parsed, dict):
                summary = parsed
        except ValueError:
            summary = {}

    context = (
        f"exit={proc.returncode} 用时={elapsed:.1f}s\n"
        f"summary={_tail(json.dumps(summary, ensure_ascii=False), 1500)}\n"
        f"stderr={_tail(safe_stderr, 1500)}"
    )
    assert proc.returncode == 0, f"真实浏览器 E2E 失败：\n{context}"
    assert summary.get("ok") is True, f"E2E summary 未标记 ok：\n{context}"
    checks = summary.get("checks") or {}
    for name in ("token_stripped_from_url", "token_absent_from_storage", "requirements_readonly_reviewer",
                 "evidence_hides_internal", "requests_reviewer_no_golive_approve",
                 "upload_failed_fail_closed", "cr_submit_ok", "cross_tab_isolated",
                 "cross_submit_rejected_session_changed", "no_js_or_console_errors"):
        assert checks.get(name) is True, f"检查项 {name} 未通过：\n{context}"
    assert summary.get("upload", {}).get("filename") == UPLOAD_FILENAME, context
    cross = summary.get("cross") or {}
    assert cross.get("success_flash_seen") is False, context
    assert cross.get("tab_a_cr_titles") == [CR_OK_TITLE], context

    # ---------------- Python 侧直接读数据层断言（真落盘结果）
    crs_e1 = change_requests.list_change_requests(data_dir, "e1")
    crs_e2 = change_requests.list_change_requests(data_dir, "e2")
    assert [c.title for c in crs_e1] == [CR_OK_TITLE], "e1 应恰有 1 条 E2E-OK-E1"
    assert all(c.title != CR_CROSS_TITLE for c in crs_e1), "跨项目 CR 不应写入 e1"
    assert crs_e2 == [], "e2 的 CR 列表应为空（跨项目 CR 不得落入 e2）"

    ups_e1 = uploads.list_uploads(data_dir, "e1")
    ups_e2 = uploads.list_uploads(data_dir, "e2")
    assert len(ups_e1) == 1, "e1 应恰有 1 条上传记录"
    assert ups_e1[0].original_filename == UPLOAD_FILENAME, "上传记录应保留原始文件名"
    assert ups_e1[0].status == "failed", "未配置扫描器的上传应为 failed（fail-closed）"
    assert ups_e2 == [], "e2 不应有任何上传记录"

    # 耗时只作信息（目标 <45s，不作为硬判据以免慢机误红）
    print(f"[portal-browser-e2e] 用时 {elapsed:.1f}s；summary={json.dumps(summary, ensure_ascii=False)}")
