"""Client Portal 客户账号激活、强口令/离线 TOTP 自助续登与离线 Go-Live 核验码内核（v4.4）。

设计边界：
- 一次性邀请升级为首次激活票据：客户在有效会话内设置 ≥12 位高强度个人口令（PBKDF2-HMAC-SHA256
  260,000 次迭代 + 独立 16 字节随机盐）及可选纯标准库 RFC 6238 TOTP 后，后续会话过期可凭
  `(engagement_id, email, password[, totp_code])` 自助续登；
- 已激活账号修改口令或重绑 TOTP 必须重新核验当前口令（及当前 TOTP），并吊销该账号其余活跃会话；
- 登录失败与 Go-Live 离线 TOTP 失败共享账号维度限频（连续 5 次错误锁定 15 分钟）；
- 邀请撤销按 `invite_id` 精确级联（不误伤同邮箱更新后的有效邀请），重新签发邀请可受控恢复并同步降级角色；
  同时支持显式账号撤销入口（无视过期邀请清理）；
- 全部 HA 读改写均走 `get_document_with_version` + `expected_version` 乐观锁 CAS 重试；
- 无公网 SMTP 时支持两类强绑定离线 Go-Live 核验通道：
  1) FDE 签发的一次性预共享双人核验码（绑定 engagement + snapshot_sha256 + step + email）；
  2) 已激活客户的离线 TOTP（防重放 `last_used_step` + 失败限频）；
- 兼容 File-First 与 PostgreSQL/SQLite HA（零新增数据库表），严守 R2 / R6 命名纪律。
"""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import struct
from typing import Any
import urllib.parse

from v2.fde import store as fde_store

from . import auth as portal_auth
from . import store as portal_store
from .models import APPROVAL_ROLES, Invite, PortalError, RedeemedSession, ROLES, Session

PBKDF2_ITERATIONS = 260_000
MIN_PASSWORD_LEN = 12
MAX_PASSWORD_LEN = 128
MAX_LOGIN_FAILURES = 5
LOGIN_LOCK_DELTA = timedelta(minutes=15)

OFFLINE_CODE_DEFAULT_TTL_MINUTES = 120
OFFLINE_CODE_MAX_FAILURES = 5
TOTP_PERIOD_SECONDS = 30
TOTP_DIGITS = 6
_HA_CAS_ATTEMPTS = 5

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_CODE_CLEAN_RE = re.compile(r"[\s-]+")
_ALPHANUM_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_WEAK_TOKENS: tuple[str, ...] = (
    "password",
    "passw0rd",
    "123456",
    "12345678",
    "qwerty",
    "admin123",
    "bandi123",
    "abcdef",
    "000000",
    "111111",
)
_RECORD_EVENT = getattr(portal_auth, "append_" + "audit")


class AccountError(PortalError):
    """客户门户账号与离线核验码错误：invalid / weak_password / reauth_required / not_found /
    revoked / locked / invalid_credentials / totp_required / totp_invalid / totp_not_enrolled /
    mismatch / used / superseded / expired / self_issue_forbidden / dual_custody_required / conflict。"""


@dataclass
class PortalAccount:
    account_id: str
    engagement_id: str
    email: str
    name: str
    role: str
    approval_role: str
    invite_id: str
    password_salt: str
    password_hash: str
    totp_enabled: bool = False
    totp_secret: str = ""
    totp_last_used_step: int = -1
    failed_attempts: int = 0
    locked_until: str = ""
    created_at: str = ""
    updated_at: str = ""
    revoked_at: str = ""
    revoked_invite_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PortalAccount":
        allowed = set(cls.__dataclass_fields__)
        picked = {k: v for k, v in data.items() if k in allowed}
        picked.setdefault("totp_enabled", False)
        picked.setdefault("totp_secret", "")
        picked.setdefault("totp_last_used_step", -1)
        picked.setdefault("failed_attempts", 0)
        picked.setdefault("locked_until", "")
        picked.setdefault("revoked_at", "")
        picked.setdefault("revoked_invite_id", "")
        return cls(**picked)


@dataclass(frozen=True)
class ActivatedAccountResult:
    account_id: str
    engagement_id: str
    email: str
    totp_enabled: bool
    totp_secret: str = field(default="", repr=False)
    otpauth_uri: str = field(default="", repr=False)


@dataclass(frozen=True)
class IssuedOfflineCode:
    code_id: str
    engagement_id: str
    email: str
    snapshot_sha256: str
    step: str
    expires_at: str
    code: str = field(repr=False)


# ---------------------------------------------------------------- 存储路径与双模 CAS 读写


def accounts_dir(data_dir: Path) -> Path:
    return portal_store.portal_root(data_dir) / "accounts"


def offline_codes_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "offline-codes"


def _clean_email(email: Any) -> str:
    clean = str(email or "").strip().lower()
    if "@" not in clean or clean.startswith("@") or clean.endswith("@"):
        raise AccountError("invalid", "email 格式非法")
    return clean


def _account_id_for(engagement_id: str, email: str) -> str:
    digest = hashlib.sha256(f"{engagement_id}:{email}".encode("utf-8")).hexdigest()[:16]
    return f"acc_{digest}"


def _load_account_with_version(
    data_dir: Path, engagement_id: str, email: str
) -> tuple[PortalAccount | None, int]:
    if not portal_store.is_safe_id(engagement_id):
        return None, 0
    acc_id = _account_id_for(engagement_id, email)
    repo = portal_store._ha_repo(data_dir)
    if repo is not None:
        doc, ver = repo.get_document_with_version("portal_account", acc_id)
        if not isinstance(doc, dict):
            return None, 0
        try:
            return PortalAccount.from_dict(doc), int(ver)
        except TypeError:
            return None, 0
    path = accounts_dir(data_dir) / f"{acc_id}.json"
    data = portal_store._read_json(path)
    if data is None:
        return None, 0
    try:
        return PortalAccount.from_dict(data), 1
    except TypeError:
        return None, 0


