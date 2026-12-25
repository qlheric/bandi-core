"""TASK-083：内部只读 GET 默认要求 X-Console-Token（Console/FDE UI 适配；Portal 客户面不受影响）。

覆盖：
1. require_read_auth=True：内部 GET（/api/fde/engagements、/api/health、/api/runs、/api/tasks、/api/artifacts）
   缺/错 token ⇒ 401 unauthorized 且响应不含内部数据；正确 token ⇒ 200；
2. 静态壳/资源（/、/console.js、/fde/）无需 header（不是 401）；/portal/ 与 Portal API 不走内部 token 闸；
3. portal-only 仍先 404 内部路径（即使 require_read_auth=True 且有正确 token）；
4. 默认 require_read_auth=False 保持兼容（旧测试不红）；错误 GET 产生 read.denied 流水且不含 token 值；
5. 写接口认证语义保持原 token 闸；
6. 前端静态源码守护（console.js / scripts/console.py / fde-ui/src/api.ts）。

注意：token 只放请求头，不进任何断言消息。（代码描述不打印 token。）
"""
from __future__ import annotations

import contextlib
import http.client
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
from v2.portal import auth, http_api  # noqa: E402

#: 内部 evidence 标记：拦截响应里绝不能出现。
SECRET_MARK = "ev-secret-internal"
REVIEWER = "client_reviewer"
#: 错 token 哨兵（断言只比较「不包含」）。
WRONG_TOKEN = "wrong-token-sentinel-083"


# ---------------------------------------------------------------- 夹具

