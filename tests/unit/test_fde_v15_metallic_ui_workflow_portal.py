"""v1.5.0 双前端沉稳浅金属视觉体系、阶段牵引条、快捷命令面板与 Client Portal 模块化测试。"""

from __future__ import annotations

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def test_both_frontends_brushed_metallic_theme_without_crt_scanlines_or_storage() -> None:
    ui_css = (REPO_ROOT / "fde-ui" / "src" / "styles.css").read_text(encoding="utf-8")
    portal_css = (REPO_ROOT / "fde-portal" / "src" / "styles.css").read_text(encoding="utf-8")

    for name, css in (("fde-ui", ui_css), ("fde-portal", portal_css)):
        # 彻底移除旧版 CRT 扫描线与荧光网格
        assert "repeating-linear-gradient(180deg, transparent 0 3px" not in css, name
        assert "body::before" not in css, name
        assert "body::after" not in css, name
        # 默认为低眩光浅色金属底（color-scheme: light），且提供深枪铁暗色切换令牌
        assert "color-scheme: light;" in css, name
        assert ':root[data-theme="dark"]' in css, name
        assert "color-scheme: dark;" in css, name
        # 禁止外部字体/CDN 导入
        assert not re.search(r"https?://", css), name
        assert "@import" not in css, name
        # 防横向滚动使用 overflow-x: clip
        assert "overflow-x: clip;" in css, name
        # 保留 1px 金属高光斜面变量
        assert "--bevel:" in css, name

    # fde-ui / fde-portal 新增组件与 App 均严禁使用 localStorage / sessionStorage（api.ts 既有 token/csrf 除外）
    for rel in (
        "fde-ui/src/App.tsx",
        "fde-ui/src/components/NextActionBar.tsx",
        "fde-ui/src/components/CommandPalette.tsx",
        "fde-portal/src/App.tsx",
        "fde-portal/src/portalHelpers.ts",
        "fde-portal/src/portalPages.tsx",
    ):
        raw = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"https?://", raw), rel
        code = _strip_comments(raw)
        assert "localStorage" not in code, rel
        assert "sessionStorage" not in code, rel
        assert "document.cookie" not in code, rel
        if rel.startswith("fde-portal/"):
            assert not re.search(r"console\.(log|info|debug|warn|error)", code), rel


def test_fde_ui_guided_next_action_bar_and_command_palette_wiring() -> None:
    app_src = _strip_comments((REPO_ROOT / "fde-ui" / "src" / "App.tsx").read_text(encoding="utf-8"))
    next_src = _strip_comments(
        (REPO_ROOT / "fde-ui" / "src" / "components" / "NextActionBar.tsx").read_text(encoding="utf-8")
    )
    pal_src = _strip_comments(
        (REPO_ROOT / "fde-ui" / "src" / "components" / "CommandPalette.tsx").read_text(encoding="utf-8")
    )

    # App 接线 NextActionBar、CommandPalette 与纯内存双主题切换
    assert "NextActionBar" in app_src
    assert "CommandPalette" in app_src
    assert "data-theme" in app_src
    assert "Ctrl K" in app_src
    assert "深枪铁" in app_src and "浅钛灰" in app_src

    # NextActionBar 严格依据 stage 与 delivery_gates.release_blockers 推导，不伪造就绪
    assert "detail.delivery_gates?.release_blockers" in next_src
    assert "stage === 'draft'" in next_src
    assert "ard_not_locked" in next_src
    assert "ac_uncovered" in next_src
    assert "client_signoff_pending" in next_src

    # CommandPalette 支持键盘上下选择、Enter 执行与 Esc 关闭
    assert "Escape" in pal_src and "ArrowDown" in pal_src and "ArrowUp" in pal_src and "Enter" in pal_src
    assert "onToggleTheme" in pal_src


def test_fde_portal_modularization_targets_and_bilingual_navigation() -> None:
    app_path = REPO_ROOT / "fde-portal" / "src" / "App.tsx"
    helpers_path = REPO_ROOT / "fde-portal" / "src" / "portalHelpers.ts"
    pages_path = REPO_ROOT / "fde-portal" / "src" / "portalPages.tsx"

    assert helpers_path.is_file()
    assert pages_path.is_file()

    app_lines = app_path.read_text(encoding="utf-8").splitlines()
    # v1.4.0 前为 1,024 行；v1.5.0 模块化瘦身目标 < 600 行（OpenSpec 契约）
    assert len(app_lines) < 600, f"fde-portal/src/App.tsx 仍过大：{len(app_lines)} 行"

    app_src = "\n".join(app_lines)
    pages_src = pages_path.read_text(encoding="utf-8")
    for zh in ("项目概览", "需求与验收", "交付证据", "变更与审批"):
        assert zh in app_src, zh
    assert "深枪铁" in pages_src and "浅钛灰" in pages_src


