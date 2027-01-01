"""FDE CLI 核心交付域子命令：Engagement / ARD / Evidence / Packet / Manifest / Handover / POC / Shadow / DataOpp / Scorecard / Quota / D-031 Index。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .common import emit, lazy_module

fde_api = lazy_module("v2.fde.api")
fde_clauses = lazy_module("v2.fde.clause_registry")
fde_exec_brief = lazy_module("v2.fde.exec_brief")
fde_quota_realism = lazy_module("v2.fde.change_quota_realism")
fde_data_opp = lazy_module("v2.fde.data_opportunity")
fde_bundle = lazy_module("v2.fde.handover_bundle")
fde_report = lazy_module("v2.fde.handover_report")
fde_index_cache = lazy_module("v2.fde.index_cache")
fde_pg_intake = lazy_module("v2.fde.pg_readonly_intake")
fde_poc_shadow = lazy_module("v2.fde.poc_shadow")
fde_manifest = lazy_module("v2.fde.solution_manifest")
fde_trace = lazy_module("v2.fde.trace")
fde_value_op = lazy_module("v2.fde.value_operate")
fde_writer = lazy_module("v2.fde.writer")


def register_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    p_create = sub.add_parser("create", parents=[common], help="新建 Draft 态 Engagement")
    p_create.add_argument("--tenant", required=True)
    p_create.add_argument("--engagement", required=True)
    p_create.add_argument("--customer", required=True)
    p_create.add_argument("--title", required=True)
    p_create.add_argument("--data-level", default="L3")
    p_create.add_argument("--nda", default="")
    p_create.add_argument("--sow", default="")
    p_create.add_argument("--dri", default="")
    p_create.add_argument("--compliance", default="")
    p_create.add_argument("--activate", action="store_true", default=False, help="齐备 4 项准入材料时一步激活（B-004）")
    p_create.add_argument("--actor", default="fde@local")

    p_act = sub.add_parser("activate", parents=[common], help="D-003 准入校验并激活 Engagement")
    p_act.add_argument("engagement")
    p_act.add_argument("--nda", default="")
    p_act.add_argument("--sow", default="")
    p_act.add_argument("--dri", default="")
    p_act.add_argument("--compliance", default="")
    p_act.add_argument("--actor", default="fde@local")

    p_ard = sub.add_parser("ard-create", parents=[common], help="从 JSON 文件新建下一个版本 ARD")
    p_ard.add_argument("engagement")
    p_ard.add_argument("--input", required=True, help="含 problem/scope/non_goals/acceptance 的 JSON 文件")

    p_lock = sub.add_parser("ard-lock", parents=[common], help="锁定指定或最新 ARD 版本")
    p_lock.add_argument("engagement")
    p_lock.add_argument("--version", type=int, default=None)

    p_ev = sub.add_parser("evidence-add", parents=[common], help="登记内部 Evidence（默认 internal）")
    p_ev.add_argument("engagement")
    p_ev.add_argument("--id", required=True)
    p_ev.add_argument("--ac", action="append", required=True, help="关联 AC ID（可重复）")
    p_ev.add_argument("--kind", required=True)
    p_ev.add_argument("--ref", required=True)
    p_ev.add_argument("--sha256", default="")
    p_ev.add_argument("--fidelity-scale", default="", choices=("", "unknown", "synthetic_demo", "partial_sample", "full_prod_mirror"))
    p_ev.add_argument("--fidelity-surface", default="", choices=("", "unknown", "unit", "api", "cold_browser", "real_schedule"))
    p_ev.add_argument("--fidelity-regime", default="", choices=("", "unknown", "intraday", "post_market", "cross_regime", "n_a"))
    p_ev.add_argument("--dep-lock-verified", action="store_true", default=False)
    p_ev.add_argument("--unverified-gap", action="append", default=[])

    p_inv = sub.add_parser("evidence-invalidate", parents=[common], help="作废既有 Evidence（不删文件）")
    p_inv.add_argument("engagement")
    p_inv.add_argument("evidence_id")
    p_inv.add_argument("--by", required=True)
    p_inv.add_argument("--reason", default="invalidated")

    p_pkt = sub.add_parser("packet-save", parents=[common], help="组装 GoLivePacket（draft/ready）")
    p_pkt.add_argument("engagement")
    p_pkt.add_argument("--evidence", action="append", default=[], help="有效证据 ID（可重复）")
    p_pkt.add_argument("--status", default="ready", choices=("draft", "ready"))

    p_pro = sub.add_parser("promote-task", parents=[common], help="将 done/verified 任务转为内部 Evidence")
    p_pro.add_argument("engagement")
    p_pro.add_argument("task_id")
    p_pro.add_argument("--ac", action="append", default=None, help="覆盖关联 AC ID（可重复）")
    p_pro.add_argument("--kind", default="task_delivery")
    p_pro.add_argument("--id", default="")

    p_tr = sub.add_parser("trace", parents=[common], help="查看 Engagement 的 Task ↔ AC 追溯链")
    p_tr.add_argument("engagement")

    p_ms = sub.add_parser("manifest-save", parents=[common], help="保存 SolutionManifest（D-014/D-015/D-038）")
    p_ms.add_argument("engagement")
    p_ms.add_argument("--version", required=True, help="交付物 SemVer，如 0.1.0")
    p_ms.add_argument("--core-version", required=True, help="班底核心 SemVer，如 0.2.0")
    p_ms.add_argument("--tier", required=True, choices=("L0", "L1", "L2", "L3"), help="定制层级 L0-L3")
    p_ms.add_argument(
        "--kind",
        default="agent_app",
        choices=("agent_app", "workflow", "integration", "mini_system"),
        help="交付类型",
    )
    p_ms.add_argument("--rollback-ref", required=True, help="回滚引用/tag")
    p_ms.add_argument("--runbook-ref", default="", help="Runbook 引用")
    p_ms.add_argument("--extensions-file", default="", help="可选扩展清单 JSON 文件")
    p_ms.add_argument("--notes", default="")
    p_ms.add_argument("--by", default="fde@local")

    p_mshow = sub.add_parser("manifest-show", parents=[common], help="查看 SolutionManifest")
    p_mshow.add_argument("engagement")

    p_hexp = sub.add_parser("handover-export", parents=[common], help="导出可离线验真的交接 ZIP 包")
    p_hexp.add_argument("engagement")
    p_hexp.add_argument("--out", required=True, help="输出 ZIP 文件路径")
    p_hexp.add_argument("--include-internal", action="store_true", default=False, help="可选包含内部证据元数据")

    p_hver = sub.add_parser("handover-verify", parents=[common], help="独立离线验真交接 ZIP 包")
    p_hver.add_argument("bundle_zip", help="待验真的 ZIP 路径")

    p_hrep = sub.add_parser("handover-report", parents=[common], help="导出单文件离线脱敏 HTML 客户交付/验收报告（D-036/D-038）")
    p_hrep.add_argument("engagement")
    p_hrep.add_argument("--out", required=True, help="输出单文件 .html 路径")

    p_hrep_v = sub.add_parser("handover-report-verify", parents=[common], help="独立离线验真单文件 HTML 交付报告 SHA-256 指纹")
    p_hrep_v.add_argument("report_html", help="待验真的 .html 路径")

    p_eb = sub.add_parser("exec-brief", parents=[common], help="导出单文件零外链离线高管决策一页纸 HTML 简报（v4.4）")
    p_eb.add_argument("engagement")
    p_eb.add_argument("--out", required=True, help="输出单文件 .html 路径")
    p_eb.add_argument("--measured-roi", default="", help="可选实测业务收益摘要（绝不虚构默认工时）")

    p_eb_v = sub.add_parser("exec-brief-verify", parents=[common], help="独立离线验真高管一页纸 HTML 简报 SHA-256 指纹与零外链")
    p_eb_v.add_argument("brief_html", help="待验真的 .html 路径")

    p_cr_save = sub.add_parser("clause-registry-save", parents=[common], help="从 JSON 文件保存合同条款↔AC 映射注册表（v4.4 D-065）")
    p_cr_save.add_argument("engagement")
    p_cr_save.add_argument("--input", required=True, help="条款数组或含 clauses 键的 JSON 文件")
    p_cr_save.add_argument("--actor", default="fde@local")

    p_cr_show = sub.add_parser("clause-registry-show", parents=[common], help="只读查看合同条款↔AC 映射注册表")
    p_cr_show.add_argument("engagement")

    p_pg = sub.add_parser("pg-intake-build", parents=[common], help="将只读 PG 采样 JSON 转为脱敏 L3 入场包（待 DBA 复核）")
    p_pg.add_argument("--input", required=True, help="含 tables 与 queries 的采样 JSON 文件")
    p_pg.add_argument("--out-dir", required=True, help="输出五文件入场包目录")
    p_pg.add_argument("--package-id", required=True)
    p_pg.add_argument("--source-system", default="pg-readonly")
    p_pg.add_argument("--owner", default="fde@local")
    p_pg.add_argument("--window-start", required=True)
    p_pg.add_argument("--window-end", required=True)
    p_pg.add_argument("--reviewer", default="fde@local", help="脱敏复核人")

    p_poc = sub.add_parser("poc-save", parents=[common], help="创建/更新 POC Contract（D-043/D-044，默认 14 天）")
    p_poc.add_argument("engagement")
    p_poc.add_argument("--goal", required=True)
    p_poc.add_argument("--falsify", action="append", required=True, help="预先证伪条件（可重复）")
    p_poc.add_argument("--dri", required=True)
    p_poc.add_argument("--lead", required=True)
    p_poc.add_argument("--start-date", required=True, help="YYYY-MM-DD")
    p_poc.add_argument("--days", type=int, default=14)
    p_poc.add_argument("--ext-by", default="", help="超 14 天必填延期审批人")
    p_poc.add_argument("--ext-reason", default="", help="超 14 天必填延期理由")

    p_poc_dec = sub.add_parser("poc-decide", parents=[common], help="由客户 DRI 与 FDE Lead 联合落定 POC 决策")
    p_poc_dec.add_argument("engagement")
    p_poc_dec.add_argument("--decision", required=True, choices=("go", "conditional_go", "no_go"))
    p_poc_dec.add_argument("--dri-signoff", required=True)
    p_poc_dec.add_argument("--lead-signoff", required=True)
    p_poc_dec.add_argument("--note", default="")

    p_sh = sub.add_parser("shadow-record", parents=[common], help="追加 ShadowRun 影子/灰度运行记录（D-006/D-046）")
    p_sh.add_argument("engagement")
    p_sh.add_argument("--run-id", required=True)
    p_sh.add_argument("--stage", default="shadow", choices=("sandbox_replay", "shadow", "canary", "full_cutover"))
    p_sh.add_argument("--samples", type=int, required=True)
    p_sh.add_argument("--divergences", type=int, required=True)
    p_sh.add_argument("--critical-errors", type=int, default=0)
    p_sh.add_argument("--rollback-tested", action="store_true", default=False)
    p_sh.add_argument("--stop-triggered", action="store_true", default=False)
    p_sh.add_argument("--canary-pct", type=int, default=None, help="金丝雀流量比例 1..25（仅 stage=canary）")
    p_sh.add_argument("--high-risk-irreversible", action="store_true", default=False, help="标记高风险不可逆动作（禁止自动 full_cutover）")
    p_sh.add_argument("--stop-condition", action="append", default=None, help="停止/回退条件（可重复）")
    p_sh.add_argument("--verdict", required=True, choices=("pass", "fail", "aborted"))
    p_sh.add_argument("--evidence-ref", required=True)
    p_sh.add_argument("--operator", default="fde@local")

    p_sh_sum = sub.add_parser("shadow-summary", parents=[common], help="查看 ShadowRun 与四段灰度硬门摘要")
    p_sh_sum.add_argument("engagement")

    p_opp = sub.add_parser("data-opportunity-save", parents=[common], help="从 JSON 文件保存 Data Opportunity Map（D-029）")
    p_opp.add_argument("engagement")
    p_opp.add_argument("--input", required=True, help="含 sources/summary 的 JSON 文件")
    p_opp.add_argument("--by", default="fde@local")

    p_sc = sub.add_parser("scorecard-save", parents=[common], help="从 JSON 文件保存七维验收记分卡（D-035/D-033/D-037）")
    p_sc.add_argument("engagement")
    p_sc.add_argument("--input", required=True, help="含 dimensions/goodhart_guardrails/adoption_plan/operate_config 的 JSON 文件")
    p_sc.add_argument("--by", default="fde@local")

    p_plr = sub.add_parser("post-launch-review-add", parents=[common], help="追加 30/60/90 天运营与价值复盘（D-035/D-037）")
    p_plr.add_argument("engagement")
    p_plr.add_argument("--review-id", required=True)
    p_plr.add_argument("--window", required=True, choices=("30d", "60d", "90d"))
    p_plr.add_argument("--adoption-rate", type=float, required=True)
    p_plr.add_argument("--value-summary", required=True)
    p_plr.add_argument("--regression-passed", action="store_true", default=False)
    p_plr.add_argument("--drift-detected", action="store_true", default=False)
    p_plr.add_argument("--p0", type=int, default=0)
    p_plr.add_argument("--p1", type=int, default=0)
    p_plr.add_argument("--decision", required=True, choices=("continue", "tune", "rollback"))
    p_plr.add_argument("--reviewer", default="fde@local")

    p_qr = sub.add_parser("quota-renegotiate", parents=[common], help="签认 D-004 10%% 变更配额重谈并刷新基线")
    p_qr.add_argument("engagement")
    p_qr.add_argument("--baseline-points", type=int, required=True)
    p_qr.add_argument("--approved-by", required=True)
    p_qr.add_argument("--note", required=True)
    p_qr.add_argument("--ratio", type=float, default=0.10)

    p_l3 = sub.add_parser("l3-accept", parents=[common], help="登记带 SoD 与证据哈希绑定的 L3 独立复核签认（D-019）")
    p_l3.add_argument("engagement")
    p_l3.add_argument("--track", required=True, choices=("db_replay", "domain_replay"), help="db_replay(强制独立DBA) 或 domain_replay(非DB独立QA/架构师)")
    p_l3.add_argument("--evidence-id", required=True, help="已登记且未作废的回放证据 evidence_id")
    p_l3.add_argument("--evidence-sha256", required=True, help="回放证据的 64 位 SHA-256（与已登记证据精确核对）")
    p_l3.add_argument("--dataset-sha256", required=True, help="脱敏历史回放数据集的 64 位 SHA-256")
    p_l3.add_argument("--submitted-by", required=True, help="准备回放包的实施人（禁止与复核人同人）")
    p_l3.add_argument("--reviewer", required=True, help="独立人类复核人（禁止自审）")
    p_l3.add_argument(
        "--reviewer-role",
        required=True,
        choices=("independent_dba", "independent_qa", "independent_architect", "independent_domain_reviewer"),
    )
    p_l3.add_argument("--approved-by", required=True, help="签认登记的 fde_lead / tenant_admin")
    p_l3.add_argument("--approved-role", default="fde_lead", choices=("fde_lead", "tenant_admin"))
    p_l3.add_argument("--note", required=True, help="独立复核结论说明")
    p_l3.add_argument("--sanitization-verified", action="store_true", default=False, help="显式确认历史回放数据已完成脱敏（必填）")

    # v1.2.0 D-031 可丢弃 SQLite 只读索引投影管理
    sub.add_parser("index-status", parents=[common], help="查看 D-031 可丢弃 SQLite 只读索引状态（只读）")
    sub.add_parser("index-rebuild", parents=[common], help="从文件真源原子重建 D-031 可丢弃 SQLite 只读索引")
    sub.add_parser("index-verify", parents=[common], help="逐字段对账 SQLite 索引与文件真源一致性（只读）")
    sub.add_parser("index-drop", parents=[common], help="丢弃可重建 SQLite 索引缓存（不影响文件真源）")


def dispatch(args: argparse.Namespace, data_dir: Path, as_json: bool) -> int | None:
    cmd = args.cmd
    if cmd == "create":
        res = fde_writer.create_engagement(
            data_dir,
            tenant_id=args.tenant,
            engagement_id=args.engagement,
            customer=args.customer,
            title=args.title,
            data_level=args.data_level,
            nda_ref=args.nda,
            sow_ref=args.sow,
            client_dri=args.dri,
            compliance_path=args.compliance,
        )
        if bool(getattr(args, "activate", False)):
            res = fde_writer.activate_engagement(
                data_dir,
                args.engagement,
                nda_ref=args.nda,
                sow_ref=args.sow,
                client_dri=args.dri,
                compliance_path=args.compliance,
                actor=str(getattr(args, "actor", "fde@local") or "fde@local"),
            )
            emit(res, as_json, f"已创建并激活 Engagement {args.engagement}（stage={res['engagement']['stage']}, level={res['engagement']['data_level']}）")
            return 0
        emit(res, as_json, f"已创建 Engagement {args.engagement}（stage=draft, level={res['engagement']['data_level']}）")
        return 0

    if cmd == "activate":
        res = fde_writer.activate_engagement(
            data_dir,
            args.engagement,
            nda_ref=args.nda,
            sow_ref=args.sow,
            client_dri=args.dri,
            compliance_path=args.compliance,
            actor=args.actor,
        )
        emit(res, as_json, f"已激活 Engagement {args.engagement}（stage={res['engagement']['stage']}）")
        return 0

    if cmd == "ard-create":
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise fde_writer.FdeWriteError("invalid", "ARD JSON 必须是对象")
        ard = fde_writer.create_ard(
            data_dir,
            args.engagement,
            problem=raw.get("problem", ""),
            scope=raw.get("scope", ""),
            non_goals=raw.get("non_goals") or [],
            acceptance=raw.get("acceptance") or [],
            assumptions=raw.get("assumptions") or [],
        )
        emit({"ard": ard.as_dict()}, as_json, f"已创建 ARD v{ard.version}（status={ard.status}）")
        return 0

    if cmd == "ard-lock":
        ard = fde_writer.lock_ard(data_dir, args.engagement, version=args.version)
        emit({"ard": ard.as_dict()}, as_json, f"已锁定 ARD v{ard.version}")
        return 0

    if cmd == "evidence-add":
        fidelity_payload: dict[str, Any] | None = None
        if (
            getattr(args, "fidelity_scale", "")
            or getattr(args, "fidelity_surface", "")
            or getattr(args, "fidelity_regime", "")
            or bool(getattr(args, "dep_lock_verified", False))
            or bool(getattr(args, "unverified_gap", None))
        ):
            fidelity_payload = {
                "data_scale": getattr(args, "fidelity_scale", "") or "unknown",
                "surface": getattr(args, "fidelity_surface", "") or "unknown",
                "time_regime": getattr(args, "fidelity_regime", "") or "unknown",
                "dep_lock_verified": bool(getattr(args, "dep_lock_verified", False)),
                "unverified_gaps": list(getattr(args, "unverified_gap", None) or ()),
            }
        sha_val = str(args.sha256 or "").strip()
        if not sha_val and str(args.ref or "").strip():
            # B-012：--ref 指向存在的普通本地文件且未显式传 --sha256 时，自动计算 64 位 SHA-256
            ref_path = Path(str(args.ref).strip())
            try:
                if ref_path.is_file() and not ref_path.is_symlink() and ref_path.stat().st_size <= 128 * 1024 * 1024:
                    import hashlib

                    h = hashlib.sha256()
                    with ref_path.open("rb") as fh:
                        for chunk in iter(lambda: fh.read(65536), b""):
                            h.update(chunk)
                    sha_val = h.hexdigest()
            except OSError:
                sha_val = ""
        ev = fde_writer.record_evidence(
            data_dir,
            args.engagement,
            evidence_id=args.id,
            ac_ids=args.ac,
            kind=args.kind,
            ref=args.ref,
            sha256=sha_val,
            fidelity=fidelity_payload,
        )
        emit({"evidence": ev.as_dict()}, as_json, f"已登记 Evidence {ev.evidence_id}（visibility=internal）")
        return 0

    if cmd == "evidence-invalidate":
        ev = fde_writer.invalidate_evidence(
            data_dir,
            args.engagement,
            args.evidence_id,
            invalidated_by=args.by,
            reason=args.reason,
        )
        emit({"evidence": ev.as_dict()}, as_json, f"已作废 Evidence {ev.evidence_id}")
        return 0

    if cmd == "packet-save":
        pkt = fde_writer.upsert_packet(
            data_dir, args.engagement, evidence_ids=args.evidence, status=args.status,
        )
        emit({"packet": pkt.as_dict()}, as_json, f"已保存 GoLivePacket（status={pkt.status}, evidence={len(pkt.evidence_ids)}）")
        return 0

    if cmd == "promote-task":
        ev = fde_trace.promote_task_to_evidence(
            data_dir,
            args.engagement,
            args.task_id,
            ac_ids=args.ac,
            kind=args.kind,
            evidence_id=args.id,
        )
        emit({"evidence": ev.as_dict()}, as_json, f"已将任务 {args.task_id} 转为内部 Evidence {ev.evidence_id}")
        return 0

    if cmd == "trace":
        detail = fde_api.engagement_detail(data_dir, args.engagement)
        out = {
            "engagement_id": args.engagement,
            "linked_tasks": detail["linked_tasks"],
            "ac_trace": detail["ac_trace"],
        }
        emit(
            out,
            as_json,
            f"Engagement {args.engagement}：关联任务 {len(out['linked_tasks'])} 条，AC 追溯 {len(out['ac_trace'])} 条",
        )
        return 0

    if cmd == "manifest-save":
        extensions: list[dict[str, Any]] = []
        if args.extensions_file:
            loaded_ext = json.loads(Path(args.extensions_file).read_text(encoding="utf-8"))
            if not isinstance(loaded_ext, list):
                raise fde_manifest.ManifestError("invalid", "extensions JSON 必须是列表")
            extensions = loaded_ext
        manifest = fde_manifest.save_solution_manifest(
            data_dir,
            args.engagement,
            version=args.version,
            core_version=args.core_version,
            customization_tier=args.tier,
            deliverable_kind=args.kind,
            extensions=extensions,
            rollback_ref=args.rollback_ref,
            runbook_ref=args.runbook_ref,
            notes=args.notes,
            updated_by=args.by,
        )
        emit(
            {"solution_manifest": manifest},
            as_json,
            f"已保存 SolutionManifest v{manifest['version']}（tier={manifest['customization_tier']}, upgrade_supported={manifest['upgrade_supported']}）",
        )
        return 0

    if cmd == "manifest-show":
        manifest = fde_manifest.load_solution_manifest(data_dir, args.engagement)
        emit(
            {"solution_manifest": manifest},
            as_json,
            "尚无 SolutionManifest" if manifest is None else f"SolutionManifest status={manifest['status']} tier={manifest.get('customization_tier', '-')}",
        )
        return 0

    if cmd == "handover-export":
        res = fde_bundle.export_handover_bundle(
            data_dir,
            args.engagement,
            Path(args.out),
            include_internal=bool(args.include_internal),
        )
        emit(
            {"bundle": res},
            as_json,
            f"已导出交接包 {res['filename']}（files={res['file_count']}, sha256={res['bundle_sha256'][:12]}）",
        )
        return 0

    if cmd == "handover-verify":
        res = fde_bundle.verify_handover_bundle(Path(args.bundle_zip))
        emit(
            {"verification": res},
            as_json,
            f"交接包验真通过：{res['engagement_id']}（files={res['file_count']}, sha256={res['bundle_sha256'][:12]}）",
        )
        return 0

    if cmd == "handover-report":
        res = fde_report.export_handover_report(data_dir, args.engagement, Path(args.out))
        emit(
            {"handover_report": res},
            as_json,
            f"已导出单文件离线 HTML 验收报告 {res['filename']}（sha256={res['report_sha256'][:12]}, bytes={res['bytes']}）",
        )
        return 0

    if cmd == "handover-report-verify":
        res = fde_report.verify_handover_report_html(Path(args.report_html).read_text(encoding="utf-8"))
        emit(
            {"verification": res},
            as_json,
            f"离线 HTML 验收报告验真通过（sha256={res['report_sha256'][:12]}, body_bytes={res['body_bytes']}）",
        )
        return 0

    if cmd == "pg-intake-build":
        raw_cap = json.loads(Path(args.input).read_text(encoding="utf-8"))
        res = fde_pg_intake.build_desensitized_intake_package(
            raw_cap,
            Path(args.out_dir),
            package_id=args.package_id,
            source_system=args.source_system,
            owner=args.owner,
            window_start=args.window_start,
            window_end=args.window_end,
            anonymization_reviewer=args.reviewer,
        )
        emit(
            {"intake_package": res},
            as_json,
            f"已生成脱敏入场包 {res['package_id']}（queries={res['query_count']}, dba_decision={res['dba_decision']}, l3_acceptance=False）",
        )
        return 0

    if cmd == "poc-save":
        poc = fde_poc_shadow.save_poc_contract(
            data_dir,
            args.engagement,
            goal=args.goal,
            falsification_criteria=args.falsify,
            client_dri=args.dri,
            fde_lead=args.lead,
            start_date=args.start_date,
            duration_days=args.days,
            extension_approved_by=args.ext_by,
            extension_reason=args.ext_reason,
        )
        emit({"poc_contract": poc}, as_json, f"已保存 POC Contract（{poc['start_date']} ~ {poc['target_end_date']}）")
        return 0

    if cmd == "poc-decide":
        poc = fde_poc_shadow.decide_poc_contract(
            data_dir,
            args.engagement,
            decision=args.decision,
            client_dri_signoff=args.dri_signoff,
            fde_lead_signoff=args.lead_signoff,
            decision_note=args.note,
        )
        emit({"poc_contract": poc}, as_json, f"已落定 POC 决策：{poc['decision']}")
        return 0

    if cmd == "shadow-record":
        rec = fde_poc_shadow.record_shadow_run(
            data_dir,
            args.engagement,
            run_id=args.run_id,
            stage=args.stage,
            sample_count=args.samples,
            divergence_count=args.divergences,
            critical_errors=args.critical_errors,
            rollback_tested=bool(args.rollback_tested),
            stop_triggered=bool(args.stop_triggered),
            verdict=args.verdict,
            evidence_ref=args.evidence_ref,
            operator=args.operator,
            canary_pct=args.canary_pct,
            high_risk_irreversible=bool(args.high_risk_irreversible),
            stop_conditions=args.stop_condition,
        )
        emit({"shadow_run": rec}, as_json, f"已登记 ShadowRun {rec['run_id']}（stage={rec['stage']}, verdict={rec['verdict']}）")
        return 0

    if cmd == "shadow-summary":
        summary = fde_poc_shadow.summarize_shadow_readiness(data_dir, args.engagement)
        emit({"shadow_summary": summary}, as_json, f"Shadow 硬门：ready={summary['shadow_gate_ready']}（runs={summary['run_count']}）")
        return 0

    if cmd == "data-opportunity-save":
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise fde_data_opp.DataOpportunityError("invalid", "输入 JSON 必须是对象")
        opp = fde_data_opp.save_data_opportunity_map(
            data_dir,
            args.engagement,
            sources=raw.get("sources") or [],
            summary=raw.get("summary") or "",
            assessed_by=args.by,
        )
        emit({"data_opportunity": opp}, as_json, f"已保存 Data Opportunity Map v{opp['version']}（ready_for_ard={opp['ready_for_ard']}, highest={opp['highest_data_level']}）")
        return 0

    if cmd == "scorecard-save":
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise fde_value_op.ValueOperateError("invalid", "输入 JSON 必须是对象")
        sc = fde_value_op.save_scorecard(
            data_dir,
            args.engagement,
            dimensions=raw.get("dimensions") or {},
            goodhart_guardrails=raw.get("goodhart_guardrails") or [],
            adoption_plan=raw.get("adoption_plan") or {},
            operate_config=raw.get("operate_config") or {},
            updated_by=args.by,
        )
        emit({"scorecard": sc}, as_json, f"已保存七维记分卡（avg={sc['average_score']}, operate_readiness={sc['operate_readiness']}）")
        return 0

    if cmd == "post-launch-review-add":
        rec = fde_value_op.record_post_launch_review(
            data_dir,
            args.engagement,
            review_id=args.review_id,
            window=args.window,
            actual_adoption_rate=args.adoption_rate,
            value_summary=args.value_summary,
            regression_passed=bool(args.regression_passed),
            drift_detected=bool(args.drift_detected),
            incidents={"p0": args.p0, "p1": args.p1, "p2": 0, "p3": 0},
            decision=args.decision,
            reviewer=args.reviewer,
        )
        emit({"review": rec}, as_json, f"已登记 {rec['window']} 运营复盘 {rec['review_id']}（decision={rec['decision']}）")
        return 0

    if cmd == "quota-renegotiate":
        cfg = fde_quota_realism.record_quota_renegotiation(
            data_dir,
            args.engagement,
            baseline_points=args.baseline_points,
            approved_by=args.approved_by,
            note=args.note,
            max_change_ratio=args.ratio,
        )
        quota = fde_quota_realism.evaluate_change_quota(
            data_dir, args.engagement, ac_total=cfg["baseline_points"],
        )
        emit({"change_quota": quota}, as_json, f"已刷新 {args.engagement} 变更配额基线={quota['baseline_points']}（上限 {quota['quota_limit']}）")
        return 0

    if cmd == "l3-accept":
        rec = fde_quota_realism.record_l3_acceptance(
            data_dir,
            args.engagement,
            review_track=args.track,
            replay_evidence_id=args.evidence_id,
            replay_evidence_sha256=args.evidence_sha256,
            replay_dataset_sha256=args.dataset_sha256,
            submitted_by=args.submitted_by,
            reviewer=args.reviewer,
            reviewer_role=args.reviewer_role,
            approved_by=args.approved_by,
            approved_by_role=args.approved_role,
            note=args.note,
            sanitization_verified=bool(args.sanitization_verified),
        )
        emit(
            {"l3_acceptance": rec},
            as_json,
            f"已登记 {args.engagement} L3 独立复核签认（track={rec['review_track']}, reviewer={rec['reviewer']}, dba_reviewed={rec['dba_reviewed']}, event={rec['event_id']}）",
        )
        return 0

    if cmd == "index-status":
        st = fde_index_cache.index_status(data_dir)
        emit(
            {"index_status": st},
            as_json,
            f"D-031 索引：exists={st['exists']} fresh={st['fresh']} corrupt={st['corrupt']} count={st['engagement_count']}",
        )
        return 0

    if cmd == "index-rebuild":
        res = fde_index_cache.rebuild_index(data_dir)
        emit(
            {"index_rebuild": res},
            as_json,
            f"已重建 D-031 可丢弃只读索引（engagements={res['engagement_count']}, sha={res['source_fingerprint'][:12]}）",
        )
        return 0

    if cmd == "exec-brief":
        res = fde_exec_brief.render_exec_brief_html(
            data_dir,
            args.engagement,
            measured_roi_summary=args.measured_roi,
        )
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(res["html"], encoding="utf-8")
        out_meta = {
            "engagement_id": res["engagement_id"],
            "output_path": str(out_path),
            "body_sha256": res["body_sha256"],
            "honesty_banner_required": res["honesty_banner_required"],
        }
        emit(
            {"exec_brief": out_meta},
            as_json,
            f"已导出单文件零外链高管简报：{out_path}（sha={res['body_sha256'][:12]}）",
        )
        return 0

    if cmd == "exec-brief-verify":
        ver = fde_exec_brief.verify_exec_brief_html(Path(args.brief_html).read_text(encoding="utf-8"))
        emit({"verification": ver}, as_json, f"高管简报验真：valid={ver['valid']} errors={ver['errors']}")
        return 0 if ver["valid"] else 2

    if cmd == "clause-registry-save":
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if "clauses" not in raw or not isinstance(raw.get("clauses"), list):
                raise ValueError("输入 JSON 必须包含数组字段 clauses")
            clauses = raw["clauses"]
            allow_empty = bool(raw.get("allow_empty", False))
        elif isinstance(raw, list):
            clauses = raw
            allow_empty = False
        else:
            raise ValueError("输入 JSON 必须是数组或含 clauses 数组的对象")
        saved = fde_clauses.save_clause_registry(
            data_dir, args.engagement, clauses, actor=args.actor, allow_empty=allow_empty
        )
        emit(
            {"clause_registry": saved},
            as_json,
            f"已保存合同条款注册表（{args.engagement}，共 {len(saved['clauses'])} 条条款）",
        )
        return 0

    if cmd == "clause-registry-show":
        doc = fde_clauses.load_clause_registry(data_dir, args.engagement)
        emit(
            {"clause_registry": doc},
            as_json,
            f"条款注册表（{args.engagement}）：{len((doc or {}).get('clauses') or [])} 条",
        )
        return 0

    if cmd == "index-verify":
        res = fde_index_cache.verify_index_parity(data_dir)
        emit(
            {"index_verify": res},
            as_json,
            f"D-031 索引对账：parity_ok={res['parity_ok']} file={res['file_count']} index={res['index_count']} diff={len(res['diff_ids'])}",
        )
        return 0 if res["parity_ok"] else 2

    if cmd == "index-drop":
        res = fde_index_cache.drop_index(data_dir)
        emit(
            {"index_drop": res},
            as_json,
            f"已丢弃可重建 SQLite 索引（existed={res['existed']}, dropped={res['dropped']}）",
        )
        return 0

    return None