def _seed_engagement(data_dir: Path, eid: str) -> None:
    """种一个带「客户可见 + 内部」两条 evidence 的 Engagement（同 test_portal_only 口径）。"""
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
    """可注入 require_read_auth 的 ConsoleApp 工厂（默认 False，与旧调用一致）。"""
    import types

    chain_log = tmp_path / "no-chain.jsonl"
    chain_log.write_text(
        json.dumps({"run_id": "run_read_auth", "ts": "2026-12-16T00:00:00+08:00"}) + "\n",
        encoding="utf-8",
    )

    def _client() -> Any:
        # 假 M1 客户端：列表不返回（走 chain 兜底），不真发 HTTP。
        obj = types.SimpleNamespace()
        obj.list_runs = lambda limit=50: None
        return obj

    def _make(*, require_read_auth: bool = False) -> console.ConsoleApp:
        return console.ConsoleApp(
            client=_client(),
            chain_log=chain_log,
            repo_root=tmp_path,
            data_dir=data_dir,
            token_path=tmp_path / "console" / "token",
            job_runner=object(),
            require_read_auth=require_read_auth,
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
def read_auth(make_app):
    with _running(make_app(require_read_auth=True)) as srv:
        yield srv


@pytest.fixture()
def compat(make_app):
    """默认 False（旧口径兼容）。"""
    with _running(make_app(require_read_auth=False)) as srv:
        yield srv


@pytest.fixture()
def portal_only_read_auth(make_app):
    """portal-only + require_read_auth=True：证明 404 优先于 401。"""
    with _running(make_app(require_read_auth=True), portal_only=True) as srv:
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


def call(srv, method: str, path: str, body: Any = None, *,
         cookies: str = "", headers: dict[str, str] | None = None) -> Resp:
    host, port = srv[0], srv[1]
    conn = http.client.HTTPConnection(host, port, timeout=10)
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    if cookies:
        hdrs["Cookie"] = cookies
    try:
        conn.request(method, path, body=data, headers=hdrs)
        r = conn.getresponse()
        return Resp(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


#: 受保护的内部 GET（无 token / 错 token 必须 401）。
PROTECTED_GETS = (
    "/api/fde/engagements",
    "/api/fde/engagements/e1",
    "/api/health",
    "/api/runs",
    "/api/tasks",
    "/api/artifacts",
    "/api/agents",
    "/api/audit",
    "/api/fde/engagements/e1/portal/preview",
    "/api/fde/engagements/e1/invites",
    "/api/fde/engagements/e1/change-requests",   # TASK-115
    "/api/fde/templates",                        # TASK-117
    "/api/fde/templates/tpl-1/1.0.0",           # TASK-117
    "/api/fde/allowed-workspaces",               # Phase 0
)


# ---------------------------------------------------------------- 1. 读认证闸

@pytest.mark.parametrize("path", PROTECTED_GETS)
def test_internal_get_requires_token(read_auth, path) -> None:
    r = call(read_auth, "GET", path)
    assert r.status == 401, path
    assert r.json == {"error": {"code": "unauthorized", "message": "缺少或错误的 X-Console-Token。"}}, path
    assert SECRET_MARK not in r.body.decode("utf-8"), path

    r = call(read_auth, "GET", path, headers={"X-Console-Token": WRONG_TOKEN})
    assert r.status == 401, path
    assert r.code == "unauthorized", path
    assert SECRET_MARK not in r.body.decode("utf-8"), path
    assert WRONG_TOKEN not in r.body.decode("utf-8"), path


def test_internal_get_with_valid_token_returns_data(read_auth) -> None:
    token = read_auth[2].get_token()   # 只放请求头，不进断言消息
    headers = {"X-Console-Token": token}
    r = call(read_auth, "GET", "/api/fde/engagements", headers=headers)
    assert r.status == 200, r.body.decode("utf-8", errors="replace")
    payload = r.json
    assert payload["count"] == 1
    assert payload["items"][0]["engagement_id"] == "e1"

    r = call(read_auth, "GET", "/api/fde/engagements/e1", headers=headers)
    assert r.status == 200
    assert r.json.get("engagement", {}).get("engagement_id") == "e1" or r.json.get("engagement_id") == "e1"
    assert SECRET_MARK in r.body.decode("utf-8")

    for path in ("/api/runs", "/api/tasks", "/api/artifacts"):
        r = call(read_auth, "GET", path, headers=headers)
        assert r.status == 200, (path, r.status)


def test_read_denied_audit_entry_has_no_token_value(read_auth, data_dir) -> None:
    r = call(read_auth, "GET", "/api/fde/engagements/e1", headers={"X-Console-Token": WRONG_TOKEN})
    assert r.status == 401 and r.code == "unauthorized"
    log_path = data_dir / "console" / "audit.jsonl"
    assert log_path.is_file()
    raw = log_path.read_text(encoding="utf-8")
    assert WRONG_TOKEN not in raw
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    denied = [row for row in rows if row.get("action") == "read.denied"]
    assert len(denied) == 1
    row = denied[0]
    assert row["actor"] == "anonymous"
    assert row["result"] == "denied"
    assert row["target"] == {"method": "GET", "path": "/api/fde/engagements/e1"}
    assert "token" in (row.get("error") or "")
    assert WRONG_TOKEN not in json.dumps(row, ensure_ascii=False)


# ---------------------------------------------------------------- 2. 静态壳 / Portal 例外

def test_static_shell_not_401_without_header(read_auth, tmp_path, monkeypatch) -> None:
    dist = tmp_path / "fde-dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>fde-shell</html>", encoding="utf-8")
    monkeypatch.setattr(console, "FDE_UI_DIST", dist)
    r = call(read_auth, "GET", "/")
    assert r.status == 200 and b"<html" in r.body.lower()
    r = call(read_auth, "GET", "/console.js")
    assert r.status == 200 and b"getJSON" in r.body
    r = call(read_auth, "GET", "/fde/")
    assert r.status == 200 and b"fde-shell" in r.body
    r = call(read_auth, "GET", "/fde/assets/app.js")
    assert r.status == 200 and b"fde-shell" in r.body   # SPA fallback


def test_portal_surface_not_hit_by_internal_read_auth(read_auth, data_dir, tmp_path, monkeypatch) -> None:
    dist = tmp_path / "portal-dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>portal-index</html>", encoding="utf-8")
    monkeypatch.setattr(http_api, "PORTAL_DIST", dist)

    # 无内部 token：/portal/ 静态正常
    r = call(read_auth, "GET", "/portal/")
    assert r.status == 200 and b"portal-index" in r.body

    # 无会话：Portal API 的 401 仍是 unauthenticated（不是内部 unauthorized）
    r = call(read_auth, "GET", "/api/portal/session")
    assert r.status == 401 and r.code == "unauthenticated"

    # 无内部 token：redeem 正常（200），带会话 Cookie 的 Portal GET 正常
    issued = auth.issue_invite(data_dir, engagement_id="e1", email="rev@c.com",
                               name="rev", role=REVIEWER, created_by="fde@corp.com")
    r = call(read_auth, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    pairs = {}
    for line in r.all("Set-Cookie"):
        name, _, rest = line.partition("=")
        pairs[name] = rest.split(";", 1)[0]
    cookie = f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}"
    r = call(read_auth, "GET", "/api/portal/session", cookies=cookie)
    assert r.status == 200 and r.json["authenticated"] is True
    r = call(read_auth, "GET", "/api/portal/engagement", cookies=cookie)
    assert r.status == 200 and r.json["engagement"]["engagement_id"] == "e1"
    assert SECRET_MARK not in r.body.decode("utf-8")


