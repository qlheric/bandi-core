"""TASK-117 内部 Console Template Catalog 只读 API 单元测试。"""
from __future__ import annotations

import contextlib
import http.client
import json
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import server as console  # noqa: E402
from v2.fde import template_catalog as tc  # noqa: E402
from v2.fde import template_store as ts  # noqa: E402

WRONG_TOKEN = "wrong-token-sentinel-117"
SECRET_TEXT = "SECRET-TEMPLATE-BODY-117"


def _ev(**overrides: Any) -> dict:
    base = {"engagement_id": "e1", "customer_ref": "cust-a", "success": True,
            "evidence_ref": "ev:1", "verified_by": "reviewer@local", "notes": ""}
    base.update(overrides)
    return base


def _tpl(**overrides: Any) -> dict:
    base = {
        "format_version": 1, "template_id": "tpl-1", "name": "index review template",
        "level": "pattern", "owner": "product-owner@local", "version": "1.0.0",
        "measured_at": "2026-12-17", "limitations": ["仅适用于索引评审"],
        "evaluation_ref": "eval:1",
        "upgrade_policy": "语义化版本，破坏性变更升主版本",
        "deprecation_policy": "弃用前提前一个版本公告",
        "product_feedback": {"knowledge_refs": [], "component_refs": [], "lesson_refs": []},
        "reuse_evidence": [],
    }
    base.update(overrides)
    return base


def _acc(**overrides: Any) -> dict:
    base = _tpl(template_id="tpl-acc", level="accelerator",
                product_feedback={"knowledge_refs": ["kb:1"], "component_refs": [], "lesson_refs": []},
                reuse_evidence=[_ev()])
    base.update(overrides)
    return base


def _cert(**overrides: Any) -> dict:
    base = _tpl(template_id="tpl-cert", level="certified_solution",
                product_feedback={"knowledge_refs": ["kb:1"], "component_refs": ["cmp:1"], "lesson_refs": []},
                reuse_evidence=[_ev(engagement_id="e1", customer_ref="cust-a", evidence_ref="ev:1"),
                                _ev(engagement_id="e2", customer_ref="cust-b", evidence_ref="ev:2")])
    base.update(overrides)
    return base


def _path_for(data_dir: Path, template_id: str, version: str) -> Path:
    import hashlib
    tid = hashlib.sha256(template_id.encode("utf-8")).hexdigest()
    ver = hashlib.sha256(version.encode("utf-8")).hexdigest()
    return Path(data_dir) / "fde" / "template-catalog" / "templates" / tid / f"{ver}.json"


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    return root


@pytest.fixture()
def make_app(tmp_path: Path, data_dir: Path):
    chain_log = tmp_path / "no-chain.jsonl"
    chain_log.write_text('{"run_id":"r1"}\n', encoding="utf-8")

    def _client() -> Any:
        import types
        obj = types.SimpleNamespace()
        obj.list_runs = lambda limit=50: None
        return obj

    def _make(*, require_read_auth: bool = True) -> console.ConsoleApp:
        return console.ConsoleApp(
            client=_client(), chain_log=chain_log, repo_root=tmp_path, data_dir=data_dir,
            token_path=tmp_path / "console" / "token", job_runner=object(),
            require_read_auth=require_read_auth,
        )
    return _make


@contextlib.contextmanager
def _running(app: console.ConsoleApp, **kwargs: Any):
    httpd = console.make_server(app, host="127.0.0.1", port=0, **kwargs)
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
        self.status, self.headers, self.body = status, headers, body

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    @property
    def code(self) -> str:
        err = self.json.get("error")
        return err["code"] if isinstance(err, dict) else str(err)


