"""TASK-114：FDE 重型管理台第一片 —— 内部 Console HTTP 路由测试。

覆盖（真实 ConsoleApp + temp data_dir + make_server，不走内核 mock）：
1. 新 GET（portal/preview、invites）：无/错 token 401；正确 token 200；portal-only 404 优先。
2. preview 只读（整个 data_dir 字节不变，不写指针/快照）；结果含 published/candidate_sha256/
   changed/candidate/publish_blockers；既有 POST portal/publish 仍可用；blocker 时 409 且不发布。
3. 邀请 issue：响应含 invite_url（raw token 只在其中）与 metadata，无 token/token_hash 字段；
   用 invite_url 里的 token 走 Portal redeem 证明有效；list 无 token/token_hash/invite_url；
   raw token / URL 编码 token 不落任何文件（含 console 写流水、portal 审计、错误体）；
   role/approval_role/ttl/portal_base_url 坏值 400 且不落邀请；未带 token 的 POST 401；portal-only 404。
4. 邀请 revoke：状态变 revoked_at；已兑换会话失效（Portal session 401）；重复撤销幂等（revoked_at 不变）；
   未知 / 跨 engagement 的 invite_id → 404。
5. 证据可见性：client/internal 切换成功；不自动发布（指针/客户视图不变，preview 的 candidate 变化）；
   坏值 400、不存在 404、无 token 401/错 token 401、portal-only 404；写流水无敏感。
6. 源码静态守护：server.py 新路由处理函数不把 invite_url/token 写进写流水/日志。

注意：raw invite token 只在测试内存在，绝不打印、不放进断言失败消息（只断言布尔/键集合）。
写流水（console/audit.jsonl）在 401/400 时也会追加 denied/error 记录，属预期；因此“没写业务数据”的
断言只检查业务文件（邀请/证据/指针/快照），不比较整个 data_dir 字节。
"""
from __future__ import annotations

import contextlib
import http.client
import json
import re
import sys
import threading
import urllib.parse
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
from v2.portal import admin, http_api  # noqa: E402
from v2.portal import change_requests as crm  # noqa: E402
from v2.portal import snapshots  # noqa: E402

EID = "e1"
WRONG_TOKEN = "wrong-token-sentinel-114"
#: 响应里绝不允许出现的邀请敏感键
INVITE_FORBIDDEN_KEYS = {"token", "token_hash"}
NOW = datetime(2026, 12, 22, 1, 0, 0, tzinfo=timezone.utc)
PAST = datetime(2020, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
META_KEYS = {"invite_id", "engagement_id", "email", "name", "role", "approval_role",
             "created_at", "expires_at", "used_at", "revoked_at", "created_by"}


# ---------------------------------------------------------------- 夹具 / 工具

def _seed(data_dir: Path, eid: str = EID) -> None:
    """种一个带 locked ARD / 两条证据 / ready packet 的 Engagement。"""
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer=f"客户-{eid}", title="试点", stage="prove"))
    fde_store.save_ard(data_dir, fde_models.ARD(
        engagement_id=eid, version=1, problem="慢", scope="首页", non_goals=("后台",),
        acceptance=(
            fde_models.AcceptanceCriterion("AC-1", "首屏 < 2s", "压测"),
            fde_models.AcceptanceCriterion("AC-2", "无 P0", "回归"),
        ),
        status="locked",
    ))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id="ev-client", engagement_id=eid, ac_ids=("AC-1",), kind="report",
        ref="reports/ev-client.md", sha256="a" * 64, visibility="client"))
    fde_store.save_evidence(data_dir, fde_models.Evidence(
        evidence_id="ev-int", engagement_id=eid, ac_ids=("AC-1", "AC-2"), kind="eval",
        ref="eval/ev-int.json", sha256="b" * 64, visibility="internal"))
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(
        engagement_id=eid, status="ready", evidence_ids=("ev-client", "ev-int")))


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _files_containing(root: Path, needle: str) -> list[str]:
    """返回含 needle 的文件路径（只返回路径，不回显内容）。"""
    raw = needle.encode("utf-8")
    return [str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and raw in p.read_bytes()]


def _pointer(data_dir: Path, eid: str = EID) -> Path:
    return snapshots.release_pointer_path(data_dir, eid)


