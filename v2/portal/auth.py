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

审计（TASK-078）：
- 每条记录带稳定 `event_id`（aud_<hex>）；先原子写 outbox（<data_dir>/fde/portal/audit-outbox/），
  再追加 audit.jsonl，成功后删 outbox。追加失败（OSError）⇒ 保留 outbox、不抛给业务调用方。
- `flush_pending_audits(data_dir)` 按 event_id 去重补写（幂等；崩溃窗口“已写未删”不重复）。
- ip / user_agent 一律脱敏：IPv4 → /24、IPv6 → /48、非法 → "invalid"；UA → "ua:"+sha256 前 16 位。
- HTTP 层用 `with audit_request_context(ip, ua):` 绑定请求上下文，内核审计未显式传 ip/ua 时自动取用。
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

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

# D-051 / D-054 时间口径（未设环境变量时保持 24h / 8h / 30m 基线兼容；v4.4 支持环境变量按项目场景放宽至工作日窗口）
INVITE_DEFAULT_TTL_HOURS = 24
SESSION_ABSOLUTE_DELTA = timedelta(hours=8)
SESSION_IDLE_DELTA = timedelta(minutes=30)

INVITE_TTL_ENV = "PORTAL_INVITE_DEFAULT_TTL_HOURS"
SESSION_IDLE_MINUTES_ENV = "PORTAL_SESSION_IDLE_MINUTES"
SESSION_ABSOLUTE_HOURS_ENV = "PORTAL_SESSION_ABSOLUTE_HOURS"


def effective_invite_default_ttl_hours() -> float:
    raw = str(os.environ.get(INVITE_TTL_ENV) or "").strip()
    if not raw:
        return float(INVITE_DEFAULT_TTL_HOURS)
    try:
        val = float(raw)
    except ValueError:
        return float(INVITE_DEFAULT_TTL_HOURS)
    return max(1.0, min(val, 168.0))


def effective_session_idle_delta() -> timedelta:
    raw = str(os.environ.get(SESSION_IDLE_MINUTES_ENV) or "").strip()
    if not raw:
        return SESSION_IDLE_DELTA
    try:
        val = float(raw)
    except ValueError:
        return SESSION_IDLE_DELTA
    return timedelta(minutes=max(15.0, min(val, 480.0)))


def effective_session_absolute_delta() -> timedelta:
    raw = str(os.environ.get(SESSION_ABSOLUTE_HOURS_ENV) or "").strip()
    if not raw:
        return SESSION_ABSOLUTE_DELTA
    try:
        val = float(raw)
    except ValueError:
        return SESSION_ABSOLUTE_DELTA
    return timedelta(hours=max(1.0, min(val, 24.0)))

_REDACTED = "[redacted]"
#: 脱敏后的网段前缀长度（TASK-078）
_IPV4_PREFIX = 24
_IPV6_PREFIX = 48
#: 超过这个长度的 IP 文本直接判 invalid（不交给解析器）
_IP_TEXT_MAX = 64

#: 请求级上下文 (raw_ip, raw_user_agent)；只在内存里，落盘前一定先脱敏。线程 / 请求隔离。
_REQUEST_CONTEXT: contextvars.ContextVar[tuple[str, str]] = contextvars.ContextVar(
    "portal_request_context", default=("", ""))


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


