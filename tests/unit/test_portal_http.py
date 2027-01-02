"""Client Portal HTTP API 测试（TASK-067）：独立 Cookie/CSRF、鉴权边界、错误码、静态入口。

真起控制台（绑回环 + 随机端口），用 http.client 手工带 Cookie，完全不经过内部 X-Console-Token。
注意：断言里只比较状态码/错误码/键名，不把 raw token / OTP 打到失败输出里。
TASK-069：批准 / OTP 必须回传 GET 拿到的顶层 snapshot_sha256；路由不再替客户封存“当前”。
TASK-071：客户只看 FDE 显式发布的版本 ⇒ 夹具种完数据即发布；“内容变化”= 改 ARD + 显式再发布。
TASK-075：写路由先认证 / CSRF 再读 body；chunked 411；25MiB 上传过 HTTP；XFP 信任开关；GET /session 轮换 CSRF。
TASK-076：OTP 同邮箱 60s 冷却 → 429 otp_rate_limited；旧挑战作废 → 400 otp_superseded；AC 改票按最新状态。
同邮箱第二次申请 OTP 用 _shift_otp_clock 把 OTP 模块时钟前拨 61s，绝不真等。
TASK-109：OTP 就绪改由 PORTAL_SMTP_* 合法配置派生；就绪用例用本地 loopback 假 SMTP 真收发（不再读旧开关）。
TASK-110：上传扫描器解析新增 PORTAL_SCANNER_* 环境派生；下方夹具统一清掉这些 env，保旧 fail-closed 断言稳定。
"""
from __future__ import annotations

import base64
import contextlib
import email
import email.policy
import http.client
import json
import math
import re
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
from v2.portal import approvals, auth, change_requests, http_api, otp, snapshots, store, uploads  # noqa: E402

APPROVER = "client_approver"
REVIEWER = "client_reviewer"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

# TASK-110：上传扫描器解析新增 PORTAL_SCANNER_* 环境派生（_scanner 第三优先级）；
# 旧断言默认「无扫描器 fail-closed」，每个用例先清掉这些 env，避免宿主环境污染。
_SCANNER_ENV_KEYS = (
    "PORTAL_SCANNER_EXECUTABLE",
    "PORTAL_SCANNER_ARGS_JSON",
    "PORTAL_SCANNER_TIMEOUT_SECONDS",
    "PORTAL_SCANNER_MAX_OUTPUT_BYTES",
)


@pytest.fixture(autouse=True)
def _clean_scanner_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for _key in _SCANNER_ENV_KEYS:
        monkeypatch.delenv(_key, raising=False)


# ---------------------------------------------------------------- 夹具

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


def _bump_ard(data_dir: Path, eid: str = "e1", version: int = 2) -> None:
    """FDE 改了 ARD（未发布前客户看不到；需 _publish 后快照 SHA 才变化）。"""
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=version, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", f"首屏 < 1s（v{version}）", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        status="locked",
    ))


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed_engagement(root, "e1")
    _seed_engagement(root, "e2")
    _publish(root, "e1")       # TASK-071：显式发布后客户才看得到内容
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

    def all(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]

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
        """像前端一样：GET engagement，取顶层 snapshot_sha256（客户正在审阅的版本）。"""
        r = self.get("/api/portal/engagement")
        assert r.status == 200
        return r.json["snapshot_sha256"]


def _cookie_pairs(resp: Resp) -> dict[str, str]:
    out = {}
    for line in resp.all("Set-Cookie"):
        name, _, rest = line.partition("=")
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


def _snapshot_files(data_dir: Path, eid: str = "e1") -> list[str]:
    folder = snapshots.snapshots_dir(data_dir, eid)
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


def _otp_files(data_dir: Path, eid: str = "e1") -> list[Path]:
    return sorted(otp.otp_dir(data_dir, eid).glob("*.json"))


def _shift_otp_clock(monkeypatch, seconds: int) -> None:
    """TASK-076：OTP 模块里“未注入时间”的调用一律前拨 seconds 秒（模拟已过冷却），显式 now 不受影响。"""
    real = auth._now
    monkeypatch.setattr(otp, "_now",
                        lambda now=None: real(now) if now is not None else real(None) + timedelta(seconds=seconds))


class _FakeSmtp:
    """测试内最小 SMTP sink（只绑 127.0.0.1:0，纯标准库）；真实 smtplib 经 loopback plain 发信。"""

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
    """受控真实 SMTP 配置（loopback plain）+ 本地假 SMTP 真收发。"""
    _clear_smtp_env(monkeypatch)
    with _FakeSmtp() as smtp:
        _point_smtp_env(monkeypatch, smtp.port)
        yield smtp


@pytest.fixture()
def fake_smtp(monkeypatch):
    with _smtp_env(monkeypatch) as smtp:
        yield smtp


# ---------------------------------------------------------------- 认证 / Cookie

def test_redeem_sets_isolated_cookies_and_session_works(portal, data_dir, monkeypatch) -> None:
    monkeypatch.delenv("PORTAL_COOKIE_SECURE", raising=False)
    issued = auth.issue_invite(data_dir, engagement_id="e1", email="biz@c.com", name="毕总",
                               role=APPROVER, created_by="fde@corp.com", approval_role="business")
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    assert r.json["ok"] is True
    assert set(r.json["session"]) == {"session_id", "email", "name", "role", "engagement_id", "approval_role"}
    assert r.json["session"]["approval_role"] == "business"

    lines = r.all("Set-Cookie")
    sess = next(x for x in lines if x.startswith(http_api.SESSION_COOKIE + "="))
    csrf = next(x for x in lines if x.startswith(http_api.CSRF_COOKIE + "="))
    assert "HttpOnly" in sess and "SameSite=Lax" in sess and "Path=/api/portal" in sess
    assert "HttpOnly" not in csrf and "SameSite=Lax" in csrf and "Path=/api/portal" in csrf
    assert "Secure" not in sess and "Secure" not in csrf   # 本地 http 默认不带 Secure

    pairs = _cookie_pairs(r)
    s = call(portal, "GET", "/api/portal/session", cookie=f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}")
    assert s.status == 200
    assert s.json["authenticated"] is True
    assert s.json["session"]["email"] == "biz@c.com"
    assert s.json["session"]["engagement_id"] == "e1"


def test_secure_flag_when_env_set(portal, data_dir, monkeypatch) -> None:
    monkeypatch.setenv("PORTAL_COOKIE_SECURE", "1")
    issued = auth.issue_invite(data_dir, engagement_id="e1", email="a@c.com", name="A",
                               role=REVIEWER, created_by="fde@corp.com")
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    assert all("Secure" in line for line in r.all("Set-Cookie"))


def test_redeem_invalid_used_and_missing_token(portal, data_dir) -> None:
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": "nope"})
    assert r.status == 401 and r.code == "invite_not_found"
    r = call(portal, "POST", "/api/portal/auth/redeem", {})
    assert r.status == 400 and r.code == "invalid"
    issued = auth.issue_invite(data_dir, engagement_id="e1", email="a@c.com", name="A",
                               role=REVIEWER, created_by="fde@corp.com")
    assert call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token}).status == 200
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 401 and r.code == "invite_used"


