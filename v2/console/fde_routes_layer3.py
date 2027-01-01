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

from v2.fde import discovery as fde_discovery
from v2.fde import events as fde_events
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
    if leaf not in ("semantic-view", "runtime-feedback", "review-zones", "pre-cutover", "discovery-brief"):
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

    if leaf == "discovery-brief":
        try:
            latest = fde_discovery.latest_brief(data_dir, clean_eid)
            versions = fde_discovery.list_brief_versions(data_dir, clean_eid)
        except fde_discovery.DiscoveryError as exc:
            handler._send_coded_error(500 if exc.code == "corrupt" else 400, exc.code, str(exc))
            return True
        if latest is None:
            handler._send_json(200, {"discovery_brief": None, "version": 0, "versions": versions, "gate": None})
            return True
        ver, brief = latest
        try:
            gate = fde_discovery.evaluate_brief_gate(brief)
        except fde_discovery.DiscoveryError as exc:
            handler._send_coded_error(400, exc.code, str(exc))
            return True
        handler._send_json(200, {"discovery_brief": brief, "version": ver, "versions": versions, "gate": gate})
        return True

    doc = pre_cutover.load_pre_cutover_checklist(data_dir, clean_eid)
    handler._send_json(200, {"pre_cutover": doc})
    return True


def _build_discovery_brief_from_payload(
    data_dir: Path,
    engagement_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """支持直接传完整 Discovery Brief 或简化表单字段，产出严格通过 `validate_brief` 的版本化 Brief。"""
    if isinstance(payload.get("brief"), Mapping):
        brief = dict(payload["brief"])
        brief["engagement_id"] = engagement_id
        return brief
    eng = fde_store.load_engagement(data_dir, engagement_id)
    existing_vers = fde_discovery.list_brief_versions(data_dir, engagement_id)
    next_ver = (max(existing_vers) + 1) if existing_vers else 1
    req_ver = payload.get("version")
    if isinstance(req_ver, int) and not isinstance(req_ver, bool) and req_ver >= 1:
        next_ver = req_ver

    def _s(key: str, default: str = "") -> str:
        val = str(payload.get(key) or "").strip()
        return val or default

    def _lines(key: str, default: list[str]) -> list[str]:
        raw = payload.get(key)
        if isinstance(raw, list):
            cleaned = [str(x).strip() for x in raw if str(x).strip()]
            return cleaned or default
        if isinstance(raw, str):
            cleaned = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            return cleaned or default
        return default

    statement = _s("statement")
    target_user = _s("target_user")
    task_desc = _s("task")
    frequency = _s("frequency", "每日/每轮交付")
    consequence = _s("consequence", "人工排障成本高且存在漏检风险")
    if not statement or not target_user or not task_desc:
        raise fde_discovery.DiscoveryError("problem: statement / target_user / task 不能为空", "invalid")

    bo = _s("business_owner", eng.customer or "业务负责人")
    ru = _s("real_user", target_user)
    do = _s("data_owner", "数据负责人")
    dm = _s("decision_maker", bo)
    metric_name = _s("metric_name", "核心交付达标率")
    metric_base = _s("metric_baseline", "人工核验基线")
    metric_target = _s("metric_target", "机检全绿且零生产回归")
    ai_fit = _s("ai_fit", "suitable")
    if ai_fit not in fde_discovery.AI_FIT_VALUES:
        raise fde_discovery.DiscoveryError("psf.ai_fit: 必须是 suitable/not_suitable", "invalid")

    return {
        "format_version": 1,
        "version": next_ver,
        "engagement_id": engagement_id,
        "problem": {
            "statement": statement,
            "target_user": target_user,
            "task": task_desc,
            "frequency": frequency,
            "consequence": consequence,
        },
        "maps": {
            "stakeholders": [
                {"role": "business_owner", "name": bo, "responsibility": "业务目标与验收口径确认"},
                {"role": "real_user", "name": ru, "responsibility": "一线日常使用与体验反馈"},
                {"role": "data_owner", "name": do, "responsibility": "数据密级与只读访问授权"},
                {"role": "decision_maker", "name": dm, "responsibility": "阶段放行与终验拍板"},
            ],
            "process": {
                "steps": _lines("process_steps", ["现场摸底", "隔离验真", "客户验收签认"]),
                "exceptions": _lines("process_exceptions", ["数据缺失或密级拦截时人工介入"]),
                "pain_points": _lines("pain_points", [statement]),
            },
            "systems_data": {
                "systems": [
                    {
                        "name": _s("system_name", eng.title or "目标业务系统"),
                        "interface": _s("system_interface", "只读仓库/受控接口"),
                        "owner": do,
                    }
                ],
                "data_sources": [
                    {
                        "name": _s("data_source_name", "主业务数据源"),
                        "authoritative": True,
                        "fields": _lines("data_fields", ["核心业务主键与状态"]),
                        "quality": _s("data_quality", "需只读核验去脏"),
                        "access_owner": do,
                        "update_mode": _s("data_update_mode", "read_only_snapshot"),
                    }
                ],
            },
            "risk_permissions": {
                "data_level": eng.data_level,
                "allowed_scope": _s("allowed_scope", "受控只读扫描与隔离沙箱验真"),
                "prohibited": _lines("prohibited", ["禁止自动执行生产 DDL/DML", "禁止明文密钥入库"]),
                "human_review": _s("human_review", "独立四眼人工复核与客户签认"),
                "rollback": _s("rollback", "Git 分支/备份快照一键回滚"),
            },
            "value_decision": {
                "metrics": [
                    {
                        "name": metric_name,
                        "baseline": metric_base,
                        "target": metric_target,
                        "source": _s("metric_source", "隔离容器与门户验收记录"),
                        "window": _s("metric_window", "单次交付周期"),
                        "decision_owner": dm,
                    }
                ],
                "decision_owner": dm,
                "continue_criteria": _lines("continue_criteria", ["隔离验真与客户签认通过"]),
                "stop_conditions": _lines("stop_conditions", ["触发 L2/L3 越权外发或数据损坏"]),
                "pause_conditions": _lines("pause_conditions", ["关键口径待客户确认"]),
            },
        },
        "psf": {
            "specific": {
                "who": target_user,
                "task": task_desc,
                "frequency": frequency,
                "consequence": consequence,
            },
            "valuable": {
                "time": _s("value_time", _s("value_summary", "缩短交付排障与验收周期")),
                "quality": _s("value_quality", "消除口头自测与环境漂移"),
                "revenue": _s("value_revenue", ""),
                "risk": _s("value_risk", "守住密级与零生产写入红线"),
                "adoption": _s("value_adoption", ""),
            },
            "feasible": {
                "data": True,
                "technology": True,
                "system": True,
                "security": True,
                "people": True,
                "time": True,
            },
            "ai_fit": ai_fit,
            "ai_fit_reason": _s("ai_fit_reason", "可拆解为确定性验证标准并由人工四眼把关"),
        },
    }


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
        ["discovery-brief"],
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

    if tail == ["discovery-brief"]:
        if method != "POST":
            return False
        if not fde_store.engagement_exists(data_dir, clean_eid):
            return _finish_err(404, "not_found", f"Engagement 不存在：{clean_eid}")
        try:
            brief = _build_discovery_brief_from_payload(data_dir, clean_eid, payload)
            fde_discovery.save_brief(data_dir, brief)
            gate = fde_discovery.evaluate_brief_gate(brief)
            versions = fde_discovery.list_brief_versions(data_dir, clean_eid)
            fde_events.append_event(
                data_dir,
                clean_eid,
                "signoff.recorded",
                {
                    "scope": "deliverable",
                    "target": f"discovery_brief:v{int(brief['version'])}",
                    "decision": "approved",
                    "actor_email": actor_email,
                    "comment": f"Discovery Brief v{int(brief['version'])} saved (ready_for_ard={bool(gate['ready_for_ard'])})",
                },
                actor=actor_email,
            )
        except fde_discovery.DiscoveryError as exc:
            status_map = {"not_found": 404, "version_conflict": 409, "corrupt": 500}
            return _finish_err(status_map.get(exc.code, 400), exc.code, str(exc))
        return _finish_ok(
            201,
            {"discovery_brief": brief, "version": int(brief["version"]), "versions": versions, "gate": gate},
            {"version": int(brief["version"]), "ready_for_ard": bool(gate["ready_for_ard"])},
        )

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
