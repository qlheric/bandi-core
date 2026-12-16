"""TASK-070：Client Portal portal-only 监听 —— 收敛客户暴露面。

portal-only 服务器只暴露 `/portal`（含 `/portal/...`）与 `/api/portal/*`；
其余路径（内部 GET / 写接口 / console 页面与静态资源）一律 404 `not_found`，
**即使带正确的内部 X-Console-Token**。默认模式（不传 portal_only）行为不变。

五类断言：
1. 默认模式回归：server.portal_only is False，内部 GET 仍 200（且确实含内部标记 ⇒ 对照组有效）；
2. portal-only 阻断内部 GET：逐路径 404 not_found，不含内部标记、不回 console HTML；
3. portal-only 阻断内部写（带真内部 token）：404 not_found，不建 task、不写内部流水；
4. portal-only 仍服务工作面：/portal/ 静态、redeem、engagement、change-requests 全通；
5. CLI 契约：--portal-only 参数 + main() 的锁文件 / worker / watcher / URL 分流。

注意：内部 token 只拿来放进请求头，**不进任何断言消息**（断言里只比较状态码/错误码）。
"""
from __future__ import annotations

import contextlib
import http.client
import importlib.util
import json
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.console import tasks as tasks_mod  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth, change_requests, http_api  # noqa: E402

#: 内部 evidence 的标记：内部视图里会出现，客户/门户面绝不能出现。
SECRET_MARK = "ev-secret-internal"
APPROVER = "client_approver"
REVIEWER = "client_reviewer"


# ---------------------------------------------------------------- 夹具

def _seed_engagement(data_dir: Path, eid: str) -> None:
    """种一个带「客户可见 + 内部」两条 evidence 的 Engagement。"""
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer=f"客户-{eid}", title="试点", stage="prove",
    ))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),),
        status="locked",
    ))
    for evid, vis in (("ev-client", "client"), (SECRET_MARK, "internal")):
        fde_store.save_evidence(data_dir, fde_models.Evidence(
            evidence_id=evid, engagement_id=eid, ac_ids=("AC-1",), kind="report",
            ref=f"reports/{evid}.md", sha256="a" * 64, visibility=vis,
        ))
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(
        engagement_id=eid, status="ready", evidence_ids=("ev-client", SECRET_MARK),
    ))


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed_engagement(root, "e1")
    return root


@pytest.fixture()
def make_app(tmp_path: Path, data_dir: Path):
    def _make() -> console.ConsoleApp:
        return console.ConsoleApp(
            client=object(),
            chain_log=tmp_path / "no-chain.jsonl",
            repo_root=tmp_path,
            data_dir=data_dir,
            token_path=tmp_path / "console" / "token",   # 在 data_dir 之外 ⇒ 不干扰「data_dir 无新文件」断言
            job_runner=object(),                        # 不起真派活执行器
        )
    return _make


@contextlib.contextmanager
def _running(app: console.ConsoleApp, **kwargs: Any):
    """真起一个服务器（回环 + 随机端口）；yield (host, port, app, httpd)。"""
    httpd = console.make_server(app, host="127.0.0.1", port=0, **kwargs)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[0], httpd.server_address[1], app, httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def internal(make_app):
    with _running(make_app()) as srv:
        yield srv


@pytest.fixture()
def portal_only(make_app):
    with _running(make_app(), portal_only=True) as srv:
        yield srv


class Resp:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status, self.headers, self.body = status, headers, body

    def all(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    @property
    def code(self) -> str:
        return self.json["error"]["code"]


def call(srv, method: str, path: str, body: Any = None, *, cookie: str = "",
         csrf: str = "", headers: dict[str, str] | None = None) -> Resp:
    host, port = srv[0], srv[1]
    conn = http.client.HTTPConnection(host, port, timeout=10)
    hdrs = dict(headers or {})
    data = None
    if body is not None:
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


def _login(srv, data_dir: Path, *, email: str, role: str = REVIEWER) -> tuple[str, str]:
    """签邀请 → redeem → 返回 (session cookie 串, csrf)。"""
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=email, name=email.split("@")[0],
                               role=role, created_by="fde@corp.com")
    r = call(srv, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    pairs = {}
    for line in r.all("Set-Cookie"):
        name, _, rest = line.partition("=")
        pairs[name] = rest.split(";", 1)[0]
    return f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}", pairs[http_api.CSRF_COOKIE]