def _snapshots(data_dir: Path, eid: str = EID) -> list[str]:
    folder = snapshots.snapshots_dir(data_dir, eid)
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


def _console_log(data_dir: Path) -> str:
    path = data_dir / "console" / "audit.jsonl"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _invite_files(data_dir: Path) -> list[Path]:
    folder = data_dir / "fde" / "portal" / "invites"
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed(root)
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
    conn = http.client.HTTPConnection(srv[0], srv[1], timeout=15)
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
    """内部监听 + require_read_auth=True。"""
    with _running(make_app(require_read_auth=True)) as running:
        yield running


@pytest.fixture()
def portal_only_srv(make_app):
    """portal-only + require_read_auth=True：证明 404 优先于 401。"""
    with _running(make_app(require_read_auth=True), portal_only=True) as running:
        yield running


def _auth(srv) -> dict[str, str]:
    return {"X-Console-Token": srv[2].get_token()}


def _issue(srv, **overrides: Any) -> Resp:
    body = {
        "email": "client-a@example.com",
        "name": "客户甲",
        "role": "client_reviewer",
        "approval_role": "",
        "ttl_hours": 24,
    }
    body.update(overrides)
    return call(srv, "POST", f"/api/fde/engagements/{EID}/invites", body, headers=_auth(srv))


def _token_from_invite_url(invite_url: str) -> str:
    parsed = urllib.parse.urlsplit(invite_url)
    assert parsed.path == "/portal/", "invite_url 路径应为 /portal/"
    values = urllib.parse.parse_qs(parsed.query).get("token") or []
    assert len(values) == 1 and values[0], "invite_url 应含唯一 token 查询参数"
    return values[0]


def _redeem_cookie(srv, raw: str) -> str:
    r = call(srv, "POST", "/api/portal/auth/redeem", {"token": raw})
    assert r.status == 200, r.body.decode("utf-8", errors="replace")
    pairs = {}
    for line in r.all("Set-Cookie"):
        name, _, rest = line.partition("=")
        pairs[name] = rest.split(";", 1)[0]
    return f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}"


# ---------------------------------------------------------------- 1. 读认证闸 + portal-only

def test_new_gets_require_internal_token(srv, data_dir) -> None:
    paths = (f"/api/fde/engagements/{EID}/portal/preview",
             f"/api/fde/engagements/{EID}/invites")
    for path in paths:
        r = call(srv, "GET", path)
        assert r.status == 401 and r.code == "unauthorized", path
        assert "ev-int" not in r.body.decode("utf-8", errors="replace"), path
        r = call(srv, "GET", path, headers={"X-Console-Token": WRONG_TOKEN})
        assert r.status == 401 and r.code == "unauthorized", path
        assert WRONG_TOKEN not in r.body.decode("utf-8", errors="replace"), path
        r = call(srv, "GET", path, headers=_auth(srv))
        assert r.status == 200, (path, r.status)


def test_new_routes_404_on_portal_only(portal_only_srv, data_dir) -> None:
    token_headers = _auth(portal_only_srv)
    gets = (f"/api/fde/engagements/{EID}/portal/preview",
            f"/api/fde/engagements/{EID}/invites")
    for path in gets:
        r = call(portal_only_srv, "GET", path)
        assert r.status == 404 and r.code == "not_found", path
        r = call(portal_only_srv, "GET", path, headers=token_headers)
        assert r.status == 404 and r.code == "not_found", path
    posts = (
        (f"/api/fde/engagements/{EID}/invites",
         {"email": "a@b.com", "name": "n", "role": "client_reviewer"}),
        (f"/api/fde/engagements/{EID}/invites/inv_x/revoke", {}),
        (f"/api/fde/engagements/{EID}/evidence/ev-int/visibility", {"visibility": "client"}),
    )
    for path, body in posts:
        r = call(portal_only_srv, "POST", path, body, headers=token_headers)
        assert r.status == 404 and r.code == "not_found", path
    # portal-only 下不得有任何业务写入
    assert _invite_files(data_dir) == []
    assert fde_store.load_evidence(data_dir, EID, "ev-int").visibility == "internal"


