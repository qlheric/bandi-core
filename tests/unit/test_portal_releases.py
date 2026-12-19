"""TASK-071：客户发布版本与字段白名单（堵未发布内容外泄）。

覆盖 §D15：
    a. 无发布不泄漏（视图安全壳 + 批准/OTP 一律 409，不写盘）
    b. 白名单精确键集合（ard 七键 / AC 三键 / evidence 五键 / packet 两键；无 assumptions / signoffs / 扩展字段）
    c. draft ARD 不进客户版本（只取版本号最大的 locked）
    d. 显式发布语义（未发布的变化不影响客户版本与批准；再发布后旧批准 outdated；批准不自失效）
    e. 内部发布入口（内部 token 才能发布；Portal 会话不行；portal-only 一律 404）
另：发布指针格式 / 同 sha 重复发布不刷新 / 指针或快照损坏 fail-closed（不回退 live 数据）。

注意：内部 token 只放请求头，不进断言消息；不把 raw OTP 打到失败输出里。
"""
from __future__ import annotations

import email
import email.policy
import http.client
import json
import re
import socketserver
import sys
import threading
from contextlib import contextmanager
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
from v2.portal import approvals, auth, http_api, otp, snapshots  # noqa: E402
from v2.portal.snapshots import SnapshotError, SnapshotStale  # noqa: E402

