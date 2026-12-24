"""零外部客户数据的内部 Shadow Dogfooding 全链路自举演练引擎（v1.3.0 · D-019）。

设计目标：
- 以 `bandi-core` 自身作为合成内部交付对象（`engagement_id="bandi-core-internal-dogfood"`），
  在独立隔离沙箱目录中无副作用走通 15 个 FDE 核心生产闭环步骤；
- **零外部客户数据**：不读任何真实客户数据，不污染仓库 `var/` 生产目录；
- **诚实边界**：全程强制维持 `l3_acceptance=False`、`dba_reviewed=False`、`l3_real_acceptance_count=0`，
  绝不伪造外部 DBA 签认或跳级假绿。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from v2.portal import admin as portal_admin

from . import airgap_ops
from . import api as fde_api
from . import capability_matrix
from . import discovery
from . import eval_evidence
from . import handover_bundle
from . import handover_drill
from . import handover_report
from . import index_cache
from . import operate_patrol
from . import poc_shadow
from . import preflight
from . import sla_triage_accelerator
from . import solution_manifest
from . import value_operate
from . import writer as fde_writer

DOGFOOD_SCHEMA_VERSION = "fde-internal-shadow-dogfood-v1"
DOGFOOD_ENGAGEMENT_ID = "bandi-core-internal-dogfood"


class DogfoodError(ValueError):
    """内部自举演练异常。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_internal_shadow_dogfood(repo_root: Path, sandbox_dir: Path) -> dict[str, Any]:
    """在独立沙箱目录执行 15 步零外部客户数据内部自举全链路彩排。"""
    repo = Path(repo_root).resolve()
    sandbox = Path(sandbox_dir).resolve()
    if sandbox.exists() and any(sandbox.iterdir()):
        raise DogfoodError("sandbox_not_empty", "自举沙箱目录必须为空，禁止覆盖已有目录")

    data_dir = sandbox / "data"
    out_dir = sandbox / "artifacts"
    eval_ws = sandbox / "eval-workspace"
    restore_sandbox = sandbox / "restore-drill-sandbox"
    data_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_ws.mkdir(parents=True, exist_ok=True)

    # 准备内部确定性只读评测工作区样本（完全来自合成内部自检文件，零外部客户数据）
    (eval_ws / "health-check.txt").write_text("bandi-core-internal-ok\nversion=1.3.0\n", encoding="utf-8")

    eid = DOGFOOD_ENGAGEMENT_ID
    steps: list[dict[str, Any]] = []

    def _record(step_id: str, ok: bool, detail: str) -> None:
        steps.append({"step": step_id, "ok": bool(ok), "detail": detail})

    # 1) Create + D-003 Activate
    fde_writer.create_engagement(
        data_dir,
        tenant_id="internal-dogfood",
        engagement_id=eid,
        customer="Bandi-Internal-Self-Dogfood",
        title="班底核心 v1.3 内部自举交付闭环演练",
        data_level="L2",
    )
    act = fde_writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="INTERNAL-DOGFOOD-NDA-NONE",
        sow_ref="INTERNAL-DOGFOOD-SOW-V13",
        client_dri="internal-dri@bandi.local",
        compliance_path="零外部客户数据/纯内网离线自举",
        actor="fde-dogfood@bandi.local",
    )
    _record("01_create_and_activate", act["engagement"]["stage"] == "discovery", "D-003 准入校验激活通过")

    # 2) Discovery Brief + Capability Matrix + Handover Drill 三门禁就位（严格遵循三份契约）
    discovery.save_brief(
        data_dir,
        {
            "format_version": 1,
            "engagement_id": eid,
            "version": 1,
            "problem": {
                "statement": "验证 FDE 全生命周期离线交付闭环与只读诊断自举能力",
                "target_user": "内部 FDE 交付团队",
                "task": "发版前自举验证交付全链路",
                "frequency": "每次发版",
                "consequence": "交付链路回归风险",
            },
            "maps": {
                "stakeholders": [
                    {"role": "business_owner", "name": "内部产品负责", "responsibility": "结果验收"},
                    {"role": "real_user", "name": "内部 FDE 工程师", "responsibility": "日常使用"},
                    {"role": "data_owner", "name": "内部运维负责", "responsibility": "合成样本治理"},
                    {"role": "decision_maker", "name": "发布裁决人", "responsibility": "发版拍板"},
                ],
                "process": {
                    "steps": ["立项激活", "门禁锁定", "离线导出与验真", "恢复演练"],
                    "exceptions": ["坏事件链或损坏清单 fail-closed 阻断"],
                    "pain_points": ["手工逐项验证耗时长"],
                },
                "systems_data": {
                    "systems": [{"name": "bandi-core-sandbox", "interface": "本地隔离目录", "owner": "FDE核心组"}],
                    "data_sources": [
                        {
                            "name": "合成内部自检采样",
                            "authoritative": True,
                            "fields": ["service", "endpoint", "latency_ms", "status_code"],
                            "quality": "确定性合成样本",
                            "access_owner": "FDE核心组",
                            "update_mode": "演练即时生成",
                        }
                    ],
                },
                "risk_permissions": {
                    "data_level": "L2",
                    "allowed_scope": "仅隔离沙箱与合成内部数据",
                    "prohibited": ["真实客户数据", "生产库写操作"],
                    "human_review": "独立人工复核与 L3 诚实口径",
                    "rollback": "销毁临时沙箱目录",
                },
                "value_decision": {
                    "metrics": [
                        {
                            "name": "自举全链路通过率",
                            "baseline": "手工分步验证",
                            "target": "15/15 自动化闭环",
                            "source": "dogfood-receipt.json",
                            "window": "每次发版",
                            "decision_owner": "发布裁决人",
                        }
                    ],
                    "decision_owner": "发布裁决人",
                    "continue_criteria": ["15/15 步骤全通过"],
                    "stop_conditions": ["任一验真或恢复演练失败"],
                    "pause_conditions": [],
                },
            },
            "psf": {
                "specific": {
                    "who": "内部 FDE 工程师",
                    "task": "发版前自举验证交付全链路",
                    "frequency": "每次发版",
                    "consequence": "交付链路回归风险",
                },
                "valuable": {
                    "time": "将发版前手工彩排压缩至数秒",
                    "quality": "消除隐性集成漂移",
                    "revenue": "",
                    "risk": "零真实客户数据暴露",
                    "adoption": "",
                },
                "feasible": {
                    "data": True,
                    "technology": True,
                    "system": True,
                    "security": True,
                    "people": True,
                    "time": True,
                },
                "ai_fit": "suitable",
                "ai_fit_reason": "具备明确契约与确定性离线验真门禁",
            },
        },
    )
    capability_matrix.save_capability_matrix(
        data_dir,
        {
            "format_version": 1,
            "engagement_id": eid,
            "version": 1,
            "roles": [
                {
                    "role": "ops_handover",
                    "capabilities": [
                        {
                            "capability": "offline_handover_verify",
                            "test_id": "dogfood-cap-1",
                            "checks": ["single_task", "negative_control", "artifact_trace"],
                            "input_ref": "dogfood:sandbox",
                            "expected_ref": "dogfood:verified",
                            "observed_ref": "dogfood:receipt",
                            "negative_control_ref": "dogfood:tamper-reject",
                            "reviewer": "ops-reviewer@bandi.local",
                            "passed": True,
                        }
                    ],
                }
            ],
        },
    )
    handover_drill.save_handover_drill(
        data_dir,
        {
            "format_version": 1,
            "engagement_id": eid,
            "version": 1,
            "operator": "内部 FDE 值班员",
            "performed": ["use", "troubleshoot", "restore", "train"],
            "backup_ref": "dogfood:backup-zip",
            "restore_ref": "dogfood:restore-drill-sandbox",
            "solution_manifest_ref": "dogfood:manifest-v1.3.0",
            "evidence_refs": ["dogfood:ev-1", "dogfood:ev-2"],
            "restore_verified": True,
            "secrets_rotated": True,
            "verified_by": "fde-dogfood@bandi.local",
            "verified_at": "2026-12-24T12:00:00Z",
        },
    )
    _record("02_three_gates_saved", True, "Discovery / Capability / Handover 三门禁文件落盘")

    # 3) Data Opportunity Map + ARD create & lock
    from . import data_opportunity

    opp = data_opportunity.save_data_opportunity_map(
        data_dir,
        eid,
        sources=[
            {
                "source_id": "src-internal-logs",
                "name": "合成内部控制台延迟采样",
                "system_type": "logs",
                "data_level": "L2",
                "access_mode": "desensitized_export",
                "quality_score": 5,
                "opportunity_score": 4,
                "pain_point": "发布前需自动校验 SLA 漂移与交付报告",
                "proposed_use_case": "只读内部自举演练与 SLA 漂移聚类诊断",
                "blockers": [],
            }
        ],
        summary="零外部数据的内部自举数据源地图",
        assessed_by="fde-dogfood@bandi.local",
    )
    ard = fde_writer.create_ard(
        data_dir,
        eid,
        problem="建立可确定性复现的内部自举交付闭环",
        scope="内部沙箱闭环、离线交付报告与只读诊断模板",
        non_goals=["不接触真实客户数据", "不自动执行生产写操作"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "内部自检 EvalRun 100% 通过并产出 SHA-256 证据", "verification": "EvalRun"},
            {"ac_id": "AC-2", "statement": "单文件离线 HTML 交付报告与交接包通过离线验真", "verification": "Offline Verify"},
        ],
    )
    locked_ard = fde_writer.lock_ard(data_dir, eid, version=ard.version)
    _record(
        "03_data_opp_and_ard_locked",
        bool(opp["ready_for_ard"]) and locked_ard.status == "locked",
        f"ARD v{locked_ard.version} locked, highest_level={opp['highest_data_level']}",
    )

    # 4) SolutionManifest
    man = solution_manifest.save_solution_manifest(
        data_dir,
        eid,
        version="1.3.0",
        core_version="1.3.0",
        customization_tier="L0",
        deliverable_kind="agent_app",
        extensions=[],
        rollback_ref="git:v1.2.0",
        runbook_ref="docs/fde-privatization-operations-handbook.md",
        notes="内部自举 L0 配置验证",
        updated_by="fde-dogfood@bandi.local",
    )
    _record("04_solution_manifest", man["upgrade_supported"] is True, f"tier={man['customization_tier']} v{man['version']}")

    # 5) POC Contract (14d) + Go decision
    poc_shadow.save_poc_contract(
        data_dir,
        eid,
        goal="在 14 天内验证内部自举交付全闭环",
        falsification_criteria=["任一离线验真或备份恢复演练失败即中止"],
        client_dri="internal-dri@bandi.local",
        fde_lead="fde-lead@bandi.local",
        start_date="2026-12-24",
        duration_days=14,
    )
    poc = poc_shadow.decide_poc_contract(
        data_dir,
        eid,
        decision="go",
        client_dri_signoff="internal-dri@bandi.local",
        fde_lead_signoff="fde-lead@bandi.local",
        decision_note="内部自举验证通过准入",
    )
    _record("05_poc_contract_go", poc["decision"] == "go", "POC 14 天契约联合落定 go")

    # 6) EvalRun + 自动转内部 Evidence + 额外客户可见证据 + GoLivePacket
    eval_cases = [
        {
            "case_id": "dogfood-health-file",
            "task_id": "task-dogfood-1",
            "assertions": [
                {
                    "type": "file_contains",
                    "path": "health-check.txt",
                    "contains": "bandi-core-internal-ok",
                }
            ],
        },
        {
            "case_id": "dogfood-version-check",
            "task_id": "task-dogfood-2",
            "assertions": [
                {
                    "type": "file_contains",
                    "path": "health-check.txt",
                    "contains": "version=1.3.0",
                }
            ],
        },
    ]
    eval_res = eval_evidence.execute_eval_run(
        data_dir,
        eid,
        run_id="dogfood-eval-01",
        suite_name="internal-dogfood-suite",
        suite_version="1.0.0",
        workspace=eval_ws,
        cases=eval_cases,
        ac_ids=["AC-1"],
        actor="fde-dogfood@bandi.local",
        auto_record_evidence=True,
    )
    ev_ac2 = fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-dogfood-client-ac2",
        ac_ids=["AC-1", "AC-2"],
        kind="verification",
        ref="dogfood/offline-verify.json",
        sha256=eval_res["eval_run"]["artifact_sha256"],
    )
    # 将 ev_ac2 显式标为 client 可见，保留 EvalRun 自动生成的证据为 internal 验证脱敏边界
    portal_admin.set_evidence_visibility(
        data_dir,
        engagement_id=eid,
        evidence_id=ev_ac2.evidence_id,
        visibility="client",
        actor_email="fde-dogfood@bandi.local",
    )
    pkt = fde_writer.upsert_packet(
        data_dir, eid, evidence_ids=[ev_ac2.evidence_id], status="ready",
    )
    _record(
        "06_eval_evidence_packet",
        eval_res["eval_run"]["verdict"] == "PASS" and pkt.status == "ready",
        f"EvalRun PASS sha={eval_res['eval_run']['artifact_sha256'][:12]}",
    )

    # 7) ShadowRun 渐进灰度 (sandbox_replay -> shadow -> canary)
    for rid, stage, pct in (
        ("sh-dogfood-1", "sandbox_replay", None),
        ("sh-dogfood-2", "shadow", None),
        ("sh-dogfood-3", "canary", 10),
    ):
        poc_shadow.record_shadow_run(
            data_dir,
            eid,
            run_id=rid,
            stage=stage,
            sample_count=50,
            divergence_count=0,
            critical_errors=0,
            rollback_tested=True,
            stop_triggered=False,
            verdict="pass",
            evidence_ref=f"dogfood/{rid}.log",
            operator="fde-dogfood@bandi.local",
            canary_pct=pct,
            stop_conditions=["critical_errors > 0"],
        )
    sh_sum = poc_shadow.summarize_shadow_readiness(data_dir, eid)
    rollout = sh_sum.get("rollout") if isinstance(sh_sum.get("rollout"), dict) else {}
    _record(
        "07_shadow_canary_gate",
        bool(sh_sum.get("shadow_gate_ready")),
        f"current_max_stage={rollout.get('current_max_stage') or 'none'}",
    )

    # 8) 七维记分卡 + Operate 配置 + 第二个只读 SLA 诊断加速器实跑 + 模板种子入库
    dims = {
        k: {"score": 90, "evidence_level": "E2", "gate_type": "hard_gate" if k in ("ac", "dod", "risk_compliance") else "scorecard", "note": "内部自举实测"}
        for k in ("ac", "dod", "adoption", "value", "risk_compliance", "operability", "economics")
    }
    sc = value_operate.save_scorecard(
        data_dir,
        eid,
        dimensions=dims,
        goodhart_guardrails=["不得用合成自举分数替代真实客户 L3 DBA 签认"],
        adoption_plan={
            "stage": "supervised",
            "embedded_workflow": "内部 FDE 发版前自举验证流水线",
            "target_rate": 0.85,
            "current_rate": 0.90,
        },
        operate_config={
            "monitoring_enabled": True,
            "regression_suite_ref": "tests/unit/test_fde_v13_dogfood_report_accelerator_clamd.py",
            "drift_check_enabled": True,
            "sla_target": "P95 < 1000ms / error_rate < 2%",
            "rollback_runbook_ref": "docs/fde-privatization-operations-handbook.md",
        },
        updated_by="fde-dogfood@bandi.local",
    )
    sla_diag = sla_triage_accelerator.analyze_sla_logs(
        baseline_samples=[
            {"service": "bandi-console", "endpoint": "/api/fde/engagements", "latency_ms": 42, "status_code": 200},
            {"service": "bandi-console", "endpoint": "/api/fde/engagements", "latency_ms": 55, "status_code": 200},
        ],
        current_samples=[
            {"service": "bandi-console", "endpoint": "/api/fde/engagements", "latency_ms": 48, "status_code": 200},
            {"service": "bandi-console", "endpoint": "/api/fde/engagements", "latency_ms": 60, "status_code": 200},
        ],
    )
    seeded = sla_triage_accelerator.seed_builtin_templates(data_dir)
    _record(
        "08_scorecard_sla_accelerator_templates",
        bool(sc["operate_readiness"]) and sla_diag["readonly_only"] and seeded["seeded_count"] == 2,
        f"operate_readiness={sc['operate_readiness']}, sla_severity={sla_diag['severity']}, templates={seeded['seeded_count']}",
    )

    # 9) Portal 显式发布不可变快照
    pub = portal_admin.publish_release(data_dir, eid, published_by="fde-dogfood@bandi.local")
    pub_sha = str(getattr(pub, "sha256", "") or "")
    _record("09_portal_release_published", bool(pub_sha), f"snapshot={pub_sha[:12]}")

    # 10) 单文件离线 HTML 交付报告生成 + 独立验真 + 隐私检查（绝不含 internal 证据）
    report_path = out_dir / f"handover-report-{eid}.html"
    rep_meta = handover_report.export_handover_report(data_dir, eid, report_path)
    rep_html = report_path.read_text(encoding="utf-8")
    rep_ver = handover_report.verify_handover_report_html(rep_html)
    internal_ev_id = str((eval_res.get("evidence") or {}).get("evidence_id") or "")
    no_internal_leak = (not internal_ev_id) or (internal_ev_id not in rep_html)
    _record(
        "10_offline_html_report_verified",
        bool(rep_ver["verified"]) and no_internal_leak and ("http://" not in rep_html and "https://" not in rep_html),
        f"sha={rep_meta['report_sha256'][:12]}, bytes={rep_meta['bytes']}",
    )

    # 11) 离线交接 ZIP 包导出 + 独立验真
    bundle_path = out_dir / f"handover-bundle-{eid}.zip"
    b_meta = handover_bundle.export_handover_bundle(data_dir, eid, bundle_path, include_internal=False)
    b_ver = handover_bundle.verify_handover_bundle(bundle_path)
    _record("11_handover_bundle_verified", bool(b_ver.get("valid")), f"files={b_meta['file_count']} sha={b_meta['bundle_sha256'][:12]}")

    # 12) D-031 可丢弃 SQLite 只读索引重建与逐字段对账
    idx_reb = index_cache.rebuild_index(data_dir)
    idx_par = index_cache.verify_index_parity(data_dir)
    _record("12_d031_sqlite_index_parity", bool(idx_par["parity_ok"]), f"engagements={idx_reb['engagement_count']}")

    # 13) D-047 一致性备份 + 独立空沙箱恢复演练
    bk_path = out_dir / "dogfood-backup.zip"
    airgap_ops.create_data_backup(data_dir, bk_path)
    drill = airgap_ops.verify_and_restore_drill(bk_path, restore_sandbox)
    _record("13_backup_restore_drill", bool(drill["drill_passed"]), f"restored={len(drill['restored_engagements'])}")

    # 14) Operate 自动回归巡检（囚禁在项目目录内）
    patrol_dir = data_dir / "fde" / "engagements" / eid / "dogfood-patrol-ws"
    patrol_dir.mkdir(parents=True, exist_ok=True)
    (patrol_dir / "health-check.txt").write_text("bandi-core-internal-ok\nversion=1.3.0\n", encoding="utf-8")
    operate_patrol.save_patrol_config(
        data_dir,
        eid,
        suite_name="dogfood-operate-patrol",
        cases=eval_cases,
        workspace_subdir="dogfood-patrol-ws",
        schedule="daily",
        min_pass_rate=1.0,
        enabled=True,
        notify_on_alert=False,
        owner="fde-dogfood@bandi.local",
        updated_by="fde-dogfood@bandi.local",
    )
    patrol_res = operate_patrol.run_engagement_patrol(
        data_dir, eid, patrol_id="patrol-dogfood-1", actor="patrol@bandi.local", notify=False,
    )
    _record("14_operate_patrol_healthy", patrol_res["patrol_run"]["status"] == "healthy", f"pass_rate={patrol_res['patrol_run']['pass_rate']}")

    # 15) Preflight 全仓/单沙箱验真 + 诚实 L3 核查
    pre = preflight.run_preflight(repo, data_dir, strict_privatization=False)
    detail = fde_api.engagement_detail(data_dir, eid)
    ladder = detail["realism_ladder"]
    l3_acceptance_val = bool(ladder.get("l3_acceptance", False))
    dba_reviewed_val = bool(ladder.get("dba_reviewed", False))
    l3_honest = (
        l3_acceptance_val is False
        and dba_reviewed_val is False
        and pre.get("l3_real_acceptance_count") == 0
    )
    _record(
        "15_preflight_and_l3_honesty",
        bool(pre["ready"]) and l3_honest,
        f"preflight_ready={pre['ready']}, current_level={ladder.get('current_level')}, l3_acceptance={l3_acceptance_val}, dba_reviewed={dba_reviewed_val}",
    )

    all_passed = all(item["ok"] for item in steps)
    report = {
        "schema_version": DOGFOOD_SCHEMA_VERSION,
        "executed_at": _now_iso(),
        "engagement_id": eid,
        "zero_external_customer_data": True,
        "l3_acceptance": False,
        "dba_reviewed": False,
        "l3_real_acceptance_count": int(pre.get("l3_real_acceptance_count") or 0),
        "passed": all_passed,
        "steps_passed": sum(1 for s in steps if s["ok"]),
        "steps_total": len(steps),
        "steps": steps,
        "artifacts": {
            "html_report": str(report_path),
            "handover_bundle": str(bundle_path),
            "backup_zip": str(bk_path),
        },
    }
    (out_dir / "dogfood-receipt.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return report


__all__ = [
    "DOGFOOD_ENGAGEMENT_ID",
    "DOGFOOD_SCHEMA_VERSION",
    "DogfoodError",
    "run_internal_shadow_dogfood",
]
