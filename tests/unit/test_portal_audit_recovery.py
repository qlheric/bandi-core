"""TASK-078：审计 outbox 持久化 / 幂等补写 / 重启恢复、IP/UA 脱敏、请求上下文、查看/下载与失败路径审计。

修复前会红的理由（逐条对应）：
- outbox：旧 append_audit 直接 append_audit_line，OSError 抛给业务调用方且无 outbox / 无 flush_pending_audits → 红；
- 崩溃窗口：无 event_id、无按 event_id 去重 → 红；
- 脱敏：旧实现只截断 128，原 IP / UA 原文落盘 → 红；
- 请求上下文：旧实现无 audit_request_context，内核审计 ip/ua 恒空 → 红；
- 查看 / 下载 / 失败路径：旧 HTTP 层不写 engagement_viewed / upload_downloaded / *_failed / *_rejected → 红。

注意：断言里只比较动作名 / 计数 / 布尔，不把 raw token / OTP code 打到失败输出里。
运行：
    .venv/Scripts/python.exe -m pytest tests/unit/test_portal_audit_recovery.py -q
"""
from __future__ import annotations

import base64
import email
import email.policy
import hashlib
import http.client
import json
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

from v2.console import server as console  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import approvals, auth, http_api, otp, snapshots, store  # noqa: E402

APPROVER = "client_approver"
REVIEWER = "client_reviewer"
RAW_UA = "PortalTestUA/7.7 (marker-ua-zz9)"


# ---------------------------------------------------------------- 夹具 / 工具

def _seed(data_dir: Path, eid: str = "e1") -> str:
    """种一个带 AC-1/AC-2 的 Engagement 并显式发布；返回已发布 SHA。"""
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
    return snapshots.publish_release(data_dir, eid, published_by="fde@corp.com").sha256


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    root = tmp_path / "var"
    root.mkdir()
    _seed(root, "e1")
    return root


def _raw_lines(data_dir: Path) -> list[dict]:
    """直接读 audit.jsonl（不经 read_audit，避免其 best-effort flush 改变现场）。"""
    out = []
    for line in store.read_audit_lines(data_dir):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _pending(data_dir: Path) -> list[Path]:
    folder = store.audit_outbox_dir(data_dir)
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def _files_containing(root: Path, needle: str) -> list[str]:
    raw = needle.encode("utf-8")
    return [str(p) for p in root.rglob("*") if p.is_file() and raw in p.read_bytes()]


def _ua_digest(ua: str) -> str:
    return "ua:" + hashlib.sha256(ua.encode("utf-8")).hexdigest()[:16]


def _fail_append(*_a: Any, **_k: Any) -> None:
    raise OSError("模拟磁盘故障")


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


# ---------------------------------------------------------------- A. outbox 失败恢复