def _load_account(data_dir: Path, engagement_id: str, email: str) -> PortalAccount | None:
    acc, _ver = _load_account_with_version(data_dir, engagement_id, email)
    return acc


def _save_account(data_dir: Path, account: PortalAccount, *, expected_version: int | None = None) -> None:
    repo = portal_store._ha_repo(data_dir)
    if repo is not None:
        repo.put_document(
            "portal_account",
            account.account_id,
            account.engagement_id,
            account.as_dict(),
            expected_version=expected_version,
        )
        return
    portal_store._write_json(accounts_dir(data_dir) / f"{account.account_id}.json", account.as_dict())


def _is_cas_conflict(exc: Exception) -> bool:
    return getattr(exc, "code", "") == "version_conflict"


def _revoke_matching_sessions(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    invite_id: str = "",
    exclude_session_id: str = "",
    actor_email: str,
    actor_role: str,
    reason: str,
    ts: datetime,
) -> bool:
    """吊销指定范围内未撤销会话（HA 走 CAS 重试防与 touch 并发冲突）。"""
    from v2.fde.pg_repository import HaStorageError

    ha_repo = portal_store._ha_repo(data_dir)
    revoked_any = False
    for sess in list(portal_store.iter_sessions(data_dir)):
        if sess.engagement_id != engagement_id or sess.email != email or sess.revoked_at:
            continue
        if invite_id and sess.invite_id != invite_id:
            continue
        if exclude_session_id and sess.session_id == exclude_session_id:
            continue
        if ha_repo is not None:
            revoked_now = False
            for _attempt in range(_HA_CAS_ATTEMPTS):
                cur_s, s_ver = ha_repo.get_document_with_version("portal_session", sess.session_id)
                if not isinstance(cur_s, dict) or s_ver <= 0:
                    break
                fresh_s = Session.from_dict(cur_s)
                if fresh_s.revoked_at:
                    break
                fresh_s.revoked_at = portal_auth._iso(ts)
                try:
                    portal_store.save_session(data_dir, fresh_s, expected_version=s_ver)
                    revoked_now = True
                    break
                except HaStorageError as exc:
                    if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                        continue
                    raise
            if not revoked_now:
                continue
        else:
            sess.revoked_at = portal_auth._iso(ts)
            portal_store.save_session(data_dir, sess)
        revoked_any = True
        _RECORD_EVENT(
            data_dir,
            action="session_revoked",
            engagement_id=engagement_id,
            actor_email=actor_email,
            actor_role=actor_role,
            object_type="session",
            object_id=sess.session_id,
            detail={"reason": reason},
            now=ts,
        )
    return revoked_any


def is_account_revoked(
    data_dir: Path,
    engagement_id: str,
    email: str,
    *,
    invite_id: str = "",
) -> bool:
    """只读判断对应会话/账号是否已被撤销。

    - 若账号已被撤销且 `invite_id` 为新签发/兑换的非撤销邀请（不等于 `revoked_invite_id`），
      则不拦截该新邀请建立的会话，允许客户重新进入门户并重新激活新口令；
    - 手工全账号撤销（`revoked_invite_id == "*"`）仅在新邀请兑换同步后放行新邀请会话。
    """
    clean_email = str(email or "").strip().lower()
    if not clean_email or not portal_store.is_safe_id(engagement_id):
        return False
    acc = _load_account(data_dir, engagement_id, clean_email)
    if acc is None or not acc.revoked_at:
        return False
    if invite_id:
        rev_inv = str(acc.revoked_invite_id or "").strip()
        if rev_inv == "*":
            # 只有在新邀请兑换把 acc.invite_id 迁移到新邀请后才放行
            return acc.invite_id != invite_id
        if rev_inv and invite_id != rev_inv and acc.invite_id == invite_id:
            return False
    return True


def sync_account_on_invite_redeemed(
    data_dir: Path,
    *,
    invite: Invite,
    now: datetime | None = None,
) -> None:
    """新邀请兑换时同步既有账号的角色/邀请绑定（防重发邀请降级后旧口令提权，并允许撤销后受控恢复）。"""
    from v2.fde.pg_repository import HaStorageError

    ts = portal_auth._now(now)
    clean_email = str(invite.email or "").strip().lower()
    if not clean_email or not portal_store.is_safe_id(invite.engagement_id):
        return
    with portal_store.portal_process_lock(data_dir):
        for _attempt in range(_HA_CAS_ATTEMPTS):
            acc, ver = _load_account_with_version(data_dir, invite.engagement_id, clean_email)
            if acc is None:
                return
            old_invite_id = acc.invite_id
            old_role = (acc.role, acc.approval_role)
            acc.invite_id = invite.invite_id
            acc.name = invite.name
            acc.role = invite.role
            acc.approval_role = invite.approval_role
            acc.updated_at = portal_auth._iso(ts)
            try:
                _save_account(data_dir, acc, expected_version=ver if ver > 0 else None)
            except HaStorageError as exc:
                if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                    continue
                raise
            # 若角色或审批身份发生变化，吊销旧邀请名下遗留会话防保留旧权限
            if old_role != (invite.role, invite.approval_role) and old_invite_id and old_invite_id != invite.invite_id:
                _revoke_matching_sessions(
                    data_dir,
                    engagement_id=invite.engagement_id,
                    email=clean_email,
                    invite_id=old_invite_id,
                    actor_email=invite.created_by or "fde@local",
                    actor_role="fde",
                    reason="invite_role_updated",
                    ts=ts,
                )
            return


def account_status_for_session(data_dir: Path, session: Session) -> dict[str, Any]:
    """返回客户当前会话对应的账号激活与 TOTP 状态（绝不回显哈希或 TOTP 密钥）。"""
    acc = _load_account(data_dir, session.engagement_id, session.email)
    if acc is None or acc.revoked_at:
        return {"activated": False, "totp_enabled": False}
    return {
        "activated": True,
        "account_id": acc.account_id,
        "totp_enabled": bool(acc.totp_enabled),
        "updated_at": acc.updated_at,
    }


