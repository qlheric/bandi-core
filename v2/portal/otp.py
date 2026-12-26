"""Client Portal 邮箱 OTP（TASK-063，file-first；本单不发 SMTP）。

使用说明：
    issued = request_otp(data_dir, engagement_id="e1", email="Biz@Corp.com",
                         snapshot_sha256=sha, step="business")
    # issued.code 仅此一次可得（6 位数字）→ 由后续 SMTP 单发给客户；磁盘只存加盐摘要
    rec = verify_otp(data_dir, challenge_id=issued.challenge_id, code="123456",
                     engagement_id="e1", email="biz@corp.com",
                     snapshot_sha256=sha, step="business")   # 成功即一次性消费

规则：purpose=go_live；有效期 10 分钟；最多 5 次失败，之后 locked；成功后 consumed_at，
再次校验报 used；过期报 expired。
错误码：not_found / mismatch / used / superseded / locked / expired / invalid_code / invalid / rate_limited。

TASK-069 绑定：challenge 记录带 snapshot_sha256 + step（business / risk）；verify_otp 必须传入且与记录
完全相等，否则 mismatch（不消费、不计失败次数）。旧的无绑定字段 challenge 一律按 mismatch 处理。

TASK-076 硬化：
- 加盐摘要：每个 challenge 随机 salt（token_hex(16)），code_hash = sha256(salt + ":" + code)；
  缺 salt 的旧记录一律 invalid（fail-closed，不消费、不计失败）。
- 申请频控（按 engagement + 规范化 email，统计该 engagement 下全部 challenge 记录，含已消费/作废/过期）：
  距上次成功申请 < 60 秒 → rate_limited；滚动 1 小时内已签发 >= 10 次 → rate_limited。
  被拒的申请不写 challenge、不写审计（因此不会推后窗口）。
- 新申请作废同 (engagement, email) 之前所有未消费的 challenge：写 superseded_at；
  verify_otp 遇到已作废（且未消费）→ superseded（不消费、不计失败次数）。

文件：<data_dir>/fde/engagements/<id>/portal/otp/<challenge_id>.json
审计：otp_issued / otp_failed / otp_verified / otp_delivery_failed（绝不写 raw code）。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from v2.fde import store as fde_store

from . import store
from .auth import _iso, _new_id, _now, _parse, append_audit
from .models import PortalError

OTP_TTL = timedelta(minutes=10)
OTP_MAX_FAILURES = 5
OTP_PURPOSE = "go_live"
#: OTP 可绑定的 Go-Live 步骤（与 approvals.GO_LIVE_STEPS 同口径）
OTP_STEPS: tuple[str, ...] = ("business", "risk")
#: TASK-076 频控：同邮箱两次成功申请最小间隔
OTP_COOLDOWN = timedelta(seconds=60)
#: TASK-076 频控：滚动窗口与窗口内最多签发次数
OTP_RATE_WINDOW = timedelta(hours=1)
OTP_RATE_LIMIT = 10

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
#: 发送失败审计 reason 只接受安全机器码（如 MailerError.code），其余折叠为 unknown
_REASON_RE = re.compile(r"^[a-z0-9_]{1,64}$")


class OtpError(PortalError):
    """OTP 错误：not_found / mismatch / used / superseded / locked / expired / invalid_code /
    invalid / rate_limited。"""


@dataclass(frozen=True)
class IssuedOtp:
    challenge_id: str
    code: str = field(repr=False)  # 6 位数字，仅此一次返回；repr 隐藏防误入日志


def _generate_code() -> str:
    """6 位数字验证码（CSPRNG）。单独成函数便于测试替换。"""
    return f"{secrets.randbelow(10 ** 6):06d}"


def _new_salt() -> str:
    """每个 challenge 独立的随机盐（32 位 hex）。"""
    return secrets.token_hex(16)


def _salted_hash(salt: str, code: str) -> str:
    """加盐摘要：sha256(salt + ":" + code) 的 64 位 hex。"""
    return hashlib.sha256(f"{salt}:{code}".encode("utf-8")).hexdigest()


def _clean_email(email: str) -> str:
    clean = str(email or "").strip().lower()
    if "@" not in clean or clean.startswith("@") or clean.endswith("@"):
        raise OtpError("invalid", "email 格式非法")
    return clean


def _check_binding(snapshot_sha256: Any, step: Any) -> tuple[str, str]:
    """校验绑定参数：snapshot_sha256 必须是 64 位小写 hex；step 必须是 business / risk。"""
    if not isinstance(snapshot_sha256, str) or not _SHA_RE.match(snapshot_sha256):
        raise OtpError("invalid", "snapshot_sha256 必须是 64 位小写 hex")
    if step not in OTP_STEPS:
        raise OtpError("invalid", f"step 必须是 {OTP_STEPS} 之一")
    return snapshot_sha256, str(step)


def otp_dir(data_dir: Path, engagement_id: str) -> Path:
    return fde_store.engagement_dir(data_dir, engagement_id) / "portal" / "otp"


def _find_challenge(data_dir: Path, challenge_id: str) -> tuple[Path, dict[str, Any]] | None:
    """按 challenge_id 跨 engagement 查找（id 白名单校验防路径穿越；支持 HA 仓储与文件模式）。"""
    if not store.is_safe_id(challenge_id):
        return None
    repo = store._ha_repo(data_dir)
    if repo is not None:
        doc = repo.get_document("portal_otp", challenge_id)
        if isinstance(doc, dict):
            return Path(f"pg://portal_otp/{challenge_id}"), doc
        return None
    root = Path(data_dir) / "fde" / "engagements"
    for path in sorted(root.glob(f"*/portal/otp/{challenge_id}.json")):
        data = store._read_json(path)
        if data is not None:
            return path, data
    return None


def _email_challenges(data_dir: Path, engagement_id: str, email: str) -> list[tuple[Path, dict[str, Any]]]:
    """该 engagement 下属于该（已规范化）邮箱的全部 challenge 记录（含已消费 / 作废 / 过期）。"""
    rows: list[tuple[Path, dict[str, Any]]] = []
    repo = store._ha_repo(data_dir)
    if repo is not None:
        for cid, data in repo.list_documents("portal_otp", engagement_id=engagement_id, skip_corrupt=True):
            if str(data.get("email") or "") != email:
                continue
            rows.append((Path(f"pg://portal_otp/{cid}"), data))
        return rows
    folder = otp_dir(data_dir, engagement_id)
    if not folder.is_dir():
        return rows
    for path in sorted(folder.glob("*.json")):
        data = store._read_json(path)
        if data is None or str(data.get("email") or "") != email:
            continue
        rows.append((path, data))
    return rows


def _save_challenge(data_dir: Path, path: Path, rec: dict[str, Any], *, expected_version: int | None = None) -> None:
    repo = store._ha_repo(data_dir)
    if repo is not None:
        cid = str(rec.get("challenge_id") or "")
        eid = str(rec.get("engagement_id") or "")
        repo.put_document("portal_otp", cid, eid, rec, expected_version=expected_version)
        return
    store._write_json(path, rec)


def _check_rate(rows: list[tuple[Path, dict[str, Any]]], ts: datetime) -> None:
    """频控：冷却 60 秒 + 滚动 1 小时最多 10 次。created_at 晚于 ts（差值为负）同样按冷却 / 窗口内计，
    fail-closed。created_at 无法解析的坏记录跳过（它本身也无法被校验通过）。"""
    in_window = 0
    for _path, rec in rows:
        try:
            created = _parse(str(rec.get("created_at") or ""))
        except (ValueError, TypeError):
            continue
        delta = ts - created
        if delta < OTP_COOLDOWN:
            raise OtpError("rate_limited", "申请过于频繁，请 60 秒后再试")
        if delta < OTP_RATE_WINDOW:
            in_window += 1
    if in_window >= OTP_RATE_LIMIT:
        raise OtpError("rate_limited", "1 小时内申请次数已达上限，请稍后再试")


def request_otp(
    data_dir: Path,
    *,
    engagement_id: str,
    email: str,
    snapshot_sha256: str,
    step: str,
    now: datetime | None = None,
) -> IssuedOtp:
    """签发一个绑定（快照, 步骤, 邮箱）的 go_live OTP challenge；返回值里的 code 只此一次可得。

    顺序（TASK-076）：参数 / engagement 校验 → 锁内频控 → 作废同邮箱旧的未消费 challenge → 签发 + 审计。
    """
    ts = _now(now)
    clean_email = _clean_email(email)
    sha, clean_step = _check_binding(snapshot_sha256, step)
    try:
        fde_store.load_engagement(Path(data_dir), engagement_id)
    except (ValueError, TypeError) as exc:
        raise OtpError("invalid", f"engagement 不存在：{engagement_id}") from exc

    with store.portal_process_lock(data_dir):  # 可重入：request_go_live_otp 已持锁时可重入
        previous = _email_challenges(data_dir, engagement_id, clean_email)
        _check_rate(previous, ts)   # 被拒 → 不写 challenge、不写审计

        code = _generate_code()
        salt = _new_salt()
        challenge_id = _new_id("otp")
        record = {
            "challenge_id": challenge_id,
            "engagement_id": engagement_id,
            "email": clean_email,
            "purpose": OTP_PURPOSE,
            "snapshot_sha256": sha,                 # TASK-069：绑定快照
            "step": clean_step,                     # TASK-069：绑定步骤
            "salt": salt,                           # TASK-076：每 challenge 独立盐
            "code_hash": _salted_hash(salt, code),  # 只存加盐摘要，绝不存 raw / 无盐哈希
            "created_at": _iso(ts),
            "expires_at": _iso(ts + OTP_TTL),
            "failed_attempts": 0,
            "locked_at": "",
            "consumed_at": "",
            "superseded_at": "",
        }
        # TASK-076：新申请作废同 (engagement, email) 之前所有未消费、未作废的 challenge
        superseded = 0
        for path, old in previous:
            if old.get("consumed_at") or old.get("superseded_at"):
                continue
            old["superseded_at"] = _iso(ts)
            _save_challenge(data_dir, path, old)
            superseded += 1
        _save_challenge(data_dir, otp_dir(data_dir, engagement_id) / f"{challenge_id}.json", record)
        append_audit(
            data_dir, action="otp_issued", engagement_id=engagement_id,
            actor_email=clean_email, actor_role="client_approver",
            object_type="otp", object_id=challenge_id, version=sha,
            detail={"purpose": OTP_PURPOSE, "step": clean_step, "expires_at": record["expires_at"],
                    "superseded": superseded},
            now=ts,
        )
    return IssuedOtp(challenge_id=challenge_id, code=code)


def verify_otp(
    data_dir: Path,
    *,
    challenge_id: str,
    code: str,
    engagement_id: str | None = None,
    email: str | None = None,
    snapshot_sha256: str,
    step: str,
    now: datetime | None = None,
) -> dict:
    """校验并一次性消费 OTP；成功返回 challenge 记录（不含 raw code），失败抛 OtpError。

    engagement_id / email 可选：传入则要求与 challenge 一致。
    snapshot_sha256 / step 必填：必须与 challenge 记录完全相等（旧记录无此字段 → 不相等）。
    任何绑定不一致 → mismatch：不消费、不计失败次数。
    TASK-076：已被新申请作废 → superseded；缺 salt 的旧记录 → invalid（均不消费、不计失败）。
    """
    ts = _now(now)
    sha, clean_step = _check_binding(snapshot_sha256, step)
    with store.portal_process_lock(data_dir):
        ha_repo = store._ha_repo(data_dir)
        expected_ver: int | None = None
        if ha_repo is not None:
            cid_clean = str(challenge_id or "")
            if not store.is_safe_id(cid_clean):
                raise OtpError("not_found", "验证码不存在")
            rec_loaded, ver = ha_repo.get_document_with_version("portal_otp", cid_clean)
            if not isinstance(rec_loaded, dict):
                raise OtpError("not_found", "验证码不存在")
            path, rec, expected_ver = Path(f"pg://portal_otp/{cid_clean}"), rec_loaded, ver
        else:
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
        if rec.get("snapshot_sha256") != sha:
            raise OtpError("mismatch", "验证码不属于该快照")
        if rec.get("step") != clean_step:
            raise OtpError("mismatch", "验证码不属于该审批步骤")
        if rec.get("consumed_at"):
            raise OtpError("used", "验证码已使用")
        if rec.get("superseded_at"):
            raise OtpError("superseded", "验证码已被新申请作废，请使用最新验证码")
        if rec.get("locked_at") or int(rec.get("failed_attempts") or 0) >= OTP_MAX_FAILURES:
            raise OtpError("locked", "失败次数过多，验证码已锁定")
        if ts >= _parse(str(rec.get("expires_at"))):
            raise OtpError("expired", "验证码已过期")
        salt = rec.get("salt")
        if not isinstance(salt, str) or not salt:
            # 旧格式（无盐哈希）一律不通过：fail-closed，不消费、不计失败
            raise OtpError("invalid", "验证码格式已过期，请重新申请")

        common = dict(engagement_id=eid, actor_email=str(rec.get("email") or ""),
                      actor_role="client_approver", object_type="otp",
                      object_id=str(rec.get("challenge_id") or ""), now=ts)
        ok = isinstance(code, str) and bool(code) and hmac.compare_digest(
            _salted_hash(salt, code), str(rec.get("code_hash") or ""))
        if not ok:
            rec["failed_attempts"] = int(rec.get("failed_attempts") or 0) + 1
            if rec["failed_attempts"] >= OTP_MAX_FAILURES:
                rec["locked_at"] = _iso(ts)
            _save_challenge(data_dir, path, rec)
            append_audit(data_dir, action="otp_failed", result="failed",
                         detail={"failed_attempts": rec["failed_attempts"],
                                 "locked": bool(rec["locked_at"])}, **common)
            raise OtpError("invalid_code", "验证码错误")

        rec["consumed_at"] = _iso(ts)   # 一次性消费（HA 模式带 CAS 防并发重放）
        try:
            _save_challenge(data_dir, path, rec, expected_version=expected_ver)
        except Exception as exc:
            if getattr(exc, "code", "") == "version_conflict":
                raise OtpError("used", "验证码已被并发消费，拒绝重复使用") from None
            raise
        append_audit(data_dir, action="otp_verified", **common)
    return dict(rec)


def invalidate_otp_challenge(
    data_dir: Path,
    *,
    engagement_id: str,
    challenge_id: str,
    reason: str = "smtp_send_failed",
    now: datetime | None = None,
) -> bool:
    """把指定 challenge 标为已作废（写 superseded_at，不可再用），并记 otp_delivery_failed 审计。

    TASK-109：供 SMTP 发送失败路径调用。锁内原子写；不删除 OTP 文件、不回滚旧 challenge 已 superseded 的行为；
    审计只含 engagement / email / step / challenge_id 与安全 reason 码，绝不写 raw code / 密码 / 邮件正文。
    返回是否找到并处理了该 challenge 记录（id 非法或文件不存在 → False，不抛）。
    """
    ts = _now(now)
    safe_reason = reason if isinstance(reason, str) and _REASON_RE.fullmatch(reason) else "unknown"
    if not store.is_safe_id(str(challenge_id or "")):
        return False
    try:
        folder = otp_dir(data_dir, engagement_id)
    except (ValueError, TypeError):
        return False
    with store.portal_process_lock(data_dir):
        ha_repo = store._ha_repo(data_dir)
        if ha_repo is not None:
            rec = ha_repo.get_document("portal_otp", str(challenge_id))
            if not isinstance(rec, dict) or str(rec.get("engagement_id") or "") != engagement_id:
                return False
            path = Path(f"pg://portal_otp/{challenge_id}")
        else:
            path = folder / f"{challenge_id}.json"
            rec = store._read_json(path)
            if rec is None:
                return False
        if not rec.get("superseded_at"):
            rec["superseded_at"] = _iso(ts)
            _save_challenge(data_dir, path, rec)
        append_audit(
            data_dir, action="otp_delivery_failed", engagement_id=engagement_id,
            actor_email=str(rec.get("email") or ""), actor_role="client_approver",
            object_type="otp", object_id=str(rec.get("challenge_id") or challenge_id),
            version=str(rec.get("snapshot_sha256") or ""), result="failed",
            detail={"purpose": str(rec.get("purpose") or OTP_PURPOSE),
                    "step": str(rec.get("step") or ""),
                    "challenge_id": str(rec.get("challenge_id") or challenge_id),
                    "reason": safe_reason},
            now=ts,
        )
    return True


__all__ = [
    "OTP_TTL",
    "OTP_MAX_FAILURES",
    "OTP_PURPOSE",
    "OTP_STEPS",
    "OTP_COOLDOWN",
    "OTP_RATE_WINDOW",
    "OTP_RATE_LIMIT",
    "OtpError",
    "IssuedOtp",
    "request_otp",
    "verify_otp",
    "otp_dir",
    "invalidate_otp_challenge",
]
