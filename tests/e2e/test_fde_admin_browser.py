"""TASK-114：FDE 重型管理台真实 Chrome E2E（经 tests/e2e/test_fde_admin_browser.mjs 驱动）。

真起 ConsoleApp HTTP 服务器（require_read_auth=True + 临时 token 文件）提供 `/fde/` 静态
（仓库 `fde-ui/dist`）与 `/api/fde/*`；Node 零依赖 CDP 脚本驱动本机 headless Chrome/Edge，覆盖：
1. 管理页加载：rail 激活「管理」、三块面板、初始未发布预览、证据行（client/internal/失效禁用）、提示文案；
2. 证据可见性 internal → client：只改候选（候选 sha 变），不自动发布（已发布仍为尚未发布）；
3. 显式点击「发布到客户 Portal」+ confirm：成功提示「已发布：sha=」，已发布 sha 出现、变化=否；
4. 发布后再把 ev-client 设为 internal：候选变化=是，但已发布 sha 不变（不自动发布）；
5. 再次显式发布：已发布 sha 变化；
6. 签发邀请：一次性链接仅在只读 textarea 显示（前缀默认 base/portal/?token=），提示只显示一次；
   链接/raw token 不落 localStorage/sessionStorage/cookie/URL/console，未触发含 token 的 storage 写入；
7. 「刷新列表」→ 一次性链接清空；reload → 仍不出现；已发布 sha 与证据可见性保持；
8. 「撤销」+ confirm → 行变已撤销、撤销按钮禁用；
9. URL 不含 console token / raw invite token；无 JS exception / unhandled rejection / console error；
   非预期 network 日志 0（/favicon.ico 404 记 expected）。

安全约定：内部 console token 只存在于内存 → Node 子进程 stdin（脚本经 CDP 写入浏览器
localStorage）；raw invite token 只由脚本在内存解析并用于断言，**不打印、不进断言消息、
不进命令行参数、不落盘**；失败输出里子进程 stdout/stderr 先脱敏再截断；summary 只带
raw token 的 sha256（不可逆摘要）用于对账。此测试自身也会断言 data_dir 里无 raw token。

运行（仓根）：
    .venv/Scripts/python.exe -m pytest tests/e2e/test_fde_admin_browser.py -q -p no:cacheprovider -s
环境变量：CHROME_PATH 可覆盖浏览器路径；node / npm 从 PATH 查找。
缺 node / 浏览器 / 构建工具时 skip（写明原因）；脚本缺失或构建失败则 fail，绝不假绿。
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
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import admin as portal_admin  # noqa: E402
from v2.portal import snapshots  # noqa: E402
from v2.portal import store as store_mod  # noqa: E402

FDE_DIR = REPO_ROOT / "fde-ui"
FDE_DIST = FDE_DIR / "dist"
E2E_SCRIPT = REPO_ROOT / "tests" / "e2e" / "test_fde_admin_browser.mjs"

EID = "e-admin"
CUSTOMER = "E2E管理台客户"
TITLE = "E2E管理台试点"
EMAIL = "client-admin@example.com"
NAME = "客户管理"
EXPECT_BASE = "http://127.0.0.1:18087"
SUBPROCESS_TIMEOUT_S = 120

EXPECTED_CHECKS = [
    "admin_view_loads",
    "preview_initial_unpublished",
    "evidence_rows_initial",
    "evidence_hint_present",
    "evidence_toggle_updates_candidate_only",
    "publish_first_release",
    "visibility_after_publish_not_auto_published",
    "publish_second_release",
    "invite_issue_shows_one_time_link",
    "invite_link_not_persisted",
    "invite_link_cleared_on_refresh",
    "invite_link_gone_after_reload",
    "revoke_invite_marks_row_revoked",
    "token_absent_from_url",
    "no_js_or_console_errors",
]


# ---------------------------------------------------------------- 环境探测 / 构建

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
    """在 fde-ui 下执行 npm run build（不联网）。缺 npm → skip；源码缺失/构建失败 → fail。"""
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
    """确保 fde-ui/dist 存在且不比前端源码旧；需要时 npm run build。"""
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

def _seed(data_dir: Path) -> None:
    """单个 Engagement：locked ARD（2 AC）+ 三条证据（client / internal / 已失效）。"""
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t-e2e", engagement_id=EID, customer=CUSTOMER, title=TITLE,
        stage="prove", data_level="L2"))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=EID, version=1, problem="管理台 E2E", scope="管理台", non_goals=("非目标",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "导出可用", "手工"),
        ),
        status="locked",
    ))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id="ev-client", engagement_id=EID, ac_ids=("AC-1",), kind="report",
        ref="reports/ev-client.md", sha256="a" * 64, visibility="client"))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id="ev-int", engagement_id=EID, ac_ids=("AC-1", "AC-2"), kind="eval",
        ref="eval/ev-int.json", sha256="b" * 64, visibility="internal"))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id="ev-dead", engagement_id=EID, ac_ids=("AC-2",), kind="shadow",
        ref="shadow/ev-dead.md", sha256="c" * 64, visibility="internal",
        invalidated_by="ev-client"))
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(
        engagement_id=EID, status="ready", evidence_ids=("ev-client", "ev-int")))


@pytest.fixture()
def seeded(tmp_path: Path) -> Path:
    data_dir = tmp_path / "var"
    data_dir.mkdir()
    _seed(data_dir)
    return data_dir


# ---------------------------------------------------------------- 服务器夹具

@contextlib.contextmanager
def _running_fde(tmp_path: Path, data_dir: Path):
    """真起 ConsoleApp + 内部服务器（回环随机端口，require_read_auth=True，临时 token 文件）。

    yield (base_url, token)；token 只供调用方放进 Node stdin，绝不打印/落盘。
    """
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
    """返回含 needle 的文件相对路径（只返回路径，不回显内容）。"""
    raw = needle.encode("utf-8")
    return [str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and raw in p.read_bytes()]


def _invites(data_dir: Path) -> list[dict[str, Any]]:
    return portal_admin.list_invites(data_dir, EID)


def _raises_404(fn) -> bool:
    try:
        fn()
        return False
    except Exception as exc:  # noqa: BLE001 - 只判是否拒绝
        return "不存在" in str(exc) or "404" in str(exc)


# ---------------------------------------------------------------- 测试主体

def test_fde_admin_browser_e2e(tmp_path: Path, seeded: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node 运行 tests/e2e/test_fde_admin_browser.mjs（本机 PATH 找不到 node）")
    browser = _find_browser()
    if not browser:
        pytest.skip("需要 Chrome/Edge 运行真实浏览器管理台 E2E（未找到浏览器，可设 CHROME_PATH）")
    if not E2E_SCRIPT.is_file():
        pytest.fail(f"缺少管理台 E2E 脚本：{E2E_SCRIPT}", pytrace=False)
    _ensure_dist_fresh()

    data_dir = seeded
    with _running_fde(tmp_path, data_dir) as (base_url, token):
        secrets = [token]

        # 前置：确认真实开启了 read auth（无 token 401；带 token 200；/fde/ 静态 200）
        status_no_token, _ = _http_get(f"{base_url}/api/fde/engagements/{EID}/portal/preview")
        assert status_no_token == 401, f"无 token 的 preview 应 401，实际 {status_no_token}"
        status_ui, ui_body = _http_get(f"{base_url}/fde/")
        assert status_ui == 200 and b"/fde/assets/" in ui_body, "/fde/ 应返回 fde-ui dist 的 index.html"

        started = time.monotonic()
        payload = {
            "token": token,
            "engagement_id": EID,
            "email": EMAIL,
            "name": NAME,
            "expect_base": EXPECT_BASE,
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
            pytest.fail(f"test_fde_admin_browser.mjs 超时（>{SUBPROCESS_TIMEOUT_S}s）", pytrace=False)
        elapsed = time.monotonic() - started

    # 子进程输出：只保留脱敏后的摘要/stderr 尾部；**绝不回显 stdin/token**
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
    assert proc.returncode == 0, f"真实 Chrome 管理台 E2E 失败：\n{context}"
    assert summary.get("ok") is True, f"管理台 E2E summary 未标记 ok：\n{context}"
    checks = summary.get("checks") or {}
    for name in EXPECTED_CHECKS:
        assert checks.get(name) is True, f"检查项 {name} 未通过：\n{context}"
    assert summary.get("errors") == [], f"浏览器出现 JS/console 错误：\n{context}"
    assert summary.get("unexpected_network_log_count", 0) == 0, (
        f"出现非预期 network 错误日志：{summary.get('unexpected_network_logs')}\n{context}"
    )
    # 至少 3 次 window.confirm（发布、再发布、撤销）被接受
    assert summary.get("dialog_count", 0) >= 3, f"confirm 对话框次数异常：{summary.get('dialog_count')}"

    # 数据层闭环（真实写盘）：
    # 1) 已发生两次发布；当前发布快照 = 最终候选（ev-int client + ev-client internal，ev-dead 失效被排除）
    snap = snapshots.published_snapshot(data_dir, EID)
    assert snap is not None, "E2E 结束后应有已发布快照（两次显式发布）"
    ev_ids = [e["evidence_id"] for e in snap.payload.get("evidence", [])]
    assert ev_ids == ["ev-int"], f"最终发布快照的证据应为 ev-int（ev-client 改 internal、ev-dead 失效）：{ev_ids}"
    assert len(list(snapshots.snapshots_dir(data_dir, EID).glob("*.json"))) == 2, "应存在两个不可变快照"
    pv = portal_admin.release_preview(data_dir, EID)
    assert pv["changed"] is False, "E2E 结束后候选应与当前发布一致"

    # 2) 证据可见性最终落盘：ev-int=client、ev-client=internal、ev-dead=internal
    assert fde_store.load_evidence(data_dir, EID, "ev-int").visibility == "client"
    assert fde_store.load_evidence(data_dir, EID, "ev-client").visibility == "internal"
    assert fde_store.load_evidence(data_dir, EID, "ev-dead").visibility == "internal"

    # 3) 邀请已签发并已撤销（一行）
    rows = _invites(data_dir)
    assert len(rows) == 1, f"应有且仅有 1 条邀请记录：{len(rows)}"
    assert rows[0]["email"] == EMAIL and rows[0]["role"] == "client_approver"
    assert rows[0]["approval_role"] == "business"
    assert rows[0]["revoked_at"], "邀请应已被撤销"

    # 4) 写流水有三次管理动作：发布（既有路由 action 名由 console 决定）、签发、撤销、可见性切换
    console_log = (data_dir / "console" / "audit.jsonl").read_text(encoding="utf-8") if (
        data_dir / "console" / "audit.jsonl").is_file() else ""
    for action in ("fde.invite.issue", "fde.invite.revoke", "fde.evidence.visibility"):
        assert action in console_log, f"写流水缺 {action}"

    # 5) raw invite token 绝不落任何文件（console 流水 / portal 审计 / 邀请文件均只有 hash）
    #    summary 只给 sha256，无法反推 raw；这里改用「邀请文件里的 token_hash」与 summary 摘要对账。
    token_hash = ""
    for inv_file in store_mod.invites_dir(data_dir).glob("*.json"):
        token_hash = json.loads(inv_file.read_text(encoding="utf-8")).get("token_hash", "")
    assert len(token_hash) == 64 and summary.get("invite_token_sha256") == token_hash, (
        "邀请文件的 token_hash 应与 UI 一次性链接里 raw token 的 sha256 一致（证明链接真实有效）")
    # 没有任何文件包含 raw token 的 URL 形态「token=（明文）」—— token_hash 是 hex，不会命中
    hits = _files_containing(data_dir, "?token=")
    assert hits == [], f"data_dir 中出现含明文 token 查询串的文件：{hits}"
    # 全部 JSON 文件中 token 字段只能是 token_hash / csrf_token_hash（白名单）
    suspicious: list[str] = []
    for path in data_dir.rglob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(data, dict):
            for key in data:
                if "token" in key.lower() and key not in ("token_hash", "csrf_token_hash"):
                    suspicious.append(f"{path.name}:{key}")
    assert suspicious == [], f"出现非白名单 token 字段：{suspicious}"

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
        "invite_token_sha256_12": str(summary.get("invite_token_sha256", ""))[:12],
    }
    print(f"[fde-admin-browser-e2e] {json.dumps(core, ensure_ascii=False)}")