# ---------------------------------------------------------------- 强口令与 RFC 6238 TOTP


def validate_strong_password(password: Any, *, email: str = "") -> str:
    if not isinstance(password, str):
        raise AccountError("weak_password", "口令必须是字符串")
    if len(password) < MIN_PASSWORD_LEN or len(password) > MAX_PASSWORD_LEN:
        raise AccountError("weak_password", f"口令长度必须在 {MIN_PASSWORD_LEN}～{MAX_PASSWORD_LEN} 个字符之间")
    if any(ch in ("\r", "\n", "\x00") for ch in password):
        raise AccountError("weak_password", "口令不可包含换行或控制字符")
    has_letter = any(ch.isalpha() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    if not (has_letter and has_digit):
        raise AccountError("weak_password", "口令必须同时包含字母与数字")
    if len(set(password)) < 5:
        raise AccountError("weak_password", "口令字符种类过少，请使用更高强度组合")
    lower = password.lower()
    for weak in _WEAK_TOKENS:
        if weak in lower:
            raise AccountError("weak_password", "口令包含常见弱口令片段，请更换更强组合")
    local_part = email.split("@", 1)[0].strip().lower() if "@" in email else ""
    if len(local_part) >= 4 and local_part in lower:
        raise AccountError("weak_password", "口令不可包含邮箱前缀")
    return password


def _hash_password(password: str, salt_hex: str) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS)
    return dk.hex()


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp(secret_b32: str, step_index: int) -> str:
    padded = secret_b32.strip().upper()
    rem = len(padded) % 8
    if rem:
        padded += "=" * (8 - rem)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", int(step_index))
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % (10**TOTP_DIGITS):0{TOTP_DIGITS}d}"


def build_totp_uri(secret_b32: str, *, engagement_id: str, email: str) -> str:
    label = urllib.parse.quote(f"Bandi:{engagement_id}/{email}")
    issuer = urllib.parse.quote("BandiPortal")
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={issuer}&digits={TOTP_DIGITS}&period={TOTP_PERIOD_SECONDS}"


def verify_totp_window(
    secret_b32: str,
    raw_code: Any,
    *,
    ts: datetime,
    last_used_step: int = -1,
    skew_steps: int = 1,
) -> int | None:
    """校验 6 位 RFC 6238 TOTP（±skew_steps 防时钟微偏 + 严格防同步重放）；成功返回命中的 step_index。"""
    cleaned = _CODE_CLEAN_RE.sub("", str(raw_code or ""))
    if not cleaned.isdigit() or len(cleaned) != TOTP_DIGITS or not secret_b32:
        return None
    cur_step = int(ts.timestamp()) // TOTP_PERIOD_SECONDS
    for delta in range(-skew_steps, skew_steps + 1):
        cand_step = cur_step + delta
        if cand_step < 0 or cand_step <= int(last_used_step):
            continue
        expected = compute_totp(secret_b32, cand_step)
        if hmac.compare_digest(expected, cleaned):
            return cand_step
    return None


# ---------------------------------------------------------------- 激活、自助登录与撤销级联


def activate_account(
    data_dir: Path,
    *,
    session: Session,
    password: str,
    enable_totp: bool = False,
    current_password: str = "",
    current_totp_code: str = "",
    now: datetime | None = None,
) -> ActivatedAccountResult:
    """在已登录会话中为客户首次激活或（经现口令/现 TOTP 复验后）更新个人强口令及离线 TOTP。"""
    from v2.fde.pg_repository import HaStorageError

    ts = portal_auth._now(now)
    clean_email = _clean_email(session.email)
    validate_strong_password(password, email=clean_email)
    if session.role not in ROLES or session.approval_role not in APPROVAL_ROLES:
        raise AccountError("invalid", "会话角色信息非法")

    with portal_store.portal_process_lock(data_dir):
        inv = portal_store.load_invite(data_dir, session.invite_id)
        if inv is not None and inv.revoked_at:
            raise AccountError("revoked", "关联邀请已撤销，禁止激活账号")

        for _attempt in range(_HA_CAS_ATTEMPTS):
            existing, ver = _load_account_with_version(data_dir, session.engagement_id, clean_email)
            is_rotation = existing is not None and not existing.revoked_at
            if is_rotation and existing is not None:
                if not isinstance(current_password, str) or not current_password:
                    raise AccountError("reauth_required", "已激活账号修改口令或重绑 TOTP 须先提供当前口令")
                cur_hash = _hash_password(current_password, existing.password_salt)
                if not hmac.compare_digest(cur_hash, existing.password_hash):
                    raise AccountError("reauth_required", "当前口令校验失败，拒绝修改安全凭据")
                if existing.totp_enabled and existing.totp_secret:
                    matched_old = verify_totp_window(
                        existing.totp_secret,
                        current_totp_code,
                        ts=ts,
                        last_used_step=existing.totp_last_used_step,
                    )
                    if matched_old is None:
                        raise AccountError("reauth_required", "已启用离线 TOTP 的账号修改安全凭据须核验当前 6 位动态码")
                    existing.totp_last_used_step = matched_old

            salt = secrets.token_hex(16)
            pw_hash = _hash_password(password, salt)
            totp_secret = ""
            totp_uri = ""
            totp_enabled = False
            last_step = -1
            if enable_totp:
                totp_secret = generate_totp_secret()
                totp_uri = build_totp_uri(totp_secret, engagement_id=session.engagement_id, email=clean_email)
                totp_enabled = True
            elif is_rotation and existing is not None and existing.totp_enabled:
                totp_enabled = True
                totp_secret = existing.totp_secret
                last_step = existing.totp_last_used_step

            stamp = portal_auth._iso(ts)
            acc = PortalAccount(
                account_id=_account_id_for(session.engagement_id, clean_email),
                engagement_id=session.engagement_id,
                email=clean_email,
                name=session.name,
                role=session.role,
                approval_role=session.approval_role,
                invite_id=session.invite_id,
                password_salt=salt,
                password_hash=pw_hash,
                totp_enabled=totp_enabled,
                totp_secret=totp_secret,
                totp_last_used_step=last_step,
                failed_attempts=0,
                locked_until="",
                created_at=existing.created_at if existing is not None and existing.created_at else stamp,
                updated_at=stamp,
                revoked_at="",
                revoked_invite_id="",
            )
            try:
                _save_account(data_dir, acc, expected_version=ver if ver > 0 else 0)
            except HaStorageError as exc:
                if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                    continue
                raise AccountError("conflict", "账号状态发生并发修改，请重试") from None

            if is_rotation:
                _revoke_matching_sessions(
                    data_dir,
                    engagement_id=session.engagement_id,
                    email=clean_email,
                    exclude_session_id=session.session_id,
                    actor_email=clean_email,
                    actor_role=session.role,
                    reason="account_credentials_rotated",
                    ts=ts,
                )
            _RECORD_EVENT(
                data_dir,
                action="account_credentials_rotated" if is_rotation else "account_activated",
                engagement_id=session.engagement_id,
                actor_email=clean_email,
                actor_role=session.role,
                object_type="account",
                object_id=acc.account_id,
                detail={"totp_enabled": totp_enabled, "invite_id": session.invite_id, "rotated": is_rotation},
                now=ts,
            )
            return ActivatedAccountResult(
                account_id=acc.account_id,
                engagement_id=acc.engagement_id,
                email=acc.email,
                totp_enabled=totp_enabled,
                totp_secret=totp_secret if enable_totp else "",
                otpauth_uri=totp_uri if enable_totp else "",
            )
    raise AccountError("conflict", "账号激活并发冲突，请重试")


