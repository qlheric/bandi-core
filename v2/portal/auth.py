"""Client Portal v0.1 认证内核：邀请签发 / 兑换 / 会话鉴权 / CSRF / 撤销 / 审计（TASK-062）。

使用说明（调用顺序）：
    issued = issue_invite(data_dir, engagement_id="e1", email="a@b.com", name="张三",
                          role="client_reviewer", created_by="fde@corp.com")
    # issued.token 只此一次可得 → 拼成邀请链接交给客户；磁盘只存 sha256 哈希
    red = redeem_invite(data_dir, issued.token, ip="1.2.3.4", user_agent="UA")
    # red.session_token 放 HttpOnly Cookie；red.csrf_token 交前端，写操作回传
    sess = authenticate_session(data_dir, red.session_token)   # 每次请求鉴权，默认刷新空闲期
    verify_csrf(sess, csrf_from_header)                          # 写操作校验
    revoke_invite(data_dir, issued.invite.invite_id, actor_email="fde@corp.com")

所有公开函数都可注入 `now`（时区感知 datetime；naive 按 UTC 处理），测试不依赖真实时钟。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from v2.fde import store as fde_store

from . import store
from .models import (
    APPROVAL_ROLES,
    ROLES,
    Invite,
    InviteError,
    IssuedInvite,
    PortalError,
    RedeemedSession,
    Session,
    SessionError,
)

# D-051 / D-054 时间口径
INVITE_DEFAULT_TTL_HOURS = 24
SESSION_ABSOLUTE_DELTA = timedelta(hours=8)
SESSION_IDLE_DELTA = timedelta(minutes=30)

# 审计里 IP / UA 的截断长度（D-065 脱敏）
AUDIT_FIELD_MAX = 128
_REDACTED = "[redacted]"


# ---------------------------------------------------------------- 工具函数

def hash_token(raw: str) -> str:
    """sha256(raw).hexdigest()；磁盘上只存这个。"""
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def _new_token() -> str:
    """32 字节随机 → 256-bit 熵（D-053）。"""
    return secrets.token_urlsafe(32)


def _now(now: datetime | None) -> datetime:
    """统一为 UTC 时区感知时间；naive 视为 UTC。"""
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def _redact(value: Any) -> Any:
    """递归脱敏：键名含 token（不区分大小写）且不以 hash 结尾的值替换为 [redacted]。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            k = str(key).lower()
            if "token" in k and not k.endswith("hash"):
                out[str(key)] = _REDACTED
            else:
                out[str(key)] = _redact(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


# ---------------------------------------------------------------- 审计

def append_audit(
    data_dir: Path,
    *,
    action: str,
    engagement_id: str,
    actor_email: str,
    actor_role: str = "",
    object_type: str = "",
    object_id: str = "",
    version: str = "",
    result: str = "ok",
    ip: str = "",
    user_agent: str = "",
    detail: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """追加一条审计记录（append-only），返回写入的记录。"""
    if not str(action or "").strip():
        raise PortalError("invalid", "审计 action 不能为空")
    record = {
        "ts": _iso(_now(now)),
        "action": str(action),
        "engagement_id": str(engagement_id or ""),
        "actor_email": str(actor_email or ""),
        "actor_role": str(actor_role or ""),
        "object_type": str(object_type or ""),
        "object_id": str(object_id or ""),
        "version": str(version or ""),
        "result": str(result or ""),
        "ip": str(ip or "")[:AUDIT_FIELD_MAX],
        "user_agent": str(user_agent or "")[:AUDIT_FIELD_MAX],
        "detail": _redact(dict(detail or {})),
    }
    store.append_audit_line(data_dir, record)
    return record


def read_audit(data_dir: Path) -> list[dict]:
    """按顺序读出全部审计；坏行 / 非对象行跳过。"""
    rows: list[dict] = []
    for line in store.read_audit_lines(data_dir):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


# ---------------------------------------------------------------- 邀请

def issue_invite(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    name: str,
    role: str,
    created_by: str,
    ttl_hours: float = INVITE_DEFAULT_TTL_HOURS,
    approval_role: str = "",
    now: datetime | None = None,
) -> IssuedInvite:
    """签发一次性邀请；同 engagement+email 的旧未用未撤销邀请先自动撤销。

    approval_role（TASK-063，可选）："" / business / risk，兑换出的会话会继承它。
    """
    ts = _now(now)
    if role not in ROLES:
        raise InviteError("role_invalid", f"role 必须是 {ROLES} 之一")
    if approval_role not in APPROVAL_ROLES:
        raise InviteError("approval_role_invalid", f"approval_role 必须是 {APPROVAL_ROLES} 之一")
    clean_email = str(email or "").strip().lower()
    if "@" not in clean_email or clean_email.startswith("@") or clean_email.endswith("@"):
        raise InviteError("invalid", "email 格式非法")
    clean_name = str(name or "").strip()
    if not clean_name:
        raise InviteError("invalid", "name 不能为空")
    if not (ttl_hours and float(ttl_hours) > 0):
        raise InviteError("invalid", "ttl_hours 必须 > 0")
    try:
        fde_store.load_engagement(Path(data_dir), engagement_id)
    except (ValueError, TypeError) as exc:
        raise InviteError("engagement_missing", f"engagement 不存在：{engagement_id}") from exc

    token = _new_token()
    invite = Invite(
        invite_id=_new_id("inv"),
        engagement_id=engagement_id,
        email=clean_email,
        name=clean_name,
        role=role,
        token_hash=hash_token(token),
        expires_at=_iso(ts + timedelta(hours=float(ttl_hours))),
        created_at=_iso(ts),
        created_by=str(created_by or ""),
        approval_role=approval_role,
    )

    with store.LOCK:
        # 一人一链（D-053）：先撤销旧的未用、未撤销邀请
        for old in list(store.iter_invites(data_dir)):
            if (
                old.engagement_id == engagement_id
                and old.email == clean_email
                and not old.used_at
                and not old.revoked_at
            ):
                old.revoked_at = _iso(ts)
                store.save_invite(data_dir, old)
                append_audit(
                    data_dir,
                    action="invite_reissued",
                    engagement_id=engagement_id,
                    actor_email=invite.created_by,
                    actor_role="fde",
                    object_type="invite",
                    object_id=old.invite_id,
                    detail={"replaced_by": invite.invite_id, "email": clean_email},
                    now=ts,
                )
        store.save_invite(data_dir, invite)
        append_audit(
            data_dir,
            action="invite_issued",
            engagement_id=engagement_id,
            actor_email=invite.created_by,
            actor_role="fde",
            object_type="invite",
            object_id=invite.invite_id,
            detail=(
                {"email": clean_email, "role": role, "expires_at": invite.expires_at}
                # 只在非空时追加，保持 TASK-062 既有审计形状不变
                | ({"approval_role": approval_role} if approval_role else {})
            ),
            now=ts,
        )
    return IssuedInvite(invite=invite, token=token)


def redeem_invite(
    data_dir: Path,
    raw_token: str,
    *,
    ip: str = "",
    user_agent: str = "",
    now: datetime | None = None,
) -> RedeemedSession:
    """兑换邀请 → 新会话（absolute 8h / idle 30m）。邀请一次性。"""
    ts = _now(now)
    if not isinstance(raw_token, str) or not raw_token:
        raise InviteError("not_found", "邀请不存在")
    token_hash = hash_token(raw_token)

    with store.LOCK:
        invite = store.find_invite_by_hash(data_dir, token_hash)
        if invite is None:
            raise InviteError("not_found", "邀请不存在")
        if invite.revoked_at:
            raise InviteError("revoked", "邀请已撤销")
        if invite.used_at:
            raise InviteError("used", "邀请已使用")
        if ts >= _parse(invite.expires_at):
            raise InviteError("expired", "邀请已过期")
        if invite.approval_role not in APPROVAL_ROLES:
            # 磁盘数据被篡改成非法值：拒绝兑换且不标记已使用
            raise InviteError("approval_role_invalid", "邀请的 approval_role 非法")

        # 先落“已使用”，再建会话：即使后续失败也不会让同一令牌被二次兑换（fail-closed）
        invite.used_at = _iso(ts)
        store.save_invite(data_dir, invite)

        session_token = _new_token()
        csrf_token = _new_token()
        absolute = ts + SESSION_ABSOLUTE_DELTA
        session = Session(
            session_id=_new_id("ses"),
            invite_id=invite.invite_id,
            engagement_id=invite.engagement_id,
            email=invite.email,
            name=invite.name,
            role=invite.role,
            token_hash=hash_token(session_token),
            csrf_token_hash=hash_token(csrf_token),
            created_at=_iso(ts),
            last_seen_at=_iso(ts),
            absolute_expires_at=_iso(absolute),
            idle_expires_at=_iso(min(ts + SESSION_IDLE_DELTA, absolute)),
            approval_role=invite.approval_role,  # TASK-063：继承邀请的审批身份
        )
        store.save_session(data_dir, session)

        common = dict(
            engagement_id=invite.engagement_id,
            actor_email=invite.email,
            actor_role=invite.role,
            ip=ip,
            user_agent=user_agent,
            now=ts,
        )
        append_audit(data_dir, action="invite_redeemed", object_type="invite",
                     object_id=invite.invite_id, **common)
        append_audit(data_dir, action="session_created", object_type="session",
                     object_id=session.session_id,
                     detail={"absolute_expires_at": session.absolute_expires_at}, **common)
    return RedeemedSession(session=session, session_token=session_token, csrf_token=csrf_token)


# ---------------------------------------------------------------- 会话

def authenticate_session(
    data_dir: Path,
    raw_session_token: str,
    *,
    now: datetime | None = None,
    touch: bool = True,
) -> Session:
    """校验会话；无效时抛 SessionError 且不改任何文件；有效且 touch=True 时刷新空闲期。"""
    ts = _now(now)
    if not isinstance(raw_session_token, str) or not raw_session_token:
        raise SessionError("not_found", "会话不存在")

    with store.LOCK:
        session = store.find_session_by_hash(data_dir, hash_token(raw_session_token))
        if session is None:
            raise SessionError("not_found", "会话不存在")
        if session.revoked_at:
            raise SessionError("revoked", "会话已撤销")
        # 纵深防御：邀请被撤销时即使会话文件漏标，也视为撤销（只读，不写文件）
        invite = store.load_invite(data_dir, session.invite_id)
        if invite is not None and invite.revoked_at:
            raise SessionError("revoked", "邀请已撤销")
        absolute = _parse(session.absolute_expires_at)
        if ts >= absolute or ts >= _parse(session.idle_expires_at):
            raise SessionError("expired", "会话已过期")

        if touch:
            session.last_seen_at = _iso(ts)
            session.idle_expires_at = _iso(min(ts + SESSION_IDLE_DELTA, absolute))
            store.save_session(data_dir, session)
    return session


def verify_csrf(session: Session, raw_csrf: str) -> bool:
    """常量时间比较 sha256(raw_csrf) 与会话里存的哈希。"""
    if not isinstance(raw_csrf, str) or not raw_csrf or not session.csrf_token_hash:
        return False
    return hmac.compare_digest(hash_token(raw_csrf), session.csrf_token_hash)


# ---------------------------------------------------------------- 撤销

def revoke_invite(
    data_dir: Path,
    invite_id: str,
    *,
    actor_email: str,
    actor_role: str = "",
    reason: str = "",
    now: datetime | None = None,
) -> Invite:
    """撤销邀请及其全部未撤销会话；幂等（已撤销不改 revoked_at、不重复写 invite_revoked）。"""
    ts = _now(now)
    with store.LOCK:
        invite = store.load_invite(data_dir, invite_id)
        if invite is None:
            raise InviteError("not_found", f"邀请不存在：{invite_id}")

        if not invite.revoked_at:
            invite.revoked_at = _iso(ts)
            store.save_invite(data_dir, invite)
            append_audit(
                data_dir,
                action="invite_revoked",
                engagement_id=invite.engagement_id,
                actor_email=actor_email,
                actor_role=actor_role,
                object_type="invite",
                object_id=invite.invite_id,
                detail={"reason": reason} if reason else None,
                now=ts,
            )

        # 无论邀请是否本次才撤销，都把名下仍有效的会话补撤（D-053）
        for session in list(store.iter_sessions(data_dir)):
            if session.invite_id != invite.invite_id or session.revoked_at:
                continue
            session.revoked_at = _iso(ts)
            store.save_session(data_dir, session)
            append_audit(
                data_dir,
                action="session_revoked",
                engagement_id=session.engagement_id,
                actor_email=actor_email,
                actor_role=actor_role,
                object_type="session",
                object_id=session.session_id,
                detail={"invite_id": invite.invite_id, "reason": reason} if reason
                else {"invite_id": invite.invite_id},
                now=ts,
            )
    return invite


__all__ = [
    "INVITE_DEFAULT_TTL_HOURS",
    "SESSION_ABSOLUTE_DELTA",
    "SESSION_IDLE_DELTA",
    "hash_token",
    "issue_invite",
    "redeem_invite",
    "authenticate_session",
    "verify_csrf",
    "revoke_invite",
    "append_audit",
    "read_audit",
]