def test_outbox_keeps_event_when_append_fails_and_flush_recovers_exactly_once(
        data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = snapshots.current_snapshot_sha(data_dir, "e1")
    real_append = store.append_audit_line
    monkeypatch.setattr(store, "append_audit_line", _fail_append)

    # 业务成功：审计追加失败不抛给调用方，审批记录已落盘
    rec = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email="boss@c.com",
                               actor_role=APPROVER, snapshot_sha256=sha)
    saved = approvals.list_approvals(data_dir, "e1", kind="ac", subject_id="AC-1")
    assert [r.approval_id for r in saved] == [rec.approval_id]
    # audit.jsonl 暂缺，但 outbox 有 pending（内容即脱敏后的记录，带 event_id）
    assert "approval_recorded" not in [r["action"] for r in _raw_lines(data_dir)]
    pend = _pending(data_dir)
    assert len(pend) == 1
    pending_rec = json.loads(pend[0].read_text(encoding="utf-8"))
    assert pending_rec["action"] == "approval_recorded" and pending_rec["event_id"].startswith("aud_")

    # 仍故障：flush 上抛 OSError 且不删 pending；read_audit 吞掉 OSError、坏行语义不变
    with pytest.raises(OSError):
        auth.flush_pending_audits(data_dir)
    assert len(_pending(data_dir)) == 1
    assert "approval_recorded" not in [r["action"] for r in auth.read_audit(data_dir)]
    assert len(_pending(data_dir)) == 1

    # 恢复：恰好补写 1 条；再 flush 返回 0、无重复
    monkeypatch.setattr(store, "append_audit_line", real_append)
    assert auth.flush_pending_audits(data_dir) == 1
    assert _pending(data_dir) == []
    rows = [r for r in auth.read_audit(data_dir) if r["action"] == "approval_recorded"]
    assert len(rows) == 1 and rows[0]["event_id"] == pending_rec["event_id"]
    assert auth.flush_pending_audits(data_dir) == 0
    # 重试同一审批：幂等返回原记录、审计仍 1 条
    again = approvals.approve_ac(data_dir, engagement_id="e1", ac_id="AC-1", actor_email="boss@c.com",
                                 actor_role=APPROVER, snapshot_sha256=sha)
    assert again.approval_id == rec.approval_id
    assert [r["action"] for r in auth.read_audit(data_dir)].count("approval_recorded") == 1


