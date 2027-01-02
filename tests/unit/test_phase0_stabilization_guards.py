"""Phase 0 止血清零回归守卫（静态源码 + 样式契约断言）。"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FDE_UI_SRC = REPO_ROOT / "fde-ui" / "src"
FDE_PORTAL_SRC = REPO_ROOT / "fde-portal" / "src"


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def _all_ts_sources(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for ext in ("*.ts", "*.tsx"):
        for p in sorted(root.rglob(ext)):
            out[p.relative_to(REPO_ROOT).as_posix()] = _strip_comments(p.read_text(encoding="utf-8"))
    return out


def test_phase0_zero_window_confirm_quant_lens_and_hardcoded_actor_across_frontends() -> None:
    all_src = {**_all_ts_sources(FDE_UI_SRC), **_all_ts_sources(FDE_PORTAL_SRC)}
    for rel, code in all_src.items():
        assert "window.confirm(" not in code, f"{rel} 仍残留 window.confirm"
        assert "quant-lens" not in code, f"{rel} 仍残留 quant-lens 硬编码路径占位符"
        assert "invalidated_by: 'fde@local'" not in code, f"{rel} 仍硬编码 invalidated_by"


def test_phase0_fde_ui_clock_swr_keys_css_and_guards() -> None:
    app = _strip_comments((FDE_UI_SRC / "App.tsx").read_text(encoding="utf-8"))
    clock = _strip_comments((FDE_UI_SRC / "components" / "ClockBadge.tsx").read_text(encoding="utf-8"))
    list_view = _strip_comments((FDE_UI_SRC / "views" / "ListView.tsx").read_text(encoding="utf-8"))
    ev_vis_panel = _strip_comments(
        (FDE_UI_SRC / "components" / "EvidenceVisibilityPanel.tsx").read_text(encoding="utf-8")
    )
    team_panel = _strip_comments((FDE_UI_SRC / "components" / "TeamGovernancePanel.tsx").read_text(encoding="utf-8"))
    ctx_panel = _strip_comments((FDE_UI_SRC / "components" / "ContextLedgerPanel.tsx").read_text(encoding="utf-8"))
    ac_panel = _strip_comments((FDE_UI_SRC / "components" / "AcWorkerPanel.tsx").read_text(encoding="utf-8"))
    css = (FDE_UI_SRC / "styles.css").read_text(encoding="utf-8")

    # 1) 独立 ClockBadge，App 不再跑 1Hz setInterval
    assert "setInterval" in clock and "ClockBadge" in app
    assert "setInterval" not in app

    # 2) 移除整屏 READING EVIDENCE BUS 替换与自动 selected 写回双请求
    assert "READING EVIDENCE BUS" not in app
    assert "topbar-progress" in app

    # 3) 四个项目视图全部绑定 key={current.engagement_id}
    assert app.count("key={current.engagement_id}") >= 4

    # 4) 缺失 CSS 定义全补齐 + 物理按压态 + reduced-motion 兜底
    for token in (
        "--bg-subtle:",
        "--ok:",
        ".admin-field",
        ".pill--ok",
        ".pill--warn",
        ".pill--bad",
        ".panel__body",
        ".admin-btn--danger",
        ":active",
        "@media (prefers-reduced-motion: reduce)",
    ):
        assert token in css, f"fde-ui/src/styles.css 缺少 {token}"

    # 5) TeamGovernancePanel 接入 ActionConfirmModal 且 Legal Hold 视觉危险分级
    assert "ActionConfirmModal" in team_panel and "admin-btn--danger" in team_panel

    # 6) EvidenceVisibilityPanel client 可见性切入二次确认
    on_vis = ev_vis_panel[ev_vis_panel.index("const onSetVisibility"):ev_vis_panel.index("return (")]
    assert "visibility === 'client'" in on_vis and "confirmAction(" in on_vis

    # 7) ListView 筛选基于结构化门禁字段，不匹配 next_action 文本
    assert "item.next_action.includes" not in list_view
    assert "needsAttention(" in list_view

    # 8) 白名单工作区下拉接入
    assert "listAllowedWorkspaces(" in ctx_panel
    assert "listAllowedWorkspaces(" in ac_panel


def test_phase0_fde_portal_confirm_dragdrop_toast_otp_and_a11y() -> None:
    app = _strip_comments((FDE_PORTAL_SRC / "App.tsx").read_text(encoding="utf-8"))
    pages = _strip_comments((FDE_PORTAL_SRC / "portalPages.tsx").read_text(encoding="utf-8"))
    route_pages = _strip_comments((FDE_PORTAL_SRC / "portalRoutePages.tsx").read_text(encoding="utf-8"))
    req_panels = _strip_comments((FDE_PORTAL_SRC / "portalRequestsPanels.tsx").read_text(encoding="utf-8"))
    combined_pages = pages + "\n" + route_pages + "\n" + req_panels
    combined_app = app + "\n" + route_pages
    css = (FDE_PORTAL_SRC / "styles.css").read_text(encoding="utf-8")

    # v4.5.1：AcRow / RequirementsPage / GoLiveZone 懒加载拆入 portalRoutePages.tsx
    assert "AcRow" in combined_app and "PortalConfirmDialog" in combined_pages
    assert "OtpCountdown" in combined_app and "OtpCountdown" in combined_pages
    assert "otpInputRef" in combined_app
    for handler in ("onDragEnter", "onDragOver", "onDragLeave", "onDrop"):
        assert handler in combined_pages, f"UploadZone 缺少 {handler}"
    assert "position: fixed;" in css
    assert ".dropzone.is-dragging" in css
    assert ":active" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