def mask_ip(value: Any) -> str:
    """IP 脱敏（TASK-078）：IPv4 → a.b.c.0/24；IPv6 → /48 网段；IPv4-mapped IPv6 按 IPv4 处理；
    空 → ""；非法非空 → "invalid"。绝不返回原值。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > _IP_TEXT_MAX:
        return "invalid"
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return "invalid"
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address):
        return str(ipaddress.IPv4Network((int(addr), _IPV4_PREFIX), strict=False))
    # int(addr) 丢掉 %scope，只留网段
    return str(ipaddress.IPv6Network((int(addr), _IPV6_PREFIX), strict=False))


def mask_user_agent(value: Any) -> str:
    """User-Agent 脱敏：空 → ""；否则 "ua:" + sha256(ua) 前 16 位十六进制（稳定、不存原文）。"""
    text = str(value or "")
    if not text.strip():
        return ""
    return "ua:" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


@contextlib.contextmanager
def audit_request_context(ip: Any = "", user_agent: Any = "") -> Iterator[None]:
    """绑定当前请求的 (ip, user_agent)；退出时还原（finally reset）。

    用法（HTTP 层）：
        with audit_request_context(handler.client_address[0], handler.headers.get("User-Agent")):
            ...  # 期间内核 append_audit 未显式传 ip/ua 时自动取用（落盘前脱敏）
    """
    token = _REQUEST_CONTEXT.set((str(ip or ""), str(user_agent or "")))
    try:
        yield
    finally:
        _REQUEST_CONTEXT.reset(token)


def _new_event_id() -> str:
    return f"aud_{secrets.token_hex(12)}"


# ---------------------------------------------------------------- 审计

def _flush_locked(data_dir: Path) -> int:
    """调用方须持有 store.LOCK + store.audit_process_lock（TASK-079：跨进程串行）。

    按 event_id 去重补写 outbox；追加 OSError 上抛且不删该 pending；
    追加后须能被 read_event_ids 读到（TASK-079：防半行拼接成坏行）才删 pending，否则保留、不计数。
    """
    pending = store.list_pending_events(data_dir)
    if not pending:
        return 0
    known = store.read_event_ids(data_dir)
    written = 0
    for path, record in pending:
        event_id = record.get("event_id") if isinstance(record, dict) else None
        if not isinstance(event_id, str) or not store.is_safe_id(event_id):
            continue  # 损坏 / 非法 pending：保留原文件，不猜、不删
        if event_id in known:
            # 崩溃窗口：audit 已写但 outbox 未删 ⇒ 只删，不重复追加
            store.remove_pending_event(path, data_dir=data_dir)
            continue
        store.append_audit_line(data_dir, record)   # OSError 上抛，pending 保留
        known = store.read_event_ids(data_dir)
        if event_id not in known:
            continue   # 写了但读不到（不可读行）：保留 pending，不谎报成功
        written += 1
        with contextlib.suppress(OSError, RuntimeError):
            store.remove_pending_event(path, data_dir=data_dir)   # 删失败也无妨：下次按 event_id 判重只删不追加
    return written


def flush_pending_audits(data_dir: Path) -> int:
    """补写 outbox 里的待写审计，返回实际追加条数（幂等：连续第二次返回 0）。

    - 已存在于 audit.jsonl（按 event_id）的 pending 只删除、不重复追加；
    - 追加失败抛 OSError 且**不删除**该 pending（由调用方决定是否忽略）；
    - TASK-079：整个“读 pending/known → append → verify → 删 pending”在 store.LOCK + 跨进程文件锁内。
    """
    data_dir = Path(data_dir)
    if not store.list_pending_events(data_dir):
        # 无 pending 快速返回：纯读路径（read_audit）不加锁、不创建 audit.lock（不在只读场景落任何文件）
        return 0
    with store.LOCK, store.audit_process_lock(data_dir):
        return _flush_locked(data_dir)   # 锁内重新列 pending / known，避免跨进程重复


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
    ip: str | None = None,
    user_agent: str | None = None,
    detail: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """追加一条审计记录（append-only），返回写入的记录（含 event_id）。

    状态机（TASK-078）：锁内构造并脱敏 → 原子写 outbox（失败才抛）→ best-effort 补写旧 pending
    → 追加 audit.jsonl：成功删 outbox；OSError ⇒ 保留 outbox、不抛（业务已落盘，审计待恢复）。
    ip / user_agent 为 None 或空时取请求上下文；无上下文为空串。
    """
    if not str(action or "").strip():
        raise PortalError("invalid", "审计 action 不能为空")
    data_dir = Path(data_dir)
    ctx_ip, ctx_ua = _REQUEST_CONTEXT.get()
    raw_ip = ip if ip else ctx_ip
    raw_ua = user_agent if user_agent else ctx_ua
    with store.LOCK, store.audit_process_lock(data_dir):   # TASK-079：锁序先 LOCK 后跨进程文件锁
        record = {
            "event_id": _new_event_id(),
            "ts": _iso(_now(now)),
            "action": str(action),
            "engagement_id": str(engagement_id or ""),
            "actor_email": str(actor_email or ""),
            "actor_role": str(actor_role or ""),
            "object_type": str(object_type or ""),
            "object_id": str(object_id or ""),
            "version": str(version or ""),
            "result": str(result or ""),
            "ip": mask_ip(raw_ip),
            "user_agent": mask_user_agent(raw_ua),
            "detail": _redact(dict(detail or {})),
        }
        # 先补旧 pending（保持时间顺序）；它的 OSError/HA 存储异常不影响本次事件进 outbox
        with contextlib.suppress(OSError, RuntimeError):
            _flush_locked(data_dir)
        pending_path = store.write_pending_event(data_dir, record)   # 这一步失败才抛
        try:
            store.append_audit_line(data_dir, record)
        except (OSError, RuntimeError):
            return record   # 审计未丢：outbox 保留，待 flush / 下次 append / read 恢复
        try:
            visible = record["event_id"] in store.read_event_ids(data_dir)
        except (OSError, RuntimeError):
            visible = False
        if not visible:
            return record   # TASK-079：追加后读不到 ⇒ 保留 outbox、不删、不抛
        with contextlib.suppress(OSError, RuntimeError):
            store.remove_pending_event(pending_path, data_dir=data_dir)
    return record


def read_audit(data_dir: Path) -> list[dict]:
    """按顺序读出全部审计；坏行 / 非对象行跳过。读前 best-effort 补写 pending（OSError 忽略）。"""
    with contextlib.suppress(OSError):
        flush_pending_audits(data_dir)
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
    ttl_hours: float | None = None,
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
    resolved_ttl = effective_invite_default_ttl_hours() if ttl_hours is None else float(ttl_hours)
    if not (resolved_ttl > 0):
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
        expires_at=_iso(ts + timedelta(hours=resolved_ttl)),
        created_at=_iso(ts),
        created_by=str(created_by or ""),
        approval_role=approval_role,
    )

    with store.portal_process_lock(data_dir):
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

    with store.portal_process_lock(data_dir):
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
        ha_repo = store._ha_repo(data_dir)
        if ha_repo is not None:
            from v2.fde.pg_repository import HaStorageError

            cur_doc, ver = ha_repo.get_document_with_version("portal_invite", invite.invite_id)
            if cur_doc is None:
                raise InviteError("not_found", "邀请不存在")
            if cur_doc.get("revoked_at"):
                raise InviteError("revoked", "邀请已撤销")
            if cur_doc.get("used_at"):
                raise InviteError("used", "邀请已使用")
            try:
                ha_repo.put_document(
                    "portal_invite",
                    invite.invite_id,
                    invite.engagement_id,
                    invite.as_dict(),
                    expected_version=ver,
                )
            except HaStorageError as exc:
                if exc.code == "version_conflict":
                    raise InviteError("used", "邀请已被并发兑换，拒绝重复使用") from None
                raise
        else:
            store.save_invite(data_dir, invite)

        session_token = _new_token()
        csrf_token = _new_token()
        abs_delta = effective_session_absolute_delta()
        idle_delta = effective_session_idle_delta()
        absolute = ts + abs_delta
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
            idle_expires_at=_iso(min(ts + idle_delta, absolute)),
            approval_role=invite.approval_role,  # TASK-063：继承邀请的审批身份
        )
        store.save_session(data_dir, session)
        from . import accounts as portal_accounts

        portal_accounts.sync_account_on_invite_redeemed(data_dir, invite=invite, now=ts)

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

    if store._ha_repo(data_dir) is None and not store.portal_root(data_dir).is_dir():
        raise SessionError("not_found", "会话不存在")
    with store.portal_process_lock(data_dir):
        session = store.find_session_by_hash(data_dir, hash_token(raw_session_token))
        if session is None:
            raise SessionError("not_found", "会话不存在")
        if session.revoked_at:
            raise SessionError("revoked", "会话已撤销")
        # 纵深防御：邀请或已激活账号被撤销时即使会话文件漏标，也视为撤销（只读，不写文件）
        invite = store.load_invite(data_dir, session.invite_id)
        if invite is not None and invite.revoked_at:
            raise SessionError("revoked", "邀请已撤销")
        from . import accounts as portal_accounts

        if portal_accounts.is_account_revoked(
            data_dir, session.engagement_id, session.email, invite_id=session.invite_id
        ):
            raise SessionError("revoked", "客户账号已撤销")
        absolute = _parse(session.absolute_expires_at)
        if ts >= absolute or ts >= _parse(session.idle_expires_at):
            raise SessionError("expired", "会话已过期")

        if touch:
            idle_delta = effective_session_idle_delta()
            ha_repo = store._ha_repo(data_dir)
            if ha_repo is not None:
                from v2.fde.pg_repository import HaStorageError

                for _attempt in range(3):
                    cur_doc, ver = ha_repo.get_document_with_version("portal_session", session.session_id)
                    if not isinstance(cur_doc, dict) or ver <= 0:
                        raise SessionError("not_found", "会话不存在")
                    fresh = Session.from_dict(cur_doc)
                    if fresh.revoked_at:
                        raise SessionError("revoked", "会话已撤销")
                    fresh.last_seen_at = _iso(ts)
                    fresh.idle_expires_at = _iso(min(ts + idle_delta, _parse(fresh.absolute_expires_at)))
                    try:
                        store.save_session(data_dir, fresh, expected_version=ver)
                        session = fresh
                        break
                    except HaStorageError as exc:
                        if exc.code == "version_conflict" and _attempt < 2:
                            continue
                        # 冲突后复查是否已被并发撤销，严禁覆盖撤销态复活会话
                        latest = ha_repo.get_document("portal_session", session.session_id)
                        if isinstance(latest, dict) and latest.get("revoked_at"):
                            raise SessionError("revoked", "会话已撤销") from None
                        break
            else:
                session.last_seen_at = _iso(ts)
                session.idle_expires_at = _iso(min(ts + idle_delta, absolute))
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
    with store.portal_process_lock(data_dir):
        ha_repo = store._ha_repo(data_dir)
        from v2.fde.pg_repository import HaStorageError

        invite = store.load_invite(data_dir, invite_id)
        if invite is None:
            raise InviteError("not_found", f"邀请不存在：{invite_id}")

        if not invite.revoked_at:
            if ha_repo is not None:
                for _attempt in range(4):
                    cur_doc, ver = ha_repo.get_document_with_version("portal_invite", invite_id)
                    if not isinstance(cur_doc, dict) or ver <= 0:
                        raise InviteError("not_found", f"邀请不存在：{invite_id}")
                    fresh_inv = Invite.from_dict(cur_doc)
                    if fresh_inv.revoked_at:
                        invite = fresh_inv
                        break
                    fresh_inv.revoked_at = _iso(ts)
                    try:
                        store.save_invite(data_dir, fresh_inv, expected_version=ver)
                        invite = fresh_inv
                        break
                    except HaStorageError as exc:
                        if exc.code == "version_conflict" and _attempt < 3:
                            continue
                        raise
            else:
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

        # 无论邀请是否本次才撤销，都把名下仍有效的会话补撤（D-053，HA 模式走 CAS 重试防与 touch 冲突）
        for session in list(store.iter_sessions(data_dir)):
            if session.invite_id != invite.invite_id or session.revoked_at:
                continue
            if ha_repo is not None:
                revoked_now = False
                for _attempt in range(4):
                    cur_s, s_ver = ha_repo.get_document_with_version("portal_session", session.session_id)
                    if not isinstance(cur_s, dict) or s_ver <= 0:
                        break
                    fresh_s = Session.from_dict(cur_s)
                    if fresh_s.revoked_at:
                        break
                    fresh_s.revoked_at = _iso(ts)
                    try:
                        store.save_session(data_dir, fresh_s, expected_version=s_ver)
                        revoked_now = True
                        break
                    except HaStorageError as exc:
                        if exc.code == "version_conflict" and _attempt < 3:
                            continue
                        raise
                if not revoked_now:
                    continue
            else:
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
        # v4.4：仅当已激活账号当前仍绑定本 invite_id 时级联撤销账号与名下会话，避免撤旧邀请误伤新邀请
        from . import accounts as portal_accounts

        portal_accounts.revoke_account(
            data_dir,
            engagement_id=invite.engagement_id,
            email=invite.email,
            actor_email=actor_email,
            actor_role=actor_role or "fde",
            reason=reason or "invite_revoked",
            invite_id=invite.invite_id,
            now=ts,
        )
    return invite


__all__ = [
    "INVITE_DEFAULT_TTL_HOURS",
    "SESSION_ABSOLUTE_DELTA",
    "SESSION_IDLE_DELTA",
    "INVITE_TTL_ENV",
    "SESSION_IDLE_MINUTES_ENV",
    "SESSION_ABSOLUTE_HOURS_ENV",
    "effective_invite_default_ttl_hours",
    "effective_session_idle_delta",
    "effective_session_absolute_delta",
    "hash_token",
    "issue_invite",
    "redeem_invite",
    "authenticate_session",
    "verify_csrf",
    "revoke_invite",
    "append_audit",
    "read_audit",
    "flush_pending_audits",
    "audit_request_context",
    "mask_ip",
    "mask_user_agent",
]
