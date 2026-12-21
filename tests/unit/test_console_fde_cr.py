"""TASK-115：FDE 重型管理台第二片 —— Change Request 列表 GET 路由 + 既有三类 CR action 路由回归。

覆盖（真实 ConsoleApp + temp data_dir + make_server，不走内核 mock）：
1. 新 GET /api/fde/engagements/{eid}/change-requests：
   - 无 / 错 token 401；正确 token 200 且 shape 为 {engagement_id, change_requests}，
     与 admin.list_change_requests 一致；
   - engagement 不存在 / 非法 id -> 404 not_found；
   - portal-only 监听下即使带正确 token 也 404；
   - 只读：GET 前后业务文件字节不变、不写审计/写流水。
2. 三类既有 POST action 走真实 HTTP（复用，不改内核）：
   - assess：standard 必须 catalog_ref + catalog_version 且命中 seeded 预授权目录（否则 409
     standard_not_preauthorized）；high / emergency 进入 pending_approval；actor_role 由后端固定 fde；
   - emergency-lead：approved / rejected；non-emergency / 重复 / 错误角色 / 无权限被拒；
     actor_role 固定 fde_lead（body 伪造忽略）；
   - post-review：summary + evidence_refs（string[]）；重复复盘 409；非 emergency 409；
     actor_role 固定 fde；
   - 错误安全响应：不含 traceback / 内部路径 / token；写流水不记 token / 正文 / summary / evidence 正文。
3. 非法方法 / 路径边界：GET 单条 / extra 段 404，POST 到列表路径不写盘。

注意：内部 token 只放请求头，不进断言消息；测试数据为合成。
"""
from __future__ import annotations

import contextlib
import http.client
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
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
from v2.portal import auth  # noqa: E402
from v2.portal import change_requests as crm  # noqa: E402
from v2.portal import http_api  # noqa: E402

EID = "e1"
WRONG_TOKEN = "wrong-token-sentinel-115"
REV_EMAIL = "rev@c.com"
APP_EMAIL = "app@c.com"
APPROVER = "client_approver"
CATALOG = {
    "version": "2026.1",
    "entries": [{"id": "std-export", "title": "标准导出变更", "enabled": True}],
}


# ---------------------------------------------------------------- 夹具 / 工具

def _seed_engagement(data_dir: Path, eid: str = EID) -> None:
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer=f"客户-{eid}", title="试点", stage="prove",
    ))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),),
        status="locked",
    ))


def _write_catalog(data_dir: Path, payload: dict | None = None) -> Path:
    path = data_dir / "fde" / "portal" / "standard-catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload or CATALOG, ensure_ascii=False), encoding="utf-8")
    return path


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _write_log_actions(data_dir: Path) -> list[dict]:
    path = data_dir / "console" / "audit.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed_engagement(root)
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
def srv(make_app):
    with _running(make_app(require_read_auth=True)) as running:
        yield running


@pytest.fixture()
def portal_only_srv(make_app):
    with _running(make_app(require_read_auth=True), portal_only=True) as running:
        yield running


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