def test_new_posts_require_internal_token(srv, data_dir) -> None:
    posts = (
        (f"/api/fde/engagements/{EID}/invites",
         {"email": "a@b.com", "name": "n", "role": "client_reviewer"}),
        (f"/api/fde/engagements/{EID}/invites/inv_x/revoke", {}),
        (f"/api/fde/engagements/{EID}/evidence/ev-int/visibility", {"visibility": "client"}),
    )
    for path, body in posts:
        r = call(srv, "POST", path, body)
        assert r.status == 401 and r.code == "unauthorized", path
        r = call(srv, "POST", path, body, headers={"X-Console-Token": WRONG_TOKEN})
        assert r.status == 401 and r.code == "unauthorized", path
    # 未授权不得产生业务写入（写流水只有 write.denied 预期记录）
    assert _invite_files(data_dir) == []
    assert fde_store.load_evidence(data_dir, EID, "ev-int").visibility == "internal"


def test_new_gets_missing_engagement_404(srv) -> None:
    headers = _auth(srv)
    r = call(srv, "GET", "/api/fde/engagements/nope/portal/preview", headers=headers)
    assert r.status == 404 and r.code == "not_found"
    r = call(srv, "GET", "/api/fde/engagements/nope/invites", headers=headers)
    assert r.status == 404 and r.code == "not_found"


# ---------------------------------------------------------------- 2. Release preview / publish

def test_release_preview_is_read_only_and_has_expected_shape(srv, data_dir) -> None:
    before = _tree_bytes(data_dir)
    r = call(srv, "GET", f"/api/fde/engagements/{EID}/portal/preview", headers=_auth(srv))
    assert r.status == 200
    payload = r.json
    assert set(payload) == {"published", "candidate_sha256", "changed", "candidate",
                            "publish_blockers"}
    assert payload["published"] is None
    assert payload["changed"] is True
    assert payload["publish_blockers"] == []
    assert len(payload["candidate_sha256"]) == 64
    assert [e["evidence_id"] for e in payload["candidate"]["evidence"]] == ["ev-client"]
    # 只读：不写指针/快照，整个数据目录字节不变
    assert not _pointer(data_dir).exists()
    assert _snapshots(data_dir) == []
    assert _tree_bytes(data_dir) == before


def test_existing_publish_route_still_works_and_requires_token(srv, data_dir) -> None:
    path = f"/api/fde/engagements/{EID}/portal/publish"
    r = call(srv, "POST", path, {})
    assert r.status == 401 and r.code == "unauthorized"
    r = call(srv, "POST", path, {"published_by": "fde@local"}, headers=_auth(srv))
    assert r.status == 200, r.body.decode("utf-8", errors="replace")
    assert r.json["ok"] is True
    assert len(r.json["snapshot_sha256"]) == 64
    assert _pointer(data_dir).is_file()
    pv = call(srv, "GET", f"/api/fde/engagements/{EID}/portal/preview", headers=_auth(srv)).json
    assert pv["published"]["snapshot_sha256"] == r.json["snapshot_sha256"]
    assert pv["changed"] is False


def _approved_emergency_overdue(data_dir: Path) -> str:
    """造一个已批准但 24h 复盘逾期未登记的紧急 CR（用过去时间）。"""
    cr = crm.submit_change_request(
        data_dir, engagement_id=EID, actor_email="rev@client.com", actor_role="client_reviewer",
        title="紧急热修", description="线上故障热修", now=PAST - timedelta(hours=1))
    admin.assess_change_request_as_fde(
        data_dir, engagement_id=EID, cr_id=cr.cr_id, risk_tier="emergency",
        impact_analysis="热修", now=PAST - timedelta(minutes=30))
    admin.emergency_lead_decide(
        data_dir, engagement_id=EID, cr_id=cr.cr_id, decision="approved", comment="同意",
        now=PAST - timedelta(minutes=20))
    crm.decide_change_request(
        data_dir, engagement_id=EID, cr_id=cr.cr_id, actor_email="biz@client.com",
        actor_role="client_approver", decision="approved", now=PAST)
    return cr.cr_id