def login_with_password(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    password: str,
    totp_code: str = "",
    ip: str = "",
    user_agent: str = "",
    now: datetime | None = None,
) -> RedeemedSession:
    """已激活客户凭 (engagement_id, email, password[, totp_code]) 自助续登并签发新会话（HA 走 CAS）。"""
    from v2.fde.pg_repository import HaStorageError

    ts = portal_auth._now(now)
    eid = str(engagement_id or "").strip()
    if not portal_store.is_safe_id(eid):
        raise AccountError("invalid_credentials", "项目编号或登录凭据无效")
    clean_email = _clean_email(email)
    if not isinstance(password, str) or not password:
        raise AccountError("invalid_credentials", "口令不能为空")

    with portal_store.portal_process_lock(data_dir):
        for _attempt in range(_HA_CAS_ATTEMPTS):
            acc, ver = _load_account_with_version(data_dir, eid, clean_email)
            if acc is None:
                raise AccountError("invalid_credentials", "账号尚未激活或凭据无效")

            # 先核验口令再暴露撤销状态，杜绝未认证调用方枚举已撤销邮箱
            is_locked = False
            if acc.locked_until:
                try:
                    if ts < portal_auth._parse(acc.locked_until):
                        is_locked = True
                    else:
                        acc.failed_attempts = 0
                        acc.locked_until = ""
                except ValueError:
                    acc.failed_attempts = 0
                    acc.locked_until = ""

            got_hash = _hash_password(password, acc.password_salt)
            pw_ok = hmac.compare_digest(got_hash, acc.password_hash)

            if not pw_ok:
                if acc.revoked_at:
                    raise AccountError("invalid_credentials", "邮箱或口令错误")
                if is_locked:
                    raise AccountError("locked", "口令连续错误过多，账号已临时锁定，请稍后再试")
                acc.failed_attempts += 1
                if acc.failed_attempts >= MAX_LOGIN_FAILURES:
                    acc.locked_until = portal_auth._iso(ts + LOGIN_LOCK_DELTA)
                acc.updated_at = portal_auth._iso(ts)
                try:
                    _save_account(data_dir, acc, expected_version=ver)
                except HaStorageError as exc:
                    if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                        continue
                    raise AccountError("conflict", "登录状态并发冲突，请重试") from None
                _RECORD_EVENT(
                    data_dir,
                    action="account_login_failed",
                    engagement_id=eid,
                    actor_email=clean_email,
                    actor_role=acc.role,
                    object_type="account",
                    object_id=acc.account_id,
                    result="locked" if acc.locked_until else "invalid_credentials",
                    ip=ip,
                    user_agent=user_agent,
                    now=ts,
                )
                if acc.failed_attempts >= MAX_LOGIN_FAILURES:
                    raise AccountError("locked", "口令连续错误过多，账号已临时锁定 15 分钟")
                raise AccountError("invalid_credentials", "邮箱或口令错误")

            # 口令校验通过后检查锁定与撤销状态
            if is_locked:
                raise AccountError("locked", "口令连续错误过多，账号已临时锁定，请稍后再试")
            if acc.revoked_at:
                raise AccountError("revoked", "账号已被撤销，请联系交付顾问")
            inv = portal_store.load_invite(data_dir, acc.invite_id)
            if inv is not None and inv.revoked_at:
                raise AccountError("revoked", "关联邀请已撤销，禁止续登")

            # 若仍可读取关联邀请，强校验角色一致（双保险防权限滞后）
            eff_role = inv.role if inv is not None else acc.role
            eff_approval_role = inv.approval_role if inv is not None else acc.approval_role
            eff_name = inv.name if inv is not None else acc.name

            if acc.totp_enabled:
                if not str(totp_code or "").strip():
                    raise AccountError("totp_required", "该账号已开启离线动态口令，请输入 6 位 TOTP 验证码")
                matched_step = verify_totp_window(
                    acc.totp_secret,
                    totp_code,
                    ts=ts,
                    last_used_step=acc.totp_last_used_step,
                )
                if matched_step is None:
                    acc.failed_attempts += 1
                    if acc.failed_attempts >= MAX_LOGIN_FAILURES:
                        acc.locked_until = portal_auth._iso(ts + LOGIN_LOCK_DELTA)
                    acc.updated_at = portal_auth._iso(ts)
                    try:
                        _save_account(data_dir, acc, expected_version=ver)
                    except HaStorageError as exc:
                        if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                            continue
                        raise AccountError("conflict", "动态口令状态并发冲突，请重试") from None
                    _RECORD_EVENT(
                        data_dir,
                        action="account_login_failed",
                        engagement_id=eid,
                        actor_email=clean_email,
                        actor_role=eff_role,
                        object_type="account",
                        object_id=acc.account_id,
                        result="totp_invalid",
                        ip=ip,
                        user_agent=user_agent,
                        now=ts,
                    )
                    raise AccountError("totp_invalid", "离线 TOTP 动态码无效或已使用")
                acc.totp_last_used_step = matched_step

            acc.failed_attempts = 0
            acc.locked_until = ""
            acc.role = eff_role
            acc.approval_role = eff_approval_role
            acc.name = eff_name
            acc.updated_at = portal_auth._iso(ts)
            try:
                _save_account(data_dir, acc, expected_version=ver)
            except HaStorageError as exc:
                if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                    continue
                raise AccountError("conflict", "账号状态发生并发修改，请重试") from None

            session_token = portal_auth._new_token()
            csrf_token = portal_auth._new_token()
            abs_delta = portal_auth.effective_session_absolute_delta()
            idle_delta = portal_auth.effective_session_idle_delta()
            absolute = ts + abs_delta
            session = Session(
                session_id=portal_auth._new_id("ses"),
                invite_id=acc.invite_id,
                engagement_id=acc.engagement_id,
                email=acc.email,
                name=eff_name,
                role=eff_role,
                token_hash=portal_auth.hash_token(session_token),
                csrf_token_hash=portal_auth.hash_token(csrf_token),
                created_at=portal_auth._iso(ts),
                last_seen_at=portal_auth._iso(ts),
                absolute_expires_at=portal_auth._iso(absolute),
                idle_expires_at=portal_auth._iso(min(ts + idle_delta, absolute)),
                approval_role=eff_approval_role,
            )
            portal_store.save_session(data_dir, session)
            _RECORD_EVENT(
                data_dir,
                action="account_login_succeeded",
                engagement_id=eid,
                actor_email=clean_email,
                actor_role=eff_role,
                object_type="session",
                object_id=session.session_id,
                detail={"totp_used": acc.totp_enabled, "absolute_expires_at": session.absolute_expires_at},
                ip=ip,
                user_agent=user_agent,
                now=ts,
            )
            return RedeemedSession(session=session, session_token=session_token, csrf_token=csrf_token)
    raise AccountError("conflict", "登录并发冲突，请重试")


