"""FDE CLI 治理与私有化运维域子命令：Legal Hold / Purge / Templates / Operators / Airgap / Backup / Local Probe / Preflight。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile
from typing import Any

from .common import REPO_ROOT, emit, lazy_module

fde_airgap = lazy_module("v2.fde.airgap_ops")
fde_lifecycle_ops = lazy_module("v2.fde.data_lifecycle")
fde_ext_receipts = lazy_module("v2.fde.external_receipts")
fde_handover_bundle = lazy_module("v2.fde.handover_bundle")
fde_index_advisor = lazy_module("v2.fde.index_advisor")
fde_local_exec = lazy_module("v2.fde.local_executor")
fde_plugin_mount = lazy_module("v2.fde.plugin_mount")
fde_preflight = lazy_module("v2.fde.preflight")
fde_dogfood = lazy_module("v2.fde.shadow_dogfood")
fde_sla_triage = lazy_module("v2.fde.sla_triage_accelerator")
fde_team_auth = lazy_module("v2.fde.team_auth")
fde_tpl_extract = lazy_module("v2.fde.template_extract")
fde_tpl_life = lazy_module("v2.fde.template_lifecycle")
fde_tpl_store = lazy_module("v2.fde.template_store")
fde_vendor_gov = lazy_module("v2.fde.vendor_governance")


def register_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    p_lh = sub.add_parser("legal-hold", parents=[common], help="开启/解除/查询 Engagement 法务保全（D-047）")
    p_lh.add_argument("engagement")
    p_lh.add_argument("--enable", action="store_true", default=False)
    p_lh.add_argument("--disable", action="store_true", default=False)
    p_lh.add_argument("--reason", default="")
    p_lh.add_argument("--actor", default="fde@local")

    p_purge = sub.add_parser("purge", parents=[common], help="受控彻底删除 Engagement（受 Legal Hold 与二次确认保护）")
    p_purge.add_argument("engagement")
    p_purge.add_argument("--confirm", required=True, help="必须与 engagement ID 完全一致")
    p_purge.add_argument("--reason", required=True)
    p_purge.add_argument("--actor", default="fde@local")

    p_tex = sub.add_parser("template-extract", parents=[common], help="从 Engagement 一键脱敏沉淀 pattern 模板（D-048/D-049）")
    p_tex.add_argument("engagement")
    p_tex.add_argument("--template-id", required=True)
    p_tex.add_argument("--name", required=True)
    p_tex.add_argument("--owner", required=True)
    p_tex.add_argument("--version", default="0.1.0")
    p_tex.add_argument("--verified-by", default="fde@local")

    p_op_add = sub.add_parser("operator-add", parents=[common], help="新增团队命名操作员并签发一次性令牌（D-012/D-013）")
    p_op_add.add_argument("--id", required=True, help="operator_id")
    p_op_add.add_argument("--email", required=True)
    p_op_add.add_argument("--name", required=True)
    p_op_add.add_argument("--role", required=True, choices=("fde", "fde_lead", "reviewer", "tenant_admin", "auditor"))
    p_op_add.add_argument("--scope", action="append", default=None, help="授权 Engagement 白名单（可重复；不填表示全范围）")

    sub.add_parser("operator-list", parents=[common], help="列出团队命名操作员元数据（不含 token）")

    p_op_rev = sub.add_parser("operator-revoke", parents=[common], help="撤销团队命名操作员令牌")
    p_op_rev.add_argument("operator_id")

    p_ag_b = sub.add_parser("airgap-build", parents=[common], help="构建离线气隙部署包（D-045，严禁夹带密钥与客户数据）")
    p_ag_b.add_argument("--out", required=True, help="输出 ZIP 路径")
    p_ag_b.add_argument("--version", default="1.2.0")

    p_ag_v = sub.add_parser("airgap-verify", parents=[common], help="离线验真气隙部署包 SHA-256 与路径安全")
    p_ag_v.add_argument("bundle", help="待验真 ZIP 路径")

    p_bk_c = sub.add_parser("backup-create", parents=[common], help="创建 fde/portal 一致性校验备份包（D-047）")
    p_bk_c.add_argument("--out", required=True, help="输出备份 ZIP 路径")

    p_bk_d = sub.add_parser("backup-drill", parents=[common], help="在空沙箱目录执行备份恢复演练并验证事件链（D-047）")
    p_bk_d.add_argument("backup", help="备份 ZIP 路径")
    p_bk_d.add_argument("--sandbox", required=True, help="空沙箱恢复目录（禁止覆盖生产目录）")

    p_tr = sub.add_parser("template-reuse", parents=[common], help="为模板派生新不可变版本并登记脱敏复用证据（D-048）")
    p_tr.add_argument("template_id")
    p_tr.add_argument("--base-version", required=True)
    p_tr.add_argument("--new-version", required=True)
    p_tr.add_argument("--engagement", required=True)
    p_tr.add_argument("--customer-ref", required=True, help="脱敏匿名客户代号，如 cust-fin-01")
    p_tr.add_argument("--evidence-ref", required=True)
    p_tr.add_argument("--verified-by", required=True)
    p_tr.add_argument("--failed", action="store_true", default=False)
    p_tr.add_argument("--notes", default="")

    p_tf = sub.add_parser("template-feedback", parents=[common], help="为模板派生新不可变版本并追加产品回流引用（D-048）")
    p_tf.add_argument("template_id")
    p_tf.add_argument("--base-version", required=True)
    p_tf.add_argument("--new-version", required=True)
    p_tf.add_argument("--knowledge", action="append", default=[])
    p_tf.add_argument("--component", action="append", default=[])
    p_tf.add_argument("--lesson", action="append", default=[])

    p_trev = sub.add_parser("template-review", parents=[common], help="D-049 两阶段独立复核签认：为模板升格写入独立复核凭证")
    p_trev.add_argument("template_id")
    p_trev.add_argument("--base-version", required=True)
    p_trev.add_argument("--to", required=True, choices=("accelerator", "certified_solution"))
    p_trev.add_argument("--reviewer", required=True)
    p_trev.add_argument("--decision", default="approved", choices=("approved", "rejected"))
    p_trev.add_argument("--note", default="")

    p_tp = sub.add_parser("template-promote", parents=[common], help="D-049 显式人审单步升格模板等级（契约硬门 + 独立复核禁自审）")
    p_tp.add_argument("template_id")
    p_tp.add_argument("--base-version", required=True)
    p_tp.add_argument("--new-version", required=True)
    p_tp.add_argument("--to", required=True, choices=("accelerator", "certified_solution"))
    p_tp.add_argument("--actor", required=True)
    p_tp.add_argument("--reviewed-by", required=True)
    p_tp.add_argument("--reason", default="")
    p_tp.add_argument("--require-verified-review", action="store_true", default=False, help="强制核验两阶段独立复核凭证")

    p_lp = sub.add_parser("local-probe", parents=[common], help="只读探测私有化本地 OpenAI-compatible 推理端点（GET /v1/models）")
    p_lp.add_argument("--profile", default="worker:local-qwen-airgap")

    p_ltr = sub.add_parser("local-tool-run", parents=[common], help="在囚禁只读工作区内运行本地模型多步只读工具循环（v1.7.0）")
    p_ltr.add_argument("--workspace", required=True, help="只读工作区目录路径")
    p_ltr.add_argument("--prompt", required=True, help="分析或排查提示词")
    p_ltr.add_argument("--profile", default="worker:local-qwen-airgap")
    p_ltr.add_argument("--max-steps", type=int, default=6)

    p_isa = sub.add_parser("index-stat-analyze", parents=[common], help="离线只读分析脱敏 pg_stat_statements CSV/JSON（写放大与存储上限排序，v1.7.0）")
    p_isa.add_argument("--input", required=True, help="脱敏 pg_stat_statements CSV 或 JSON 文件路径")
    p_isa.add_argument("--schema", default="", help="可选：表结构与已有索引 JSON 文件路径")
    p_isa.add_argument("--max-storage-mb", type=float, default=512.0)
    p_isa.add_argument("--top", type=int, default=10)

    p_pre = sub.add_parser("preflight", parents=[common], help="执行全仓/私有化一键上线预检（存在 fail 项返回退出码 2）")
    p_pre.add_argument("--engagement", default="", help="可选：叠加检查指定 Engagement 的发布与事件链就绪度")
    p_pre.add_argument("--strict-privatization", action="store_true", default=False, help="严格私有化模式（要求非本地令牌文件且 SSO 配齐）")
    p_pre.add_argument("--probe-local-llm", action="store_true", default=False, help="附加只读探测本地隔离模型端点（GET /v1/models）")
    p_pre.add_argument("--scope", action="append", default=None, help="可选过滤 Engagement 白名单")

    p_sla = sub.add_parser("sla-triage", parents=[common], help="执行只读日志与 SLA 漂移诊断分析（支持 JSON 采样或 Nginx/Envoy/JSONL 日志流）")
    p_sla.add_argument("--input", default="", help="含 baseline_samples 与 current_samples 的脱敏 JSON 文件")
    p_sla.add_argument("--baseline-log", default="", help="可选：基线窗口 Nginx/Envoy/KV/JSONL 访问日志文件（自动去 PII）")
    p_sla.add_argument("--current-log", default="", help="可选：当前窗口 Nginx/Envoy/KV/JSONL 访问日志文件（自动去 PII）")
    p_sla.add_argument("--service", default="gateway", help="日志流未显式声明服务名时的缺省服务名")
    p_sla.add_argument("--slo-ms", type=float, default=1000.0)
    p_sla.add_argument("--drift-ratio", type=float, default=1.50)
    p_sla.add_argument("--error-threshold", type=float, default=0.02)

    sub.add_parser("template-seed-builtins", parents=[common], help="将内置双只读 pattern 模板草案幂等写入模板目录（D-048/D-049）")

    p_dog = sub.add_parser("dogfood-run", parents=[common], help="执行零外部客户数据的内部 Shadow Dogfooding 15 步全链路自举演练")
    p_dog.add_argument("--sandbox", default="", help="可选：保留产物的空沙箱目录路径（缺省使用临时目录并自动清理）")

    p_demo = sub.add_parser("demo-prepare", parents=[common], help="一键生成零外部客户数据的 5 分钟隔离现场 Demo 沙箱与脱敏摘要（v1.4.0）")
    p_demo.add_argument("--sandbox", required=True, help="空沙箱输出目录（非空将 fail-closed 拒绝覆盖）")
    p_demo.add_argument("--summary-out", default="", help="可选：输出脱敏 JSON 摘要路径（不含本机绝对路径）")

    # v1.8.0：双视角侧挂配置、买方冻结基准、外部只读回执导入与轻量供应商准入治理
    p_prof = sub.add_parser("profile-set", parents=[common], help="配置 Engagement 独立双视角（delivery/buyer_governance/hybrid）与合规口径（v1.8.0）")
    p_prof.add_argument("engagement")
    p_prof.add_argument("--mode", default="delivery", choices=("delivery", "buyer_governance", "hybrid"))
    p_prof.add_argument("--compliance", default="standard", choices=("standard", "alcoa_plus", "finance_strict"))
    p_prof.add_argument("--vendor-gate-required", action="store_true", default=False)
    p_prof.add_argument("--actor", default="lead@local")
    p_prof.add_argument("--note", default="")

    p_breg = sub.add_parser("benchmark-register", parents=[common], help="不可变登记买方冻结评测基准哈希与策略（v1.8.0）")
    p_breg.add_argument("engagement")
    p_breg.add_argument("--id", required=True, help="benchmark_id")
    p_breg.add_argument("--scenario", required=True)
    p_breg.add_argument("--split", default="blind", choices=("dev", "blind"))
    p_breg.add_argument("--dataset-sha256", required=True)
    p_breg.add_argument("--manifest-sha256", required=True)
    p_breg.add_argument("--task-count", type=int, required=True)
    p_breg.add_argument("--pass-rate-min", type=float, default=0.95)
    p_breg.add_argument("--conditional-rate-min", type=float, default=0.80)
    p_breg.add_argument("--actor", default="lead@local")
    p_breg.add_argument("--note", default="")

    p_rimp = sub.add_parser("receipt-import", parents=[common], help="验真并不可变导入外部只读回执（DataQuality / VendorEval / ToolReceipt v1.0）")
    p_rimp.add_argument("engagement")
    p_rimp.add_argument("--kind", required=True, choices=("data_quality", "vendor_eval", "tool_run"))
    p_rimp.add_argument("--file", required=True, help="待导入回执 JSON 文件路径")
    p_rimp.add_argument("--source-id", default="", help="可选（data_quality）：关联 Data Opportunity Map source_id")
    p_rimp.add_argument("--run-scope", default="", help="可选（tool_run）：区分同原文不同执行批次的作用域标识")
    p_rimp.add_argument("--candidate-id", default="", help="多候选 vendor_eval 必填：目标 candidate_id")
    p_rimp.add_argument("--benchmark-id", default="", help="可选（vendor_eval）：显式比对的冻结基准 ID")
    p_rimp.add_argument("--producer", default="")
    p_rimp.add_argument("--actor", default="fde@local")

    # v2.2：受控 Agent Plugin 四眼信任登记、单入口原子挂载、只读查询与四眼卸载
    p_pt = sub.add_parser("plugin-trust", parents=[common], help="D-022 四眼签认登记已批准 Agent Plugin 至内核信任白名单（v2.2）")
    p_pt.add_argument("--manifest", required=True, help="待登记插件信任清单 JSON 文件路径")
    p_pt.add_argument("--actor", required=True, help="提交人")
    p_pt.add_argument("--reviewed-by", required=True, help="独立复核人（严禁与 actor 同人）")
    p_pt.add_argument("--note", default="")

    p_pm = sub.add_parser("plugins-mount", parents=[common], help="内核单入口原子挂载 Agent Plugin 快照并更新生效指针（v2.2）")
    p_pm.add_argument("engagement")
    p_pm.add_argument("--bundle", required=True, help="外骨骼组装的插件挂载快照 JSON 文件路径")
    p_pm.add_argument("--actor", default="fde@local")
    p_pm.add_argument("--allow-untrusted-dev", action="store_true", default=False, help="仅限 L1 开发演练项目使用未登记插件（阻断发布）")

    p_ps = sub.add_parser("plugins-show", parents=[common], help="只读查询项目当前生效 Agent Plugin 挂载摘要与完整性")
    p_ps.add_argument("engagement")

    p_pu = sub.add_parser("plugins-unmount", parents=[common], help="四眼签认卸载项目当前插件指针（保留历史不可变快照）")
    p_pu.add_argument("engagement")
    p_pu.add_argument("--actor", required=True)
    p_pu.add_argument("--reviewed-by", required=True)
    p_pu.add_argument("--reason", default="")

    p_vsub = sub.add_parser("vendor-submit", parents=[common], help="登记外部供应商/候选提交与制品 SHA-256（v1.8.0）")
    p_vsub.add_argument("engagement")
    p_vsub.add_argument("--id", required=True, help="submission_id")
    p_vsub.add_argument("--vendor-id", required=True)
    p_vsub.add_argument("--vendor-name", required=True)
    p_vsub.add_argument("--candidate-id", required=True)
    p_vsub.add_argument("--artifact-sha256", required=True)
    p_vsub.add_argument("--benchmark-id", required=True)
    p_vsub.add_argument("--artifact-label", default="")
    p_vsub.add_argument("--actor", default="fde@local")

    p_vbind = sub.add_parser("vendor-bind", parents=[common], help="将已验真外部评测回执不可改绑绑定至供应商提交（防串台）")
    p_vbind.add_argument("engagement")
    p_vbind.add_argument("submission_id")
    p_vbind.add_argument("--receipt-sha256", required=True)
    p_vbind.add_argument("--actor", default="fde@local")

    p_vadj = sub.add_parser("vendor-adjudicate", parents=[common], help="执行供应商准入红/黄/绿独立裁决（admitted/conditional/returned，强制 SoD）")
    p_vadj.add_argument("engagement")
    p_vadj.add_argument("submission_id")
    p_vadj.add_argument("--decision", required=True, choices=("admitted", "conditional", "returned"))
    p_vadj.add_argument("--reason", required=True)
    p_vadj.add_argument("--actor", required=True, help="裁决人（fde_lead / tenant_admin，不可与提交人相同）")
    p_vadj.add_argument("--role", default="fde_lead", choices=("fde_lead", "tenant_admin"))
    p_vadj.add_argument("--reviewed-by", default="", help="admitted 时必填独立复核人")
    p_vadj.add_argument("--condition", action="append", default=[])
    p_vadj.add_argument("--return-reason", action="append", default=[])

    p_vst = sub.add_parser("vendor-status", parents=[common], help="只读查看 Engagement 双视角配置、外部回执与供应商准入态势")
    p_vst.add_argument("engagement")

    # v1.9.0：ALCOA+ 离线合规证据包导出/验真 & 框架无关知识资产包导出/导入
    p_cpe = sub.add_parser(
        "compliance-pack-export",
        aliases=["export-compliance-pack"],
        parents=[common],
        help="复用交接引擎一键导出离线 ALCOA+ 合规证据包（HTML+JSON+事件链+SHA-256，v1.9.0）",
    )
    p_cpe.add_argument("engagement")
    p_cpe.add_argument("--out", required=True, help="输出 ZIP 路径")
    p_cpe.add_argument("--profile", default="alcoa_plus", choices=("standard", "alcoa_plus", "finance_strict"))
    p_cpe.add_argument("--audience", default="client", choices=("client", "internal_review"))
    p_cpe.add_argument("--html-out", default="", help="可选：同步另存一份单文件离线 HTML 报告")

    p_cpv = sub.add_parser("compliance-pack-verify", parents=[common], help="独立离线验真 ALCOA+ 合规证据包（SHA-256、零外链零脚本与事件哈希链）")
    p_cpv.add_argument("pack", help="待验真合规证据包 ZIP 路径")

    p_texp = sub.add_parser("template-export", parents=[common], help="将只读模板库导出为框架无关便携知识资产包（JSON+JSONL+Markdown+SHA-256，v1.9.0）")
    p_texp.add_argument("--out", required=True, help="输出 ZIP 路径")
    p_texp.add_argument("--template-id", default="", help="可选：仅导出指定 template_id")

    p_timp = sub.add_parser("template-import", parents=[common], help="全量预校验并防伪造导入框架无关知识资产包（强制降级 pattern + PII 拦截）")
    p_timp.add_argument("pack", help="待导入模板资产包 ZIP 路径")
    p_timp.add_argument("--actor", default="fde@local")


def dispatch(args: argparse.Namespace, data_dir: Path, as_json: bool) -> int | None:
    cmd = args.cmd
    if cmd == "legal-hold":
        if args.enable and args.disable:
            raise fde_lifecycle_ops.LifecycleError("invalid", "--enable 与 --disable 不可同时指定")
        if args.enable or args.disable:
            hold = fde_lifecycle_ops.set_legal_hold(
                data_dir,
                args.engagement,
                enabled=bool(args.enable),
                reason=args.reason,
                actor=args.actor,
            )
        else:
            hold = fde_lifecycle_ops.get_legal_hold(data_dir, args.engagement)
        emit(
            {"legal_hold": hold},
            as_json,
            f"Engagement {args.engagement} Legal Hold: enabled={hold['enabled']}",
        )
        return 0

    if cmd == "purge":
        rec = fde_lifecycle_ops.purge_engagement(
            data_dir,
            args.engagement,
            confirm_engagement_id=args.confirm,
            reason=args.reason,
            actor=args.actor,
        )
        emit(
            {"purge": rec},
            as_json,
            f"已彻底清理 Engagement {args.engagement}（removed_dirs={rec['removed_dirs']}，存证已入 deletion-ledger.jsonl）",
        )
        return 0

    if cmd == "template-extract":
        res = fde_tpl_extract.extract_and_save_pattern_template(
            data_dir,
            args.engagement,
            template_id=args.template_id,
            name=args.name,
            owner=args.owner,
            version=args.version,
            verified_by=args.verified_by,
        )
        emit(
            res,
            as_json,
            f"已从 {args.engagement} 脱敏沉淀 pattern 模板 {args.template_id}@{args.version}",
        )
        return 0

    if cmd == "operator-add":
        res = fde_team_auth.create_operator(
            data_dir,
            operator_id=args.id,
            email=args.email,
            name=args.name,
            role=args.role,
            engagement_scopes=args.scope,
        )
        emit(
            res,
            as_json,
            f"已创建操作员 {res['operator']['operator_id']}（role={res['operator']['role']}）；一次性令牌仅本次返回，请妥善保管",
        )
        return 0

    if cmd == "operator-list":
        rows = fde_team_auth.list_operators(data_dir)
        emit({"operators": rows}, as_json, f"命名操作员共 {len(rows)} 位")
        return 0

    if cmd == "operator-revoke":
        op = fde_team_auth.revoke_operator(data_dir, args.operator_id)
        emit({"operator": op}, as_json, f"已撤销操作员 {op['operator_id']}")
        return 0

    if cmd == "airgap-build":
        meta = fde_airgap.build_airgap_bundle(REPO_ROOT, Path(args.out), release_version=args.version)
        emit({"airgap_bundle": meta}, as_json, f"已构建气隙部署包 {meta['path']}（files={meta['file_count']}, sha256={meta['bundle_sha256'][:12]}）")
        return 0

    if cmd == "airgap-verify":
        res = fde_airgap.verify_airgap_bundle(Path(args.bundle))
        emit({"verification": res}, as_json, f"气隙包验真通过（version={res['release_version']}, files={res['file_count']}）")
        return 0

    if cmd == "backup-create":
        meta = fde_airgap.create_data_backup(data_dir, Path(args.out))
        emit({"backup": meta}, as_json, f"已生成一致性备份 {meta['path']}（files={meta['file_count']}, sha256={meta['bundle_sha256'][:12]}）")
        return 0

    if cmd == "backup-drill":
        drill = fde_airgap.verify_and_restore_drill(Path(args.backup), Path(args.sandbox))
        emit({"drill": drill}, as_json, f"恢复演练完成：passed={drill['drill_passed']}（engagements={len(drill['restored_engagements'])}, corrupt={len(drill['corrupt_items'])}）")
        return 0 if drill["drill_passed"] else 2

    if cmd == "template-reuse":
        res = fde_tpl_life.record_reuse_evidence(
            data_dir,
            template_id=args.template_id,
            base_version=args.base_version,
            new_version=args.new_version,
            engagement_id=args.engagement,
            customer_ref=args.customer_ref,
            success=not bool(args.failed),
            evidence_ref=args.evidence_ref,
            verified_by=args.verified_by,
            notes=args.notes,
        )
        emit(
            res,
            as_json,
            f"已登记模板复用：{res['saved']['template_id']}@{res['saved']['version']}（level={res['template']['level']}, reuses={res['report']['successful_reuses']}）",
        )
        return 0

    if cmd == "template-feedback":
        res = fde_tpl_life.record_product_feedback(
            data_dir,
            template_id=args.template_id,
            base_version=args.base_version,
            new_version=args.new_version,
            knowledge_refs=args.knowledge,
            component_refs=args.component,
            lesson_refs=args.lesson,
        )
        emit(
            res,
            as_json,
            f"已追加产品回流：{res['saved']['template_id']}@{res['saved']['version']}（feedback_refs={res['report']['feedback_ref_count']}）",
        )
        return 0

    if cmd == "template-review":
        rev = fde_tpl_life.record_promotion_review(
            data_dir,
            template_id=args.template_id,
            base_version=args.base_version,
            target_level=args.to,
            reviewer=args.reviewer,
            decision=args.decision,
            note=args.note,
        )
        emit(
            {"review": rev},
            as_json,
            f"已记录模板独立复核：{rev['template_id']}@{rev['base_version']} → {rev['target_level']}（decision={rev['decision']}, sha256={rev['attestation_sha256'][:12]}）",
        )
        return 0

    if cmd == "template-promote":
        res = fde_tpl_life.promote_template_level(
            data_dir,
            template_id=args.template_id,
            base_version=args.base_version,
            new_version=args.new_version,
            target_level=args.to,
            actor=args.actor,
            reviewed_by=args.reviewed_by,
            reason=args.reason,
            require_verified_review=bool(args.require_verified_review),
        )
        emit(
            res,
            as_json,
            f"模板升格完成：{res['saved']['template_id']}@{res['saved']['version']} → {res['template']['level']}",
        )
        return 0

    if cmd == "local-probe":
        probe = fde_local_exec.probe_local_endpoint(args.profile)
        emit(
            {"local_probe": probe},
            as_json,
            f"本地模型探测（{probe['executor']}）：reachable={probe['reachable']} host={probe['base_url_host'] or '—'} models={probe['models_count']} {probe['error']}",
        )
        return 0 if probe["reachable"] else 2

    if cmd == "local-tool-run":
        res = fde_local_exec.run_local_readonly_tool_loop(
            args.prompt,
            workspace=Path(args.workspace),
            executor_or_profile=args.profile,
            max_steps=args.max_steps,
        )
        emit(
            {"local_tool_run": res},
            as_json,
            f"本地只读工具循环完成（{res['executor']}）：steps={res['steps_used']} tool_calls={res['tool_calls_count']} sha={res['output_sha256'][:12]}",
        )
        return 0

    if cmd == "index-stat-analyze":
        raw_text = Path(args.input).read_text(encoding="utf-8")
        tables_schema = None
        if args.schema:
            parsed_schema = json.loads(Path(args.schema).read_text(encoding="utf-8"))
            if isinstance(parsed_schema, dict):
                tables_schema = parsed_schema.get("tables") if isinstance(parsed_schema.get("tables"), dict) else parsed_schema
        res = fde_index_advisor.analyze_pg_stat_statements(
            raw_text,
            tables_schema=tables_schema,
            max_storage_mb=args.max_storage_mb,
            top_n=args.top,
        )
        s = res["summary"]
        emit(
            {"index_stat_analysis": res},
            as_json,
            f"只读 pg_stat_statements 分析完成：selects={s['analyzed_selects']} recs={s['recommendation_count']} within_limit={s['selected_within_storage_count']} est_mb={s['estimated_selected_mb']} (l3_acceptance=False)",
        )
        return 0

    if cmd == "preflight":
        report = fde_preflight.run_preflight(
            REPO_ROOT,
            data_dir,
            engagement_id=args.engagement,
            strict_privatization=bool(args.strict_privatization),
            allowed_engagements=args.scope,
            probe_local_llm=bool(args.probe_local_llm),
        )
        s = report["summary"]
        emit(
            {"preflight": report},
            as_json,
            f"交付预检完成：ready={report['ready']}（pass={s['pass']} / warn={s['warn']} / fail={s['fail']}，contract={report['contract_version']}）",
        )
        return 0 if report["ready"] else 2

    if cmd == "sla-triage":
        if args.current_log:
            base_text = Path(args.baseline_log).read_text(encoding="utf-8") if args.baseline_log else ""
            curr_text = Path(args.current_log).read_text(encoding="utf-8")
            res = fde_sla_triage.analyze_sla_log_streams(
                baseline_log_text=base_text,
                current_log_text=curr_text,
                default_service=args.service,
                latency_slo_ms=args.slo_ms,
                p95_drift_ratio=args.drift_ratio,
                error_rate_threshold=args.error_threshold,
            )
        elif args.input:
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise fde_sla_triage.SlaTriageError("invalid", "输入 JSON 必须是对象")
            res = fde_sla_triage.analyze_sla_logs(
                baseline_samples=raw.get("baseline_samples") or [],
                current_samples=raw.get("current_samples") or [],
                latency_slo_ms=args.slo_ms,
                p95_drift_ratio=args.drift_ratio,
                error_rate_threshold=args.error_threshold,
            )
        else:
            raise fde_sla_triage.SlaTriageError("invalid", "必须提供 --input 或 --current-log")
        emit(
            {"sla_triage": res},
            as_json,
            f"只读 SLA 诊断完成：severity={res['severity']} p95={res['current']['p95_ms']}ms error_rate={res['current']['error_rate']} clusters={len(res['failure_clusters'])}",
        )
        return 0

    if cmd == "template-seed-builtins":
        res = fde_sla_triage.seed_builtin_templates(data_dir)
        emit(
            {"seeded": res},
            as_json,
            f"已写入内置只读 pattern 模板草案 {res['seeded_count']} 份（均保留 level=pattern，不伪造客户复用）",
        )
        return 0

    if cmd == "dogfood-run":
        if args.sandbox:
            rep = fde_dogfood.run_internal_shadow_dogfood(REPO_ROOT, Path(args.sandbox))
        else:
            with tempfile.TemporaryDirectory(prefix="bandi-fde-dogfood-") as td:
                rep = fde_dogfood.run_internal_shadow_dogfood(REPO_ROOT, Path(td) / "run")
        emit(
            {"dogfood": rep},
            as_json,
            f"内部 Shadow Dogfooding 完成：passed={rep['passed']}（{rep['steps_passed']}/{rep['steps_total']}，zero_external_customer_data=True，l3_acceptance=False）",
        )
        return 0 if rep["passed"] else 2

    if cmd == "demo-prepare":
        from scripts import demo_v14_sandbox

        summary_out = Path(args.summary_out) if args.summary_out else None
        res = demo_v14_sandbox.prepare_demo_sandbox(
            REPO_ROOT,
            Path(args.sandbox),
            summary_out=summary_out,
        )
        s = res["summary"]
        emit(
            {"demo": res["summary"], "local_paths": res["local_paths"]},
            as_json,
            f"5 分钟 Demo 沙箱准备完成：{s['steps_passed']}/{s['steps_total']}（html_sha={s['verification']['html_report_sha256'][:12]}，zero_external_customer_data=True，l3_acceptance=False）",
        )
        return 0 if s["passed"] else 2

    if cmd == "profile-set":
        prof = fde_vendor_gov.save_operating_profile(
            data_dir,
            args.engagement,
            operating_mode=args.mode,
            compliance_profile=args.compliance,
            vendor_gate_required=bool(args.vendor_gate_required),
            actor=args.actor,
            note=args.note,
        )
        emit(
            {"operating_profile": prof},
            as_json,
            f"已保存双视角配置 {args.engagement}：mode={prof['operating_mode']} compliance={prof['compliance_profile']} vendor_gate_required={prof['vendor_gate_required']}",
        )
        return 0

    if cmd == "benchmark-register":
        bench = fde_ext_receipts.register_trusted_benchmark(
            data_dir,
            args.engagement,
            benchmark_id=args.id,
            scenario=args.scenario,
            split=args.split,
            dataset_sha256=args.dataset_sha256,
            manifest_sha256=args.manifest_sha256,
            task_count=args.task_count,
            registered_by=args.actor,
            gate_policy={
                "pass_rate_min": args.pass_rate_min,
                "conditional_rate_min": args.conditional_rate_min,
            },
            note=args.note,
        )
        emit(
            {"benchmark": bench},
            as_json,
            f"已冻结登记买方基准 {bench['benchmark_id']}（split={bench['split']}, tasks={bench['task_count']}, ds={bench['dataset_sha256'][:12]}）",
        )
        return 0

    if cmd == "receipt-import":
        raw_bytes = Path(args.file).read_bytes()
        if args.kind == "data_quality":
            rec = fde_ext_receipts.import_data_quality_receipt(
                data_dir,
                args.engagement,
                raw_bytes,
                imported_by=args.actor,
                source_id=args.source_id,
                producer=args.producer,
            )
        elif args.kind == "tool_run":
            rec = fde_ext_receipts.import_tool_run_receipt(
                data_dir,
                args.engagement,
                raw_bytes,
                imported_by=args.actor,
                producer=args.producer,
                run_scope=args.run_scope,
            )
        else:
            rec = fde_ext_receipts.import_vendor_eval_receipt(
                data_dir,
                args.engagement,
                raw_bytes,
                imported_by=args.actor,
                candidate_id=args.candidate_id,
                benchmark_id=args.benchmark_id,
                producer=args.producer,
            )
        emit(
            {"receipt": rec},
            as_json,
            f"外部回执导入完成（{rec['receipt_kind']}）：status={rec['verification_status']} verdict={rec['verdict']} sha={rec['receipt_sha256'][:12]}",
        )
        return 0

    if cmd == "plugin-trust":
        manifest_doc = fde_plugin_mount.parse_strict_json_bytes(
            Path(args.manifest).read_bytes(), label="plugin_trust_manifest"
        )
        entry = fde_plugin_mount.register_trusted_plugin(
            data_dir,
            manifest_doc,
            actor=args.actor,
            reviewed_by=args.reviewed_by,
            note=args.note,
        )
        emit(
            {"trusted_plugin": entry},
            as_json,
            f"已四眼登记信任插件 {entry['plugin_id']}@{entry['version']}（content={entry['content_sha256'][:12]}, local_only={entry['requires_local_only']}）",
        )
        return 0

    if cmd == "plugins-mount":
        res = fde_plugin_mount.mount_plugins(
            data_dir,
            args.engagement,
            Path(args.bundle).read_bytes(),
            actor=args.actor,
            allow_untrusted_dev=bool(args.allow_untrusted_dev),
        )
        emit(
            {"plugin_mount": res},
            as_json,
            f"已原子挂载插件快照 {res['active_bundle_sha256'][:12]}（plugins={len(res['pointer']['plugins'])}, tier={res['pointer']['trust_tier']}, local_only={res['pointer']['effective_requires_local_only']}）",
        )
        return 0

    if cmd == "plugins-show":
        summary = fde_plugin_mount.summarize_plugin_mount(data_dir, args.engagement)
        emit(
            {"plugin_mount": summary},
            as_json,
            f"插件挂载态势（{args.engagement}）：status={summary['status']} bundle={summary['active_bundle_sha256'][:12] or 'none'} plugins={len(summary['plugins'])} local_only={summary['requires_local_only']}",
        )
        return 0

    if cmd == "plugins-unmount":
        res = fde_plugin_mount.unmount_plugins(
            data_dir,
            args.engagement,
            actor=args.actor,
            reviewed_by=args.reviewed_by,
            reason=args.reason,
        )
        emit(
            {"unmount": res},
            as_json,
            f"已四眼卸载插件指针（{res['engagement_id']}，保留历史快照 {res['unmounted_bundle_sha256'][:12]}）",
        )
        return 0

    if cmd == "vendor-submit":
        sub_rec = fde_vendor_gov.create_vendor_submission(
            data_dir,
            args.engagement,
            submission_id=args.id,
            vendor_id=args.vendor_id,
            vendor_name=args.vendor_name,
            candidate_id=args.candidate_id,
            artifact_sha256=args.artifact_sha256,
            benchmark_id=args.benchmark_id,
            artifact_label=args.artifact_label,
            submitted_by=args.actor,
        )
        emit(
            {"submission": sub_rec},
            as_json,
            f"已登记供应商提交 {sub_rec['submission_id']}（vendor={sub_rec['vendor_id']}, candidate={sub_rec['candidate_id']}）",
        )
        return 0

    if cmd == "vendor-bind":
        sub_rec = fde_vendor_gov.bind_submission_receipt(
            data_dir,
            args.engagement,
            args.submission_id,
            receipt_sha256=args.receipt_sha256,
            actor=args.actor,
        )
        emit(
            {"submission": sub_rec},
            as_json,
            f"已不可改绑绑定回执 {sub_rec['linked_receipt_sha256'][:12]} → {sub_rec['submission_id']}",
        )
        return 0

    if cmd == "vendor-adjudicate":
        sub_rec = fde_vendor_gov.adjudicate_submission(
            data_dir,
            args.engagement,
            args.submission_id,
            decision=args.decision,
            reason=args.reason,
            adjudicator=args.actor,
            adjudicator_role=args.role,
            reviewed_by=args.reviewed_by,
            conditions=args.condition or None,
            return_reasons=args.return_reason or None,
        )
        emit(
            {"submission": sub_rec},
            as_json,
            f"已完成供应商裁决 {sub_rec['submission_id']} → {sub_rec['status']}（已镜像写入 events.jsonl）",
        )
        return 0

    if cmd == "vendor-status":
        vg = fde_vendor_gov.summarize_vendor_governance(data_dir, args.engagement)
        er = fde_ext_receipts.summarize_external_receipts(data_dir, args.engagement)
        g = vg["vendor_gate"]
        emit(
            {"vendor_governance": vg, "external_receipts_summary": er},
            as_json,
            f"供应商治理态势（{args.engagement}）：mode={g['operating_mode']} gate_required={g['vendor_gate_required']} status={g['status']} admitted={g['admitted_count']}/{g['submissions_count']}",
        )
        return 0

    if cmd in ("compliance-pack-export", "export-compliance-pack"):
        html_out = Path(args.html_out) if args.html_out else None
        meta = fde_handover_bundle.export_compliance_pack(
            data_dir,
            args.engagement,
            Path(args.out),
            profile=args.profile,
            audience=args.audience,
            html_out=html_out,
        )
        emit(
            {"compliance_pack": meta},
            as_json,
            f"已导出离线合规证据包 {meta['filename']}（profile={meta['compliance_profile']}, audience={meta['audience']}, sha={meta['bundle_sha256'][:12]}, regulatory_certification=False）",
        )
        return 0

    if cmd == "compliance-pack-verify":
        ver = fde_handover_bundle.verify_compliance_pack(Path(args.pack))
        emit(
            {"verification": ver},
            as_json,
            f"合规证据包离线验真通过（{ver['engagement_id']}，files={ver['file_count']}，events_verified={ver['events_verified']}，sha={ver['bundle_sha256'][:12]}）",
        )
        return 0

    if cmd == "template-export":
        meta = fde_tpl_store.export_template_pack(
            data_dir,
            Path(args.out),
            template_id=args.template_id,
        )
        emit(
            {"template_pack": meta},
            as_json,
            f"已导出框架无关知识资产包 {meta['filename']}（templates={meta['template_count']}, sha={meta['pack_sha256'][:12]}）",
        )
        return 0

    if cmd == "template-import":
        res = fde_tpl_store.import_template_pack(
            data_dir,
            Path(args.pack),
            imported_by=args.actor,
        )
        emit(
            {"import_result": res},
            as_json,
            f"已导入框架无关知识资产包（count={res['imported_count']}，全部强制降级 pattern 且排除外部复用证据）",
        )
        return 0

    return None
