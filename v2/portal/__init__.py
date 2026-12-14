"""Client Portal v0.1：邀请 / 会话 / 审计内核（TASK-062，file-first）。

本包只含认证内核；批准、CR、上传、OTP、HTTP 路由与前端属后续 TASK。
"""

from .auth import (
    append_audit,
    authenticate_session,
    hash_token,
    issue_invite,
    read_audit,
    redeem_invite,
    revoke_invite,
    verify_csrf,
)
from .models import (
    ROLES,
    Invite,
    InviteError,
    IssuedInvite,
    PortalError,
    RedeemedSession,
    Session,
    SessionError,
)
from .store import portal_root

__all__ = [
    "ROLES",
    "Invite",
    "Session",
    "IssuedInvite",
    "RedeemedSession",
    "PortalError",
    "InviteError",
    "SessionError",
    "portal_root",
    "hash_token",
    "issue_invite",
    "redeem_invite",
    "authenticate_session",
    "verify_csrf",
    "revoke_invite",
    "append_audit",
    "read_audit",
]
