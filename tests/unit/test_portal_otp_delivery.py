"""TASK-109：把 TASK-106 的独立 SMTP 适配器接入 Portal Go-Live OTP 流程的专项测试。

覆盖：
1. 旧开关 PORTAL_SMTP_READY=1 不再是就绪；未配置完全 fail-closed（503 smtp_not_configured，
   不签发 / 不发信 / 无批准）。
2. smtp_ready() 只由 PORTAL_SMTP_* 合法配置派生（缺/坏配置返回 False 不抛）。
3. 本地假 SMTP（只绑 127.0.0.1，真实 smtplib 协议收发）端到端：申请 OTP → 邮件 → 取码 → 批准成功。
4. 发送失败（连接失败 / DATA 拒收 / 签发后配置变坏）→ 503 smtp_send_failed，刚签发 challenge 作废
   （superseded_at），审计 otp_delivery_failed（无 code/密码/邮件原文），无批准记录。
5. 路由顺序/角色错误回归 + 静态卫生（http_api 不再引用旧开关、无 print/logging）。

注意：断言里只比较状态码/错误码/字段，不把 raw OTP / 假密码哨兵打到失败输出里。
运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_portal_otp_delivery.py -q -p no:cacheprovider
"""
from __future__ import annotations

import ast
import contextlib
import email
import email.policy
import http.client
import json
import re
import socket
import socketserver
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import http_app as console  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import approvals, auth, http_api, mailer, otp, snapshots  # noqa: E402

APPROVER = "client_approver"
REVIEWER = "client_reviewer"
#: 仅用于断言“假密码不外泄”，不是任何真实凭据
_FAKE_PASSWORD = "sentinel-pass-109-not-real"
#: 从邮件正文提取 6 位验证码（与 mailer 固定文案配合）
_MAIL_CODE_RE = re.compile(r"验证码是：([0-9]{6})")


# ---------------------------------------------------------------- 夹具 / 种子数据

def _seed_engagement(data_dir: Path, eid: str) -> None:
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer=f"客户-{eid}", title="试点", stage="prove",
    ))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        status="locked",
    ))
    for evid, vis in (("ev-client", "client"), ("ev-secret-internal", "internal")):
        fde_store.save_evidence(data_dir, fde_models.Evidence(
            evidence_id=evid, engagement_id=eid, ac_ids=("AC-1",), kind="report",
            ref=f"reports/{evid}.md", sha256="a" * 64, visibility=vis,
        ))
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(
        engagement_id=eid, status="ready", evidence_ids=("ev-client", "ev-secret-internal"),
    ))


def _publish(data_dir: Path, eid: str = "e1") -> str:
    """FDE 显式发布当前候选内容（TASK-071）；返回新发布 SHA。"""
    return snapshots.publish_release(data_dir, eid, published_by="fde@corp.com").sha256


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed_engagement(root, "e1")
    _seed_engagement(root, "e2")
    _publish(root, "e1")
    _publish(root, "e2")
    return root


@pytest.fixture()
def portal(tmp_path: Path, data_dir: Path):
    """起一个真控制台；yield (host, port, app)。"""
    app = console.FdeApp(
        repo_root=tmp_path,
        data_dir=data_dir,
        token_path=tmp_path / "console" / "token",
    )
    httpd = console.make_fde_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[0], httpd.server_address[1], app
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


class Resp:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name: str) -> str:
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return ""

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    @property
    def code(self) -> str:
        return self.json["error"]["code"]