def test_missing_or_bad_session_is_401_with_code(portal) -> None:
    for path in ("/api/portal/session", "/api/portal/engagement", "/api/portal/uploads/up_x"):
        r = call(portal, "GET", path)
        assert r.status == 401, path
        assert r.json == {"error": {"code": "unauthenticated", "message": r.json["error"]["message"]}}
        r = call(portal, "GET", path, cookie=f"{http_api.SESSION_COOKIE}=forged")
        assert r.status == 401 and r.code == "unauthenticated"
    # 写请求无会话：先 401（即便带了 CSRF 头）
    r = call(portal, "POST", "/api/portal/change-requests", {"title": "t", "description": "d"}, csrf="x")
    assert r.status == 401 and r.code == "unauthenticated"


def test_write_without_or_with_wrong_csrf_is_403(portal, data_dir) -> None:
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    body = {"title": "加导出", "description": "CSV"}
    r = call(portal, "POST", "/api/portal/change-requests", body, cookie=c.cookie)
    assert r.status == 403 and r.code == "csrf_failed"
    r = c.post("/api/portal/change-requests", body, csrf="wrong-csrf")
    assert r.status == 403 and r.code == "csrf_failed"
    assert change_requests.list_change_requests(data_dir, "e1") == []
    r = c.post("/api/portal/change-requests", body)
    assert r.status == 201


def test_portal_never_uses_internal_token(portal, data_dir, tmp_path) -> None:
    from v2.console import auth as console_auth

    internal = console_auth.load_or_create_token(tmp_path / "console" / "token")
    body = {"title": "t", "description": "d"}
    # 只带内部 token、无门户会话 → 门户自己的 401，而非内部 unauthorized
    r = call(portal, "POST", "/api/portal/change-requests", body, headers={"X-Console-Token": internal})
    assert r.status == 401 and r.code == "unauthenticated"
    # 门户会话 + CSRF、无内部 token → 成功
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    assert c.post("/api/portal/change-requests", body).status == 201
    # 门户请求不进内部写流水（没有 write.denied）
    log = Path(data_dir) / "console" / "audit.jsonl"
    text = log.read_text(encoding="utf-8") if log.exists() else ""
    assert "/api/portal" not in text
    # 门户 Cookie 打内部写接口 → 仍被内部 token 闸拦下
    r = call(portal, "POST", "/api/tasks", {"title": "x"}, cookie=c.cookie, csrf=c.csrf)
    assert r.status == 401 and r.code == "unauthorized"


def test_logout_revokes_session_and_clears_cookies(portal, data_dir) -> None:
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    assert call(portal, "POST", "/api/portal/auth/logout", {}, cookie=c.cookie).status == 403   # 无 CSRF
    r = c.post("/api/portal/auth/logout")
    assert r.status == 200 and r.json == {"ok": True}
    assert all("Max-Age=0" in line for line in r.all("Set-Cookie"))
    assert c.get("/api/portal/session").status == 401
    assert any(row["action"] == "session_logout" for row in auth.read_audit(data_dir))


# ---------------------------------------------------------------- Engagement 视图 / 跨 Engagement

def test_engagement_view_is_client_only(portal, data_dir, monkeypatch) -> None:
    _clear_smtp_env(monkeypatch)
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.get("/api/portal/engagement")
    assert r.status == 200
    v = r.json
    assert set(v) == {"snapshot_sha256", "engagement", "ard", "acceptance", "evidence", "packet",
                      "approvals", "change_requests", "uploads", "lifecycle", "smtp_ready",
                      "governance_tier_mode", "solo_signoff_allowed", "evidence_previews"}
    assert v["smtp_ready"] is False   # TASK-109：未配置 SMTP → false
    # TASK-089：顶层 lifecycle 为旧 stage 兼容投影（fixture stage=prove → phase2 / poc）
    assert v["lifecycle"]["source"] == "legacy_stage_mapping"
    assert v["lifecycle"]["internal_phase"]["key"] == "phase2"
    assert v["lifecycle"]["customer_step"]["key"] == "poc"
    assert v["lifecycle"]["internal_index"] == 2 and v["lifecycle"]["customer_index"] == 1
    assert v["engagement"]["engagement_id"] == "e1"
    assert [e["evidence_id"] for e in v["evidence"]] == ["ev-client"]
    assert v["packet"]["evidence_ids"] == ["ev-client"]
    assert "ev-secret-internal" not in r.body.decode("utf-8")
    assert set(v["approvals"]) == {"ac_statuses", "go_live"}
    assert v["approvals"]["ac_statuses"]["AC-1"]["state"] == "pending"
    assert v["approvals"]["go_live"]["state"] == "pending_business"


def test_engagement_view_exposes_current_snapshot_sha(portal, data_dir) -> None:
    """TASK-069 §3.1-1：顶层 snapshot_sha256 == current_snapshot_sha，64 位小写 hex；GET 不写快照。
    TASK-071：改内容但未发布 → 仍是旧版本；显式发布后才变。"""
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    a = c.sha()
    assert _SHA_RE.match(a)
    assert a == snapshots.current_snapshot_sha(data_dir, "e1")
    files = _snapshot_files(data_dir)
    _bump_ard(data_dir)
    assert c.sha() == a                       # 未发布：客户版本不变
    assert _snapshot_files(data_dir) == files  # GET 不写快照
    b = _publish(data_dir)
    assert c.sha() == b and b != a and b == snapshots.current_snapshot_sha(data_dir, "e1")
    assert _snapshot_files(data_dir) == sorted(files + [f"{b}.json"])


def test_cross_engagement_access_is_denied(portal, data_dir) -> None:
    c1 = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    c2 = _login(portal, data_dir, eid="e2", email="other@c.com", role=REVIEWER)

    assert c1.get("/api/portal/engagement?engagement_id=e2").status == 403
    r = c1.post("/api/portal/change-requests", {"engagement_id": "e2", "title": "t", "description": "d"})
    assert r.status == 403 and r.code == "engagement_forbidden"
    assert change_requests.list_change_requests(data_dir, "e2") == []

    # e2 的对象，e1 会话一律找不到
    up = c2.post("/api/portal/uploads", {"filename": "a.txt", "content_type": "text/plain",
                                         "content_base64": base64.b64encode(b"hi").decode()})
    assert up.status == 201
    uid = up.json["upload"]["upload_id"]
    assert c2.get(f"/api/portal/uploads/{uid}").status == 200
    assert c1.get(f"/api/portal/uploads/{uid}").status == 404
    assert c1.get(f"/api/portal/uploads/{uid}/download").status == 404

    cr = c2.post("/api/portal/change-requests", {"title": "t", "description": "d"}).json["change_request"]
    a1 = _login(portal, data_dir, email="appr@c.com", role=APPROVER)
    r = a1.post(f"/api/portal/change-requests/{cr['cr_id']}/decide", {"decision": "approved"})
    assert r.status == 404 and r.code == "not_found"


# ---------------------------------------------------------------- CR

