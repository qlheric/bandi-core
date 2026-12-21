"""TASK-115：FDE 管理台第二片（Change Request 面板）真实 Chrome E2E（驱动 test_fde_cr_admin_browser.mjs）。

真起 ConsoleApp HTTP 服务器（require_read_auth=True + 临时 token 文件）提供 `/fde/` 静态
（仓库 `fde-ui/dist`）与 `/api/fde/*`；Node 零依赖 CDP 脚本驱动本机 headless Chrome/Edge，覆盖：
1. 打开 #/<id>/admin：CHANGE REQUESTS 面板加载（3 条 CR），含权限/语义提示文案；
2. 选中 cr_assess → FDE 评估 high → 成功提示、行状态 pending_approval；
3. 选中 cr_lead → FDE 评估 emergency → 出现「紧急 Lead 首签」→ confirm 接受 → 成功、行含 fde_lead:approved；
4. 选中 cr_review（已批准 + 24h 复盘期限的 emergency）→ 紧急复盘登记（summary + 两行 evidence_refs）
   → 成功、行显示已复盘与引用；
5. URL 不含 console token；无 JS exception / unhandled rejection / console error；非预期 network 日志 0。

数据层闭环（真实写盘）：assess 后 CR 状态/risk_tier/assessed_by；lead 后 approvals[0] step=fde_lead；
post-review 后 post_review 字段；console 写流水含三类 action 且不含 token / 正文。
安全约定：token 只经 Node stdin → 浏览器 localStorage 与请求头；脚本输出先脱敏再断言；失败不回显 stdin。

运行（仓根）：
    .venv/Scripts/python.exe -m pytest tests/e2e/test_fde_cr_admin_browser.py -q -p no:cacheprovider -s
环境变量：CHROME_PATH 可覆盖浏览器路径；node / npm 从 PATH 查找；缺 node / 浏览器 / 构建工具时 skip。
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
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import change_requests as crm  # noqa: E402

FDE_DIR = REPO_ROOT / "fde-ui"
FDE_DIST = FDE_DIR / "dist"
E2E_SCRIPT = REPO_ROOT / "tests" / "e2e" / "test_fde_cr_admin_browser.mjs"

EID = "e-cr"
ASSESS_TITLE = "E2E-CR-评估"
LEAD_TITLE = "E2E-CR-紧急首签"
REVIEW_TITLE = "E2E-CR-紧急复盘"
SUBPROCESS_TIMEOUT_S = 120

EXPECTED_CHECKS = [
    "cr_panel_loads",
    "assess_high_ok",
    "emergency_lead_ok",
    "post_review_ok",
    "token_absent_from_url",
    "no_js_or_console_errors",
]


# ---------------------------------------------------------------- 环境探测 / 构建

def _find_browser() -> str:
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
    if not (FDE_DIR / "src").is_dir() or not (FDE_DIR / "package.json").is_file():
        pytest.fail("fde-ui 前端源码或 package.json 缺失，无法构建 FDE 工作台前端", pytrace=False)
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


# ---------------------------------------------------------------- 夹具（合成数据）

def _seed(data_dir: Path, *, now_fn: Callable[[], Any]) -> dict[str, str]:
    """种一个 Engagement + 三条 CR（合成）：
    - cr_assess：requested（待 UI 评估 high）
    - cr_lead：requested（待 UI 评估 emergency + Lead 首签）
    - cr_review：emergency 已批准（Lead + 客户都已同意）带 24h 复盘期限（待 UI 登记复盘）
    """
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t-e2e", engagement_id=EID, customer="CR E2E 客户", title="CR E2E 试点",
        stage="prove", data_level="L2"))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=EID, version=1, problem="CR 管理台 E2E", scope="CR", non_goals=("非目标",),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),),
        status="locked",
    ))

    assess = crm.submit_change_request(
        data_dir, engagement_id=EID, actor_email="rev@c.com", actor_role="client_reviewer",
        title=ASSESS_TITLE, description="E2E 评估用 CR", affected_ac_ids=("AC-1",), now=now_fn())
    lead = crm.submit_change_request(
        data_dir, engagement_id=EID, actor_email="rev@c.com", actor_role="client_reviewer",
        title=LEAD_TITLE, description="E2E 首签用 CR", affected_ac_ids=("AC-1",), now=now_fn())
    review = crm.submit_change_request(
        data_dir, engagement_id=EID, actor_email="rev@c.com", actor_role="client_reviewer",
        title=REVIEW_TITLE, description="E2E 复盘用 CR", affected_ac_ids=("AC-1",), now=now_fn())
    # 预置已批准的 emergency CR（Future due：避免初始显示逾期）
    crm.assess_change_request(
        data_dir, engagement_id=EID, cr_id=review.cr_id, actor_email="fde@local", actor_role="fde",
        risk_tier="emergency", impact_analysis="预置紧急热修", now=now_fn())
    crm.decide_change_request(
        data_dir, engagement_id=EID, cr_id=review.cr_id, actor_email="fde-lead@local",
        actor_role="fde_lead", approval_role="", decision="approved", comment="预置首签", now=now_fn())
    crm.decide_change_request(
        data_dir, engagement_id=EID, cr_id=review.cr_id, actor_email="app@c.com",
        actor_role="client_approver", approval_role="", decision="approved", comment="预置客户批准",
        now=now_fn())
    return {"assess": assess.cr_id, "lead": lead.cr_id, "review": review.cr_id}


def _cr_by_title(data_dir: Path, title: str) -> dict[str, Any]:
    for row in crm.list_change_requests(data_dir, EID):
        if row.title == title:
            return row.as_dict()
    raise AssertionError(f"找不到 CR：{title}")


@pytest.fixture()
def seeded(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    from datetime import datetime, timezone
    data_dir = tmp_path / "var"
    data_dir.mkdir()
    ids = _seed(data_dir, now_fn=lambda: datetime.now(timezone.utc))
    return data_dir, ids


# ---------------------------------------------------------------- 服务器夹具

@contextlib.contextmanager
def _running_fde(tmp_path: Path, data_dir: Path):
    app = console.ConsoleApp(
        client=object(),
        chain_log=tmp_path / "no-chain.jsonl",
        repo_root=tmp_path,
        data_dir=data_dir,
        token_path=tmp_path / "console" / "token",
        job_runner=object(),
        require_read_auth=True,
    )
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


def _http_get(url: str, token: str | None = None) -> tuple[int, bytes]:
    headers = {"X-Console-Token": token} if token else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _files_containing(root: Path, needle: str) -> list[str]:
    raw = needle.encode("utf-8")
    return [str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and raw in p.read_bytes()]


# ---------------------------------------------------------------- 测试主体

def test_fde_cr_admin_browser_e2e(tmp_path: Path, seeded: tuple[Path, dict[str, Any]]) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node 运行 tests/e2e/test_fde_cr_admin_browser.mjs（本机 PATH 找不到 node）")
    browser = _find_browser()
    if not browser:
        pytest.skip("需要 Chrome/Edge 运行真实浏览器 CR E2E（未找到浏览器，可设 CHROME_PATH）")
    if not E2E_SCRIPT.is_file():
        pytest.fail(f"缺少 CR E2E 脚本：{E2E_SCRIPT}", pytrace=False)
    _ensure_dist_fresh()

    data_dir, _ids = seeded
    with _running_fde(tmp_path, data_dir) as (base_url, token):
        secrets = [token]

        # 前置：内部读鉴权开启（无 token 401；/fde/ 静态 200）
        status_no_token, _ = _http_get(f"{base_url}/api/fde/engagements/{EID}/change-requests")
        assert status_no_token == 401, f"无 token 的 CR 列表应 401，实际 {status_no_token}"
        status_ui, ui_body = _http_get(f"{base_url}/fde/")
        assert status_ui == 200 and b"/fde/assets/" in ui_body

        started = time.monotonic()
        payload = {
            "token": token,
            "engagement_id": EID,
            "cr_assess": ASSESS_TITLE,
            "cr_lead": LEAD_TITLE,
            "cr_review": REVIEW_TITLE,
        }
        env = dict(os.environ)
        env["CHROME_PATH"] = browser
        try:
            proc = subprocess.run(
                [node, str(E2E_SCRIPT), "--base-url", base_url],
                cwd=str(REPO_ROOT),
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT_S,
                env=env,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(f"test_fde_cr_admin_browser.mjs 超时（>{SUBPROCESS_TIMEOUT_S}s）", pytrace=False)
        elapsed = time.monotonic() - started

    raw_stdout = proc.stdout.decode("utf-8", errors="replace")
    raw_stderr = proc.stderr.decode("utf-8", errors="replace")
    for secret in secrets:
        if secret and secret in raw_stdout + raw_stderr:
            pytest.fail("E2E 脚本输出中出现 console token（契约违约，内容已隐藏）", pytrace=False)
    safe_stdout = _redact(raw_stdout, secrets)
    safe_stderr = _redact(raw_stderr, secrets)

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
        f"summary={_tail(json.dumps(summary, ensure_ascii=False), 2000)}\n"
        f"stderr={_tail(safe_stderr, 1500)}"
    )
    assert proc.returncode == 0, f"真实 Chrome CR 管理台 E2E 失败：\n{context}"
    assert summary.get("ok") is True, f"CR E2E summary 未标记 ok：\n{context}"
    checks = summary.get("checks") or {}
    for name in EXPECTED_CHECKS:
        assert checks.get(name) is True, f"检查项 {name} 未通过：\n{context}"
    assert summary.get("errors") == [], f"浏览器出现 JS/console 错误：\n{context}"
    assert summary.get("unexpected_network_log_count", 0) == 0, (
        f"出现非预期 network 错误日志：{summary.get('unexpected_network_logs')}\n{context}")
    assert summary.get("dialog_count", 0) >= 1, f"Lead 首签应有 confirm 对话框：{summary.get('dialog_count')}"

    # 数据层闭环（真实写盘）
    assess_row = _cr_by_title(data_dir, ASSESS_TITLE)
    assert assess_row["status"] == "pending_approval" and assess_row["risk_tier"] == "high"
    assert assess_row["assessed_by"] == "fde@local"
    lead_row = _cr_by_title(data_dir, LEAD_TITLE)
    assert lead_row["risk_tier"] == "emergency" and lead_row["status"] == "pending_approval"
    assert lead_row["approvals"][0]["step"] == "fde_lead"
    assert lead_row["approvals"][0]["role"] == "fde_lead"
    assert lead_row["approvals"][0]["decision"] == "approved"
    assert lead_row["approvals"][0]["email"] == "fde-lead@local"
    assert lead_row["approvals"][0]["comment"] == "E2E 同意热修"
    review_row = _cr_by_title(data_dir, REVIEW_TITLE)
    pr = review_row["post_review"]
    assert pr.get("summary") == "E2E 复盘结论：已回滚并验证"
    assert pr.get("evidence_refs") == ["incident-e2e-1", "postmortem-e2e-2"]
    assert pr.get("reviewed_by") == "fde@local" and pr.get("reviewed_at")
    # 内核派生状态：复盘完成
    state = crm.emergency_post_review_state(data_dir, EID)
    assert review_row["cr_id"] in state["completed"]

    console_log = ""
    log_path = data_dir / "console" / "audit.jsonl"
    if log_path.is_file():
        console_log = log_path.read_text(encoding="utf-8")
    for action in ("fde.cr.assess", "fde.cr.emergency_lead", "fde.cr.post_review"):
        assert action in console_log, f"写流水缺 {action}"
    # 写流水 / 任何文件不含 token 与正文
    assert token not in console_log
    for text in ("E2E 评估：影响 AC-1", "E2E 同意热修", "E2E 复盘结论", "incident-e2e-1"):
        assert _files_containing(data_dir / "console", text) == []
    # 写流水里不含 console token
    assert _files_containing(data_dir, token) == []

    core = {
        "exit": proc.returncode,
        "elapsed_s": round(elapsed, 1),
        "browser": summary.get("browser"),
        "ok": summary.get("ok"),
        "checks": checks,
        "dialog_count": summary.get("dialog_count"),
        "errors": summary.get("errors"),
        "unexpected_network_log_count": summary.get("unexpected_network_log_count"),
        "expected_network_log_count": summary.get("expected_network_log_count"),
    }
    print(f"[fde-cr-admin-browser-e2e] {json.dumps(core, ensure_ascii=False)}")
