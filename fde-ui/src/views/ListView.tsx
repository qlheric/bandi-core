import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import type React from 'react'
import {
  activateEngagement,
  createEngagement,
  getPortfolioSummaryCore as getPortfolioSummary,
  runPortfolioPatrolCore as runPortfolioPatrol,
} from '../api/core'
import {
  DataBadge,
  EmptyState,
  errorText,
  internalLabel,
  Metric,
  Panel,
  pendingGateLabels,
  Progress,
} from '../components/shared'
const SlideOverSheet = lazy(() =>
  import('../components/SlideOverSheet').then((mod) => ({ default: mod.SlideOverSheet })),
)
const PortfolioStageChart = lazy(() =>
  import('../components/TelemetryCharts').then((mod) => ({ default: mod.PortfolioStageChart })),
)
const QuickDeliveryWizard = lazy(() =>
  import('../components/QuickDeliveryWizard').then((mod) => ({ default: mod.QuickDeliveryWizard })),
)
import { NumberTicker } from '../motion/NumberTicker'
import { SlidingIndicator } from '../motion/SlidingIndicator'
import type { DataLevel, EngagementSummary, PortfolioPatrolResult, PortfolioSummary } from '../types'

function needsAttention(item: EngagementSummary): boolean {
  if (item.stage === 'draft') return true
  if (pendingGateLabels(item.gates).length > 0) return true
  if (item.ac_total === 0 || item.ac_covered < item.ac_total) return true
  if (item.ard_revision_ahead_of_published) return true
  if (item.readiness && (!item.readiness.ready || item.readiness.emergency_overdue)) return true
  if (item.delivery_gates) {
    if (
      !item.delivery_gates.release_ready ||
      item.delivery_gates.release_blockers.length > 0 ||
      !item.delivery_gates.operate_ready ||
      item.delivery_gates.operate_blockers.length > 0
    ) {
      return true
    }
  }
  return false
}

function suggestEngagementId(existing: EngagementSummary[]): string {
  const year = new Date().getFullYear()
  const used = new Set(existing.map((e) => e.engagement_id))
  for (let i = existing.length + 1; i <= existing.length + 50; i += 1) {
    const candidate = `eng-${year}-${String(i).padStart(2, '0')}`
    if (!used.has(candidate)) return candidate
  }
  return `eng-${year}-new`
}

