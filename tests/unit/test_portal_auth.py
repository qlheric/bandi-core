"""Client Portal v0.1 认证内核测试（TASK-062 判据 1/3/4）。

注意：断言 raw token 不落盘时只比较“命中的文件路径列表”，避免失败回显把 raw token 打到输出里。
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import auth, store  # noqa: E402
from v2.portal.models import ROLES, InviteError, SessionError  # noqa: E402

NOW = datetime(2026, 12, 15, 1, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- 夹具 / 工具

@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id="e1", customer="客户A", title="试点",
    ))
    fde_store.save_engagement(tmp_path, fde_models.Engagement(
        tenant_id="t1", engagement_id="e2", customer="客户B", title="试点2",
    ))
    return tmp_path


def _issue(data_dir: Path, *, email: str = "alice@example.com", role: str = "client_approver",
           engagement_id: str = "e1", now: datetime = NOW):
    return auth.issue_invite(
        data_dir, engagement_id=engagement_id, email=email, name="Alice",
        role=role, created_by="fde@corp.com", now=now,
    )


def _files_containing(root: Path, needle: str) -> list[str]:
    """返回 root 下所有含 needle 的文件（只返回路径，不回显内容）。"""
    raw = needle.encode("utf-8")
    return [str(p) for p in root.rglob("*") if p.is_file() and raw in p.read_bytes()]


def _actions(data_dir: Path) -> list[str]:
    return [row["action"] for row in auth.read_audit(data_dir)]


def _session_file(data_dir: Path, session_id: str) -> Path:
    return store.sessions_dir(data_dir) / f"{session_id}.json"


# ---------------------------------------------------------------- 基础

def test_hash_token_is_sha256_hex() -> None:
    assert auth.hash_token("abc") == hashlib.sha256(b"abc").hexdigest()
    assert len(auth.hash_token("x")) == 64


def test_roles_contract() -> None:
    assert ROLES == ("client_reviewer", "client_approver")


def test_portal_root_layout(data_dir: Path) -> None:
    assert store.portal_root(data_dir) == data_dir / "fde" / "portal"
    issued = _issue(data_dir)
    assert (data_dir / "fde" / "portal" / "invites" / f"{issued.invite.invite_id}.json").is_file()
    assert (data_dir / "fde" / "portal" / "audit.jsonl").is_file()


# ---------------------------------------------------------------- 签发

def test_issue_invite_normalizes_and_stores_only_hash(data_dir: Path) -> None:
    issued = auth.issue_invite(
        data_dir, engagement_id="e1", email="  Alice@Example.COM ", name=" Alice ",
        role="client_reviewer", created_by="fde@corp.com", now=NOW,
    )
    inv = issued.invite
    assert inv.email == "alice@example.com"
    assert inv.name == "Alice"
    assert inv.token_hash == auth.hash_token(issued.token)
    assert inv.expires_at == (NOW + timedelta(hours=24)).isoformat()
    assert inv.used_at == "" and inv.revoked_at == ""
    # 256-bit：token_urlsafe(32) 至少 43 字符
    assert len(issued.token) >= 43
    # raw token 不落盘、repr 不泄漏
    assert _files_containing(data_dir, issued.token) == []
    assert issued.token not in repr(issued)
    on_disk = json.loads((store.invites_dir(data_dir) / f"{inv.invite_id}.json").read_text("utf-8"))
    assert on_disk["token_hash"] == inv.token_hash
    assert _actions(data_dir) == ["invite_issued"]


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"role": "admin"}, "role_invalid"),
        ({"email": "no-at-sign"}, "invalid"),
        ({"email": "   "}, "invalid"),
        ({"engagement_id": "nope"}, "engagement_missing"),
        ({"engagement_id": "../e1"}, "engagement_missing"),
    ],
)
def test_issue_invite_rejects_bad_input(data_dir: Path, kwargs: dict, code: str) -> None:
    params = {"engagement_id": "e1", "email": "a@b.com", "name": "A", "role": "client_reviewer",
              "created_by": "fde@corp.com", "now": NOW}
    params.update(kwargs)
    with pytest.raises(InviteError) as exc:
        auth.issue_invite(data_dir, **params)
    assert exc.value.code == code
    assert not store.invites_dir(data_dir).exists()


def test_reissue_revokes_previous_unused_invite(data_dir: Path) -> None:
    first = _issue(data_dir)
    other_eng = _issue(data_dir, engagement_id="e2")           # 不同 engagement 不受影响
    second = _issue(data_dir, email="ALICE@example.com", now=NOW + timedelta(minutes=5))

    with pytest.raises(InviteError) as exc:
        auth.redeem_invite(data_dir, first.token, now=NOW + timedelta(minutes=6))
    assert exc.value.code == "revoked"
    auth.redeem_invite(data_dir, second.token, now=NOW + timedelta(minutes=6))
    auth.redeem_invite(data_dir, other_eng.token, now=NOW + timedelta(minutes=6))

    rows = auth.read_audit(data_dir)
    reissued = [r for r in rows if r["action"] == "invite_reissued"]
    assert len(reissued) == 1
    assert reissued[0]["object_id"] == first.invite.invite_id
    assert reissued[0]["detail"]["replaced_by"] == second.invite.invite_id


def test_reissue_keeps_used_invite_and_its_session(data_dir: Path) -> None:
    first = _issue(data_dir)
    red = auth.redeem_invite(data_dir, first.token, now=NOW)
    _issue(data_dir, now=NOW + timedelta(minutes=1))
    # 旧邀请已用，不在“未用未撤销”之列 → 其会话仍有效
    assert auth.authenticate_session(data_dir, red.session_token, now=NOW + timedelta(minutes=2))
    assert "invite_reissued" not in _actions(data_dir)


# ---------------------------------------------------------------- 兑换

def test_redeem_creates_session_with_8h_and_30m_limits(data_dir: Path) -> None:
    issued = _issue(data_dir)
    red = auth.redeem_invite(data_dir, issued.token, ip="10.0.0.1", user_agent="UA/1", now=NOW)
    s = red.session
    assert s.invite_id == issued.invite.invite_id
    assert (s.engagement_id, s.email, s.role) == ("e1", "alice@example.com", "client_approver")
    assert s.absolute_expires_at == (NOW + timedelta(hours=8)).isoformat()
    assert s.idle_expires_at == (NOW + timedelta(minutes=30)).isoformat()
    assert s.token_hash == auth.hash_token(red.session_token)
    assert s.csrf_token_hash == auth.hash_token(red.csrf_token)
    assert len(red.session_token) >= 43 and len(red.csrf_token) >= 32
    assert len({issued.token, red.session_token, red.csrf_token}) == 3

    # 三种 raw token 都不在任何落盘文件里
    for raw in (issued.token, red.session_token, red.csrf_token):
        assert _files_containing(data_dir, raw) == []
    assert red.session_token not in repr(red) and red.csrf_token not in repr(red)

    inv = store.load_invite(data_dir, issued.invite.invite_id)
    assert inv is not None and inv.used_at == NOW.isoformat()
    assert _actions(data_dir) == ["invite_issued", "invite_redeemed", "session_created"]
    created = auth.read_audit(data_dir)[-1]
    # TASK-078：IP 存 /24 网段、UA 存不可逆摘要；原文不得出现在任何落盘文件
    assert created["ip"] == "10.0.0.0/24"
    assert created["user_agent"] == "ua:" + hashlib.sha256(b"UA/1").hexdigest()[:16]
    assert _files_containing(data_dir, "10.0.0.1") == []
    assert _files_containing(data_dir, "UA/1") == []


def test_redeem_twice_fails_used(data_dir: Path) -> None:
    issued = _issue(data_dir)
    auth.redeem_invite(data_dir, issued.token, now=NOW)
    with pytest.raises(InviteError) as exc:
        auth.redeem_invite(data_dir, issued.token, now=NOW + timedelta(seconds=1))
    assert exc.value.code == "used"
    assert len(list(store.iter_sessions(data_dir))) == 1


def test_redeem_expired_invite(data_dir: Path) -> None:
    a = _issue(data_dir, email="a@x.com")
    b = _issue(data_dir, email="b@x.com")
    # 到期前一秒可兑换
    auth.redeem_invite(data_dir, a.token, now=NOW + timedelta(hours=24) - timedelta(seconds=1))
    # 到期那一刻即过期
    with pytest.raises(InviteError) as exc:
        auth.redeem_invite(data_dir, b.token, now=NOW + timedelta(hours=24))
    assert exc.value.code == "expired"
    inv_b = store.load_invite(data_dir, b.invite.invite_id)
    assert inv_b is not None and inv_b.used_at == ""


@pytest.mark.parametrize("token", ["", "definitely-not-a-real-token"])
def test_redeem_unknown_token_not_found(data_dir: Path, token: str) -> None:
    _issue(data_dir)
    with pytest.raises(InviteError) as exc:
        auth.redeem_invite(data_dir, token, now=NOW)
    assert exc.value.code == "not_found"


def test_redeem_revoked_invite(data_dir: Path) -> None:
    issued = _issue(data_dir)
    auth.revoke_invite(data_dir, issued.invite.invite_id, actor_email="fde@corp.com", now=NOW)
    with pytest.raises(InviteError) as exc:
        auth.redeem_invite(data_dir, issued.token, now=NOW)
    assert exc.value.code == "revoked"


# ---------------------------------------------------------------- 会话

def test_touch_extends_idle_but_never_past_absolute(data_dir: Path) -> None:
    red = auth.redeem_invite(data_dir, _issue(data_dir).token, now=NOW)
    absolute = NOW + timedelta(hours=8)

    t = NOW
    while t + timedelta(minutes=25) < absolute:
        t += timedelta(minutes=25)
        s = auth.authenticate_session(data_dir, red.session_token, now=t)
        assert s.last_seen_at == t.isoformat()
        assert s.idle_expires_at == min(t + timedelta(minutes=30), absolute).isoformat()
        assert s.absolute_expires_at == absolute.isoformat()

    # 临近 absolute 时 touch：idle 被封顶在 absolute
    near = absolute - timedelta(minutes=5)
    s = auth.authenticate_session(data_dir, red.session_token, now=near)
    assert s.idle_expires_at == absolute.isoformat()
    # 到 absolute 即失效，持续活跃也续不过去
    with pytest.raises(SessionError) as exc:
        auth.authenticate_session(data_dir, red.session_token, now=absolute)
    assert exc.value.code == "expired"


def test_idle_expiry_fails_and_does_not_modify_file(data_dir: Path) -> None:
    red = auth.redeem_invite(data_dir, _issue(data_dir).token, now=NOW)
    path = _session_file(data_dir, red.session.session_id)
    before = path.read_bytes()
    # 29 分 59 秒仍有效（不 touch，避免续期）
    auth.authenticate_session(data_dir, red.session_token, now=NOW + timedelta(minutes=30, seconds=-1),
                              touch=False)
    with pytest.raises(SessionError) as exc:
        auth.authenticate_session(data_dir, red.session_token, now=NOW + timedelta(minutes=30))
    assert exc.value.code == "expired"
    assert path.read_bytes() == before


def test_absolute_expiry_even_if_idle_window_open(data_dir: Path) -> None:
    red = auth.redeem_invite(data_dir, _issue(data_dir).token, now=NOW)
    # 人为构造：idle 窗口尚未关闭但 absolute 已到
    path = _session_file(data_dir, red.session.session_id)
    data = json.loads(path.read_text("utf-8"))
    data["idle_expires_at"] = (NOW + timedelta(hours=9)).isoformat()
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(SessionError) as exc:
        auth.authenticate_session(data_dir, red.session_token, now=NOW + timedelta(hours=8))
    assert exc.value.code == "expired"
    assert path.read_bytes() == before


def test_touch_false_does_not_write(data_dir: Path) -> None:
    red = auth.redeem_invite(data_dir, _issue(data_dir).token, now=NOW)
    path = _session_file(data_dir, red.session.session_id)
    before = path.read_bytes()
    s = auth.authenticate_session(data_dir, red.session_token, now=NOW + timedelta(minutes=10), touch=False)
    assert s.session_id == red.session.session_id
    assert path.read_bytes() == before


@pytest.mark.parametrize("token", ["", "unknown-session-token"])
def test_authenticate_unknown_session(data_dir: Path, token: str) -> None:
    auth.redeem_invite(data_dir, _issue(data_dir).token, now=NOW)
    with pytest.raises(SessionError) as exc:
        auth.authenticate_session(data_dir, token, now=NOW)
    assert exc.value.code == "not_found"


def test_verify_csrf(data_dir: Path) -> None:
    red = auth.redeem_invite(data_dir, _issue(data_dir).token, now=NOW)
    assert auth.verify_csrf(red.session, red.csrf_token) is True
    assert auth.verify_csrf(red.session, red.session_token) is False
    assert auth.verify_csrf(red.session, "") is False
    assert auth.verify_csrf(red.session, red.csrf_token + "x") is False


# ---------------------------------------------------------------- 撤销

def test_revoke_invite_revokes_sessions_and_is_idempotent(data_dir: Path) -> None:
    issued = _issue(data_dir)
    red = auth.redeem_invite(data_dir, issued.token, now=NOW)
    auth.authenticate_session(data_dir, red.session_token, now=NOW + timedelta(minutes=1))

    t1 = NOW + timedelta(minutes=2)
    inv = auth.revoke_invite(data_dir, issued.invite.invite_id, actor_email="fde@corp.com",
                             actor_role="fde", reason="换人", now=t1)
    assert inv.revoked_at == t1.isoformat()
    with pytest.raises(SessionError) as exc:
        auth.authenticate_session(data_dir, red.session_token, now=t1 + timedelta(seconds=1))
    assert exc.value.code == "revoked"
    assert _actions(data_dir).count("invite_revoked") == 1
    assert _actions(data_dir).count("session_revoked") == 1

    # 重复撤销：revoked_at 不变、不重复写审计
    again = auth.revoke_invite(data_dir, issued.invite.invite_id, actor_email="fde@corp.com",
                               now=t1 + timedelta(hours=1))
    assert again.revoked_at == t1.isoformat()
    assert _actions(data_dir).count("invite_revoked") == 1
    assert _actions(data_dir).count("session_revoked") == 1


@pytest.mark.parametrize("invite_id", ["inv_doesnotexist", "../../etc/passwd", ""])
def test_revoke_unknown_invite_not_found(data_dir: Path, invite_id: str) -> None:
    with pytest.raises(InviteError) as exc:
        auth.revoke_invite(data_dir, invite_id, actor_email="fde@corp.com", now=NOW)
    assert exc.value.code == "not_found"


# ---------------------------------------------------------------- 审计

def test_audit_append_only_truncation_redaction_and_bad_lines(data_dir: Path) -> None:
    path = store.audit_path(data_dir)
    first = auth.append_audit(data_dir, action="view", engagement_id="e1", actor_email="a@b.com",
                              ip="1" * 300, user_agent="U" * 300,
                              detail={"session_token": "SECRET-RAW", "token_hash": "h",
                                      "nested": {"csrfToken": "SECRET-2"}}, now=NOW)
    # TASK-078：非法 IP → "invalid"；UA → 固定长度摘要（比旧 128 截断更严：原文一个字节都不留）
    assert first["ip"] == "invalid"
    assert first["user_agent"] == "ua:" + hashlib.sha256(("U" * 300).encode()).hexdigest()[:16]
    assert len(first["user_agent"]) <= 128
    assert _files_containing(data_dir, "U" * 32) == []
    assert _files_containing(data_dir, "1" * 32) == []
    assert first["detail"]["session_token"] == "[redacted]"
    assert first["detail"]["nested"]["csrfToken"] == "[redacted]"
    assert first["detail"]["token_hash"] == "h"
    assert _files_containing(data_dir, "SECRET-RAW") == []
    assert _files_containing(data_dir, "SECRET-2") == []

    snapshot = path.read_bytes()
    # 混入坏行与非对象行
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{not json\n[1,2]\n\n")
    auth.append_audit(data_dir, action="comment", engagement_id="e1", actor_email="a@b.com",
                      result="denied", now=NOW + timedelta(seconds=1))
    # append-only：旧内容是新内容的前缀
    assert path.read_bytes().startswith(snapshot)
    rows = auth.read_audit(data_dir)
    assert [r["action"] for r in rows] == ["view", "comment"]
    assert rows[1]["result"] == "denied"
    assert rows[0]["ts"] == NOW.isoformat()


def test_read_audit_missing_file_returns_empty(tmp_path: Path) -> None:
    assert auth.read_audit(tmp_path) == []


def test_full_flow_audit_never_contains_raw_tokens(data_dir: Path) -> None:
    issued = _issue(data_dir)
    red = auth.redeem_invite(data_dir, issued.token, ip="1.1.1.1", user_agent="UA", now=NOW)
    auth.authenticate_session(data_dir, red.session_token, now=NOW + timedelta(minutes=1))
    auth.revoke_invite(data_dir, issued.invite.invite_id, actor_email="fde@corp.com", now=NOW)
    assert _actions(data_dir) == [
        "invite_issued", "invite_redeemed", "session_created", "invite_revoked", "session_revoked",
    ]
    for raw in (issued.token, red.session_token, red.csrf_token):
        assert _files_containing(data_dir, raw) == []