def call(srv, method: str, path: str, body: Any = None, *, cookies: str = "",
         csrf: str = "", headers: dict[str, str] | None = None) -> Resp:
    conn = http.client.HTTPConnection(srv[0], srv[1], timeout=15)
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    if cookies:
        hdrs["Cookie"] = cookies
    if csrf:
        hdrs["X-Portal-CSRF"] = csrf
    try:
        conn.request(method, path, body=data, headers=hdrs)
        r = conn.getresponse()
        return Resp(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


def _tok(srv) -> dict[str, str]:
    return {"X-Console-Token": srv[2].get_token()}


def _list_path(eid: str = EID) -> str:
    return f"/api/fde/engagements/{eid}/change-requests"


def _cr_path(cr_id: str, verb: str, eid: str = EID) -> str:
    return f"/api/fde/engagements/{eid}/change-requests/{cr_id}/{verb}"


def _login(srv, data_dir: Path, *, email: str, role: str) -> tuple[str, str]:
    issued = auth.issue_invite(data_dir, engagement_id=EID, email=email, name=email.split("@")[0],
                               role=role, created_by="fde@corp.com")
    r = call(srv, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    pairs = {}
    for line in r.headers:
        if line[0].lower() == "set-cookie":
            name, _, rest = line[1].partition("=")
            pairs[name] = rest.split(";", 1)[0]
    return f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}", pairs[http_api.CSRF_COOKIE]


def _submit(srv, data_dir: Path, title: str = "加导出") -> str:
    rev = _login(srv, data_dir, email=REV_EMAIL, role="client_reviewer")
    r = call(srv, "POST", "/api/portal/change-requests",
             {"title": title, "description": "需要 CSV 导出", "affected_ac_ids": ["AC-1"]},
             cookies=rev[0], csrf=rev[1])
    assert r.status == 201
    return r.json["change_request"]["cr_id"]


def _decide(srv, sess: tuple[str, str], cr_id: str, body: dict) -> Resp:
    return call(srv, "POST", f"/api/portal/change-requests/{cr_id}/decide", body,
                cookies=sess[0], csrf=sess[1])


# ---------------------------------------------------------------- 1. 新 GET 列表路由

def test_list_requires_internal_token(srv) -> None:
    r = call(srv, "GET", _list_path())
    assert r.status == 401 and r.code == "unauthorized"
    r = call(srv, "GET", _list_path(), headers={"X-Console-Token": WRONG_TOKEN})
    assert r.status == 401 and r.code == "unauthorized"
    assert WRONG_TOKEN not in r.body.decode("utf-8")


def test_list_shape_matches_admin_and_is_read_only(srv, data_dir) -> None:
    cr1 = _submit(srv, data_dir, "加导出")
    cr2 = _submit(srv, data_dir, "改字段")
    # 先做一次评估，让列表含非默认状态
    r = call(srv, "POST", _cr_path(cr1, "assess"),
             {"risk_tier": "high", "impact_analysis": "影响 AC-1"}, headers=_tok(srv))
    assert r.status == 200

    before = _tree_bytes(data_dir)
    r = call(srv, "GET", _list_path(), headers=_tok(srv))
    after = _tree_bytes(data_dir)

    assert r.status == 200
    payload = r.json
    assert set(payload.keys()) == {"engagement_id", "change_requests"}
    assert payload["engagement_id"] == EID
    assert payload["change_requests"] == portal_admin.list_change_requests(data_dir, EID)
    ids = [row["cr_id"] for row in payload["change_requests"]]
    assert ids == [cr1, cr2]
    row = payload["change_requests"][0]
    for key in ("cr_id", "engagement_id", "title", "status", "risk_tier", "impact_analysis",
                "approvals", "catalog_ref", "catalog_version", "post_review_due_at", "post_review"):
        assert key in row, key
    # 只读：所有文件字节完全不变（不写 CR、不写审计/写流水——GET 前后 console 流水行数不变）
    assert after == before


def test_list_empty_engagement_returns_empty_list(srv, data_dir) -> None:
    _seed_engagement(data_dir, "e-empty")
    r = call(srv, "GET", _list_path("e-empty"), headers=_tok(srv))
    assert r.status == 200
    assert r.json == {"engagement_id": "e-empty", "change_requests": []}


def test_list_missing_engagement_404(srv) -> None:
    r = call(srv, "GET", _list_path("nope"), headers=_tok(srv))
    assert r.status == 404 and r.code == "not_found"
    assert "Traceback" not in r.body.decode("utf-8", errors="replace")
    # 非法 id 段也不得 500
    r = call(srv, "GET", _list_path(".."), headers=_tok(srv))
    assert r.status == 404


def test_list_portal_only_404_even_with_token(portal_only_srv) -> None:
    r = call(portal_only_srv, "GET", _list_path(), headers=_tok(portal_only_srv))
    assert r.status == 404 and r.code == "not_found"


def test_list_bad_methods_and_extra_segments(srv, data_dir) -> None:
    cr_id = _submit(srv, data_dir)
    before = _tree_bytes(data_dir)
    tok = _tok(srv)
    # 未提供单条 CR 的 GET 子路由：404
    r = call(srv, "GET", f"{_list_path()}/{cr_id}", headers=tok)
    assert r.status == 404
    r = call(srv, "GET", f"{_list_path()}/extra", headers=tok)
    assert r.status == 404
    # POST 到列表路径不是 action 路由：不写盘（404 或 501）
    r = call(srv, "POST", _list_path(), {"risk_tier": "high"}, headers=tok)
    assert r.status in (404, 501), r.status
    assert _tree_bytes(data_dir) == before


# ---------------------------------------------------------------- 2. 既有 POST action：assess

def test_assess_standard_requires_preauthorized_catalog(srv, data_dir) -> None:
    cr_id = _submit(srv, data_dir)
    tok = _tok(srv)
    # 未 seed 目录：带全字段也 409 standard_not_preauthorized，状态不变
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "standard", "impact_analysis": "标准变更",
              "catalog_ref": "std-export", "catalog_version": "2026.1"}, headers=tok)
    assert r.status == 409 and r.code == "standard_not_preauthorized"
    assert crm.load_change_request(data_dir, EID, cr_id).status == "requested"

    _write_catalog(data_dir)
    # 缺 catalog_ref / version 或版本不符 / 条目不存在 ⇒ 409，不落盘
    for body in (
        {"risk_tier": "standard", "impact_analysis": "x"},
        {"risk_tier": "standard", "impact_analysis": "x", "catalog_ref": "std-export"},
        {"risk_tier": "standard", "impact_analysis": "x", "catalog_version": "2026.1"},
        {"risk_tier": "standard", "impact_analysis": "x",
         "catalog_ref": "std-export", "catalog_version": "1999.1"},
        {"risk_tier": "standard", "impact_analysis": "x",
         "catalog_ref": "std-nope", "catalog_version": "2026.1"},
    ):
        r = call(srv, "POST", _cr_path(cr_id, "assess"), body, headers=tok)
        assert r.status == 409 and r.code == "standard_not_preauthorized", body
        assert crm.load_change_request(data_dir, EID, cr_id).status == "requested"

    # 命中目录 → 200 approved，记录 catalog 字段与 preauthorized 步骤
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "standard", "impact_analysis": "标准导出变更",
              "catalog_ref": "std-export", "catalog_version": "2026.1",
              "actor_role": "client_approver"},   # body 伪造角色必须被忽略
             headers=tok)
    assert r.status == 200
    cr = r.json["change_request"]
    assert cr["status"] == "approved" and cr["risk_tier"] == "standard"
    assert cr["catalog_ref"] == "std-export" and cr["catalog_version"] == "2026.1"
    assert cr["assessed_by"] == "fde@local"
    steps = [(a["step"], a.get("role"), a["decision"]) for a in cr["approvals"]]
    assert steps == [("preauthorized", "fde", "approved")]
    # 已决定后再评估 ⇒ 409 invalid_state
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "high", "impact_analysis": "重评"}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"


