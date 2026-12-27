import { OpsObservabilityPanel } from '../components/OpsObservabilityPanel'
import { TemplateCatalogPanel } from '../components/TemplateCatalogPanel'
import { TeamGovernancePanel } from '../components/TeamGovernancePanel'
import { GUIDED_TOOLTIPS, type UiMode } from '../copy/plainLanguage'
import type { EngagementSummary } from '../types'

/**
 * 全局治理视图（已由 App.tsx 整体 React.lazy() 按需加载，内部面板同帧挂载 + 稳定高度槽位以保持 postNavCls < 0.05）：
 * 汇集生产运维（HA 灾备、MCP 2026 四眼提案审批、Part 11 周期留痕复核 & A2A 只读名片、Rust Edge 诊断与验包、系统索引）、
 * 复用模板目录（只读）、团队操作员与权限及 AI 员工卡总览。
 */
export function GlobalGovernanceView({
  engagements,
  uiMode = 'guided',
  onChanged,
  onOpenProject,
}: {
  engagements: EngagementSummary[]
  uiMode?: UiMode
  onChanged?: () => void
  onOpenProject?: (engagementId: string) => void
}) {
  return (
    <div className="governance-stack" data-testid="view-global-governance">
      <div className="governance-banner">
        <div>
          <strong>全局治理中心（独立于单个项目）</strong>
          <p className="note">
            {uiMode === 'guided'
              ? `${GUIDED_TOOLTIPS.mcp_approval} ${GUIDED_TOOLTIPS.ha_dr}`
              : '管理跨项目共享的模板资产库、命名操作员权限、AI 员工卡、MCP 2026 四眼提案审批、Part 11 周期留痕复核、A2A 只读发现及 HA 灾备演练。若需对模板登记项目级复用记账，请在下方表单显式选择真实交付项目。'}
          </p>
        </div>
      </div>

      <OpsObservabilityPanel
        engagements={engagements}
        uiMode={uiMode}
        onOpenProject={onOpenProject}
      />

      <TemplateCatalogPanel />

      <TeamGovernancePanel
        engagementId=""
        engagements={engagements}
        globalOnly={true}
        onChanged={onChanged}
      />
    </div>
  )
}
