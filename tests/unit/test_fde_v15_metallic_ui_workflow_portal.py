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