def test_native_modal_auth_dialogs_and_portal_invite_entry() -> None:
    """回归：fde-ui 401 走原生 <dialog> 认证弹窗而非页内 DATA LINK FAULT；portal 区分裸访与过期并提供邀请粘贴弹窗。"""
    ui_app = _strip_comments((REPO_ROOT / "fde-ui" / "src" / "App.tsx").read_text(encoding="utf-8"))
    ui_modal = _strip_comments(
        (REPO_ROOT / "fde-ui" / "src" / "components" / "TokenAuthModal.tsx").read_text(encoding="utf-8")
    )
    ui_css = (REPO_ROOT / "fde-ui" / "src" / "styles.css").read_text(encoding="utf-8")
    portal_app = _strip_comments((REPO_ROOT / "fde-portal" / "src" / "App.tsx").read_text(encoding="utf-8"))
    portal_gate = _strip_comments(
        (REPO_ROOT / "fde-portal" / "src" / "PortalAuthGate.tsx").read_text(encoding="utf-8")
    )
    portal_helpers = _strip_comments(
        (REPO_ROOT / "fde-portal" / "src" / "portalHelpers.ts").read_text(encoding="utf-8")
    )
    portal_css = (REPO_ROOT / "fde-portal" / "src" / "styles.css").read_text(encoding="utf-8")

    # fde-ui：TokenAuthModal 用原生 <dialog> + showModal，零 localStorage/外链
    assert "<dialog" in ui_modal and "showModal()" in ui_modal
    assert "localStorage" not in ui_modal and "sessionStorage" not in ui_modal
    assert not re.search(r"https?://", ui_modal)
    assert "overscroll-behavior: contain" in ui_css
    # App.tsx 识别 401 不落页内 DATA LINK FAULT，且重试按钮绑定 reload 而非 no-op setSelected(selected)
    assert "TokenAuthModal" in ui_app and "isAuthError(cause)" in ui_app
    assert "onClick={reload}" in ui_app
    assert "setSelected(selected)" not in ui_app
    assert "输入操作令牌" in ui_app

    # fde-portal：裸访区分 need_invite（不误报过期），并支持原生 <dialog> 粘贴邀请链接/令牌
    assert "phase: 'need_invite'" in portal_app and "需要项目邀请凭证" in portal_app
    assert "PortalGateSplash" in portal_app and "InviteTokenModal" in portal_gate
    assert "<dialog" in portal_gate and "showModal()" in portal_gate
    assert "localStorage" not in portal_gate and "sessionStorage" not in portal_gate
    assert "export function extractInviteToken" in portal_helpers
    assert "overscroll-behavior: contain" in portal_css
    assert not re.search(r"https?://", portal_helpers)
    assert not re.search(r"https?://", portal_gate)


def test_pilot_ux_polish_full_vendor_ui_file_upload_and_native_confirm_modals() -> None:
    """回归（Stage 0 实战试点打磨 #1-#5）：全 UI 采管表单 + 本地 JSON 上传 + 原生 <dialog> 确认/输入 + AC 覆盖与预览明细。"""
    confirm_modal = _strip_comments(
        (REPO_ROOT / "fde-ui" / "src" / "components" / "ActionConfirmModal.tsx").read_text(encoding="utf-8")
    )
    vg_panel = _strip_comments(
        (REPO_ROOT / "fde-ui" / "src" / "components" / "VendorGovernancePanel.tsx").read_text(encoding="utf-8")
    )
    ard_view = _strip_comments((REPO_ROOT / "fde-ui" / "src" / "views" / "ArdView.tsx").read_text(encoding="utf-8"))
    ev_view = _strip_comments((REPO_ROOT / "fde-ui" / "src" / "views" / "EvidenceView.tsx").read_text(encoding="utf-8"))
    admin_view = _strip_comments((REPO_ROOT / "fde-ui" / "src" / "views" / "AdminView.tsx").read_text(encoding="utf-8"))
    v04_panels = _strip_comments(
        (REPO_ROOT / "fde-ui" / "src" / "components" / "V04DeliveryPanels.tsx").read_text(encoding="utf-8")
    )

    admin_panels = "\n".join(
        _strip_comments((REPO_ROOT / "fde-ui" / "src" / "components" / fn).read_text(encoding="utf-8"))
        for fn in (
            "ReleasePanel.tsx",
            "InvitationsPanel.tsx",
            "EvidenceVisibilityPanel.tsx",
            "ChangeRequestPanel.tsx",
        )
    )
    # 统一原生 <dialog> 确认/输入弹窗替代所有 window.confirm / window.prompt
    assert "<dialog" in confirm_modal and "showModal()" in confirm_modal
    assert "localStorage" not in confirm_modal and not re.search(r"https?://", confirm_modal)
    for name, src in (("ArdView", ard_view), ("EvidenceView", ev_view), ("AdminPanels", admin_panels)):
        assert "window.confirm(" not in src, name
        assert "window.prompt(" not in src, name
        assert "ActionConfirmModal" in src, name
    assert "window.confirm(" not in admin_view and "window.prompt(" not in admin_view

    # #1 + #2：VendorGovernancePanel 文件上传 + 基准登记 + 供应商提交 + 绑定回执全 UI 闭环
    assert 'type="file"' in vg_panel and "accept=\".json,application/json\"" in vg_panel
    assert "registerVendorBenchmark(" in vg_panel
    assert "createVendorSubmission(" in vg_panel
    assert "bindVendorSubmissionReceipt(" in vg_panel
    assert 'aria-label="外部回执类型"' in vg_panel

    # #3：ARD 锁版更新成功提示 & 动态 AC 占位符
    assert "已锁定 ARD v${ard.version}" in ard_view
    assert "placeholder={`AC-${idx + 1}`}" in ard_view

    # #4：Data Opportunity Map 列表展示 source_id 且分组控件各自有 aria-label
    assert "<code>{item.source_id}</code>" in v04_panels
    assert 'aria-label="数据源系统类型"' in v04_panels
    assert 'aria-label="数据源密级"' in v04_panels
    assert 'aria-label="数据源访问方式"' in v04_panels
    assert 'aria-label="数据质量分(1-5)"' in v04_panels
    assert 'aria-label="业务机会分(1-5)"' in v04_panels

    # #5：EvidenceView 顶部验收覆盖率徽标 & ReleasePanel 候选内容摘要
    assert "验收覆盖 {acCovered}/{acTotal}" in ev_view
    assert "候选内容摘要" in admin_panels
