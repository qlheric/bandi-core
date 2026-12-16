"""TASK-077：CR 的内部 FDE 评估与紧急 FDE Lead 首签入口（真 HTTP 整链）。

新增两个**内部 token 保护**的写路由（v2/console/server.py）：
    POST /api/fde/engagements/{eid}/change-requests/{cr_id}/assess          （actor_role 固定 fde）
    POST /api/fde/engagements/{eid}/change-requests/{cr_id}/emergency-lead  （actor_role 固定 fde_lead）

覆盖：
a. 普通 CR 整链：客户提交 → 内部 assess(normal) → 客户 Approver decide → approved；
b. 紧急 CR 整链：客户提交 → 内部 assess(emergency) → 客户先 decide 409 wrong_step
   → 内部 Lead approved（仍 pending）→ 客户 decide approved；以及 Lead rejected → 终态 + 客户 409 already_decided；
c. 映射/校验：risk_tier_invalid / invalid / not_found / invalid_state / wrong_step / 401（无 token、仅 Portal 会话）；
d. 边界：URL 编码穿越 → 404/400 且不写盘；新路由不在 /api/portal/* 与 portal-only 面。

全程只走 HTTP 推进 CR（不直接调用 assess/decide 内核补步骤）；内核只用于种子与读断言。
内部 token 只放请求头，**不进任何断言消息**（断言只比较状态码/错误码/布尔）。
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
from v2.portal import auth, change_requests, http_api  # noqa: E402

APPROVER = "client_approver"
REVIEWER = "client_reviewer"
REV_EMAIL = "rev@c.com"
APP_EMAIL = "app@c.com"


# ---------------------------------------------------------------- 夹具

def _seed_engagement(data_dir: Path, eid: str) -> None:
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer=f"客户-{eid}", title="试点", stage="prove",
    ))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),),
        status="locked",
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
            token_path=tmp_path / "console" / "token",   # 在 data_dir 之外
            job_runner=object(),                        # 不起真派活执行器
        )
    return _make


@contextlib.contextmanager
def _running(app: console.ConsoleApp, **kwargs: Any):
    """真起服务器（回环 + 随机端口）；yield (host, port, app, httpd)。"""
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
    with _running(make_app()) as s:
        yield s


@pytest.fixture()
def portal_only(make_app):
    with _running(make_app(), portal_only=True) as s:
        yield s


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


def call(s, method: str, path: str, body: Any = None, *, cookie: str = "",
         csrf: str = "", headers: dict[str, str] | None = None) -> Resp:
    conn = http.client.HTTPConnection(s[0], s[1], timeout=10)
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


def _tok(s) -> dict[str, str]:
    """内部 token 请求头（只进请求头，不进断言消息）。"""
    return {"X-Console-Token": s[2].get_token()}


def _login(s, data_dir: Path, *, email: str, role: str) -> tuple[str, str]:
    """签邀请 → redeem → (session cookie 串, csrf)。"""
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=email, name=email.split("@")[0],
                               role=role, created_by="fde@corp.com")
    r = call(s, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    pairs = {}
    for line in r.all("Set-Cookie"):
        name, _, rest = line.partition("=")
        pairs[name] = rest.split(";", 1)[0]
    return f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}", pairs[http_api.CSRF_COOKIE]


def _submit(s, data_dir: Path, title: str = "加导出") -> tuple[str, tuple[str, str]]:
    """客户 Reviewer 走 HTTP 提交 CR → (cr_id, reviewer 会话)。"""
    rev = _login(s, data_dir, email=REV_EMAIL, role=REVIEWER)
    r = call(s, "POST", "/api/portal/change-requests",
             {"title": title, "description": "需要 CSV 导出", "affected_ac_ids": ["AC-1"]},
             cookie=rev[0], csrf=rev[1])
    assert r.status == 201
    cr = r.json["change_request"]
    assert cr["status"] == "requested"
    return cr["cr_id"], rev


def _cr_path(cr_id: str, verb: str, eid: str = "e1") -> str:
    return f"/api/fde/engagements/{eid}/change-requests/{cr_id}/{verb}"


def _decide(s, sess: tuple[str, str], cr_id: str, body: dict) -> Resp:
    return call(s, "POST", f"/api/portal/change-requests/{cr_id}/decide", body,
                cookie=sess[0], csrf=sess[1])


def _status(data_dir: Path, cr_id: str) -> str:
    return change_requests.load_change_request(data_dir, "e1", cr_id).status


def _tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _write_log_actions(data_dir: Path) -> list[dict]:
    path = data_dir / "console" / "audit.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


# ---------------------------------------------------------------- a. 普通 CR 整链

def test_normal_cr_full_chain_over_http(srv, data_dir) -> None:
    cr_id, _rev = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)

    # 内部 FDE 评估（带内部 token；body 里伪造 actor_role 必须被忽略）
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "normal", "impact_analysis": "影响 AC-1，+1 人日",
              "actor_email": "  FDE@Corp.com ", "actor_role": "client_approver"},
             headers=_tok(srv))
    assert r.status == 200
    cr = r.json["change_request"]
    assert cr["status"] == "pending_approval" and cr["risk_tier"] == "normal"
    assert cr["assessed_by"] == "fde@corp.com"

    # 客户 Approver 决定
    r = _decide(srv, app_sess, cr_id, {"decision": "approved", "comment": "ok"})
    assert r.status == 200 and r.json["change_request"]["status"] == "approved"
    assert _status(data_dir, cr_id) == "approved"

    # 审计一致：提交(reviewer) → 评估(fde) → 决定(approver)
    rows = [a for a in auth.read_audit(data_dir) if a.get("object_id") == cr_id]
    assert [(a["action"], a["actor_role"]) for a in rows] == [
        ("change_request_submitted", REVIEWER),
        ("change_request_assessed", "fde"),
        ("change_request_decision", APPROVER),
    ]
    assert rows[1]["actor_email"] == "fde@corp.com" and rows[1]["result"] == "pending_approval"

    # 内部写流水：fde.cr.assess 开始 + 终态成对，且文件里不含内部 token
    log = _write_log_actions(data_dir)
    assess_rows = [x for x in log if x.get("action") == "fde.cr.assess"]
    assert len(assess_rows) == 2
    assert (data_dir / "console" / "audit.jsonl").read_text(encoding="utf-8").find(
        srv[2].get_token()) == -1


def test_assess_default_actor_email(srv, data_dir) -> None:
    cr_id, _ = _submit(srv, data_dir)
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "high", "impact_analysis": "+2 人日"}, headers=_tok(srv))
    assert r.status == 200 and r.json["change_request"]["assessed_by"] == "fde@local"


def _write_catalog(data_dir: Path, payload: dict) -> Path:
    path = data_dir / "fde" / "portal" / "standard-catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


CATALOG = {
    "version": "2026.1",
    "entries": [{"id": "std-export", "title": "标准导出变更", "enabled": True}],
}


def test_assess_standard_preauthorized(srv, data_dir) -> None:
    """TASK-088：standard 需带 catalog_ref/version 且命中目录 → 200 approved 并落盘目录字段；
    无目录 / 缺字段 → 409 standard_not_preauthorized（不落盘）；终态后 Lead 首签仍 409 already_decided。"""
    cr_id, _ = _submit(srv, data_dir)
    # 无目录文件（即使带全字段）→ 409 standard_not_preauthorized，不落盘
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "standard", "impact_analysis": "标准变更",
              "catalog_ref": "std-export", "catalog_version": "2026.1"}, headers=_tok(srv))
    assert r.status == 409 and r.code == "standard_not_preauthorized"
    assert _status(data_dir, cr_id) == "requested"
    assert change_requests.load_change_request(data_dir, "e1", cr_id).approvals == ()

    # 有目录但缺 catalog 字段（或字段为空）→ 409 standard_not_preauthorized
    _write_catalog(data_dir, CATALOG)
    for body in (
        {"risk_tier": "standard", "impact_analysis": "标准变更"},
        {"risk_tier": "standard", "impact_analysis": "x", "catalog_ref": "std-export"},
        {"risk_tier": "standard", "impact_analysis": "x", "catalog_version": "2026.1"},
        {"risk_tier": "standard", "impact_analysis": "x",
         "catalog_ref": "std-export", "catalog_version": "1999.1"},
        {"risk_tier": "standard", "impact_analysis": "x",
         "catalog_ref": "std-nope", "catalog_version": "2026.1"},
    ):
        r = call(srv, "POST", _cr_path(cr_id, "assess"), body, headers=_tok(srv))
        assert r.status == 409 and r.code == "standard_not_preauthorized", body
        assert _status(data_dir, cr_id) == "requested"

    # 非字符串 catalog 字段 → 400 invalid
    for bad in (123, ["std-export"], {"a": 1}, True):
        body = {"risk_tier": "standard", "impact_analysis": "x",
                "catalog_ref": bad, "catalog_version": "2026.1"}
        r = call(srv, "POST", _cr_path(cr_id, "assess"), body, headers=_tok(srv))
        assert r.status == 400 and r.code == "invalid"

    # 合法目录 + 命中 ref/version → 200 approved，字段落盘
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "standard", "impact_analysis": "标准变更",
              "catalog_ref": "std-export", "catalog_version": "2026.1"}, headers=_tok(srv))
    assert r.status == 200
    cr = r.json["change_request"]
    assert cr["status"] == "approved" and cr["risk_tier"] == "standard"
    assert cr["catalog_ref"] == "std-export" and cr["catalog_version"] == "2026.1"
    assert cr["approvals"][0]["step"] == "preauthorized"
    # 终态后 Lead 首签 ⇒ 409 already_decided
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {}, headers=_tok(srv))
    assert r.status == 409 and r.code == "already_decided"


# ---------------------------------------------------------------- b. 紧急 CR 整链

def test_emergency_cr_full_chain_lead_approves(srv, data_dir) -> None:
    cr_id, _ = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)

    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "emergency", "impact_analysis": "线上故障热修"}, headers=_tok(srv))
    assert r.status == 200 and r.json["change_request"]["status"] == "pending_approval"

    # 客户 Approver 抢先 ⇒ 409 wrong_step（必须先 fde_lead）
    r = _decide(srv, app_sess, cr_id, {"decision": "approved"})
    assert r.status == 409 and r.code == "wrong_step"
    assert _status(data_dir, cr_id) == "pending_approval"

    # 内部 Lead 首签（body 伪造 actor_role / approval_role 被忽略）
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
             {"decision": "approved", "comment": "同意热修", "actor_role": "client_approver",
              "approval_role": "risk"},
             headers=_tok(srv))
    assert r.status == 200
    cr = r.json["change_request"]
    assert cr["status"] == "pending_approval"
    assert len(cr["approvals"]) == 1
    first = cr["approvals"][0]
    assert first["step"] == "fde_lead" and first["role"] == "fde_lead"
    assert first["email"] == "fde-lead@local" and first["approval_role"] == ""

    # Lead 重复首签 ⇒ 409 wrong_step（下一步是 client）
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {}, headers=_tok(srv))
    assert r.status == 409 and r.code == "wrong_step"

    # 客户 Approver 再决定 ⇒ approved
    r = _decide(srv, app_sess, cr_id, {"decision": "approved"})
    assert r.status == 200 and r.json["change_request"]["status"] == "approved"
    final = change_requests.load_change_request(data_dir, "e1", cr_id)
    assert [a["step"] for a in final.approvals] == ["fde_lead", "client"]

    log = _write_log_actions(data_dir)
    assert sum(1 for x in log if x.get("action") == "fde.cr.emergency_lead") == 4   # 成功 1 对 + 失败 1 对


def test_emergency_cr_lead_rejects_terminal(srv, data_dir) -> None:
    cr_id, _ = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "emergency", "impact_analysis": "热修"}, headers=_tok(srv))
    assert r.status == 200

    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
             {"decision": "rejected", "comment": "风险过高，走正常流程",
              "actor_email": "lead@corp.com"}, headers=_tok(srv))
    assert r.status == 200
    cr = r.json["change_request"]
    assert cr["status"] == "rejected"
    assert cr["approvals"][0]["comment"] == "风险过高，走正常流程"
    assert cr["approvals"][0]["email"] == "lead@corp.com"

    r = _decide(srv, app_sess, cr_id, {"decision": "approved"})
    assert r.status == 409 and r.code == "already_decided"
    assert _status(data_dir, cr_id) == "rejected"


# ---------------------------------------------------------------- c. 映射 / 校验

def test_assess_validation_mapping(srv, data_dir) -> None:
    cr_id, _ = _submit(srv, data_dir)
    tok = _tok(srv)

    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "urgent", "impact_analysis": "x"}, headers=tok)
    assert r.status == 400 and r.code == "risk_tier_invalid"
    r = call(srv, "POST", _cr_path(cr_id, "assess"), {"risk_tier": "normal"}, headers=tok)
    assert r.status == 400 and r.code == "invalid"
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "normal", "impact_analysis": "   "}, headers=tok)
    assert r.status == 400 and r.code == "invalid"
    # 非字符串字段 ⇒ 400 invalid（不静默回落缺省）
    for bad in ({"risk_tier": "normal", "impact_analysis": "x", "actor_email": 123},
                {"risk_tier": "normal", "impact_analysis": "x", "actor_email": {"a": 1}},
                {"risk_tier": ["normal"], "impact_analysis": "x"},
                {"risk_tier": "normal", "impact_analysis": 5}):
        r = call(srv, "POST", _cr_path(cr_id, "assess"), bad, headers=tok)
        assert r.status == 400 and r.code == "invalid"
    assert _status(data_dir, cr_id) == "requested"   # 以上全部未落盘改动

    r = call(srv, "POST", _cr_path("cr_ffffffffffffffffffffffff", "assess"),
             {"risk_tier": "normal", "impact_analysis": "x"}, headers=tok)
    assert r.status == 404 and r.code == "not_found"

    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "normal", "impact_analysis": "x"}, headers=tok)
    assert r.status == 200
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "high", "impact_analysis": "y"}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"
    # 错误响应形状
    assert set(r.json["error"]) == {"code", "message"}


def test_emergency_lead_validation_mapping(srv, data_dir) -> None:
    tok = _tok(srv)
    cr_id, _ = _submit(srv, data_dir)

    # 未评估（requested，无 pending）⇒ 409 invalid_state
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {"decision": "approved"}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"

    # 非法 decision ⇒ 400 decision_invalid；非字符串 comment ⇒ 400 invalid
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {"decision": "maybe"}, headers=tok)
    assert r.status == 400 and r.code == "decision_invalid"
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {"comment": 1}, headers=tok)
    assert r.status == 400 and r.code == "invalid"

    # 不存在 CR ⇒ 404
    r = call(srv, "POST", _cr_path("cr_ffffffffffffffffffffffff", "emergency-lead"), {}, headers=tok)
    assert r.status == 404 and r.code == "not_found"

    # normal 档的 pending CR：内核规则「normal 只能 client_approver 决定」⇒ 403 forbidden（内核口径，不改）
    r = call(srv, "POST", _cr_path(cr_id, "assess"),
             {"risk_tier": "normal", "impact_analysis": "x"}, headers=tok)
    assert r.status == 200
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {"decision": "approved"}, headers=tok)
    assert r.status == 403 and r.code == "forbidden"
    assert _status(data_dir, cr_id) == "pending_approval"
    assert change_requests.load_change_request(data_dir, "e1", cr_id).approvals == ()


def test_lead_same_email_as_client_step_blocked(srv, data_dir) -> None:
    """Lead 用了与后续客户 Approver 相同的邮箱 ⇒ 客户 decide 409 same_email（不同邮箱规则不放宽）。"""
    cr_id, _ = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    tok = _tok(srv)
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "x"}, headers=tok).status == 200
    assert call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
                {"actor_email": APP_EMAIL}, headers=tok).status == 200
    r = _decide(srv, app_sess, cr_id, {"decision": "approved"})
    assert r.status == 409 and r.code == "same_email"


def test_lead_cannot_be_submitter(srv, data_dir) -> None:
    """Lead 用提交人邮箱 ⇒ 403 self_approval_forbidden（自批禁止不放宽）。"""
    cr_id, _ = _submit(srv, data_dir)
    tok = _tok(srv)
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "x"}, headers=tok).status == 200
    r = call(srv, "POST", _cr_path(cr_id, "emergency-lead"), {"actor_email": REV_EMAIL}, headers=tok)
    assert r.status == 403 and r.code == "self_approval_forbidden"


@pytest.mark.parametrize("verb", ["assess", "emergency-lead", "post-review"])
def test_requires_internal_token(srv, data_dir, verb) -> None:
    cr_id, rev = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    body = {"risk_tier": "emergency", "impact_analysis": "x", "decision": "approved"}

    # 无 token / 错 token ⇒ 401
    r = call(srv, "POST", _cr_path(cr_id, verb), body)
    assert r.status == 401 and r.code == "unauthorized"
    r = call(srv, "POST", _cr_path(cr_id, verb), body, headers={"X-Console-Token": "wrong-token"})
    assert r.status == 401 and r.code == "unauthorized"
    # 合法 Portal 会话 Cookie + CSRF（reviewer / approver 都试）但无内部 token ⇒ 401
    for sess in (rev, app_sess):
        r = call(srv, "POST", _cr_path(cr_id, verb), body, cookie=sess[0], csrf=sess[1])
        assert r.status == 401 and r.code == "unauthorized"
    assert _status(data_dir, cr_id) == "requested"
    log = _write_log_actions(data_dir)
    assert not any(str(x.get("action", "")).startswith("fde.cr.") for x in log)
    assert sum(1 for x in log if x.get("action") == "write.denied") == 4


@pytest.mark.parametrize("verb", ["assess", "emergency-lead", "post-review"])
def test_not_exposed_under_portal_namespace(srv, data_dir, verb) -> None:
    """客户命名空间没有 FDE 评估 / Lead 路由（即使是 approver 会话）。"""
    cr_id, _ = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    r = call(srv, "POST", f"/api/portal/change-requests/{cr_id}/{verb}",
             {"risk_tier": "normal", "impact_analysis": "x"}, cookie=app_sess[0], csrf=app_sess[1],
             headers=_tok(srv))
    assert r.status == 404 and r.code == "not_found"
    assert _status(data_dir, cr_id) == "requested"


@pytest.mark.parametrize("verb", ["assess", "emergency-lead", "post-review"])
def test_portal_only_404_even_with_token(portal_only, data_dir, verb) -> None:
    cr_id, _ = _submit(portal_only, data_dir)
    before = _tree(data_dir)
    r = call(portal_only, "POST", _cr_path(cr_id, verb),
             {"risk_tier": "normal", "impact_analysis": "x"}, headers=_tok(portal_only))
    assert r.status == 404 and r.code == "not_found"
    assert _tree(data_dir) == before
    assert _status(data_dir, cr_id) == "requested"


@pytest.mark.parametrize("verb", ["PUT", "PATCH", "DELETE"])
def test_non_post_methods_do_nothing(srv, data_dir, verb) -> None:
    cr_id, _ = _submit(srv, data_dir)
    r = call(srv, verb, _cr_path(cr_id, "assess"),
             {"risk_tier": "normal", "impact_analysis": "x"}, headers=_tok(srv))
    assert r.status in (404, 405, 501)
    assert _status(data_dir, cr_id) == "requested"


# ---------------------------------------------------------------- c2. TASK-088：post-review / publish 逾期 / 映射

def _overdue_emergency(data_dir: Path, *, approve_at) -> str:
    """种子：用内核把一张 CR 推进成已批准且复盘期限早已过期的 emergency CR。"""
    cr = change_requests.submit_change_request(
        data_dir, engagement_id="e1", actor_email=REV_EMAIL, actor_role=REVIEWER,
        title="紧急热修", description="线上故障热修", now=approve_at - timedelta(hours=1))
    change_requests.assess_change_request(
        data_dir, engagement_id="e1", cr_id=cr.cr_id, actor_email="fde@local", actor_role="fde",
        risk_tier="emergency", impact_analysis="热修", now=approve_at - timedelta(minutes=30))
    change_requests.decide_change_request(
        data_dir, engagement_id="e1", cr_id=cr.cr_id, actor_email="fde-lead@local",
        actor_role="fde_lead", decision="approved", now=approve_at - timedelta(minutes=20))
    done = change_requests.decide_change_request(
        data_dir, engagement_id="e1", cr_id=cr.cr_id, actor_email=APP_EMAIL,
        actor_role=APPROVER, decision="approved", now=approve_at)
    assert done.status == "approved" and done.post_review_due_at
    return cr.cr_id


def test_status_mapping_includes_standard_not_preauthorized() -> None:
    mapping = console.ConsoleHandler._FDE_CR_HTTP_STATUS
    assert mapping["standard_not_preauthorized"] == 409
    assert mapping["invalid_state"] == 409 and mapping["invalid"] == 400
    assert mapping["forbidden"] == 403 and mapping["not_found"] == 404


def test_post_review_requires_internal_token(srv, data_dir) -> None:
    cr_id, rev = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    body = {"summary": "复盘", "evidence_refs": ["incident-42"]}
    r = call(srv, "POST", _cr_path(cr_id, "post-review"), body)
    assert r.status == 401 and r.code == "unauthorized"
    r = call(srv, "POST", _cr_path(cr_id, "post-review"), body,
             headers={"X-Console-Token": "wrong-token"})
    assert r.status == 401 and r.code == "unauthorized"
    # 合法 Portal 会话 Cookie + CSRF 但无内部 token ⇒ 401
    for sess in (rev, app_sess):
        r = call(srv, "POST", _cr_path(cr_id, "post-review"), body,
                 cookie=sess[0], csrf=sess[1])
        assert r.status == 401 and r.code == "unauthorized"
    log = _write_log_actions(data_dir)
    assert not any(x.get("action") == "fde.cr.post_review" for x in log)


def test_post_review_flow_and_validation(srv, data_dir) -> None:
    """紧急 CR 走 HTTP 批准 → 复盘逾期 → post-review 登记成功 → 重复 409；
    字段/角色/类型校验与审计/流水口径。"""
    cr_id, _ = _submit(srv, data_dir)
    app_sess = _login(srv, data_dir, email=APP_EMAIL, role=APPROVER)
    tok = _tok(srv)
    assert call(srv, "POST", _cr_path(cr_id, "assess"),
                {"risk_tier": "emergency", "impact_analysis": "热修"}, headers=tok).status == 200
    assert call(srv, "POST", _cr_path(cr_id, "emergency-lead"),
                {"decision": "approved"}, headers=tok).status == 200
    r = _decide(srv, app_sess, cr_id, {"decision": "approved"})
    assert r.status == 200 and r.json["change_request"]["status"] == "approved"
    assert r.json["change_request"]["post_review_due_at"]

    # 非列表 refs / 非字符串元素 / 非字符串 summary ⇒ 400 invalid（不落盘）
    for bad in (
        {"summary": "复盘", "evidence_refs": {"a": 1}},
        {"summary": "复盘", "evidence_refs": 123},
        {"summary": "复盘", "evidence_refs": ["ok", 5]},
        {"summary": "复盘", "evidence_refs": None, "actor_email": 7},
        {"summary": 12, "evidence_refs": ["incident-42"]},
    ):
        r = call(srv, "POST", _cr_path(cr_id, "post-review"), bad, headers=tok)
        assert r.status == 400 and r.code == "invalid", bad
    # 空 summary / 空 refs ⇒ 内核 invalid 400
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "   ", "evidence_refs": ["incident-42"]}, headers=tok)
    assert r.status == 400 and r.code == "invalid"
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "复盘", "evidence_refs": []}, headers=tok)
    assert r.status == 400 and r.code == "invalid"
    assert change_requests.load_change_request(data_dir, "e1", cr_id).post_review == {}

    # 成功：字符串 list；body 伪造 actor_role 被忽略（固定 fde）
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "已回滚并复盘", "evidence_refs": ["incident-42", "postmortem-7"],
              "actor_email": "ops@corp.com", "actor_role": "client_approver"}, headers=tok)
    assert r.status == 200
    cr = r.json["change_request"]
    pr = cr["post_review"]
    assert pr["summary"] == "已回滚并复盘"
    assert pr["evidence_refs"] == ["incident-42", "postmortem-7"]
    assert pr["reviewed_by"] == "ops@corp.com" and pr["reviewed_at"]
    assert cr["status"] == "approved" and cr["risk_tier"] == "emergency"
    assert cr["post_review_due_at"]

    # 审计：actor_role 固定 fde；detail 不含 summary/evidence 正文
    rows = [a for a in auth.read_audit(data_dir) if a.get("action") == "emergency_post_review_recorded"]
    assert len(rows) == 1
    rec = rows[0]
    assert rec["actor_role"] == "fde" and rec["actor_email"] == "ops@corp.com"
    assert rec["detail"]["evidence_ref_count"] == 2
    assert "已回滚并复盘" not in json.dumps(rec, ensure_ascii=False)

    # 重复登记 ⇒ 409 invalid_state
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "再记一次", "evidence_refs": ["incident-42"]}, headers=tok)
    assert r.status == 409 and r.code == "invalid_state"

    # 写流水 fde.cr.post_review 成对 started/ok/error，且不记 summary/evidence 正文/邮箱/token
    log = _write_log_actions(data_dir)
    pr_rows = [x for x in log if x.get("action") == "fde.cr.post_review"]
    # 9 次请求（5 个非法类型 + 空 summary + 空 refs + 1 成功 + 1 重复）⇒ 9 started / 1 ok / 8 error 成对闭环
    started_rows = [x for x in pr_rows if x.get("result") == "started"]
    ok_rows = [x for x in pr_rows if x.get("result") == "ok"]
    err_rows = [x for x in pr_rows if x.get("result") == "error"]
    assert len(started_rows) == 9 and len(ok_rows) == 1 and len(err_rows) == 8
    assert len(pr_rows) == len(started_rows) + len(ok_rows) + len(err_rows)
    # 流水不记 summary / evidence 正文 / 邮箱 / token
    dumped = json.dumps(log, ensure_ascii=False)
    for secret in ("已回滚并复盘", "再记一次", "incident-42", "postmortem-7", "ops@corp.com",
                   srv[2].get_token()):
        assert secret not in dumped


def test_post_review_single_string_ref_allowed(srv, data_dir) -> None:
    approved_id = _overdue_emergency(data_dir, approve_at=datetime.now(timezone.utc) - timedelta(days=3))
    r = call(srv, "POST", _cr_path(approved_id, "post-review"),
             {"summary": "复盘", "evidence_refs": "single-ref"}, headers=_tok(srv))
    assert r.status == 200
    assert r.json["change_request"]["post_review"]["evidence_refs"] == ["single-ref"]
    # 默认 actor_email
    assert r.json["change_request"]["post_review"]["reviewed_by"] == "fde@local"


def test_post_review_portal_only_404(srv, portal_only, data_dir) -> None:
    cr_id, _ = _submit(portal_only, data_dir)
    before = _tree(data_dir)
    r = call(portal_only, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "复盘", "evidence_refs": ["incident-42"]}, headers=_tok(portal_only))
    assert r.status == 404 and r.code == "not_found"
    assert _tree(data_dir) == before
    assert change_requests.load_change_request(data_dir, "e1", cr_id).post_review == {}


def test_publish_overdue_emergency_returns_409_without_writing(srv, data_dir) -> None:
    """紧急变更复盘逾期 ⇒ POST portal/publish 409 emergency_post_review_overdue，不写指针/快照。"""
    cr_id = _overdue_emergency(data_dir, approve_at=datetime.now(timezone.utc) - timedelta(days=3))
    # 排除内部写流水（console/ 由路由自身写），只看业务数据是否新增/变更
    before = {x for x in _tree(data_dir) if not x.startswith("console/")}
    r = call(srv, "POST", "/api/fde/engagements/e1/portal/publish",
             {"published_by": "fde@corp.com"}, headers=_tok(srv))
    assert r.status == 409 and r.code == "emergency_post_review_overdue"
    assert set(r.json["error"]) == {"code", "message"}
    after = {x for x in _tree(data_dir) if not x.startswith("console/")}
    assert after == before
    assert not (data_dir / "fde" / "engagements" / "e1" / "portal" / "current-release.json").exists()

    # 补登记复盘后 ⇒ publish 200 成功（真 HTTP 登记）
    r = call(srv, "POST", _cr_path(cr_id, "post-review"),
             {"summary": "复盘完成", "evidence_refs": ["incident-42"]}, headers=_tok(srv))
    assert r.status == 200
    r = call(srv, "POST", "/api/fde/engagements/e1/portal/publish",
             {"published_by": "fde@corp.com"}, headers=_tok(srv))
    assert r.status == 200 and r.json["ok"] is True


# ---------------------------------------------------------------- d. 边界：URL 编码穿越

@pytest.mark.parametrize("verb", ["assess", "emergency-lead", "post-review"])
@pytest.mark.parametrize("eid,cr_seg", [
    ("e1", "%2e%2e%2f%2e%2e%2fevil"),
    ("e1", "%2e%2e%5c%2e%2e%5cevil"),
    ("e1", "%2e%2e"),
    ("%2e%2e%2fe1", "CRID"),
    ("%2e%2e", "CRID"),
    ("e1%2f..%2f..", "CRID"),
])
def test_traversal_rejected_no_write(srv, data_dir, tmp_path, verb, eid, cr_seg) -> None:
    cr_id, _ = _submit(srv, data_dir)
    seg = cr_seg.replace("CRID", cr_id)
    tok = _tok(srv)   # 先取 token（首次取会在 data_dir 外落 token 文件），再拍快照
    outside_before = {p.as_posix() for p in tmp_path.rglob("*") if p.is_file()
                      and data_dir not in p.parents}
    before = {x for x in _tree(data_dir) if not x.startswith("console/")}

    r = call(srv, "POST", f"/api/fde/engagements/{eid}/change-requests/{seg}/{verb}",
             {"risk_tier": "normal", "impact_analysis": "x", "decision": "approved"},
             headers=tok)
    assert r.status in (400, 404)
    assert r.code in ("invalid", "not_found")

    after = {x for x in _tree(data_dir) if not x.startswith("console/")}
    assert after == before                        # 业务数据无新文件
    outside_after = {p.as_posix() for p in tmp_path.rglob("*") if p.is_file()
                     and data_dir not in p.parents}
    assert outside_after == outside_before        # 仓外（data_dir 外）无新文件
    assert _status(data_dir, cr_id) == "requested"