def test_change_request_submit_and_decide(portal, data_dir) -> None:
    rev = _login(portal, data_dir, email="rev@c.com", role=REVIEWER, name="小李")
    r = rev.post("/api/portal/change-requests", {
        "title": "加导出", "description": "CSV", "rationale": "对账", "expected_date": "2027-01-01",
        "affected_ac_ids": ["AC-1"], "actor_email": "attacker@evil.com", "submitted_by_email": "x@y.com",
    })
    assert r.status == 201
    cr = r.json["change_request"]
    assert cr["submitted_by_email"] == "rev@c.com"   # actor 只取会话
    assert cr["status"] == "requested"

    change_requests.assess_change_request(data_dir, engagement_id="e1", cr_id=cr["cr_id"],
                                          actor_email="fde@corp.com", actor_role="fde",
                                          risk_tier="normal", impact_analysis="影响 AC-1")
    # reviewer 不能决定 → 403
    r = rev.post(f"/api/portal/change-requests/{cr['cr_id']}/decide", {"decision": "approved"})
    assert r.status == 403 and r.code == "forbidden"
    appr = _login(portal, data_dir, email="appr@c.com", role=APPROVER, approval_role="business")
    # body 冒充审批身份 → 403
    r = appr.post(f"/api/portal/change-requests/{cr['cr_id']}/decide",
                  {"decision": "approved", "approval_role": "risk"})
    assert r.status == 403 and r.code == "approval_role_mismatch"
    r = appr.post(f"/api/portal/change-requests/{cr['cr_id']}/decide", {"decision": "approved", "comment": "ok"})
    assert r.status == 200 and r.json["change_request"]["status"] == "approved"
    r = appr.post(f"/api/portal/change-requests/{cr['cr_id']}/decide", {"decision": "approved"})
    assert r.status == 409 and r.code == "already_decided"
    r = appr.post("/api/portal/change-requests/cr_missing/decide", {"decision": "approved"})
    assert r.status == 404 and r.code == "not_found"
    r = appr.post(f"/api/portal/change-requests/{cr['cr_id']}/decide", {"decision": "maybe"})
    assert r.status in (400, 409)

    listed = rev.get("/api/portal/engagement").json["change_requests"]
    assert [x["cr_id"] for x in listed] == [cr["cr_id"]]


def test_change_request_invalid_body_is_400(portal, data_dir) -> None:
    rev = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = rev.post("/api/portal/change-requests", {"title": "", "description": "d"})
    assert r.status == 400 and r.code == "invalid"
    r = rev.post("/api/portal/change-requests", {"title": "t", "description": "d", "affected_ac_ids": [1]})
    assert r.status == 400 and r.code == "invalid"
    r = call(portal, "POST", "/api/portal/change-requests", raw=b"{not json", cookie=rev.cookie, csrf=rev.csrf,
             headers={"Content-Type": "application/json"})
    assert r.status == 400 and r.code == "invalid_json"


# ---------------------------------------------------------------- AC / Go-Live

def test_ac_approval_flow(portal, data_dir) -> None:
    appr = _login(portal, data_dir, email="appr@c.com", role=APPROVER, name="王审批")
    sha = appr.sha()
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "decision": "approved", "comment": "好",
                                               "snapshot_sha256": sha})
    assert r.status == 200
    assert r.json["approval"]["decision"] == "approved"
    assert r.json["approval"]["approver"] == "王审批"
    assert "email" not in r.json["approval"] and "otp_verified" not in r.json["approval"]
    assert r.json["status"]["state"] == "approved"

    view = appr.get("/api/portal/engagement").json
    assert view["approvals"]["ac_statuses"]["AC-1"]["state"] == "approved"
    assert view["approvals"]["ac_statuses"]["AC-2"]["state"] == "pending"
    assert "appr@c.com" not in json.dumps(view["approvals"], ensure_ascii=False)

    rev = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = rev.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": sha})
    assert r.status == 403 and r.code == "forbidden"
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-9", "snapshot_sha256": sha})
    assert r.status == 404 and r.code == "ac_not_found"
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "decision": "maybe", "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "decision_invalid"


def test_http_ac_rejects_stale_snapshot_and_does_not_seal_substitute(portal, data_dir) -> None:
    """TASK-069 §3.1-2：客户 GET 拿到 A；FDE 改内容成 B；带 A 提交 → 409 snapshot_stale，
    不写批准、不封存 B（路由不得替客户签“当前”）。缺失 / 空 / 非字符串 / 格式错 → 同样 409。
    修复前：_route_ac 现场 seal 当前 B 并以 B 记录批准 → 200 → 红。"""
    appr = _login(portal, data_dir, email="appr@c.com", role=APPROVER)
    a = appr.sha()
    _bump_ard(data_dir)
    b = _publish(data_dir)                    # TASK-071：显式发布 B
    assert b != a
    files = _snapshot_files(data_dir)

    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": a})
    assert r.status == 409 and r.code == "snapshot_stale"
    for body in ({"ac_id": "AC-1"},
                 {"ac_id": "AC-1", "snapshot_sha256": ""},
                 {"ac_id": "AC-1", "snapshot_sha256": 123},
                 {"ac_id": "AC-1", "snapshot_sha256": b.upper()},
                 {"ac_id": "AC-1", "snapshot_sha256": b[:-1]}):
        r = appr.post("/api/portal/approvals/ac", body)
        assert r.status == 409 and r.code == "snapshot_stale", body
    assert approvals.list_approvals(data_dir, "e1") == []
    assert _snapshot_files(data_dir) == files       # 没有封存任何“替身”快照
    assert "approval_recorded" not in [row["action"] for row in auth.read_audit(data_dir)]

    # 重新 GET 拿到 B，带 B 提交成功，且记录锚定 B
    assert appr.sha() == b
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": b})
    assert r.status == 200 and r.json["status"]["state"] == "approved"
    recs = approvals.list_approvals(data_dir, "e1", kind="ac")
    assert [x.snapshot_sha256 for x in recs] == [b]
    assert _snapshot_files(data_dir) == files       # 批准不发布 / 不封存


def test_go_live_approve_without_smtp_is_503(portal, data_dir, monkeypatch) -> None:
    _clear_smtp_env(monkeypatch)
    assert http_api.smtp_ready() is False
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    sha = biz.sha()
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "comment": "", "snapshot_sha256": sha})
    assert r.status == 503 and r.code == "smtp_not_configured"
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 503 and r.code == "smtp_not_configured"
    assert biz.get("/api/portal/engagement").json["approvals"]["go_live"]["state"] == "pending_business"