def test_outbox_write_failure_is_the_only_raising_path(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """outbox 都写不进去 ⇒ append_audit 才抛（事件不会悄悄丢失）。"""
    def _fail_pending(*_a: Any, **_k: Any) -> None:
        raise OSError("outbox 不可写")

    monkeypatch.setattr(store, "write_pending_event", _fail_pending)
    with pytest.raises(OSError):
        auth.append_audit(data_dir, action="probe", engagement_id="e1", actor_email="a@b.com")


def test_next_append_flushes_old_pending_in_order(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_append = store.append_audit_line
    monkeypatch.setattr(store, "append_audit_line", _fail_append)
    first = auth.append_audit(data_dir, action="first", engagement_id="e1", actor_email="a@b.com")
    assert len(_pending(data_dir)) == 1
    monkeypatch.setattr(store, "append_audit_line", real_append)
    second = auth.append_audit(data_dir, action="second", engagement_id="e1", actor_email="a@b.com")
    rows = _raw_lines(data_dir)
    ids = [r.get("event_id") for r in rows]
    assert ids.index(first["event_id"]) < ids.index(second["event_id"])
    assert ids.count(first["event_id"]) == 1 and ids.count(second["event_id"]) == 1
    assert _pending(data_dir) == []


# ---------------------------------------------------------------- A. 崩溃窗口 / 重启恢复

def test_crash_window_written_but_not_deleted_is_not_duplicated(data_dir: Path) -> None:
    rec = auth.append_audit(data_dir, action="written", engagement_id="e1", actor_email="a@b.com")
    store.write_pending_event(data_dir, rec)          # 模拟“audit 已写、outbox 未删”就崩溃
    assert len(_pending(data_dir)) == 1
    assert auth.flush_pending_audits(data_dir) == 0   # 只删不追加
    assert _pending(data_dir) == []
    assert [r.get("event_id") for r in _raw_lines(data_dir)].count(rec["event_id"]) == 1


def test_restart_recovers_leftover_pending_exactly_once(data_dir: Path) -> None:
    # 模拟上个进程留下的 pending（从未写入 audit.jsonl）
    leftover = {
        "event_id": "aud_leftover0001", "ts": "2026-12-16T00:00:00+00:00", "action": "leftover",
        "engagement_id": "e1", "actor_email": "a@b.com", "actor_role": "", "object_type": "",
        "object_id": "", "version": "", "result": "ok", "ip": "", "user_agent": "", "detail": {},
    }
    store.write_pending_event(data_dir, leftover)
    # 旧格式行（无 event_id）与坏行混入：仍可读、仍跳过
    with store.audit_path(data_dir).open("a", encoding="utf-8") as fh:
        fh.write('{"action":"legacy_no_event_id","engagement_id":"e1"}\n{bad json\n')
    # 损坏的 pending：保留、不抛、不计数
    corrupt = store.audit_outbox_dir(data_dir) / "99999999999999999999_aud_corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")

    assert auth.flush_pending_audits(data_dir) == 1        # “重启后”的新调用补写一次
    assert auth.flush_pending_audits(data_dir) == 0
    assert _pending(data_dir) == [corrupt]
    actions = [r["action"] for r in auth.read_audit(data_dir)]
    assert actions.count("leftover") == 1 and "legacy_no_event_id" in actions


# ---------------------------------------------------------------- TASK-079 C. 半行尾恢复（append-only）

_HALF = b'{"event_id":"aud_bad"'   # 上次写到一半、没有换行的坏行


def _leftover(event_id: str = "aud_halfline0001", action: str = "after_half") -> dict:
    return {
        "event_id": event_id, "ts": "2026-12-16T00:00:00+00:00", "action": action,
        "engagement_id": "e1", "actor_email": "a@b.com", "actor_role": "", "object_type": "",
        "object_id": "", "version": "", "result": "ok", "ip": "", "user_agent": "", "detail": {},
    }


def _put_half_line(data_dir: Path) -> bytes:
    """把 audit.jsonl 末尾做成半行（保留已有内容，只追加无换行的半截 JSON）；返回当前全部字节。"""
    path = store.audit_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as fh:
        fh.write(_HALF)
    return path.read_bytes()


def test_flush_after_half_line_keeps_prefix_and_recovers_event(data_dir: Path) -> None:
    before = _put_half_line(data_dir)
    rec = _leftover()
    store.write_pending_event(data_dir, rec)
    assert auth.flush_pending_audits(data_dir) == 1
    after = store.audit_path(data_dir).read_bytes()
    assert after.startswith(before)                          # append-only：历史字节（含半行）原样是前缀
    assert after[len(before):len(before) + 1] == b"\n"       # 只补了一个换行，让半行成为独立坏行
    assert rec["event_id"] in store.read_event_ids(data_dir)
    assert [r.get("event_id") for r in auth.read_audit(data_dir)].count(rec["event_id"]) == 1
    assert _pending(data_dir) == []
    assert auth.flush_pending_audits(data_dir) == 0          # 再 flush 无重复
    assert [r.get("event_id") for r in _raw_lines(data_dir)].count(rec["event_id"]) == 1


def test_append_audit_after_half_line_is_readable_and_unique(data_dir: Path) -> None:
    before = _put_half_line(data_dir)
    rec = auth.append_audit(data_dir, action="direct_after_half", engagement_id="e1", actor_email="a@b.com")
    after = store.audit_path(data_dir).read_bytes()
    assert after.startswith(before)
    ids = [r.get("event_id") for r in _raw_lines(data_dir)]
    assert ids.count(rec["event_id"]) == 1
    assert _pending(data_dir) == []
    assert "direct_after_half" in [r["action"] for r in auth.read_audit(data_dir)]


def test_unreadable_append_keeps_pending(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """追加“成功”但读不到该 event_id（模拟坏行）⇒ 保留 pending、不计数、不谎报成功。"""
    def _garbled_append(dd: Path, record: dict) -> None:
        with store.audit_path(dd).open("ab") as fh:
            fh.write(b"{garbled\n")

    rec = _leftover("aud_garbled0001", "garbled")
    store.write_pending_event(data_dir, rec)
    monkeypatch.setattr(store, "append_audit_line", _garbled_append)
    assert auth.flush_pending_audits(data_dir) == 0
    assert len(_pending(data_dir)) == 1
    direct = auth.append_audit(data_dir, action="direct_garbled", engagement_id="e1", actor_email="a@b.com")
    assert len(_pending(data_dir)) == 2                       # 直接追加路径同样保留 outbox
    monkeypatch.undo()
    assert auth.flush_pending_audits(data_dir) == 2           # 恢复后两条都补上、各 1 行
    ids = [r.get("event_id") for r in _raw_lines(data_dir)]
    assert ids.count(rec["event_id"]) == 1 and ids.count(direct["event_id"]) == 1
    assert _pending(data_dir) == []


# ---------------------------------------------------------------- TASK-079 B. 跨进程互斥

_CHILD_FLUSH = (
    "import sys\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from v2.portal import auth\n"
    "print('ready', flush=True)\n"
    "print('written=%d' % auth.flush_pending_audits(Path(sys.argv[2])), flush=True)\n"
)


def _spawn_flush(data_dir: Path):
    import subprocess
    return subprocess.Popen(
        [sys.executable, "-c", _CHILD_FLUSH, str(REPO_ROOT), str(data_dir)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
    )


def test_cross_process_flush_waits_for_lock_holder(data_dir: Path) -> None:
    """父进程持跨进程锁 ⇒ 子进程 flush 必须等待（不追加）；释放后子进程才补写，且恰 1 行。"""
    rec = _leftover("aud_xproc0001", "xproc")
    store.write_pending_event(data_dir, rec)
    with store.LOCK, store.audit_process_lock(data_dir):
        child = _spawn_flush(data_dir)
        assert child.stdout.readline().strip() == "ready"
        time.sleep(1.5)                                  # 子进程此刻已在等锁
        assert child.poll() is None, "子进程没有被跨进程锁挡住"
        assert rec["event_id"] not in store.read_event_ids(data_dir)
        assert len(_pending(data_dir)) == 1
        released_at = time.monotonic()
    out, err = child.communicate(timeout=30)
    assert child.returncode == 0, err[-500:]
    assert time.monotonic() >= released_at
    assert out.strip() == "written=1"
    assert [r.get("event_id") for r in _raw_lines(data_dir)].count(rec["event_id"]) == 1
    assert _pending(data_dir) == []


def test_cross_process_concurrent_flush_writes_exactly_once(data_dir: Path) -> None:
    """两个子进程对同一 pending 并发 flush（父进程持锁让二者都先就绪再同时放行）⇒ 恰 1 行、pending 清空。"""
    rec = _leftover("aud_xproc0002", "xproc_race")
    store.write_pending_event(data_dir, rec)
    with store.LOCK, store.audit_process_lock(data_dir):
        children = [_spawn_flush(data_dir), _spawn_flush(data_dir)]
        for c in children:
            assert c.stdout.readline().strip() == "ready"
        time.sleep(0.5)
    outs = []
    for c in children:
        out, err = c.communicate(timeout=30)
        assert c.returncode == 0, err[-500:]
        outs.append(out.strip())
    assert sorted(outs) == ["written=0", "written=1"]
    assert [r.get("event_id") for r in _raw_lines(data_dir)].count(rec["event_id"]) == 1
    assert _pending(data_dir) == []


def test_audit_lock_file_not_part_of_audit(data_dir: Path) -> None:
    auth.append_audit(data_dir, action="lockprobe", engagement_id="e1", actor_email="a@b.com")
    assert store.audit_lock_path(data_dir).is_file()
    assert store.audit_lock_path(data_dir) != store.audit_path(data_dir)
    assert "lockprobe" in [r["action"] for r in auth.read_audit(data_dir)]


def test_read_audit_recovers_pending(data_dir: Path) -> None:
    rec = dict(auth.append_audit(data_dir, action="seed", engagement_id="e1", actor_email="a@b.com"))
    rec["event_id"] = "aud_viaread0001"
    rec["action"] = "via_read"
    store.write_pending_event(data_dir, rec)
    assert [r["action"] for r in auth.read_audit(data_dir)].count("via_read") == 1
    assert [r["action"] for r in auth.read_audit(data_dir)].count("via_read") == 1
    assert _pending(data_dir) == []


# ---------------------------------------------------------------- B. 脱敏

@pytest.mark.parametrize(("raw", "masked"), [
    ("203.0.113.77", "203.0.113.0/24"),
    ("10.1.2.3", "10.1.2.0/24"),
    ("::ffff:198.51.100.9", "198.51.100.0/24"),
    ("2001:db8:abcd:1234::1", "2001:db8:abcd::/48"),
    ("fe80::1%eth0", "fe80::/48"),
    ("not-an-ip", "invalid"),
    ("1" * 300, "invalid"),
    ("", ""),
    (None, ""),
])
def test_mask_ip(raw: Any, masked: str) -> None:
    assert auth.mask_ip(raw) == masked


def test_mask_user_agent_is_stable_digest_not_raw() -> None:
    assert auth.mask_user_agent("") == "" and auth.mask_user_agent(None) == ""
    out = auth.mask_user_agent(RAW_UA)
    assert out == _ua_digest(RAW_UA) and out == auth.mask_user_agent(RAW_UA)
    assert "marker" not in out and len(out) == 19


def test_audit_and_outbox_never_hold_raw_ip_ua_or_tokens(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "append_audit_line", _fail_append)   # 让记录停留在 outbox 里一起检查
    rec = auth.append_audit(data_dir, action="view", engagement_id="e1", actor_email="a@b.com",
                            ip="198.51.100.23", user_agent=RAW_UA,
                            detail={"session_token": "SECRET-RAW-1", "token_hash": "h",
                                    "nested": {"csrfToken": "SECRET-RAW-2"}})
    assert rec["ip"] == "198.51.100.0/24" and rec["user_agent"] == _ua_digest(RAW_UA)
    assert rec["detail"]["session_token"] == "[redacted]"
    assert rec["detail"]["nested"]["csrfToken"] == "[redacted]"
    assert rec["detail"]["token_hash"] == "h"
    assert len(_pending(data_dir)) == 1
    for needle in ("SECRET-RAW-1", "SECRET-RAW-2", "198.51.100.23", "marker-ua-zz9"):
        assert _files_containing(data_dir, needle) == [], needle


# ---------------------------------------------------------------- B. 请求上下文

def test_request_context_fills_and_resets_and_explicit_wins(data_dir: Path) -> None:
    bare = auth.append_audit(data_dir, action="bare", engagement_id="e1", actor_email="a@b.com")
    assert bare["ip"] == "" and bare["user_agent"] == ""           # 直接内核调用无上下文 → 空串
    with auth.audit_request_context("192.0.2.10", RAW_UA):
        inside = auth.append_audit(data_dir, action="ctx", engagement_id="e1", actor_email="a@b.com")
        explicit = auth.append_audit(data_dir, action="explicit", engagement_id="e1",
                                     actor_email="a@b.com", ip="203.0.113.5", user_agent="Other/1")
    after = auth.append_audit(data_dir, action="after", engagement_id="e1", actor_email="a@b.com")
    assert inside["ip"] == "192.0.2.0/24" and inside["user_agent"] == _ua_digest(RAW_UA)
    assert explicit["ip"] == "203.0.113.0/24" and explicit["user_agent"] == _ua_digest("Other/1")
    assert after["ip"] == "" and after["user_agent"] == ""


def test_request_context_is_thread_isolated(data_dir: Path) -> None:
    results: dict[str, dict] = {}
    barrier = threading.Barrier(2)

    def worker(name: str, ip: str) -> None:
        with auth.audit_request_context(ip, f"UA-{name}"):
            barrier.wait(timeout=5)
            results[name] = auth.append_audit(data_dir, action=name, engagement_id="e1", actor_email="a@b.com")

    threads = [threading.Thread(target=worker, args=("t1", "10.0.1.1")),
               threading.Thread(target=worker, args=("t2", "10.0.2.2"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert results["t1"]["ip"] == "10.0.1.0/24" and results["t2"]["ip"] == "10.0.2.0/24"
    assert results["t1"]["user_agent"] == _ua_digest("UA-t1")
    assert results["t2"]["user_agent"] == _ua_digest("UA-t2")


# ---------------------------------------------------------------- 真 HTTP：上下文注入 + 查看 / 失败审计

@pytest.fixture()
def portal(tmp_path: Path, data_dir: Path):
    app = console.ConsoleApp(
        client=object(), chain_log=tmp_path / "no-chain.jsonl", repo_root=tmp_path,
        data_dir=data_dir, token_path=tmp_path / "console" / "token", job_runner=object(),
    )
    httpd = console.make_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[0], httpd.server_address[1]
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
        return self.json["error"]["code"]


def call(portal, method: str, path: str, body: Any = None, *, cookie: str = "", csrf: str = "") -> Resp:
    host, port = portal
    conn = http.client.HTTPConnection(host, port, timeout=10)
    hdrs = {"User-Agent": RAW_UA}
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

    def post(self, path: str, body: Any = None, *, csrf: str | None = None) -> Resp:
        return call(self.portal, "POST", path, body if body is not None else {},
                    cookie=self.cookie, csrf=self.csrf if csrf is None else csrf)


def _login(portal, data_dir: Path, *, email: str, role: str = APPROVER, approval_role: str = "") -> Client:
    issued = auth.issue_invite(data_dir, engagement_id="e1", email=email, name=email.split("@")[0],
                               role=role, created_by="fde@corp.com", approval_role=approval_role)
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 200
    pairs = {}
    for k, v in r.headers:
        if k.lower() == "set-cookie":
            name, _, rest = v.partition("=")
            pairs[name] = rest.split(";", 1)[0]
    return Client(portal, f"{http_api.SESSION_COOKIE}={pairs[http_api.SESSION_COOKIE]}",
                  pairs[http_api.CSRF_COOKIE])


def _rows(data_dir: Path, action: str) -> list[dict]:
    return [r for r in auth.read_audit(data_dir) if r["action"] == action]


def _assert_ctx(row: dict) -> None:
    assert row["ip"] == "127.0.0.0/24", row["action"]
    assert row["user_agent"] == _ua_digest(RAW_UA), row["action"]


def test_http_kernel_audits_carry_masked_context(portal, data_dir: Path, monkeypatch) -> None:
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", lambda _p: "clean")
    c = _login(portal, data_dir, email="boss@c.com")
    sha = c.get("/api/portal/engagement").json["snapshot_sha256"]
    assert c.post("/api/portal/approvals/ac", {"ac_id": "AC-1", "snapshot_sha256": sha}).status == 200
    assert c.post("/api/portal/change-requests", {"title": "加导出", "description": "CSV"}).status == 201
    r = c.post("/api/portal/uploads", {"filename": "需求.txt", "content_type": "text/plain",
                                       "content_base64": base64.b64encode(b"hello body").decode()})
    assert r.status == 201
    for action in ("invite_redeemed", "session_created", "approval_recorded",
                   "change_request_submitted", "upload_received", "upload_scanned", "engagement_viewed"):
        rows = _rows(data_dir, action)
        assert rows, action
        _assert_ctx(rows[-1])
    # raw UA / 回环 IP 原文不落任何文件（audit / outbox）
    assert _files_containing(data_dir, "marker-ua-zz9") == []
    assert _files_containing(data_dir, '"127.0.0.1"') == []
    assert _pending(data_dir) == []


def test_http_view_and_download_are_recorded(portal, data_dir: Path, monkeypatch) -> None:
    monkeypatch.setattr(http_api, "UPLOAD_SCANNER", lambda _p: "clean")
    c = _login(portal, data_dir, email="rev@c.com", role=REVIEWER)
    assert c.get("/api/portal/engagement").status == 200
    viewed = _rows(data_dir, "engagement_viewed")
    assert len(viewed) == 1
    v = viewed[0]
    assert (v["actor_email"], v["actor_role"], v["engagement_id"], v["object_type"], v["object_id"],
            v["result"]) == ("rev@c.com", REVIEWER, "e1", "engagement", "e1", "ok")
    _assert_ctx(v)

    r = c.post("/api/portal/uploads", {"filename": "报告.txt", "content_type": "text/plain",
                                       "content_base64": base64.b64encode(b"file-bytes-zz8").decode()})
    up = r.json["upload"]
    assert c.get(f"/api/portal/uploads/{up['upload_id']}").status == 200
    d = c.get(f"/api/portal/uploads/{up['upload_id']}/download")
    assert d.status == 200 and d.body == b"file-bytes-zz8"
    dl = _rows(data_dir, "upload_downloaded")
    assert len(dl) == 1
    assert dl[0]["object_type"] == "upload" and dl[0]["object_id"] == up["upload_id"]
    assert dl[0]["detail"]["sha256"] == up["sha256"] and dl[0]["detail"]["original_filename"] == "报告.txt"
    _assert_ctx(dl[0])
    assert len(_rows(data_dir, "upload_viewed")) == 1
    # 不写文件字节
    assert "file-bytes-zz8" not in store.audit_path(data_dir).read_text(encoding="utf-8")


def test_http_failure_paths_are_recorded_without_secrets(portal, data_dir: Path, monkeypatch) -> None:
    # 1) 邀请兑换失败：not_found / used / expired（不记录 raw token）
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": "bogus-token-zz7"})
    assert r.status == 401 and r.code == "invite_not_found"
    issued = auth.issue_invite(data_dir, engagement_id="e1", email="u@c.com", name="U", role=REVIEWER,
                               created_by="fde@corp.com")
    assert call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token}).status == 200
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": issued.token})
    assert r.status == 401 and r.code == "invite_used"
    expired = auth.issue_invite(data_dir, engagement_id="e1", email="x@c.com", name="X", role=REVIEWER,
                                created_by="fde@corp.com", ttl_hours=1)
    real_now = auth._now
    # 只前拨“未注入时间”的调用（模拟 2 小时后兑换），显式 now 不受影响
    monkeypatch.setattr(auth, "_now", lambda now=None: real_now(now) if now is not None
                        else real_now(None) + timedelta(hours=2))
    r = call(portal, "POST", "/api/portal/auth/redeem", {"token": expired.token})
    monkeypatch.setattr(auth, "_now", real_now)
    assert r.status == 401 and r.code == "invite_expired"
    failed = _rows(data_dir, "invite_redeem_failed")
    assert [f["result"] for f in failed] == ["invite_not_found", "invite_used", "invite_expired"]
    assert failed[1]["engagement_id"] == "e1" and failed[1]["actor_email"] == "u@c.com"
    assert failed[1]["object_id"] == issued.invite.invite_id
    for f in failed:
        _assert_ctx(f)

    # 2) 未认证 / 错 CSRF
    assert call(portal, "GET", "/api/portal/engagement").status == 401
    assert call(portal, "GET", "/api/portal/engagement",
                cookie=f"{http_api.SESSION_COOKIE}=forged-session-zz6").status == 401
    auth_failed = _rows(data_dir, "portal_auth_failed")
    assert [a["result"] for a in auth_failed] == ["unauthenticated", "unauthenticated"]
    assert [a["detail"]["reason"] for a in auth_failed] == ["missing", "not_found"]
    _assert_ctx(auth_failed[-1])
    c = _login(portal, data_dir, email="boss@c.com")
    r = c.post("/api/portal/change-requests", {"title": "t", "description": "d"}, csrf="wrong-csrf-zz5")
    assert r.status == 403 and r.code == "csrf_failed"
    csrf_failed = _rows(data_dir, "portal_csrf_failed")
    assert len(csrf_failed) == 1
    assert (csrf_failed[0]["actor_email"], csrf_failed[0]["actor_role"], csrf_failed[0]["engagement_id"]) == \
        ("boss@c.com", APPROVER, "e1")
    _assert_ctx(csrf_failed[0])

    # 3) 上传拒绝：坏 base64 / 类型不允许（不写文件内容）
    r = c.post("/api/portal/uploads", {"filename": "a.txt", "content_base64": "!!!not-base64!!!"})
    assert r.status == 400 and r.code == "invalid_base64"
    r = c.post("/api/portal/uploads", {"filename": "a.exe",
                                       "content_base64": base64.b64encode(b"MZ-exe-bytes-zz4").decode()})
    assert r.status == 400 and r.code == "type_not_allowed"
    rejected = _rows(data_dir, "upload_rejected")
    assert [x["result"] for x in rejected] == ["invalid_base64", "type_not_allowed"]
    assert all(x["object_type"] == "upload" and x["actor_email"] == "boss@c.com" for x in rejected)
    _assert_ctx(rejected[-1])

    text = store.audit_path(data_dir).read_text(encoding="utf-8")
    for needle in ("bogus-token-zz7", "forged-session-zz6", "wrong-csrf-zz5", "MZ-exe-bytes-zz4",
                   base64.b64encode(b"MZ-exe-bytes-zz4").decode(), "marker-ua-zz9"):
        assert needle not in text, needle
    for raw in (issued.token, expired.token, c.csrf):
        leaked = raw in text
        assert not leaked, "raw token/CSRF 出现在审计里"
    assert _pending(data_dir) == []


def test_http_otp_rejections_are_recorded_without_code(portal, data_dir: Path, monkeypatch,
                                                       fake_smtp) -> None:
    fixed = "731902"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed)
    biz = _login(portal, data_dir, email="biz@c.com", approval_role="business")
    sha = biz.get("/api/portal/engagement").json["snapshot_sha256"]
    cid = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha}).json["challenge_id"]
    # TASK-109：真实 SMTP 适配器经本地假 SMTP 真收发
    assert len(fake_smtp.messages) == 1 and fixed in fake_smtp.bodies()[0]

    # rate_limited：60s 冷却内再申请 → 429
    r = biz.post("/api/portal/otp/go-live", {"snapshot_sha256": sha})
    assert r.status == 429 and r.code == "otp_rate_limited"
    # invalid_code：错码
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": "000000", "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "otp_invalid_code"
    # expired：批准时钟前拨超过 OTP_TTL
    real_now = auth._now
    monkeypatch.setattr(approvals, "_now",
                        lambda now=None: real_now(now) if now is not None
                        else real_now(None) + otp.OTP_TTL + timedelta(seconds=1))
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "otp_expired"
    monkeypatch.setattr(approvals, "_now", real_now)
    # used：模拟该挑战已被消费（HTTP 正常流程中消费后步骤即推进，这里直接标记 consumed_at）
    path = sorted(otp.otp_dir(data_dir, "e1").glob("*.json"))[0]
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["consumed_at"] = rec["created_at"]
    path.write_text(json.dumps(rec), encoding="utf-8")
    r = biz.post("/api/portal/approvals/go-live", {"decision": "approved", "otp_challenge_id": cid,
                                                   "otp_code": fixed, "snapshot_sha256": sha})
    assert r.status == 400 and r.code == "otp_used"

    rows = _rows(data_dir, "otp_rejected")
    assert [x["result"] for x in rows] == ["otp_rate_limited", "otp_invalid_code", "otp_expired", "otp_used"]
    assert all(x["object_type"] == "otp" and x["actor_email"] == "biz@c.com" for x in rows)
    assert [x["object_id"] for x in rows[1:]] == [cid, cid, cid]
    for x in rows:
        _assert_ctx(x)
    # 内核 otp_failed 仍在（不重复也不丢）；OTP code 不进审计
    assert len(_rows(data_dir, "otp_failed")) == 1
    text = store.audit_path(data_dir).read_text(encoding="utf-8")
    assert fixed not in text
    # 业务语义未变：没有写任何 Go-Live 批准
    assert approvals.list_approvals(data_dir, "e1", kind="go_live") == []
