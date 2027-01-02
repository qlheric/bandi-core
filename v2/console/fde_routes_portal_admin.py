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
from v2.portal import auth as portal_auth_mod
from v2.portal import change_requests as portal_cr_mod
from v2.portal import models as portal_models_mod
from v2.portal import notifier as portal_notifier_mod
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
    raw_expected = body.get("expected_candidate_sha256") if isinstance(body, Mapping) else None
    expected_sha = str(raw_expected or "").strip().lower()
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
            Path(handler.app.data_dir),
            engagement_id,
            published_by=published_by,
            expected_candidate_sha256=expected_sha,
            now=None,
        )
    except portal_snapshots_mod.SnapshotStale:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "snapshot_stale")
        handler._send_coded_error(
            409,
            "snapshot_stale",
            "预览后的候选快照已发生变化，请刷新预览核对无误后再发布",
        )
        return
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
    portal_notifier_mod.notify_portal_action(
        engagement_id=engagement_id,
        action="release_published",
        object_id=snap.sha256[:12],
        result="published",
        actor_role="fde",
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
                actor_id=actor_ctx.actor_label,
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
    ttl_raw = data.get("ttl_hours")
    if ttl_raw is None:
        ttl_raw = portal_auth_mod.effective_invite_default_ttl_hours()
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


def serve_cr_draft_for_client(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/change-requests/draft-for-client` —— FDE 代客起草 CR（v4.4 D-048）。"""
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.cr.draft_for_client"
    write_log = handler.app.get_write_log()
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    risk_tier = str(data.get("risk_tier") or "normal").strip()
    if risk_tier == "standard" and not actor_ctx.can_emergency_lead:
        handler._send_coded_error(403, "forbidden", "将代客变更单定级为 standard 仅允许 fde_lead / tenant_admin 操作")
        return
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    try:
        raw_acs = data.get("affected_ac_ids") or []
        if isinstance(raw_acs, str):
            raw_acs = [x.strip() for x in raw_acs.split(",") if x.strip()]
        if not isinstance(raw_acs, list) or not all(isinstance(x, str) for x in raw_acs):
            raise portal_cr_mod.ChangeRequestError("invalid", "affected_ac_ids 必须是字符串数组")
        actor_email = _effective_email(actor_ctx, str(data.get("actor_email") or ""), fallback="fde@local")
        role_val = "fde_lead" if actor_ctx.can_emergency_lead else "fde"
        cr = portal_admin_mod.draft_change_request_for_client_as_fde(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            on_behalf_of_email=str(data.get("on_behalf_of_email") or ""),
            title=str(data.get("title") or ""),
            description=str(data.get("description") or ""),
            risk_tier=risk_tier,
            impact_analysis=str(data.get("impact_analysis") or ""),
            rationale=str(data.get("rationale") or ""),
            expected_date=str(data.get("expected_date") or ""),
            affected_ac_ids=raw_acs,
            catalog_ref=str(data.get("catalog_ref") or ""),
            catalog_version=str(data.get("catalog_version") or ""),
            actor_email=actor_email,
            actor_role=role_val,
            actor_id=actor_ctx.actor_label,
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
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": cr.engagement_id, "cr_id": cr.cr_id, "status": cr.status},
    )
    portal_notifier_mod.notify_portal_action(
        engagement_id=cr.engagement_id,
        action="cr_drafted_for_client",
        object_id=cr.cr_id,
        result=cr.status,
        actor_role="fde",
    )
    handler._send_json(201, {"change_request": cr.as_dict()})


def serve_offline_code_issue(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/portal/offline-codes` —— 签发绑定式离线 Go-Live 核验码（v4.4 D-038）。"""
    from v2.portal import accounts as portal_accounts_mod
    from v2.portal import approvals as portal_approvals_mod

    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.portal.offline_code_issue"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    issued_by = _effective_email(actor_ctx, str(data.get("issued_by") or ""), fallback="fde@local")
    ttl_raw = data.get("ttl_minutes", 120)
    if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (int, float)):
        handler._finish_write_log(write_log, entry_id, action, started, "error", "invalid")
        handler._send_coded_error(400, "invalid", "ttl_minutes 必须是数值")
        return
    try:
        issued = portal_admin_mod.issue_offline_go_live_code(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            email=str(data.get("email") or ""),
            step=str(data.get("step") or ""),
            snapshot_sha256=str(data.get("snapshot_sha256") or ""),
            issued_by=issued_by,
            ttl_minutes=int(ttl_raw),
            enforce_dual_custody=(actor_ctx.auth_kind != "master_token"),
        )
    except portal_snapshots_mod.SnapshotStale as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "snapshot_stale")
        handler._send_coded_error(409, "snapshot_stale", str(exc))
        return
    except (portal_accounts_mod.AccountError, portal_approvals_mod.ApprovalError, portal_models_mod.PortalError) as exc:
        code = str(getattr(exc, "code", "invalid") or "invalid")
        status = (
            403
            if code in ("self_issue_forbidden", "dual_custody_required", "forbidden")
            else (409 if code in ("wrong_step", "same_email", "already_approved", "already_rejected", "conflict") else 400)
        )
        handler._finish_write_log(write_log, entry_id, action, started, "error", code)
        handler._send_coded_error(status, code, str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", "签发离线核验码失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "code_id": issued.code_id, "step": issued.step},
    )
    handler._send_json(
        200,
        {
            "offline_code": {
                "code_id": issued.code_id,
                "code": issued.code,
                "engagement_id": issued.engagement_id,
                "email": issued.email,
                "step": issued.step,
                "snapshot_sha256": issued.snapshot_sha256,
                "expires_at": issued.expires_at,
            }
        },
    )


def serve_account_revoke(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/portal/accounts/revoke` —— 显式撤销客户自助续登账号与全部活跃会话。"""
    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.portal.account_revoke"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    target_email = str(data.get("email") or "").strip().lower()
    if "@" not in target_email:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "invalid")
        handler._send_coded_error(400, "invalid", "email 格式非法")
        return
    try:
        revoked = portal_admin_mod.revoke_portal_account(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            email=target_email,
            actor_email=_effective_email(actor_ctx, str(data.get("actor_email") or ""), fallback="fde@local"),
            reason=str(data.get("reason") or ""),
        )
    except portal_snapshots_mod.SnapshotError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "not_found")
        handler._send_coded_error(404, "not_found", str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", "撤销客户账号失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "revoked": bool(revoked)},
    )
    handler._send_json(200, {"ok": True, "engagement_id": engagement_id, "email": target_email, "revoked": bool(revoked)})