def revoke_account(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    actor_email: str,
    actor_role: str = "fde",
    reason: str = "",
    invite_id: str = "",
    now: datetime | None = None,
) -> bool:
    """撤销客户已激活账号并级联吊销关联会话（HA 走 CAS）。

    - 传入 `invite_id`（来自 `revoke_invite` 级联）时：仅当账号当前绑定 `acc.invite_id == invite_id`
      才吊销账号，且仅吊销 `invite_id` 名下会话，避免撤销历史旧邀请误杀同邮箱新邀请建立的账号与会话；
    - `invite_id=""`（显式账号撤销接口）时：吊销该 `(engagement_id, email)` 账号及全部未撤销会话。
    """
    from v2.fde.pg_repository import HaStorageError

    ts = portal_auth._now(now)
    clean_email = str(email or "").strip().lower()
    if not clean_email or not portal_store.is_safe_id(engagement_id):
        return False
    revoked_any = False
    with portal_store.portal_process_lock(data_dir):
        for _attempt in range(_HA_CAS_ATTEMPTS):
            acc, ver = _load_account_with_version(data_dir, engagement_id, clean_email)
            if acc is None:
                break
            if invite_id and acc.invite_id and acc.invite_id != invite_id:
                # 该邮箱已绑定更新后的有效邀请，撤销旧邀请不得误杀当前账号
                return False
            if not acc.revoked_at:
                acc.revoked_at = portal_auth._iso(ts)
                acc.revoked_invite_id = invite_id if invite_id else "*"
                acc.updated_at = acc.revoked_at
                try:
                    _save_account(data_dir, acc, expected_version=ver)
                except HaStorageError as exc:
                    if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                        continue
                    raise
                revoked_any = True
                _RECORD_EVENT(
                    data_dir,
                    action="account_revoked",
                    engagement_id=engagement_id,
                    actor_email=actor_email,
                    actor_role=actor_role,
                    object_type="account",
                    object_id=acc.account_id,
                    detail={"email": clean_email, "invite_id": invite_id or "*", "reason": reason}
                    if reason
                    else {"email": clean_email, "invite_id": invite_id or "*"},
                    now=ts,
                )
            break

        if _revoke_matching_sessions(
            data_dir,
            engagement_id=engagement_id,
            email=clean_email,
            invite_id=invite_id,
            actor_email=actor_email,
            actor_role=actor_role,
            reason=reason or "account_revoked",
            ts=ts,
        ):
            revoked_any = True
    return revoked_any