def test_go_live_reject_without_smtp_ok(portal, data_dir, monkeypatch) -> None:
    _clear_smtp_env(monkeypatch)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    sha = biz.sha()
    r = biz.post("/api/portal/approvals/go-live", {"decision": "rejected", "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "comment_required"
    r = biz.post("/api/portal/approvals/go-live", {"decision": "rejected", "comment": "证据不足",
                                                   "snapshot_sha256": sha})
    assert r.status == 200
    assert r.json["status"]["state"] == "rejected"


def test_http_go_live_rejects_stale_snapshot_before_smtp(portal, data_dir, monkeypatch) -> None:
    """TASK-069 §3.1-3：GET 拿 A；改内容成 B；rejected + 原因 带 A → 409 snapshot_stale；
    缺失 SHA 且 SMTP 未配置时也先 409（不是 503）；带当前 SHA 的拒绝成功。
    修复前：_route_go_live 先 seal 当前再判 SMTP → 拒绝 200 / 批准 503 → 红。"""
    _clear_smtp_env(monkeypatch)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    a = biz.sha()
    _bump_ard(data_dir)
    _publish(data_dir)                        # TASK-071：显式发布 B
    files = _snapshot_files(data_dir)

    r = biz.post("/api/portal/approvals/go-live", {"decision": "rejected", "comment": "证据不足",
                                                   "snapshot_sha256": a})
    assert r.status == 409 and r.code == "snapshot_stale"
    for body in ({"decision": "approved"},
                 {"decision": "approved", "snapshot_sha256": a},
                 {"decision": "approved", "snapshot_sha256": None},
                 {"decision": "rejected", "comment": "x"}):
        r = biz.post("/api/portal/approvals/go-live", body)
        assert r.status == 409 and r.code == "snapshot_stale", body
    assert approvals.list_approvals(data_dir, "e1") == []
    assert _snapshot_files(data_dir) == files

    b = biz.sha()
    # 当前 SHA + 批准 + 无 SMTP → 这时才轮到 503
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "snapshot_sha256": b})
    assert r.status == 503 and r.code == "smtp_not_configured"
    r = biz.post("/api/portal/approvals/go-live", {"decision": "rejected", "comment": "证据不足",
                                                   "snapshot_sha256": b})
    assert r.status == 200 and r.json["status"]["state"] == "rejected"
    assert r.json["status"]["snapshot_sha256"] == b
    assert [x.snapshot_sha256 for x in approvals.list_approvals(data_dir, "e1", kind="go_live")] == [b]


def test_go_live_approve_with_smtp_ready(portal, data_dir, monkeypatch, fake_smtp) -> None:
    fixed = "424242"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business", name="毕总")
    sha = biz.sha()
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 200
    assert set(r.json) == {"challenge_id"}   # 不回 code
    cid = r.json["challenge_id"]
    # TASK-109：真实 SMTP 适配器经 loopback 假 SMTP 发出验证码邮件
    assert len(fake_smtp.messages) == 1
    body = fake_smtp.bodies()[0]
    assert fixed in body and "10" in body and "分钟" in body
    assert fixed not in r.body.decode("utf-8")
    # 错码 → otp_invalid_code
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": "000000", "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "otp_invalid_code"
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 200
    assert r.json["status"]["state"] == "pending_risk"
    assert r.json["status"]["approved_by"] == ["毕总"]
    # 同一人再走 risk 步：会话身份是 business → 申请 OTP 时即 wrong_step 409（TASK-069 前移到签发前）
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 409 and r.code == "wrong_step"
    # 直接投票（复用已消费的 OTP）同样 wrong_step 409
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 409 and r.code == "wrong_step"
    # reviewer 不能申请 OTP
    rev = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    assert rev.post("/api/portal/otp/go-live", {"snapshot_sha256": sha}).status == 403


def test_http_otp_go_live_requires_current_snapshot(portal, data_dir, monkeypatch) -> None:
    """TASK-069 §2.5-C5：/otp/go-live 先快照（409）→ 再 SMTP（503）→ 再身份（403）；
    签发的 challenge 绑定当前快照 + 会话步骤；只回 challenge_id。
    修复前：路由不看 body、先判 SMTP、challenge 无绑定 → 红。
    TASK-109：就绪改由配置派生；用本地假 SMTP 真收发。"""
    _clear_smtp_env(monkeypatch)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    a = biz.sha()
    r = biz.post("/api/portal/otp/go-live")                       # 缺 SHA + 无 SMTP → 409 优先
    assert r.status == 409 and r.code == "snapshot_stale"
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": "x"})
    assert r.status == 409 and r.code == "snapshot_stale"
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": a})
    assert r.status == 503 and r.code == "smtp_not_configured"

    with _smtp_env(monkeypatch) as smtp:
        r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": a})
        assert r.status == 200 and set(r.json) == {"challenge_id"}
        assert len(smtp.messages) == 1
        files = _otp_files(data_dir)
        assert len(files) == 1
        rec = json.loads(files[0].read_text(encoding="utf-8"))
        assert rec["snapshot_sha256"] == a and rec["step"] == "business" and rec["email"] == "biz@c.com"

        _bump_ard(data_dir)
        _publish(data_dir)                                       # TASK-071：显式发布 B
        files = _snapshot_files(data_dir)
        r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": a})
        assert r.status == 409 and r.code == "snapshot_stale"
        assert len(_otp_files(data_dir)) == 1                    # 过期快照不落新 OTP
        assert _snapshot_files(data_dir) == files                # 申请 OTP 不封存快照

        # 没有 Go-Live 审批身份的 approver → 403（在 SMTP 检查之后）
        nobody = _login(portal, data_dir, email="n@c.com", role=APPROVER)
        r = nobody.post("/api/portal/otp/go-live", {"snapshot_sha256": nobody.sha()})
        assert r.status == 403 and r.code == "approval_role_invalid"
        assert len(_otp_files(data_dir)) == 1
        assert len(smtp.messages) == 1                           # 403 路径不发信


def test_http_go_live_outdated_shows_history(portal, data_dir, monkeypatch, fake_smtp) -> None:
    """TASK-069 §3.1-4：A 上 business 已批准；改 ARD 成 B；GET 顶层 SHA == B，
    go_live.state == outdated、current is False、business 仍显示历史批准人、go_live.snapshot_sha256 == A。
    修复前：_go_live_view 恒用当前 SHA → pending_business → 红。"""
    fixed = "135790"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business", name="毕总")
    a = biz.sha()
    cid = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": a}).json["challenge_id"]
    assert len(fake_smtp.messages) == 1 and fixed in fake_smtp.bodies()[0]
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": fixed, "snapshot_sha256": a})
    assert r.status == 200 and r.json["status"]["state"] == "pending_risk"

    _bump_ard(data_dir)
    _publish(data_dir)                        # TASK-071：显式发布 B 后旧批准才 outdated
    v = biz.get("/api/portal/engagement").json
    b = v["snapshot_sha256"]
    assert b != a and b == snapshots.current_snapshot_sha(data_dir, "e1")
    gl = v["approvals"]["go_live"]
    assert gl["state"] == "outdated" and gl["current"] is False
    assert gl["snapshot_sha256"] == a
    assert gl["business"]["approver"] == "毕总" and gl["business"]["decision"] == "approved"
    assert gl["risk"] is None

    # 在 B 上重新开始：business 批准后视图切回当前（TASK-076：同邮箱再申请须过 60s 冷却）
    _shift_otp_clock(monkeypatch, 61)
    cid = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": b}).json["challenge_id"]
    assert len(fake_smtp.messages) == 2 and fixed in fake_smtp.bodies()[1]
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": fixed, "snapshot_sha256": b})
    assert r.status == 200
    gl = biz.get("/api/portal/engagement").json["approvals"]["go_live"]
    assert gl["state"] == "pending_risk" and gl["current"] is True and gl["snapshot_sha256"] == b


