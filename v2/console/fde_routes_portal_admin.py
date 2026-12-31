"""FDE Console 的 Portal Admin & CR 写路由处理器（v4.3.3 从 fde_routes.py 拆出）。

包含：
- `serve_portal_publish`（发布客户 Portal 不可变快照）
- `serve_cr_action`（CR 内部评估 / 紧急 Lead 首签 / 紧急复盘）
- `serve_invite_issue` / `serve_invite_revoke`（客户邀请签发与撤销；统一支持 `BANDI_PORTAL_BASE_URL` 与 `PORTAL_PUBLIC_BASE_URL`）
- `serve_evidence_visibility`（证据可见性切换）
"""

from __future__ import annotations

import math
import os
import time
import urllib.parse
from pathlib import Path
from typing import Any, Mapping

from v2.fde import api as fde_api_mod
from v2.portal import admin as portal_admin_mod
from v2.portal import change_requests as portal_cr_mod
from v2.portal import models as portal_models_mod
from v2.portal import snapshots as portal_snapshots_mod

from .fde_routes_common import (
    FDE_ADMIN_HTTP_STATUS,
    FDE_CR_HTTP_STATUS,
    FDE_DEFAULT_PORTAL_BASE_URL,
    _WRITE_LOG_MODULE,
    _actor_context,
    _effective_email,
    clean_portal_base_url,
)


def resolve_portal_base_url(env: Mapping[str, str] | None = None) -> str:
    """统一解析客户门户对外公开基址（优先 `BANDI_PORTAL_BASE_URL`，兼容 `PORTAL_PUBLIC_BASE_URL`）。"""
    src = os.environ if env is None else env
    for key in ("BANDI_PORTAL_BASE_URL", "PORTAL_PUBLIC_BASE_URL"):
        val = str(src.get(key) or "").strip().rstrip("/")
        if val:
            return val
    return FDE_DEFAULT_PORTAL_BASE_URL


