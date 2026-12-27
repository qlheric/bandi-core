import { lazy, Suspense } from 'react'
import { TemplateCatalogPanel } from '../components/TemplateCatalogPanel'
import { TeamGovernancePanel } from '../components/TeamGovernancePanel'
import type { EngagementSummary } from '../types'

const OpsObservabilityPanel = lazy(() =>
  import('../components/OpsObservabilityPanel').then((mod) => ({ default: mod.OpsObservabilityPanel })),
)

/**
 * 全局治理视图（完全解绑对“先选某个项目”的假依赖）：
 * 汇集复用模板目录（只读）、团队操作员与权限、AI 员工卡与五岗位能力包总览、MCP 2026 审计台、
 * Rust 边缘诊断/离线验包、系统索引维护及 HA 逻辑灾备演练。
 * 严禁隐式绑定上一次查看的项目或提交伪项目编号（模板复用记账须由用户显式选择真实项目）。
 */
export function GlobalGovernanceView({
  engagements,
  onChanged,
  onOpenProject,
}: {
  engagements: EngagementSummary[]
  onChanged?: () => void
  onOpenProject?: (engagementId: string) => void
}) {
  return (
    <div className="governance-stack" data-testid="view-global-governance">
      <div className="governance-banner">
        <div>
          <strong>全局治理中心（独立于单个项目）</strong>
          <p className="note">
            管理跨项目共享的模板资产库、命名操作员权限、AI 员工卡与五岗位能力包路由、MCP 2026 审计台及 HA 流式灾备演练。
            若需对模板登记项目级复用记账，请在下方表单显式选择真实交付项目。
          </p>
        </div>
      </div>

      <Suspense fallback={<div className="view-skeleton">正在加载运维与灾备工作台…</div>}>
        <OpsObservabilityPanel onOpenProject={onOpenProject} />
      </Suspense>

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