def _tree(root: Path) -> set[str]:
    """data_dir 下全部文件的相对路径（判「有没有新写盘」）。"""
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


#: portal-only 下必须 404 的内部 GET。
INTERNAL_GETS = (
    "/", "/index.html", "/console.js", "/console.css", "/vendor/three.min.js",
    "/fde", "/fde/", "/fde/index.html",
    "/api/health", "/api/runs", "/api/runs/r1", "/api/tasks", "/api/tasks/t1",
    "/api/fde/engagements", "/api/fde/engagements/e1",
    "/api/artifacts", "/api/artifacts/content?path=x",
    "/api/agents", "/api/audit", "/api/approvals", "/api/jobs", "/api/board",
    "/api/executors", "/api/memory/entries", "/api/events", "/api/nope",
    "/portalx", "/api/portalx",
)

#: portal-only 下必须 404 的内部写（method, path, body）。
INTERNAL_WRITES = (
    ("POST", "/api/tasks", {"title": "x"}),
    ("POST", "/api/auth/check", {}),
    ("POST", "/api/dispatch", {"prompt": "hi"}),
    ("POST", "/api/approvals/c1/approve", {}),
    ("POST", "/api/executors/settings", {}),
    ("POST", "/api/rollback", {"snapshot": "x"}),
    ("POST", "/api/memory/entries", {"text": "x"}),
    ("POST", "/api/merge-queue/merge", {}),
    ("POST", "/api/fde/engagements/e1/portal/publish", {"published_by": "fde@corp.com"}),  # TASK-071
    # TASK-077：CR 内部 FDE 评估 / 紧急 FDE Lead 首签 —— portal-only 下带真 token 也必须 404 且不写盘
    ("POST", "/api/fde/engagements/e1/change-requests/cr_000000000000000000000000/assess",
     {"risk_tier": "normal", "impact_analysis": "x"}),
    ("POST", "/api/fde/engagements/e1/change-requests/cr_000000000000000000000000/emergency-lead",
     {"decision": "approved", "comment": "x"}),
    # TASK-088：CR 紧急 24h 复盘登记 —— portal-only 下带真 token 也必须 404 且不写盘
    ("POST", "/api/fde/engagements/e1/change-requests/cr_000000000000000000000000/post-review",
     {"summary": "复盘", "evidence_refs": ["incident-42"]}),
    ("POST", "/api/nope", {}),
    ("POST", "/", {}),
    ("PUT", "/api/tasks", {"title": "x"}),
    ("DELETE", "/api/tasks/t1", None),
    ("PATCH", "/api/tasks/t1", {}),
)


# ---------------------------------------------------------------- 1. 默认模式回归

def test_default_mode_unchanged(internal, data_dir) -> None:
    """不传 portal_only ⇒ False；内部 GET 仍 200 且含内部标记（对照组：证明标记确实是内部数据）。"""
    _h, _p, app, httpd = internal
    assert httpd.portal_only is False
    r = call(internal, "GET", "/api/fde/engagements")
    assert r.status == 200 and r.json["count"] == 1
    r = call(internal, "GET", "/api/fde/engagements/e1")
    assert r.status == 200
    assert SECRET_MARK in r.body.decode("utf-8")
    # 默认模式下内部写仍按原口径：真 token 能过 auth/check，缺 token 仍 401。
    token = app.get_token()
    r = call(internal, "POST", "/api/auth/check", {}, headers={"X-Console-Token": token})
    assert r.status == 200 and r.json == {"ok": True}
    r = call(internal, "POST", "/api/tasks", {"title": "x"})
    assert r.status == 401 and r.code == "unauthorized"


def test_make_server_flag_and_loopback_only(make_app) -> None:
    """portal_only 只是开关；回环与端口校验照旧。"""
    app = make_app()
    httpd = console.make_server(app, host="127.0.0.1", port=0, portal_only=True)
    try:
        assert httpd.portal_only is True
    finally:
        httpd.server_close()
    with pytest.raises(ValueError):
        console.make_server(app, host="0.0.0.0", port=0, portal_only=True)
    with pytest.raises(ValueError):
        console.make_server(app, host="127.0.0.1", port=18085, portal_only=True)


