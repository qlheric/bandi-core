"""内部 FDE Change 4 HTTP 路由子模块（语义视图 / 运行反馈三态 / 人审三区隔离 / 切服前必答门禁卡 · 红队加固版）。

设计边界：
- 独立于 `v2/console/fde_routes.py` 保持主路由器轻量化；
- 外层网关与 `fde_routes.py` 已强制 `portal_only` 404、`engagement_scopes` 403 与操作员鉴权；
- 所有写操作均严格校验布尔/列表类型并成对接入 `handler.app.get_write_log()`（started/ok/denied/error）；
- `pre-cutover` 写操作强制 `fde_lead` / `tenant_admin` 权限、非空 items 列表与双模 CAS 409 冲突保护。
"""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Mapping
import urllib.parse

from v2.fde import pre_cutover
from v2.fde import semantics_feedback
from v2.fde import store as fde_store
from v2.fde import team_auth as fde_team_auth

_SF_STATUS: dict[str, int] = {
    "not_found": 404,
    "invalid": 400,
    "invalid_target_path": 400,
    "pii_in_text": 400,
    "protected_source_type": 403,
    "sod_violation": 403,
    "review_required": 409,
    "review_not_approved": 409,
    "version_conflict": 409,
    "integrity_error": 409,
    "corrupt": 500,
}

_PC_STATUS: dict[str, int] = {
    "not_found": 404,
    "invalid": 400,
    "forbidden": 403,
    "version_conflict": 409,
    "corrupt": 500,
}


def _actor_email_and_role(handler: Any) -> tuple[str, str, str]:
    ctx = getattr(handler, "_console_actor", None)
    if isinstance(ctx, fde_team_auth.ActorContext):
        return (str(ctx.email or "fde@local"), str(ctx.role or "").strip().lower(), str(ctx.actor_label or "console"))
    return ("fde@local", "", "console")


def handle_layer3_get(
    handler: Any,
    parts: list[str],
    query: Mapping[str, list[str]],
) -> bool:
    """分派 GET `/api/fde/engagements/{eid}/(semantic-view|runtime-feedback|review-zones|pre-cutover)`。"""
    if len(parts) != 4 or parts[:2] != ["fde", "engagements"]:
        return False
    eid = urllib.parse.unquote(parts[2])
    leaf = parts[3]
    if leaf not in ("semantic-view", "runtime-feedback", "review-zones", "pre-cutover"):
        return False

    data_dir = Path(handler.app.data_dir)
    try:
        clean_eid = fde_store.validate_safe_id(eid, "engagement_id")
    except ValueError as exc:
        handler._send_coded_error(400, "invalid", str(exc))
        return True
    if not fde_store.engagement_exists(data_dir, clean_eid):
        handler._send_coded_error(404, "not_found", f"Engagement 不存在：{clean_eid}")
        return True

    if leaf == "semantic-view":
        try:
            view = semantics_feedback.build_semantic_view(data_dir, clean_eid)
        except semantics_feedback.SemanticsFeedbackError as exc:
            handler._send_coded_error(_SF_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"semantic_view": view})
        return True

    if leaf == "runtime-feedback":
        raw_layer = (query.get("layer") or [""])[0] if isinstance(query, Mapping) else ""
        try:
            rep = semantics_feedback.list_runtime_feedback(data_dir, clean_eid, layer=str(raw_layer or ""))
        except semantics_feedback.SemanticsFeedbackError as exc:
            handler._send_coded_error(_SF_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"runtime_feedback": rep})
        return True

    if leaf == "review-zones":
        try:
            zones = semantics_feedback.load_human_review_zones(data_dir, clean_eid)
        except semantics_feedback.SemanticsFeedbackError as exc:
            handler._send_coded_error(_SF_STATUS.get(exc.code, 400), exc.code, str(exc))
            return True
        handler._send_json(200, {"review_zones": zones})
        return True

    doc = pre_cutover.load_pre_cutover_checklist(data_dir, clean_eid)
    handler._send_json(200, {"pre_cutover": doc})
    return True