def call(srv, method: str, path: str, headers: dict[str, str] | None = None) -> Resp:
    host, port = srv[0], srv[1]
    conn = http.client.HTTPConnection(host, port, timeout=15)
    try:
        conn.request(method, path, headers=dict(headers or {}))
        r = conn.getresponse()
        return Resp(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


@pytest.fixture()
def auth(make_app):
    with _running(make_app(require_read_auth=True)) as srv:
        yield srv


@pytest.fixture()
def portal_only_srv(make_app):
    with _running(make_app(require_read_auth=True), portal_only=True) as srv:
        yield srv


def _hdrs(srv) -> dict[str, str]:
    return {"X-Console-Token": srv[2].get_token()}


# ---------------------------------------------------------------- 列表 GET

def test_list_requires_token(auth) -> None:
    r = call(auth, "GET", "/api/fde/templates")
    assert r.status == 401 and r.code == "unauthorized"
    r = call(auth, "GET", "/api/fde/templates", headers={"X-Console-Token": WRONG_TOKEN})
    assert r.status == 401 and r.code == "unauthorized"
    # 详情同样受保护
    r = call(auth, "GET", "/api/fde/templates/tpl-1/1.0.0")
    assert r.status == 401 and r.code == "unauthorized"
    r = call(auth, "GET", "/api/fde/templates/tpl-1/1.0.0", headers={"X-Console-Token": WRONG_TOKEN})
    assert r.status == 401 and r.code == "unauthorized"


def test_portal_only_404_even_with_token(portal_only_srv) -> None:
    h = _hdrs(portal_only_srv)
    for path in ("/api/fde/templates", "/api/fde/templates/tpl-1/1.0.0"):
        r = call(portal_only_srv, "GET", path, headers=h)
        assert r.status == 404, path


def test_empty_catalog_does_not_create_dir(auth, data_dir: Path) -> None:
    before = _tree_bytes(data_dir)
    r = call(auth, "GET", "/api/fde/templates", headers=_hdrs(auth))
    assert r.status == 200
    assert r.json == {"items": [], "count": 0}
    assert not (data_dir / "fde" / "template-catalog").exists()
    assert _tree_bytes(data_dir) == before


def test_list_returns_items_stable_order_and_filters(auth, data_dir: Path) -> None:
    ts.save_template(data_dir, _tpl())
    ts.save_template(data_dir, _acc())
    ts.save_template(data_dir, _cert())
    ts.save_template(data_dir, _tpl(template_id="tpl-2", name="second", version="0.9.0",
                                    owner="other@local"))
    h = _hdrs(auth)
    before = {k: v for k, v in _tree_bytes(data_dir).items() if "template-catalog" in k}
    r = call(auth, "GET", "/api/fde/templates", headers=h)
    assert r.status == 200
    body = r.json
    assert body["count"] == 4 and len(body["items"]) == 4
    assert [(e["template_id"], e["version"]) for e in body["items"]] == [
        ("tpl-1", "1.0.0"), ("tpl-2", "0.9.0"), ("tpl-acc", "1.0.0"), ("tpl-cert", "1.0.0")]
    item = body["items"][0]
    for key in ("template_id", "name", "level", "owner", "version", "measured_at", "eligible",
                "blocked_reasons", "successful_reuses", "distinct_customers"):
        assert key in item, key
    # 过滤
    r = call(auth, "GET", "/api/fde/templates?level=accelerator", headers=h)
    assert [e["template_id"] for e in r.json["items"]] == ["tpl-acc"]
    r = call(auth, "GET", "/api/fde/templates?owner=other%40local", headers=h)
    assert [e["template_id"] for e in r.json["items"]] == ["tpl-2"]
    r = call(auth, "GET", "/api/fde/templates?customer=cust-b", headers=h)
    assert [e["template_id"] for e in r.json["items"]] == ["tpl-cert"]
    r = call(auth, "GET", "/api/fde/templates?eligible_only=1", headers=h)
    assert r.json["count"] == 4
    r = call(auth, "GET", "/api/fde/templates?eligible_only=true&level=certified_solution", headers=h)
    assert [e["template_id"] for e in r.json["items"]] == ["tpl-cert"]
    # 不修改数据
    after = {k: v for k, v in _tree_bytes(data_dir).items() if "template-catalog" in k}
    assert after == before


def test_list_ineligible_certified_reports_blockers(auth, data_dir: Path) -> None:
    ts.save_template(data_dir, _cert(template_id="tpl-c-bad", reuse_evidence=[],
                                     product_feedback={"knowledge_refs": [], "component_refs": [], "lesson_refs": []}))
    r = call(auth, "GET", "/api/fde/templates?eligible_only=1", headers=_hdrs(auth))
    assert r.status == 200 and r.json == {"items": [], "count": 0}
    r = call(auth, "GET", "/api/fde/templates", headers=_hdrs(auth))
    item = r.json["items"][0]
    assert item["eligible"] is False
    assert item["blocked_reasons"]
    assert item["level"] == "certified_solution"


def test_list_invalid_query_is_safe(auth, data_dir: Path) -> None:
    ts.save_template(data_dir, _tpl())
    h = _hdrs(auth)
    # 非法 eligible_only 忽略（按 false）或 400；两种都不 500
    r = call(auth, "GET", "/api/fde/templates?eligible_only=maybe", headers=h)
    assert r.status in (200, 400)
    # 非法 level 过滤掉全部（空列表），不 500
    r = call(auth, "GET", "/api/fde/templates?level=nope", headers=h)
    assert r.status == 200 and r.json["count"] == 0
    # 只取白名单 query；未知参数被忽略
    r = call(auth, "GET", "/api/fde/templates?foo=bar&level=pattern", headers=h)
    assert r.status == 200 and r.json["count"] == 1


# ---------------------------------------------------------------- 详情 GET

@pytest.mark.parametrize("builder", [_tpl, _acc, _cert])
def test_detail_returns_template_and_report(auth, data_dir: Path, builder) -> None:
    data = builder()
    ts.save_template(data_dir, data)
    r = call(auth, "GET", f"/api/fde/templates/{urllib.parse.quote(data['template_id'])}/{urllib.parse.quote(data['version'])}",
             headers=_hdrs(auth))
    assert r.status == 200, r.body
    body = r.json
    assert body["template"] == data
    assert body["report"] == tc.evaluate_template(data)


def test_detail_not_found_404(auth, data_dir: Path) -> None:
    r = call(auth, "GET", "/api/fde/templates/missing/1.0.0", headers=_hdrs(auth))
    assert r.status == 404 and r.code == "not_found"


def test_detail_special_chars_roundtrip(auth, data_dir: Path) -> None:
    data = _tpl(template_id="tpl 特殊/ id?#", version="v 1.0/β")
    ts.save_template(data_dir, data)
    h = _hdrs(auth)
    path = f"/api/fde/templates/{urllib.parse.quote(data['template_id'], safe='')}/{urllib.parse.quote(data['version'], safe='')}"
    r = call(auth, "GET", path, headers=h)
    assert r.status == 200, (path, r.body)
    assert r.json["template"]["template_id"] == data["template_id"]
    assert r.json["template"]["version"] == data["version"]


def test_detail_corrupt_file_safe_error(auth, data_dir: Path) -> None:
    target = _path_for(data_dir, "tpl-bad", "1.0.0")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{not-json " + SECRET_TEXT, encoding="utf-8")
    h = _hdrs(auth)
    r = call(auth, "GET", "/api/fde/templates/tpl-bad/1.0.0", headers=h)
    assert r.status in (409, 500)
    assert r.code == "catalog_corrupt"
    text = r.body.decode("utf-8")
    assert SECRET_TEXT not in text and "Traceback" not in text
    # 列表遇损坏同样安全
    r = call(auth, "GET", "/api/fde/templates", headers=h)
    assert r.status in (409, 500) and r.code == "catalog_corrupt"
    assert SECRET_TEXT not in r.body.decode("utf-8")
    # 损坏文件未被修复/删除
    assert target.is_file()


def test_detail_bad_path_safe(auth, data_dir: Path) -> None:
    h = _hdrs(auth)
    # 空/畸形片段不 500
    for path in ("/api/fde/templates//1.0.0", "/api/fde/templates/a/b/c",
                 "/api/fde/templates/%20/%20", "/api/fde/templates/..%2F..%2F/1"):
        r = call(auth, "GET", path, headers=h)
        assert r.status in (400, 404), (path, r.status)
        assert "Traceback" not in r.body.decode("utf-8")


def test_detail_read_only_no_writes(auth, data_dir: Path) -> None:
    ts.save_template(data_dir, _tpl())
    before = _tree_bytes(data_dir)
    r = call(auth, "GET", "/api/fde/templates/tpl-1/1.0.0", headers=_hdrs(auth))
    assert r.status == 200
    assert _tree_bytes(data_dir) == before


# ---------------------------------------------------------------- 源码/写接口守护

def test_no_write_route_and_no_logging_of_body() -> None:
    src = (REPO_ROOT / "v2" / "console" / "fde_routes.py").read_text(encoding="utf-8")
    assert "serve_templates_list" in src and "serve_template_detail" in src
    # 新路由为只读 GET：handle_fde_write 里不出现 templates 写路由
    w_start = src.index("def handle_fde_write(")
    w_end = src.index("def serve_engagements(", w_start)
    assert '"templates"' not in src[w_start:w_end]
    # 新处理函数里不写日志 / 不 print
    for marker in ("def serve_templates_list", "def serve_template_detail"):
        start = src.index(marker)
        nxt = src.find("\ndef ", start + 1)
        block = src[start:] if nxt < 0 else src[start:nxt]
        for banned in ("print(", "logging.", "write_log.append", "log_message"):
            assert banned not in block, (marker, banned)
