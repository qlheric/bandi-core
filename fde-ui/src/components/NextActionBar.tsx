import type { EngagementDetail } from '../types'

type TargetView = 'overview' | 'ard' | 'evidence' | 'admin'

interface GuidedStep {
  tone: 'ready' | 'warn' | 'blocked'
  kicker: string
  headline: string
  detail: string
  actionLabel: string
  targetView: TargetView
}

function resolveNextStep(detail: EngagementDetail, coverage: number): GuidedStep {
  const stage = detail.engagement.stage
  const blockers = detail.delivery_gates?.release_blockers ?? []
  const opBlockers = detail.delivery_gates?.operate_blockers ?? []

  if (stage === 'draft') {
    return {
      tone: 'blocked',
      kicker: 'NEXT ACTION · PHASE 0 INTAKE',
      headline: '完成 D-003 四项合规准入激活',
      detail: '项目当前处于草稿隔离态（禁止派单），请先补齐 NDA、SOW、客户 DRI 与合规路径。',
      actionLabel: '前往作战台激活',
      targetView: 'overview',
    }
  }
  if (blockers.includes('ard_missing') || blockers.includes('ard_not_locked')) {
    return {
      tone: 'warn',
      kicker: 'NEXT ACTION · REQUIREMENT CONTRACT',
      headline: blockers.includes('ard_missing') ? '创建首版需求契约（ARD）' : '锁定当前 ARD 验收基线',
      detail: '未锁定的 ARD 无法形成可追溯的 AC 覆盖与客户快照基线。',
      actionLabel: '前往需求契约',
      targetView: 'ard',
    }
  }
  if (blockers.includes('ac_uncovered') || blockers.includes('packet_missing')) {
    return {
      tone: 'warn',
      kicker: 'NEXT ACTION · EVIDENCE & PACKET',
      headline: blockers.includes('ac_uncovered')
        ? `补齐剩余验收证据（当前 AC 覆盖 ${coverage}%）`
        : '组装 GoLivePacket 交付清单',
      detail: '记录确定性评测或任务证据并关联对应 AC，确保放行证据链完整。',
      actionLabel: '前往证据链',
      targetView: 'evidence',
    }
  }
  if (
    blockers.includes('release_unpublished') ||
    blockers.includes('ard_revision_ahead_of_published') ||
    blockers.includes('client_signoff_pending') ||
    blockers.includes('emergency_post_review_overdue')
  ) {
    return {
      tone: 'warn',
      kicker: 'NEXT ACTION · PORTAL RELEASE & SIGNOFF',
      headline: blockers.includes('client_signoff_pending')
        ? '跟进客户 Portal 业务/风控双签'
        : '在管理台显式发布客户可见快照',
      detail: '先核对证据 visibility=client 白名单，再经由管理台显式发布不可变快照并签发一次性邀请链接。',
      actionLabel: '前往管理台',
      targetView: 'admin',
    }
  }
  if (blockers.length > 0) {
    return {
      tone: 'blocked',
      kicker: 'NEXT ACTION · RELEASE GATE',
      headline: `清零剩余 ${blockers.length} 项交付放行阻塞`,
      detail: `当前待处理阻塞：${blockers.slice(0, 3).join('、')}`,
      actionLabel: '查看作战台阻塞',
      targetView: 'overview',
    }
  }
  if (opBlockers.length > 0) {
    return {
      tone: 'warn',
      kicker: 'NEXT ACTION · OPERATE READINESS',
      headline: '交付放行已就绪 · 补齐 Operate 运营监控与演练',
      detail: `可先导出离线 HTML 验收报告，同时补齐运营门禁（${opBlockers.slice(0, 2).join('、')}）。`,
      actionLabel: '查看作战台与导出',
      targetView: 'overview',
    }
  }
  return {
    tone: 'ready',
    kicker: 'DELIVERY GATES · READY',
    headline: '三段交付与运营门禁均已就位',
    detail: '可随时导出脱敏离线 HTML 交付报告或归档 ZIP，并持续运行 Operate 自动回归巡检。',
    actionLabel: '查看交付作战台',
    targetView: 'overview',
  }
}

export function NextActionBar({
  detail,
  coverage,
  currentView,
  onNavigate,
}: {
  detail: EngagementDetail
  coverage: number
  currentView: TargetView
  onNavigate: (view: TargetView) => void
}) {
  const step = resolveNextStep(detail, coverage)
  const blockersCount = detail.delivery_gates?.release_blockers?.length ?? 0

  return (
    <section className={`next-bar next-bar--${step.tone}`} aria-label="下一步推进指引">
      <div className="next-bar__copy">
        <div className="next-bar__kicker">
          <span>{step.kicker}</span>
          {blockersCount > 0 && <span className="next-bar__count">阻塞 {blockersCount} 项</span>}
        </div>
        <strong className="next-bar__title">{step.headline}</strong>
        <p className="next-bar__detail">{step.detail}</p>
      </div>
      <div className="next-bar__actions">
        {currentView !== step.targetView ? (
          <button
            type="button"
            className="metal-btn metal-btn--accent"
            onClick={() => onNavigate(step.targetView)}
          >
            {step.actionLabel} →
          </button>
        ) : (
          <span className="next-bar__here">当前已处于目标视图</span>
        )}
      </div>
    </section>
  )
}
