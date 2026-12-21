"""TASK-113：Portal Go-Live OTP 前端入口真实浏览器 E2E（Chrome/Edge CDP，经 tests/e2e/test_portal_otp_browser.mjs 驱动）。

覆盖（真 headless 浏览器 + 真 ConsoleApp portal-only 服务器 + 只绑 127.0.0.1 的本地假 SMTP）：
1. 业务批准人（client_approver + approval_role=business）兑换邀请 → Requests 页可见「发送邮箱验证码」
   且未发码时批准按钮禁用、输入框具备 6 位数字属性（maxlength=6 / inputmode=numeric / autocomplete=one-time-code）、
   不显示「OTP 通道未配置」（后端 smtp_ready=true 由 PORTAL_SMTP_* 合法配置派生）；
2. 点击发送 → 假 SMTP 收到真实邮件 → 从邮件正文提取 6 位验证码 → **只经 stdin** 交回 Node 脚本；
3. 脚本做非数字过滤/超长截断阴性对照后输入正确验证码 → 批准按钮启用 → 点击批准；
4. 页面进入「等待风险批准」+「当前不是你的批准步骤」；数据层有 1 条 business 批准记录（approve）；
5. 验证码不进地址栏 / 不落 data_dir 任何文件 / 不在 Node 输出中（违约责任由本测试兜底判失败，且不回显）；
6. 页面无 JS/console 错误。

安全约定：raw 邀请 token 与 OTP 验证码只存在于内存 → 子进程 stdin；**不写日志、不进命令行参数、
不进 pytest 断言消息、不落临时文件**。失败信息里的子进程输出经 token/code 脱敏 + 截断。
outbox 里如果出现 code 或 token，直接判失败并隐藏内容。

运行（仓根）：
    .venv/Scripts/python.exe -m pytest tests/e2e/test_portal_otp_browser.py -q -p no:cacheprovider -s
环境变量：CHROME_PATH 可覆盖浏览器路径；node/npm 从 PATH 查找。
缺 node / 浏览器 / 构建工具时 skip（并写原因）；源码缺失或构建失败则 fail，绝不假绿。
"""
from __future__ import annotations

import contextlib
import email
import email.policy
import json
import os
import re
import shutil
import socket
import socketserver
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
from v2.portal import approvals, auth, http_api, snapshots  # noqa: E402

PORTAL_DIR = REPO_ROOT / "fde-portal"
PORTAL_DIST = PORTAL_DIR / "dist"
SMOKE_SCRIPT = REPO_ROOT / "tests" / "e2e" / "test_portal_otp_browser.mjs"

BIZ_EMAIL = "biz-otp@client.test"
BIZ_NAME = "业务批准人"
CUSTOMER = "E2E客户-otp"
TITLE = "E2E试点-otp"
MAIL_CODE_RE = re.compile(r"验证码是：([0-9]{6})")
SUBPROCESS_TIMEOUT_S = 90


# ---------------------------------------------------------------- 环境探测（与 test_portal_browser 同口径）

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