# ---------------------------------------------------------------- 2. 阻断内部 GET

@pytest.mark.parametrize("path", INTERNAL_GETS)
def test_portal_only_blocks_internal_get(portal_only, path) -> None:
    r = call(portal_only, "GET", path)
    assert r.status == 404, path
    assert r.json == {"error": {"code": "not_found", "message": "没有这个路由"}}, path
    text = r.body.decode("utf-8")
    assert SECRET_MARK not in text
    assert "<html" not in text.lower() and "<!doctype" not in text.lower()
    assert r.all("Content-Type")[0].startswith("application/json")


def test_portal_only_blocks_internal_get_even_with_token(portal_only) -> None:
    token = portal_only[2].get_token()
    for path in ("/api/fde/engagements/e1", "/api/tasks", "/"):
        r = call(portal_only, "GET", path, headers={"X-Console-Token": token})
        assert r.status == 404 and r.code == "not_found", path
        assert SECRET_MARK not in r.body.decode("utf-8")


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS", "TRACE"])
def test_portal_only_unimplemented_methods_leak_nothing(portal_only, method) -> None:
    """未实现方法走 BaseHTTPRequestHandler 默认 501：不回内部内容、不执行内部动作。"""
    r = call(portal_only, method, "/api/fde/engagements/e1")
    assert r.status != 200
    assert SECRET_MARK.encode() not in r.body


# ---------------------------------------------------------------- 3. 阻断内部写（带真 token）

def _raw_head_only(srv, method: str, path: str, *, declared_len: int,
                   headers: dict[str, str] | None = None) -> bytes:
    """原始 socket：只发请求头（声明 Content-Length=declared_len），**不发 body**，读到 EOF。

    * 服务端若去读 body ⇒ 会一直等 ⇒ recv 超时 ⇒ 测试红（证明「不读 body」）；
    * 服务端若不关连接 ⇒ 读不到 EOF ⇒ recv 超时 ⇒ 测试红（证明 close_connection 生效）；
    * 服务端缓冲区里没有未读字节 ⇒ 关连接是正常 FIN，不会被 Windows 打成 RST（结果确定）。
    """
    lines = [f"{method} {path} HTTP/1.1", "Host: x", "Content-Type: application/json",
             f"Content-Length: {declared_len}"]
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")
    chunks: list[bytes] = []
    with socket.create_connection((srv[0], srv[1]), timeout=10) as sock:
        sock.sendall(raw)
        while True:
            data = sock.recv(65536)
            if not data:
                break                    # EOF：连接已被服务端关闭
            chunks.append(data)
    return b"".join(chunks)


def _assert_single_404(resp: bytes, label: Any) -> None:
    """原始响应：恰好一个 HTTP 响应、状态 404、错误码 not_found。"""
    assert resp.count(b"HTTP/1.") == 1, label
    assert resp.split(b" ", 2)[1] == b"404", label
    _head, _sep, payload = resp.partition(b"\r\n\r\n")
    assert json.loads(payload.decode("utf-8")) == {
        "error": {"code": "not_found", "message": "没有这个路由"}}, label


def _check_writes_blocked(srv, data_dir: Path, headers: dict[str, str]) -> None:
    before = _tree(data_dir)
    for method, path, body in INTERNAL_WRITES:
        # (a) 标准客户端、空 body（POST/PUT/PATCH 带 Content-Length: 0）
        r = call(srv, method, path, None, headers=headers)
        assert r.status == 404, (method, path)
        assert r.code == "not_found", (method, path)
        # (b) 声明了 JSON body 的写请求：服务端不读 body 直接 404 并关连接
        declared = len(json.dumps(body).encode("utf-8")) if body is not None else 0
        _assert_single_404(_raw_head_only(srv, method, path, declared_len=declared,
                                          headers=headers), (method, path))
    # 没建任务、没进内部写流水（含 write.denied）、data_dir 无任何新文件
    tasks, _errors = tasks_mod.list_tasks(data_dir)
    assert tasks == []
    assert not (data_dir / "console" / "audit.jsonl").exists()
    assert _tree(data_dir) == before


def test_portal_only_blocks_internal_writes_with_valid_token(portal_only, data_dir) -> None:
    token = portal_only[2].get_token()   # 真内部 token：只放请求头，不进断言消息
    _check_writes_blocked(portal_only, data_dir, {"X-Console-Token": token})