export function ListView({
  items,
  selected,
  authReady = true,
  onOpen,
  onCreated,
  onNotify,
}: {
  items: EngagementSummary[]
  selected: string
  authReady?: boolean
  onOpen: (id: string) => void
  onCreated?: (id: string, anchorId?: string) => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [filter, setFilter] = useState<'all' | 'attention' | 'active'>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [stageFilter, setStageFilter] = useState('')
  const [levelFilter, setLevelFilter] = useState('')
  const [sheetOpen, setSheetOpen] = useState(false)
  const [wizardOpen, setWizardOpen] = useState(false)
  const [tenantId, setTenantId] = useState('default')
  const [engId, setEngId] = useState('')
  const [customer, setCustomer] = useState('')
  const [title, setTitle] = useState('')
  const [dataLevel, setDataLevel] = useState<DataLevel>('L3')
  // UX③：可选一步补齐准入材料并直接激活，免除建项后再跳去激活的二次往返
  const [activateNow, setActivateNow] = useState(false)
  const [ndaRef, setNdaRef] = useState('')
  const [sowRef, setSowRef] = useState('')
  const [clientDri, setClientDri] = useState('')
  const [compliancePath, setCompliancePath] = useState('脱敏离线包+私有化部署')
  const [createBusy, setCreateBusy] = useState(false)
  const [createErr, setCreateErr] = useState('')
  const [errSeq, setErrSeq] = useState(0)
  const tabsRef = useRef<HTMLDivElement>(null)
  const createFormRef = useRef<HTMLFormElement>(null)

  // 多项目经营驾驶舱与批量回归巡检
  const [portfolio, setPortfolio] = useState<PortfolioSummary | null>(null)
  const [patrolBusy, setPatrolBusy] = useState(false)
  const [patrolMsg, setPatrolMsg] = useState('')
  const [patrolErr, setPatrolErr] = useState('')

  const refreshPortfolio = () => {
    getPortfolioSummary()
      .then((res) => setPortfolio(res.portfolio))
      .catch(() => {
        /* 仅辅助驾驶舱，不阻断主项目列表 */
      })
  }

  useEffect(() => {
    if (!authReady) return
    refreshPortfolio()
  }, [items.length, authReady])

  const openCreateSheet = () => {
    setCreateErr('')
    if (!engId.trim()) {
      setEngId(suggestEngagementId(items))
    }
    setSheetOpen(true)
  }

  const onRunPortfolioPatrol = () => {
    if (patrolBusy) return
    setPatrolBusy(true)
    setPatrolErr('')
    setPatrolMsg('')
    runPortfolioPatrol()
      .then((res) => {
        const r: PortfolioPatrolResult = res.portfolio_patrol
        const text = `组合巡检完成：执行 ${r.executed_count} 个（健康 ${r.healthy_count} / 告警 ${r.alert_count} / 跳过 ${r.skipped_count}）`
        setPatrolMsg(text)
        onNotify?.('ok', text)
        refreshPortfolio()
      })
      .catch((cause: unknown) => setPatrolErr(errorText(cause)))
      .finally(() => setPatrolBusy(false))
  }

  const onCreate = async (event: React.FormEvent) => {
    event.preventDefault()
    if (createBusy) return
    setCreateBusy(true)
    setCreateErr('')
    let createdId = ''
    try {
      const res = await createEngagement({
        tenant_id: tenantId.trim() || 'default',
        engagement_id: engId.trim(),
        customer: customer.trim(),
        title: title.trim(),
        data_level: dataLevel,
      })
      createdId = res.engagement.engagement_id
    } catch (cause: unknown) {
      setCreateErr(`创建失败：${errorText(cause)}`)
      setErrSeq((n) => n + 1)
      createFormRef.current?.querySelector<HTMLElement>('input, select, textarea')?.focus()
      setCreateBusy(false)
      return
    }

    // 项目草稿已落库：若勾选一步激活，单独捕获激活失败，绝不误报“创建失败”或导致重试撞号
    let activated = false
    let activationErr = ''
    if (activateNow && ndaRef.trim() && sowRef.trim() && clientDri.trim() && compliancePath.trim()) {
      try {
        await activateEngagement(createdId, {
          nda_ref: ndaRef.trim(),
          sow_ref: sowRef.trim(),
          client_dri: clientDri.trim(),
          compliance_path: compliancePath.trim(),
        })
        activated = true
      } catch (cause: unknown) {
        activationErr = errorText(cause)
      }
    }

    setEngId('')
    setCustomer('')
    setTitle('')
    setNdaRef('')
    setSowRef('')
    setClientDri('')
    setActivateNow(false)
    setSheetOpen(false)
    setCreateBusy(false)

    if (activationErr) {
      onNotify?.(
        'error',
        `项目 ${createdId} 草稿已创建，但一步激活未通过（${activationErr}）；已自动定位到立项准入区，请修正材料后继续激活。`,
      )
      onCreated?.(createdId, 'module-intake')
      return
    }
    onNotify?.(
      'ok',
      activated ? `项目 ${createdId} 已创建并一步完成准入激活` : `已创建项目草稿 ${createdId}`,
    )
    onCreated?.(createdId)
  }

  const visible = items.filter((item) => {
    if (filter === 'attention' && !needsAttention(item)) return false
    if (filter === 'active' && item.lifecycle.internal_phase?.key === 'phase4') return false
    if (stageFilter && item.stage !== stageFilter) return false
    if (levelFilter && item.data_level !== levelFilter) return false
    const needle = searchQuery.trim().toLowerCase()
    if (needle) {
      const hay = `${item.engagement_id} ${item.customer} ${item.title} ${item.tenant_id}`.toLowerCase()
      if (!hay.includes(needle)) return false
    }
    return true
  })
  const riskSum = portfolio
    ? portfolio.risk_counters.eval_regression_count +
      portfolio.risk_counters.patrol_alert_count +
      portfolio.risk_counters.emergency_overdue_count +
      portfolio.risk_counters.quota_renegotiation_count
    : 0

  return (
    <div className="board" data-testid="view-project-list">
      <div className="board__toolbar">
        <div ref={tabsRef} className="tabs">
          <SlidingIndicator containerRef={tabsRef} activeKey={filter} orientation="horizontal" />
          {(
            [
              ['all', '全部'],
              ['attention', '需处理'],
              ['active', '进行中'],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              className={filter === key ? 'is-active' : ''}
              onClick={() => setFilter(key)}
              type="button"
              data-testid={`list-filter-${key}`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="board__toolbar-right">
          <span className="board__count" data-testid="list-count">
            共 {visible.length} 个交付项目
          </span>
          <button
            className="admin-btn"
            type="button"
            onClick={() => setWizardOpen(true)}
            data-testid="open-quick-wizard-btn"
          >
            3 步向导
          </button>
          <button
            className="admin-btn admin-btn--primary"
            type="button"
            onClick={openCreateSheet}
            data-testid="open-create-engagement-btn"
          >
            + 新建项目
          </button>
        </div>
      </div>

      <div className="filter-bar" data-testid="list-search-filter-bar">
        <input
          type="search"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          placeholder="搜索项目编号、客户名或交付标题…"
          aria-label="搜索项目"
          data-testid="list-search-input"
        />
        <select
          value={stageFilter}
          onChange={(e) => setStageFilter(e.target.value)}
          aria-label="按阶段筛选"
          data-testid="list-stage-filter"
        >
          <option value="">全部阶段</option>
          <option value="draft">草稿（draft）</option>
          <option value="discovery">发现（discovery）</option>
          <option value="poc">验证（poc）</option>
          <option value="implementation">实施（implementation）</option>
          <option value="handover">交接（handover）</option>
          <option value="operate">运营（operate）</option>
        </select>
        <select
          value={levelFilter}
          onChange={(e) => setLevelFilter(e.target.value)}
          aria-label="按密级筛选"
          data-testid="list-level-filter"
        >
          <option value="">全部密级</option>
          <option value="L3">L3 强监管</option>
          <option value="L2">L2 机密</option>
          <option value="L1">L1 公开</option>
        </select>
        {(searchQuery || stageFilter || levelFilter) && (
          <button
            type="button"
            className="ghost-btn"
            onClick={() => {
              setSearchQuery('')
              setStageFilter('')
              setLevelFilter('')
            }}
          >
            清空筛选
          </button>
        )}
      </div>

      {sheetOpen && (
        <Suspense fallback={null}>
          <SlideOverSheet
            open={sheetOpen}
            busy={createBusy}
            title="新建客户交付项目"
            kicker="默认强隔离 L3 · 可一步完成准入激活"
            subtitle="已自动填充默认租户与建议编号；如需立项即开工，可展开下方准入材料区一步激活。"
            testId="sheet-create-engagement"
            width="md"
            onClose={() => setSheetOpen(false)}
          >
        <form ref={createFormRef} className="admin-form" onSubmit={(e) => void onCreate(e)} data-testid="create-engagement-form">
          <label className="admin-field">
            <span>租户编号</span>
            <input
              type="text"
              value={tenantId}
              onChange={(e) => setTenantId(e.target.value)}
              autoComplete="off"
              required
            />
          </label>
          <label className="admin-field">
            <span>项目编号 *</span>
            <input
              type="text"
              value={engId}
              onChange={(e) => setEngId(e.target.value)}
              placeholder="如 eng-acme-01"
              autoComplete="off"
              required
            />
          </label>
          <label className="admin-field">
            <span>客户名称 *</span>
            <input
              type="text"
              value={customer}
              onChange={(e) => setCustomer(e.target.value)}
              placeholder="输入客户简称或脱敏代号"
              autoComplete="off"
              required
            />
          </label>
          <label className="admin-field">
            <span>交付项目标题 *</span>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="如 慢查询只读索引诊断交付"
              autoComplete="off"
              required
            />
          </label>
          <label className="admin-field">
            <span>数据密级</span>
            <select value={dataLevel} onChange={(e) => setDataLevel(e.target.value as DataLevel)}>
              <option value="L3">L3（强监管 · 默认禁止云端模型）</option>
              <option value="L2">L2（客户机密 · 仅本地执行）</option>
              <option value="L1">L1（公开 / 合成数据）</option>
            </select>
          </label>

          <label className="inline-check">
            <input
              type="checkbox"
              checked={activateNow}
              onChange={(e) => setActivateNow(e.target.checked)}
              data-testid="create-activate-now-toggle"
            />
            <span>同时补齐四项准入材料并直接激活（免二次往返）</span>
          </label>

          {activateNow && (
            <div className="box-framed stack-sm">
              <label className="admin-field">
                <span>NDA 协议编号 *</span>
                <input value={ndaRef} onChange={(e) => setNdaRef(e.target.value)} placeholder="如 NDA-2026-001" required />
              </label>
              <label className="admin-field">
                <span>SOW 工作说明书编号 *</span>
                <input value={sowRef} onChange={(e) => setSowRef(e.target.value)} placeholder="如 SOW-2026-001" required />
              </label>
              <label className="admin-field">
                <span>客户负责人（DRI）*</span>
                <input value={clientDri} onChange={(e) => setClientDri(e.target.value)} placeholder="如 zhang@acme.com" required />
              </label>
              <label className="admin-field">
                <span>安全合规路径 *</span>
                <input value={compliancePath} onChange={(e) => setCompliancePath(e.target.value)} required />
              </label>
            </div>
          )}

          {createErr && <p key={errSeq} className="admin-error is-shake" role="alert">{createErr}</p>}
          <div className="admin-row__actions">
            <button
              className="admin-btn admin-btn--primary"
              type="submit"
              disabled={createBusy}
              data-testid="create-engagement-submit"
            >
              {createBusy ? '提交中…' : activateNow ? '创建并直接激活' : '创建项目草稿'}
            </button>
            <button className="admin-btn" type="button" onClick={() => setSheetOpen(false)}>
              取消
            </button>
          </div>
        </form>
          </SlideOverSheet>
        </Suspense>
      )}

      <div className="board__grid">
        <div className="rows" data-testid="project-rows">
          <div className="rows__head">
            <span>客户 / 项目</span>
            <span>阶段</span>
            <span>验收就绪</span>
            <span>下一步</span>
            <span>密级</span>
          </div>
          {visible.map((item) => {
            const blockedGates = pendingGateLabels(item.gates)
            return (
              <button
                className={`row ${selected === item.engagement_id ? 'is-selected' : ''}`}
                key={item.engagement_id}
                onClick={() => onOpen(item.engagement_id)}
                type="button"
                data-testid={`project-row-${item.engagement_id}`}
              >
                <span className="row__identity">
                  <b>{item.title}</b>
                  <small>{item.customer}</small>
                </span>
                <span className="row__stage">
                  <i className={`dot dot--${item.lifecycle.internal_phase?.key ?? 'unknown'}`} />
                  {internalLabel(item.lifecycle)}
                </span>
                <span className="row__progress">
                  <Progress covered={item.ac_covered} total={item.ac_total} />
                </span>
                <span className="row__next">
                  {item.next_action}
                  {blockedGates.length > 0 && (
                    <small className="row__gates">门禁未过：{blockedGates.join(' / ')}</small>
                  )}
                </span>
                <DataBadge level={item.data_level} />
              </button>
            )
          })}
          {!visible.length && (
            <EmptyState title="没有匹配项目" body="切换筛选条件，或点击右上角「+ 新建项目」创建交付草稿。" />
          )}
        </div>

        <aside className="board__aside">
          <Panel
            testId="panel-portfolio-telemetry"
            title="组合态势"
            kicker={portfolio?.scoped ? '按权限范围聚合' : '跨项目健康概览'}
            action={
              <button
                className="ghost-btn"
                type="button"
                disabled={patrolBusy}
                onClick={onRunPortfolioPatrol}
                data-testid="portfolio-patrol-btn"
              >
                {patrolBusy ? '巡检中…' : '批量回归巡检'}
              </button>
            }
          >
            <div className="metric-grid">
              <Metric
                label="交付项目"
                value={<NumberTicker value={portfolio ? portfolio.total_engagements : items.length} pad={2} />}
                hint={portfolio ? `强监管实测 ${portfolio.l3_real_acceptance_count}` : '总项目数'}
              />
              <Metric
                label="验收就绪"
                value={
                  <NumberTicker
                    value={
                      portfolio
                        ? Math.round(portfolio.ac_coverage_ratio * 100)
                        : items.length
                          ? Math.round(
                              (items.reduce((n, i) => n + i.ac_covered, 0) /
                                Math.max(1, items.reduce((n, i) => n + i.ac_total, 0))) *
                                100,
                            )
                          : 0
                    }
                    suffix="%"
                  />
                }
                hint={portfolio ? `放行就绪 ${portfolio.gates_health.release_ready_count} / 运营就绪 ${portfolio.gates_health.operate_ready_count}` : '全部项目'}
                tone="green"
              />
              <Metric
                label="风险告警"
                value={<NumberTicker value={riskSum} pad={2} />}
                hint={portfolio ? `回归 ${portfolio.risk_counters.eval_regression_count} · 巡检 ${portfolio.risk_counters.patrol_alert_count}` : '待处理告警'}
                tone={riskSum > 0 ? 'red' : 'amber'}
              />
              <Metric
                label="密级策略"
                value="默认闭环"
                hint={portfolio ? `L3:${portfolio.by_data_level.L3 ?? 0} L2:${portfolio.by_data_level.L2 ?? 0} L1:${portfolio.by_data_level.L1 ?? 0}` : 'L2/L3 本地隔离'}
                tone="red"
              />
            </div>
            {patrolErr && <p className="admin-error">组合巡检失败：{patrolErr}</p>}
            {patrolMsg && <p className="admin-ok">{patrolMsg}</p>}
          </Panel>

          <Panel title="交付铁律" kicker="证据驱动 · 签字生效">
            <p className="note">
              先看“卡在哪、下一步谁拍板”。没有可核证据的完成不算完成；没有客户双签的上线不算放行。
            </p>
            <div className="mini-legend">
              <span><i className="dot dot--design" />阶段推进</span>
              <span><i className="dot dot--prove" />证据验证</span>
              <span><i className="dot dot--go_live" />客户双签</span>
            </div>
          </Panel>
          <Suspense fallback={<div className="panel" style={{ minHeight: 168 }} aria-hidden="true" />}>
            <PortfolioStageChart items={items} />
          </Suspense>
          {portfolio && portfolio.attention_queue.length > 0 && (
            <Panel title="待优先处置队列" kicker="跨项目风险预警" testId="panel-portfolio-attention">
              <div className="admin-table">
                {portfolio.attention_queue.slice(0, 6).map((item, idx) => (
                  <div className="admin-row" key={`${item.engagement_id}-${item.code}-${idx}`}>
                    <div className="admin-row__main">
                      <b>[{item.severity}] {item.customer} · {item.code}</b>
                      <small>{item.reason} → {item.recommended_action}</small>
                    </div>
                    <button className="admin-btn" type="button" onClick={() => onOpen(item.engagement_id)}>
                      处理
                    </button>
                  </div>
                ))}
              </div>
            </Panel>
          )}
        </aside>
      </div>
      {wizardOpen && (
        <Suspense fallback={null}>
          <QuickDeliveryWizard
            open={wizardOpen}
            items={items}
            defaultEngagementId={selected}
            onClose={() => setWizardOpen(false)}
            onOpenEngagement={(id) => onOpen(id)}
            onChanged={refreshPortfolio}
            onNotify={onNotify}
          />
        </Suspense>
      )}
    </div>
  )
}