def test_preview_blocks_publish_when_emergency_post_review_overdue(srv, data_dir) -> None:
    cr_id = _approved_emergency_overdue(data_dir)
    pv = call(srv, "GET", f"/api/fde/engagements/{EID}/portal/preview", headers=_auth(srv)).json
    assert pv["publish_blockers"] == [f"emergency_post_review_overdue:{cr_id}"]
    assert not _pointer(data_dir).exists()
    # blocker 情况下既有 publish 路由 409 拒绝且不写快照/指针
    r = call(srv, "POST", f"/api/fde/engagements/{EID}/portal/publish", {}, headers=_auth(srv))
    assert r.status == 409 and r.code == "emergency_post_review_overdue"
    assert not _pointer(data_dir).exists()
    assert _snapshots(data_dir) == []


def test_preview_path_never_changes_current_release(srv, data_dir) -> None:
    for _ in range(3):
        r = call(srv, "GET", f"/api/fde/engagements/{EID}/portal/preview", headers=_auth(srv))
        assert r.status == 200
    assert not _pointer(data_dir).exists()
    assert _snapshots(data_dir) == []


# ---------------------------------------------------------------- 3. Invite issue / list

def test_invite_issue_returns_one_time_url_and_no_token_anywhere_else(srv, data_dir) -> None:
    r = _issue(srv)
    assert r.status == 200, r.body.decode("utf-8", errors="replace")
    payload = r.json
    assert "invite_url" in payload
    url = payload["invite_url"]
    raw = _token_from_invite_url(url)
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "http" and parsed.netloc == "127.0.0.1:18087"
    # 无单独 token / token_hash 字段
    assert not (INVITE_FORBIDDEN_KEYS & set(payload))
    assert META_KEYS <= set(payload)
    assert payload["email"] == "client-a@example.com"
    assert payload["name"] == "客户甲"
    assert payload["role"] == "client_reviewer"
    assert payload["approval_role"] == ""
    assert payload["engagement_id"] == EID
    assert payload["created_by"] == "fde@local"

    # raw token 与原样 / URL 编码形态都不落任何文件（含写流水、portal 审计、邀请文件）
    encoded = urllib.parse.quote(raw, safe="")
    assert _files_containing(data_dir, raw) == []
    assert _files_containing(data_dir, encoded) == []
    assert _files_containing(data_dir, "token=") == []
    # 写流水有安全元数据（invite_id / role），无 token
    log = _console_log(data_dir)
    assert "fde.invite.issue" in log
    assert raw not in log
    assert payload["invite_id"] in log

    # 用 invite_url 里的 raw token 走 Portal redeem 证明邀请有效
    rr = call(srv, "POST", "/api/portal/auth/redeem", {"token": raw})
    assert rr.status == 200, rr.body.decode("utf-8", errors="replace")
    assert rr.json["ok"] is True

    # 列表只含 metadata，绝无 token / token_hash / invite_url
    listing = call(srv, "GET", f"/api/fde/engagements/{EID}/invites", headers=_auth(srv))
    assert listing.status == 200
    body = listing.json
    assert body["engagement_id"] == EID and len(body["invites"]) == 1
    row = body["invites"][0]
    assert set(row) == META_KEYS
    assert "invite_url" not in json.dumps(body)
    assert raw not in listing.body.decode("utf-8")
    assert row["invite_id"] == payload["invite_id"]
    assert row["used_at"] != ""   # redeem 后已标记使用


def test_invite_issue_validation_rejects_bad_input_and_writes_nothing(srv, data_dir) -> None:
    ev_before = fde_store.load_evidence(data_dir, EID, "ev-int").as_dict()
    cases = [
        ({"role": "bad_role"}, "role_invalid"),
        ({"approval_role": "boss"}, "approval_role_invalid"),
        ({"role": "client_reviewer", "approval_role": "business"}, "approval_role_invalid"),
        ({"email": ""}, "invalid"),
        ({"name": ""}, "invalid"),
        ({"ttl_hours": 0}, "invalid"),
        ({"ttl_hours": -5}, "invalid"),
        ({"ttl_hours": "24"}, "invalid"),
        ({"portal_base_url": "ftp://evil"}, "invalid"),
        ({"portal_base_url": "http://user:pw@127.0.0.1:18087"}, "invalid"),
        ({"portal_base_url": "http://127.0.0.1:18087/?x=1"}, "invalid"),
        ({"email": 123}, "invalid"),
    ]
    for override, code in cases:
        r = _issue(srv, **override)
        assert r.status == 400, (override, r.status)
        assert r.code == code, (override, r.code)
        body_text = r.body.decode("utf-8")
        assert "invite_url" not in body_text
        assert "token" not in r.json["error"]["message"].lower()
        assert "Traceback" not in body_text
    # 坏输入不写邀请、不改证据；写流水只记 error 元数据
    assert _invite_files(data_dir) == []
    assert fde_store.load_evidence(data_dir, EID, "ev-int").as_dict() == ev_before


