"""Client Portal 邮箱 OTP（TASK-063，file-first；本单不发 SMTP）。

使用说明：
    issued = request_otp(data_dir, engagement_id="e1", email="Biz@Corp.com")
    # issued.code 仅此一次可得（6 位数字）→ 由后续 SMTP 单发给客户；磁盘只存 sha256(code)
    rec = verify_otp(data_dir, challenge_id=issued.challenge_id, code="123456",
                     engagement_id="e1", email="biz@corp.com")   # 成功即一次性消费

规则：purpose=go_live；有效期 10 分钟；最多 5 次失败，之后 locked；成功后 consumed_at，
再次校验报 used；过期报 expired。错误码：not_found / mismatch / used / locked / expired / invalid_code / invalid。
文件：<data_dir>/fde/engagements/<id>/portal/otp/<challenge_id>.json
审计：otp_issued / otp_failed / otp_verified（绝不写 raw code）。
"""

from __future__ import annotations

import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _new_id, _now, _parse, append_audit, hash_token
from .models import PortalError

OTP_TTL = timedelta(minutes=10)
OTP_MAX_FAILURES = 5
OTP_PURPOSE = "go_live"


class OtpError(PortalError):
    """OTP 错误：not_found / mismatch / used / locked / expired / invalid_code / invalid。"""


@dataclass(frozen=True)
class IssuedOtp:
    challenge_id: str
    code: str = field(repr=False)  # 6 位数字，仅此一次返回；repr 隐藏防误入日志


def _generate_code() -> str:
    """6 位数字验证码（CSPRNG）。单独成函数便于测试替换。"""
    return f"{secrets.randbelow(10 ** 6):06d}"


def _clean_email(email: str) -> str:
    clean = str(email or "").strip().lower()
    if "@" not in clean or clean.startswith("@") or clean.endswith("@"):
        raise OtpError("invalid", "email 格式非法")
    return clean


def otp_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "otp"


def _find_challenge(data_dir: Path, challenge_id: str) -> tuple[Path, dict[str, Any]] | None:
    """按 challenge_id 跨 engagement 查找（id 白名单校验防路径穿越）。"""
    if not store.is_safe_id(challenge_id):
        return None
    root = Path(data_dir) / "fde" / "engagements"
    for path in sorted(root.glob(f"*/portal/otp/{challenge_id}.json")):
        data = store._read_json(path)
        if data is not None:
            return path, data
    return None


def request_otp(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    now: datetime | None = None,
) -> IssuedOtp:
    """签发一个 go_live OTP challenge；返回值里的 code 只此一次可得。"""
    ts = _now(now)
    clean_email = _clean_email(email)
    try:
        fde_store.load_engagement(Path(data_dir), engagement_id)
    except (ValueError, TypeError) as exc:
        raise OtpError("invalid", f"engagement 不存在：{engagement_id}") from exc

    code = _generate_code()
    challenge_id = _new_id("otp")
    record = {
        "challenge_id": challenge_id,
        "engagement_id": engagement_id,
        "email": clean_email,
        "purpose": OTP_PURPOSE,
        "code_hash": hash_token(code),   # 只存哈希
        "created_at": _iso(ts),
        "expires_at": _iso(ts + OTP_TTL),
        "failed_attempts": 0,
        "locked_at": "",
        "consumed_at": "",
    }
    with store.LOCK:
        store._write_json(otp_dir(data_dir, engagement_id) / f"{challenge_id}.json", record)
        append_audit(
            data_dir, action="otp_issued", engagement_id=engagement_id,
            actor_email=clean_email, actor_role="client_approver",
            object_type="otp", object_id=challenge_id,
            detail={"purpose": OTP_PURPOSE, "expires_at": record["expires_at"]}, now=ts,
        )
    return IssuedOtp(challenge_id=challenge_id, code=code)


def verify_otp(
    data_dir: Path,
    *,
    challenge_id: str,
    code: str,
    engagement_id: str | None = None,
    email: str | None = None,
    now: datetime | None = None,
) -> dict:
    """校验并一次性消费 OTP；成功返回 challenge 记录（不含 raw code），失败抛 OtpError。

    engagement_id / email 可选：传入则要求与 challenge 一致（不一致报 mismatch，不计失败次数）。
    """
    ts = _now(now)
    with store.LOCK:
        found = _find_challenge(data_dir, str(challenge_id or ""))
        if found is None:
            raise OtpError("not_found", "验证码不存在")
        path, rec = found
        eid = str(rec.get("engagement_id") or "")
        if engagement_id is not None and eid != engagement_id:
            raise OtpError("mismatch", "验证码不属于该项目")
        if email is not None and str(rec.get("email") or "") != str(email or "").strip().lower():
            raise OtpError("mismatch", "验证码不属于该邮箱")
        if rec.get("purpose") != OTP_PURPOSE:
            raise OtpError("mismatch", "验证码用途不符")
        if rec.get("consumed_at"):
            raise OtpError("used", "验证码已使用")
        if rec.get("locked_at") or int(rec.get("failed_attempts") or 0) >= OTP_MAX_FAILURES:
            raise OtpError("locked", "失败次数过多，验证码已锁定")
        if ts >= _parse(str(rec.get("expires_at"))):
            raise OtpError("expired", "验证码已过期")

        common = dict(engagement_id=eid, actor_email=str(rec.get("email") or ""),
                      actor_role="client_approver", object_type="otp",
                      object_id=str(rec.get("challenge_id") or ""), now=ts)
        ok = isinstance(code, str) and bool(code) and hmac.compare_digest(
            hash_token(code), str(rec.get("code_hash") or ""))
        if not ok:
            rec["failed_attempts"] = int(rec.get("failed_attempts") or 0) + 1
            if rec["failed_attempts"] >= OTP_MAX_FAILURES:
                rec["locked_at"] = _iso(ts)
            store._write_json(path, rec)
            append_audit(data_dir, action="otp_failed", result="failed",
                         detail={"failed_attempts": rec["failed_attempts"],
                                 "locked": bool(rec["locked_at"])}, **common)
            raise OtpError("invalid_code", "验证码错误")

        rec["consumed_at"] = _iso(ts)   # 一次性消费
        store._write_json(path, rec)
        append_audit(data_dir, action="otp_verified", **common)
    return dict(rec)


__all__ = [
    "OTP_TTL",
    "OTP_MAX_FAILURES",
    "OTP_PURPOSE",
    "OtpError",
    "IssuedOtp",
    "request_otp",
    "verify_otp",
    "otp_dir",
]