def call(portal, method: str, path: str, body: Any = None, *, cookie: str = "",
         csrf: str = "", headers: dict[str, str] | None = None, raw: bytes | None = None) -> Resp:
    host, port, _app = portal
    conn = http.client.HTTPConnection(host, port, timeout=10)
    hdrs = dict(headers or {})
    data = raw
    if data is None and body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    if cookie:
        hdrs["Cookie"] = cookie
    if csrf:
        hdrs["X-Portal-CSRF"] = csrf
    try:
        conn.request(method, path, body=data, headers=hdrs)
        r = conn.getresponse()
        return Resp(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


class Client:
    """一个已登录的门户客户：持有会话 Cookie + CSRF。"""

    def __init__(self, portal, cookie: str, csrf: str, session: dict) -> None:
        self.portal, self.cookie, self.csrf, self.session = portal, cookie, csrf, session

    def get(self, path: str) -> Resp:
        return call(self.portal, "GET", path, cookie=self.cookie)

    def post(self, path: str, body: Any = None, *, csrf: str | None = None) -> Resp:
        return call(self.portal, "POST", path, body if body is not None else {},
                    cookie=self.cookie, csrf=self.csrf if csrf is None else csrf)

    def sha(self) -> str:
        r = self.get("/api/portal/engagement")
        assert r.status == 200
        return r.json["snapshot_sha256"]


def _cookie_pairs(resp: Resp) -> dict[str, str]:
    out = {}
    for line in resp.headers:
        if line[0].lower() != "set-cookie":
            continue
        name, _, rest = line[1].partition("=")
        out[name] = rest.split(";", 1)[0]
    return out


def _login(portal, data_dir: Path, *, eid: str = "e1", email: str, role: str = APPROVER,
           approval_role: str = "", name: str = "") -> Client:
    issued = auth.issue_invite(data_dir, engagement_id=eid, email=email, name=name or email.split("@")[0],
                               role=role, created_by="fde@corp.com", approval_role=approval_role)
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    cookies = _cookie_pairs(r)
    cookie = f"{http_api.SESSION_COOKIE}={cookies[http_api.SESSION_COOKIE]}"
    return Client(portal, cookie, cookies[http_api.CSRF_COOKIE], r.json["session"])


def _otp_files(data_dir: Path, eid: str = "e1") -> list[Path]:
    return sorted(otp.otp_dir(data_dir, eid).glob("*.json"))


# ---------------------------------------------------------------- 本地假 SMTP / 配置

class _FakeSmtp:
    """测试内最小 SMTP sink（只绑 127.0.0.1:0，纯标准库）；真实 smtplib 经 loopback plain 发信。"""

    def __init__(self, *, reject_data: bool = False) -> None:
        self.messages: list[bytes] = []
        self.reject_data = reject_data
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

    def __enter__(self) -> "_FakeSmtp":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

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
                    if self.reject_data:
                        conn.wfile.write(b"451 4.3.0 temporary failure\r\n")
                        conn.wfile.flush()
                        continue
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
                            data_line = data_line[1:]   # 反转 dot-stuffing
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
        """解析收到的邮件正文（编码由 email 库处理）。"""
        return [email.message_from_bytes(raw, policy=email.policy.default).get_content()
                for raw in list(self.messages)]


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


@contextlib.contextmanager
def _smtp_env(monkeypatch):
    _clear_smtp_env(monkeypatch)
    with _FakeSmtp() as smtp:
        _point_smtp_env(monkeypatch, smtp.port)
        yield smtp


@pytest.fixture()
def fake_smtp(monkeypatch):
    with _smtp_env(monkeypatch) as smtp:
        yield smtp


def _unused_port() -> int:
    """拿一个刚释放的 loopback 端口（用于连接失败）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _extract_code(body: str) -> str:
    m = _MAIL_CODE_RE.search(body)
    assert m is not None
    return m.group(1)


def _audit_rows(data_dir: Path, action: str) -> list[dict[str, Any]]:
    return [r for r in auth.read_audit(data_dir) if r["action"] == action]


def _assert_secret_absent(data_dir: Path, secret: str) -> None:
    """整棵 data_dir 任何文件都不得包含该明文（raw code / 假密码）。"""
    needle = secret.encode("utf-8")
    for path in sorted(Path(data_dir).rglob("*")):
        if path.is_file():
            assert needle not in path.read_bytes(), path.name


# ---------------------------------------------------------------- 1. 旧开关 / 未配置 fail-closed

def test_old_flag_alone_is_not_ready_and_blocks_otp(portal, data_dir, monkeypatch) -> None:
    """旧开关 PORTAL_SMTP_READY=1 不再代表就绪；未配置时 OTP 申请/批准均 503，不签发/不发信/无批准。"""
    _clear_smtp_env(monkeypatch)
    monkeypatch.setenv("PORTAL_SMTP_READY", "1")
    assert http_api.smtp_ready() is False
    biz = _login(portal, data_dir, email="biz@c.com", approval_role="business")
    sha = biz.sha()
    assert biz.get("/api/portal/engagement").json["smtp_ready"] is False
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 503 and r.code == "smtp_not_configured"
    assert "challenge_id" not in r.body.decode("utf-8")
    assert _otp_files(data_dir) == []
    assert approvals.list_approvals(data_dir, "e1") == []
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "snapshot_sha256": sha})
    assert r.status == 503 and r.code == "smtp_not_configured"
    assert _otp_files(data_dir) == []
    assert approvals.list_approvals(data_dir, "e1") == []


# ---------------------------------------------------------------- 2. smtp_ready 配置派生

def test_smtp_ready_derives_from_valid_config_only(monkeypatch) -> None:
    """smtp_ready() 只看 PORTAL_SMTP_* 合法配置；旧开关不放行，缺/坏配置一律 False 且不抛。"""
    _clear_smtp_env(monkeypatch)
    assert http_api.smtp_ready() is False
    monkeypatch.setenv("PORTAL_SMTP_READY", "1")
    assert http_api.smtp_ready() is False          # 旧开关单独不放行

    _clear_smtp_env(monkeypatch)
    _point_smtp_env(monkeypatch, 2525)
    assert http_api.smtp_ready() is True
    monkeypatch.setenv("PORTAL_SMTP_READY", "0")
    assert http_api.smtp_ready() is True           # 配置可用时不看旧开关

    for key, value in (
        ("PORTAL_SMTP_HOST", ""),
        ("PORTAL_SMTP_FROM", ""),
        ("PORTAL_SMTP_FROM", "not-an-address"),
        ("PORTAL_SMTP_PORT", "0"),
        ("PORTAL_SMTP_PORT", "70000"),
        ("PORTAL_SMTP_PORT", "abc"),
        ("PORTAL_SMTP_SECURITY", "bogus"),
        ("PORTAL_SMTP_SECURITY", "PLAIN"),
        ("PORTAL_SMTP_TIMEOUT_SECONDS", "0"),
        ("PORTAL_SMTP_USERNAME", "only-user"),
        ("PORTAL_SMTP_PASSWORD", "only-pass"),
        ("PORTAL_SMTP_REPLY_TO", "bad"),
    ):
        with monkeypatch.context() as m:
            m.setenv(key, value)
            assert http_api.smtp_ready() is False, key

    with monkeypatch.context() as m:                # plain 非 loopback → 非法配置
        m.setenv("PORTAL_SMTP_HOST", "smtp.example.com")
        assert http_api.smtp_ready() is False

    with monkeypatch.context() as m:                # starttls 外部主机是合法配置（不实际连接）
        m.setenv("PORTAL_SMTP_HOST", "smtp.example.com")
        m.setenv("PORTAL_SMTP_SECURITY", "starttls")
        assert http_api.smtp_ready() is True


# ---------------------------------------------------------------- 3. 本地假 SMTP 端到端真收发

def test_http_otp_flow_via_fake_smtp_real_send_and_approve(portal, data_dir, monkeypatch,
                                                           fake_smtp) -> None:
    """申请 OTP → 假 SMTP 收到真实邮件（From/To/Subject/正文/有效期）→ 从邮件取码批准 → 双签 approved。"""
    codes = iter(["482913", "617204"])
    monkeypatch.setattr(otp, "_generate_code", lambda: next(codes))
    biz = _login(portal, data_dir, email="biz@c.com", approval_role="business", name="毕总")
    risk = _login(portal, data_dir, email="risk@c.com", approval_role="risk", name="风控")
    assert http_api.smtp_ready() is True
    assert biz.get("/api/portal/engagement").json["smtp_ready"] is True
    sha = biz.sha()

    # business 步：申请 OTP → 响应仅 challenge_id；假 SMTP 收到邮件
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 200
    assert set(r.json) == {"challenge_id"}
    cid = r.json["challenge_id"]
    assert "482913" not in r.body.decode("utf-8")
    assert len(fake_smtp.messages) == 1
    msg = email.message_from_bytes(fake_smtp.messages[0], policy=email.policy.default)
    assert msg["From"] == "no-reply@bandi.test"
    assert msg["To"] == "biz@c.com"
    assert msg["Subject"] == mailer.SUBJECT
    assert msg.get_content_type() == "text/plain"
    body = msg.get_content()
    assert "482913" in body and "10 分钟" in body and "请勿" in body
    code = _extract_code(body)
    assert code == "482913"

    # 响应 / OTP 文件 / 审计 / data_dir 均无 raw code
    files = _otp_files(data_dir)
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding="utf-8"))
    assert rec["superseded_at"] == "" and rec["consumed_at"] == ""
    assert "482913" not in files[0].read_text(encoding="utf-8")
    _assert_secret_absent(data_dir, "482913")

    # 用邮件里的 code 批准 → pending_risk
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": code, "snapshot_sha256": sha})
    assert r.status == 200 and r.json["status"]["state"] == "pending_risk"

    # risk 步：再次申请 → 第二封邮件 → 取码 → approved
    r = risk.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 200 and set(r.json) == {"challenge_id"}
    cid2 = r.json["challenge_id"]
    assert len(fake_smtp.messages) == 2
    body2 = fake_smtp.bodies()[1]
    assert "617204" in body2 and "10 分钟" in body2
    code2 = _extract_code(body2)
    assert code2 == "617204"
    r = risk.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid2,
                                                    "otp_code": code2, "snapshot_sha256": sha})
    assert r.status == 200 and r.json["status"]["state"] == "approved"
    assert "617204" not in r.body.decode("utf-8")

    # 审计有签发/校验记录且绝不含 raw code
    assert len(_audit_rows(data_dir, "otp_issued")) == 2
    assert len(_audit_rows(data_dir, "otp_verified")) == 2
    assert _audit_rows(data_dir, "otp_delivery_failed") == []
    audit_dump = json.dumps(auth.read_audit(data_dir), ensure_ascii=False)
    assert "482913" not in audit_dump and "617204" not in audit_dump
    _assert_secret_absent(data_dir, "617204")


# ---------------------------------------------------------------- 4. 发送失败 → 作废 challenge

def test_send_failure_unlistened_port_invalidates_challenge(portal, data_dir, monkeypatch) -> None:
    """配置合法但连不上 SMTP → 503 smtp_send_failed；challenge 作废；审计/响应/落盘无 code/密码；
    用该 code 批准失败；无批准记录。"""
    _clear_smtp_env(monkeypatch)
    monkeypatch.setenv("PORTAL_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("PORTAL_SMTP_PORT", str(_unused_port()))
    monkeypatch.setenv("PORTAL_SMTP_SECURITY", "plain")
    monkeypatch.setenv("PORTAL_SMTP_FROM", "no-reply@bandi.test")
    monkeypatch.setenv("PORTAL_SMTP_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("PORTAL_SMTP_USERNAME", "sender@bandi.test")
    monkeypatch.setenv("PORTAL_SMTP_PASSWORD", _FAKE_PASSWORD)
    assert http_api.smtp_ready() is True
    fixed = "536071"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    biz = _login(portal, data_dir, email="biz@c.com", approval_role="business")
    sha = biz.sha()

    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 503 and r.code == "smtp_send_failed"
    assert r.json["error"]["message"] == "验证码邮件发送失败，请稍后重试"
    body_text = r.body.decode("utf-8")
    assert fixed not in body_text and _FAKE_PASSWORD not in body_text
    assert "challenge_id" not in body_text

    files = _otp_files(data_dir)
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding="utf-8"))
    assert rec["superseded_at"] and not rec["consumed_at"]
    assert fixed not in files[0].read_text(encoding="utf-8")
    assert approvals.list_approvals(data_dir, "e1") == []

    rows = _audit_rows(data_dir, "otp_delivery_failed")
    assert len(rows) == 1
    row = rows[0]
    assert row["result"] == "failed"
    assert row["engagement_id"] == "e1"
    assert row["actor_email"] == "biz@c.com"
    assert row["actor_role"] == "client_approver"
    assert row["object_type"] == "otp"
    assert row["object_id"] == rec["challenge_id"]
    assert row["version"] == sha
    assert row["detail"]["step"] == "business"
    assert row["detail"]["challenge_id"] == rec["challenge_id"]
    assert row["detail"]["reason"] == "connect_failed"
    row_dump = json.dumps(row, ensure_ascii=False)
    assert fixed not in row_dump and _FAKE_PASSWORD not in row_dump

    # 已作废的 challenge 不能用于批准（400 otp_superseded），仍无批准记录
    r = biz.post("/api/portal/approvals/go-live",
                 {"decision": "approved", "otp_challenge_id": rec["challenge_id"],
                  "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "otp_superseded"
    assert approvals.list_approvals(data_dir, "e1") == []
    _assert_secret_absent(data_dir, fixed)
    _assert_secret_absent(data_dir, _FAKE_PASSWORD)


def test_send_failure_data_rejected_invalidates_challenge(portal, data_dir, monkeypatch) -> None:
    """假 SMTP 对 DATA 返回 451 → 503 smtp_send_failed；审计 reason=send_failed；challenge 作废。"""
    _clear_smtp_env(monkeypatch)
    with _FakeSmtp(reject_data=True) as smtp:
        _point_smtp_env(monkeypatch, smtp.port)
        fixed = "604182"
        monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
        biz = _login(portal, data_dir, email="biz@c.com", approval_role="business")
        sha = biz.sha()
        r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
        assert r.status == 503 and r.code == "smtp_send_failed"
        assert fixed not in r.body.decode("utf-8")
        assert smtp.messages == []
        files = _otp_files(data_dir)
        assert len(files) == 1
        rec = json.loads(files[0].read_text(encoding="utf-8"))
        assert rec["superseded_at"] and not rec["consumed_at"]
        rows = _audit_rows(data_dir, "otp_delivery_failed")
        assert len(rows) == 1
        assert rows[0]["detail"]["reason"] == "send_failed"
        assert rows[0]["object_id"] == rec["challenge_id"]
        assert approvals.list_approvals(data_dir, "e1") == []
        _assert_secret_absent(data_dir, fixed)


def test_config_invalid_before_send_invalidates_challenge(portal, data_dir, monkeypatch) -> None:
    """入口 smtp_ready=True 后、发信前配置变坏（缺必填）→ invalid_config → 503 smtp_send_failed，
    challenge 作废且审计 reason=invalid_config，不签发批准。"""
    _clear_smtp_env(monkeypatch)
    _point_smtp_env(monkeypatch, _unused_port())
    assert http_api.smtp_ready() is True
    fixed = "720164"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    real_request = approvals.request_go_live_otp

    def _request_then_break_config(*args, **kwargs):
        issued = real_request(*args, **kwargs)
        _clear_smtp_env(monkeypatch)   # 签发后配置变坏：发送前 from_env 抛 invalid_config
        return issued

    monkeypatch.setattr(approvals, "request_go_live_otp", _request_then_break_config)
    biz = _login(portal, data_dir, email="biz@c.com", approval_role="business")
    sha = biz.sha()
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 503 and r.code == "smtp_send_failed"
    assert fixed not in r.body.decode("utf-8")
    files = _otp_files(data_dir)
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding="utf-8"))
    assert rec["superseded_at"] and not rec["consumed_at"]
    rows = _audit_rows(data_dir, "otp_delivery_failed")
    assert len(rows) == 1
    assert rows[0]["detail"]["reason"] == "invalid_config"
    assert rows[0]["object_id"] == rec["challenge_id"]
    assert approvals.list_approvals(data_dir, "e1") == []

    # 恢复一个合法（但不可达）配置后走批准路径：challenge 已作废 → 400 otp_superseded
    _point_smtp_env(monkeypatch, _unused_port())
    r = biz.post("/api/portal/approvals/go-live",
                 {"decision": "approved", "otp_challenge_id": rec["challenge_id"],
                  "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "otp_superseded"
    assert approvals.list_approvals(data_dir, "e1") == []
    _assert_secret_absent(data_dir, fixed)


# ---------------------------------------------------------------- 5. 路由顺序 / 角色错误回归

def test_route_order_and_role_errors_with_config(portal, data_dir, monkeypatch, fake_smtp) -> None:
    """SMTP 已配置时保持原顺序：坏快照 409 → reviewer 403 forbidden → 无审批身份 403；均不签发/不发信。"""
    fixed = "830275"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    biz = _login(portal, data_dir, email="biz@c.com", approval_role="business")
    sha = biz.sha()

    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": "0" * 64})
    assert r.status == 409 and r.code == "snapshot_stale"

    rev = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = rev.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 403 and r.code == "forbidden"

    nobody = _login(portal, data_dir, email="n@c.com", role=APPROVER)
    r = nobody.post("/api/portal/otp/go-live", {"snapshot_sha256": nobody.sha()})
    assert r.status == 403 and r.code == "approval_role_invalid"

    assert _otp_files(data_dir) == []
    assert fake_smtp.messages == []
    assert approvals.list_approvals(data_dir, "e1") == []


# ---------------------------------------------------------------- 6. 作废 helper 边界

def test_invalidate_otp_challenge_helper_is_safe(tmp_path: Path) -> None:
    """invalidate_otp_challenge：锁内写 superseded_at、不删文件、重复调用不改时间、非法入参返回 False、
    非安全 reason 折叠为 unknown；verify_otp 判 superseded。"""
    data_dir = tmp_path / "var"
    data_dir.mkdir()
    _seed_engagement(data_dir, "e1")
    sha = _publish(data_dir, "e1")
    issued = otp.request_otp(data_dir, engagement_id="e1", email="biz@c.com",
                             snapshot_sha256=sha, step="business")
    assert otp.invalidate_otp_challenge(
        data_dir, engagement_id="e1", challenge_id=issued.challenge_id, reason="connect_failed") is True
    path = otp.otp_dir(data_dir, "e1") / f"{issued.challenge_id}.json"
    assert path.exists()   # 不删除 OTP 文件
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert rec["superseded_at"]
    first_ts = rec["superseded_at"]

    # 重复调用：不改写已有 superseded_at
    assert otp.invalidate_otp_challenge(
        data_dir, engagement_id="e1", challenge_id=issued.challenge_id, reason="send_failed") is True
    rec2 = json.loads(path.read_text(encoding="utf-8"))
    assert rec2["superseded_at"] == first_ts
    assert len(_audit_rows(data_dir, "otp_delivery_failed")) == 2

    # verify_otp 判 superseded（不消费、不计失败）
    with pytest.raises(otp.OtpError) as ei:
        otp.verify_otp(data_dir, challenge_id=issued.challenge_id, code=issued.code,
                       engagement_id="e1", email="biz@c.com", snapshot_sha256=sha, step="business")
    assert ei.value.code == "superseded"
    assert json.loads(path.read_text(encoding="utf-8"))["consumed_at"] == ""

    # 非法/不存在入参 → False，不抛
    assert otp.invalidate_otp_challenge(
        data_dir, engagement_id="e1", challenge_id="../escape") is False
    assert otp.invalidate_otp_challenge(
        data_dir, engagement_id="e1", challenge_id="otp-missing") is False
    assert otp.invalidate_otp_challenge(
        data_dir, engagement_id="../e1", challenge_id=issued.challenge_id) is False

    # 非安全 reason 折叠为 unknown（用不同邮箱/步骤规避同邮箱 60s 冷却）
    issued2 = otp.request_otp(data_dir, engagement_id="e1", email="risk@c.com",
                              snapshot_sha256=sha, step="risk")
    assert otp.invalidate_otp_challenge(
        data_dir, engagement_id="e1", challenge_id=issued2.challenge_id,
        reason="Bad Reason; drop table") is True
    rows = _audit_rows(data_dir, "otp_delivery_failed")
    assert rows[-1]["object_id"] == issued2.challenge_id
    assert rows[-1]["detail"]["reason"] == "unknown"
    assert "Bad Reason" not in json.dumps(rows[-1], ensure_ascii=False)
    assert issued.code not in json.dumps(auth.read_audit(data_dir), ensure_ascii=False)
    assert issued2.code not in json.dumps(auth.read_audit(data_dir), ensure_ascii=False)


# ---------------------------------------------------------------- 7. 静态卫生

def test_http_api_static_no_old_flag_no_print_no_logging() -> None:
    """http_api / http_read / http_write 不再引用旧开关、无 print/logging；确实调用
    send_go_live_otp(..., expires_minutes=10) 并在失败时调 invalidate_otp_challenge；
    otp.py 含 otp_delivery_failed 审计动作。"""
    http_api_src = (REPO_ROOT / "v2" / "portal" / "http_api.py").read_text(encoding="utf-8")
    http_read_src = (REPO_ROOT / "v2" / "portal" / "http_read.py").read_text(encoding="utf-8")
    http_write_src = (REPO_ROOT / "v2" / "portal" / "http_write.py").read_text(encoding="utf-8")
    http_all_src = "\n".join((http_api_src, http_read_src, http_write_src))
    otp_src = (REPO_ROOT / "v2" / "portal" / "otp.py").read_text(encoding="utf-8")
    assert "PORTAL_SMTP_READY" not in http_all_src
    assert "PORTAL_SMTP_READY" not in otp_src
    assert "portal_mailer.send_go_live_otp(" in http_write_src
    assert "expires_minutes=10" in http_write_src
    assert "smtp_send_failed" in http_write_src
    assert "invalidate_otp_challenge" in http_write_src
    assert 'action="otp_delivery_failed"' in otp_src
    assert mailer.MAILER_ERROR_CODES  # 仅确认适配器错误码常量存在
    for name, src in (
        ("http_api.py", http_api_src),
        ("http_read.py", http_read_src),
        ("http_write.py", http_write_src),
        ("otp.py", otp_src),
    ):
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "print", name
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mod = getattr(node, "module", "") or ""
                names = [a.name for a in node.names]
                assert mod != "logging" and "logging" not in names, name