def test_invite_issue_default_base_url_and_approver(srv) -> None:
    r = _issue(srv, role="client_approver", approval_role="business", ttl_hours=48)
    assert r.status == 200
    payload = r.json
    assert payload["role"] == "client_approver" and payload["approval_role"] == "business"
    assert payload["invite_url"].startswith("http://127.0.0.1:18087/portal/?token=")
    # 自定义 base_url（仅拼字符串）与 created_by
    r2 = _issue(srv, email="b@example.com", name="乙", created_by="ops@corp.com",
                portal_base_url="https://portal.example.com/")
    assert r2.status == 200
    assert r2.json["invite_url"].startswith("https://portal.example.com/portal/?token=")
    assert r2.json["created_by"] == "ops@corp.com"


# ---------------------------------------------------------------- 4. Invite revoke

def test_revoke_invite_updates_status_and_invalidates_session(srv, data_dir) -> None:
    issued = _issue(srv).json
    invite_id = issued["invite_id"]
    raw = _token_from_invite_url(issued["invite_url"])
    cookie = _redeem_cookie(srv, raw)
    assert call(srv, "GET", "/api/portal/session", cookies=cookie).status == 200

    r = call(srv, "POST", f"/api/fde/engagements/{EID}/invites/{invite_id}/revoke",
             {"actor_email": "ops@corp.com", "reason": "客户换人"}, headers=_auth(srv))
    assert r.status == 200
    meta = r.json
    assert meta["invite_id"] == invite_id and meta["revoked_at"]
    assert not (INVITE_FORBIDDEN_KEYS & set(meta))
    # 会话立即失效
    assert call(srv, "GET", "/api/portal/session", cookies=cookie).status == 401

    # 列表状态
    rows = call(srv, "GET", f"/api/fde/engagements/{EID}/invites", headers=_auth(srv)).json["invites"]
    assert rows[0]["revoked_at"] == meta["revoked_at"]
    # 重复撤销幂等（revoked_at 不变）
    r2 = call(srv, "POST", f"/api/fde/engagements/{EID}/invites/{invite_id}/revoke",
              {}, headers=_auth(srv))
    assert r2.status == 200 and r2.json["revoked_at"] == meta["revoked_at"]
    # 撤销后 raw token 无法再兑换
    rr = call(srv, "POST", "/api/portal/auth/redeem", {"token": raw})
    assert rr.status == 401 and rr.code == "invite_revoked"
    # 写流水无敏感
    log = _console_log(data_dir)
    assert "fde.invite.revoke" in log
    assert raw not in log


def test_revoke_unknown_or_foreign_invite_404(srv, data_dir) -> None:
    _seed(data_dir, "e2")
    other = _issue(srv)  # EID 下的邀请
    invite_id = other.json["invite_id"]
    r = call(srv, "POST", "/api/fde/engagements/e2/invites/inv_nope/revoke", {},
             headers=_auth(srv))
    assert r.status == 404 and r.code == "not_found"
    # 跨 engagement：e2 路由不能撤销 e1 的邀请
    r = call(srv, "POST", f"/api/fde/engagements/e2/invites/{invite_id}/revoke",
             {}, headers=_auth(srv))
    assert r.status == 404 and r.code == "not_found"
    rows = call(srv, "GET", f"/api/fde/engagements/{EID}/invites", headers=_auth(srv)).json["invites"]
    assert rows[0]["invite_id"] == invite_id and rows[0]["revoked_at"] == ""
    # 坏 actor_email 类型 400
    r = call(srv, "POST", f"/api/fde/engagements/{EID}/invites/{invite_id}/revoke",
             {"actor_email": 5}, headers=_auth(srv))
    assert r.status == 400 and r.code == "invalid"
    # 路径穿越形态的 invite_id 归到 404（不拼路径）
    r = call(srv, "POST", f"/api/fde/engagements/{EID}/invites/..%2F..%2Fetc/revoke",
             {}, headers=_auth(srv))
    assert r.status == 404