def test_portal_only_404_precedes_read_auth(portal_only_read_auth) -> None:
    token = portal_only_read_auth[2].get_token()
    for path in ("/api/fde/engagements", "/api/health", "/api/runs", "/api/tasks", "/api/artifacts"):
        r = call(portal_only_read_auth, "GET", path)
        assert r.status == 404 and r.code == "not_found", path
        r = call(portal_only_read_auth, "GET", path, headers={"X-Console-Token": token})
        assert r.status == 404 and r.code == "not_found", path


# ---------------------------------------------------------------- 3. 兼容 / 写接口

def test_default_require_read_auth_false_is_compatible(compat) -> None:
    assert compat[2].require_read_auth is False
    r = call(compat, "GET", "/api/fde/engagements")
    assert r.status == 200 and r.json["count"] == 1


def test_write_auth_semantics_unchanged(read_auth, data_dir) -> None:
    # 无 token 写 ⇒ 原写闸 401 unauthorized + write.denied
    r = call(read_auth, "POST", "/api/tasks", {"title": "x"})
    assert r.status == 401 and r.code == "unauthorized"
    log_path = data_dir / "console" / "audit.jsonl"
    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("action") == "write.denied" for row in rows)
    assert not any(row.get("action") == "read.denied" for row in rows)

    token = read_auth[2].get_token()
    r = call(read_auth, "POST", "/api/auth/check", {}, headers={"X-Console-Token": token})
    assert r.status == 200 and r.json == {"ok": True}
    r = call(read_auth, "POST", "/api/tasks", {"title": "t1"}, headers={"X-Console-Token": token})
    assert r.status == 201, r.body.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- 3.5 TASK-091 非规范目标

def _raw_call(srv, method: str, target: str, *, headers: dict[str, str] | None = None,
              body: bytes = b"") -> tuple[int, bytes]:
    """原始 socket 发请求（不经过 http.client 的路径规范化），读到 EOF。

    服务端对非规范目标会 close_connection=True ⇒ 读到 EOF 即结束。
    声明 Content-Length=0（空体）⇒ 缓冲区无未读字节，关闭为正常 FIN。
    """
    lines = [f"{method} {target} HTTP/1.1", "Host: x",
             f"Content-Length: {len(body)}", "Connection: close"]
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body
    chunks: list[bytes] = []
    with socket.create_connection((srv[0], srv[1]), timeout=10) as sock:
        sock.sendall(raw)
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    resp = b"".join(chunks)
    head, _sep, payload = resp.partition(b"\r\n\r\n")
    assert head.count(b"HTTP/1.") == 1, resp[:200]
    status = int(head.split(b" ", 2)[1])
    return status, payload


NON_CANONICAL_GETS = (
    "api/fde/engagements",
    "api/health",
    "//api/fde/engagements",
    "api/fde/engagements/e1",
)


@pytest.mark.parametrize("target", NON_CANONICAL_GETS)
def test_non_canonical_get_rejected_without_token(read_auth, target) -> None:
    """TASK-091：无前导 / 或 // 开头的 GET 不得进内部 API、不得读数据（无 token）。"""
    status, payload = _raw_call(read_auth, "GET", target)
    assert status in (400, 404, 401), (target, status)
    assert status != 200, target
    text = payload.decode("utf-8", errors="replace")
    assert SECRET_MARK not in text, target
    assert b'"count": 1' not in payload, target


@pytest.mark.parametrize("target", NON_CANONICAL_GETS)
def test_non_canonical_get_rejected_even_with_valid_token(read_auth, target) -> None:
    """TASK-091：带正确 token 的非规范目标也一律 400 拒绝，不返回 200 数据。"""
    token = read_auth[2].get_token()
    status, payload = _raw_call(read_auth, "GET", target,
                                headers={"X-Console-Token": token})
    assert status == 400, (target, status)
    assert SECRET_MARK not in payload.decode("utf-8", errors="replace"), target


def test_canonical_internal_get_behavior_unchanged(read_auth) -> None:
    """TASK-091 回归：正常 /api/fde/engagements 无 token 401、带 token 200。"""
    r = call(read_auth, "GET", "/api/fde/engagements")
    assert r.status == 401 and r.code == "unauthorized"
    assert SECRET_MARK not in r.body.decode("utf-8", errors="replace")
    token = read_auth[2].get_token()
    r = call(read_auth, "GET", "/api/fde/engagements",
             headers={"X-Console-Token": token})
    assert r.status == 200 and r.json["count"] == 1