def _ensure_dist_fresh() -> None:
    """确保 fde-portal/dist 存在且不比前端源码旧；需要时 npm run build（不联网）。"""
    index = PORTAL_DIST / "index.html"
    sources = [PORTAL_DIR / "index.html", PORTAL_DIR / "package.json", PORTAL_DIR / "vite.config.ts",
               PORTAL_DIR / "tsconfig.json"]
    src_dir = PORTAL_DIR / "src"
    if src_dir.is_dir():
        sources += [p for p in src_dir.rglob("*") if p.is_file()]
    fresh = index.is_file() and index.stat().st_mtime >= max(
        (p.stat().st_mtime for p in sources if p.is_file()), default=0.0)
    if fresh:
        return
    if not src_dir.is_dir() or not (PORTAL_DIR / "package.json").is_file():
        pytest.fail("fde-portal 前端源码或 package.json 缺失，无法构建 Portal 前端", pytrace=False)
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm:
        pytest.skip("需要 npm 构建 fde-portal/dist，但本机 PATH 找不到 npm")
    cmd = [npm, "run", "build"]
    if os.name == "nt":
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", npm, "run", "build"]
    proc = subprocess.run(cmd, cwd=str(PORTAL_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)
    if proc.returncode != 0 or not (PORTAL_DIST / "index.html").is_file():
        tail = (proc.stdout or "")[-800:] + (proc.stderr or "")[-800:]
        pytest.fail(f"fde-portal npm run build 失败（exit={proc.returncode}）：{tail}", pytrace=False)


# ---------------------------------------------------------------- 本地假 SMTP（只绑 127.0.0.1）

class _FakeSmtp:
    """测试内最小 SMTP sink（只绑 127.0.0.1:0，标准库）；真实 smtplib 经 loopback plain 发信。"""

    def __init__(self) -> None:
        self.messages: list[bytes] = []
        self._lock = threading.Lock()
        owner = self

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                owner._handle(self)

        class _Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
            block_on_close = False

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def close(self) -> None:
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()
            self._thread.join(timeout=2.0)

    def _handle(self, conn: socketserver.StreamRequestHandler) -> None:
        try:
            conn.wfile.write(b"220 fake.local ESMTP ready\r\n")
            conn.wfile.flush()
            while True:
                raw = conn.rfile.readline()
                if not raw:
                    return
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                verb = line.split(" ", 1)[0].upper()
                if verb == "EHLO":
                    conn.wfile.write(b"250-fake.local\r\n250 SIZE 10485760\r\n")
                elif verb == "HELO":
                    conn.wfile.write(b"250 fake.local\r\n")
                elif verb in ("MAIL", "RCPT"):
                    conn.wfile.write(b"250 2.1.0 OK\r\n")
                elif verb == "DATA":
                    conn.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                    conn.wfile.flush()
                    chunks: list[bytes] = []
                    while True:
                        data_line = conn.rfile.readline()
                        if not data_line:
                            return
                        if data_line in (b".\r\n", b".\n", b"."):
                            break
                        if data_line.startswith(b".."):
                            data_line = data_line[1:]
                        chunks.append(data_line)
                    with self._lock:
                        self.messages.append(b"".join(chunks))
                    conn.wfile.write(b"250 2.0.0 OK queued\r\n")
                elif verb in ("RSET", "NOOP"):
                    conn.wfile.write(b"250 2.0.0 OK\r\n")
                elif verb == "QUIT":
                    conn.wfile.write(b"221 2.0.0 Bye\r\n")
                    conn.wfile.flush()
                    return
                else:
                    conn.wfile.write(b"502 5.5.2 Command not implemented\r\n")
                conn.wfile.flush()
        except OSError:
            return

    def bodies(self) -> list[str]:
        return [email.message_from_bytes(raw, policy=email.policy.default).get_content()
                for raw in list(self.messages)]


# ---------------------------------------------------------------- 环境变量 / 夹具

def _clear_smtp_env(monkeypatch) -> None:
    for key in ("PORTAL_SMTP_HOST", "PORTAL_SMTP_PORT", "PORTAL_SMTP_SECURITY",
                "PORTAL_SMTP_USERNAME", "PORTAL_SMTP_PASSWORD", "PORTAL_SMTP_FROM",
                "PORTAL_SMTP_TIMEOUT_SECONDS", "PORTAL_SMTP_REPLY_TO", "PORTAL_SMTP_READY"):
        monkeypatch.delenv(key, raising=False)


def _point_smtp_env(monkeypatch, port: int) -> None:
    monkeypatch.setenv("PORTAL_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("PORTAL_SMTP_PORT", str(port))
    monkeypatch.setenv("PORTAL_SMTP_SECURITY", "plain")
    monkeypatch.setenv("PORTAL_SMTP_FROM", "no-reply@bandi.test")
    monkeypatch.setenv("PORTAL_SMTP_TIMEOUT_SECONDS", "2")


def _seed_engagement(data_dir: Path, eid: str) -> None:
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer=CUSTOMER, title=TITLE, stage="prove",
    ))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        status="locked",
    ))
    for evid, vis in (("ev-client-otp", "client"), ("ev-secret-internal-otp", "internal")):
        fde_store.save_evidence(data_dir, fde_models.Evidence(
            evidence_id=evid, engagement_id=eid, ac_ids=("AC-1",), kind="report",
            ref=f"reports/{evid}.md", sha256="a" * 64, visibility=vis,
        ))
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(
        engagement_id=eid, status="ready", evidence_ids=("ev-client-otp", "ev-secret-internal-otp"),
    ))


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
    http_api.UPLOAD_SCANNER = None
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


