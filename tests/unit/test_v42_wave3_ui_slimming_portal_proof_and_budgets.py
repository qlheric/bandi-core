"""v4.2.0 Wave 3 验收单测：双前端瘦身预算、懒加载分包、4 步引导流、门户 Before/After 铁证、OpenAPI 4.2.0 与离线 Showcase 纯度。"""

from __future__ import annotations

import re
from pathlib import Path

from v2.fde import asgi_app as fde_asgi_app
from v2.fde import http_app as fde_http_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_v42_core_file_line_budgets_and_lazy_chunks() -> None:
    """硬预算锁死：核心前后端文件行数与懒加载独立分包 / 首包 gzip 上限。"""
    budgets: list[tuple[str, int]] = [
        ("v2/fde/patch_sandbox.py", 650),
        ("v2/fde/ac_worker.py", 700),
        ("v2/fde/worker_runtime.py", 1350),
        ("v2/console/fde_routes.py", 920),
        ("fde-ui/src/components/AcWorkerPanel.tsx", 550),
        ("fde-portal/src/App.tsx", 600),
    ]
    for rel, limit in budgets:
        p = REPO_ROOT / rel
        assert p.is_file(), f"缺少目标文件 {rel}"
        lines = len(p.read_text(encoding="utf-8").splitlines())
        assert lines < limit, f"{rel} 实际 {lines} 行，超出硬预算 < {limit} 行"

    ac_panel = (REPO_ROOT / "fde-ui/src/components/AcWorkerPanel.tsx").read_text(encoding="utf-8")
    ac_review_box = (REPO_ROOT / "fde-ui/src/components/AcRunReviewBox.tsx").read_text(encoding="utf-8")
    ac_combined = ac_panel + "\n" + ac_review_box
    assert "lazy(() => import('./PatchDiffViewer'))" in ac_combined
    assert "lazy(() => import('./GoldenShadowEvalPanel'))" in ac_combined
    assert "from './PatchDiffViewer'" not in ac_combined
    assert "from './GoldenShadowEvalPanel'" not in ac_combined

    portal_pages = (REPO_ROOT / "fde-portal/src/portalPages.tsx").read_text(encoding="utf-8")
    assert "lazy(() => import('./portalDeliveryProof'))" in portal_pages
    assert "from './portalDeliveryProof'" not in portal_pages

    ui_assets = REPO_ROOT / "fde-ui/dist/assets"
    if ui_assets.is_dir():
        assert len(list(ui_assets.glob("PatchDiffViewer-*.js"))) >= 1
        assert len(list(ui_assets.glob("GoldenShadowEvalPanel-*.js"))) >= 1
        idx_gz = list(ui_assets.glob("index-*.js.gz"))
        rv_gz = list(ui_assets.glob("react-vendor-*.js.gz"))
        if idx_gz and rv_gz:
            total_gz = idx_gz[0].stat().st_size + rv_gz[0].stat().st_size
            assert total_gz <= 115 * 1024, f"fde-ui 首包 gzip 超限：{total_gz} B > 115 KiB"

    portal_assets = REPO_ROOT / "fde-portal/dist/assets"
    if portal_assets.is_dir():
        assert len(list(portal_assets.glob("portalDeliveryProof-*.js"))) >= 1
        p_idx_gz = list(portal_assets.glob("index-*.js.gz"))
        if p_idx_gz:
            assert p_idx_gz[0].stat().st_size <= 85 * 1024, f"fde-portal 首包 gzip 超限：{p_idx_gz[0].stat().st_size} B"


