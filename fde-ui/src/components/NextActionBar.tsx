import { useEffect, useState } from 'react'
import { m } from 'motion/react'
import { getHarnessNextCore } from '../api/core'
import { NumberTicker } from '../motion/NumberTicker'
import { MOTION_TRANSITIONS } from '../motion/tokens'
import type { EngagementDetail } from '../types'

export type TargetView = 'overview' | 'ard' | 'evidence' | 'admin'

export interface TimeoutCheckItem {
  label: string
  done: boolean
}

export interface GuidedStep {
  tone: 'ready' | 'warn' | 'blocked'
  kicker: string
  headline: string
  detail: string
  actionLabel: string
  targetView: TargetView
  anchorId: string
  timeoutName: string
  checks: TimeoutCheckItem[]
}

/**
 * 唯一下一步投影函数：
 * 将阶段聚焦、待复核 AI 执行、口径回查提醒、发布/运营阻塞与 WHO 三道核查表
 * （立项核对 / 发布双签 / 交接接管）合并为单一权威投影，消除“指引条与主画布分裂”。
 */
export function resolveNextStep(detail: EngagementDetail, coverage: number): GuidedStep {
  const stage = detail.engagement.stage
  const blockers = detail.delivery_gates?.release_blockers ?? []
  const opBlockers = detail.delivery_gates?.operate_blockers ?? []
  const pendingAiReviews = detail.ac_runs_summary?.pending_review_count ?? 0
  const openImpactAlerts = detail.context_ledger?.open_impact_alerts_count ?? 0
  const intake = detail.intake
  const acRejected = detail.readiness.ac_rejected ?? 0
  const clientVisibleValidCount = detail.evidence.filter(
    (e) => e.visibility === 'client' && !e.invalidated_by && !e.stale_after_ard_revision,
  ).length
  const rejectedFeedback = Object.values(detail.client_ac_feedback ?? {}).filter((f) => f.state === 'rejected')

  const intakeChecks: TimeoutCheckItem[] = [
    { label: 'NDA 引用', done: Boolean(intake?.nda_ref) },
    { label: 'SOW 引用', done: Boolean(intake?.sow_ref) },
    { label: '客户负责人', done: Boolean(intake?.client_dri) },
    { label: '合规路径', done: Boolean(intake?.compliance_path) },
  ]

  const releaseChecks: TimeoutCheckItem[] = [
    { label: '需求契约已锁版', done: detail.ard?.status === 'locked' },
    {
      label: acRejected > 0 ? `客户已驳回 ${acRejected} 条` : '验收证据全覆盖',
      done: detail.acceptance.length > 0 && !blockers.includes('ac_uncovered') && acRejected === 0,
    },
    {
      label: clientVisibleValidCount > 0 ? '上线交付包就绪' : '客户可见证据待开放',
      done:
        Boolean(detail.packet) &&
        !blockers.includes('packet_missing') &&
        acRejected === 0 &&
        clientVisibleValidCount > 0,
    },
    { label: '客户门户双签', done: Boolean(detail.readiness.client_approved) && acRejected === 0 },
  ]

  const handoverChecks: TimeoutCheckItem[] = [
    { label: '交付放行就绪', done: Boolean(detail.delivery_gates?.release_ready) },
    {
      label: '交接恢复演练',
      done: Boolean(detail.gates?.handover?.status === 'ready' && detail.gates?.handover?.ready === true),
    },
    { label: '交付物清单与回滚', done: Boolean(detail.solution_manifest?.rollback_ref) },
    { label: '运营监控底线', done: Boolean(detail.delivery_gates?.operate_ready) },
  ]

  if (stage === 'draft') {
    return {
      tone: 'blocked',
      kicker: '下一步 · 立项准入核对',
      headline: '补齐四项准入材料并激活项目',
      detail: '项目当前处于草稿隔离态（禁止派发生产任务），请补齐 NDA、SOW、客户负责人与合规路径。',
      actionLabel: '前往补齐准入',
      targetView: 'overview',
      anchorId: 'module-intake',
      timeoutName: '立项核对清单',
      checks: intakeChecks,
    }
  }

  if (acRejected > 0 || blockers.includes('client_ac_rejected')) {
    const rejIds = rejectedFeedback.map((f) => f.ac_id)
    const firstComment = rejectedFeedback.find((f) => f.comment)?.comment ?? ''
    const idsText = rejIds.length ? rejIds.join('、') : `${acRejected} 条验收标准`
    return {
      tone: 'blocked',
      kicker: '下一步 · 客户门户驳回整改（高优）',
      headline: `客户已驳回 ${acRejected || rejIds.length} 条验收标准（${idsText}）`,
      detail: firstComment
        ? `客户驳回意见：「${firstComment.slice(0, 120)}${firstComment.length > 120 ? '…' : ''}」—— 请作废旧证据并带驳回原因整改重修后重新发布快照。`
        : '请先在态势总览查看客户驳回意见原文，一键作废旧证据并带驳回上下文派发重修。',
      actionLabel: '查看驳回并重修',
      targetView: 'overview',
      anchorId: 'module-client-rejections',
      timeoutName: '发布双签清单',
      checks: releaseChecks,
    }
  }

  if (openImpactAlerts > 0) {
    return {
      tone: 'warn',
      kicker: '下一步 · 口径变更回查',
      headline: `处理 ${openImpactAlerts} 条业务口径订正影响回查`,
      detail: '已有业务事实发生订正并波及验收标准，请先在「02 资料与需求」完成核对确认。',
      actionLabel: '前往核对口径',
      targetView: 'ard',
      anchorId: 'module-context-ledger',
      timeoutName: '发布双签清单',
      checks: releaseChecks,
    }
  }

  if (blockers.includes('ard_missing') || blockers.includes('ard_not_locked')) {
    return {
      tone: 'warn',
      kicker: '下一步 · 需求契约锁版',
      headline: blockers.includes('ard_missing') ? '起草首版需求契约（ARD）' : '锁定当前需求契约验收基线',
      detail: '未锁定的需求契约无法作为验收覆盖统计与客户门户发布基线。',
      actionLabel: '前往资料与需求',
      targetView: 'ard',
      anchorId: 'module-ard-contract',
      timeoutName: '发布双签清单',
      checks: releaseChecks,
    }
  }

  if (pendingAiReviews > 0) {
    return {
      tone: 'warn',
      kicker: '下一步 · 独立复核（四眼原则）',
      headline: `复核 ${pendingAiReviews} 项待审 AI 员工执行结果`,
      detail: '已有 AI 员工完成验收任务待独立复核人审阅，复核通过后即可一键转为正式内部证据。',
      actionLabel: '前往 AI 工位复核',
      targetView: 'evidence',
      anchorId: 'module-ac-worker',
      timeoutName: '发布双签清单',
      checks: releaseChecks,
    }
  }

  if (blockers.includes('ac_uncovered') || blockers.includes('packet_missing')) {
    return {
      tone: 'warn',
      kicker: '下一步 · 证据链与上线包',
      headline: blockers.includes('ac_uncovered')
        ? `补齐剩余验收证据（当前验收覆盖 ${coverage}%）`
        : '组装上线交付包',
      detail: '派发 AI 员工或登记确定性评测证据并关联验收标准，确保放行证据链完整。',
      actionLabel: '前往 AI 工位与证据',
      targetView: 'evidence',
      anchorId: blockers.includes('ac_uncovered') ? 'module-evidence-chain' : 'module-golive-packet',
      timeoutName: '发布双签清单',
      checks: releaseChecks,
    }
  }

  if (
    blockers.includes('release_unpublished') ||
    blockers.includes('ard_revision_ahead_of_published') ||
    blockers.includes('client_signoff_pending') ||
    blockers.includes('emergency_post_review_overdue')
  ) {
    const isEmergency = blockers.includes('emergency_post_review_overdue')
    return {
      tone: isEmergency ? 'blocked' : 'warn',
      kicker: '下一步 · 客户门户发布与双签',
      headline: isEmergency
        ? '登记逾期紧急变更复盘以恢复发布通道'
        : blockers.includes('client_signoff_pending')
          ? '跟进客户门户业务/风控双签'
          : '在发布台显式发布客户可见快照',
      detail: isEmergency
        ? '紧急变更 24 小时复盘已逾期，请先补齐复盘结论与证据引用。'
        : '核对证据可见性白名单后显式发布不可变快照，并签发一次性邀请链接供客户双签。',
      actionLabel: '前往发布与签收',
      targetView: 'admin',
      anchorId: isEmergency ? 'section-change-requests' : 'section-release',
      timeoutName: '发布双签清单',
      checks: releaseChecks,
    }
  }

  if (blockers.length > 0) {
    return {
      tone: 'blocked',
      kicker: '下一步 · 放行门禁清零',
      headline: `清零剩余 ${blockers.length} 项交付放行阻塞`,
      detail: `当前阻塞项：${blockers.slice(0, 3).join('、')}`,
      actionLabel: '查看门禁阻塞',
      targetView: 'overview',
      anchorId: 'module-gates',
      timeoutName: '发布双签清单',
      checks: releaseChecks,
    }
  }

  if (opBlockers.length > 0) {
    return {
      tone: 'warn',
      kicker: '下一步 · 交接与运营接管',
      headline: '交付放行已就绪 · 补齐运营监控与交接演练',
      detail: `可先导出脱敏离线验收报告，同时补齐运营接管门禁（${opBlockers.slice(0, 2).join('、')}）。`,
      actionLabel: '查看交接准备',
      targetView: 'overview',
      anchorId: 'module-handover',
      timeoutName: '交接接管清单',
      checks: handoverChecks,
    }
  }

  return {
    tone: 'ready',
    kicker: '交付与运营门禁 · 全部就绪',
    headline: '三段交付放行与运营接管门禁均已就位',
    detail: '可随时导出脱敏离线验收报告或交接归档包，并持续运行自动回归巡检。',
    actionLabel: '查看交接与导出',
    targetView: 'overview',
    anchorId: 'module-handover',
    timeoutName: '交接接管清单',
    checks: handoverChecks,
  }
}