def test_go_live_view_without_any_history_is_pending_current(portal, data_dir) -> None:
    """没有任何 Go-Live 记录时，内容变化后仍是当前 SHA 的 pending_business（不误报 outdated）。"""
    rev = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    _bump_ard(data_dir)
    _publish(data_dir)
    v = rev.get("/api/portal/engagement").json
    gl = v["approvals"]["go_live"]
    assert gl["state"] == "pending_business" and gl["current"] is True
    assert gl["snapshot_sha256"] == v["snapshot_sha256"]


# ---------------------------------------------------------------- 上传

def test_upload_without_scanner_fails_closed(portal, data_dir, monkeypatch) -> None:
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", None)
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.post("/api/portal/uploads", {"filename": "需求.txt", "content_type": "text/plain",
                                       "content_base64": base64.b64encode(b"hello").decode()})
    assert r.status == 201
    meta = r.json["upload"]
    assert meta["status"] == "failed" and "stored_name" not in meta
    uid = meta["upload_id"]
    r = c.get(f"/api/portal/uploads/{uid}/download")
    assert r.status == 409 and r.code == "not_clean"
    r = c.get(f"/api/portal/uploads/{uid}")
    assert r.status == 200 and r.json["upload"]["upload_id"] == uid
    assert c.get("/api/portal/uploads/up_missing").status == 404
    listed = c.get("/api/portal/engagement").json["uploads"]
    assert [u["upload_id"] for u in listed] == [uid]
    assert all("content_base64" not in u and "stored_name" not in u for u in listed)


def test_upload_clean_download_has_safe_disposition(portal, data_dir, monkeypatch) -> None:
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", lambda _p: "clean")
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.post("/api/portal/uploads", {"filename": 'evil"name;x=1 报告.txt', "content_type": "text/html",
                                       "content_base64": base64.b64encode(b"hello world").decode()})
    assert r.status == 201 and r.json["upload"]["status"] == "clean"
    uid = r.json["upload"]["upload_id"]
    d = c.get(f"/api/portal/uploads/{uid}/download")
    assert d.status == 200
    assert d.body == b"hello world"
    assert d.header("Content-Type") == "application/octet-stream"
    cd = d.header("Content-Disposition")
    assert cd.startswith("attachment; filename=\"")
    ascii_part = cd.split('filename="', 1)[1].split('"', 1)[0]
    assert '"' not in ascii_part and ";" not in ascii_part and "\r" not in cd and "\n" not in cd
    assert "filename*=UTF-8''" in cd


def test_upload_invalid_base64_and_type(portal, data_dir) -> None:
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.post("/api/portal/uploads", {"filename": "a.txt", "content_base64": "!!!not-base64!!!"})
    assert r.status == 400 and r.code == "invalid_base64"
    r = c.post("/api/portal/uploads", {"filename": "a.exe", "content_base64": base64.b64encode(b"MZ..").decode()})
    assert r.status == 400 and r.code == "type_not_allowed"


def test_oversized_json_body_is_413(portal, data_dir) -> None:
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    host, port, _ = portal
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        conn.putrequest("POST", "/api/portal/change-requests")
        conn.putheader("Cookie", c.cookie)
        conn.putheader("X-Portal-CSRF", c.csrf)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(2 * 1024 * 1024))
        conn.endheaders()
        conn.send(b"{}")   # 故意不发完：服务端按声明长度直接拒绝
        r = conn.getresponse()
        assert r.status == 413
        assert json.loads(r.read())["error"]["code"] == "payload_too_large"
    finally:
        conn.close()


# ---------------------------------------------------------------- TASK-075：HTTP 边界 / CSRF 恢复

#: 所有需要会话的写路由 + 各自“声明长度”（都在各路由上限之内：旧代码会老老实实去读、卡到超时）
WRITE_ROUTES = (
    ("/api/portal/auth/logout", 512 * 1024),
    ("/api/portal/change-requests", 512 * 1024),
    ("/api/portal/change-requests/cr_x/decide", 512 * 1024),
    ("/api/portal/approvals/ac", 512 * 1024),
    ("/api/portal/approvals/go-live", 512 * 1024),
    ("/api/portal/otp/go-live", 512 * 1024),
    ("/api/portal/uploads", 30 * 1024 * 1024),
)