def serve_clause_registry_show(handler: Any, engagement_id: str) -> None:
    """`GET /api/fde/engagements/{eid}/clause-registry` —— 只读查看合同条款↔AC 注册表。"""
    from v2.fde import clause_registry as fde_clauses_mod

    doc = fde_clauses_mod.load_clause_registry(Path(handler.app.data_dir), engagement_id)
    handler._send_json(200, {"engagement_id": engagement_id, "clause_registry": doc})


def serve_clause_registry_save(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/clause-registry` —— 校验并保存合同条款↔AC 注册表。"""
    from v2.fde import clause_registry as fde_clauses_mod

    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.clause_registry.save"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    clauses = data.get("clauses")
    if not isinstance(clauses, list):
        handler._finish_write_log(write_log, entry_id, action, started, "error", "invalid")
        handler._send_coded_error(400, "invalid", "clauses 必填且必须是数组")
        return
    raw_allow_empty = data.get("allow_empty", False)
    if not isinstance(raw_allow_empty, bool):
        handler._finish_write_log(write_log, entry_id, action, started, "error", "invalid")
        handler._send_coded_error(400, "invalid", "allow_empty 必须是布尔值")
        return
    try:
        saved = fde_clauses_mod.save_clause_registry(
            Path(handler.app.data_dir),
            engagement_id,
            clauses,
            actor=_effective_email(actor_ctx, str(data.get("actor") or ""), fallback="fde@local"),
            allow_empty=raw_allow_empty,
        )
    except fde_clauses_mod.ClauseRegistryError as exc:
        status = 404 if exc.code == "not_found" else 400
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", "保存条款注册表失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "clauses_count": len(saved.get("clauses") or [])},
    )
    handler._send_json(200, {"clause_registry": saved})


def serve_prototype_register(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/portal/prototypes` —— 不可变登记受鉴权沙箱原型。"""
    from v2.portal import prototypes as portal_prototypes_mod

    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.portal.prototype_register"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    try:
        meta = portal_prototypes_mod.register_prototype(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            title=str(data.get("title") or ""),
            description=str(data.get("description") or ""),
            html_content=str(data.get("html_content") or ""),
            linked_ac_ids=data.get("linked_ac_ids") or (),
            prototype_id=str(data.get("prototype_id") or ""),
            actor_email=_effective_email(actor_ctx, str(data.get("actor_email") or ""), fallback="fde@local"),
        )
    except portal_prototypes_mod.PrototypeError as exc:
        status = (
            404
            if exc.code == "not_found"
            else (409 if exc.code == "already_exists" else (413 if exc.code == "too_large" else 400))
        )
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", "保存原型失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "prototype_id": meta["prototype_id"]},
    )
    handler._send_json(201, {"prototype": meta})


def serve_milestone_define(handler: Any, engagement_id: str, body: Mapping[str, Any]) -> None:
    """`POST /api/fde/engagements/{eid}/portal/milestones` —— 定义分期里程碑（阶段确认，非合同终验）。"""
    from v2.portal import milestones as portal_milestones_mod

    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.portal.milestone_define"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    try:
        rec = portal_milestones_mod.define_milestone(
            Path(handler.app.data_dir),
            engagement_id=engagement_id,
            milestone_id=str(data.get("milestone_id") or ""),
            title=str(data.get("title") or ""),
            description=str(data.get("description") or ""),
            payment_ratio=str(data.get("payment_ratio") or ""),
            linked_ac_ids=data.get("linked_ac_ids") or (),
            actor_email=_effective_email(actor_ctx, str(data.get("actor_email") or ""), fallback="fde@local"),
        )
    except portal_milestones_mod.MilestoneError as exc:
        status = 404 if exc.code == "not_found" else (409 if exc.code in ("already_decided", "conflict") else 400)
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", "保存里程碑失败")
        return
    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={"engagement_id": engagement_id[:120], "milestone_id": rec["milestone_id"]},
    )
    handler._send_json(201, {"milestone": rec})


def serve_exec_brief_html(handler: Any, engagement_id: str, query: Mapping[str, list[str]]) -> None:
    """`GET /api/fde/engagements/{eid}/exec-brief` —— 生成单文件零外链离线高管一页纸简报。"""
    from v2.fde import exec_brief as fde_exec_brief_mod

    roi = str((query.get("measured_roi") or [""])[0] or "").strip()
    try:
        res = fde_exec_brief_mod.render_exec_brief_html(
            Path(handler.app.data_dir),
            engagement_id,
            measured_roi_summary=roi,
        )
    except fde_exec_brief_mod.ExecBriefError as exc:
        status = 404 if exc.code == "not_found" else 400
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._send_coded_error(500, "io_error", "生成高管简报失败")
        return
    if str((query.get("format") or ["html"])[0] or "html").strip().lower() == "json":
        handler._send_json(200, res)
        return
    body_bytes = res["html"].encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(body_bytes)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Security-Policy", fde_exec_brief_mod.EXEC_BRIEF_CSP)
    handler.end_headers()
    handler.wfile.write(body_bytes)


def serve_portal_review_pack_export(
    handler: Any,
    engagement_id: str,
    query: Mapping[str, list[str]],
) -> None:
    """`GET /api/fde/engagements/{eid}/portal/review-pack` —— 导出零公网离线验收包（.bandi-review.zip）。"""
    from v2.portal import offline_review_pack as orp_mod

    actor_ctx = _actor_context(handler)
    fmt = str((query.get("format") or ["binary"])[0] or "binary").strip().lower()
    try:
        res = orp_mod.export_offline_review_pack(
            Path(handler.app.data_dir),
            engagement_id,
            exported_by=actor_ctx.actor_label,
        )
    except orp_mod.OfflineReviewPackError as exc:
        status = 409 if exc.code == "unpublished" else 400
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except portal_snapshots_mod.SnapshotError as exc:
        status = 404 if exc.code in ("engagement_missing", "not_found") else 409
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError:
        handler._send_coded_error(500, "io_error", "导出离线验收包失败")
        return

    if fmt == "json":
        meta = {k: v for k, v in res.items() if k != "zip_bytes"}
        handler._send_json(200, meta)
        return
    handler._send(
        200,
        bytes(res["zip_bytes"]),
        "application/zip",
        cache=False,
        extra_headers=[
            ("Content-Disposition", f'attachment; filename="{res["filename"]}"'),
            ("X-Bandi-Pack-Sha256", str(res["zip_sha256"])),
            ("X-Bandi-Snapshot-Sha256", str(res["snapshot_sha256"])),
        ],
    )


def serve_portal_receipt_import(
    handler: Any,
    engagement_id: str,
    body: Mapping[str, Any],
) -> None:
    """`POST /api/fde/engagements/{eid}/portal/import-receipt` —— 校验并原子入账客户离线签收回执（.bandi-receipt.json）。"""
    from v2.portal import approvals as portal_approvals_mod
    from v2.portal import offline_review_pack as orp_mod

    actor_ctx = _actor_context(handler, require_write=True)
    action = "fde.portal.import_receipt"
    write_log = handler.app.get_write_log()
    entry_id = write_log.append(
        action,
        actor=actor_ctx.actor_label,
        target={"engagement_id": engagement_id[:120]},
        result=_WRITE_LOG_MODULE.RESULT_STARTED,
    )
    started = time.monotonic()
    receipt_payload: Any = body.get("receipt") if isinstance(body, Mapping) and "receipt" in body else body
    try:
        res = orp_mod.import_offline_review_receipt(
            Path(handler.app.data_dir),
            engagement_id,
            receipt_payload,
            imported_by=_effective_email(actor_ctx, None, fallback="fde@local"),
        )
    except portal_snapshots_mod.SnapshotStale as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", "snapshot_stale")
        handler._send_coded_error(409, "snapshot_stale", str(exc))
        return
    except orp_mod.OfflineReviewPackError as exc:
        status = (
            403
            if exc.code == "signer_forbidden"
            else 409
            if exc.code in ("receipt_tampered", "engagement_mismatch", "unpublished")
            else 400
        )
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except portal_approvals_mod.ApprovalError as exc:
        status = (
            403
            if exc.code in ("forbidden", "solo_signoff_forbidden", "approval_role_invalid")
            else 404
            if exc.code == "ac_not_found"
            else 409
            if exc.code in ("honesty_ack_required", "ac_not_all_approved", "already_rejected", "already_approved")
            else 400
        )
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except portal_snapshots_mod.SnapshotError as exc:
        status = 404 if exc.code in ("engagement_missing", "not_found") else 409
        handler._finish_write_log(write_log, entry_id, action, started, "error", exc.code)
        handler._send_coded_error(status, exc.code, str(exc))
        return
    except OSError as exc:
        handler._finish_write_log(write_log, entry_id, action, started, "error", type(exc).__name__)
        handler._send_coded_error(500, "io_error", "导入客户回执失败")
        return

    handler._finish_write_log(
        write_log,
        entry_id,
        action,
        started,
        _WRITE_LOG_MODULE.RESULT_OK,
        None,
        after={
            "engagement_id": engagement_id[:120],
            "receipt_sha256": str(res.get("receipt_sha256") or "")[:16],
            "ac_imported_count": int(res.get("ac_imported_count") or 0),
        },
    )
    handler._send_json(200, {"ok": True, "import_result": res})


__all__ = [
    "resolve_portal_base_url",
    "serve_portal_publish",
    "serve_portal_review_pack_export",
    "serve_portal_receipt_import",
    "serve_cr_action",
    "serve_cr_draft_for_client",
    "serve_offline_code_issue",
    "serve_account_revoke",
    "serve_clause_registry_show",
    "serve_clause_registry_save",
    "serve_prototype_register",
    "serve_milestone_define",
    "serve_exec_brief_html",
    "serve_invite_issue",
    "serve_invite_revoke",
    "serve_evidence_visibility",
]
