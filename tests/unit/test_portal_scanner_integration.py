"""TASK-110：Portal 上传路由接入 ClamAV 扫描器适配器（默认关闭；假扫描器真子进程）。

覆盖：
1. 解析优先级：handler.app.portal_upload_scanner（非 None）→ 模块 UPLOAD_SCANNER（非 None）→
   环境 PORTAL_SCANNER_* 派生的 clamav_scanner；
2. 无配置 / 配置非法（缺 executable、坏 ARGS JSON、坏 timeout / max_output）→ _scanner 返回 None，
   HTTP 上传保持 fail-closed（201 + status failed / scanner_detail scanner_unavailable，不可下载，不抛 500）；
3. 环境指向 tmp_path 里的合成 Python 假扫描器（sys.executable + args JSON [script]，真子进程）：
   clean（可下载）/ rejected（不可下载）/ 退出码 2（failed，且输出哨兵不进响应、元数据、审计）/
   超时（failed）；
4. 静态卫生：http_api 不引入 shell / logging，不直接调用 print 或读取扫描器 env 原文，
   scanner.py 不反向依赖 http_api；
5. 真实安装 smoke（E:\\ClamAV\\clamscan.exe + E:\\ClamAV\\database）不放进自动测试：每次 clamscan 加载
   官方库约 13s，且依赖 E 盘安装；改为回执中的手工 smoke + docs 说明。自动测试只用 tmp_path 假扫描器。

不联网；不读改 review-receipts；所有脚本与目标文件都在 tmp_path。
"""
from __future__ import annotations

import ast
import base64
import http.client
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth, http_api, snapshots, store, uploads  # noqa: E402

REVIEWER = "client_reviewer"
SCANNER_ENV_KEYS = (
    "PORTAL_SCANNER_EXECUTABLE",
    "PORTAL_SCANNER_ARGS_JSON",
    "PORTAL_SCANNER_TIMEOUT_SECONDS",
    "PORTAL_SCANNER_MAX_OUTPUT_BYTES",
)
# 假扫描器按上传内容里的合成标记决定退出码（隔离区 blob 文件名是随机 up_<hex>.bin，不能靠文件名）
REJECT_MARKER = b"FAKE-SCANNER-MARKER-REJECT"
ERROR_MARKER = b"FAKE-SCANNER-MARKER-ERROR"
TIMEOUT_MARKER = b"FAKE-SCANNER-MARKER-TIMEOUT"
# 假扫描器错误路径输出里的合成哨兵：绝不允许出现在响应 / 元数据 / 审计 / 终端
SCANNER_OUTPUT_SENTINEL = "SCANNER-OUTPUT-SENTINEL-7b3e"

