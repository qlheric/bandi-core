"""Client Portal HTTP API 测试（TASK-067）：独立 Cookie/CSRF、鉴权边界、错误码、静态入口。

真起控制台（绑回环 + 随机端口），用 http.client 手工带 Cookie，完全不经过内部 X-Console-Token。
注意：断言里只比较状态码/错误码/键名，不把 raw token / OTP 打到失败输出里。
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import json
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth, change_requests, http_api, otp, uploads  # noqa: E402

APPROVER = "client_approver"
REVIEWER = "client_reviewer"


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


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed_engagement(root, "e1")
    _seed_engagement(root, "e2")
    return root


@pytest.fixture()
def portal(tmp_path: Path, data_dir: Path):
    """起一个真控制台；yield (host, port, app)。"""
    app = console.ConsoleApp(
        client=object(),
        chain_log=tmp_path / "no-chain.jsonl",
        repo_root=tmp_path,
        data_dir=data_dir,
        token_path=tmp_path / "console" / "token",
        job_runner=object(),   # 不起真派活执行器
    )
    httpd = console.make_server(app, host="127.0.0.1", port=0)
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

def test_engagement_view_is_client_only(portal, data_dir) -> None:
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    r = c.get("/api/portal/engagement")
    assert r.status == 200
    v = r.json
    assert set(v) == {"engagement", "ard", "acceptance", "evidence", "packet", "approvals",
                      "change_requests", "uploads"}
    assert v["engagement"]["engagement_id"] == "e1"
    assert [e["evidence_id"] for e in v["evidence"]] == ["ev-client"]
    assert v["packet"]["evidence_ids"] == ["ev-client"]
    assert "ev-secret-internal" not in r.body.decode("utf-8")
    assert set(v["approvals"]) == {"ac_statuses", "go_live"}
    assert v["approvals"]["ac_statuses"]["AC-1"]["state"] == "pending"
    assert v["approvals"]["go_live"]["state"] == "pending_business"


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
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "decision": "approved", "comment": "好"})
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
    r = rev.post("/api/portal/approvals/ac", {"ac_id": "AC-1"})
    assert r.status == 403 and r.code == "forbidden"
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-9"})
    assert r.status == 404 and r.code == "ac_not_found"
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "decision": "maybe"})
    assert r.status == 400 and r.code == "decision_invalid"


def test_go_live_approve_without_smtp_is_503(portal, data_dir, monkeypatch) -> None:
    monkeypatch.delenv("PORTAL_SMTP_READY", raising=False)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "comment": ""})
    assert r.status == 503 and r.code == "smtp_not_configured"
    r = biz.post("/api/portal/otp/go-live")
    assert r.status == 503 and r.code == "smtp_not_configured"
    assert biz.get("/api/portal/engagement").json["approvals"]["go_live"]["state"] == "pending_business"


def test_go_live_reject_without_smtp_ok(portal, data_dir, monkeypatch) -> None:
    monkeypatch.delenv("PORTAL_SMTP_READY", raising=False)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    r = biz.post("/api/portal/approvals/go-live", {"decision": "rejected"})
    assert r.status == 400 and r.code == "comment_required"
    r = biz.post("/api/portal/approvals/go-live", {"decision": "rejected", "comment": "证据不足"})
    assert r.status == 200
    assert r.json["status"]["state"] == "rejected"


def test_go_live_approve_with_smtp_ready(portal, data_dir, monkeypatch) -> None:
    monkeypatch.setenv("PORTAL_SMTP_READY", "1")
    fixed = "424242"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    biz = _login(portal, data_dir, email="biz@c.com", role=APPROVER, approval_role="business", name="毕总")
    r = biz.post("/api/portal/otp/go-live")
    assert r.status == 200
    assert set(r.json) == {"challenge_id"}   # 不回 code
    cid = r.json["challenge_id"]
    # 错码 → otp_invalid_code
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": "000000"})
    assert r.status == 400 and r.code == "otp_invalid_code"
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": fixed})
    assert r.status == 200
    assert r.json["status"]["state"] == "pending_risk"
    assert r.json["status"]["approved_by"] == ["毕总"]
    # 同一人再走 risk 步：会话身份是 business → wrong_step 409
    cid2 = biz.post("/api/portal/otp/go-live").json["challenge_id"]
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid2,
                                                   "otp_code": fixed})
    assert r.status == 409 and r.code == "wrong_step"
    # reviewer 不能申请 OTP
    rev = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    assert rev.post("/api/portal/otp/go-live").status == 403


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
    assert "error" in r.json and not isinstance(r.json["error"], dict)