export function NextActionBar({
  detail,
  coverage,
  currentView,
  uiMode = 'guided',
  onNavigate,
}: {
  detail: EngagementDetail
  coverage: number
  currentView: TargetView
  uiMode?: 'guided' | 'expert'
  onNavigate: (view: TargetView, anchorId?: string) => void
}) {
  const localStep = resolveNextStep(detail, coverage)
  const [serverNext, setServerNext] = useState<{ headline?: string; why?: string; commandHint?: string } | null>(null)
  const engagementId = detail.engagement.engagement_id

  // 消费后端权威 derive_next_action（三端同源），保留本地同步标题作首屏零闪烁基线
  useEffect(() => {
    let cancelled = false
    setServerNext(null)
    getHarnessNextCore(engagementId)
      .then((res) => {
        if (!cancelled && res && typeof res.next === 'object' && res.next) {
          const h = typeof res.next.headline === 'string' ? res.next.headline : ''
          const w = typeof res.next.why === 'string' ? res.next.why : ''
          const c = typeof res.next.command_hint === 'string' ? res.next.command_hint : ''
          if (h || w || c) setServerNext({ headline: h, why: w, commandHint: c })
        }
      })
      .catch(() => {
        /* 静默保留本地派生投影，不阻断主界面 */
      })
    return () => {
      cancelled = true
    }
  }, [engagementId, detail.engagement.stage, detail.readiness.published, detail.readiness.ac_approved, detail.readiness.ac_rejected, coverage])

  const step: GuidedStep = localStep

  const blockersCount = detail.delivery_gates?.release_blockers?.length ?? 0
  const acRejected = detail.readiness.ac_rejected ?? 0
  const clientVisibleValidCount = detail.evidence.filter(
    (e) => e.visibility === 'client' && !e.invalidated_by && !e.stale_after_ard_revision,
  ).length
  const fidelityGapDims = detail.fidelity_summary?.missing_dimensions ?? []
  const fidelityWarn = Boolean(
    detail.fidelity_summary?.honesty_banner_required && (detail.fidelity_summary?.valid_evidence_count ?? 0) > 0,
  )
  // 杜绝“验收就绪”与“环境未验证”同屏矛盾：4 项独立事实清晰拆开
  const ringLabel =
    acRejected > 0
      ? '客户已驳回'
      : !detail.readiness.published || clientVisibleValidCount === 0
        ? '内部覆盖·待发'
        : fidelityWarn
          ? '覆盖齐·待验环境'
          : detail.readiness.client_approved
            ? '全量已签收'
            : '待客户签收'
  const truthFacts = [
    { key: 'cov', label: `覆盖率 ${coverage}%`, ok: coverage >= 100 && detail.acceptance.length > 0 },
    {
      key: 'client',
      label: acRejected > 0 ? `客户驳回 ${acRejected}` : `客户签收 ${detail.readiness.ac_approved}/${detail.readiness.ac_total}`,
      ok: detail.readiness.ac_total > 0 && detail.readiness.ac_approved >= detail.readiness.ac_total && acRejected === 0,
    },
    {
      key: 'env',
      label: fidelityWarn ? '生产环境待补验' : (detail.fidelity_summary?.valid_evidence_count ?? 0) > 0 ? '生产环境已实测' : '尚无有效证据',
      ok: !fidelityWarn && (detail.fidelity_summary?.valid_evidence_count ?? 0) > 0,
    },
    {
      key: 'golive',
      label: detail.readiness.client_approved ? '上线双签完成' : '上线双签待完成',
      ok: Boolean(detail.readiness.client_approved),
    },
  ]
  const FIDELITY_DIM_LABELS: Record<string, string> = {
    missing_full_scale: '未跑全量数据',
    missing_cold_browser: '未跑冷开首屏',
    missing_dep_lock: '未核依赖锁',
    self_declared_only: '仅人工自述',
  }

  return (
    <section
      className={`next-bar next-bar--${step.tone} ${uiMode === 'guided' ? 'next-bar--compact' : ''}`}
      aria-label="下一步推进指引"
      data-testid="next-action-bar"
    >
      <div className="next-bar__copy">
        <div className="next-bar__kicker">
          <span>{step.kicker}</span>
          {blockersCount > 0 && <span className="next-bar__count">阻塞 {blockersCount} 项</span>}
          {fidelityWarn && (
            <span
              className="pill pill--warn"
              data-testid="next-bar-fidelity-warning"
              title="诚实披露：当前有效证据存在未验证的生产环境维度，不得盲报全量已验"
            >
              ⚠ 环境未验证：{fidelityGapDims.map((d) => FIDELITY_DIM_LABELS[d] ?? d).join(' / ') || '存在显式未验证说明'}
            </span>
          )}
        </div>
        <strong className="next-bar__title" data-testid="next-action-headline">
          {step.headline}
        </strong>
        {uiMode === 'expert' && (
          <>
            <p className="next-bar__detail">{step.detail}</p>
            {serverNext && (serverNext.headline || serverNext.commandHint) && (
              <p className="admin-hint" style={{ margin: '0 0 6px' }} data-testid="next-bar-harness-sync">
                同源推进建议：{serverNext.headline || serverNext.why}
                {serverNext.commandHint ? ` · CLI：${serverNext.commandHint}` : ''}
              </p>
            )}
          </>
        )}
        <div className="ops-chips" style={{ marginBottom: uiMode === 'guided' ? 0 : 6 }} data-testid="next-bar-truth-lights">
          {truthFacts.map((f) => (
            <span key={f.key} className={`pill ${f.ok ? 'pill--ok' : 'pill--warn'}`}>
              {f.ok ? '✓ ' : '○ '}{f.label}
            </span>
          ))}
        </div>
        {uiMode === 'expert' && (
          <div className="who-strip" aria-label={step.timeoutName} data-testid="who-timeout-checklist">
            <span className="who-strip__label">{step.timeoutName}：</span>
            {step.checks.map((ck) => (
              <span key={ck.label} className={`who-chip ${ck.done ? 'is-done' : ''}`}>
                <m.span
                  key={ck.done ? 'done' : 'todo'}
                  className="who-chip__glyph"
                  initial={{ scale: 0.76, opacity: 0.5 }}
                  animate={{ scale: 1, opacity: 1 }}
                  transition={MOTION_TRANSITIONS.snappy}
                  aria-hidden="true"
                >
                  {ck.done ? '✓' : '○'}
                </m.span>
                {ck.label}
              </span>
            ))}
          </div>
        )}
      </div>
      <div className="next-bar__actions">
        <div
          className="next-bar__ring"
          aria-label={acRejected > 0 ? `客户已驳回 ${acRejected} 条验收标准` : `验收覆盖率 ${coverage}%`}
          data-testid="next-bar-readiness-ring"
        >
          <span>
            {acRejected > 0 ? `驳回 ${acRejected}` : <NumberTicker value={coverage} suffix="%" />}
          </span>
          <small>{ringLabel}</small>
        </div>
        <button
          type="button"
          className="metal-btn metal-btn--accent"
          onClick={() => onNavigate(step.targetView, step.anchorId)}
          data-testid="next-action-cta"
        >
          {currentView === step.targetView ? '定位到处理区 ↓' : `${step.actionLabel} →`}
        </button>
      </div>
    </section>
  )
}