# 纯合成的本地假扫描器（不是真实杀毒软件）；把收到的 argv / pid 追加写进 sidecar。
_FAKE_SCANNER_SOURCE = r'''
"""Synthetic fake scanner used only by tests (not a real antivirus)."""
import json
import os
import sys
import time
from pathlib import Path

LOG = Path(__file__).with_name("fake-scanner-calls.jsonl")
SECRET_SENTINEL = "SCANNER-OUTPUT-SENTINEL-7b3e"


def _record(target):
    entry = {"argv": sys.argv[1:], "target": target, "pid": os.getpid()}
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def main():
    target = sys.argv[-1] if len(sys.argv) > 1 else ""
    _record(target)
    try:
        data = Path(target).read_bytes()
    except OSError:
        return 2
    if b"FAKE-SCANNER-MARKER-REJECT" in data:
        sys.stdout.write("FAKE-FOUND FOUND\n")
        sys.stdout.flush()
        return 1
    if b"FAKE-SCANNER-MARKER-ERROR" in data:
        sys.stdout.write(SECRET_SENTINEL + "\n")
        sys.stdout.flush()
        sys.stderr.write(SECRET_SENTINEL + " stderr\n")
        sys.stderr.flush()
        return 2
    if b"FAKE-SCANNER-MARKER-TIMEOUT" in data:
        time.sleep(30)
        return 0
    sys.stdout.write("clean: OK\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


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


@pytest.fixture(autouse=True)
def _clean_scanner_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例都从「无 env、UPLOAD_SCANNER=None」开始，避免宿主环境污染旧断言。"""
    for key in SCANNER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", None)


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed_engagement(root, "e1")
    snapshots.publish_release(root, "e1", published_by="fde@corp.com")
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
        job_runner=object(),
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


@pytest.fixture()
def fake_scanner(tmp_path: Path) -> SimpleNamespace:
    """在 tmp_path 落纯合成 Python 假扫描器；configure() 把 env 指向它。"""
    script = tmp_path / "fake_scanner.py"
    script.write_text(_FAKE_SCANNER_SOURCE, encoding="utf-8")
    log = tmp_path / "fake-scanner-calls.jsonl"

    def configure(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
        monkeypatch.setenv("PORTAL_SCANNER_EXECUTABLE", sys.executable)
        monkeypatch.setenv("PORTAL_SCANNER_ARGS_JSON", json.dumps([str(script)]))
        monkeypatch.setenv("PORTAL_SCANNER_TIMEOUT_SECONDS", "10")
        monkeypatch.delenv("PORTAL_SCANNER_MAX_OUTPUT_BYTES", raising=False)
        for key, value in overrides.items():
            monkeypatch.setenv(key, value)

    def calls() -> list[dict[str, Any]]:
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]

    return SimpleNamespace(script=script, log=log, configure=configure, calls=calls)


# ---------------------------------------------------------------- HTTP 客户端辅助（同 test_portal_http 口径）

class Resp:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    @property
    def code(self) -> str:
        return self.json["error"]["code"]


def call(portal, method: str, path: str, body: Any = None, *, cookie: str = "",
         csrf: str = "") -> Resp:
    host, port, _app = portal
    conn = http.client.HTTPConnection(host, port, timeout=15)
    hdrs: dict[str, str] = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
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
    def __init__(self, portal, cookie: str, csrf: str) -> None:
        self.portal, self.cookie, self.csrf = portal, cookie, csrf

    def get(self, path: str) -> Resp:
        return call(self.portal, "GET", path, cookie=self.cookie)

    def post(self, path: str, body: Any = None) -> Resp:
        return call(self.portal, "POST", path, body if body is not None else {},
                    cookie=self.cookie, csrf=self.csrf)


def _cookie_pairs(resp: Resp) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in resp.headers:
        if k.lower() != "set-cookie":
            continue
        name, _, rest = v.partition("=")
        out[name] = rest.split(";", 1)[0]
    return out


def _login(portal, data_dir: Path, *, email: str, role: str = REVIEWER) -> Client:
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=email, name=email.split("@")[0],
                               role=role, created_by="fde@corp.com")
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    cookies = _cookie_pairs(r)
    cookie = f"{http_api.SESSION_COOKIE}={cookies[http_api.SESSION_COOKIE]}"
    return Client(portal, cookie, cookies[http_api.CSRF_COOKIE])


def _upload(client: Client, content: bytes, filename: str = "note.txt") -> Resp:
    return client.post("/api/portal/uploads", {
        "filename": filename,
        "content_type": "text/plain",
        "content_base64": base64.b64encode(content).decode("ascii"),
    })


def _handler(app: Any) -> SimpleNamespace:
    return SimpleNamespace(app=app)


def _audit_text(data_dir: Path) -> str:
    path = store.audit_path(data_dir)
    return path.read_text(encoding="utf-8") if path.is_file() else ""


# ---------------------------------------------------------------- 1. 默认关闭 / 无配置 fail-closed

def test_scanner_none_without_env_or_injection(portal) -> None:
    _host, _port, app = portal
    assert getattr(app, "portal_upload_scanner", None) is None
    assert http_api.UPLOAD_SCANNER is None
    assert http_api._scanner(_handler(app)) is None
    # app 显式挂 None 也应继续落到后续优先级，最终仍为 None
    assert http_api._scanner(_handler(SimpleNamespace(portal_upload_scanner=None))) is None


def test_http_upload_without_scanner_fails_closed(portal, data_dir) -> None:
    c = _login(portal, data_dir, email="rev@c.com")
    r = _upload(c, b"hello portal no scanner\n")
    assert r.status == 201
    meta = r.json["upload"]
    assert meta["status"] == "failed"
    assert meta["scanner_detail"] == "scanner_unavailable"
    uid = meta["upload_id"]

    # 不可下载、内核读取也拒绝
    d = c.get(f"/api/portal/uploads/{uid}/download")
    assert d.status == 409 and d.code == "not_clean"
    with pytest.raises(uploads.UploadError) as ei:
        uploads.read_upload_bytes(data_dir, "e1", uid)
    assert ei.value.code == "not_clean"

    # 落盘元数据同为 failed，且不含上传文件内容
    meta_path = uploads.uploads_meta_dir(data_dir, "e1") / f"{uid}.json"
    raw = meta_path.read_text(encoding="utf-8")
    assert json.loads(raw)["status"] == "failed"
    assert "hello portal no scanner" not in raw
    assert "scanner_unavailable" in _audit_text(data_dir)


# ---------------------------------------------------------------- 2. 环境配置 → 假扫描器真子进程

def test_env_fake_scanner_clean_upload_is_downloadable(portal, data_dir, fake_scanner, monkeypatch) -> None:
    _host, _port, app = portal
    fake_scanner.configure(monkeypatch)
    scanner = http_api._scanner(_handler(app))
    assert callable(scanner)

    c = _login(portal, data_dir, email="rev@c.com")
    content = b"hello scanner clean payload\n"
    r = _upload(c, content)
    assert r.status == 201
    meta = r.json["upload"]
    assert meta["status"] == "clean"
    assert meta["scanner_detail"] == ""
    uid = meta["upload_id"]

    d = c.get(f"/api/portal/uploads/{uid}/download")
    assert d.status == 200 and d.body == content

    # 假扫描器确实是独立子进程，收到无 shell 的参数列表与隔离区 blob 路径
    calls = fake_scanner.calls()
    assert len(calls) == 1
    blob = uploads.uploads_blob_dir(data_dir) / f"{uid}.bin"
    assert calls[0]["argv"] == ["--no-summary", "--infected", "--", str(blob)]
    assert calls[0]["pid"] != os.getpid()


def test_env_fake_scanner_rejected_upload_not_downloadable(portal, data_dir, fake_scanner, monkeypatch) -> None:
    fake_scanner.configure(monkeypatch)

    c = _login(portal, data_dir, email="rev@c.com")
    r = _upload(c, b"payload " + REJECT_MARKER + b"\n")
    assert r.status == 201
    meta = r.json["upload"]
    assert meta["status"] == "rejected"
    uid = meta["upload_id"]

    d = c.get(f"/api/portal/uploads/{uid}/download")
    assert d.status == 409 and d.code == "not_clean"
    with pytest.raises(uploads.UploadError) as ei:
        uploads.read_upload_bytes(data_dir, "e1", uid)
    assert ei.value.code == "not_clean"
    assert len(fake_scanner.calls()) == 1


def test_env_fake_scanner_error_marks_failed_without_output_leak(
    portal, data_dir, fake_scanner, monkeypatch, capsys,
) -> None:
    fake_scanner.configure(monkeypatch)

    c = _login(portal, data_dir, email="rev@c.com")
    r = _upload(c, b"payload " + ERROR_MARKER + b"\n")
    assert r.status == 201
    meta = r.json["upload"]
    assert meta["status"] == "failed"
    assert meta["scanner_detail"] == "scanner_error:ScannerError"
    uid = meta["upload_id"]
    assert c.get(f"/api/portal/uploads/{uid}/download").status == 409

    # 扫描器 stdout/stderr 哨兵绝不进响应 / 元数据 / 审计 / 终端
    captured = capsys.readouterr()
    meta_text = (uploads.uploads_meta_dir(data_dir, "e1") / f"{uid}.json").read_text(encoding="utf-8")
    texts = (r.body.decode("utf-8"), meta_text, _audit_text(data_dir), captured.out, captured.err)
    assert all(SCANNER_OUTPUT_SENTINEL not in text for text in texts)
    assert len(fake_scanner.calls()) == 1


def test_env_fake_scanner_timeout_marks_failed(portal, data_dir, fake_scanner, monkeypatch) -> None:
    fake_scanner.configure(monkeypatch, PORTAL_SCANNER_TIMEOUT_SECONDS="0.5")

    c = _login(portal, data_dir, email="rev@c.com")
    started = time.monotonic()
    r = _upload(c, b"payload " + TIMEOUT_MARKER + b"\n")
    elapsed = time.monotonic() - started
    assert r.status == 201
    meta = r.json["upload"]
    assert meta["status"] == "failed"
    assert meta["scanner_detail"] == "scanner_error:ScannerError"
    assert elapsed < 10.0          # 超时被杀，不会等 30s
    assert c.get(f"/api/portal/uploads/{meta['upload_id']}/download").status == 409
    assert len(fake_scanner.calls()) == 1


# ---------------------------------------------------------------- 3. 非法配置 → None + failed，无 500 / 无回显

def test_env_missing_executable_returns_none_and_upload_failed(
    portal, data_dir, monkeypatch, capsys,
) -> None:
    monkeypatch.setenv("PORTAL_SCANNER_ARGS_JSON", '["SECRET-ARGS-SENTINEL"]')
    _host, _port, app = portal
    assert http_api._scanner(_handler(app)) is None

    c = _login(portal, data_dir, email="rev@c.com")
    r = _upload(c, b"hello\n")
    assert r.status == 201
    assert r.json["upload"]["status"] == "failed"
    assert r.json["upload"]["scanner_detail"] == "scanner_unavailable"

    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    for text in (r.body.decode("utf-8"), _audit_text(data_dir)):
        assert "SECRET-ARGS-SENTINEL" not in text


def test_env_bad_args_json_returns_none_and_upload_failed(
    portal, data_dir, monkeypatch, capsys,
) -> None:
    monkeypatch.setenv("PORTAL_SCANNER_EXECUTABLE", sys.executable)
    monkeypatch.setenv("PORTAL_SCANNER_ARGS_JSON", '["SECRET-BAD-ARGS-SENTINEL"')
    _host, _port, app = portal
    assert http_api._scanner(_handler(app)) is None

    c = _login(portal, data_dir, email="rev@c.com")
    r = _upload(c, b"hello\n")
    assert r.status == 201
    assert r.json["upload"]["status"] == "failed"
    assert r.json["upload"]["scanner_detail"] == "scanner_unavailable"

    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    for text in (r.body.decode("utf-8"), _audit_text(data_dir)):
        assert "SECRET-BAD-ARGS-SENTINEL" not in text


@pytest.mark.parametrize(("key", "value"), [
    ("PORTAL_SCANNER_TIMEOUT_SECONDS", "0"),
    ("PORTAL_SCANNER_TIMEOUT_SECONDS", "nan"),
    ("PORTAL_SCANNER_TIMEOUT_SECONDS", "121"),
    ("PORTAL_SCANNER_MAX_OUTPUT_BYTES", "10"),
    ("PORTAL_SCANNER_MAX_OUTPUT_BYTES", "abc"),
])
def test_env_bad_scalar_config_returns_none(monkeypatch, key, value) -> None:
    monkeypatch.setenv("PORTAL_SCANNER_EXECUTABLE", sys.executable)
    monkeypatch.setenv(key, value)
    assert http_api._scanner(_handler(SimpleNamespace())) is None


# ---------------------------------------------------------------- 4. 优先级：显式注入 / 模块变量 > env

def test_app_upload_scanner_takes_priority_over_env(portal, data_dir, fake_scanner, monkeypatch) -> None:
    fake_scanner.configure(monkeypatch)
    _host, _port, app = portal
    explicit = lambda _p: "rejected"
    app.portal_upload_scanner = explicit
    assert http_api._scanner(_handler(app)) is explicit

    c = _login(portal, data_dir, email="rev@c.com")
    # 内容会被 env 假扫描器判 clean；显式注入应优先返回 rejected
    r = _upload(c, b"clean content that env fake scanner would accept\n")
    assert r.status == 201
    assert r.json["upload"]["status"] == "rejected"
    assert fake_scanner.calls() == []


def test_module_upload_scanner_takes_priority_over_env(portal, data_dir, fake_scanner, monkeypatch) -> None:
    fake_scanner.configure(monkeypatch)
    _host, _port, app = portal
    explicit = lambda _p: "rejected"
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", explicit)
    assert http_api._scanner(_handler(app)) is explicit

    c = _login(portal, data_dir, email="rev@c.com")
    r = _upload(c, b"clean content that env fake scanner would accept\n")
    assert r.status == 201
    assert r.json["upload"]["status"] == "rejected"
    assert fake_scanner.calls() == []


def test_app_scanner_none_falls_through_to_env(portal, data_dir, fake_scanner, monkeypatch) -> None:
    fake_scanner.configure(monkeypatch)
    _host, _port, app = portal
    app.portal_upload_scanner = None
    assert callable(http_api._scanner(_handler(app)))

    c = _login(portal, data_dir, email="rev@c.com")
    r = _upload(c, b"clean content via env scanner\n")
    assert r.status == 201
    assert r.json["upload"]["status"] == "clean"
    assert len(fake_scanner.calls()) == 1


def test_legacy_monkeypatch_none_without_env_stays_none(portal) -> None:
    _host, _port, app = portal
    assert http_api.UPLOAD_SCANNER is None
    assert http_api._scanner(_handler(app)) is None


# ---------------------------------------------------------------- 5. 静态卫生

def test_http_api_scanner_wiring_static_hygiene() -> None:
    source = (REPO_ROOT / "v2" / "portal" / "http_api.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported_roots: set[str] = set()
    has_scanner_alias = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported_roots.add(node.module.split(".")[0])
            for alias in node.names:
                if node.level == 1 and alias.name == "scanner" and alias.asname == "portal_scanner":
                    has_scanner_alias = True
    assert has_scanner_alias
    # http_api 不引入 shell / 日志模块（沿用纯标准库 + 内部模块）
    assert imported_roots.isdisjoint({"subprocess", "logging"})
    assert "shell=True" not in source.replace(" ", "")

    scanner_fn = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_scanner"
    )
    fn_source = ast.unparse(scanner_fn)
    assert "os.environ" not in fn_source
    print_calls = [
        node for node in ast.walk(scanner_fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"
    ]
    assert print_calls == []
    # 环境配置统一交给 portal_scanner 解析（不在 http_api 里手读 PORTAL_SCANNER_* 原文）
    attr_names = {node.attr for node in ast.walk(scanner_fn) if isinstance(node, ast.Attribute)}
    assert {"from_env", "is_configured", "clamav_scanner"} <= attr_names

    # scanner.py 保持独立：不反向 import http_api（注释里提到旧注入示例不算依赖）
    scanner_source = (REPO_ROOT / "v2" / "portal" / "scanner.py").read_text(encoding="utf-8")
    scanner_tree = ast.parse(scanner_source)
    for node in ast.walk(scanner_tree):
        if isinstance(node, ast.Import):
            assert all(alias.name.split(".")[-1] != "http_api" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[-1] != "http_api"
            assert all(alias.name != "http_api" for alias in node.names)