def test_portal_only_blocks_internal_writes_without_token(portal_only, data_dir) -> None:
    """无 token 也是 404（不是 401）⇒ 不进内部 token 闸、不写 write.denied 流水。"""
    _check_writes_blocked(portal_only, data_dir, {})


def test_portal_only_write_with_pipelined_body_not_parsed_as_next_request(portal_only) -> None:
    """同一连接：带 body 的内部 POST + 紧跟一个门户 GET。

    服务端回 404 后关连接 ⇒ 残留 body / 后续请求**不会**被当成下一个请求处理。
    Windows 上服务端关闭仍有未读字节的 socket 会发 RST，客户端可能收不全 ⇒
    这里只断言「绝不出现第二个响应」，并容忍连接被重置（确定性的关连接证据见 `_raw_head_only`）。
    """
    body = b'{"title":"x"}' * 50
    head = ("POST /api/tasks HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n").encode("ascii")
    follow = b"GET /api/portal/session HTTP/1.1\r\nHost: x\r\n\r\n"
    chunks: list[bytes] = []
    with socket.create_connection((portal_only[0], portal_only[1]), timeout=10) as sock:
        sock.sendall(head + body + follow)
        try:
            while True:
                data = sock.recv(65536)  # 服务端不关连接 ⇒ 超时抛错 ⇒ 测试红
                if not data:
                    break
                chunks.append(data)
        except (ConnectionResetError, ConnectionAbortedError):
            pass                         # RST 同样说明服务端已关连接
    resp = b"".join(chunks)
    assert resp.count(b"HTTP/1.") <= 1
    assert b"unauthenticated" not in resp and b"Unsupported method" not in resp
    if resp:
        assert resp.split(b" ", 2)[1] == b"404"
    # 新连接上门户请求不受影响（门户自己的口径）
    r = call(portal_only, "GET", "/api/portal/session")
    assert r.status == 401 and r.code == "unauthenticated"


# ---------------------------------------------------------------- 4. 工作面仍可用

def test_portal_only_serves_portal_workspace(portal_only, data_dir, tmp_path, monkeypatch) -> None:
    dist = tmp_path / "portal-dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>portal-index</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setattr(http_api, "PORTAL_DIST", dist)

    for path in ("/portal", "/portal/", "/portal/review/AC-1"):
        r = call(portal_only, "GET", path)
        assert r.status == 200 and b"portal-index" in r.body, path
    r = call(portal_only, "GET", "/portal/assets/app.js")
    assert r.status == 200 and r.body == b"console.log(1)"

    cookie, csrf = _login(portal_only, data_dir, email="rev@c.com")
    r = call(portal_only, "GET", "/api/portal/session", cookie=cookie)
    assert r.status == 200 and r.json["authenticated"] is True
    # TASK-075：GET /session 会轮换 CSRF，后续写请求必须改用响应返回的新 token
    csrf = r.json["csrf_token"]
    r = call(portal_only, "GET", "/api/portal/engagement", cookie=cookie)
    assert r.status == 200 and r.json["engagement"]["engagement_id"] == "e1"
    assert SECRET_MARK not in r.body.decode("utf-8")
    r = call(portal_only, "POST", "/api/portal/change-requests",
             {"title": "加导出", "description": "CSV"}, cookie=cookie, csrf=csrf)
    assert r.status == 201
    assert len(change_requests.list_change_requests(data_dir, "e1")) == 1
    # 门户 API 自身的 404 / 401 口径不变（没有被 portal-only 404 吃掉）
    r = call(portal_only, "GET", "/api/portal/nope", cookie=cookie)
    assert r.status == 404 and r.code == "not_found"
    r = call(portal_only, "POST", "/api/portal/change-requests", {"title": "t", "description": "d"})
    assert r.status == 401 and r.code == "unauthenticated"


# ---------------------------------------------------------------- 5. CLI 契约

