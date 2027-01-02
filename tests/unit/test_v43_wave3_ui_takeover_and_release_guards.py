"""v4.3.0 Wave 3 零主包增量 UI、OpenAPI 4.3.0、Showcase 离线纯度与 7 大核心文件行数预算守卫测试。"""

from __future__ import annotations

from pathlib import Path
import re

from v2.fde import asgi_app as fde_asgi_app, http_app as fde_http_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_v43_core_line_budgets_and_lazy_hitl_ui_surface() -> None:
    """守住全部 7 条核心文件行数硬红线，确认 HITL 接管/模型升级抽屉均位于懒加载 PatchDiffViewer 中。"""
    budgets = {
        "v2/fde/patch_sandbox.py": 650,
        "v2/fde/ac_worker.py": 700,
        "v2/fde/worker_runtime.py": 1350,
        "v2/console/fde_routes.py": 920,
        "v2/portal/http_api.py": 950,
        "fde-ui/src/components/AcWorkerPanel.tsx": 550,
        "fde-portal/src/App.tsx": 600,
    }
    for rel, cap in budgets.items():
        cnt = len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert cnt < cap, f"{rel} 超过行数预算：{cnt} >= {cap}"

    viewer_src = (REPO_ROOT / "fde-ui/src/components/PatchDiffViewer.tsx").read_text(encoding="utf-8")
    for token in (
        "patch-open-takeover-btn",
        "patch-takeover-drawer",
        "patch-open-escalate-btn",
        "patch-escalate-drawer",
        "patch-lineage-badge",
        "patch-multifile-focus-badge",
        "patch-git-apply-hint",
        "bandi apply-pack",
    ):
        assert token in viewer_src, f"PatchDiffViewer 缺少 v4.3.0 HITL/谱系/Git 落盘要素：{token}"

    api_wf = (REPO_ROOT / "fde-ui/src/api/workflows.ts").read_text(encoding="utf-8")
    assert "export async function takeoverAcRunPatch" in api_wf
    assert "export async function escalateAcRunPatch" in api_wf


def test_v43_openapi_version_and_showcase_offline_purity(tmp_path: Path) -> None:
    """核验 OpenAPI 与单一版本常量同步（含 takeover/escalate 路径）及离线 Showcase 零外链纯度。"""
    from v2 import bandi_cli

    fde_app = fde_http_app.FdeApp(data_dir=tmp_path)
    asgi = fde_asgi_app.create_asgi_app(fde_app, portal_only=False)
    schema = asgi.openapi()
    assert schema["info"]["version"] == bandi_cli.BANDI_DISPLAY_VERSION
    paths = schema.get("paths") or {}
    assert "/api/fde/engagements/{engagement_id}/ac-runs/{run_id}/patch/takeover" in paths
    assert "/api/fde/engagements/{engagement_id}/ac-runs/{run_id}/patch/escalate" in paths

    ext_url_re = re.compile(r"""(?:href|src)\s*=\s*["']https?://""", re.IGNORECASE)
    for rel in ("docs/showcase/index.html", "docs/showcase/architecture.html"):
        html = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "v4.5." in html, f"{rel} 未同步至 v4.5.x"
        assert ext_url_re.search(html) is None, f"{rel} 存在禁止的外部 http(s) 资源链接"
