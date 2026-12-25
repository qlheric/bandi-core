"""v2.0.0 上下文台账、只读仓库摄取与 AC 级 AI 员工执行闭环 HTTP 处理器。

边界：
- 仅由 `fde_routes_operations.py` 分派，天然同时支持零遗留独立 `v2/fde/http_app.py` 与兼容 `server.py`；
- 强制 engagement scope 校验与 `run_logged_write` 成对审计日志；
- 绝不在 `--portal-only` 监听（18087）暴露。
"""

from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any, Mapping

from v2.fde import ac_worker as fde_ac_worker_mod
from v2.fde import context_ledger as fde_ctx_mod
from v2.fde import repo_intake as fde_repo_intake_mod

from .fde_routes_common import (
    _check_engagement_scope,
    _effective_email,
    run_logged_write,
)


def _is_safe_segment(seg: str) -> bool:
    text = str(seg or "").strip()
    return bool(text) and len(text) <= 128 and not any(bad in text for bad in ("/", "\\", "..", ":"))


def handle_v20_get(
    handler: Any,
    parts: list[str],
    query: Mapping[str, list[str]] | None = None,
) -> bool:
    """分派 v2.0 只读 GET 路由（`context-ledger`、`ac-runs`、`ac-runs/context-preview`）。"""
    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "context-ledger":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        summary = fde_ctx_mod.summarize_context_ledger(Path(handler.app.data_dir), eid)
        handler._send_json(200, {"context_ledger": summary})
        return True

    if len(parts) == 4 and parts[:2] == ["fde", "engagements"] and parts[3] == "ac-runs":
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        summary = fde_ac_worker_mod.summarize_ac_runs(Path(handler.app.data_dir), eid)
        handler._send_json(200, {"ac_runs_summary": summary})
        return True

    if (
        len(parts) == 5
        and parts[:2] == ["fde", "engagements"]
        and parts[3:] == ["ac-runs", "context-preview"]
    ):
        eid = urllib.parse.unquote(parts[2])
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        ac_id = (((query or {}).get("ac_id") or [""])[0] or "").strip()
        try:
            pack = fde_ac_worker_mod.build_ac_context_bundle(Path(handler.app.data_dir), eid, ac_id)
        except fde_ac_worker_mod.AcWorkerError as exc:
            status = 404 if exc.code in ("not_found", "ac_not_found") else (409 if exc.code in ("ard_missing", "corrupt") else 400)
            handler._send_coded_error(status, exc.code, str(exc))
            return True
        handler._send_json(200, {"context_preview": pack})
        return True

    return False


def handle_v20_write(handler: Any, parts: list[str], body: Mapping[str, Any]) -> bool:
    """分派 v2.0 POST 写路由（`intake-repo`、`context-ledger/*`、`ac-runs/*`）。"""
    if len(parts) < 4 or parts[:2] != ["fde", "engagements"]:
        return False
    eid = urllib.parse.unquote(parts[2])
    tail = parts[3:]

    if tail == ["intake-repo"]:
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        _serve_intake_repo(handler, eid, body)
        return True

    if tail and tail[0] == "context-ledger":
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        return _dispatch_context_write(handler, eid, tail[1:], body)

    if tail and tail[0] == "ac-runs":
        if not _is_safe_segment(eid):
            handler._send_coded_error(400, "invalid", "engagement_id 非法")
            return True
        if not _check_engagement_scope(handler, eid):
            return True
        return _dispatch_ac_run_write(handler, eid, tail[1:], body)

    return False


def _serve_intake_repo(handler: Any, eid: str, body: Mapping[str, Any]) -> None:
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    run_logged_write(
        handler,
        "fde.repo.intake",
        {"engagement_id": eid[:120], "apply": bool(data.get("apply", False))},
        domain_errors=(fde_repo_intake_mod.RepoIntakeError, fde_ctx_mod.ContextLedgerError),
        fn=lambda ctx: fde_repo_intake_mod.intake_repo(
            Path(handler.app.data_dir),
            eid,
            data.get("repo_path", ""),
            apply=bool(data.get("apply", False)),
            actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            max_files=int(data.get("max_files") or fde_repo_intake_mod.MAX_SCAN_FILES),
        ),
        after_fn=lambda res: {
            "engagement_id": eid[:120],
            "scanned_files_count": res["scanned_files_count"],
            "applied": res["applied"],
        },
        response_fn=lambda res: {"intake_result": res},
    )