# ---------------------------------------------------------------- 5. Evidence visibility

def test_evidence_visibility_toggle_does_not_auto_publish(srv, data_dir) -> None:
    preview_before = call(srv, "GET", f"/api/fde/engagements/{EID}/portal/preview",
                          headers=_auth(srv)).json
    r = call(srv, "POST", f"/api/fde/engagements/{EID}/evidence/ev-int/visibility",
             {"visibility": "client", "actor_email": "fde@corp.com"}, headers=_auth(srv))
    assert r.status == 200, r.body.decode("utf-8", errors="replace")
    ev = r.json["evidence"]
    assert ev["evidence_id"] == "ev-int" and ev["visibility"] == "client"
    assert fde_store.load_evidence(data_dir, EID, "ev-int").visibility == "client"
    # 不自动发布：无指针/快照；候选变了
    assert not _pointer(data_dir).exists() and _snapshots(data_dir) == []
    preview_after = call(srv, "GET", f"/api/fde/engagements/{EID}/portal/preview",
                         headers=_auth(srv)).json
    assert preview_after["candidate_sha256"] != preview_before["candidate_sha256"]
    assert [e["evidence_id"] for e in preview_after["candidate"]["evidence"]] == [
        "ev-client", "ev-int"]
    # 切回 internal
    r = call(srv, "POST", f"/api/fde/engagements/{EID}/evidence/ev-int/visibility",
             {"visibility": "internal"}, headers=_auth(srv))
    assert r.status == 200 and r.json["evidence"]["visibility"] == "internal"
    assert not _pointer(data_dir).exists()
    log = _console_log(data_dir)
    assert "fde.evidence.visibility" in log


def test_evidence_visibility_errors(srv, data_dir) -> None:
    base = f"/api/fde/engagements/{EID}/evidence"
    r = call(srv, "POST", f"{base}/ev-int/visibility", {"visibility": "public"}, headers=_auth(srv))
    assert r.status == 400 and r.code == "invalid"
    r = call(srv, "POST", f"{base}/ev-int/visibility", {}, headers=_auth(srv))
    assert r.status == 400 and r.code == "invalid"
    r = call(srv, "POST", f"{base}/ev-nope/visibility", {"visibility": "client"}, headers=_auth(srv))
    assert r.status == 404 and r.code == "not_found"
    r = call(srv, "POST", "/api/fde/engagements/nope/evidence/ev-int/visibility",
             {"visibility": "client"}, headers=_auth(srv))
    assert r.status == 404 and r.code == "not_found"
    r = call(srv, "POST", f"{base}/ev-int/visibility", {"visibility": "client", "actor_email": 3},
             headers=_auth(srv))
    assert r.status == 400 and r.code == "invalid"
    # 坏请求不改可见性
    assert fde_store.load_evidence(data_dir, EID, "ev-int").visibility == "internal"
    # 未带 token 401
    r = call(srv, "POST", f"{base}/ev-int/visibility", {"visibility": "client"})
    assert r.status == 401 and r.code == "unauthorized"
    assert "Traceback" not in r.body.decode("utf-8")


# ---------------------------------------------------------------- 6. 源码静态守护

def test_server_source_never_writes_invite_url_or_token_to_log() -> None:
    src = (REPO_ROOT / "v2" / "console" / "server.py").read_text(encoding="utf-8")
    start = src.index("def _serve_fde_invite_issue")
    end = src.index("def _serve_agents", start)
    block = src[start:end]
    # 去注释与 docstring 后看代码：invite_url 只在响应 JSON 里出现一次
    code = re.sub(r'""".*?"""', "", block, flags=re.S)
    code = "\n".join(line.split("#", 1)[0] for line in code.splitlines())
    assert code.count('"invite_url"') == 1
    assert 'self._send_json(200, {**meta, "invite_url": invite_url})' in code
    # 没有任何 print / logging 调用把 raw token 打出去
    assert "print(" not in code
    assert "logging." not in code
    # 写流水 after 只放安全元数据（invite_id / role / engagement_id），不放 invite_url / token
    for line in code.splitlines():
        if "after=" in line or '"invite_id"' in line or '"role"' in line:
            assert "invite_url" not in line
            assert "issued.token" not in line