def test_assess_high_and_emergency_enter_pending(srv, data_dir) -> None:
    tok = _tok(srv)
    for tier in ("high", "emergency"):
        cr_id = _submit(srv, data_dir, f"变更-{tier}")
        r = call(srv, "POST", _cr_path(cr_id, "assess"),
                 {"risk_tier": tier, "impact_analysis": f"{tier} 影响分析",
                  "actor_role": "client_approver"}, headers=tok)
        assert r.status == 200, tier
        cr = r.json["change_request"]
        assert cr["status"] == "pending_approval" and cr["risk_tier"] == tier
        assert cr["catalog_ref"] == "" and cr["catalog_version"] == ""
        # 审计 actor_role 固定 fde
        rows = [a for a in auth.read_audit(data_dir)
                if a.get("object_id") == cr_id and a.get("action") == "change_request_assessed"]
        assert len(rows) == 1 and rows[0]["actor_role"] == "fde"
    # 输入校验：impact 必填 / risk_tier 非法 ⇒ 400
    cr_id = _submit(srv, data_dir, "校验")
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "high", "impact_analysis": "   "}, headers=tok)
    assert r.status == 400 and r.code == "invalid"
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "bogus", "impact_analysis": "x"}, headers=tok)
    assert r.status == 400 and r.code == "risk_tier_invalid"


# ---------------------------------------------------------------- 3. 既有 POST action：emergency-lead