def serve_portal_publish(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{id}/portal/publish` —— FDE 显式发布客户 Portal 版本。"""
    actor_ctx = _actor_context(handler, require_write=True)
    raw_by = body.get("published_by") if isinstance(body, Mapping) else None
    published_by = _effective_email(actor_ctx, raw_by, fallback="fde")[:200]
    action = "fde.portal.publish"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        snap = portal_snapshots_mod.publish_release(
            Path(handler.app.data_dir), engagement_id, published_by=published_by, now=None,
        )
    except portal_snapshots_mod.SnapshotError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        if exc.code in ("engagement_missing", "not_found"):
            handler._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
        elif exc.code == "corrupt":
            handler._send_coded_error(409, "snapshot_corrupt", "已封存快照文件损坏，拒绝覆盖")
        elif exc.code == "emergency_post_review_overdue":
            handler._send_coded_error(409, "emergency_post_review_overdue", str(exc))
        else:
            handler._send_coded_error(500, f"publish_{exc.code}", str(exc))
        return
    except ValueError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(404, "not_found", f"没有这个 Engagement：{engagement_id}")
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", str(exc))
        handler._send_coded_error(500, "io_error", str(exc))
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id, "snapshot_sha256": snap.sha256},
    )
    handler._send_json(200, {"ok": True, "snapshot_sha256": snap.sha256, "captured_at": snap.captured_at})


def serve_cr_action(
    handler: Any,
    engagement_id: str,
    cr_id: str,
    verb: str,
    body: Mapping[str, Any],
) -> None:
    """CR 内部评估 / 紧急 Lead 首签 / 紧急复盘登记（actor_role 由路由固定）。"""
    is_assess = verb == "assess"
    is_post_review = verb == "post-review"
    action = (
        "fde.cr.assess"
        if is_assess
        else "fde.cr.post_review" if is_post_review else "fde.cr.emergency_lead"
    )
    actor_ctx = _actor_context(handler, require_write=True)
    write_log = handler.app.get_write_log()
    if verb == "emergency-lead" and not actor_ctx.can_emergency_lead:
        write_log.append(
            action,
            actor=actor_ctx.actor_label,
            target={"engagement_id": engagement_id[:120], "cr_id": cr_id[:120]},
            result=_WRITE_LOG_MODULE.RESULT_DENIED,
            error="emergency_lead_role_required",
        )
        handler._send_coded_error(
            403,
            "forbidden",
            f"当前操作员角色 {actor_ctx.role} 无权执行紧急变更 Lead 首签（仅 fde_lead / tenant_admin 可签）",
        )
        return
    if is_assess and isinstance(body, Mapping) and str(body.get("risk_tier") or "").strip() == "standard":
        if not actor_ctx.can_emergency_lead:
            write_log.append(
                action,
                actor=actor_ctx.actor_label,
                target={"engagement_id": engagement_id[:120], "cr_id": cr_id[:120]},
                result=_WRITE_LOG_MODULE.RESULT_DENIED,
                error="standard_assess_lead_required",
            )
            handler._send_coded_error(
                403,
                "forbidden",
                "将变更定级为预授权 standard 档仅允许 fde_lead / tenant_admin 操作",
            )
            return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120], "cr_id": cr_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    if is_assess:
        keys = ("actor_email", "risk_tier", "impact_analysis", "catalog_ref", "catalog_version")
    elif is_post_review:
        keys = ("actor_email", "summary")
    else:
        keys = ("actor_email", "decision", "comment")
    try:
        values: dict[str, str] = {}
        for key in keys:
            raw = body.get(key) if isinstance(body, Mapping) else None
            if raw is None:
                values[key] = ""
            elif isinstance(raw, str):
                values[key] = raw
            else:
                raise portal_cr_mod.ChangeRequestError("invalid", f"{key} 必须是字符串")
        default_email = "fde-lead@local" if verb == "emergency-lead" else "fde@local"
        actor_email = _effective_email(actor_ctx, values["actor_email"], fallback=default_email)
        if is_assess:
            try:
                existing_cr = portal_cr_mod.load_change_request(Path(handler.app.data_dir), engagement_id, cr_id)
            except (portal_cr_mod.ChangeRequestError, ValueError):
                existing_cr = None
            if existing_cr is not None and existing_cr.risk_tier == "emergency" and values["risk_tier"] != "emergency":
                raise portal_cr_mod.ChangeRequestError("forbidden", "已定级为 emergency 的变更单禁止降档")
            cr = portal_cr_mod.assess_change_request(
                Path(handler.app.data_dir),
                engagement_id=engagement_id,
                cr_id=cr_id,
                actor_email=actor_email,
                actor_role="fde",
                risk_tier=values["risk_tier"],
                impact_analysis=values["impact_analysis"],
                catalog_ref=values["catalog_ref"],
                catalog_version=values["catalog_version"],
                now=None,
            )
        elif is_post_review:
            raw_refs = body.get("evidence_refs") if isinstance(body, Mapping) else None
            if raw_refs is None:
                evidence_refs: Any = []
            elif isinstance(raw_refs, str):
                evidence_refs = [raw_refs]
            elif isinstance(raw_refs, list) and all(isinstance(x, str) for x in raw_refs):
                evidence_refs = raw_refs
            else:
                raise portal_cr_mod.ChangeRequestError(
                    "invalid", "evidence_refs 必须是字符串列表或单个字符串",
                )
            cr = portal_cr_mod.record_post_review(
                Path(handler.app.data_dir),
                engagement_id=engagement_id,
                cr_id=cr_id,
                actor_email=actor_email,
                actor_role="fde",
                summary=values["summary"],
                evidence_refs=evidence_refs,
                now=None,
            )
        else:
            cr = portal_cr_mod.decide_change_request(
                Path(handler.app.data_dir),
                engagement_id=engagement_id,
                cr_id=cr_id,
                actor_email=actor_email,
                actor_role="fde_lead",
                approval_role="",
                decision=values["decision"] or "approved",
                comment=values["comment"],
                now=None,
            )
    except portal_cr_mod.ChangeRequestError as exc:
        code = str(exc.code or "invalid")
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(FDE_CR_HTTP_STATUS.get(code, 400), code, str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": cr.engagement_id,
            "cr_id": cr.cr_id,
            "status": cr.status,
            "risk_tier": cr.risk_tier,
        },
    )
    handler._send_json(200, {"change_request": cr.as_dict()})


def serve_invite_issue(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/invites` —— 签发客户邀请。"""
    action = "fde.invite.issue"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=_actor_context(handler, require_write=True).actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    def fail(status: int, code: str, message: str) -> None:
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(status, code, message)

    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    email_raw = data.get("email")
    name_raw = data.get("name")
    role_raw = data.get("role")
    approval_raw = data.get("approval_role", "")
    if approval_raw is None:
        approval_raw = ""
    ttl_raw = data.get("ttl_hours", 24)
    if ttl_raw is None:
        ttl_raw = 24
    created_by_raw = data.get("created_by", "fde@local")
    if created_by_raw is None:
        created_by_raw = "fde@local"
    default_portal_base = resolve_portal_base_url()
    base_raw = data.get("portal_base_url", default_portal_base)
    if base_raw is None:
        base_raw = default_portal_base

    if not isinstance(email_raw, str) or not email_raw.strip() or len(email_raw) > 320:
        fail(400, "invalid", "email 必填且必须是字符串")
        return
    if not isinstance(name_raw, str) or not name_raw.strip() or len(name_raw) > 200:
        fail(400, "invalid", "name 必填且必须是字符串")
        return
    if not isinstance(role_raw, str) or role_raw not in ("client_reviewer", "client_approver"):
        fail(400, "role_invalid", "role 必须是 client_reviewer 或 client_approver")
        return
    if not isinstance(approval_raw, str) or len(approval_raw) > 40:
        fail(400, "invalid", "approval_role 必须是字符串")
        return
    if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (int, float)):
        fail(400, "invalid", "ttl_hours 必须是数值")
        return
    ttl = float(ttl_raw)
    if not math.isfinite(ttl) or ttl <= 0:
        fail(400, "invalid", "ttl_hours 必须大于 0")
        return
    if not isinstance(created_by_raw, str) or len(created_by_raw) > 200:
        fail(400, "invalid", "created_by 必须是字符串")
        return
    if not isinstance(base_raw, str):
        fail(400, "invalid", "portal_base_url 必须是字符串")
        return
    base_url = clean_portal_base_url(base_raw)
    if base_url is None:
        fail(400, "invalid", "portal_base_url 必须是 http/https 地址且不含凭据/query")
        return
    created_by = _effective_email(_actor_context(handler, require_write=True), created_by_raw, fallback="fde@local")

    try:
        issued = portal_admin_mod.issue_client_invite(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            email=email_raw.strip(),
            name=name_raw.strip(),
            role=role_raw,
            created_by=created_by,
            approval_role=approval_raw.strip(),
            ttl_hours=ttl,
        )
    except portal_models_mod.PortalError as exc:
        code = str(exc.code or "invalid")
        status = FDE_ADMIN_HTTP_STATUS.get(code, 400)
        message = str(exc) if status < 500 else "签发失败"
        fail(status, code, message)
        return
    except OSError:
        fail(500, "io_error", "写入失败")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    meta = portal_admin_mod.invite_meta(issued.invite)
    invite_url = f"{base_url}/portal/?{urllib.parse.urlencode({'token': issued.token})}"
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "invite_id": str(meta.get("invite_id") or ""),
            "role": str(meta.get("role") or ""),
        },
    )
    handler._send_json(200, {**meta, "invite_url": invite_url})


def serve_invite_revoke(
    handler: Any,
    engagement_id: str,
    invite_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/invites/{invite_id}/revoke` —— 撤销邀请。"""
    action = "fde.invite.revoke"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=_actor_context(handler, require_write=True).actor_label,
        target={"engagement_id": engagement_id[:120], "invite_id": invite_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    def fail(status: int, code: str, message: str) -> None:
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(status, code, message)

    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    actor_raw = data.get("actor_email", "fde@local")
    if actor_raw is None:
        actor_raw = "fde@local"
    reason_raw = data.get("reason", "")
    if reason_raw is None:
        reason_raw = ""
    if not isinstance(actor_raw, str) or len(actor_raw) > 200:
        fail(400, "invalid", "actor_email 必须是字符串")
        return
    if not isinstance(reason_raw, str) or len(reason_raw) > 500:
        fail(400, "invalid", "reason 必须是字符串")
        return
    actor_email = _effective_email(_actor_context(handler, require_write=True), actor_raw, fallback="fde@local")
    try:
        rows = portal_admin_mod.list_invites(Path(handler.app.data_dir), engagement_id)
    except (portal_snapshots_mod.SnapshotError, ValueError, TypeError):
        fail(404, "not_found", "没有这个 Engagement")
        return
    except OSError:
        fail(500, "io_error", "读取失败")
        return
    if not any(str(row.get("invite_id") or "") == invite_id for row in rows):
        fail(404, "not_found", "没有这个邀请")
        return
    try:
        invite = portal_admin_mod.revoke_client_invite(
            Path(handler.app.data_dir),
            invite_id,
            actor_email=actor_email,
            reason=reason_raw.strip(),
        )
    except portal_models_mod.PortalError as exc:
        code = str(exc.code or "invalid")
        status = FDE_ADMIN_HTTP_STATUS.get(code, 400)
        message = str(exc) if status < 500 else "撤销失败"
        fail(status, code, message)
        return
    except OSError:
        fail(500, "io_error", "写入失败")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    meta = portal_admin_mod.invite_meta(invite)
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "invite_id": str(meta.get("invite_id") or ""),
            "revoked": bool(meta.get("revoked_at")),
        },
    )
    handler._send_json(200, meta)


