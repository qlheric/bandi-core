"""v2.0.0 CLI 子命令：只读仓库摄取（intake-repo）、结构化上下文台账（context-*）与 AC 级 AI 员工闭环（ac-*）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from v2.fde import ac_worker as fde_ac_worker
from v2.fde import context_ledger as fde_ctx
from v2.fde import repo_intake as fde_repo_intake

from .common import emit


def register_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    p_ir = sub.add_parser("intake-repo", parents=[common], help="严格只读扫描目标本地代码库并产出上下文/ARD/证据候选草稿（v2.0.0）")
    p_ir.add_argument("engagement")
    p_ir.add_argument("--repo", required=True, help="目标本地只读仓库目录路径")
    p_ir.add_argument("--apply", action="store_true", default=False, help="将去重候选写入 context-ledger.json（绝不自动锁 ARD）")
    p_ir.add_argument("--actor", default="fde@local")
    p_ir.add_argument("--max-files", type=int, default=fde_repo_intake.MAX_SCAN_FILES)

    p_cs = sub.add_parser("context-show", parents=[common], help="查看项目四层业务上下文与三态台账摘要")
    p_cs.add_argument("engagement")

    p_cf = sub.add_parser("context-add-fact", parents=[common], help="登记一条带依据的业务事实（现有事实）")
    p_cf.add_argument("engagement")
    p_cf.add_argument("--category", default="business_rule", choices=fde_ctx.FACT_CATEGORIES)
    p_cf.add_argument("--statement", required=True)
    p_cf.add_argument("--source", action="append", default=[])
    p_cf.add_argument("--ac", action="append", default=[])
    p_cf.add_argument("--actor", default="fde@local")

    p_crf = sub.add_parser("context-revise-fact", parents=[common], help="订正业务事实并自动触发关联 AC 影响回查提醒")
    p_crf.add_argument("engagement")
    p_crf.add_argument("fact_id")
    p_crf.add_argument("--statement", required=True)
    p_crf.add_argument("--reason", required=True)
    p_crf.add_argument("--actor", default="fde@local")

    p_cq = sub.add_parser("context-add-question", parents=[common], help="登记一条待确认问题")
    p_cq.add_argument("engagement")
    p_cq.add_argument("--question", required=True)
    p_cq.add_argument("--owner", default="client_dri")
    p_cq.add_argument("--severity", default="normal", choices=fde_ctx.QUESTION_SEVERITIES)
    p_cq.add_argument("--ac", action="append", default=[])
    p_cq.add_argument("--actor", default="fde@local")

    p_crq = sub.add_parser("context-resolve-question", parents=[common], help="确认并关闭一条待确认问题（默认转正为业务事实）")
    p_crq.add_argument("engagement")
    p_crq.add_argument("question_id")
    p_crq.add_argument("--resolution", required=True)
    p_crq.add_argument("--no-promote-fact", action="store_true", default=False)
    p_crq.add_argument("--confirmed", action="store_true", default=False)
    p_crq.add_argument("--actor", default="fde@local")

    p_ci = sub.add_parser("context-add-interface", parents=[common], help="登记已有系统读/写接口边界（write_action 须填 --approval-policy）")
    p_ci.add_argument("engagement")
    p_ci.add_argument("--system", required=True)
    p_ci.add_argument("--ref", required=True)
    p_ci.add_argument("--protocol", default="rest", choices=fde_ctx.INTERFACE_PROTOCOLS)
    p_ci.add_argument("--access-mode", default="read_only", choices=fde_ctx.INTERFACE_ACCESS_MODES)
    p_ci.add_argument("--data-level", default="L2", choices=fde_ctx.DATA_LEVELS)
    p_ci.add_argument("--approval-policy", default="")
    p_ci.add_argument("--notes", default="")
    p_ci.add_argument("--actor", default="fde@local")

    p_cp = sub.add_parser("context-add-prototype", parents=[common], help="登记早期快速交互原型验证件")
    p_cp.add_argument("engagement")
    p_cp.add_argument("--title", required=True)
    p_cp.add_argument("--ref", required=True)
    p_cp.add_argument("--sha256", default="")
    p_cp.add_argument("--notes", default="")
    p_cp.add_argument("--actor", default="fde@local")

    p_ad = sub.add_parser("ac-dispatch", parents=[common], help="装配四层上下文并按 AC 派发受控 AI 员工执行（v2.0.0）")
    p_ad.add_argument("engagement")
    p_ad.add_argument("--ac", required=True, help="目标 AC ID")
    p_ad.add_argument("--mode", default="deterministic_workspace_check", choices=fde_ac_worker.EXECUTION_MODES)
    p_ad.add_argument("--role", default="builder")
    p_ad.add_argument("--instruction", default="")
    p_ad.add_argument("--workspace", default="")
    p_ad.add_argument("--search-query", default="")
    p_ad.add_argument("--pin-agent", default="")
    p_ad.add_argument("--receipt-file", default="", help="external_cli_receipt 模式（仅 L1）传入 JSON 回执文件")
    p_ad.add_argument("--actor", default="fde@local")

    p_ar = sub.add_parser("ac-review", parents=[common], help="对 AC 执行记录进行跨模型家族 + 独立复核人 SoD 复核")
    p_ar.add_argument("engagement")
    p_ar.add_argument("run_id")
    p_ar.add_argument("--decision", required=True, choices=fde_ac_worker.REVIEW_DECISIONS)
    p_ar.add_argument("--note", required=True)
    p_ar.add_argument("--reviewer", required=True, help="独立复核人标识（不可与派单人相同）")
    p_ar.add_argument("--reviewer-agent", default="")
    p_ar.add_argument("--question", action="append", default=[])

    p_ap = sub.add_parser("ac-promote", parents=[common], help="将已通过跨家族复核的 AC 执行记录晋升为内部 AC 绑定 Evidence")
    p_ap.add_argument("engagement")
    p_ap.add_argument("run_id")
    p_ap.add_argument("--evidence-id", default="")
    p_ap.add_argument("--kind", default="report")
    p_ap.add_argument("--actor", default="fde@local")


def dispatch(args: argparse.Namespace, data_dir: Path, as_json: bool) -> int | None:
    cmd = args.cmd
    if cmd == "intake-repo":
        res = fde_repo_intake.intake_repo(
            data_dir,
            args.engagement,
            args.repo,
            apply=bool(args.apply),
            actor=args.actor,
            max_files=int(args.max_files),
        )
        emit(
            {"intake_result": res},
            as_json,
            f"只读摄取完成（{res['repo_name']}）：scanned={res['scanned_files_count']} sources={len(res['raw_sources_draft'])} ac_drafts={len(res['ard_ac_drafts'])} evidence={len(res['evidence_drafts'])} receipts={len(res['external_receipt_candidates'])} applied={res['applied']}",
        )
        return 0

    if cmd == "context-show":
        summary = fde_ctx.summarize_context_ledger(data_dir, args.engagement)
        emit(
            {"context_ledger": summary},
            as_json,
            f"上下文台账（{args.engagement}）：status={summary['status']} sources={summary['raw_sources_count']} facts={summary['active_facts_count']} assumptions={summary['open_assumptions_count']} questions={summary['open_questions_count']} alerts={summary['open_impact_alerts_count']}",
        )
        return 0

    if cmd == "context-add-fact":
        res = fde_ctx.add_business_fact(
            data_dir,
            args.engagement,
            category=args.category,
            statement=args.statement,
            source_refs=args.source,
            linked_ac_ids=args.ac,
            actor=args.actor,
        )
        emit(res, as_json, f"已登记业务事实 {res['business_fact']['fact_id']}")
        return 0

    if cmd == "context-revise-fact":
        res = fde_ctx.revise_business_fact(
            data_dir,
            args.engagement,
            args.fact_id,
            new_statement=args.statement,
            reason=args.reason,
            actor=args.actor,
        )
        alert = res.get("impact_alert")
        emit(
            res,
            as_json,
            f"已订正事实 {args.fact_id} → {res['business_fact']['fact_id']}"
            + (f"（触发 AC 影响回查：{','.join(alert['impacted_ac_ids'])}）" if alert else ""),
        )
        return 0

    if cmd == "context-add-question":
        res = fde_ctx.add_open_question(
            data_dir,
            args.engagement,
            question=args.question,
            owner=args.owner,
            severity=args.severity,
            linked_ac_ids=args.ac,
            actor=args.actor,
        )
        emit(res, as_json, f"已登记待确认问题 {res['open_question']['question_id']}")
        return 0

    if cmd == "context-resolve-question":
        res = fde_ctx.resolve_open_question(
            data_dir,
            args.engagement,
            args.question_id,
            resolution=args.resolution,
            promote_to_fact=not bool(args.no_promote_fact),
            record_confirmed=bool(args.confirmed),
            actor=args.actor,
        )
        emit(res, as_json, f"已确认关闭问题 {args.question_id}")
        return 0

    if cmd == "context-add-interface":
        res = fde_ctx.add_system_interface(
            data_dir,
            args.engagement,
            system_name=args.system,
            interface_ref=args.ref,
            protocol=args.protocol,
            access_mode=args.access_mode,
            data_level=args.data_level,
            approval_policy=args.approval_policy,
            notes=args.notes,
            actor=args.actor,
        )
        emit(res, as_json, f"已登记系统接口 {res['system_interface']['interface_id']} ({args.access_mode})")
        return 0

    if cmd == "context-add-prototype":
        res = fde_ctx.add_prototype(
            data_dir,
            args.engagement,
            title=args.title,
            artifact_ref=args.ref,
            artifact_sha256=args.sha256,
            notes=args.notes,
            actor=args.actor,
        )
        emit(res, as_json, f"已登记交互原型 {res['prototype']['prototype_id']}")
        return 0

    if cmd == "ac-dispatch":
        ext_rec = None
        if args.receipt_file:
            ext_rec = json.loads(Path(args.receipt_file).read_text(encoding="utf-8"))
        res = fde_ac_worker.dispatch_ac_run(
            data_dir,
            args.engagement,
            ac_id=args.ac,
            mode=args.mode,
            fde_role=args.role,
            instruction=args.instruction,
            workspace=args.workspace or None,
            search_query=args.search_query,
            pinned_agent_id=args.pin_agent,
            external_receipt=ext_rec,
            actor=args.actor,
        )
        r = res["ac_run"]
        emit(
            res,
            as_json,
            f"AC 派单完成 {r['run_id']}（ac={r['ac_id']}, agent={r['builder_agent_id']}, ctx={r['context_sha256'][:12]}, sha={r['artifact_sha256'][:12]}）",
        )
        return 0

    if cmd == "ac-review":
        res = fde_ac_worker.review_ac_run(
            data_dir,
            args.engagement,
            args.run_id,
            decision=args.decision,
            review_note=args.note,
            reviewer_actor=args.reviewer,
            reviewer_agent_id=args.reviewer_agent,
            new_open_questions=args.question,
        )
        rv = res["review"]
        emit(
            res,
            as_json,
            f"AC 复核完成 {args.run_id}（decision={rv['decision']}, reviewer_agent={rv['reviewer_agent_id']}, event={rv['event_id']}）",
        )
        return 0

    if cmd == "ac-promote":
        res = fde_ac_worker.promote_ac_run_to_evidence(
            data_dir,
            args.engagement,
            args.run_id,
            actor=args.actor,
            evidence_id=args.evidence_id,
            kind=args.kind,
        )
        emit(
            res,
            as_json,
            f"已晋升为内部 AC 绑定证据 {res['evidence']['evidence_id']}（ac={res['ac_run']['ac_id']}, visibility=internal）",
        )
        return 0

    return None
