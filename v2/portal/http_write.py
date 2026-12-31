"""Client Portal HTTP 写路由分发子模块（v4.3.3 从 http_api.py 拆出）。

说明：
- 由 `v2/portal/http_api.py` 门面调用，动态经由 `api` 模块访问 `_scanner` / `smtp_ready` / `_record` 等，
  确保测试 monkeypatch `http_api.UPLOAD_SCANNER` / `http_api.smtp_ready` 等 100% 生效；
- 严守 R2 命名红线（不含 `idempot`/`budget`/`audit` 标识符）。
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import urllib.parse
from pathlib import Path
from typing import Any, Mapping

from . import approvals as portal_approvals
from . import auth as portal_auth
from . import change_requests as portal_cr
from . import http_read as portal_http_read
from . import http_support as portal_http_support
from . import mailer as portal_mailer
from . import notifier as portal_notifier
from . import otp as portal_otp
from . import snapshots as portal_snapshots
from . import store as portal_store
from . import uploads as portal_uploads
from .http_support import (
    HttpError,
    _PATH_LABEL_MAX,
    clear_session_cookies as _clear_cookies,
    client_ip as _client_ip,
    path_label as _path_label,
    read_json_body as _read_json_body,
    send_json as _json,
    str_field as _str,
    user_agent as _user_agent,
)
from .models import InviteError, Session


def is_write_route(parts: list[str]) -> bool:
    return (
        parts
        in (
            ["auth", "redeem"],
            ["auth", "logout"],
            ["change-requests"],
            ["approvals", "ac"],
            ["approvals", "go-live"],
            ["otp", "go-live"],
            ["uploads"],
        )
        or (len(parts) == 3 and parts[0] == "change-requests" and parts[2] == "decide")
    )


def dispatch_write(api: Any, handler: Any, method: str, parts: list[str]) -> None:
    if not is_write_route(parts):
        handler.close_connection = True
        if parts in (["session"], ["engagement"], ["attestation"]) or (len(parts) in (2, 3) and parts[0] == "uploads"):
            raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}", close=True)
        raise HttpError(404, "not_found", "没有这个 Portal 路由", close=True)
    if method != "POST":
        handler.close_connection = True
        raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}", close=True)

    limit = api.MAX_UPLOAD_BODY_BYTES if parts == ["uploads"] else api.MAX_BODY_BYTES

    if parts == ["auth", "redeem"]:
        body = _read_json_body(handler, limit)
        _route_redeem(api, handler, body)
        return

    try:
        session = api._authenticate(handler)
        api._require_csrf(handler, session)
    except HttpError as exc:
        handler.close_connection = True
        raise HttpError(exc.status, exc.code, str(exc), close=True) from exc
    try:
        body = _read_json_body(handler, limit)
    except HttpError as exc:
        if parts == ["uploads"]:
            api._record(handler, "upload_rejected", session=session, result=exc.code, object_type="upload")
        raise
    api._check_engagement(session, body.get("engagement_id"))
    data_dir = api._data_dir(handler)
    try:
        _dispatch_write_route(api, handler, parts, data_dir, session, body)
    except portal_otp.OtpError as exc:
        err = api._map_kernel_error(exc)
        cid = body.get("otp_challenge_id")
        api._record(
            handler,
            "otp_rejected",
            session=session,
            result=err.code,
            object_type="otp",
            object_id=cid if isinstance(cid, str) and portal_store.is_safe_id(cid) else "",
            detail={"path": _path_label(handler)},
        )
        raise
    except (HttpError, portal_uploads.UploadError) as exc:
        if parts == ["uploads"]:
            code = exc.code if isinstance(exc, HttpError) else api._map_kernel_error(exc).code
            name = body.get("filename")
            api._record(
                handler,
                "upload_rejected",
                session=session,
                result=code,
                object_type="upload",
                detail={"filename": name[:_PATH_LABEL_MAX]} if isinstance(name, str) else None,
            )
        raise


def _dispatch_write_route(
    api: Any,
    handler: Any,
    parts: list[str],
    data_dir: Path,
    session: Session,
    body: Mapping[str, Any],
) -> None:
    if parts == ["auth", "logout"]:
        _route_logout(api, handler, data_dir, session)
    elif parts == ["change-requests"]:
        _route_cr_submit(handler, data_dir, session, body)
    elif parts[0] == "change-requests":
        _route_cr_decide(handler, data_dir, session, parts[1], body)
    elif parts == ["approvals", "ac"]:
        _route_ac(handler, data_dir, session, body)
    elif parts == ["otp", "go-live"]:
        _route_otp(api, handler, data_dir, session, body)
    elif parts == ["approvals", "go-live"]:
        _route_go_live(api, handler, data_dir, session, body)
    elif parts == ["uploads"]:
        _route_upload(api, handler, data_dir, session, body)
    else:  # pragma: no cover - is_write_route 已穷举
        raise HttpError(404, "not_found", "没有这个 Portal 路由")


def _route_redeem(api: Any, handler: Any, body: Mapping[str, Any]) -> None:
    data_dir = api._data_dir(handler)
    portal_http_support.enforce_portal_redeem_rate_limit(handler, data_dir)
    token = body.get("token")
    if not isinstance(token, str) or not token.strip():
        portal_http_support.record_portal_redeem_result(handler, data_dir, ok=False)
        api._record(handler, "invite_redeem_failed", result="invalid", object_type="invite")
        raise HttpError(400, "invalid", "token 不能为空")
    try:
        red = portal_auth.redeem_invite(
            data_dir,
            token.strip(),
            ip=_client_ip(handler),
            user_agent=_user_agent(handler),
        )
    except InviteError as exc:
        portal_http_support.record_portal_redeem_result(handler, data_dir, ok=False)
        status = 400 if exc.code == "invalid" else 401
        code = f"invite_{exc.code}"
        invite = None
        with contextlib.suppress(Exception):
            invite = portal_store.find_invite_by_hash(data_dir, portal_auth.hash_token(token.strip()))
        api._record(
            handler,
            "invite_redeem_failed",
            result=code,
            object_type="invite",
            engagement_id=invite.engagement_id if invite else "",
            actor_email=invite.email if invite else "",
            actor_role=invite.role if invite else "",
            object_id=invite.invite_id if invite else "",
        )
        raise HttpError(status, code, "邀请无效或已失效") from exc
    portal_http_support.record_portal_redeem_result(handler, data_dir, ok=True)
    _json(
        handler,
        200,
        {
            "ok": True,
            "session": api.session_view(red.session),
            "csrf_token": red.csrf_token,
        },
        api._set_cookies(handler, red.session_token, red.csrf_token),
    )


def _route_logout(api: Any, handler: Any, data_dir: Path, session: Session) -> None:
    with portal_store.portal_process_lock(data_dir):
        if not session.revoked_at:
            session.revoked_at = portal_auth._iso(portal_auth._now(None))
            portal_store.save_session(data_dir, session)
            api._RECORD_EVENT(
                data_dir,
                action="session_logout",
                engagement_id=session.engagement_id,
                actor_email=session.email,
                actor_role=session.role,
                object_type="session",
                object_id=session.session_id,
                ip=_client_ip(handler),
                user_agent=_user_agent(handler),
            )
    _json(handler, 200, {"ok": True}, _clear_cookies(handler))


def _route_cr_submit(handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    acs = body.get("affected_ac_ids") or []
    if isinstance(acs, str):
        acs = [acs]
    if not isinstance(acs, list) or not all(isinstance(a, str) for a in acs):
        raise HttpError(400, "invalid", "affected_ac_ids 必须是字符串数组")
    cr = portal_cr.submit_change_request(
        data_dir,
        engagement_id=session.engagement_id,
        actor_email=session.email,
        actor_role=session.role,
        title=_str(body, "title"),
        description=_str(body, "description"),
        rationale=_str(body, "rationale"),
        expected_date=_str(body, "expected_date"),
        affected_ac_ids=acs,
    )
    portal_notifier.notify_portal_action(
        engagement_id=session.engagement_id,
        action="cr_submitted",
        object_id=cr.cr_id,
        result=cr.status,
        actor_role=session.role,
    )
    _json(handler, 201, {"change_request": cr.as_dict()})


def _route_cr_decide(
    handler: Any,
    data_dir: Path,
    session: Session,
    cr_id: str,
    body: Mapping[str, Any],
) -> None:
    if session.role != "client_approver":
        raise HttpError(403, "forbidden", "只有 client_approver 可以决定 CR")
    requested_role = _str(body, "approval_role").strip()
    if requested_role and requested_role != session.approval_role:
        raise HttpError(403, "approval_role_mismatch", "approval_role 与当前会话不符")
    cr = portal_cr.decide_change_request(
        data_dir,
        engagement_id=session.engagement_id,
        cr_id=urllib.parse.unquote(cr_id),
        actor_email=session.email,
        actor_role=session.role,
        approval_role=session.approval_role,
        decision=_str(body, "decision") or "approved",
        comment=_str(body, "comment"),
    )
    portal_notifier.notify_portal_action(
        engagement_id=session.engagement_id,
        action="cr_decided",
        object_id=cr.cr_id,
        result=cr.status,
        actor_role=session.approval_role or session.role,
    )
    _json(handler, 200, {"change_request": cr.as_dict()})


def _body_snapshot(body: Mapping[str, Any]) -> str:
    value = body.get("snapshot_sha256")
    return value if isinstance(value, str) else ""


def _require_current_snapshot(data_dir: Path, engagement_id: str, snapshot_sha256: str) -> None:
    if not portal_snapshots.is_sha256_hex(snapshot_sha256) or snapshot_sha256 != portal_snapshots.current_snapshot_sha(
        data_dir, engagement_id
    ):
        raise portal_snapshots.SnapshotStale()


def _route_ac(handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    ac_id = _str(body, "ac_id").strip()
    if not ac_id:
        raise HttpError(400, "invalid", "ac_id 不能为空")
    bound_signer_name = (session.name or "").strip() or session.email.split("@", 1)[0]
    rec = portal_approvals.approve_ac(
        data_dir,
        engagement_id=session.engagement_id,
        ac_id=ac_id,
        actor_email=session.email,
        actor_role=session.role,
        snapshot_sha256=_body_snapshot(body),
        decision=_str(body, "decision") or "approved",
        comment=_str(body, "comment"),
        signature_meaning=_str(body, "signature_meaning"),
        signer_display_name=bound_signer_name,
    )
    portal_notifier.notify_portal_action(
        engagement_id=session.engagement_id,
        action="ac_signoff",
        object_id=ac_id,
        result=rec.decision,
        actor_role=session.role,
    )
    names = portal_http_read.display_names(data_dir, session.engagement_id)
    records = portal_approvals.list_approvals(data_dir, session.engagement_id, kind="ac", subject_id=ac_id)
    _json(
        handler,
        200,
        {
            "approval": portal_http_read.approval_view(rec, names),
            "status": portal_http_read.ac_status(records, rec.snapshot_sha256, names),
        },
    )


def _route_otp(api: Any, handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    snapshot_sha256 = _body_snapshot(body)
    _require_current_snapshot(data_dir, session.engagement_id, snapshot_sha256)
    if not api.smtp_ready():
        raise HttpError(503, "smtp_not_configured", "邮件服务未配置，暂不能发送验证码")
    if session.role != portal_approvals.APPROVER_ROLE:
        raise HttpError(403, "forbidden", "只有 client_approver 可以申请 Go-Live 验证码")
    if session.approval_role not in portal_approvals.GO_LIVE_STEPS:
        raise HttpError(403, "approval_role_invalid", "当前会话没有 Go-Live 审批身份（business / risk）")
    issued = portal_approvals.request_go_live_otp(
        data_dir,
        engagement_id=session.engagement_id,
        email=session.email,
        snapshot_sha256=snapshot_sha256,
        step=session.approval_role,
    )
    try:
        portal_mailer.send_go_live_otp(
            portal_mailer.SmtpConfig.from_env(),
            to_email=session.email,
            code=issued.code,
            expires_minutes=10,
        )
    except portal_mailer.MailerError as exc:
        portal_otp.invalidate_otp_challenge(
            data_dir,
            engagement_id=session.engagement_id,
            challenge_id=issued.challenge_id,
            reason=str(getattr(exc, "code", "") or "send_failed"),
        )
        raise HttpError(503, "smtp_send_failed", "验证码邮件发送失败，请稍后重试") from None
    _json(handler, 200, {"challenge_id": issued.challenge_id})


def _route_go_live(api: Any, handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    decision = _str(body, "decision") or "approved"
    snapshot_sha256 = _body_snapshot(body)
    _require_current_snapshot(data_dir, session.engagement_id, snapshot_sha256)
    if decision == "approved" and not api.smtp_ready():
        raise HttpError(503, "smtp_not_configured", "邮件服务未配置，无法完成 Go-Live 批准")
    bound_signer_name = (session.name or "").strip() or session.email.split("@", 1)[0]
    rec = portal_approvals.approve_go_live(
        data_dir,
        engagement_id=session.engagement_id,
        actor_email=session.email,
        actor_role=session.role,
        approval_role=session.approval_role,
        snapshot_sha256=snapshot_sha256,
        decision=decision,
        comment=_str(body, "comment"),
        otp_challenge_id=_str(body, "otp_challenge_id"),
        otp_code=_str(body, "otp_code"),
        signature_meaning=_str(body, "signature_meaning"),
        signer_display_name=bound_signer_name,
    )
    portal_notifier.notify_portal_action(
        engagement_id=session.engagement_id,
        action=f"go_live_{rec.step}",
        object_id=rec.approval_id,
        result=rec.decision,
        actor_role=session.approval_role or session.role,
    )
    names = portal_http_read.display_names(data_dir, session.engagement_id)
    _json(
        handler,
        200,
        {
            "approval": portal_http_read.approval_view(rec, names),
            "status": portal_http_read.go_live_view(data_dir, session.engagement_id, rec.snapshot_sha256, names),
        },
    )


def _route_upload(api: Any, handler: Any, data_dir: Path, session: Session, body: Mapping[str, Any]) -> None:
    filename = _str(body, "filename")
    content_type = _str(body, "content_type")
    encoded = body.get("content_base64")
    if not isinstance(encoded, str) or not encoded:
        raise HttpError(400, "invalid_base64", "content_base64 不能为空")
    compact = "".join(encoded.split())
    if len(compact) // 4 * 3 > api.MAX_UPLOAD_DECODED_BYTES + 3:
        raise HttpError(413, "too_large", f"文件超过 {api.MAX_UPLOAD_DECODED_BYTES} 字节上限")
    try:
        content = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise HttpError(400, "invalid_base64", "content_base64 不是合法 base64")
    up = portal_uploads.receive_upload(
        data_dir,
        engagement_id=session.engagement_id,
        uploader_email=session.email,
        filename=filename,
        content=content,
        content_type=content_type,
        scanner=api._scanner(handler),
    )
    _json(handler, 201, {"upload": portal_http_read.upload_view(up)})