def _dispatch_context_write(handler: Any, eid: str, sub: list[str], body: Mapping[str, Any]) -> bool:
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    errs = (fde_ctx_mod.ContextLedgerError,)

    if sub == ["sources"]:
        run_logged_write(
            handler,
            "fde.context.source.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_raw_source(
                Path(handler.app.data_dir),
                eid,
                kind=data.get("kind", "repo_doc"),
                title=data.get("title", ""),
                ref=data.get("ref", ""),
                sha256=data.get("sha256", ""),
                bytes_size=int(data.get("bytes_size") or 0),
                excerpt=data.get("excerpt", ""),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"source_id": res["raw_source"]["source_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if sub == ["facts"]:
        run_logged_write(
            handler,
            "fde.context.fact.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_business_fact(
                Path(handler.app.data_dir),
                eid,
                category=data.get("category", "business_rule"),
                statement=data.get("statement", ""),
                source_refs=data.get("source_refs") or (),
                linked_ac_ids=data.get("linked_ac_ids") or (),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"fact_id": res["business_fact"]["fact_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "facts" and sub[2] == "revise":
        fid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.fact.revise",
            {"engagement_id": eid[:120], "fact_id": fid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.revise_business_fact(
                Path(handler.app.data_dir),
                eid,
                fid,
                new_statement=data.get("new_statement", ""),
                reason=data.get("reason", ""),
                source_refs=data.get("source_refs"),
                linked_ac_ids=data.get("linked_ac_ids"),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"fact_id": res["business_fact"]["fact_id"], "has_alert": bool(res.get("impact_alert"))},
            response_fn=lambda res: res,
        )
        return True

    if sub == ["assumptions"]:
        run_logged_write(
            handler,
            "fde.context.assumption.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_assumption(
                Path(handler.app.data_dir),
                eid,
                statement=data.get("statement", ""),
                verification_plan=data.get("verification_plan", ""),
                linked_ac_ids=data.get("linked_ac_ids") or (),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"assumption_id": res["assumption"]["assumption_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "assumptions" and sub[2] == "resolve":
        aid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.assumption.resolve",
            {"engagement_id": eid[:120], "assumption_id": aid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.resolve_assumption(
                Path(handler.app.data_dir),
                eid,
                aid,
                action=data.get("action", "promote"),
                note=data.get("note", ""),
                fact_category=data.get("fact_category", "business_rule"),
                source_refs=data.get("source_refs") or (),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"status": res["assumption"]["status"]},
            response_fn=lambda res: res,
        )
        return True

    if sub == ["questions"]:
        run_logged_write(
            handler,
            "fde.context.question.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_open_question(
                Path(handler.app.data_dir),
                eid,
                question=data.get("question", ""),
                owner=data.get("owner", "client_dri"),
                severity=data.get("severity", "normal"),
                linked_ac_ids=data.get("linked_ac_ids") or (),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"question_id": res["open_question"]["question_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "questions" and sub[2] == "resolve":
        qid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.question.resolve",
            {"engagement_id": eid[:120], "question_id": qid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.resolve_open_question(
                Path(handler.app.data_dir),
                eid,
                qid,
                resolution=data.get("resolution", ""),
                promote_to_fact=bool(data.get("promote_to_fact", True)),
                record_confirmed=bool(data.get("record_confirmed", False)),
                fact_category=data.get("fact_category", "business_rule"),
                source_refs=data.get("source_refs") or (),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"status": res["open_question"]["status"]},
            response_fn=lambda res: res,
        )
        return True

    if sub == ["confirmed"]:
        run_logged_write(
            handler,
            "fde.context.confirmed.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_confirmed_record(
                Path(handler.app.data_dir),
                eid,
                title=data.get("title", ""),
                decision=data.get("decision", ""),
                scope_impact=data.get("scope_impact", ""),
                confirmed_by=data.get("confirmed_by") or _effective_email(ctx, "", fallback="client_dri"),
                source_refs=data.get("source_refs") or (),
                linked_ac_ids=data.get("linked_ac_ids") or (),
            ),
            after_fn=lambda res: {"record_id": res["confirmed_record"]["record_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if sub == ["interfaces"]:
        run_logged_write(
            handler,
            "fde.context.interface.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_system_interface(
                Path(handler.app.data_dir),
                eid,
                system_name=data.get("system_name", ""),
                interface_ref=data.get("interface_ref", ""),
                protocol=data.get("protocol", "rest"),
                access_mode=data.get("access_mode", "read_only"),
                data_level=data.get("data_level", "L2"),
                approval_policy=data.get("approval_policy", ""),
                notes=data.get("notes", ""),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"interface_id": res["system_interface"]["interface_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if sub == ["prototypes"]:
        run_logged_write(
            handler,
            "fde.context.prototype.add",
            {"engagement_id": eid[:120]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_prototype(
                Path(handler.app.data_dir),
                eid,
                title=data.get("title", ""),
                artifact_ref=data.get("artifact_ref", ""),
                artifact_sha256=data.get("artifact_sha256", ""),
                notes=data.get("notes", ""),
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
            ),
            after_fn=lambda res: {"prototype_id": res["prototype"]["prototype_id"]},
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 3 and sub[0] == "prototypes" and sub[2] == "feedback":
        pid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.prototype.feedback",
            {"engagement_id": eid[:120], "prototype_id": pid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.add_prototype_feedback(
                Path(handler.app.data_dir),
                eid,
                pid,
                reviewer=data.get("reviewer") or _effective_email(ctx, "", fallback="client_dri"),
                summary=data.get("summary", ""),
                decision_impact=data.get("decision_impact", ""),
                promote_to_confirmed=bool(data.get("promote_to_confirmed", False)),
                linked_ac_ids=data.get("linked_ac_ids") or (),
            ),
            after_fn=lambda res: {"note_id": res["feedback"]["note_id"]},
            response_fn=lambda res: res,
        )
        return True

    if len(sub) == 3 and sub[0] == "impacts" and sub[2] == "clear":
        aid = urllib.parse.unquote(sub[1])
        run_logged_write(
            handler,
            "fde.context.impact.clear",
            {"engagement_id": eid[:120], "alert_id": aid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ctx_mod.clear_impact_alert(
                Path(handler.app.data_dir),
                eid,
                aid,
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
                note=data.get("note", ""),
            ),
            after_fn=lambda res: {"status": res["impact_alert"]["status"]},
            response_fn=lambda res: res,
        )
        return True

    return False


def _dispatch_ac_run_write(handler: Any, eid: str, sub: list[str], body: Mapping[str, Any]) -> bool:
    data: Mapping[str, Any] = body if isinstance(body, Mapping) else {}
    errs = (fde_ac_worker_mod.AcWorkerError,)

    if sub == ["dispatch"]:
        run_logged_write(
            handler,
            "fde.ac_run.dispatch",
            {"engagement_id": eid[:120], "ac_id": str(data.get("ac_id") or "")[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ac_worker_mod.dispatch_ac_run(
                Path(handler.app.data_dir),
                eid,
                ac_id=data.get("ac_id", ""),
                mode=data.get("mode", "deterministic_workspace_check"),
                fde_role=data.get("fde_role", "builder"),
                instruction=data.get("instruction", ""),
                workspace=data.get("workspace") or None,
                search_query=data.get("search_query", ""),
                pinned_agent_id=data.get("pinned_agent_id", ""),
                external_receipt=data.get("external_receipt") if isinstance(data.get("external_receipt"), Mapping) else None,
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
                max_steps=int(data.get("max_steps") or 4),
            ),
            after_fn=lambda res: {
                "run_id": res["ac_run"]["run_id"],
                "status": res["ac_run"]["status"],
            },
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    if len(sub) == 2 and sub[1] == "review":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        run_logged_write(
            handler,
            "fde.ac_run.review",
            {"engagement_id": eid[:120], "run_id": rid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ac_worker_mod.review_ac_run(
                Path(handler.app.data_dir),
                eid,
                rid,
                decision=data.get("decision", ""),
                review_note=data.get("review_note", ""),
                reviewer_actor=_effective_email(ctx, data.get("reviewer_actor", ""), fallback="reviewer@local"),
                reviewer_agent_id=data.get("reviewer_agent_id", ""),
                new_open_questions=data.get("new_open_questions") or (),
                sync_questions=bool(data.get("sync_questions", True)),
            ),
            after_fn=lambda res: {
                "run_id": rid[:64],
                "decision": res["review"]["decision"],
                "event_id": res["review"]["event_id"],
            },
            response_fn=lambda res: res,
        )
        return True

    if len(sub) == 2 and sub[1] == "promote":
        rid = urllib.parse.unquote(sub[0])
        if not _is_safe_segment(rid):
            handler._send_coded_error(400, "invalid", "run_id 非法")
            return True
        run_logged_write(
            handler,
            "fde.ac_run.promote",
            {"engagement_id": eid[:120], "run_id": rid[:64]},
            domain_errors=errs,
            fn=lambda ctx: fde_ac_worker_mod.promote_ac_run_to_evidence(
                Path(handler.app.data_dir),
                eid,
                rid,
                actor=_effective_email(ctx, data.get("actor", ""), fallback="fde@local"),
                evidence_id=data.get("evidence_id", ""),
                kind=data.get("kind", "report"),
            ),
            after_fn=lambda res: {
                "run_id": rid[:64],
                "evidence_id": res["evidence"]["evidence_id"],
            },
            response_fn=lambda res: res,
            ok_status=201,
        )
        return True

    return False