def _partial_post(portal, path: str, declared: int, *, cookie: str = "", csrf: str = "",
                  timeout: float = 5.0) -> Resp:
    """只发头 + 1 字节 body（声明 declared 字节、故意不发完）。服务端若先读 body 就会卡到客户端超时。"""
    host, port, _ = portal
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", path)
        if cookie:
            conn.putheader("Cookie", cookie)
        if csrf:
            conn.putheader("X-Portal-CSRF", csrf)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(declared))
        conn.endheaders()
        conn.send(b"{")
        r = conn.getresponse()
        return Resp(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


def _chunked_post(portal, path: str, *, cookie: str = "", csrf: str = "") -> Resp:
    """Transfer-Encoding: chunked、无 Content-Length 的写请求（body 为 `{}`）。"""
    host, port, _ = portal
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.putrequest("POST", path)
        if cookie:
            conn.putheader("Cookie", cookie)
        if csrf:
            conn.putheader("X-Portal-CSRF", csrf)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        conn.send(b"2\r\n{}\r\n0\r\n\r\n")
        r = conn.getresponse()
        return Resp(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


def _closes(resp: Resp) -> bool:
    return resp.header("Connection").lower() == "close"


def test_unauthenticated_write_rejected_before_reading_body(portal, data_dir) -> None:
    """TASK-075 §A：无会话 / 伪造会话的写请求立即 401 + Connection: close，不读 body。
    修复前：_dispatch_write 先 _read_json_body ⇒ 卡在读声明长度的 body 上 ⇒ 客户端超时 → 红。"""
    for path, declared in WRITE_ROUTES:
        r = _partial_post(portal, path, declared)
        assert r.status == 401 and r.code == "unauthenticated", path
        assert _closes(r), path
        r = _partial_post(portal, path, declared, cookie=f"{http_api.SESSION_COOKIE}=forged", csrf="x")
        assert r.status == 401 and r.code == "unauthenticated", path
        assert _closes(r), path
    assert change_requests.list_change_requests(data_dir, "e1") == []


def test_bad_csrf_write_rejected_before_reading_body(portal, data_dir) -> None:
    """TASK-075 §A：有效会话但缺 / 错 CSRF → 立即 403 csrf_failed + Connection: close，不读 body。
    修复前：同上，先读 body ⇒ 超时 → 红。"""
    c = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    for path, declared in WRITE_ROUTES:
        for bad in ("", "wrong-csrf"):
            r = _partial_post(portal, path, declared, cookie=c.cookie, csrf=bad)
            assert r.status == 403 and r.code == "csrf_failed", path
            assert _closes(r), path
    # 这些被拒请求没有撤销会话 / 落任何对象；正确 CSRF 仍可写
    assert change_requests.list_change_requests(data_dir, "e1") == []
    assert uploads.list_uploads(data_dir, "e1") == []
    assert c.post("/api/portal/change-requests", {"title": "t", "description": "d"}).status == 201


def test_transfer_encoding_is_411_not_empty_body(portal, data_dir) -> None:
    """TASK-075 §A-2：chunked 请求 → 411 length_required + close，绝不当空 body 继续执行。
    修复前：无 Content-Length ⇒ 当 {} ⇒ logout 直接 200 撤销会话 → 红。"""
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = _chunked_post(portal, "/api/portal/auth/logout", cookie=c.cookie, csrf=c.csrf)
    assert r.status == 411 and r.code == "length_required"
    assert _closes(r)
    assert c.get("/api/portal/engagement").status == 200          # 会话没被“空 body 退出”撤销
    assert "session_logout" not in [row["action"] for row in auth.read_audit(data_dir)]
    r = _chunked_post(portal, "/api/portal/change-requests", cookie=c.cookie, csrf=c.csrf)
    assert r.status == 411 and r.code == "length_required" and _closes(r)
    assert change_requests.list_change_requests(data_dir, "e1") == []
    r = _chunked_post(portal, "/api/portal/auth/redeem")
    assert r.status == 411 and r.code == "length_required" and _closes(r)


def test_upload_body_limit_admits_base64_of_max_file() -> None:
    """TASK-075 §B-6 常数守护：HTTP body 上限必须装得下 25MiB 的 base64 + JSON 包装；解码上限仍 = 内核 25MiB。"""
    assert http_api.MAX_UPLOAD_DECODED_BYTES == uploads.MAX_UPLOAD_BYTES == 25 * 1024 * 1024
    assert http_api.MAX_UPLOAD_BODY_BYTES > 4 * math.ceil(uploads.MAX_UPLOAD_BYTES / 3) + 1024


def test_upload_25mib_over_http_is_201_and_one_more_byte_is_413(portal, data_dir, monkeypatch) -> None:
    """TASK-075 §B-6：真 HTTP 上传恰好 25MiB → 201 clean；25MiB+1 → 内核 413 too_large。
    修复前：base64 后约 33.3MiB > 32MiB body 上限 ⇒ 413 payload_too_large → 红。"""
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", lambda _p: "clean")
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    size = uploads.MAX_UPLOAD_BYTES
    r = c.post("/api/portal/uploads", {"filename": "big.txt", "content_type": "text/plain",
                                       "content_base64": base64.b64encode(b"a" * size).decode()})
    assert r.status == 201, r.status
    assert r.json["upload"]["status"] == "clean"
    assert r.json["upload"]["byte_size"] == size
    r = c.post("/api/portal/uploads", {"filename": "big2.txt", "content_type": "text/plain",
                                       "content_base64": base64.b64encode(b"a" * (size + 1)).decode()})
    assert r.status == 413 and r.code == "too_large"
    assert len(uploads.list_uploads(data_dir, "e1")) == 1


def test_forwarded_proto_trusted_only_with_trust_proxy(portal, data_dir, monkeypatch) -> None:
    """TASK-075 §C：X-Forwarded-Proto: https 默认不信任（不加 Secure）；PORTAL_TRUST_PROXY=1 才信。
    修复前：无条件信任该头 ⇒ 默认也带 Secure → 红。"""
    monkeypatch.delenv("PORTAL_COOKIE_SECURE", raising=False)
    monkeypatch.delenv("PORTAL_TRUST_PROXY", raising=False)

    def redeem(email: str) -> list[str]:
        issued = auth.issue_invite(data_dir, engagement_id="e1", email=email, name="X",
                                   role=REVIEWER, created_by="fde@corp.com")
        r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token},
                 headers={"X-Forwarded-Proto": "https"})
        assert r.status == 200
        lines = r.all("Set-Cookie")
        assert len(lines) == 2
        return lines

    assert not any("Secure" in line for line in redeem("a@c.com"))
    monkeypatch.setenv("PORTAL_TRUST_PROXY", "0")
    assert not any("Secure" in line for line in redeem("b@c.com"))
    monkeypatch.setenv("PORTAL_TRUST_PROXY", "1")
    assert all("Secure" in line for line in redeem("c@c.com"))


def test_get_session_rotates_csrf_and_old_one_dies(portal, data_dir) -> None:
    """TASK-075 §D-9/12：GET /session 轮换 CSRF：返回新 csrf_token，旧的立即 403，新的 201；会话仍有效；
    无会话 GET /session 仍 401 且不建会话；raw CSRF 不落盘 / 不进审计。
    修复前：session 响应没有 csrf_token → 红。"""
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    csrf1 = c.csrf
    r = c.get("/api/portal/session")
    assert r.status == 200 and r.json["authenticated"] is True
    assert set(r.json) == {"authenticated", "session", "csrf_token"}
    assert set(r.json["session"]) == {"session_id", "email", "name", "role", "engagement_id", "approval_role"}
    csrf2 = r.json["csrf_token"]
    rotated = isinstance(csrf2, str) and len(csrf2) >= 32 and csrf2 != csrf1
    assert rotated, "GET /session 未返回新的 CSRF"

    # raw CSRF 不落盘（会话文件只存哈希）、不进审计
    session_texts = [p.read_text(encoding="utf-8") for p in store.sessions_dir(data_dir).glob("*.json")]
    leaked = any(csrf2 in t for t in session_texts)
    assert not leaked, "raw CSRF 出现在会话文件里"
    audit_file = store.audit_path(data_dir)
    leaked = audit_file.exists() and csrf2 in audit_file.read_text(encoding="utf-8")
    assert not leaked, "raw CSRF 出现在审计里"

    body = {"title": "加导出", "description": "CSV"}
    r = c.post("/api/portal/change-requests", body, csrf=csrf1)
    assert r.status == 403 and r.code == "csrf_failed"
    r = c.post("/api/portal/change-requests", body, csrf=csrf2)
    assert r.status == 201
    assert c.get("/api/portal/engagement").status == 200       # 原会话仍有效

    before = sorted(p.name for p in store.sessions_dir(data_dir).glob("*.json"))
    r = call(portal, "GET", "/api/portal/session")
    assert r.status == 401 and r.code == "unauthenticated" and "csrf_token" not in r.json
    r = call(portal, "GET", "/api/portal/session", cookie=f"{http_api.SESSION_COOKIE}=forged")
    assert r.status == 401 and r.code == "unauthenticated" and "csrf_token" not in r.json
    assert sorted(p.name for p in store.sessions_dir(data_dir).glob("*.json")) == before


def test_get_session_cross_engagement_does_not_rotate(portal, data_dir) -> None:
    """GET /session?engagement_id=别的 → 403，且不轮换（旧 CSRF 继续可用）。"""
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.get("/api/portal/session?engagement_id=e2")
    assert r.status == 403 and r.code == "engagement_forbidden"
    assert c.post("/api/portal/change-requests", {"title": "t", "description": "d"}).status == 201


def test_logout_failure_keeps_session_then_retry_succeeds(portal, data_dir) -> None:
    """TASK-075 §D-12：错 CSRF 退出 → 403 且会话未撤销；随后正确 CSRF 退出 → 200 并真正撤销。"""
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.post("/api/portal/auth/logout", csrf="wrong-csrf")
    assert r.status == 403 and r.code == "csrf_failed"
    assert c.get("/api/portal/engagement").status == 200
    assert "session_logout" not in [row["action"] for row in auth.read_audit(data_dir)]
    r = c.post("/api/portal/auth/logout")
    assert r.status == 200 and r.json == {"ok": True}
    assert c.get("/api/portal/engagement").status == 401
    assert "session_logout" in [row["action"] for row in auth.read_audit(data_dir)]


