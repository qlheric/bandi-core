"""Client Portal v0.1 认证内核：数据模型与异常（TASK-062；TASK-063 增 approval_role）。

约定：
- 所有时间字段为 UTC ISO8601 字符串（由 auth.py 统一生成）。
- 所有 *_hash 字段只存 sha256(raw).hexdigest()，任何模型都不持有可落盘的 raw token。
- raw token 只出现在 IssuedInvite / RedeemedSession 返回值里（且 repr 隐藏），仅供调用方一次性交付。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

# 客户侧角色只有两种（D-052）：只评论 / 可批准
ROLES: tuple[str, ...] = ("client_reviewer", "client_approver")

# Go-Live 串行双签的审批身份（TASK-063）："" = 不参与 Go-Live 双签
APPROVAL_ROLES: tuple[str, ...] = ("", "business", "risk")


class PortalError(Exception):
    """门户内核统一异常基类；`code` 为机器可读错误码。"""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


class InviteError(PortalError):
    """邀请相关错误：not_found / invalid / expired / used / revoked / role_invalid /
    engagement_missing / approval_role_invalid。"""


class SessionError(PortalError):
    """会话相关错误：not_found / expired / revoked。"""


def _pick(cls: type, data: dict[str, Any]) -> dict[str, Any]:
    """只取 dataclass 已声明的字段，忽略多余键（向前兼容）。"""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


@dataclass
class Invite:
    invite_id: str
    engagement_id: str
    email: str
    name: str
    role: str
    token_hash: str
    expires_at: str
    used_at: str = ""
    revoked_at: str = ""
    created_at: str = ""
    created_by: str = ""
    # TASK-063：旧数据无该键 → 默认空（不参与 Go-Live 双签）
    approval_role: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Invite":
        return cls(**_pick(cls, data))


@dataclass
class Session:
    session_id: str
    invite_id: str
    engagement_id: str
    email: str
    name: str
    role: str
    token_hash: str
    csrf_token_hash: str
    created_at: str
    last_seen_at: str
    absolute_expires_at: str
    idle_expires_at: str
    revoked_at: str = ""
    # TASK-063：兑换时从 invite 继承；旧数据无该键 → 默认空
    approval_role: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        return cls(**_pick(cls, data))


@dataclass(frozen=True)
class IssuedInvite:
    """issue_invite 的返回值：raw token 仅此一次提供，repr 中隐藏以免误入日志。"""

    invite: Invite
    token: str = field(repr=False)


@dataclass(frozen=True)
class RedeemedSession:
    """redeem_invite 的返回值：raw 会话令牌与 CSRF 令牌仅此一次提供，repr 中隐藏。"""

    session: Session
    session_token: str = field(repr=False)
    csrf_token: str = field(repr=False)


__all__ = [
    "ROLES",
    "APPROVAL_ROLES",
    "PortalError",
    "InviteError",
    "SessionError",
    "Invite",
    "Session",
    "IssuedInvite",
    "RedeemedSession",
]