def test_emergency_lead_approved_and_rejected(srv, data_dir) -> None:
    tok = _tok(srv)
    cr_id = _submit(srv, data_dir, "紧急热修")
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "线上故障热修"}, headers=tok).status == 200

    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
             {"decision": "approved", "comment": "同意热修",
              "actor_role": "client_approver", "approval_role": "risk"}, headers=tok)
    assert r.status == 200
    cr = r.json["change_request"]
    assert cr["status"] == "pending_approval"
    first = cr["approvals"][0]
    assert (first["step"], first["role"], first["approval_role"], first["decision"]) == (
        "fde_lead", "fde_lead", "", "approved")
    assert first["email"] == "fde-lead@local" and first["comment"] == "同意热修"
    # 重复首签 ⇒ 409 wrong_step（下一步是 client）
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {"decision": "approved"}, headers=tok)
    assert r.status == 409 and r.code == "wrong_step"

    # rejected：另行一张 emergency CR，Lead 拒绝 ⇒ 终态 rejected；客户无法再决定
    cr2 = _submit(srv, data_dir, "紧急回滚")
    assert call(srv, "POST", _cr_path(cr2, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "回滚"}, headers=tok).status == 200
    r = call(srv, "POST", _cr_path(cr2, "emergency-lead"),
             {"decision": "rejected", "comment": "风险过大"}, headers=tok)
    assert r.status == 200
    cr = r.json["change_request"]
    assert cr["status"] == "rejected" and cr["approvals"][0]["decision"] == "rejected"
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    r = _decide(srv, app_sess, cr2, {"decision": "approved"})
    assert r.status == 409 and r.code in ("already_decided", "invalid_state")
    # 终态后再 lead ⇒ already_decided
    r = call(srv, "POST", _cr_path(cr2, "emergency-lead"), {"decision": "approved"}, headers=tok)
    assert r.status == 409 and r.code == "already_decided"