def test_multi_tab_csrf_recovery_contract(portal, data_dir) -> None:
    """TASK-079 §D 后端契约（前端 api.ts 自动恢复所依赖）：
    标签页 B 调 GET /session 轮换 CSRF ⇒ 标签页 A 旧值 403 csrf_failed（业务前拒绝、不落对象）；
    A 调一次 GET /session 取新 token ⇒ 同一请求重试 201；会话仍有效；退出同理可恢复。"""
    tab_a = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    tab_b = Client(tab_a.portal, tab_a.cookie, tab_a.csrf, tab_a.session)    # 同一浏览器会话的另一个标签页
    r = tab_b.get("/api/portal/session")
    assert r.status == 200
    tab_b.csrf = r.json["csrf_token"]

    body = {"title": "多标签页", "description": "CSRF 恢复"}
    r = tab_a.post("/api/portal/change-requests", body)                       # A 仍持旧 CSRF
    assert r.status == 403 and r.code == "csrf_failed"
    assert change_requests.list_change_requests(data_dir, "e1") == []          # 被拒请求未创建业务对象
    r = tab_a.get("/api/portal/session")                                       # 恢复：取新 token
    assert r.status == 200 and r.json["authenticated"] is True
    tab_a.csrf = r.json["csrf_token"]
    r = tab_a.post("/api/portal/change-requests", body)                        # 只重试一次 ⇒ 成功
    assert r.status == 201
    assert len(change_requests.list_change_requests(data_dir, "e1")) == 1     # 恰 1 个 CR，无重复
    assert tab_a.get("/api/portal/engagement").status == 200                  # 会话仍有效

    # 退出：B 的 token 已被 A 的恢复轮换 ⇒ B 退出 403 → 恢复 → 重试 200 且会话真正撤销
    r = tab_b.post("/api/portal/auth/logout")
    assert r.status == 403 and r.code == "csrf_failed"
    r = tab_b.get("/api/portal/session")
    assert r.status == 200
    tab_b.csrf = r.json["csrf_token"]
    r = tab_b.post("/api/portal/auth/logout")
    assert r.status == 200 and r.json == {"ok": True}
    assert tab_a.get("/api/portal/engagement").status == 401


def _headers_only(portal, method: str, path: str, declared: int, *, timeout: float = 2.0) -> Resp:
    """只发请求头（声明 declared 字节 Content-Length）、**一个 body 字节都不发**；服务端若先读 body 会卡到超时。"""
    host, port, _ = portal
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest(method, path)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(declared))
        conn.endheaders()
        r = conn.getresponse()
        return Resp(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


@pytest.mark.parametrize(("method", "path", "status", "code"), [
    ("PUT", "/api/portal/uploads", 405, "method_not_allowed"),
    ("DELETE", "/api/portal/change-requests", 405, "method_not_allowed"),
    ("PATCH", "/api/portal/auth/logout", 405, "method_not_allowed"),
    ("PUT", "/api/portal/session", 405, "method_not_allowed"),
    ("POST", "/api/portal/uploads/x1", 405, "method_not_allowed"),
    ("POST", "/api/portal/nope", 404, "not_found"),
    ("PUT", "/api/portal/nope/deeper", 404, "not_found"),
])
def test_unknown_or_wrong_method_write_does_not_read_body(portal, data_dir, method, path, status, code) -> None:
    """TASK-079 §E：未认证、声明 1MB 但不发 body 的未知路径 / 错误方法写请求 ⇒ 2 秒内 404/405 + Connection: close。
    修复前：_dispatch_write 先 _drain_body 阻塞读声明长度 ⇒ 客户端 2 秒超时 → 红。"""
    started = time.monotonic()
    r = _headers_only(portal, method, path, 1024 * 1024)
    assert time.monotonic() - started < 2.0
    assert r.status == status and r.code == code
    assert _closes(r)


def test_legit_authenticated_write_unchanged_after_method_fix(portal, data_dir) -> None:
    """§E 回归：合法已认证 POST 写路径行为不变（仍按路由读 body 并 201）。"""
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    assert c.post("/api/portal/change-requests", {"title": "t", "description": "d"}).status == 201


# ---------------------------------------------------------------- 路由 / 方法

def test_unknown_route_and_wrong_method(portal, data_dir) -> None:
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.get("/api/portal/nope")
    assert r.status == 404 and r.code == "not_found"
    r = c.get("/api/portal/change-requests")
    assert r.status == 405 and r.code == "method_not_allowed"
    r = call(portal, "DELETE", "/api/portal/session", cookie=c.cookie)
    assert r.status == 405 and r.code == "method_not_allowed"


# ---------------------------------------------------------------- 静态入口

def test_portal_static_spa_and_traversal(portal, tmp_path, monkeypatch) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>portal-index</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (dist / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOPSECRET", encoding="utf-8")
    monkeypatch.setattr(http_api, "PORTAL_DIST", dist)

    r = call(portal, "GET", "/portal/")
    assert r.status == 200 and b"portal-index" in r.body
    assert r.header("Content-Type").startswith("text/html")
    r = call(portal, "GET", "/portal")
    assert r.status == 200 and b"portal-index" in r.body
    r = call(portal, "GET", "/portal/assets/app.js")
    assert r.status == 200 and r.body == b"console.log(1)"
    r = call(portal, "GET", "/portal/review/AC-1")   # SPA 回退
    assert r.status == 200 and b"portal-index" in r.body
    for bad in ("/portal/../secret.txt", "/portal/assets/../../secret.txt", "/portal/.env",
                "/portal/..%5c..%5csecret.txt"):
        r = call(portal, "GET", bad)
        assert b"TOPSECRET" not in r.body and b"SECRET=1" not in r.body, bad
    assert call(portal, "GET", "/portal/../secret.txt").status == 404
    # TASK-078：真 HTTP 下的百分号 / 双重编码穿越也 404，且不回退 index
    for bad in ("/portal/%2e%2e/secret.txt", "/portal/%2e%2e%2fsecret.txt",
                "/portal/%252e%252e%252fsecret.txt", "/portal/%5c..%5csecret.txt"):
        r = call(portal, "GET", bad)
        assert r.status == 404, bad
        assert b"TOPSECRET" not in r.body and b"portal-index" not in r.body, bad


def test_portal_static_missing_dist_is_404_hint(portal, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(http_api, "PORTAL_DIST", tmp_path / "no-dist")
    r = call(portal, "GET", "/portal/")
    assert r.status == 404
    assert "build" in r.body.decode("utf-8")


def test_internal_routes_unchanged(portal) -> None:
    """接入 portal 后内部写口径不变：无 token 仍 401 unauthorized；/portalx 不被 portal 吃掉。"""
    r = call(portal, "POST", "/api/tasks", {"title": "x"})
    assert r.status == 401 and r.code == "unauthorized"
    r = call(portal, "GET", "/portalx")
    assert r.status == 404
    assert r.code == "not_found" and "/portalx" in str(r.json["error"].get("message") or "")


# ---------------------------------------------------------------- TASK-076 OTP 频控 / 作废 / AC 改票

def test_map_kernel_error_otp_codes() -> None:
    """rate_limited → 429 otp_rate_limited；superseded → 400 otp_superseded；其它保持 400 otp_<code>。"""
    err = http_api._map_kernel_error(otp.OtpError("rate_limited", "x"))
    assert (err.status, err.code) == (429, "otp_rate_limited")
    err = http_api._map_kernel_error(otp.OtpError("superseded", "x"))
    assert (err.status, err.code) == (400, "otp_superseded")
    for code in ("invalid_code", "used", "locked", "expired", "mismatch", "not_found", "invalid"):
        err = http_api._map_kernel_error(otp.OtpError(code, "x"))
        assert (err.status, err.code) == (400, f"otp_{code}")


def test_http_otp_cooldown_is_429_and_writes_nothing(portal, data_dir, monkeypatch, fake_smtp) -> None:
    """冷却中再 POST /otp/go-live → 429 otp_rate_limited，不落新 challenge；过冷却后 200。
    修复前：无频控 ⇒ 第二次 200 → 红。"""
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    sha = biz.sha()
    assert biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha}).status == 200
    assert len(fake_smtp.messages) == 1
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 429 and r.code == "otp_rate_limited"
    assert len(_otp_files(data_dir)) == 1
    assert len(fake_smtp.messages) == 1                       # 429 不发信
    _shift_otp_clock(monkeypatch, 61)
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 200 and set(r.json) == {"challenge_id"}
    assert len(_otp_files(data_dir)) == 2
    assert len(fake_smtp.messages) == 2


def test_http_superseded_otp_is_400_and_new_one_works(portal, data_dir, monkeypatch, fake_smtp) -> None:
    """重新申请后旧 challenge 批准 → 400 otp_superseded，不写批准；新 challenge 批准 200。"""
    fixed = "975310"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    sha = biz.sha()
    old = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha}).json["challenge_id"]
    _shift_otp_clock(monkeypatch, 61)
    new = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha}).json["challenge_id"]
    assert new != old
    assert len(fake_smtp.messages) == 2 and all(fixed in b for b in fake_smtp.bodies())
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": old,
                                                   "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "otp_superseded"
    assert approvals.list_approvals(data_dir, "e1") == []
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": new,
                                                   "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 200 and r.json["status"]["state"] == "pending_risk"


