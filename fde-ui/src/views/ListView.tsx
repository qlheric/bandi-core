import { useEffect, useState } from 'react'
import type React from 'react'
import { createEngagement, getPortfolioSummary, runPortfolioPatrol } from '../api'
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

export function ListView({
  items,
  selected,
  authReady = true,
  onOpen,
  onCreated,
}: {
  items: EngagementSummary[]
  selected: string
  authReady?: boolean
  onOpen: (id: string) => void
  onCreated?: (id: string) => void
}) {
  const [filter, setFilter] = useState<'all' | 'attention' | 'active'>('all')
  const [tenantId, setTenantId] = useState('default')
  const [engId, setEngId] = useState('')
  const [customer, setCustomer] = useState('')
  const [title, setTitle] = useState('')
  const [dataLevel, setDataLevel] = useState<DataLevel>('L3')
  const [createBusy, setCreateBusy] = useState(false)
  const [createErr, setCreateErr] = useState('')

  // v0.9 多项目经营驾驶舱与批量回归巡检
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

  const onRunPortfolioPatrol = () => {
    if (patrolBusy) return
    setPatrolBusy(true)
    setPatrolErr('')
    setPatrolMsg('')
    runPortfolioPatrol()
      .then((res) => {
        const r: PortfolioPatrolResult = res.portfolio_patrol
        setPatrolMsg(
          `组合巡检完成：执行 ${r.executed_count} 个（健康 ${r.healthy_count} / 告警 ${r.alert_count} / 跳过 ${r.skipped_count}）`,
        )
        refreshPortfolio()
      })
      .catch((cause: unknown) => setPatrolErr(errorText(cause)))
      .finally(() => setPatrolBusy(false))
  }

  const onCreate = (event: React.FormEvent) => {
    event.preventDefault()
    if (createBusy) return
    setCreateBusy(true)
    setCreateErr('')
    createEngagement({
      tenant_id: tenantId.trim(),
      engagement_id: engId.trim(),
      customer: customer.trim(),
      title: title.trim(),
      data_level: dataLevel,
    })
      .then((res) => {
        setEngId('')
        setCustomer('')
        setTitle('')
        onCreated?.(res.engagement.engagement_id)
      })
      .catch((cause: unknown) => setCreateErr(errorText(cause)))
      .finally(() => setCreateBusy(false))
  }
  const visible = items.filter((item) => {
    if (filter === 'attention') return needsAttention(item)
    if (filter === 'active') return item.lifecycle.internal_phase?.key !== 'phase4'
    return true
  })
  const riskSum = portfolio
    ? portfolio.risk_counters.eval_regression_count +
      portfolio.risk_counters.patrol_alert_count +
      portfolio.risk_counters.emergency_overdue_count +
      portfolio.risk_counters.quota_renegotiation_count
    : 0
  return (
    <div className="board">
      <div className="board__toolbar">
        <div className="tabs">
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
            >
              {label}
            </button>
          ))}
        </div>
        <span className="board__count">{visible.length} ENGAGEMENTS</span>
      </div>

      <div className="board__grid">
        <div className="rows">
          <div className="rows__head">
            <span>CLIENT / PROJECT</span>
            <span>STAGE</span>
            <span>AC READINESS</span>
            <span>NEXT ACTION</span>
            <span>LEVEL</span>
          </div>
          {visible.map((item) => {
            const blockedGates = pendingGateLabels(item.gates)
            return (
              <button
                className={`row ${selected === item.engagement_id ? 'is-selected' : ''}`}
                key={item.engagement_id}
                onClick={() => onOpen(item.engagement_id)}
                type="button"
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
            <EmptyState title="没有匹配项目" body="切换筛选，或先创建一个 Engagement 草稿。" />
          )}
        </div>

        <aside className="board__aside">
          <Panel
            title="PORTFOLIO TELEMETRY"
            kicker={portfolio?.scoped ? 'D-011 / D-012 · SCOPED FLEET' : 'D-011 / D-035 · FLEET OVERVIEW'}
            action={
              <button
                className="ghost-btn"
                type="button"
                disabled={patrolBusy}
                onClick={onRunPortfolioPatrol}
              >
                {patrolBusy ? '巡检中…' : '批量回归巡检'}
              </button>
            }
          >
            <div className="metric-grid">
              <Metric
                label="ENGAGEMENTS"
                value={String(portfolio ? portfolio.total_engagements : items.length).padStart(2, '0')}
                hint={portfolio ? `L3实测 ${portfolio.l3_real_acceptance_count}` : 'engagements'}
              />
              <Metric
                label="AC COVERAGE"
                value={`${portfolio ? Math.round(portfolio.ac_coverage_ratio * 100) : items.length ? Math.round((items.reduce((n, i) => n + i.ac_covered, 0) / Math.max(1, items.reduce((n, i) => n + i.ac_total, 0))) * 100) : 0}%`}
                hint={portfolio ? `release ${portfolio.gates_health.release_ready_count} / op ${portfolio.gates_health.operate_ready_count}` : 'all projects'}
                tone="green"
              />
              <Metric
                label="RISK ALERTS"
                value={String(riskSum).padStart(2, '0')}
                hint={portfolio ? `回归 ${portfolio.risk_counters.eval_regression_count} · 巡检 ${portfolio.risk_counters.patrol_alert_count}` : 'sign-off queue'}
                tone={riskSum > 0 ? 'red' : 'amber'}
              />
              <Metric
                label="DATA POLICY"
                value="FAIL-CLOSED"
                hint={portfolio ? `L3:${portfolio.by_data_level.L3 ?? 0} L2:${portfolio.by_data_level.L2 ?? 0} L1:${portfolio.by_data_level.L1 ?? 0}` : 'L2/L3 blocked'}
                tone="red"
              />
            </div>
            {patrolErr && <p className="admin-error">组合巡检失败：{patrolErr}</p>}
            {patrolMsg && <p className="admin-ok">{patrolMsg}</p>}
            {portfolio && portfolio.attention_queue.length > 0 && (
              <div className="admin-table mt-sm">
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
            )}
          </Panel>
          <Panel title="NEW ENGAGEMENT" kicker="DRAFT · FAIL-CLOSED L3">
            <form className="admin-form" onSubmit={onCreate}>
              <label>
                <span>TENANT_ID</span>
                <input type="text" value={tenantId} onChange={(e) => setTenantId(e.target.value)} autoComplete="off" />
              </label>
              <label>
                <span>ENGAGEMENT_ID</span>
                <input type="text" value={engId} onChange={(e) => setEngId(e.target.value)} placeholder="eng-acme-01" autoComplete="off" />
              </label>
              <label>
                <span>CUSTOMER</span>
                <input type="text" value={customer} onChange={(e) => setCustomer(e.target.value)} placeholder="客户名称" autoComplete="off" />
              </label>
              <label>
                <span>TITLE</span>
                <input type="text" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="交付项目标题" autoComplete="off" />
              </label>
              <label>
                <span>DATA_LEVEL</span>
                <select value={dataLevel} onChange={(e) => setDataLevel(e.target.value as DataLevel)}>
                  <option value="L3">L3（强监管/默认拒绝云端）</option>
                  <option value="L2">L2（客户机密）</option>
                  <option value="L1">L1（公开/合成）</option>
                </select>
              </label>
              <button className="admin-btn admin-btn--primary" type="submit" disabled={createBusy}>
                {createBusy ? '创建中…' : '创建 Draft 项目'}
              </button>
            </form>
            {createErr && <p className="admin-error">创建失败：{createErr}</p>}
          </Panel>
          <Panel title="OPERATING NOTE" kicker="DOCTRINE">
            <p className="note">
              项目先看“卡在哪、下一步谁做什么”。没有证据的完成，不算完成；没有签字的
              GoLive，不算上线。
            </p>
            <div className="mini-legend">
              <span><i className="dot dot--design" />阶段推进</span>
              <span><i className="dot dot--prove" />证据验证</span>
              <span><i className="dot dot--go_live" />人签字</span>
            </div>
          </Panel>
        </aside>
      </div>
    </div>
  )
}
