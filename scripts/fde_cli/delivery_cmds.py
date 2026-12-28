"""FDE CLI 路由/评测/巡检域子命令：Agent Routing / Capability Packs / Dispatch Plan / EvalRun / Portfolio / Patrol。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .common import emit, lazy_module

fde_agent_routing = lazy_module("v2.fde.agent_routing")
fde_cap_packs = lazy_module("v2.fde.capability_packs")
fde_dispatch = lazy_module("v2.fde.dispatch_bridge")
fde_eval_evidence = lazy_module("v2.fde.eval_evidence")
fde_patrol = lazy_module("v2.fde.operate_patrol")
fde_portfolio = lazy_module("v2.fde.portfolio")


def register_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    sub.add_parser("agent-list", parents=[common], help="列出五岗位 AI 员工卡与状态（D-022/D-024）")

    p_ag_reg = sub.add_parser("agent-register", parents=[common], help="注册新 AI 员工卡（初始强制 candidate）")
    p_ag_reg.add_argument("--id", required=True)
    p_ag_reg.add_argument("--name", required=True)
    p_ag_reg.add_argument("--family", required=True)
    p_ag_reg.add_argument("--deployment", default="cloud", choices=("cloud", "local"))
    p_ag_reg.add_argument("--max-data-level", default="L1", choices=("L1", "L2", "L3"))
    p_ag_reg.add_argument(
        "--capability",
        action="append",
        required=True,
        choices=("fde_lead", "discovery_ard", "builder", "independent_reviewer", "ops_handover"),
    )
    p_ag_reg.add_argument("--readonly-only", action="store_true", default=False)
    p_ag_reg.add_argument("--cost-tier", default="medium", choices=("low", "medium", "high"))
    p_ag_reg.add_argument("--executor-ref", default="", help="可选底层执行器标识（本地隔离建议 worker:local-*）")

    p_ag_tr = sub.add_parser("agent-transition", parents=[common], help="跃迁 AI 员工状态（candidate→verified→active→degraded→retired）")
    p_ag_tr.add_argument("agent_id")
    p_ag_tr.add_argument("--to", required=True, choices=("verified", "active", "degraded", "retired"))
    p_ag_tr.add_argument("--actor", default="fde@local")
    p_ag_tr.add_argument("--reason", default="")
    p_ag_tr.add_argument("--eval-suite", default="")
    p_ag_tr.add_argument("--pass-rate", type=float, default=None)
    p_ag_tr.add_argument("--reviewed-by", default="")
    p_ag_tr.add_argument("--eval-artifact-sha256", default="")
    p_ag_tr.add_argument("--eval-artifact-path", default="")

    p_ag_rt = sub.add_parser("agent-route", parents=[common], help="按岗位、数据分级与跨家族硬门路由 AI 员工")
    p_ag_rt.add_argument("--role", required=True, choices=("fde_lead", "discovery_ard", "builder", "independent_reviewer", "ops_handover"))
    p_ag_rt.add_argument("--data-level", default="L3", choices=("L1", "L2", "L3"))
    p_ag_rt.add_argument("--builder-family", default="")
    p_ag_rt.add_argument("--pin", default="")
    p_ag_rt.add_argument("--low-cost", action="store_true", default=False)

    p_cp = sub.add_parser("capability-packs", parents=[common], help="列出 D-023 五岗位能力包（可选挂载 SuperBrain 只读指针）")
    p_cp.add_argument("--include-knowledge", action="store_true", default=False)

    p_dp = sub.add_parser("dispatch-plan", parents=[common], help="按 Engagement 权威密级、Draft 门与能力包生成真派单计划")
    p_dp.add_argument("engagement")
    p_dp.add_argument("--role", required=True, choices=("fde_lead", "discovery_ard", "builder", "independent_reviewer", "ops_handover"))
    p_dp.add_argument("--task-type", default="")
    p_dp.add_argument("--requested-write", action="store_true", default=False)
    p_dp.add_argument("--builder-family", default="")
    p_dp.add_argument("--pin", default="")
    p_dp.add_argument("--low-cost", action="store_true", default=False)

    p_evr = sub.add_parser("eval-run", parents=[common], help="执行版本化确定性 EvalRun 并产真实 SHA-256 账本（D-022/D-028）")
    p_evr.add_argument("engagement")
    p_evr.add_argument("--run-id", required=True)
    p_evr.add_argument("--suite", required=True)
    p_evr.add_argument("--suite-version", default="1.0.0")
    p_evr.add_argument("--cases", required=True, help="评测用例 JSON 文件（数组或含 cases 键的对象）")
    p_evr.add_argument("--workspace", required=True, help="被评测只读工作区目录")
    p_evr.add_argument("--baseline", default="")
    p_evr.add_argument("--target-agent", default="")
    p_evr.add_argument("--ac", action="append", default=[])
    p_evr.add_argument("--record-evidence", action="store_true", default=False)
    p_evr.add_argument("--actor", default="fde@local")

    p_evp = sub.add_parser("eval-promote-agent", parents=[common], help="凭已验真 EvalRun 晋级候选 AI 员工至 verified")
    p_evp.add_argument("engagement")
    p_evp.add_argument("run_id")
    p_evp.add_argument("--agent-id", required=True)
    p_evp.add_argument("--actor", required=True)
    p_evp.add_argument("--reviewed-by", required=True)
    p_evp.add_argument("--reason", default="")

    p_evev = sub.add_parser("eval-record-evidence", parents=[common], help="凭已验真全通 EvalRun 补登记内部 AC 证据")
    p_evev.add_argument("engagement")
    p_evev.add_argument("run_id")
    p_evev.add_argument("--ac", action="append", required=True)
    p_evev.add_argument("--actor", default="fde@local")

    p_pf = sub.add_parser("portfolio", parents=[common], help="查看多项目经营驾驶舱与优先行动队列（D-011/D-035）")
    p_pf.add_argument("--scope", action="append", default=None, help="可选过滤 Engagement ID 白名单")

    p_pc = sub.add_parser("patrol-config", parents=[common], help="配置项目级 Operate 自动回归巡检（工作区囚禁在项目目录内）")
    p_pc.add_argument("engagement")
    p_pc.add_argument("--suite", required=True)
    p_pc.add_argument("--cases", required=True, help="确定性用例 JSON 文件")
    p_pc.add_argument("--workspace-subdir", default="")
    p_pc.add_argument("--schedule", default="daily", choices=("manual", "daily", "weekly"))
    p_pc.add_argument("--min-pass-rate", type=float, default=1.0)
    p_pc.add_argument("--disabled", action="store_true", default=False)
    p_pc.add_argument("--no-notify", action="store_true", default=False)
    p_pc.add_argument("--owner", default="fde@local")

    p_pr = sub.add_parser("patrol-run", parents=[common], help="执行单项目 Operate 确定性回归巡检")
    p_pr.add_argument("engagement")
    p_pr.add_argument("--patrol-id", default="")
    p_pr.add_argument("--actor", default="patrol@local")
    p_pr.add_argument("--no-notify", action="store_true", default=False)

    p_pp = sub.add_parser("patrol-portfolio", parents=[common], help="批量执行全授权组合已启用项目的回归巡检")
    p_pp.add_argument("--scope", action="append", default=None)
    p_pp.add_argument("--actor", default="patrol@local")
    p_pp.add_argument("--no-notify", action="store_true", default=False)


def dispatch(args: argparse.Namespace, data_dir: Path, as_json: bool) -> int | None:
    cmd = args.cmd
    if cmd == "agent-list":
        payload = fde_agent_routing.list_agent_cards(data_dir)
        emit(payload, as_json, f"AI 员工卡共 {len(payload['agents'])} 张（source={payload['source']}）")
        return 0

    if cmd == "agent-register":
        card = fde_agent_routing.register_agent_card(
            data_dir,
            agent_id=args.id,
            display_name=args.name,
            model_family=args.family,
            deployment=args.deployment,
            max_data_level=args.max_data_level,
            capabilities=args.capability,
            readonly_only=bool(args.readonly_only),
            cost_tier=args.cost_tier,
            executor_ref=args.executor_ref,
        )
        emit({"agent": card}, as_json, f"已注册员工卡 {card['agent_id']}（status={card['status']}）")
        return 0

    if cmd == "agent-transition":
        card = fde_agent_routing.transition_agent_status(
            data_dir,
            args.agent_id,
            target_status=args.to,
            actor=args.actor,
            reason=args.reason,
            eval_suite_ref=args.eval_suite,
            pass_rate=args.pass_rate,
            reviewed_by=args.reviewed_by,
            eval_artifact_sha256=args.eval_artifact_sha256,
            eval_artifact_path=args.eval_artifact_path,
        )
        emit({"agent": card}, as_json, f"已将 {card['agent_id']} 状态跃迁至 {card['status']}")
        return 0

    if cmd == "agent-route":
        res = fde_agent_routing.select_agent_for_role(
            data_dir,
            role=args.role,
            data_level=args.data_level,
            builder_model_family=args.builder_family,
            pinned_agent_id=args.pin,
            prefer_low_cost=bool(args.low_cost),
        )
        emit({"routing": res}, as_json, f"路由结果：{res['selected']['agent_id']}（family={res['selected']['model_family']}, mode={res['selection_mode']}）")
        return 0

    if cmd == "capability-packs":
        payload = fde_cap_packs.list_capability_packs(include_knowledge=bool(args.include_knowledge))
        emit(payload, as_json, f"D-023 五岗位能力包共 {payload['count']} 个")
        return 0

    if cmd == "dispatch-plan":
        plan = fde_dispatch.resolve_fde_dispatch(
            data_dir,
            engagement_id=args.engagement,
            fde_role=args.role,
            task_type=args.task_type,
            requested_write=bool(args.requested_write),
            builder_model_family=args.builder_family,
            pinned_agent_id=args.pin,
            prefer_low_cost=bool(args.low_cost),
        )
        emit(
            {"dispatch_plan": plan},
            as_json,
            f"真派单计划：{plan['selected_agent']['agent_id']} → {plan['executor']}（level={plan['effective_data_level']}, pack={plan['capability_pack']['pack_sha256']}）",
        )
        return 0

    if cmd == "eval-run":
        raw_cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
        cases_list = raw_cases.get("cases") if isinstance(raw_cases, dict) else raw_cases
        res = fde_eval_evidence.execute_eval_run(
            data_dir,
            args.engagement,
            run_id=args.run_id,
            suite_name=args.suite,
            suite_version=args.suite_version,
            workspace=Path(args.workspace),
            cases=cases_list or [],
            baseline_run_id=args.baseline,
            target_agent_id=args.target_agent,
            ac_ids=args.ac,
            actor=args.actor,
            auto_record_evidence=bool(args.record_evidence),
        )
        er = res["eval_run"]
        emit(
            res,
            as_json,
            f"EvalRun {er['run_id']} 完成：verdict={er['verdict']} pass_rate={er['pass_rate']} sha256={er['artifact_sha256'][:12]}",
        )
        return 0

    if cmd == "eval-promote-agent":
        res = fde_eval_evidence.promote_agent_with_eval_run(
            data_dir,
            args.engagement,
            args.run_id,
            agent_id=args.agent_id,
            actor=args.actor,
            reviewed_by=args.reviewed_by,
            reason=args.reason,
        )
        emit(
            res,
            as_json,
            f"已凭 EvalRun {res['eval_run_id']} 晋级 {res['agent']['agent_id']} → {res['agent']['status']}（pass_rate={res['pass_rate']}）",
        )
        return 0

    if cmd == "eval-record-evidence":
        ev = fde_eval_evidence.record_evidence_from_eval_run(
            data_dir,
            args.engagement,
            args.run_id,
            ac_ids=args.ac,
            actor=args.actor,
        )
        emit(
            {"evidence": ev},
            as_json,
            f"已凭 EvalRun {args.run_id} 补登记内部证据 {ev['evidence_id']}（AC={','.join(ev['ac_ids'])}）",
        )
        return 0

    if cmd == "portfolio":
        summary = fde_portfolio.build_portfolio_summary(
            data_dir, allowed_engagements=args.scope,
        )
        emit(
            {"portfolio": summary},
            as_json,
            f"经营驾驶舱：项目 {summary['total_engagements']} 个（异常 {summary['corrupt_count']}），行动队列 {summary['attention_count']} 项，release_ready={summary['gates_health']['release_ready_count']}",
        )
        return 0

    if cmd == "patrol-config":
        raw_cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
        cases_list = raw_cases.get("cases") if isinstance(raw_cases, dict) else raw_cases
        cfg = fde_patrol.save_patrol_config(
            data_dir,
            args.engagement,
            suite_name=args.suite,
            cases=cases_list or [],
            workspace_subdir=args.workspace_subdir,
            schedule=args.schedule,
            min_pass_rate=args.min_pass_rate,
            enabled=not bool(args.disabled),
            notify_on_alert=not bool(args.no_notify),
            owner=args.owner,
            updated_by=args.owner,
        )
        emit(
            {"patrol_config": cfg},
            as_json,
            f"已保存 {args.engagement} 巡检配置（suite={cfg['suite_name']}, schedule={cfg['schedule']}, enabled={cfg['enabled']}）",
        )
        return 0

    if cmd == "patrol-run":
        res = fde_patrol.run_engagement_patrol(
            data_dir,
            args.engagement,
            patrol_id=args.patrol_id,
            actor=args.actor,
            notify=False if args.no_notify else None,
        )
        pr = res["patrol_run"]
        emit(
            res,
            as_json,
            f"巡检 {pr['patrol_id']} 完成：status={pr['status']} pass_rate={pr['pass_rate']} sha256={pr['artifact_sha256'][:12]}",
        )
        return 0

    if cmd == "patrol-portfolio":
        res = fde_patrol.run_portfolio_patrol(
            data_dir,
            allowed_engagements=args.scope,
            actor=args.actor,
            notify=False if args.no_notify else None,
        )
        emit(
            {"portfolio_patrol": res},
            as_json,
            f"组合巡检完成：执行 {res['executed_count']} 个（健康 {res['healthy_count']} / 告警 {res['alert_count']} / 跳过 {res['skipped_count']} / 错误 {res['error_count']}）",
        )
        return 0

    return None