def test_v42_ui_slimming_guided_flow_and_api_cleanup() -> None:
    """核验多语言 Docker/TDRL 控件、反作弊与补丁交接包导出、黄金回归面板、4 步引导流、闲置 API 清理及门户零泄露。"""
    launcher = (REPO_ROOT / "fde-ui/src/components/AcBatchLauncher.tsx").read_text(encoding="utf-8")
    for runner in ("unittest", "pytest", "node_test", "npm_test", "go_test", "cargo_test"):
        assert runner in launcher, f"AcBatchLauncher 缺少多语言运行器 {runner}"
    assert "maxRepairRounds" in launcher and "ac-worker-tdrl-rounds" in launcher

    diff_viewer = (REPO_ROOT / "fde-ui/src/components/PatchDiffViewer.tsx").read_text(encoding="utf-8")
    assert "patch-anticheat-badge" in diff_viewer
    assert "patch-tdrl-timeline" in diff_viewer
    assert "patch-download-handoff-btn" in diff_viewer
    assert "downloadPatchHandoffPackZip" in diff_viewer

    golden_panel = (REPO_ROOT / "fde-ui/src/components/GoldenShadowEvalPanel.tsx").read_text(encoding="utf-8")
    for src_kind in ("ac_run_failure", "portal_cr_rejection", "field_discovery_conflict", "sla_log_anomaly"):
        assert src_kind in golden_panel
    assert "REGRESSION_BLOCKED" in golden_panel and "shadow-diff-cards" in golden_panel

    wizard = (REPO_ROOT / "fde-ui/src/components/QuickDeliveryWizard.tsx").read_text(encoding="utf-8")
    assert "wizard-step-4-pane" in wizard
    assert "verify-patch-pack" in wizard
    assert "v4.2.0" in wizard

    api_dir_text = "\n".join(
        p.read_text(encoding="utf-8") for p in (REPO_ROOT / "fde-ui/src/api").glob("*.ts")
    )
    for dead_fn in (
        "export async function getA2aTask",
        "export async function createSystemSupportBundle",
        "export async function verifySystemArchive(",
        "export async function simulateDispatchPlan",
        "export async function getContextLedger",
        "export async function dispatchAcRun",
    ):
        assert dead_fn not in api_dir_text, f"闲置 API 未清理：{dead_fn}"

    proof_src = (REPO_ROOT / "fde-portal/src/portalDeliveryProof.tsx").read_text(encoding="utf-8")
    assert "portal-delivery-verification-proof" in proof_src
    assert "portal-shadow-diff-summary" in proof_src
    assert "portal-verified-patches-list" in proof_src
    assert "localStorage" not in proof_src
    assert "unified_diff" not in proof_src


def test_v42_openapi_version_and_showcase_offline_purity(tmp_path: Path) -> None:
    """核验 OpenAPI >= 4.2.0 契约版本与离线 Showcase 零外部链接纯度。"""
    fde_app = fde_http_app.FdeApp(data_dir=tmp_path)
    asgi = fde_asgi_app.create_asgi_app(fde_app, portal_only=False)
    schema = asgi.openapi()
    from v2 import bandi_cli

    assert schema["info"]["version"] == bandi_cli.BANDI_DISPLAY_VERSION

    ext_url_re = re.compile(r"""(?:href|src)\s*=\s*["']https?://""", re.IGNORECASE)
    for rel in ("docs/showcase/index.html", "docs/showcase/architecture.html"):
        html = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert ("v4.2." in html or "v4.3." in html or "v4.4." in html or "v4.5." in html), f"{rel} 版本未同步"
        assert ext_url_re.search(html) is None, f"{rel} 存在禁止的外部 http(s) 资源链接"