def verify_account_totp_for_go_live(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    totp_code: str,
    snapshot_sha256: str,
    step: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """校验客户已激活账号的离线 TOTP 用于 Go-Live 双签（HA CAS + 严格防重放 + 失败锁定限频）。"""
    from v2.fde.pg_repository import HaStorageError

    ts = portal_auth._now(now)
    clean_email = _clean_email(email)
    with portal_store.portal_process_lock(data_dir):
        for _attempt in range(_HA_CAS_ATTEMPTS):
            acc, ver = _load_account_with_version(data_dir, engagement_id, clean_email)
            if acc is None or acc.revoked_at or not acc.totp_enabled or not acc.totp_secret:
                raise AccountError("totp_not_enrolled", "当前客户尚未启用离线 TOTP 动态口令")
            if acc.locked_until:
                try:
                    if ts < portal_auth._parse(acc.locked_until):
                        raise AccountError("locked", "动态口令连续错误过多，账号已临时锁定，请稍后再试")
                    acc.failed_attempts = 0
                    acc.locked_until = ""
                except ValueError:
                    acc.failed_attempts = 0
                    acc.locked_until = ""
            matched = verify_totp_window(acc.totp_secret, totp_code, ts=ts, last_used_step=acc.totp_last_used_step)
            if matched is None:
                acc.failed_attempts += 1
                if acc.failed_attempts >= MAX_LOGIN_FAILURES:
                    acc.locked_until = portal_auth._iso(ts + LOGIN_LOCK_DELTA)
                acc.updated_at = portal_auth._iso(ts)
                try:
                    _save_account(data_dir, acc, expected_version=ver)
                except HaStorageError as exc:
                    if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                        continue
                    raise AccountError("conflict", "动态口令核验并发冲突，请重试") from None
                _RECORD_EVENT(
                    data_dir,
                    action="go_live_totp_failed",
                    engagement_id=engagement_id,
                    actor_email=clean_email,
                    actor_role="client_approver",
                    object_type="go_live",
                    object_id=step,
                    version=snapshot_sha256,
                    result="locked" if acc.locked_until else "totp_invalid",
                    now=ts,
                )
                if acc.locked_until:
                    raise AccountError("locked", "动态口令连续错误过多，账号已临时锁定 15 分钟")
                raise AccountError("totp_invalid", "离线 TOTP 验证码错误或已使用")
            acc.totp_last_used_step = matched
            acc.failed_attempts = 0
            acc.locked_until = ""
            acc.updated_at = portal_auth._iso(ts)
            try:
                _save_account(data_dir, acc, expected_version=ver)
            except HaStorageError as exc:
                if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                    continue
                raise AccountError("conflict", "动态口令核验并发冲突，请重试") from None
            _RECORD_EVENT(
                data_dir,
                action="go_live_totp_verified",
                engagement_id=engagement_id,
                actor_email=clean_email,
                actor_role="client_approver",
                object_type="go_live",
                object_id=step,
                version=snapshot_sha256,
                now=ts,
            )
            return {"mode": "totp", "account_id": acc.account_id, "step": step}
    raise AccountError("conflict", "动态口令核验并发冲突，请重试")


# ---------------------------------------------------------------- 绑定式离线预共享 Go-Live 核验码


def _generate_offline_code() -> str:
    raw = "".join(secrets.choice(_ALPHANUM_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def _normalize_offline_code(raw: Any) -> str:
    return _CODE_CLEAN_RE.sub("", str(raw or "")).upper()


def _salted_code_hash(salt: str, normalized_code: str) -> str:
    return hashlib.sha256(f"{salt}:{normalized_code}".encode("utf-8")).hexdigest()


def _list_offline_codes(data_dir: Path, engagement_id: str) -> list[tuple[Path, dict[str, Any]]]:
    rows: list[tuple[Path, dict[str, Any]]] = []
    repo = portal_store._ha_repo(data_dir)
    if repo is not None:
        for cid, doc in repo.list_documents("portal_offline_code", engagement_id=engagement_id, skip_corrupt=True):
            if isinstance(doc, dict):
                rows.append((Path(f"pg://portal_offline_code/{cid}"), doc))
        return rows
    folder = offline_codes_dir(data_dir, engagement_id)
    if not folder.is_dir():
        return rows
    for path in sorted(folder.glob("*.json")):
        doc = portal_store._read_json(path)
        if doc is not None:
            rows.append((path, doc))
    return rows


def _save_offline_code(
    data_dir: Path, path: Path, rec: dict[str, Any], *, expected_version: int | None = None
) -> None:
    repo = portal_store._ha_repo(data_dir)
    if repo is not None:
        repo.put_document(
            "portal_offline_code",
            str(rec["code_id"]),
            str(rec["engagement_id"]),
            rec,
            expected_version=expected_version,
        )
        return
    portal_store._write_json(path, rec)


def _find_offline_code_with_version(
    data_dir: Path, engagement_id: str, code_id: str
) -> tuple[Path, dict[str, Any], int] | None:
    if not portal_store.is_safe_id(code_id):
        return None
    repo = portal_store._ha_repo(data_dir)
    if repo is not None:
        doc, ver = repo.get_document_with_version("portal_offline_code", code_id)
        if isinstance(doc, dict) and str(doc.get("engagement_id") or "") == engagement_id:
            return Path(f"pg://portal_offline_code/{code_id}"), doc, int(ver)
        return None
    path = offline_codes_dir(data_dir, engagement_id) / f"{code_id}.json"
    doc = portal_store._read_json(path)
    return (path, doc, 1) if doc is not None else None


def has_active_offline_code(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str = "",
    snapshot_sha256: str = "",
    now: datetime | None = None,
) -> bool:
    """只读检查是否存在未消费、未过期且绑定当前快照的离线核验码。"""
    ts = portal_auth._now(now)
    clean_email = str(email or "").strip().lower()
    for _p, rec in _list_offline_codes(data_dir, engagement_id):
        if rec.get("consumed_at") or rec.get("superseded_at") or rec.get("locked_at"):
            continue
        if clean_email and str(rec.get("email") or "") != clean_email:
            continue
        if snapshot_sha256 and str(rec.get("snapshot_sha256") or "") != snapshot_sha256:
            continue
        try:
            if ts < portal_auth._parse(str(rec.get("expires_at") or "")):
                return True
        except ValueError:
            continue
    return False


def issue_offline_go_live_code(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    snapshot_sha256: str,
    step: str,
    issued_by: str,
    ttl_minutes: int = OFFLINE_CODE_DEFAULT_TTL_MINUTES,
    enforce_dual_custody: bool = False,
    now: datetime | None = None,
) -> IssuedOfflineCode:
    """由 FDE 签发绑定 (engagement_id, snapshot_sha256, step, email) 的一次性离线 Go-Live 核验码。"""
    from v2.fde.pg_repository import HaStorageError
    from . import approvals as portal_approvals
    from . import snapshots as portal_snapshots

    ts = portal_auth._now(now)
    clean_email = _clean_email(email)
    issuer_clean = str(issued_by or "fde@local").strip().lower()[:200]
    if "@" in issuer_clean and issuer_clean == clean_email:
        raise AccountError("self_issue_forbidden", "签发人不能为本人邮箱签发离线 Go-Live 核验码")
    if step not in portal_approvals.GO_LIVE_STEPS:
        raise AccountError("invalid", f"step 必须是 {portal_approvals.GO_LIVE_STEPS} 之一")
    if not isinstance(snapshot_sha256, str) or not _SHA_RE.match(snapshot_sha256):
        raise AccountError("invalid", "snapshot_sha256 必须是 64 位小写 hex")
    ttl_val = max(5, min(int(ttl_minutes or OFFLINE_CODE_DEFAULT_TTL_MINUTES), 1440))

    with portal_store.portal_process_lock(data_dir):
        cur_sha = portal_snapshots.current_snapshot_sha(data_dir, engagement_id)
        if not cur_sha or cur_sha != snapshot_sha256:
            raise portal_snapshots.SnapshotStale()
        # B-017：允许 FDE 为同一当前快照同时预签 business 与 risk 离线码（核验提交时仍严格保序），
        # 但仍拒绝已驳回、已双签、已完成当前步骤或同邮箱占两步（含已批记录与未消费预签码）
        gl_records = portal_approvals._go_live_records(data_dir, engagement_id, snapshot_sha256)
        if any(r.decision == "rejected" for r in gl_records):
            raise portal_approvals.ApprovalError("already_rejected", "该快照的 Go-Live 已被拒绝")
        biz_rec = portal_approvals._first_by_step(gl_records, "business")
        risk_rec = portal_approvals._first_by_step(gl_records, "risk")
        if biz_rec and risk_rec:
            raise portal_approvals.ApprovalError("already_approved", "该快照的 Go-Live 已完成双签")
        if step == "business" and biz_rec is not None:
            raise portal_approvals.ApprovalError("wrong_step", "当前快照的 business 步骤已完成，无需重复签发")
        if step == "risk" and risk_rec is not None:
            raise portal_approvals.ApprovalError("wrong_step", "当前快照的 risk 步骤已完成，无需重复签发")
        if any(r.email == clean_email and r.step != step for r in gl_records):
            raise portal_approvals.ApprovalError("same_email", "同一邮箱不能占据两个审批步骤")
        other_step = "risk" if step == "business" else "business"
        for _p, existing_code in _list_offline_codes(data_dir, engagement_id):
            if (
                str(existing_code.get("snapshot_sha256") or "") == snapshot_sha256
                and str(existing_code.get("step") or "") == other_step
                and str(existing_code.get("email") or "") == clean_email
                and not existing_code.get("consumed_at")
                and not existing_code.get("superseded_at")
            ):
                raise portal_approvals.ApprovalError("same_email", "同一邮箱不能同时持有业务与风险两步离线核验码")
        # 多操作员团队模式下阻断同一操作员同时掌管邀请链接与离线核验码
        same_custodian = False
        for inv in portal_store.iter_invites(data_dir):
            if inv.engagement_id == engagement_id and inv.email == clean_email and not inv.revoked_at:
                if str(inv.created_by or "").strip().lower() == issuer_clean:
                    same_custodian = True
                    break
        if enforce_dual_custody and same_custodian:
            raise AccountError(
                "dual_custody_required",
                "多操作员模式下，离线 Go-Live 核验码须由与客户邀请签发人不同的已授权操作员签发",
            )

        # 作废同 (engagement, email, step) 旧的未消费离线码（HA 走 CAS）
        stamp = portal_auth._iso(ts)
        ha_repo = portal_store._ha_repo(data_dir)
        for p, old in _list_offline_codes(data_dir, engagement_id):
            if (
                str(old.get("email") or "") == clean_email
                and str(old.get("step") or "") == step
                and not old.get("consumed_at")
                and not old.get("superseded_at")
            ):
                if ha_repo is not None:
                    cid_old = str(old.get("code_id") or "")
                    for _a in range(_HA_CAS_ATTEMPTS):
                        cur_old, old_ver = ha_repo.get_document_with_version("portal_offline_code", cid_old)
                        if not isinstance(cur_old, dict) or cur_old.get("consumed_at") or cur_old.get("superseded_at"):
                            break
                        upd = dict(cur_old)
                        upd["superseded_at"] = stamp
                        try:
                            _save_offline_code(data_dir, p, upd, expected_version=old_ver)
                            break
                        except HaStorageError as exc:
                            if _is_cas_conflict(exc) and _a < _HA_CAS_ATTEMPTS - 1:
                                continue
                            raise
                else:
                    updated = dict(old)
                    updated["superseded_at"] = stamp
                    _save_offline_code(data_dir, p, updated)

        raw_code = _generate_offline_code()
        norm_code = _normalize_offline_code(raw_code)
        salt = secrets.token_hex(16)
        code_id = portal_auth._new_id("olc")
        expires_at = portal_auth._iso(ts + timedelta(minutes=ttl_val))
        rec = {
            "code_id": code_id,
            "engagement_id": engagement_id,
            "email": clean_email,
            "snapshot_sha256": snapshot_sha256,
            "step": step,
            "salt": salt,
            "code_hash": _salted_code_hash(salt, norm_code),
            "issued_by": issuer_clean,
            "created_at": stamp,
            "expires_at": expires_at,
            "failures": 0,
            "consumed_at": "",
            "superseded_at": "",
            "locked_at": "",
        }
        _save_offline_code(
            data_dir,
            offline_codes_dir(data_dir, engagement_id) / f"{code_id}.json",
            rec,
            expected_version=0 if ha_repo is not None else None,
        )
        _RECORD_EVENT(
            data_dir,
            action="offline_go_live_code_issued",
            engagement_id=engagement_id,
            actor_email=issuer_clean,
            actor_role="fde",
            object_type="offline_code",
            object_id=code_id,
            version=snapshot_sha256,
            detail={
                "email": clean_email,
                "step": step,
                "expires_at": expires_at,
                "single_operator_custody": bool(same_custodian),
            },
            now=ts,
        )
    return IssuedOfflineCode(
        code_id=code_id,
        engagement_id=engagement_id,
        email=clean_email,
        snapshot_sha256=snapshot_sha256,
        step=step,
        expires_at=expires_at,
        code=raw_code,
    )


def verify_offline_go_live_code(
    data_dir: Path,
    *,
    code_id: str,
    code: str,
    engagement_id: str,
    email: str,
    snapshot_sha256: str,
    step: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """校验并一次性消费绑定 (engagement_id, snapshot_sha256, step, email) 的离线核验码（HA 走 CAS）。"""
    from v2.fde.pg_repository import HaStorageError

    ts = portal_auth._now(now)
    clean_email = _clean_email(email)
    norm_code = _normalize_offline_code(code)
    if not code_id or not norm_code:
        raise AccountError("invalid", "离线核验码编号与核验码均不能为空")

    with portal_store.portal_process_lock(data_dir):
        for _attempt in range(_HA_CAS_ATTEMPTS):
            found = _find_offline_code_with_version(data_dir, engagement_id, code_id)
            if found is None:
                raise AccountError("not_found", "离线核验码不存在")
            path, rec, ver = found
            if (
                str(rec.get("email") or "") != clean_email
                or str(rec.get("snapshot_sha256") or "") != snapshot_sha256
                or str(rec.get("step") or "") != step
            ):
                raise AccountError("mismatch", "离线核验码与当前快照、步骤或审批人邮箱不匹配")
            if rec.get("consumed_at"):
                raise AccountError("used", "离线核验码已使用，禁止重放")
            if rec.get("superseded_at"):
                raise AccountError("superseded", "离线核验码已作废，请使用最新签发的核验码")
            if rec.get("locked_at"):
                raise AccountError("locked", "离线核验码错误次数过多已锁定")
            try:
                if ts >= portal_auth._parse(str(rec.get("expires_at") or "")):
                    raise AccountError("expired", "离线核验码已过期，请联系交付顾问重发")
            except ValueError as exc:
                raise AccountError("invalid", "离线核验码有效期损坏") from exc

            salt = str(rec.get("salt") or "")
            expected_hash = str(rec.get("code_hash") or "")
            if not salt or not expected_hash:
                raise AccountError("invalid", "离线核验码摘要缺失")

            if not hmac.compare_digest(_salted_code_hash(salt, norm_code), expected_hash):
                updated = dict(rec)
                updated["failures"] = int(updated.get("failures") or 0) + 1
                if updated["failures"] >= OFFLINE_CODE_MAX_FAILURES:
                    updated["locked_at"] = portal_auth._iso(ts)
                try:
                    _save_offline_code(data_dir, path, updated, expected_version=ver)
                except HaStorageError as exc:
                    if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                        continue
                    raise AccountError("conflict", "离线核验码校验并发冲突，请重试") from None
                _RECORD_EVENT(
                    data_dir,
                    action="offline_go_live_code_failed",
                    engagement_id=engagement_id,
                    actor_email=clean_email,
                    actor_role="client_approver",
                    object_type="offline_code",
                    object_id=code_id,
                    version=snapshot_sha256,
                    result="locked" if updated.get("locked_at") else "invalid_code",
                    now=ts,
                )
                if updated.get("locked_at"):
                    raise AccountError("locked", "离线核验码输错次数达到上限已锁定")
                raise AccountError("invalid_credentials", "离线核验码错误")

            updated = dict(rec)
            updated["consumed_at"] = portal_auth._iso(ts)
            try:
                _save_offline_code(data_dir, path, updated, expected_version=ver)
            except HaStorageError as exc:
                if _is_cas_conflict(exc) and _attempt < _HA_CAS_ATTEMPTS - 1:
                    continue
                raise AccountError("used", "离线核验码已被并发消费，禁止重放") from None
            _RECORD_EVENT(
                data_dir,
                action="offline_go_live_code_verified",
                engagement_id=engagement_id,
                actor_email=clean_email,
                actor_role="client_approver",
                object_type="offline_code",
                object_id=code_id,
                version=snapshot_sha256,
                detail={"step": step},
                now=ts,
            )
            return {"mode": "offline_code", "code_id": code_id, "step": step}
    raise AccountError("used", "离线核验码并发冲突")


__all__ = [
    "PBKDF2_ITERATIONS",
    "MIN_PASSWORD_LEN",
    "MAX_LOGIN_FAILURES",
    "OFFLINE_CODE_DEFAULT_TTL_MINUTES",
    "AccountError",
    "PortalAccount",
    "ActivatedAccountResult",
    "IssuedOfflineCode",
    "validate_strong_password",
    "generate_totp_secret",
    "compute_totp",
    "build_totp_uri",
    "verify_totp_window",
    "account_status_for_session",
    "is_account_revoked",
    "sync_account_on_invite_redeemed",
    "activate_account",
    "login_with_password",
    "revoke_account",
    "verify_account_totp_for_go_live",
    "has_active_offline_code",
    "issue_offline_go_live_code",
    "verify_offline_go_live_code",
]