def handle_layer3_write(
    handler: Any,
    method: str,
    parts: list[str],
    body: Mapping[str, Any],
) -> bool:
    """分派 POST/PUT Change 4 写路由（严格类型校验 + write_log 留痕）。"""
    if method not in ("POST", "PUT") or len(parts) < 4 or parts[:2] != ["fde", "engagements"]:
        return False
    eid = urllib.parse.unquote(parts[2])
    tail = parts[3:]
    valid_tails = (
        ["runtime-feedback"],
        ["review-zones", "raw"],
        ["review-zones", "annotate"],
        ["review-zones", "review"],
        ["review-zones", "promote"],
        ["pre-cutover"],
    )
    if tail not in valid_tails:
        return False

    data_dir = Path(handler.app.data_dir)
    if not isinstance(body, Mapping):
        handler._send_coded_error(400, "invalid", "请求体必须是 JSON 对象")
        return True
    payload = dict(body)
    actor_email, actor_role, actor_label = _actor_email_and_role(handler)
    wlog = handler.app.get_write_log()
    action_name = "fde." + ".".join(tail).replace("-", "_")
    started = time.monotonic()

    try:
        clean_eid = fde_store.validate_safe_id(eid, "engagement_id")
    except ValueError as exc:
        handler._send_coded_error(400, "invalid", str(exc))
        return True

    entry_id = wlog.append(action_name, actor=actor_label, target={"engagement_id": clean_eid}, result="started")

    def _finish_err(status: int, code: str, message: str) -> bool:
        wlog.append(
            action_name,
            actor=actor_label,
            target={"engagement_id": clean_eid},
            result="denied" if status in (403, 409) else "error",
            error=code,
            duration_ms=int((time.monotonic() - started) * 1000),
            entry_id=entry_id,
        )
        handler._send_coded_error(status, code, message)
        return True

    def _finish_ok(status: int, resp_body: dict[str, Any], after_meta: dict[str, Any]) -> bool:
        wlog.append(
            action_name,
            actor=actor_label,
            target={"engagement_id": clean_eid},
            after=after_meta,
            result="ok",
            duration_ms=int((time.monotonic() - started) * 1000),
            entry_id=entry_id,
        )
        handler._send_json(status, resp_body)
        return True

    if tail == ["runtime-feedback"]:
        if method != "POST":
            return False
        raw_retry = payload.get("request_auto_retry", False)
        if not isinstance(raw_retry, bool):
            return _finish_err(400, "invalid", "request_auto_retry 必须是布尔值")
        try:
            res = semantics_feedback.record_runtime_feedback(
                data_dir,
                clean_eid,
                feedback_layer=str(payload.get("feedback_layer") or ""),
                outcome_status=str(payload.get("outcome_status") or ""),
                summary=str(payload.get("summary") or ""),
                source_ref=str(payload.get("source_ref") or ""),
                interface_id=str(payload.get("interface_id") or ""),
                ac_id=str(payload.get("ac_id") or ""),
                request_auto_retry=raw_retry,
                actor=actor_email,
            )
        except semantics_feedback.SemanticsFeedbackError as exc:
            return _finish_err(_SF_STATUS.get(exc.code, 400), exc.code, str(exc))
        fb = res["feedback"]
        return _finish_ok(
            201,
            res,
            {"feedback_id": fb["feedback_id"], "auto_retry_allowed": fb["auto_retry_allowed"]},
        )

    if tail[0] == "review-zones":
        if method != "POST":
            return False
        sub = tail[1]
        try:
            if sub == "raw":
                res = semantics_feedback.ingest_raw_feedback_sample(
                    data_dir,
                    clean_eid,
                    feedback_layer=str(payload.get("feedback_layer") or ""),
                    raw_summary=str(payload.get("raw_summary") or ""),
                    feedback_id=str(payload.get("feedback_id") or ""),
                    source_ref=str(payload.get("source_ref") or ""),
                    ac_id=str(payload.get("ac_id") or ""),
                    captured_by=actor_email,
                )
                after = {"sample_id": res["sample"]["sample_id"]}
            elif sub == "annotate":
                raw_a = payload.get("assertions")
                if not isinstance(raw_a, list):
                    return _finish_err(400, "invalid", "assertions 必须是列表")
                raw_acs = payload.get("ac_ids", [])
                if not isinstance(raw_acs, list):
                    return _finish_err(400, "invalid", "ac_ids 必须是列表")
                res = semantics_feedback.annotate_feedback_sample(
                    data_dir,
                    clean_eid,
                    str(payload.get("sample_id") or ""),
                    annotator=actor_email,
                    root_cause=str(payload.get("root_cause") or ""),
                    expected_behavior=str(payload.get("expected_behavior") or ""),
                    target_path=str(payload.get("target_path") or ""),
                    assertions=raw_a,
                    category=str(payload.get("category") or "golden_core"),
                    ac_ids=raw_acs,
                )
                after = {"annotation_id": res["annotation"]["annotation_id"]}
            elif sub == "review":
                res = semantics_feedback.review_feedback_sample(
                    data_dir,
                    clean_eid,
                    str(payload.get("annotation_id") or ""),
                    reviewer=actor_email,
                    decision=str(payload.get("decision") or ""),
                    comment=str(payload.get("comment") or ""),
                )
                after = {"review_id": res["review"]["review_id"], "decision": res["review"]["decision"]}
            else:
                res = semantics_feedback.promote_reviewed_sample_to_golden(
                    data_dir,
                    clean_eid,
                    str(payload.get("review_id") or ""),
                    actor=actor_email,
                )
                after = {"golden_case_id": res["golden_case_id"], "already_promoted": res["already_promoted"]}
        except semantics_feedback.SemanticsFeedbackError as exc:
            return _finish_err(_SF_STATUS.get(exc.code, 400), exc.code, str(exc))
        return _finish_ok(200, res, after)

    # pre-cutover
    if "items" not in payload or not isinstance(payload.get("items"), list) or not payload["items"]:
        return _finish_err(400, "invalid", "items 必须是非空门禁项列表")
    exp_ver_raw = payload.get("expected_version")
    exp_ver: int | None = None
    if exp_ver_raw is not None:
        if isinstance(exp_ver_raw, bool) or not isinstance(exp_ver_raw, int) or exp_ver_raw < 0:
            return _finish_err(400, "invalid", "expected_version 必须是非负整数")
        exp_ver = exp_ver_raw
    try:
        saved = pre_cutover.save_pre_cutover_checklist(
            data_dir,
            clean_eid,
            payload["items"],
            actor=actor_email,
            actor_role=actor_role,
            expected_version=exp_ver,
        )
    except pre_cutover.PreCutoverError as exc:
        return _finish_err(_PC_STATUS.get(exc.code, 400), exc.code, str(exc))
    return _finish_ok(
        200,
        {"pre_cutover": saved},
        {"ready_for_cutover": saved["ready_for_cutover"], "version": saved.get("version", 0)},
    )


__all__ = ["handle_layer3_get", "handle_layer3_write"]