def test_dsh_redteam_hardening_all_11_findings_and_live_contract(tmp_path: Path) -> None:
    """DSH 第三家异源评审 11/11 全量回归与真实前后端 JSON 契约锁死。"""
    from v2.eval import runner as eval_runner
    from v2.fde import eval_evidence, golden_eval, store, writer as fde_writer

    # 1) 真实后端生成黄金用例 + 带 trajectory_drift_findings 的 Shadow-Diff + Portal attestation
    fde_writer.create_engagement(
        tmp_path,
        tenant_id="default",
        engagement_id="eng-dsh-ui",
        customer="DSH Corp",
        title="Contract Verify",
        data_level="L2",
    )
    compiled = golden_eval.compile_golden_case_from_failure(
        tmp_path,
        "eng-dsh-ui",
        source_type="sla_log_anomaly",
        source_id="sla-1",
        target_path="metrics.json",
        metric_path="latency_p95_ms",
        max_threshold=200,
        actor="fde@corp.com",
    )
    gdoc = compiled["golden_case"]
    # 验证后端真实形状：eval_case.assertions + fingerprint_sha256（DSH #1）
    assert "eval_case" in gdoc and isinstance(gdoc["eval_case"]["assertions"], list)
    assert "assertions" not in gdoc
    assert "fingerprint_sha256" in gdoc

    ws_base = tmp_path / "ws_base"
    ws_cand = tmp_path / "ws_cand"
    ws_base.mkdir()
    ws_cand.mkdir()
    (ws_base / "metrics.json").write_text('{"latency_p95_ms": 250}', encoding="utf-8")
    (ws_base / "traj.json").write_text(
        '{"tool_trace": [{"tool": "search"}, {"tool": "list"}], "steps": 2}', encoding="utf-8"
    )
    (ws_cand / "metrics.json").write_text('{"latency_p95_ms": 120}', encoding="utf-8")
    (ws_cand / "traj.json").write_text(
        '{"tool_trace": [{"tool": "search"}, {"tool": "read_file"}], "steps": 6}', encoding="utf-8"
    )

    case_obj = eval_runner.EvalCase.from_dict(gdoc["eval_case"])
    traj_case = eval_runner.EvalCase.from_dict(
        {
            "case_id": "case-traj-drift",
            "task_id": "task-traj-drift",
            "assertions": [
                {
                    "type": "trajectory_assert",
                    "path": "traj.json",
                    "trajectory_rules": {"max_steps": 10},
                }
            ],
        }
    )
    base_res = eval_evidence.execute_eval_run(
        tmp_path,
        "eng-dsh-ui",
        run_id="eval-base-1",
        suite_name="golden-ui",
        cases=[case_obj, traj_case],
        workspace=ws_base,
        actor="fde@corp.com",
    )
    cand_res = eval_evidence.execute_eval_run(
        tmp_path,
        "eng-dsh-ui",
        run_id="eval-cand-1",
        suite_name="golden-ui",
        cases=[case_obj, traj_case],
        workspace=ws_cand,
        actor="fde@corp.com",
    )
    sdiff = golden_eval.run_shadow_diff(
        tmp_path,
        "eng-dsh-ui",
        baseline_run_id=base_res["eval_run"]["run_id"],
        candidate_run_id=cand_res["eval_run"]["run_id"],
        actor="fde@corp.com",
    )["shadow_diff"]
    assert isinstance(sdiff["trajectory_drift_findings"], list) and len(sdiff["trajectory_drift_findings"]) >= 1
    assert isinstance(sdiff["trajectory_drift_findings"][0], dict)
    assert "case_id" in sdiff["trajectory_drift_findings"][0] and "kind" in sdiff["trajectory_drift_findings"][0]

    # 2) 验证前端源码严格按上述真实契约消费（DSH #1/#2/#3）
    golden_panel = (REPO_ROOT / "fde-ui/src/components/GoldenShadowEvalPanel.tsx").read_text(encoding="utf-8")
    assert "gc.eval_case?.assertions" in golden_panel
    assert "gc.assertions.length" not in golden_panel
    assert "formatTrajectoryDrift" in golden_panel
    assert "reqSeqRef" in golden_panel
    assert "seededRef" in golden_panel
    assert "[...(eRes.eval_summary?.runs ?? [])].reverse()" in golden_panel
    assert "}, [engagementId])" in golden_panel

    # 3) 验证 AcWorkerPanel（含拆分子组件 AcRunReviewBox）重试保留上下文、失败不清 instruction、保留审计字段且 < 550 行（DSH #4/#6/#9）
    ac_panel = (REPO_ROOT / "fde-ui/src/components/AcWorkerPanel.tsx").read_text(encoding="utf-8")
    ac_review_box = (REPO_ROOT / "fde-ui/src/components/AcRunReviewBox.tsx").read_text(encoding="utf-8")
    ac_combined = ac_panel + "\n" + ac_review_box
    assert len(ac_panel.splitlines()) < 550
    assert "lastDispatchByRunRef" in ac_panel
    assert "latestDraftRef" in ac_panel
    assert "run.ai_review.verifier_mode" in ac_combined
    assert "run.ai_review.rubric_binding.applied_redline_codes" in ac_combined
    assert "run.review.review_mode" in ac_combined

    launcher = (REPO_ROOT / "fde-ui/src/components/AcBatchLauncher.tsx").read_text(encoding="utf-8")
    assert "onDraftSync" in launcher
    assert "if (ok) setInstruction('')" in launcher

    # 4) 验证 QuickDeliveryWizard 跨项目清空 docResult、api 下载带超时与 401 重试及 Content-Disposition（DSH #5/#7）
    wizard = (REPO_ROOT / "fde-ui/src/components/QuickDeliveryWizard.tsx").read_text(encoding="utf-8")
    assert wizard.count("setDocResult(null)") >= 3

    wf_api = (REPO_ROOT / "fde-ui/src/api/workflows.ts").read_text(encoding="utf-8")
    assert "fetchAuthedResponse(" in wf_api
    assert "parseSafeFilenameFromDisposition(" in wf_api
    assert "content-disposition" in wf_api

    # 5) 验证 Portal 铁证卡不与后端 20 条上限矛盾（DSH #8）及预算校验脚本存在且被 CI 调用（DSH #10）
    proof = (REPO_ROOT / "fde-portal/src/portalDeliveryProof.tsx").read_text(encoding="utf-8")
    assert "dv.verified_patches.slice(0, 6)" not in proof
    assert "dv.verified_patches.map(" in proof

    assert (REPO_ROOT / "scripts/check_frontend_budgets.mjs").is_file()
    ci_yml = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "node scripts/check_frontend_budgets.mjs" in ci_yml

    # 顺带核验 Portal attestation 真实契约字段齐备
    att = golden_eval.build_portal_delivery_verification_attestation(tmp_path, "eng-dsh-ui")
    assert att["golden_case_count"] == 1
    assert att["shadow_diff_count"] == 1
    assert att["latest_shadow_diff"]["verdict"] == "IMPROVED"
    assert store.engagement_dir(tmp_path, "eng-dsh-ui").is_dir()