def _extract_code(body: str) -> str:
    m = MAIL_CODE_RE.search(body)
    assert m is not None, "假 SMTP 邮件正文中未找到 6 位验证码文案"
    return m.group(1)


def _assert_secret_absent(data_dir: Path, secret: str) -> None:
    """整棵 data_dir 任何文件都不得包含该明文（raw code / raw token）。"""
    needle = secret.encode("utf-8")
    for path in sorted(Path(data_dir).rglob("*")):
        if path.is_file():
            assert needle not in path.read_bytes(), "敏感明文出现在 data_dir 文件（文件内容已隐藏）"


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "[redacted]")
    return out


def _tail(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else "…(截断)…" + text[-limit:]


# ---------------------------------------------------------------- 测试主体

def test_portal_otp_browser_e2e(tmp_path: Path, monkeypatch) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node 运行 test_portal_otp_browser.mjs（本机 PATH 找不到 node）")
    browser = _find_browser()
    if not browser:
        pytest.skip("需要 Chrome/Edge 运行真实浏览器 E2E（未找到浏览器，可设 CHROME_PATH）")
    if not SMOKE_SCRIPT.is_file():
        pytest.fail(f"缺少冒烟脚本：{SMOKE_SCRIPT}", pytrace=False)
    _ensure_dist_fresh()

    data_dir = tmp_path / "var"
    data_dir.mkdir()
    _seed_engagement(data_dir, "e1")
    snapshots.publish_release(data_dir, "e1", published_by="fde@corp.com")

    _clear_smtp_env(monkeypatch)
    smtp = _FakeSmtp()
    try:
        _point_smtp_env(monkeypatch, smtp.port)
        assert http_api.smtp_ready() is True, "PORTAL_SMTP_* 合法配置应派生 smtp_ready=true"

        issued = auth.issue_invite(data_dir, engagement_id="e1", email=BIZ_EMAIL, name=BIZ_NAME,
                                   role="client_approver", created_by="fde@corp.com",
                                   approval_role="business")
        invite_token = issued.token

        started = time.monotonic()
        with _running_portal(tmp_path, data_dir) as base_url:
            proc = subprocess.Popen(
                [node, str(SMOKE_SCRIPT), "--base-url", base_url, "--timeout-ms", "60000"],
                cwd=str(REPO_ROOT),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={**os.environ, "CHROME_PATH": browser},
            )
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
            timing: dict[str, Any] = {}
            try:
                # 第 1 行：邀请 raw token（只走 stdin，不进 argv）
                proc.stdin.write((json.dumps({"invite_token": invite_token}) + "\n").encode("utf-8"))
                proc.stdin.flush()

                # 等 NEED_CODE 握手行（阻塞读，带总超时保护）
                handshake_deadline = time.monotonic() + 55
                got_need_code = False
                while time.monotonic() < handshake_deadline:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    if line.decode("utf-8", errors="replace").strip() == "NEED_CODE":
                        got_need_code = True
                        break
                assert got_need_code, "未收到脚本 NEED_CODE 握手（脚本可能提前失败，见下方输出）"

                # 等假 SMTP 收到真实邮件，从正文取 6 位验证码
                mail_deadline = time.monotonic() + 15
                bodies: list[str] = []
                while time.monotonic() < mail_deadline:
                    bodies = smtp.bodies()
                    if bodies:
                        break
                    time.sleep(0.05)
                assert len(bodies) == 1, "假 SMTP 应恰收到 1 封验证码邮件"
                code = _extract_code(bodies[0])
                timing["code_len"] = len(code)

                # 只经 stdin 回传验证码（绝不进 argv / 环境变量 / 日志 / 临时文件）
                proc.stdin.write((code + "\n").encode("utf-8"))
                proc.stdin.flush()
                proc.stdin.close()

                out_b, err_b = proc.communicate(timeout=SUBPROCESS_TIMEOUT_S)
            except Exception:
                if proc.poll() is None:
                    proc.kill()
                try:
                    out_b, err_b = proc.communicate(timeout=10)
                except Exception:
                    out_b, err_b = b"", b""
                raise
        elapsed = time.monotonic() - started
    finally:
        smtp.close()
        _clear_smtp_env(monkeypatch)

    stdout_text = (out_b or b"").decode("utf-8", errors="replace")
    stderr_text = (err_b or b"").decode("utf-8", errors="replace")
    secrets = [invite_token, code]
    safe_stdout = _redact(stdout_text, secrets)
    safe_stderr = _redact(stderr_text, secrets)
    # 防御：脚本违约输出 raw token / raw OTP → 直接判失败，但绝不回显内容
    for secret in secrets:
        if secret and secret in stdout_text + stderr_text:
            pytest.fail("冒烟脚本输出中出现 raw token 或 OTP（契约违约，内容已隐藏）", pytrace=False)

    lines = [ln for ln in safe_stdout.splitlines() if ln.strip() and ln.strip() != "NEED_CODE"]
    summary: dict[str, Any] = {}
    if lines:
        try:
            parsed = json.loads(lines[-1])
            if isinstance(parsed, dict):
                summary = parsed
        except ValueError:
            summary = {}
    # summary 内若夹带 code/token 同样判违约（不回显）
    summary_dump = json.dumps(summary, ensure_ascii=False)
    for secret in secrets:
        if secret and secret in summary_dump:
            pytest.fail("冒烟脚本 summary 中出现 raw token 或 OTP（契约违约，内容已隐藏）", pytrace=False)

    context = (
        f"exit={proc.returncode} 用时={elapsed:.1f}s\n"
        f"summary={_tail(summary_dump, 1500)}\n"
        f"stderr={_tail(safe_stderr, 1500)}"
    )
    assert proc.returncode == 0, f"真实浏览器 OTP E2E 失败：\n{context}"
    assert summary.get("ok") is True, f"OTP E2E summary 未标记 ok：\n{context}"
    checks = summary.get("checks") or {}
    for name in ("initial_state", "otp_send_ok", "input_filter_and_enable", "approve_ok",
                 "code_not_persisted_or_visible", "no_js_or_console_errors"):
        assert checks.get(name) is True, f"检查项 {name} 未通过：\n{context}"

    # ---------------- Python 侧直接读数据层断言（真落盘 + 真审计）
    rows = approvals.list_approvals(data_dir, "e1")
    assert len(rows) == 1, "应恰有 1 条 Go-Live 批准记录"
    rec = rows[0]
    assert rec.kind == "go_live" and rec.decision == "approved" and rec.step == "business", (
        "批准记录应为 go_live/business/approved")
    assert rec.email == BIZ_EMAIL, "批准人应为业务批准人邮箱"
    sha = snapshots.current_snapshot_sha(data_dir, "e1")
    status = approvals.go_live_status(data_dir, engagement_id="e1", snapshot_sha256=sha)
    assert status["state"] == "pending_risk", "业务批准后 Go-Live 应进入 pending_risk"
    assert status["business"] is not None and status["business"]["decision"] == "approved"
    assert rec.otp_verified is True, "OTP verified flag"
    assert status["risk"] is None, "risk 步不应被自动完成（不自动跳步/不代替用户）"

    # 审计有 otp_issued + otp_verified + go_live 批准记录，且所有落盘文件（含审计）不含 raw code/token
    audit = auth.read_audit(data_dir)
    actions = [r.get("action") for r in audit]
    assert "otp_issued" in actions and "otp_verified" in actions, "审计应记录 otp_issued 与 otp_verified"
    audit_dump = json.dumps(audit, ensure_ascii=False)
    assert code not in audit_dump and invite_token not in audit_dump, "审计中出现 raw code/token"
    _assert_secret_absent(data_dir, code)
    _assert_secret_absent(data_dir, invite_token)

    # 耗时只作信息（不作为硬判据以免慢机误红）；不打印 code/token
    print(f"[portal-otp-browser-e2e] 用时 {elapsed:.1f}s；summary={json.dumps(summary, ensure_ascii=False)}")