def test_http_ac_vote_change_status_follows_latest(portal, data_dir) -> None:
    """HTTP：approve → reject → approve，每次响应 status 按最新决定；记录 3 条；同值重试不新增。"""
    appr = _login(portal, data_dir, email="appr@c.com", role=APPROVER)
    sha = appr.sha()
    for decision in ("approved", "rejected", "approved"):
        payload = {"ac_id": "AC-1", "decision": decision, "snapshot_sha256": sha}
        if decision == "rejected":
            payload["comment"] = "口径需补充确认"
        r = appr.post("/api/portal/approvals/ac", payload)
        assert r.status == 200 and r.json["status"]["state"] == decision
        assert r.json["approval"]["decision"] == decision
    assert len(approvals.list_approvals(data_dir, "e1", kind="ac")) == 3
    view = appr.get("/api/portal/engagement").json
    assert view["approvals"]["ac_statuses"]["AC-1"]["state"] == "approved"
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "decision": "approved", "snapshot_sha256": sha})
    assert r.status == 200 and r.json["status"]["state"] == "approved"
    assert len(approvals.list_approvals(data_dir, "e1", kind="ac")) == 3


# ---------------------------------------------------------------- TASK-080：写请求预期归属 engagement_id

def test_expected_engagement_mismatch_rejected_and_correct_one_accepted(portal, data_dir, monkeypatch) -> None:
    """TASK-080 §B-6：前端写请求自动带页面预期归属 engagement_id，服务端 _check_engagement 校验。
    项目 e2 会话（Cookie+CSRF）提交 CR / 上传时 body 带 engagement_id=e1 → 403 engagement_forbidden，
    e1 / e2 均不新增对象；反向 e1 会话 body e2 → 同样 403 且无对象；
    同项目 body 带正确 engagement_id → CR 201、上传 201、AC 批准 200（自动附加字段不破坏正常写入）。
    修复前：服务端不认 body 归属、按 Cookie 会话落盘 ⇒ e2 会话的“甲正文”写进 e2 → 红。"""
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", lambda _p: "clean")
    e1 = _login(portal, data_dir, eid="e1", email="a@c.com", role=REVIEWER)
    e2 = _login(portal, data_dir, eid="e2", email="b@c.com", role=REVIEWER)
    blob = base64.b64encode(b"hi").decode()

    # e2 会话 + 预期归属 e1（模拟旧标签页甲被换成乙的 Cookie）→ 403，两边都不落对象
    r = e2.post("/api/portal/change-requests", {"engagement_id": "e1", "title": "甲的正文",
                                                "description": "d"})
    assert r.status == 403 and r.code == "engagement_forbidden"
    r = e2.post("/api/portal/uploads", {"engagement_id": "e1", "filename": "a.txt",
                                        "content_type": "text/plain", "content_base64": blob})
    assert r.status == 403 and r.code == "engagement_forbidden"
    assert change_requests.list_change_requests(data_dir, "e1") == []
    assert change_requests.list_change_requests(data_dir, "e2") == []
    assert uploads.list_uploads(data_dir, "e1") == []
    assert uploads.list_uploads(data_dir, "e2") == []

    # 反向：e1 会话 body 带 e2 → 403 且 e2 无对象
    r = e1.post("/api/portal/change-requests", {"engagement_id": "e2", "title": "t",
                                                "description": "d"})
    assert r.status == 403 and r.code == "engagement_forbidden"
    r = e1.post("/api/portal/uploads", {"engagement_id": "e2", "filename": "a.txt",
                                        "content_type": "text/plain", "content_base64": blob})
    assert r.status == 403 and r.code == "engagement_forbidden"
    assert change_requests.list_change_requests(data_dir, "e2") == []
    assert uploads.list_uploads(data_dir, "e2") == []
    assert change_requests.list_change_requests(data_dir, "e1") == []
    assert uploads.list_uploads(data_dir, "e1") == []

    # 同项目 body 带正确 engagement_id → 正常写入
    r = e1.post("/api/portal/change-requests", {"engagement_id": "e1", "title": "t",
                                                "description": "d"})
    assert r.status == 201 and r.json["change_request"]["engagement_id"] == "e1"
    r = e1.post("/api/portal/uploads", {"engagement_id": "e1", "filename": "a.txt",
                                        "content_type": "text/plain", "content_base64": blob})
    assert r.status == 201 and r.json["upload"]["engagement_id"] == "e1"
    appr = _login(portal, data_dir, eid="e1", email="appr@c.com", role=APPROVER)
    sha = appr.sha()
    r = appr.post("/api/portal/approvals/ac", {"engagement_id": "e1", "ac_id": "AC-1",
                                               "decision": "approved", "snapshot_sha256": sha})
    assert r.status == 200 and r.json["status"]["state"] == "approved"
    assert len(change_requests.list_change_requests(data_dir, "e1")) == 1
    assert len(uploads.list_uploads(data_dir, "e1")) == 1