def test_emergency_lead_rejections(srv, data_dir) -> None:
    tok = _tok(srv)
    # 非 emergency（normal pending_approval）⇒ forbidden
    cr_norm = _submit(srv, data_dir, "普通变更")
    assert call(srv, "POST", _cr_path(cr_norm, "assess"),
                {"risk_tier": "normal", "impact_analysis": "普通"}, headers=tok).status == 200
    r = call(srv, "POST", _cr_path(cr_norm, "emergency-lead"), {"decision": "approved"}, headers=tok)
    assert r.status == 403 and r.code == "forbidden"

    # 仍为 requested（未评估）⇒ invalid_state
    cr_req = _submit(srv, data_dir, "未评估")
    r = call(srv, "POST", _cr_path(cr_req, "emergency-lead"), {"decision": "approved"}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"

    # 提交人本人做 Lead ⇒ self_approval_forbidden
    cr_self = _submit(srv, data_dir, "自批")
    assert call(srv, "POST", _cr_path(cr_self, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "热修"}, headers=tok).status == 200
    r = call(srv, "POST", _cr_path(cr_self, "emergency-lead"),
             {"decision": "approved", "actor_email": REV_EMAIL}, headers=tok)
    assert r.status == 403 and r.code == "self_approval_forbidden"

    # 无 / 错 token ⇒ 401，且不产生任何审批记录
    r = call(srv, "POST", _cr_path(cr_self, "emergency-lead"), {"decision": "approved"})
    assert r.status == 401 and r.code == "unauthorized"
    r = call(srv, "POST", _cr_path(cr_self, "emergency-lead"), {"decision": "approved"},
             headers={"X-Console-Token": WRONG_TOKEN})
    assert r.status == 401
    assert crm.load_change_request(data_dir, EID, cr_self).approvals == ()
    # 坏 decision ⇒ 400 decision_invalid
    r = call(srv, "POST", _cr_path(cr_self, "emergency-lead"), {"decision": "maybe"}, headers=tok)
    assert r.status == 400 and r.code == "decision_invalid"


# ---------------------------------------------------------------- 4. 既有 POST action：post-review

def test_post_review_flow_and_rejections(srv, data_dir) -> None:
    tok = _tok(srv)
    cr_id = _submit(srv, data_dir, "紧急热修")
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    # 未批准（仅 Lead 首签）时登记复盘 ⇒ invalid_state
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "热修"}, headers=tok).status == 200
    assert call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
                {"decision": "approved"}, headers=tok).status == 200
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "未批准就复盘", "evidence_refs": ["inc-1"]}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"

    r = _decide(srv, app_sess, cr_id, {"decision": "approved"})
    assert r.status == 200 and r.json["change_request"]["status"] == "approved"
    due = r.json["change_request"]["post_review_due_at"]
    assert due

    # 校验：空 summary / 空 refs / 非字符串元素 ⇒ 400 invalid
    for bad in (
        {"summary": "  ", "evidence_refs": ["inc-1"]},
        {"summary": "复盘", "evidence_refs": []},
        {"summary": "复盘", "evidence_refs": ["ok", 5]},
        {"summary": "复盘", "evidence_refs": {"a": 1}},
        {"summary": 12, "evidence_refs": ["inc-1"]},
    ):
        r = call(srv, "POST", _cr_path(cr_id, "post-review"), bad, headers=tok)
        assert r.status == 400 and r.code == "invalid", bad
    assert crm.load_change_request(data_dir, EID, cr_id).post_review == {}

    # 成功（string[]）；body 伪造 actor_role / approval_role 被忽略
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "已回滚并复盘", "evidence_refs": ["incident-42", "postmortem-7"],
              "actor_role": "client_approver", "approval_role": "risk",
              "actor_email": "ops@corp.com"}, headers=tok)
    assert r.status == 200
    cr = r.json["change_request"]
    pr = cr["post_review"]
    assert pr["summary"] == "已回滚并复盘"
    assert pr["evidence_refs"] == ["incident-42", "postmortem-7"]
    assert pr["reviewed_by"] == "ops@corp.com" and pr["reviewed_at"]
    assert cr["status"] == "approved" and cr["post_review_due_at"] == due
    audit = [a for a in auth.read_audit(data_dir)
             if a.get("action") == "emergency_post_review_recorded"]
    assert len(audit) == 1 and audit[0]["actor_role"] == "fde"
    assert "已回滚并复盘" not in json.dumps(audit[0], ensure_ascii=False)

    # 重复登记 ⇒ 409 invalid_state（不覆盖）
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "再记一次", "evidence_refs": ["incident-99"]}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"
    assert crm.load_change_request(data_dir, EID, cr_id).post_review["summary"] == "已回滚并复盘"

    # 非 emergency 已批准 CR ⇒ invalid_state
    cr_std = _submit(srv, data_dir, "标准")
    _write_catalog(data_dir)
    assert call(srv, "POST", _cr_path(cr_std, "assess"),
                {"risk_tier": "standard", "impact_analysis": "标准",
                 "catalog_ref": "std-export", "catalog_version": "2026.1"},
                headers=tok).status == 200
    r = call(srv, "POST", _cr_path(cr_std, "post-review"),
             {"summary": "复盘", "evidence_refs": ["inc-1"]}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"

    # 无 / 错 token ⇒ 401
    r = call(srv, "POST", _cr_path(cr_std, "post-review"),
             {"summary": "复盘", "evidence_refs": ["inc-1"]})
    assert r.status == 401 and r.code == "unauthorized"


def test_post_review_single_string_and_empty_refs(srv, data_dir) -> None:
    """evidence_refs 传 [] 由内核拒绝（400 invalid），不自动登记；单字符串当一条引用。"""
    tok = _tok(srv)
    cr_id = _submit(srv, data_dir, "紧急")
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "热修"}, headers=tok).status == 200
    assert call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
                {"decision": "approved"}, headers=tok).status == 200
    assert _decide(srv, app_sess, cr_id, {"decision": "approved"}).status == 200
    # 空数组（UI 允许留空时传 []）⇒ 内核 400 invalid
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "复盘", "evidence_refs": []}, headers=tok)
    assert r.status == 400 and r.code == "invalid"
    assert crm.load_change_request(data_dir, EID, cr_id).post_review == {}
    # 单字符串按一条引用
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "复盘", "evidence_refs": "single-ref"}, headers=tok)
    assert r.status == 200
    assert r.json["change_request"]["post_review"]["evidence_refs"] == ["single-ref"]


# ---------------------------------------------------------------- 5. 错误安全 / 写流水 / 静态守护

def test_write_log_never_records_token_or_body_text(srv, data_dir) -> None:
    tok = _tok(srv)
    token = srv[2].get_token()
    cr_id = _submit(srv, data_dir, "日志检查")
    impact = "IMPACT-SECRET-TEXT-115"
    comment = "COMMENT-SECRET-TEXT-115"
    summary = "SUMMARY-SECRET-TEXT-115"
    ref = "EVIDENCE-REF-SECRET-115"
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": impact}, headers=tok).status == 200
    assert call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
                {"decision": "approved", "comment": comment}, headers=tok).status == 200
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    assert _decide(srv, app_sess, cr_id, {"decision": "approved"}).status == 200
    assert call(srv, "POST", _cr_path(cr_id, "post-review"),
                {"summary": summary, "evidence_refs": [ref]}, headers=tok).status == 200

    # 列表 GET 后也不应把 token / body 文本写进 console 流水
    assert call(srv, "GET", _list_path(), headers=tok).status == 200

    log = _write_log_actions(data_dir)
    actions = [row.get("action") for row in log]
    assert "fde.cr.assess" in actions and "fde.cr.emergency_lead" in actions
    assert "fde.cr.post_review" in actions
    dumped = json.dumps(log, ensure_ascii=False)
    for secret in (token, impact, comment, summary, ref, REV_EMAIL):
        assert secret not in dumped, secret
    # 成对闭环：每个 action 都有 started，且 started 数量 == ok + error 数量
    for action in ("fde.cr.assess", "fde.cr.emergency_lead", "fde.cr.post_review"):
        rows = [x for x in log if x.get("action") == action]
        started = [x for x in rows if x.get("result") == "started"]
        terminal = [x for x in rows if x.get("result") in ("ok", "error")]
        assert len(rows) == len(started) + len(terminal)
        assert len(started) == len(terminal), action