def _load_cli():
    spec = importlib.util.spec_from_file_location("console_cli_task070", REPO_ROOT / "scripts" / "console.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_parser_portal_only_flag() -> None:
    cli = _load_cli()
    parser = cli.build_parser()
    assert parser.parse_args(["--portal-only"]).portal_only is True
    assert parser.parse_args([]).portal_only is False
    assert "--portal-only" in parser.format_help()


class _FakeHttpd:
    def __init__(self) -> None:
        self.server_address = ("127.0.0.1", 18999)

    def serve_forever(self) -> None:
        raise KeyboardInterrupt

    def server_close(self) -> None:
        pass


@pytest.fixture()
def cli_env(tmp_path, monkeypatch):
    """把 main() 的外部依赖全换成记录器：不真起服务、不真建 worker/watcher、不真开浏览器。"""
    cli = _load_cli()
    rec: dict[str, Any] = {"make_server": [], "worker": 0, "watcher": 0, "open": [], "app": [], "atexit": []}
    data = tmp_path / "var"
    monkeypatch.setattr(console, "DEFAULT_DATA_DIR", data)

    class _FakeApp:
        def __init__(self, **kwargs: Any) -> None:
            rec["app"].append(kwargs)
            self.data_dir = data
            self.chain_log = data / "chain.jsonl"

    def _fake_make_server(app, **kwargs):
        rec["make_server"].append(kwargs)
        return _FakeHttpd()

    def _fake_worker(*_a, **_k):
        rec["worker"] += 1
        return lambda _p: None

    def _fake_watcher(**_k):
        rec["watcher"] += 1

    from v2.console import orca_watch, worker
    monkeypatch.setattr(console, "ConsoleApp", _FakeApp)
    monkeypatch.setattr(console, "make_server", _fake_make_server)
    monkeypatch.setattr(worker, "make_approval_worker", _fake_worker)
    monkeypatch.setattr(orca_watch, "start_watcher", _fake_watcher)
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: rec["open"].append(url))
    monkeypatch.setattr(cli.atexit, "register", lambda fn, *a, **k: rec["atexit"].append(fn))
    monkeypatch.delenv("BANDI_ORCA_WATCH", raising=False)
    yield cli, rec, data
    for release in rec["atexit"]:      # 释放测试里拿到的实例锁
        release()


def test_cli_main_portal_only_routing(cli_env, capsys) -> None:
    cli, rec, data = cli_env
    # 内部控制台已持 console.lock ⇒ portal-only 仍能起（独立 portal.lock，不互斥）
    from v2.console.single_instance import InstanceLock
    held = InstanceLock(data / "console" / "console.lock")
    held.acquire()
    try:
        assert cli.main(["--portal-only", "--port", "18999"]) == 0
    finally:
        held.release()
    out = capsys.readouterr().out
    assert rec["make_server"] == [{"host": "127.0.0.1", "port": 18999, "portal_only": True}]
    assert rec["worker"] == 0 and rec["watcher"] == 0
    assert rec["app"][0].get("approval_worker") is None
    assert rec["app"][0].get("require_read_auth") is False   # TASK-083：portal-only 不开内部读闸
    assert rec["open"] == ["http://127.0.0.1:18999/portal/"]
    assert "仅暴露 /portal/ 与 /api/portal/*" in out
    assert (data / "console" / "portal.lock").is_file()


def test_cli_main_default_mode_unchanged(cli_env, capsys) -> None:
    cli, rec, data = cli_env
    assert cli.main(["--port", "18999"]) == 0
    out = capsys.readouterr().out
    assert rec["make_server"] == [{"host": "127.0.0.1", "port": 18999, "portal_only": False}]
    assert rec["worker"] == 1 and rec["watcher"] == 1
    assert rec["app"][0].get("require_read_auth") is True    # TASK-083：默认模式开内部读闸
    assert rec["open"] == ["http://127.0.0.1:18999/"]
    assert "仅暴露" not in out
    assert "控制台停了。" in out          # 默认模式退出提示原文保留
    assert (data / "console" / "console.lock").is_file()
    assert not (data / "console" / "portal.lock").exists()


def test_cli_main_default_mode_respects_console_lock(cli_env, capsys) -> None:
    """默认模式锁口径不变：console.lock 被占 ⇒ 退出码 1，且不起服务。"""
    cli, rec, data = cli_env
    from v2.console.single_instance import InstanceLock
    held = InstanceLock(data / "console" / "console.lock")
    held.acquire()
    try:
        assert cli.main(["--port", "18999", "--no-open"]) == 1
    finally:
        held.release()
    assert rec["make_server"] == []
