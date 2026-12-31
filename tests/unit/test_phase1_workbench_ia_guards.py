"""Phase 1 动态模块工作台 IA + UX8 + 全中文化回归守卫（静态源码与契约断言）。"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FDE_UI_SRC = REPO_ROOT / "fde-ui" / "src"
FDE_PORTAL_SRC = REPO_ROOT / "fde-portal" / "src"


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def test_phase1_two_domain_navigation_and_global_governance_decoupling() -> None:
    app = _strip_comments((FDE_UI_SRC / "App.tsx").read_text(encoding="utf-8"))
    gov = _strip_comments((FDE_UI_SRC / "views" / "GlobalGovernanceView.tsx").read_text(encoding="utf-8"))
    inbox = _strip_comments((FDE_UI_SRC / "views" / "AttentionInboxView.tsx").read_text(encoding="utf-8"))

    # 双域左侧导航（全局域 + 当前项目 4 动态工位），删除顶部重复 eng-head__tabs
    assert 'data-testid="rail-group-global"' in app
    assert 'data-testid="rail-group-project"' in app
    for tid in ("nav-inbox", "nav-list", "nav-governance", "nav-overview", "nav-ard", "nav-evidence", "nav-admin"):
        assert f'data-testid="{tid}"' in app, tid
    assert "eng-head__tabs" not in app

    # 全局治理与待我处理均完全解绑对“先选某个项目”的假依赖，且严禁把伪项目 'global' 当 engagement_id 提交
    assert "globalOnly={true}" in gov
    assert 'engagementId=""' in gov
    assert "TemplateCatalogPanel" in gov
    team_gov = _strip_comments((FDE_UI_SRC / "components" / "TeamGovernancePanel.tsx").read_text(encoding="utf-8"))
    tpl_life = _strip_comments((FDE_UI_SRC / "components" / "TemplateLifecyclePanel.tsx").read_text(encoding="utf-8"))
    assert "|| 'global'" not in team_gov
    assert 'data-testid="tpl-reuse-engagement-select"' in tpl_life
    assert "buildAttentionQueue" in inbox
    assert 'testId="inbox-needs-you"' in inbox
    assert 'testId="inbox-working"' in inbox
    assert 'testId="inbox-settled"' in inbox
    assert "NEEDS YOU" not in inbox and "WORKING" not in inbox and "SETTLED" not in inbox

    # 零浏览器存储写入与零外链
    for src in (app, gov, inbox):
        assert "localStorage" not in src
        assert "sessionStorage" not in src
        assert not re.search(r"https?://", src)


def test_phase1_dynamic_module_slideover_toast_who_and_mel_paradigms() -> None:
    ws_mod = _strip_comments((FDE_UI_SRC / "components" / "WorkspaceModule.tsx").read_text(encoding="utf-8"))
    sheet = _strip_comments((FDE_UI_SRC / "components" / "SlideOverSheet.tsx").read_text(encoding="utf-8"))
    toast = _strip_comments((FDE_UI_SRC / "components" / "ToastHost.tsx").read_text(encoding="utf-8"))
    next_bar = _strip_comments((FDE_UI_SRC / "components" / "NextActionBar.tsx").read_text(encoding="utf-8"))
    rel_panel = _strip_comments((FDE_UI_SRC / "components" / "ReleasePanel.tsx").read_text(encoding="utf-8"))
    list_view = _strip_comments((FDE_UI_SRC / "views" / "ListView.tsx").read_text(encoding="utf-8"))
    ard_view = _strip_comments((FDE_UI_SRC / "views" / "ArdView.tsx").read_text(encoding="utf-8"))
    ev_view = _strip_comments((FDE_UI_SRC / "views" / "EvidenceView.tsx").read_text(encoding="utf-8"))
    ov_view = _strip_comments((FDE_UI_SRC / "views" / "OverviewView.tsx").read_text(encoding="utf-8"))

    # 空客暗舱三态动态模块壳
    assert "'focus' | 'calm' | 'historical'" in ws_mod
    assert "历史阶段只读复盘" in ws_mod
    assert "WorkspaceModule" in ov_view

    # 重表单统收进右侧 SlideOverSheet（含焦点陷阱、焦点归还与提交中防误关），悬浮 Toast 替代整页顶跳
    assert 'role="dialog"' in sheet and "Escape" in sheet and "previousFocusRef" in sheet and "ev.key === 'Tab'" in sheet
    assert "if (!busy) onClose()" in sheet
    assert 'data-testid="toast-host"' in toast
    for name, src in (("ListView", list_view), ("ArdView", ard_view), ("EvidenceView", ev_view), ("OverviewView", ov_view)):
        assert "SlideOverSheet" in src, name

    # 跨项目锚点跳转等待目标详情挂载、CR 切换重置表单防串单、L2/L3 切离 L1 自动复位外部模式
    app_src = _strip_comments((FDE_UI_SRC / "App.tsx").read_text(encoding="utf-8"))
    cr_panel = _strip_comments((FDE_UI_SRC / "components" / "ChangeRequestPanel.tsx").read_text(encoding="utf-8"))
    ac_panel = _strip_comments((FDE_UI_SRC / "components" / "AcWorkerPanel.tsx").read_text(encoding="utf-8"))
    assert "detailId !== selected" in app_src
    assert "setAssessImpact('')" in cr_panel and "setLeadComment('')" in cr_panel
    assert "dataLevel !== 'L1' && mode === 'external_cli_receipt'" in ac_panel

    # UX③：建项支持一步激活、证据登记支持 AC 芯片点选
    assert "activateEngagement(" in list_view
    assert 'data-testid="evidence-ac-chips"' in ev_view

    # WHO 三道核查表 + 唯一投影带锚点直达
    for label in ("立项核对清单", "发布双签清单", "交接接管清单"):
        assert label in next_bar, label
    assert "anchorId" in next_bar

    # 航空 MEL 不可豁免红线 vs 合规复盘跟进分栏
    assert "classifyMelBlockers" in rel_panel
    assert "不可豁免红线" in rel_panel
    assert "合规复盘 / 签认跟进项" in rel_panel


def test_phase1_chinese_copy_and_dual_state_context_guards() -> None:
    app = _strip_comments((FDE_UI_SRC / "App.tsx").read_text(encoding="utf-8"))
    list_view = _strip_comments((FDE_UI_SRC / "views" / "ListView.tsx").read_text(encoding="utf-8"))
    ac_panel = (
        _strip_comments((FDE_UI_SRC / "components" / "AcWorkerPanel.tsx").read_text(encoding="utf-8"))
        + "\n"
        + _strip_comments((FDE_UI_SRC / "components" / "AcBatchLauncher.tsx").read_text(encoding="utf-8"))
        + "\n"
        + _strip_comments((FDE_UI_SRC / "components" / "AcRunReviewBox.tsx").read_text(encoding="utf-8"))
    )
    ctx_panel = _strip_comments((FDE_UI_SRC / "components" / "ContextLedgerPanel.tsx").read_text(encoding="utf-8"))
    ev_view = _strip_comments((FDE_UI_SRC / "views" / "EvidenceView.tsx").read_text(encoding="utf-8"))
    portal_pages = _strip_comments((FDE_PORTAL_SRC / "portalPages.tsx").read_text(encoding="utf-8")) + "\n" + _strip_comments(
        (FDE_PORTAL_SRC / "portalRequestsPanels.tsx").read_text(encoding="utf-8")
    )
    portal_app = _strip_comments((FDE_PORTAL_SRC / "App.tsx").read_text(encoding="utf-8"))

    # 附录 A 关键中文化检查（旧英文机器腔清零）
    for banned in ("LINK FAULT", "AUTH REQUIRED", "SYSTEM NOMINAL", "DELIVERY BOARD", "DATA LINK FAULT"):
        assert banned not in app, banned
    for banned in ("PORTFOLIO TELEMETRY", "CLIENT / PROJECT", "AC READINESS", "NEW ENGAGEMENT"):
        assert banned not in list_view, banned
    assert "按验收标准派发 AI 员工" in ac_panel
    assert "高级执行选项" in ac_panel
    assert "转为证据" in ac_panel
    assert "四眼双家族" in ac_panel
    assert "标记失效（原记录保留，可追溯）" in ev_view
    assert "结构完整态" in ctx_panel and "证据确定态" in ctx_panel

    # Portal 中文化且保持 App.tsx < 600 行
    assert "UPLOADING · SCANNING" not in portal_pages
    assert "上传并安全扫描中…" in portal_pages
    assert "待我批准的验收标准" in portal_pages
    assert "当前版本已更新，点击刷新最新快照" in portal_app
    assert len((FDE_PORTAL_SRC / "App.tsx").read_text(encoding="utf-8").splitlines()) < 600