NOW = datetime(2026, 12, 16, 1, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"
REVIEWER = "client_reviewer"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

#: 一切不该出现在客户面的标记串（内部 / 草稿 / 签字备注 / 扩展字段）
SECRETS = (
    "DRAFT-SECRET", "DRAFT-V2", "SUPERSEDED-V9", "INTERNAL-ASSUMPTION", "ARD-EXTRA-SECRET",
    "OWNER-SECRET", "AC-EXTRA-SECRET", "INTERNAL-TASK-SECRET", "COST-SECRET", "EV-NOTE-SECRET",
    "ev-internal-only", "ev-voided", "SIGNOFF-SECRET", "SIGNOFF-NOTE-SECRET", "HANDOVER-SECRET",
    "PACKET-EXTRA-SECRET", "ENG-EXTRA-SECRET",
)

ARD_KEYS = {"engagement_id", "version", "problem", "scope", "non_goals", "acceptance", "status"}
AC_KEYS = {"ac_id", "statement", "verification"}
EV_KEYS = {"evidence_id", "ac_ids", "kind", "ref", "sha256"}
PACKET_KEYS = {"status", "evidence_ids"}
TOP_KEYS = {"engagement", "ard", "acceptance", "evidence", "packet"}
ENG_KEYS = {"tenant_id", "engagement_id", "customer", "title", "stage", "data_level"}


# ---------------------------------------------------------------- 原始数据播种（绕过 dataclass，模拟带扩展字段的 raw 文件）

def _root(data_dir: Path, eid: str = "e1") -> Path:
    return fde_store.engagement_dir(data_dir, eid)


def _write_raw(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _seed_engagement(data_dir: Path, eid: str = "e1", *, extra: bool = False) -> None:
    fde_store.save_engagement(data_dir, fde_models.Engagement(
        tenant_id="t1", engagement_id=eid, customer="客户A", title="试点", stage="prove"))
    if extra:
        # engagement 扩展字段不得外泄（只在内核级测试里加：FDE load_engagement 不接受未知键，会挡住发邀请）
        path = _root(data_dir, eid) / "engagement.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["internal_budget"] = "ENG-EXTRA-SECRET"
        _write_raw(path, raw)


def _write_ard(data_dir: Path, version: int, status: str, *, statement: str = "首屏 < 2s",
               eid: str = "e1", problem: str = "慢") -> None:
    _write_raw(_root(data_dir, eid) / f"ard-v{version}.json", {
        "engagement_id": eid, "version": version, "problem": problem, "scope": "首页",
        "non_goals": ["后台"],
        "acceptance": [
            {"ac_id": "AC-1", "statement": statement, "verification": "压测",
             "owner": "OWNER-SECRET", "internal_hint": "AC-EXTRA-SECRET"},
            {"ac_id": "AC-2", "statement": "无 P0", "verification": "回归", "owner": "OWNER-SECRET"},
        ],
        "assumptions": [{"text": "INTERNAL-ASSUMPTION", "risk": "high"}],
        "status": status,
        "created_at": "2026-12-01T00:00:00+00:00",
        "internal_memo": "ARD-EXTRA-SECRET",
    })


def _write_evidence(data_dir: Path, evid: str, *, visibility: str = "client", invalidated_by: str = "",
                    sha: Any = "a" * 64, ac_ids: Any = ("AC-1",), eid: str = "e1") -> None:
    row = {
        "evidence_id": evid, "engagement_id": eid, "ac_ids": list(ac_ids) if isinstance(ac_ids, tuple) else ac_ids,
        "kind": "report", "ref": f"reports/{evid}.md", "invalidated_by": invalidated_by,
        "created_at": "2026-12-01T00:00:00+00:00", "visibility": visibility,
        "internal_task": "INTERNAL-TASK-SECRET", "cost": "COST-SECRET", "internal_note": "EV-NOTE-SECRET",
    }
    if sha is not None:
        row["sha256"] = sha
    _write_raw(_root(data_dir, eid) / "evidence" / f"{evid}.json", row)


def _write_packet(data_dir: Path, status: str, *, eid: str = "e1") -> None:
    _write_raw(_root(data_dir, eid) / "go-live-packet.json", {
        "engagement_id": eid, "status": status,
        "evidence_ids": ["ev-client", "ev-internal-only", "ev-voided", "ev-client", "ev-nosha"],
        "signoffs": [{"by": "pm@corp.com", "note": "SIGNOFF-SECRET"}],
        "signoff_note": "SIGNOFF-NOTE-SECRET",
        "handover_notes": "HANDOVER-SECRET",
        "internal_note": "PACKET-EXTRA-SECRET",
        "created_at": "2026-12-01T00:00:00+00:00",
    })


def _seed_full(data_dir: Path, *, ard_status: str = "locked", packet_status: str = "ready",
               statement: str = "首屏 < 2s", engagement_extra: bool = False) -> None:
    """一份“什么敏感东西都有”的 Engagement。"""
    _seed_engagement(data_dir, extra=engagement_extra)
    _write_ard(data_dir, 1, ard_status, statement=statement)
    _write_evidence(data_dir, "ev-client")
    _write_evidence(data_dir, "ev-nosha", sha=None, ac_ids="AC-2")     # sha 缺失 → ""；ac_ids 统一 list
    _write_evidence(data_dir, "ev-internal-only", visibility="internal")
    _write_evidence(data_dir, "ev-voided", invalidated_by="ev-client")
    _write_packet(data_dir, packet_status)


def _assert_no_secrets(text: str) -> None:
    leaked = [s for s in SECRETS if s in text]
    assert leaked == []


def _pointer_bytes(data_dir: Path, eid: str = "e1") -> bytes:
    path = snapshots.release_pointer_path(data_dir, eid)
    return path.read_bytes() if path.exists() else b""


def _snapshot_names(data_dir: Path, eid: str = "e1") -> list[str]:
    folder = snapshots.snapshots_dir(data_dir, eid)
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


# ---------------------------------------------------------------- HTTP 夹具

@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    return root


def _make_app(tmp_path: Path, data_dir: Path) -> console.ConsoleApp:
    return console.ConsoleApp(
        client=object(), chain_log=tmp_path / "no-chain.jsonl", repo_root=tmp_path,
        data_dir=data_dir, token_path=tmp_path / "console" / "token", job_runner=object(),
    )


@contextmanager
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


@pytest.fixture()
def server(tmp_path: Path, data_dir: Path):
    with _running(_make_app(tmp_path, data_dir)) as srv:
        yield srv


class Resp:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status, self.headers, self.body = status, headers, body

    def all(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    @property
    def json(self) -> Any:
        return json.loads(self.text)

    @property
    def code(self) -> str:
        return self.json["error"]["code"]


def call(srv, method: str, path: str, body: Any = None, *, cookie: str = "", csrf: str = "",
         headers: dict[str, str] | None = None) -> Resp:
    conn = http.client.HTTPConnection(srv[0], srv[1], timeout=10)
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


class Client:
    def __init__(self, srv, cookie: str, csrf: str) -> None:
        self.srv, self.cookie, self.csrf = srv, cookie, csrf

    def get(self, path: str = "/api/portal/engagement") -> Resp:
        return call(self.srv, "GET", path, cookie=self.cookie)

    def post(self, path: str, body: Any = None) -> Resp:
        return call(self.srv, "POST", path, body if body is not None else {}, cookie=self.cookie, csrf=self.csrf)


def _login(srv, data_dir: Path, *, email: str, role: str = APPROVER, approval_role: str = "") -> Client:
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=email, name=email.split("@")[0],
                               role=role, created_by="fde@corp.com", approval_role=approval_role)
    r = call(srv, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    pairs = {}
    for line in r.all("Set-Cookie"):
        name, _, rest = line.partition("=")
        pairs[name] = rest.split(";", 1)[0]
    return Client(srv, f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}", pairs[http_api.CSRF_COOKIE])


PUBLISH = "/api/fde/engagements/e1/portal/publish"


def _token_headers(srv) -> dict[str, str]:
    return {"X-Console-Token": srv[2].get_token()}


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
                            data_line = data_line[1:]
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
        return [email.message_from_bytes(raw, policy=email.policy.default).get_content()
                for raw in list(self.messages)]


def _clear_smtp_env(monkeypatch) -> None:
    for key in ("PORTAL_SMTP_HOST", "PORTAL_SMTP_PORT", "PORTAL_SMTP_SECURITY",
                "PORTAL_SMTP_USERNAME", "PORTAL_SMTP_PASSWORD", "PORTAL_SMTP_FROM",
                "PORTAL_SMTP_TIMEOUT_SECONDS", "PORTAL_SMTP_REPLY_TO", "PORTAL_SMTP_READY"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture()
def fake_smtp(monkeypatch):
    """受控真实 SMTP 配置（loopback plain）+ 本地假 SMTP 真收发。"""
    _clear_smtp_env(monkeypatch)
    smtp = _FakeSmtp()
    try:
        monkeypatch.setenv("PORTAL_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("PORTAL_SMTP_PORT", str(smtp.port))
        monkeypatch.setenv("PORTAL_SMTP_SECURITY", "plain")
        monkeypatch.setenv("PORTAL_SMTP_FROM", "no-reply@bandi.test")
        monkeypatch.setenv("PORTAL_SMTP_TIMEOUT_SECONDS", "2")
        yield smtp
    finally:
        smtp.close()


# ================================================================ a. 无发布不泄漏

def test_a_unpublished_view_is_safe_shell_and_leaks_nothing(server, data_dir) -> None:
    """a：只有 draft ARD + 带扩展字段的 client 证据 + 带 signoffs 的 packet，且从未发布。
    视图 = 安全壳；响应体无任何敏感串；批准 / OTP 一律 409，不写批准 / 快照 / 指针 / OTP。
    修复前：engagement_view 从 live 现场组装 ⇒ draft ARD / 证据扩展字段 / signoffs 原样外泄 → 红。"""
    _seed_full(data_dir, ard_status="draft", statement="DRAFT-SECRET 首屏")
    rev = _login(server, data_dir, email="rev@c.com", role=REVIEWER)
    r = rev.get()
    assert r.status == 200
    v = r.json
    assert v["snapshot_sha256"] == ""
    assert v["ard"] is None and v["acceptance"] == [] and v["evidence"] == [] and v["packet"] is None
    assert set(v["engagement"]) == ENG_KEYS and v["engagement"]["engagement_id"] == "e1"
    assert v["approvals"]["ac_statuses"] == {}
    assert v["approvals"]["go_live"]["state"] == "unpublished" and v["approvals"]["go_live"]["current"] is False
    _assert_no_secrets(r.text)
    assert "ev-client" not in r.text and "signoffs" not in r.text and "assumptions" not in r.text

    # 内核直调同样是安全壳
    view = http_api.engagement_view(data_dir, "e1")
    assert view["snapshot_sha256"] == "" and view["ard"] is None
    # TASK-089：安全壳也带顶层 lifecycle（stage=prove → phase2 / poc）
    assert view["lifecycle"]["legacy_stage"] == "prove"
    assert view["lifecycle"]["internal_phase"]["key"] == "phase2"
    assert view["lifecycle"]["customer_step"]["key"] == "poc"
    _assert_no_secrets(json.dumps(view, ensure_ascii=False))

    # 批准 / OTP：空 / 任意 / live 现算 SHA 全部 409
    appr = _login(server, data_dir, email="appr@c.com", role=APPROVER, approval_role="business")
    live_sha = snapshots._sha(snapshots.build_snapshot_payload(data_dir, "e1"))
    for sha in ("", "f" * 64, live_sha):
        r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": sha})
        assert r.status == 409 and r.code == "snapshot_stale"
        r = appr.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
        assert r.status == 409 and r.code == "snapshot_stale"
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1"})
    assert r.status == 409 and r.code == "snapshot_stale"
    assert not approvals.approvals_dir(data_dir, "e1").exists()
    assert not snapshots.snapshots_dir(data_dir, "e1").exists()
    assert not snapshots.release_pointer_path(data_dir, "e1").exists()
    assert not otp.otp_dir(data_dir, "e1").exists() or list(otp.otp_dir(data_dir, "e1").glob("*.json")) == []


# ================================================================ b. 白名单精确键集合

def test_b_publish_payload_is_exact_whitelist(data_dir) -> None:
    """b：locked ARD（assumptions / owner / 扩展字段）、client 证据（扩展字段）、internal 证据、作废证据、
    ready packet（signoffs / signoff_note / handover_notes / 扩展字段）。发布后 payload 每层键集合恰好是白名单。
    修复前：ard / evidence / packet 原样透传 raw dict ⇒ 键集合多出 assumptions / visibility / signoffs 等 → 红。"""
    _seed_full(data_dir, engagement_extra=True)
    snap = snapshots.publish_release(data_dir, "e1", published_by="fde@corp.com", now=NOW)
    p = snap.payload
    assert set(p) == TOP_KEYS
    assert set(p["engagement"]) == ENG_KEYS
    assert set(p["ard"]) == ARD_KEYS and "assumptions" not in p["ard"]
    assert p["ard"]["version"] == 1 and p["ard"]["status"] == "locked"
    assert p["ard"]["non_goals"] == ["后台"]
    for ac in p["acceptance"] + p["ard"]["acceptance"]:
        assert set(ac) == AC_KEYS
    assert p["acceptance"] == p["ard"]["acceptance"]                  # 同源
    assert [ac["ac_id"] for ac in p["acceptance"]] == ["AC-1", "AC-2"]
    assert [e["evidence_id"] for e in p["evidence"]] == ["ev-client", "ev-nosha"]
    for ev in p["evidence"]:
        assert set(ev) == EV_KEYS and isinstance(ev["ac_ids"], list)
    assert p["evidence"][1]["sha256"] == "" and p["evidence"][1]["ac_ids"] == ["AC-2"]
    assert set(p["packet"]) == PACKET_KEYS
    assert p["packet"] == {"status": "ready", "evidence_ids": ["ev-client", "ev-nosha"]}

    text = snapshots.canonical_json(p)
    _assert_no_secrets(text)
    for key in ("assumptions", "owner", "visibility", "invalidated_by", "created_at", "signoffs",
                "signoff_note", "handover_notes", "internal_note", "internal_task", "cost", "internal_memo"):
        assert f'"{key}"' not in text, key
    # 落盘的快照文件同样干净
    _assert_no_secrets((snapshots.snapshots_dir(data_dir, "e1") / f"{snap.sha256}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("status, expect", [
    ("draft", None), ("weird", None), ("ready", "ready"), ("signed", "signed"),
])
def test_b_packet_only_ready_or_signed(data_dir, status: str, expect: str | None) -> None:
    """packet 只有 ready / signed 才进客户版本；draft / 未知状态视为未发布。"""
    _seed_full(data_dir, packet_status=status)
    packet = snapshots.publish_release(data_dir, "e1", now=NOW).payload["packet"]
    if expect is None:
        assert packet is None
    else:
        assert packet == {"status": expect, "evidence_ids": ["ev-client", "ev-nosha"]}


# ================================================================ c. draft ARD 不进客户版本

def test_c_draft_ard_never_enters_release(data_dir) -> None:
    """c：locked v1 之后存 draft v2（DRAFT-V2）+ superseded v9 → 发布的仍是 v1，绝不含 v2 / v9。
    修复前：_latest_ard 取文件名版本号最大的（不看 status）⇒ 发布 v9 / v2 → 红。"""
    _seed_full(data_dir)
    _write_ard(data_dir, 2, "draft", statement="DRAFT-V2")
    _write_ard(data_dir, 9, "superseded", statement="SUPERSEDED-V9")
    p = snapshots.publish_release(data_dir, "e1", now=NOW).payload
    assert p["ard"]["version"] == 1
    assert p["acceptance"][0]["statement"] == "首屏 < 2s"
    _assert_no_secrets(snapshots.canonical_json(p))


def test_c_only_draft_ard_publishes_empty_ard(data_dir) -> None:
    """只有 draft ARD → 发布后 ard None、acceptance []（evidence / packet 照常走白名单）。"""
    _seed_full(data_dir, ard_status="draft", statement="DRAFT-SECRET")
    p = snapshots.publish_release(data_dir, "e1", now=NOW).payload
    assert p["ard"] is None and p["acceptance"] == []
    assert snapshots.latest_ac_ids(data_dir, "e1") == []
    _assert_no_secrets(snapshots.canonical_json(p))


# ================================================================ d. 显式发布语义

def test_d_explicit_publish_semantics_end_to_end(server, data_dir, monkeypatch, fake_smtp) -> None:
    """d：发布 A → 存 locked v2 不发布 ⇒ 客户仍见 A、用 A 批 AC 成功、指针不动；
    显式发布 B ⇒ 旧 AC 状态 outdated，A 提交 AC / OTP 均 409，B 才能批；
    B 上 AC 批准 + Go-Live 双签（OTP 绑定）完成后，current 仍是 B、快照文件与指针逐字节不变。
    修复前：current 由 live 现算 ⇒ 存 v2 即让 A 过期（A 批准 409）；批准时 seal 会写盘 → 红。"""
    codes = iter(["111111", "222222"])
    monkeypatch.setattr(otp, "_generate_code", lambda: next(codes))

    _seed_full(data_dir)
    a = snapshots.publish_release(data_dir, "e1", published_by="fde@corp.com", now=NOW).sha256
    appr = _login(server, data_dir, email="appr@c.com", role=APPROVER)
    assert appr.get().json["snapshot_sha256"] == a
    pointer_a = _pointer_bytes(data_dir)

    # 保存新 locked ARD v2 但不发布
    _write_ard(data_dir, 2, "locked", statement="V2-UNPUBLISHED")
    assert snapshots.current_snapshot_sha(data_dir, "e1") == a
    r = appr.get()
    assert r.json["snapshot_sha256"] == a and r.json["ard"]["version"] == 1
    assert "V2-UNPUBLISHED" not in r.text
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": a})
    assert r.status == 200 and r.json["status"]["state"] == "approved"
    assert _pointer_bytes(data_dir) == pointer_a                      # 批准不改指针

    # 显式发布 B
    b = snapshots.publish_release(data_dir, "e1", published_by="fde@corp.com", now=NOW + timedelta(hours=1)).sha256
    assert b != a and snapshots.current_snapshot_sha(data_dir, "e1") == b
    v = appr.get().json
    assert v["snapshot_sha256"] == b and v["ard"]["version"] == 2
    assert v["approvals"]["ac_statuses"]["AC-1"]["state"] == "outdated"
    assert v["approvals"]["ac_statuses"]["AC-2"]["state"] == "pending"
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": a})
    assert r.status == 409 and r.code == "snapshot_stale"

    biz = _login(server, data_dir, email="biz@c.com", role=APPROVER, approval_role="business")
    risk = _login(server, data_dir, email="risk@c.com", role=APPROVER, approval_role="risk")
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": a})
    assert r.status == 409 and r.code == "snapshot_stale"

    files_b, pointer_b = _snapshot_names(data_dir), _pointer_bytes(data_dir)
    r = appr.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": b})
    assert r.status == 200 and r.json["status"]["state"] == "approved"
    for client, code in ((biz, "111111"), (risk, "222222")):
        cid = client.post("/api/portal/otp/go-live", {"snapshot_sha256": b}).json["challenge_id"]
        r = client.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                          "otp_code": code, "snapshot_sha256": b})
        assert r.status == 200
    # TASK-109：两次 OTP 申请都经真实 SMTP 适配器发到本地假 SMTP
    assert len(fake_smtp.messages) == 2
    assert "111111" in fake_smtp.bodies()[0] and "222222" in fake_smtp.bodies()[1]
    gl = appr.get().json["approvals"]["go_live"]
    assert gl["state"] == "approved" and gl["current"] is True and gl["snapshot_sha256"] == b
    # 批准完成后不自失效：当前仍是 B，快照文件与指针逐字节不变
    assert snapshots.current_snapshot_sha(data_dir, "e1") == b
    assert _snapshot_names(data_dir) == files_b
    assert _pointer_bytes(data_dir) == pointer_b
    otp_recs = [json.loads(p.read_text(encoding="utf-8")) for p in otp.otp_dir(data_dir, "e1").glob("*.json")]
    assert sorted((x["step"], x["snapshot_sha256"]) for x in otp_recs) == [("business", b), ("risk", b)]


# ================================================================ e. 内部发布入口

def test_e_internal_publish_endpoint_requires_internal_token(server, data_dir) -> None:
    """e：无 token → 401；只带 Portal 会话 Cookie + CSRF → 401 且未发布；内部 token → 200 + 64hex；
    之后客户 GET 看到发布内容，且 draft / assumption / signoff 不进客户响应。
    修复前：没有该路由 ⇒ 带 token 也是 501 → 红。"""
    _seed_full(data_dir)
    _write_ard(data_dir, 2, "draft", statement="DRAFT-V2")
    rev = _login(server, data_dir, email="rev@c.com", role=REVIEWER)

    r = call(server, "POST", PUBLISH, {})
    assert r.status == 401 and r.code == "unauthorized"
    r = call(server, "POST", PUBLISH, {}, cookie=rev.cookie, csrf=rev.csrf)
    assert r.status == 401 and r.code == "unauthorized"
    assert not snapshots.release_pointer_path(data_dir, "e1").exists()
    assert rev.get().json["snapshot_sha256"] == ""

    r = call(server, "POST", PUBLISH, {"published_by": "fde@corp.com"}, headers=_token_headers(server))
    assert r.status == 200
    assert set(r.json) == {"ok", "snapshot_sha256", "captured_at"} and r.json["ok"] is True
    sha = r.json["snapshot_sha256"]
    assert _SHA_RE.match(sha)
    pointer = json.loads(snapshots.release_pointer_path(data_dir, "e1").read_text(encoding="utf-8"))
    assert set(pointer) == {"snapshot_sha256", "published_at", "published_by"}
    assert pointer["snapshot_sha256"] == sha and pointer["published_by"] == "fde@corp.com"

    g = rev.get()
    assert g.status == 200
    v = g.json
    assert v["snapshot_sha256"] == sha and v["ard"]["version"] == 1
    assert [e["evidence_id"] for e in v["evidence"]] == ["ev-client", "ev-nosha"]
    assert v["packet"] == {"status": "ready", "evidence_ids": ["ev-client", "ev-nosha"]}
    _assert_no_secrets(g.text)
    assert "signoffs" not in g.text and "assumptions" not in g.text

    # 空 body → published_by 缺省 "fde"（同 sha 不刷新指针 ⇒ 先换内容）
    _write_ard(data_dir, 3, "locked", statement="v3")
    r = call(server, "POST", PUBLISH, None, headers=_token_headers(server))
    assert r.status == 200 and r.json["snapshot_sha256"] != sha
    pointer = json.loads(snapshots.release_pointer_path(data_dir, "e1").read_text(encoding="utf-8"))
    assert pointer["published_by"] == "fde"

    # engagement 不存在 / 非法 → 404
    r = call(server, "POST", "/api/fde/engagements/nope/portal/publish", {}, headers=_token_headers(server))
    assert r.status == 404 and r.code == "not_found"
    r = call(server, "POST", "/api/fde/engagements/..%2Fx/portal/publish", {}, headers=_token_headers(server))
    assert r.status == 404 and r.code == "not_found"
    # 客户命名空间里没有发布路由
    r = rev.post("/api/portal/publish")
    assert r.status == 404


def test_e_publish_endpoint_is_404_on_portal_only(tmp_path, data_dir) -> None:
    """e：portal-only 监听即使带正确内部 token 也 404，且不写指针 / 快照。"""
    _seed_full(data_dir)
    with _running(_make_app(tmp_path, data_dir), portal_only=True) as srv:
        r = call(srv, "POST", PUBLISH, {"published_by": "x"}, headers=_token_headers(srv))
        assert r.status == 404 and r.code == "not_found"
    assert not snapshots.release_pointer_path(data_dir, "e1").exists()
    assert not snapshots.snapshots_dir(data_dir, "e1").exists()


def test_e_publish_endpoint_corrupt_snapshot_is_409(server, data_dir) -> None:
    """同 sha 快照文件已损坏 → 409 snapshot_corrupt，绝不覆盖。"""
    _seed_full(data_dir)
    sha = snapshots.publish_release(data_dir, "e1", now=NOW).sha256
    path = snapshots.snapshots_dir(data_dir, "e1") / f"{sha}.json"
    path.write_bytes(b"{broken")
    r = call(server, "POST", PUBLISH, {}, headers=_token_headers(server))
    assert r.status == 409 and r.code == "snapshot_corrupt"
    assert path.read_bytes() == b"{broken"


# ================================================================ 发布指针 / 损坏 fail-closed

def test_publish_pointer_same_sha_keeps_metadata(data_dir) -> None:
    """同 sha 重复发布：复用 captured_at，指针 published_at / published_by 不刷新；新 sha 才更新。"""
    _seed_full(data_dir)
    first = snapshots.publish_release(data_dir, "e1", published_by="a@corp.com", now=NOW)
    before = _pointer_bytes(data_dir)
    again = snapshots.publish_release(data_dir, "e1", published_by="b@corp.com", now=NOW + timedelta(hours=2))
    assert again.sha256 == first.sha256 and again.captured_at == first.captured_at
    assert _pointer_bytes(data_dir) == before
    _write_ard(data_dir, 2, "locked", statement="新")
    newer = snapshots.publish_release(data_dir, "e1", published_by="b@corp.com", now=NOW + timedelta(hours=3))
    pointer = json.loads(_pointer_bytes(data_dir))
    assert pointer["snapshot_sha256"] == newer.sha256 != first.sha256
    assert pointer["published_by"] == "b@corp.com"
    assert snapshots.published_snapshot(data_dir, "e1") == newer


def test_publish_missing_engagement_writes_nothing(data_dir) -> None:
    with pytest.raises(SnapshotError) as exc:
        snapshots.publish_release(data_dir, "ghost", now=NOW)
    assert exc.value.code == "engagement_missing"
    assert not snapshots.release_pointer_path(data_dir, "ghost").exists()
    with pytest.raises(SnapshotError) as exc:
        snapshots.published_snapshot(data_dir, "../x")
    assert exc.value.code == "engagement_missing"


@pytest.mark.parametrize("damage", ["pointer_json", "pointer_sha", "snapshot_missing", "snapshot_tampered"])
def test_published_snapshot_corruption_fails_closed(server, data_dir, damage: str) -> None:
    """指针坏 / 快照缺失 / 快照被篡改 → corrupt；视图 500（不回退 live）；批准不写盘。"""
    _seed_full(data_dir)
    sha = snapshots.publish_release(data_dir, "e1", now=NOW).sha256
    pointer = snapshots.release_pointer_path(data_dir, "e1")
    snap_path = snapshots.snapshots_dir(data_dir, "e1") / f"{sha}.json"
    if damage == "pointer_json":
        pointer.write_bytes(b"{nope")
    elif damage == "pointer_sha":
        pointer.write_text(json.dumps({"snapshot_sha256": "XYZ"}), encoding="utf-8")
    elif damage == "snapshot_missing":
        snap_path.unlink()
    else:
        data = json.loads(snap_path.read_text(encoding="utf-8"))
        data["payload"]["engagement"]["title"] = "篡改"
        snap_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(SnapshotError) as exc:
        snapshots.published_snapshot(data_dir, "e1")
    assert exc.value.code == "corrupt" and not isinstance(exc.value, SnapshotStale)
    rev = _login(server, data_dir, email="rev@c.com", role=APPROVER)
    r = rev.get()
    assert r.status == 500 and r.code == "corrupt"
    _assert_no_secrets(r.text)
    with pytest.raises(SnapshotError) as exc:
        approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email="a@c.com",
                             actor_role=APPROVER, snapshot_sha256=sha, now=NOW)
    assert exc.value.code == "corrupt"
    assert approvals.list_approvals(data_dir, "e1") == []