def serve_evidence_visibility(
    handler: Any,
    engagement_id: str,
    evidence_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/evidence/{evidence_id}/visibility`。"""
    action = "fde.evidence.visibility"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=_actor_context(handler, require_write=True).actor_label,
        target={"engagement_id": engagement_id[:120], "evidence_id": evidence_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()

    def fail(status: int, code: str, message: str) -> None:
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(status, code, message)

    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    visibility = data.get("visibility")
    actor_raw = data.get("actor_email", "fde@local")
    if actor_raw is None:
        actor_raw = "fde@local"
    if not isinstance(visibility, str) or visibility not in ("client", "internal"):
        fail(400, "invalid", "visibility 必须是 client 或 internal")
        return
    if (
        not evidence_id.strip()
        or len(evidence_id) > 200
        or any(bad in evidence_id for bad in ("/", "\\", ".."))
    ):
        fail(400, "invalid", "evidence_id 非法")
        return
    if not isinstance(actor_raw, str) or len(actor_raw) > 200:
        fail(400, "invalid", "actor_email 必须是字符串")
        return
    actor_email = _effective_email(_actor_context(handler, require_write=True), actor_raw, fallback="fde@local")
    try:
        detail = fde_api_mod.engagement_detail(Path(handler.app.data_dir), engagement_id)
    except (KeyError, ValueError, TypeError):
        fail(404, "not_found", "没有这个 Engagement")
        return
    except OSError:
        fail(500, "io_error", "读取失败")
        return
    known_ids = {str(row.get("evidence_id") or "") for row in (detail.get("evidence") or [])}
    if evidence_id not in known_ids:
        fail(404, "not_found", "没有这个证据")
        return
    try:
        evidence = portal_admin_mod.set_evidence_visibility(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            evidence_id=evidence_id,
            visibility=visibility,
            actor_email=actor_email,
        )
    except ValueError:
        fail(400, "invalid", "可见性修改失败：参数非法或证据不存在")
        return
    except OSError:
        fail(500, "io_error", "写入失败")
        return
    except Exception as exc:  # noqa: BLE001
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        raise
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "evidence_id": evidence.evidence_id,
            "visibility": evidence.visibility,
        },
    )
    handler._send_json(200, {"evidence": evidence.as_dict()})


__all__ = [
    "resolve_portal_base_url",
    "serve_portal_publish",
    "serve_cr_action",
    "serve_invite_issue",
    "serve_invite_revoke",
    "serve_evidence_visibility",
]
