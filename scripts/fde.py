#!/usr/bin/env python
"""FDE 统一交付主干 CLI（v0.2）：建项 / D-003 激活 / ARD / Evidence / GoLivePacket / 任务转证据。

用法示例：
    python scripts/fde.py create --tenant t1 --engagement e1 --customer ACME --title 索引顾问 --data-level L2
    python scripts/fde.py activate e1 --nda NDA-1 --sow SOW-1 --dri zhang@acme --compliance 脱敏离线
    python scripts/fde.py ard-create e1 --input ard.json
    python scripts/fde.py ard-lock e1 [--version 1]
    python scripts/fde.py evidence-add e1 --id ev-1 --ac AC-1 --kind eval --ref reports/eval.md
    python scripts/fde.py evidence-invalidate e1 ev-1 --by fde@local
    python scripts/fde.py packet-save e1 --evidence ev-1 [--status ready]
    python scripts/fde.py promote-task e1 task_abc123 [--ac AC-1]
    python scripts/fde.py trace e1 --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import agent_routing as fde_agent_routing  # noqa: E402
from v2.fde import airgap_ops as fde_airgap  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import capability_packs as fde_cap_packs  # noqa: E402
from v2.fde import change_quota_realism as fde_quota_realism  # noqa: E402
from v2.fde import data_lifecycle as fde_lifecycle_ops  # noqa: E402
from v2.fde import data_opportunity as fde_data_opp  # noqa: E402
from v2.fde import dispatch_bridge as fde_dispatch  # noqa: E402
from v2.fde import eval_evidence as fde_eval_evidence  # noqa: E402
from v2.fde import handover_bundle as fde_bundle  # noqa: E402
from v2.fde import local_executor as fde_local_exec  # noqa: E402
from v2.fde import operate_patrol as fde_patrol  # noqa: E402
from v2.fde import pg_readonly_intake as fde_pg_intake  # noqa: E402
from v2.fde import poc_shadow as fde_poc_shadow  # noqa: E402
from v2.fde import portfolio as fde_portfolio  # noqa: E402
from v2.fde import preflight as fde_preflight  # noqa: E402
from v2.fde import solution_manifest as fde_manifest  # noqa: E402
from v2.fde import team_auth as fde_team_auth  # noqa: E402
from v2.fde import template_extract as fde_tpl_extract  # noqa: E402
from v2.fde import template_lifecycle as fde_tpl_life  # noqa: E402
from v2.fde import trace as fde_trace  # noqa: E402
from v2.fde import value_operate as fde_value_op  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402


def _default_data_dir() -> Path:
    return REPO_ROOT / "var"


def _emit(payload: dict[str, Any], as_json: bool, summary: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(summary)


def _build_parser() -> argparse.ArgumentParser:
    root_common = argparse.ArgumentParser(add_help=False)
    root_common.add_argument("--data-dir", default=str(_default_data_dir()), help="数据目录（默认 <仓根>/var）")
    root_common.add_argument("--json", action="store_true", default=False, help="输出机器可读 JSON")

    # 子命令共享参数使用 SUPPRESS，避免子命令缺省值覆盖前置全局 --data-dir / --json
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help="数据目录（默认 <仓根>/var）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出机器可读 JSON")

    parser = argparse.ArgumentParser(
        prog="fde.py",
        description="班底 FDE 统一交付主干 CLI（file-first，不自动对外发布）",
        parents=[root_common],
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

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

    p_pg = sub.add_parser("pg-intake-build", parents=[common], help="将只读 PG 采样 JSON 转为脱敏 L3 入场包（待 DBA 复核）")
    p_pg.add_argument("--input", required=True, help="含 tables 与 queries 的采样 JSON 文件")
    p_pg.add_argument("--out-dir", required=True, help="输出五文件入场包目录")
    p_pg.add_argument("--package-id", required=True)
    p_pg.add_argument("--source-system", default="pg-readonly")
    p_pg.add_argument("--owner", default="fde@local")
    p_pg.add_argument("--window-start", required=True)
    p_pg.add_argument("--window-end", required=True)
    p_pg.add_argument("--reviewer", default="fde@local", help="脱敏复核人")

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

    p_ag_b = sub.add_parser("airgap-build", parents=[common], help="构建离线气隙部署包（D-045，严禁夹带密钥与客户数据）")
    p_ag_b.add_argument("--out", required=True, help="输出 ZIP 路径")
    p_ag_b.add_argument("--version", default="0.5.0")

    p_ag_v = sub.add_parser("airgap-verify", parents=[common], help="离线验真气隙部署包 SHA-256 与路径安全")
    p_ag_v.add_argument("bundle", help="待验真 ZIP 路径")

    p_bk_c = sub.add_parser("backup-create", parents=[common], help="创建 fde/portal 一致性校验备份包（D-047）")
    p_bk_c.add_argument("--out", required=True, help="输出备份 ZIP 路径")

    p_bk_d = sub.add_parser("backup-drill", parents=[common], help="在空沙箱目录执行备份恢复演练并验证事件链（D-047）")
    p_bk_d.add_argument("backup", help="备份 ZIP 路径")
    p_bk_d.add_argument("--sandbox", required=True, help="空沙箱恢复目录（禁止覆盖生产目录）")

    sub.add_parser("agent-list", parents=[common], help="列出五岗位 AI 员工卡与状态（D-022/D-024）")

    p_ag_reg = sub.add_parser("agent-register", parents=[common], help="注册新 AI 员工卡（初始强制 candidate）")
    p_ag_reg.add_argument("--id", required=True)
    p_ag_reg.add_argument("--name", required=True)
    p_ag_reg.add_argument("--family", required=True)
    p_ag_reg.add_argument("--deployment", default="cloud", choices=("cloud", "local"))
    p_ag_reg.add_argument("--max-data-level", default="L1", choices=("L1", "L2", "L3"))
    p_ag_reg.add_argument("--capability", action="append", required=True, choices=("fde_lead", "discovery_ard", "builder", "independent_reviewer", "ops_handover"))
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

    p_pre = sub.add_parser("preflight", parents=[common], help="执行全仓/私有化一键上线预检（存在 fail 项返回退出码 2）")
    p_pre.add_argument("--engagement", default="", help="可选：叠加检查指定 Engagement 的发布与事件链就绪度")
    p_pre.add_argument("--strict-privatization", action="store_true", default=False, help="严格私有化模式（要求非本地令牌文件且 SSO 配齐）")
    p_pre.add_argument("--probe-local-llm", action="store_true", default=False, help="附加只读探测本地隔离模型端点（GET /v1/models）")
    p_pre.add_argument("--scope", action="append", default=None, help="可选过滤 Engagement 白名单")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    as_json = bool(args.json)
    try:
        if args.cmd == "create":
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
            _emit(res, as_json, f"已创建 Engagement {args.engagement}（stage=draft, level={res['engagement']['data_level']}）")
            return 0

        if args.cmd == "activate":
            res = fde_writer.activate_engagement(
                data_dir,
                args.engagement,
                nda_ref=args.nda,
                sow_ref=args.sow,
                client_dri=args.dri,
                compliance_path=args.compliance,
                actor=args.actor,
            )
            _emit(res, as_json, f"已激活 Engagement {args.engagement}（stage={res['engagement']['stage']}）")
            return 0

        if args.cmd == "ard-create":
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
            _emit({"ard": ard.as_dict()}, as_json, f"已创建 ARD v{ard.version}（status={ard.status}）")
            return 0

        if args.cmd == "ard-lock":
            ard = fde_writer.lock_ard(data_dir, args.engagement, version=args.version)
            _emit({"ard": ard.as_dict()}, as_json, f"已锁定 ARD v{ard.version}")
            return 0

        if args.cmd == "evidence-add":
            ev = fde_writer.record_evidence(
                data_dir,
                args.engagement,
                evidence_id=args.id,
                ac_ids=args.ac,
                kind=args.kind,
                ref=args.ref,
                sha256=args.sha256,
            )
            _emit({"evidence": ev.as_dict()}, as_json, f"已登记 Evidence {ev.evidence_id}（visibility=internal）")
            return 0

        if args.cmd == "evidence-invalidate":
            ev = fde_writer.invalidate_evidence(
                data_dir,
                args.engagement,
                args.evidence_id,
                invalidated_by=args.by,
                reason=args.reason,
            )
            _emit({"evidence": ev.as_dict()}, as_json, f"已作废 Evidence {ev.evidence_id}")
            return 0

        if args.cmd == "packet-save":
            pkt = fde_writer.upsert_packet(
                data_dir, args.engagement, evidence_ids=args.evidence, status=args.status,
            )
            _emit({"packet": pkt.as_dict()}, as_json, f"已保存 GoLivePacket（status={pkt.status}, evidence={len(pkt.evidence_ids)}）")
            return 0

        if args.cmd == "promote-task":
            ev = fde_trace.promote_task_to_evidence(
                data_dir,
                args.engagement,
                args.task_id,
                ac_ids=args.ac,
                kind=args.kind,
                evidence_id=args.id,
            )
            _emit({"evidence": ev.as_dict()}, as_json, f"已将任务 {args.task_id} 转为内部 Evidence {ev.evidence_id}")
            return 0

        if args.cmd == "trace":
            detail = fde_api.engagement_detail(data_dir, args.engagement)
            out = {
                "engagement_id": args.engagement,
                "linked_tasks": detail["linked_tasks"],
                "ac_trace": detail["ac_trace"],
            }
            _emit(
                out,
                as_json,
                f"Engagement {args.engagement}：关联任务 {len(out['linked_tasks'])} 条，AC 追溯 {len(out['ac_trace'])} 条",
            )
            return 0

        if args.cmd == "manifest-save":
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
            _emit(
                {"solution_manifest": manifest},
                as_json,
                f"已保存 SolutionManifest v{manifest['version']}（tier={manifest['customization_tier']}, upgrade_supported={manifest['upgrade_supported']}）",
            )
            return 0

        if args.cmd == "manifest-show":
            manifest = fde_manifest.load_solution_manifest(data_dir, args.engagement)
            _emit(
                {"solution_manifest": manifest},
                as_json,
                "尚无 SolutionManifest" if manifest is None else f"SolutionManifest status={manifest['status']} tier={manifest.get('customization_tier', '-')}",
            )
            return 0

        if args.cmd == "handover-export":
            res = fde_bundle.export_handover_bundle(
                data_dir,
                args.engagement,
                Path(args.out),
                include_internal=bool(args.include_internal),
            )
            _emit(
                {"bundle": res},
                as_json,
                f"已导出交接包 {res['filename']}（files={res['file_count']}, sha256={res['bundle_sha256'][:12]}）",
            )
            return 0

        if args.cmd == "handover-verify":
            res = fde_bundle.verify_handover_bundle(Path(args.bundle_zip))
            _emit(
                {"verification": res},
                as_json,
                f"交接包验真通过：{res['engagement_id']}（files={res['file_count']}, sha256={res['bundle_sha256'][:12]}）",
            )
            return 0

        if args.cmd == "pg-intake-build":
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
            _emit(
                {"intake_package": res},
                as_json,
                f"已生成脱敏入场包 {res['package_id']}（queries={res['query_count']}, dba_decision={res['dba_decision']}, l3_acceptance=False）",
            )
            return 0

        if args.cmd == "legal-hold":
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
            _emit(
                {"legal_hold": hold},
                as_json,
                f"Engagement {args.engagement} Legal Hold: enabled={hold['enabled']}",
            )
            return 0

        if args.cmd == "purge":
            rec = fde_lifecycle_ops.purge_engagement(
                data_dir,
                args.engagement,
                confirm_engagement_id=args.confirm,
                reason=args.reason,
                actor=args.actor,
            )
            _emit(
                {"purge": rec},
                as_json,
                f"已彻底清理 Engagement {args.engagement}（removed_dirs={rec['removed_dirs']}，存证已入 deletion-ledger.jsonl）",
            )
            return 0

        if args.cmd == "template-extract":
            res = fde_tpl_extract.extract_and_save_pattern_template(
                data_dir,
                args.engagement,
                template_id=args.template_id,
                name=args.name,
                owner=args.owner,
                version=args.version,
                verified_by=args.verified_by,
            )
            _emit(
                res,
                as_json,
                f"已从 {args.engagement} 脱敏沉淀 pattern 模板 {args.template_id}@{args.version}",
            )
            return 0

        if args.cmd == "operator-add":
            res = fde_team_auth.create_operator(
                data_dir,
                operator_id=args.id,
                email=args.email,
                name=args.name,
                role=args.role,
                engagement_scopes=args.scope,
            )
            _emit(
                res,
                as_json,
                f"已创建操作员 {res['operator']['operator_id']}（role={res['operator']['role']}）；一次性令牌仅本次返回，请妥善保管",
            )
            return 0

        if args.cmd == "operator-list":
            rows = fde_team_auth.list_operators(data_dir)
            _emit({"operators": rows}, as_json, f"命名操作员共 {len(rows)} 位")
            return 0

        if args.cmd == "operator-revoke":
            op = fde_team_auth.revoke_operator(data_dir, args.operator_id)
            _emit({"operator": op}, as_json, f"已撤销操作员 {op['operator_id']}")
            return 0

        if args.cmd == "poc-save":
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
            _emit({"poc_contract": poc}, as_json, f"已保存 POC Contract（{poc['start_date']} ~ {poc['target_end_date']}）")
            return 0

        if args.cmd == "poc-decide":
            poc = fde_poc_shadow.decide_poc_contract(
                data_dir,
                args.engagement,
                decision=args.decision,
                client_dri_signoff=args.dri_signoff,
                fde_lead_signoff=args.lead_signoff,
                decision_note=args.note,
            )
            _emit({"poc_contract": poc}, as_json, f"已落定 POC 决策：{poc['decision']}")
            return 0

        if args.cmd == "shadow-record":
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
            _emit({"shadow_run": rec}, as_json, f"已登记 ShadowRun {rec['run_id']}（stage={rec['stage']}, verdict={rec['verdict']}）")
            return 0

        if args.cmd == "shadow-summary":
            summary = fde_poc_shadow.summarize_shadow_readiness(data_dir, args.engagement)
            _emit({"shadow_summary": summary}, as_json, f"Shadow 硬门：ready={summary['shadow_gate_ready']}（runs={summary['run_count']}）")
            return 0

        if args.cmd == "data-opportunity-save":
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
            _emit({"data_opportunity": opp}, as_json, f"已保存 Data Opportunity Map v{opp['version']}（ready_for_ard={opp['ready_for_ard']}, highest={opp['highest_data_level']}）")
            return 0

        if args.cmd == "scorecard-save":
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
            _emit({"scorecard": sc}, as_json, f"已保存七维记分卡（avg={sc['average_score']}, operate_readiness={sc['operate_readiness']}）")
            return 0

        if args.cmd == "post-launch-review-add":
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
            _emit({"review": rec}, as_json, f"已登记 {rec['window']} 运营复盘 {rec['review_id']}（decision={rec['decision']}）")
            return 0

        if args.cmd == "quota-renegotiate":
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
            _emit({"change_quota": quota}, as_json, f"已刷新 {args.engagement} 变更配额基线={quota['baseline_points']}（上限 {quota['quota_limit']}）")
            return 0

        if args.cmd == "airgap-build":
            meta = fde_airgap.build_airgap_bundle(REPO_ROOT, Path(args.out), release_version=args.version)
            _emit({"airgap_bundle": meta}, as_json, f"已构建气隙部署包 {meta['path']}（files={meta['file_count']}, sha256={meta['bundle_sha256'][:12]}）")
            return 0

        if args.cmd == "airgap-verify":
            res = fde_airgap.verify_airgap_bundle(Path(args.bundle))
            _emit({"verification": res}, as_json, f"气隙包验真通过（version={res['release_version']}, files={res['file_count']}）")
            return 0

        if args.cmd == "backup-create":
            meta = fde_airgap.create_data_backup(data_dir, Path(args.out))
            _emit({"backup": meta}, as_json, f"已生成一致性备份 {meta['path']}（files={meta['file_count']}, sha256={meta['bundle_sha256'][:12]}）")
            return 0

        if args.cmd == "backup-drill":
            drill = fde_airgap.verify_and_restore_drill(Path(args.backup), Path(args.sandbox))
            _emit({"drill": drill}, as_json, f"恢复演练完成：passed={drill['drill_passed']}（engagements={len(drill['restored_engagements'])}, corrupt={len(drill['corrupt_items'])}）")
            return 0 if drill["drill_passed"] else 2

        if args.cmd == "agent-list":
            payload = fde_agent_routing.list_agent_cards(data_dir)
            _emit(payload, as_json, f"AI 员工卡共 {len(payload['agents'])} 张（source={payload['source']}）")
            return 0

        if args.cmd == "agent-register":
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
            _emit({"agent": card}, as_json, f"已注册员工卡 {card['agent_id']}（status={card['status']}）")
            return 0

        if args.cmd == "agent-transition":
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
            _emit({"agent": card}, as_json, f"已将 {card['agent_id']} 状态跃迁至 {card['status']}")
            return 0

        if args.cmd == "agent-route":
            res = fde_agent_routing.select_agent_for_role(
                data_dir,
                role=args.role,
                data_level=args.data_level,
                builder_model_family=args.builder_family,
                pinned_agent_id=args.pin,
                prefer_low_cost=bool(args.low_cost),
            )
            _emit({"routing": res}, as_json, f"路由结果：{res['selected']['agent_id']}（family={res['selected']['model_family']}, mode={res['selection_mode']}）")
            return 0

        if args.cmd == "capability-packs":
            payload = fde_cap_packs.list_capability_packs(include_knowledge=bool(args.include_knowledge))
            _emit(payload, as_json, f"D-023 五岗位能力包共 {payload['count']} 个")
            return 0

        if args.cmd == "dispatch-plan":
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
            _emit(
                {"dispatch_plan": plan},
                as_json,
                f"真派单计划：{plan['selected_agent']['agent_id']} → {plan['executor']}（level={plan['effective_data_level']}, pack={plan['capability_pack']['pack_sha256']}）",
            )
            return 0

        if args.cmd == "eval-run":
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
            _emit(
                res,
                as_json,
                f"EvalRun {er['run_id']} 完成：verdict={er['verdict']} pass_rate={er['pass_rate']} sha256={er['artifact_sha256'][:12]}",
            )
            return 0

        if args.cmd == "eval-promote-agent":
            res = fde_eval_evidence.promote_agent_with_eval_run(
                data_dir,
                args.engagement,
                args.run_id,
                agent_id=args.agent_id,
                actor=args.actor,
                reviewed_by=args.reviewed_by,
                reason=args.reason,
            )
            _emit(
                res,
                as_json,
                f"已凭 EvalRun {res['eval_run_id']} 晋级 {res['agent']['agent_id']} → {res['agent']['status']}（pass_rate={res['pass_rate']}）",
            )
            return 0

        if args.cmd == "eval-record-evidence":
            ev = fde_eval_evidence.record_evidence_from_eval_run(
                data_dir,
                args.engagement,
                args.run_id,
                ac_ids=args.ac,
                actor=args.actor,
            )
            _emit(
                {"evidence": ev},
                as_json,
                f"已凭 EvalRun {args.run_id} 补登记内部证据 {ev['evidence_id']}（AC={','.join(ev['ac_ids'])}）",
            )
            return 0

        if args.cmd == "portfolio":
            summary = fde_portfolio.build_portfolio_summary(
                data_dir, allowed_engagements=args.scope,
            )
            _emit(
                {"portfolio": summary},
                as_json,
                f"经营驾驶舱：项目 {summary['total_engagements']} 个（异常 {summary['corrupt_count']}），行动队列 {summary['attention_count']} 项，release_ready={summary['gates_health']['release_ready_count']}",
            )
            return 0

        if args.cmd == "patrol-config":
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
            _emit(
                {"patrol_config": cfg},
                as_json,
                f"已保存 {args.engagement} 巡检配置（suite={cfg['suite_name']}, schedule={cfg['schedule']}, enabled={cfg['enabled']}）",
            )
            return 0

        if args.cmd == "patrol-run":
            res = fde_patrol.run_engagement_patrol(
                data_dir,
                args.engagement,
                patrol_id=args.patrol_id,
                actor=args.actor,
                notify=False if args.no_notify else None,
            )
            pr = res["patrol_run"]
            _emit(
                res,
                as_json,
                f"巡检 {pr['patrol_id']} 完成：status={pr['status']} pass_rate={pr['pass_rate']} sha256={pr['artifact_sha256'][:12]}",
            )
            return 0

        if args.cmd == "patrol-portfolio":
            res = fde_patrol.run_portfolio_patrol(
                data_dir,
                allowed_engagements=args.scope,
                actor=args.actor,
                notify=False if args.no_notify else None,
            )
            _emit(
                {"portfolio_patrol": res},
                as_json,
                f"组合巡检完成：执行 {res['executed_count']} 个（健康 {res['healthy_count']} / 告警 {res['alert_count']} / 跳过 {res['skipped_count']} / 错误 {res['error_count']}）",
            )
            return 0

        if args.cmd == "template-reuse":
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
            _emit(
                res,
                as_json,
                f"已登记模板复用：{res['saved']['template_id']}@{res['saved']['version']}（level={res['template']['level']}, reuses={res['report']['successful_reuses']}）",
            )
            return 0

        if args.cmd == "template-feedback":
            res = fde_tpl_life.record_product_feedback(
                data_dir,
                template_id=args.template_id,
                base_version=args.base_version,
                new_version=args.new_version,
                knowledge_refs=args.knowledge,
                component_refs=args.component,
                lesson_refs=args.lesson,
            )
            _emit(
                res,
                as_json,
                f"已追加产品回流：{res['saved']['template_id']}@{res['saved']['version']}（feedback_refs={res['report']['feedback_ref_count']}）",
            )
            return 0

        if args.cmd == "template-review":
            rev = fde_tpl_life.record_promotion_review(
                data_dir,
                template_id=args.template_id,
                base_version=args.base_version,
                target_level=args.to,
                reviewer=args.reviewer,
                decision=args.decision,
                note=args.note,
            )
            _emit(
                {"review": rev},
                as_json,
                f"已记录模板独立复核：{rev['template_id']}@{rev['base_version']} → {rev['target_level']}（decision={rev['decision']}, sha256={rev['attestation_sha256'][:12]}）",
            )
            return 0

        if args.cmd == "template-promote":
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
            _emit(
                res,
                as_json,
                f"模板升格完成：{res['saved']['template_id']}@{res['saved']['version']} → {res['template']['level']}",
            )
            return 0

        if args.cmd == "local-probe":
            probe = fde_local_exec.probe_local_endpoint(args.profile)
            _emit(
                {"local_probe": probe},
                as_json,
                f"本地模型探测（{probe['executor']}）：reachable={probe['reachable']} host={probe['base_url_host'] or '—'} models={probe['models_count']} {probe['error']}",
            )
            return 0 if probe["reachable"] else 2

        if args.cmd == "preflight":
            report = fde_preflight.run_preflight(
                REPO_ROOT,
                data_dir,
                engagement_id=args.engagement,
                strict_privatization=bool(args.strict_privatization),
                allowed_engagements=args.scope,
                probe_local_llm=bool(args.probe_local_llm),
            )
            s = report["summary"]
            _emit(
                {"preflight": report},
                as_json,
                f"交付预检完成：ready={report['ready']}（pass={s['pass']} / warn={s['warn']} / fail={s['fail']}，contract={report['contract_version']}）",
            )
            return 0 if report["ready"] else 2

    except (
        fde_writer.FdeWriteError,
        fde_manifest.ManifestError,
        fde_bundle.BundleError,
        fde_pg_intake.PgIntakeError,
        fde_lifecycle_ops.LifecycleError,
        fde_tpl_extract.TemplateExtractError,
        fde_tpl_life.TemplateLifecycleError,
        fde_team_auth.TeamAuthError,
        fde_poc_shadow.PocShadowError,
        fde_data_opp.DataOpportunityError,
        fde_value_op.ValueOperateError,
        fde_quota_realism.QuotaRealismError,
        fde_airgap.AirgapOpsError,
        fde_agent_routing.AgentRoutingError,
        fde_cap_packs.CapabilityPackError,
        fde_dispatch.DispatchBridgeError,
        fde_eval_evidence.EvalEvidenceError,
        fde_patrol.OperatePatrolError,
        fde_local_exec.LocalExecutorError,
        KeyError,
        OSError,
        ValueError,
    ) as exc:
        code = getattr(exc, "code", "error")
        print(f"错误：{code}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