def test_error_responses_are_safe_no_traceback(srv, data_dir) -> None:
    tok = _tok(srv)
    bodies = []
    for method, path, body in (
        ("POST", _cr_path("cr_missing", "assess"), {"risk_tier": "high", "impact_analysis": "x"}),
        ("POST", _cr_path("cr_missing", "emergency-lead"), {"decision": "approved"}),
        ("POST", _cr_path("cr_missing", "post-review"), {"summary": "s", "evidence_refs": ["r"]}),
        ("POST", _cr_path("..", "assess"), {"risk_tier": "high", "impact_analysis": "x"}),
        ("GET", _list_path(".."), None),
    ):
        r = call(srv, method, path, body, headers=tok)
        assert r.status in (400, 404, 409), (method, path, r.status)
        text = r.body.decode("utf-8", errors="replace")
        assert "Traceback" not in text, (method, path)
        assert 'File "' not in text, (method, path)
        assert str(data_dir) not in text, (method, path)
        assert srv[2].get_token() not in text, (method, path)
        bodies.append(text)
    assert all(len(b) < 2000 for b in bodies)


def test_server_source_list_handler_is_read_only() -> None:
    src = (REPO_ROOT / "v2" / "console" / "server.py").read_text(encoding="utf-8")
    start = src.index("def _serve_fde_change_requests_list(")
    end = src.index("def _serve_fde_invite_issue(", start)
    block = src[start:end]
    assert "portal_admin_mod.list_change_requests(" in block
    assert 'self._send_json(200, {"engagement_id": engagement_id, "change_requests": rows})' in block
    for banned in ("write_text", "open(", "get_write_log", ".append("):
        assert banned not in block, banned
    # 既有 CR action 路由仍固定 actor_role，不读 body 的 actor_role
    act_start = src.index("def _serve_fde_cr_action(")
    act_end = src.index("def _serve_fde_portal_preview(", act_start)
    act = src[act_start:act_end]
    assert 'actor_role="fde"' in act and 'actor_role="fde_lead"' in act
    assert 'body.get("actor_role"' not in act


def test_post_review_overdue_state_visible_in_list(srv, data_dir) -> None:
    """列表包含 post_review_due_at / post_review，UI 据此展示逾期/已复盘（只读派生，不改内核）。"""
    tok = _tok(srv)
    cr_id = _submit(srv, data_dir, "紧急逾期")
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "热修"}, headers=tok).status == 200
    assert call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
                {"decision": "approved"}, headers=tok).status == 200
    assert _decide(srv, app_sess, cr_id, {"decision": "approved"}).status == 200
    r = call(srv, "GET", _list_path(), headers=tok)
    row = [x for x in r.json["change_requests"] if x["cr_id"] == cr_id][0]
    assert row["post_review_due_at"]
    assert row["post_review"] == {}
    # 紧急复盘登记后 post_review 在列表中可见
    assert call(srv, "POST", _cr_path(cr_id, "post-review"),
                {"summary": "复盘结论", "evidence_refs": ["inc-1"]}, headers=tok).status == 200
    r = call(srv, "GET", _list_path(), headers=tok)
    row = [x for x in r.json["change_requests"] if x["cr_id"] == cr_id][0]
    assert row["post_review"]["summary"] == "复盘结论"
    assert row["post_review"]["evidence_refs"] == ["inc-1"]
    # 与内核派生状态一致（只读）
    state = crm.emergency_post_review_state(data_dir, EID,
                                           now=datetime.now(timezone.utc) + timedelta(days=1))
    assert cr_id in state["completed"]