@pytest.mark.parametrize("with_token", [False, True])
def test_non_canonical_write_rejected_and_not_executed(read_auth, data_dir,
                                                       with_token) -> None:
    """TASK-091：非规范写目标（POST api/tasks）不读 body、不认证后路由、不写。"""
    headers = {}
    if with_token:
        headers["X-Console-Token"] = read_auth[2].get_token()
    status, payload = _raw_call(
        read_auth, "POST", "api/tasks", headers=headers,
        body=json.dumps({"title": "should-not-exist"}).encode("utf-8"),
    )
    assert status in (400, 404), status
    assert b"unauthorized" not in payload
    tasks, _errors = tasks_mod.list_tasks(data_dir)
    assert tasks == []
    assert not (data_dir / "console" / "audit.jsonl").exists()


def test_portal_and_portal_api_unaffected_by_canonical_check(read_auth, data_dir,
                                                             tmp_path,
                                                             monkeypatch) -> None:
    """TASK-091：规范 /portal/ 与 /api/portal/... 行为不变。"""
    dist = tmp_path / "portal-dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>portal-index</html>", encoding="utf-8")
    monkeypatch.setattr(http_api, "PORTAL_DIST", dist)
    r = call(read_auth, "GET", "/portal/")
    assert r.status == 200 and b"portal-index" in r.body
    r = call(read_auth, "GET", "/api/portal/session")
    assert r.status == 401 and r.code == "unauthenticated"
    r = call(read_auth, "GET", "/portal")
    assert r.status == 200


# ---------------------------------------------------------------- 4. 前端静态源码守护

def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _strip_comments(text: str) -> str:
    import re
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def test_console_js_get_json_static_guard() -> None:
    js = _read("v2/console/console.js")
    start = js.index("async function getJSON")
    end = js.index("function errText", start)
    block = js[start:end]
    assert 'headers["X-Console-Token"] = consoleToken' in block
    assert '"Accept": "application/json"' in block
    assert "if (resp.status !== 401) { return res; }" in block
    assert "if (retried) { return res; }" in block
    assert "await requestToken()" in block
    assert "return getJSON(path, true)" in block
    # postJSON 仍复用同一 requestToken（不改写行为）
    pstart = js.index("async function postJSON")
    pend = js.index("/* ── 页签", pstart)
    assert "await requestToken()" in js[pstart:pend]


def test_console_js_request_token_shared_static_guard() -> None:
    js = _read("v2/console/console.js")
    start = js.index("function requestToken()")
    end = js.index("function closeTokenBox", start)
    block = js[start:end]
    assert "if (tokenRetryPromise) { return tokenRetryPromise; }" in block
    assert "tokenRetryPromise = new Promise" in block
    assert "let tokenRetryPromise = null" in js
    # token-save / token-cancel 清空共享 Promise 与 resolver
    save_start = js.index('$("token-save").addEventListener')
    save_end = js.index('$("token-cancel").addEventListener', save_start)
    save_block = js[save_start:save_end]
    assert "tokenRetryResolve = null" in save_block
    assert "tokenRetryPromise = null" in save_block
    cancel_start = save_end
    cancel_end = js.index('$("token-input").addEventListener', cancel_start)
    cancel_block = js[cancel_start:cancel_end]
    assert "tokenRetryResolve = null" in cancel_block
    assert "tokenRetryPromise = null" in cancel_block


def test_console_cli_static_guard() -> None:
    src = _read("scripts/console.py")
    assert "require_read_auth=not portal_only" in src
    assert "内部读接口已要求写 token" in src
    # 启动输出不打印 token 内容（不出现 get_token/ token 值输出）
    out_block = src[src.index("本地控制台已启动"):src.index("# Orca watcher 跟着控制台常驻")]
    assert "get_token" not in out_block


def test_fde_ui_api_ts_static_guard() -> None:
    src = _strip_comments(_read("fde-ui/src/api.ts"))
    modal_src = _strip_comments(_read("fde-ui/src/components/TokenAuthModal.tsx"))
    assert "bandi.console.token" in src
    assert "X-Console-Token" in src
    assert "window.localStorage.getItem" in src
    # v1.10+ 升级为自定义原生 <dialog> 认证弹窗 + 并发单例合并（彻底告别 window.prompt）
    assert "window.prompt(" not in src
    assert "registerTokenPrompt" in src
    assert "tokenPromptPromise" in src
    assert "promptForConsoleToken" in src
    assert "<dialog" in modal_src and "showModal()" in modal_src
    assert "localStorage" not in modal_src
    assert "response.status === 401" in src
    assert "requestJson<T>(path, true)" in src
    assert "throw new Error('401 Unauthorized')" in src
    assert "console.log" not in src and "console.error" not in src
    assert "export async function listEngagements" in src
    assert "export async function getEngagement" in src
