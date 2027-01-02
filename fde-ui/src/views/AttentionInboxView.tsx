import { useEffect, useMemo, useState } from 'react'
import { askPortfolioCopilot, decideMcpProposal, getMcpInvocations, getPortfolioSummary } from '../api'
import type { PortfolioCopilotAnswer } from '../api'
import { DataBadge, EmptyState, errorText, internalLabel, pendingGateLabels } from '../components/shared'
import { WorkspaceModule } from '../components/WorkspaceModule'
import { NumberTicker } from '../motion/NumberTicker'
import type { EngagementSummary, McpProposalRecord, PortfolioSummary } from '../types'

export type InboxTargetView = 'overview' | 'ard' | 'evidence' | 'admin'

interface AttentionItem {
  key: string
  engagementId: string
  customer: string
  title: string
  dataLevel: EngagementSummary['data_level']
  severity: 'critical' | 'high' | 'normal'
  category: string
  headline: string
  reason: string
  actionLabel: string
  targetView: InboxTargetView
  anchorId: string
}

/**
 * NUREG-0700 主控室告警抑制：每个项目只推当前唯一最关键的阻塞动作，避免次生告警刷屏。
 */
export function buildAttentionQueue(
  items: EngagementSummary[],
  portfolio: PortfolioSummary | null,
): {
  needsYou: AttentionItem[]
  working: EngagementSummary[]
  settled: EngagementSummary[]
} {
  const needsYou: AttentionItem[] = []
  const working: EngagementSummary[] = []
  const settled: EngagementSummary[] = []
  const seenEng = new Set<string>()

  // 1. 最高优先级：后端 portfolio attention_queue 里的紧急/高危告警
  const sevRank = (s: string) => (s === 'critical' || s === 'P0' ? 0 : s === 'high' || s === 'P1' ? 1 : 2)
  const sortedAlerts = [...(portfolio?.attention_queue ?? [])].sort((a, b) => sevRank(a.severity) - sevRank(b.severity))
  for (const alert of sortedAlerts) {
    if (seenEng.has(alert.engagement_id)) continue
    const eng = items.find((i) => i.engagement_id === alert.engagement_id)
    if (!eng) continue
    seenEng.add(alert.engagement_id)
    const isAdmin =
      alert.code.includes('emergency') ||
      alert.code.includes('signoff') ||
      alert.code.includes('release') ||
      alert.code.includes('publish')
    needsYou.push({
      key: `alert-${alert.engagement_id}-${alert.code}`,
      engagementId: eng.engagement_id,
      customer: eng.customer,
      title: eng.title,
      dataLevel: eng.data_level,
      severity: sevRank(alert.severity) === 0 ? 'critical' : sevRank(alert.severity) === 1 ? 'high' : 'normal',
      category: alert.code.includes('emergency') ? '紧急复盘逾期' : '组合巡检告警',
      headline: alert.reason,
      reason: alert.recommended_action,
      actionLabel: isAdmin ? '前往发布与签收' : '前往态势总览',
      targetView: isAdmin ? 'admin' : 'overview',
      anchorId: isAdmin ? 'section-change-requests' : 'module-gates',
    })
  }

  // 2. 按项目结构化门禁推导唯一主动作（未在告警中去重的项目）
  for (const item of items) {
    if (seenEng.has(item.engagement_id)) continue
    const blockers = item.delivery_gates?.release_blockers ?? []
    const blockedGates = pendingGateLabels(item.gates)

    if (item.readiness?.emergency_overdue || blockers.includes('emergency_post_review_overdue')) {
      needsYou.push({
        key: `emg-${item.engagement_id}`,
        engagementId: item.engagement_id,
        customer: item.customer,
        title: item.title,
        dataLevel: item.data_level,
        severity: 'critical',
        category: '紧急复盘逾期',
        headline: '紧急变更 24 小时复盘已逾期，阻止下次发布',
        reason: '请补齐复盘结论与关联证据引用后恢复放行通道。',
        actionLabel: '登记紧急复盘',
        targetView: 'admin',
        anchorId: 'section-change-requests',
      })
      continue
    }

    if ((item.readiness?.ac_rejected ?? 0) > 0 || blockers.includes('client_ac_rejected')) {
      needsYou.push({
        key: `rej-${item.engagement_id}`,
        engagementId: item.engagement_id,
        customer: item.customer,
        title: item.title,
        dataLevel: item.data_level,
        severity: 'critical',
        category: '客户驳回整改',
        headline: `客户门户已驳回 ${item.readiness?.ac_rejected ?? 1} 条验收标准`,
        reason: '请查看客户驳回原因，一键作废旧证据并带驳回上下文派发重修，完成后重新发布快照。',
        actionLabel: '查看驳回并重修',
        targetView: 'overview',
        anchorId: 'module-client-rejections',
      })
      continue
    }

    if (item.stage === 'draft') {
      needsYou.push({
        key: `draft-${item.engagement_id}`,
        engagementId: item.engagement_id,
        customer: item.customer,
        title: item.title,
        dataLevel: item.data_level,
        severity: 'high',
        category: '立项核对',
        headline: '项目处于草稿隔离态，需补齐四项准入材料',
        reason: '补齐 NDA、SOW、客户负责人与合规路径后方可正式启动交付。',
        actionLabel: '前往补齐准入',
        targetView: 'overview',
        anchorId: 'module-intake',
      })
      continue
    }

    if (blockers.includes('ard_missing') || blockers.includes('ard_not_locked')) {
      needsYou.push({
        key: `ard-${item.engagement_id}`,
        engagementId: item.engagement_id,
        customer: item.customer,
        title: item.title,
        dataLevel: item.data_level,
        severity: 'high',
        category: '需求锁版',
        headline: blockers.includes('ard_missing') ? '尚未起草首版需求契约（ARD）' : '需求契约待锁定验收基线',
        reason: '锁定 ARD 与验收标准后，AI 员工与客户门户方可绑定权威基线。',
        actionLabel: '前往资料与需求',
        targetView: 'ard',
        anchorId: 'module-ard-contract',
      })
      continue
    }

    if (item.ard_revision_ahead_of_published || blockers.includes('release_unpublished') || blockers.includes('client_signoff_pending')) {
      needsYou.push({
        key: `rel-${item.engagement_id}`,
        engagementId: item.engagement_id,
        customer: item.customer,
        title: item.title,
        dataLevel: item.data_level,
        severity: 'high',
        category: '发布与双签',
        headline: blockers.includes('client_signoff_pending')
          ? '已发布快照，等待客户业务/风控双签'
          : '待显式发布客户可见不可变快照',
        reason: '核对证据可见性白名单后在发布台生成快照或跟进客户签字。',
        actionLabel: '前往发布与签收',
        targetView: 'admin',
        anchorId: 'section-release',
      })
      continue
    }

    if (item.ac_total === 0 || item.ac_covered < item.ac_total || blockedGates.length > 0 || blockers.length > 0) {
      working.push(item)
      continue
    }

    if (item.delivery_gates && (!item.delivery_gates.release_ready || !item.delivery_gates.operate_ready)) {
      working.push(item)
      continue
    }

    settled.push(item)
  }

  return { needsYou, working, settled }
}

export function AttentionInboxView({
  items,
  authReady,
  onJump,
  onOpenProject,
  onOpenGovernance,
}: {
  items: EngagementSummary[]
  authReady: boolean
  onJump: (engagementId: string, view: InboxTargetView, anchorId?: string) => void
  onOpenProject: (engagementId: string) => void
  onOpenGovernance?: () => void
}) {
  const [portfolio, setPortfolio] = useState<PortfolioSummary | null>(null)
  const [pendingProposals, setPendingProposals] = useState<McpProposalRecord[]>([])
  const [mcpLoadErr, setMcpLoadErr] = useState('')
  const [mcpBusyId, setMcpBusyId] = useState('')
  const [mcpFeedback, setMcpFeedback] = useState('')
  const [mcpErr, setMcpErr] = useState('')
  const [copilotQ, setCopilotQ] = useState('')
  const [copilotUseLlm, setCopilotUseLlm] = useState(false)
  const [copilotBusy, setCopilotBusy] = useState(false)
  const [copilotErr, setCopilotErr] = useState('')
  const [copilotAns, setCopilotAns] = useState<PortfolioCopilotAnswer | null>(null)

  const runPortfolioAsk = (text: string) => {
    const clean = text.trim()
    if (!clean || copilotBusy) return
    setCopilotBusy(true)
    setCopilotErr('')
    askPortfolioCopilot(clean, { use_local_llm: copilotUseLlm })
      .then((res) => {
        setCopilotAns(res.copilot)
        setCopilotQ('')
      })
      .catch((cause: unknown) => setCopilotErr(errorText(cause)))
      .finally(() => setCopilotBusy(false))
  }

  const refreshPendingProposals = () => {
    setMcpLoadErr('')
    getMcpInvocations({ limit: 50 })
      .then((res) => {
        const pending = (res.proposals ?? []).filter((p) => p.status === 'pending_human_approval')
        setPendingProposals(pending)
      })
      .catch((cause: unknown) => {
        setPendingProposals([])
        setMcpLoadErr(`MCP 待审提案读取失败（请勿当作 0 项）：${errorText(cause)}`)
      })
  }

  useEffect(() => {
    if (!authReady) return
    getPortfolioSummary()
      .then((res) => setPortfolio(res.portfolio))
      .catch(() => {
        /* 组合态势读取失败不阻塞基础项目推导 */
      })
    refreshPendingProposals()
  }, [items.length, authReady])

  const handleInboxDecideProposal = (
    prop: McpProposalRecord,
    decision: 'approved' | 'rejected',
  ) => {
    if (mcpBusyId) return
    setMcpBusyId(prop.proposal_id)
    setMcpErr('')
    setMcpFeedback('')
    decideMcpProposal(prop.proposal_id, {
      decision,
      note: decision === 'approved' ? '收件箱快速批准留痕' : '收件箱审核驳回',
    })
      .then((res) => {
        setMcpFeedback(`MCP 提案 ${res.proposal.proposal_id} 已置为 ${res.proposal.status}`)
        refreshPendingProposals()
      })
      .catch((cause: unknown) => setMcpErr(errorText(cause)))
      .finally(() => setMcpBusyId(''))
  }

  const { needsYou, working, settled } = useMemo(
    () => buildAttentionQueue(items, portfolio),
    [items, portfolio],
  )
  const totalNeedsYou = needsYou.length + pendingProposals.length

  return (
    <div className="inbox-stack" data-testid="view-attention-inbox">
      <div className="inbox-kpis">
        <div className="inbox-kpi inbox-kpi--danger">
          <span>需你拍板</span>
          <strong>
            <NumberTicker value={totalNeedsYou} />
          </strong>
          <small>阻塞放行 / MCP 提案 / 逾期复盘</small>
        </div>
        <div className="inbox-kpi inbox-kpi--warn">
          <span>推进中</span>
          <strong>
            <NumberTicker value={working.length} />
          </strong>
          <small>证据补齐与门禁验证中</small>
        </div>
        <div className="inbox-kpi inbox-kpi--ok">
          <span>已稳态</span>
          <strong>
            <NumberTicker value={settled.length} />
          </strong>
          <small>交付与运营门禁均已就绪</small>
        </div>
      </div>

      <WorkspaceModule
        testId="inbox-portfolio-copilot"
        title="全局组合 FDE 副驾（跨项目只读诊断 · R3 零直写）"
        kicker="PORTFOLIO COPILOT · 离线确定性规则"
        state="calm"
        badge={copilotAns ? `${copilotAns.projects_count} 个项目` : '零 LLM 可用'}
        badgeTone="ok"
        summary="一句中文排查全组合阻塞排名、高风险门禁与周报摘要；可选开启本地隔离模型润色"
      >
        <div className="ops-actions mb-xs">
          <button
            type="button"
            className="ghost-btn"
            disabled={copilotBusy}
            onClick={() => runPortfolioAsk('列出当前最紧迫的跨项目阻塞项与优先处理顺序')}
            data-testid="inbox-copilot-quick-blockers"
          >
            全组合阻塞排名
          </button>
          <button
            type="button"
            className="ghost-btn"
            disabled={copilotBusy}
            onClick={() => runPortfolioAsk('汇总所有项目的门禁健康度与高风险预警')}
          >
            高风险门禁排查
          </button>
          <button
            type="button"
            className="ghost-btn"
            disabled={copilotBusy}
            onClick={() => runPortfolioAsk('生成一份面向管理层的跨项目中文交付周报摘要')}
          >
            管理层周报摘要
          </button>
        </div>
        <form
          className="ops-actions"
          onSubmit={(e) => {
            e.preventDefault()
            runPortfolioAsk(copilotQ)
          }}
        >
          <input
            type="text"
            className="ops-inline-input"
            value={copilotQ}
            onChange={(e) => setCopilotQ(e.target.value)}
            placeholder="例如：哪些项目验收覆盖率偏低或有逾期紧急复盘？"
            disabled={copilotBusy}
            data-testid="inbox-copilot-input"
          />
          <label className="inline-check">
            <input
              type="checkbox"
              checked={copilotUseLlm}
              onChange={(e) => setCopilotUseLlm(e.target.checked)}
            />
            <span>本地模型润色</span>
          </label>
          <button
            type="submit"
            className="admin-btn admin-btn--primary"
            disabled={copilotBusy || !copilotQ.trim()}
            data-testid="inbox-copilot-submit"
          >
            {copilotBusy ? '诊断中…' : '组合诊断'}
          </button>
        </form>
        {copilotErr && <p className="inline-err mt-xs" role="alert">{copilotErr}</p>}
        {copilotAns && (
          <div className="ops-card mt-xs" data-testid="inbox-copilot-answer">
            <div className="row-between">
              <span className="mono muted">
                引擎：{copilotAns.engine} · 覆盖 {copilotAns.projects_count} 个项目
                {copilotAns.write_action_blocked ? ' · R3 写拦截' : ''}
              </span>
            </div>
            <pre className="copilot-answer" style={{ maxHeight: 200, overflowY: 'auto' }}>
              {copilotAns.answer}
            </pre>
            {copilotAns.suggested_actions.length > 0 && (
              <div className="ops-chips mt-xs">
                {copilotAns.suggested_actions.slice(0, 4).map((act) => (
                  <button
                    key={act.action_id}
                    type="button"
                    className="admin-btn"
                    onClick={() => {
                      if (act.engagement_id) {
                        onJump(act.engagement_id, act.target_view || 'overview')
                      }
                    }}
                  >
                    {act.label}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </WorkspaceModule>

      <WorkspaceModule
        testId="inbox-needs-you"
        title="需你拍板（按严重度排序 · 已抑制次生噪声）"
        kicker="待你拍板 · 唯一主动作"
        state="focus"
        badge={`${totalNeedsYou} 项`}
        badgeTone={totalNeedsYou > 0 ? 'danger' : 'ok'}
        summary={
          totalNeedsYou > 0
            ? `${needsYou.length} 个项目阻塞 + ${pendingProposals.length} 条 MCP 待审提案`
            : '当前没有需要紧急拍板的事项'
        }
      >
        {mcpLoadErr && <p className="inline-err" role="alert" data-testid="inbox-mcp-load-err">{mcpLoadErr}</p>}
        {mcpErr && <p className="inline-err" role="alert">{mcpErr}</p>}
        {mcpFeedback && <p className="admin-ok">{mcpFeedback}</p>}
        {totalNeedsYou > 0 ? (
          <div className="admin-table">
            {pendingProposals.map((prop) => (
              <div className="admin-row inbox-row" key={prop.proposal_id} data-testid={`inbox-mcp-${prop.proposal_id}`}>
                <div className="admin-row__main">
                  <div className="inbox-row__head">
                    <span className="pill pill--warn">MCP 待审提案</span>
                    <b>
                      {prop.engagement_id} · <code>{prop.action_type}</code>
                    </b>
                  </div>
                  <p className="inbox-row__headline">{prop.summary}</p>
                  <small>
                    发起人：{prop.requested_by} · 审批仅留痕不直写交付态（四眼禁自批）
                  </small>
                </div>
                <div className="admin-row__actions">
                  <button
                    className="admin-btn admin-btn--primary"
                    type="button"
                    disabled={Boolean(mcpBusyId)}
                    onClick={() => handleInboxDecideProposal(prop, 'approved')}
                    data-testid={`inbox-mcp-approve-${prop.proposal_id}`}
                  >
                    批准
                  </button>
                  <button
                    className="admin-btn admin-btn--danger"
                    type="button"
                    disabled={Boolean(mcpBusyId)}
                    onClick={() => handleInboxDecideProposal(prop, 'rejected')}
                    data-testid={`inbox-mcp-reject-${prop.proposal_id}`}
                  >
                    驳回
                  </button>
                  {onOpenGovernance && (
                    <button className="ghost-btn" type="button" onClick={onOpenGovernance}>
                      审计台 →
                    </button>
                  )}
                </div>
              </div>
            ))}
            {needsYou.map((task) => (
              <div className="admin-row inbox-row" key={task.key} data-testid={`inbox-item-${task.engagementId}`}>
                <div className="admin-row__main">
                  <div className="inbox-row__head">
                    <span className={`pill ${task.severity === 'critical' ? 'pill--bad' : 'pill--warn'}`}>
                      {task.category}
                    </span>
                    <b>
                      {task.customer} · {task.title}
                    </b>
                    <DataBadge level={task.dataLevel} />
                  </div>
                  <p className="inbox-row__headline">{task.headline}</p>
                  <small>{task.reason}</small>
                </div>
                <div className="admin-row__actions">
                  <button
                    className="admin-btn admin-btn--primary"
                    type="button"
                    onClick={() => onJump(task.engagementId, task.targetView, task.anchorId)}
                    data-testid={`inbox-jump-${task.engagementId}`}
                  >
                    {task.actionLabel} →
                  </button>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <EmptyState title="当前没有需紧急拍板的事项" body="所有项目均无逾期复盘或草稿阻塞；可查看下方推进中项目。" />
        )}
      </WorkspaceModule>

      <WorkspaceModule
        testId="inbox-working"
        title="推进中（证据验证与门禁收口）"
        kicker="推进中 · 持续验证"
        state={working.length > 0 && needsYou.length === 0 ? 'focus' : 'calm'}
        badge={`${working.length} 个项目`}
        badgeTone={working.length > 0 ? 'warn' : 'ok'}
        summary={
          working.length > 0
            ? `${working.length} 个项目正在补齐验收证据或阶段门禁`
            : '当前无推进中项目'
        }
      >
        {working.length > 0 ? (
          <div className="admin-table">
            {working.map((item) => {
              const blockedGates = pendingGateLabels(item.gates)
              const blockers = item.delivery_gates?.release_blockers ?? []
              const target: { view: InboxTargetView; anchor: string; label: string } =
                blockedGates.length > 0 ||
                blockers.includes('discovery_gate_blocked') ||
                blockers.includes('capability_gate_blocked')
                  ? { view: 'overview', anchor: 'module-gates', label: '查看门禁阻塞 →' }
                  : item.ac_total === 0 || item.ac_covered < item.ac_total || blockers.includes('ac_uncovered')
                    ? { view: 'evidence', anchor: 'module-ac-worker', label: '补齐验收证据 →' }
                    : blockers.includes('packet_missing')
                      ? { view: 'evidence', anchor: 'module-golive-packet', label: '组装上线包 →' }
                      : { view: 'overview', anchor: 'module-handover', label: '查看交接与运营 →' }
              return (
                <div className="admin-row" key={item.engagement_id}>
                  <div className="admin-row__main">
                    <b>
                      {item.customer} · {item.title}
                    </b>
                    <small>
                      {internalLabel(item.lifecycle)} · 验收覆盖 {item.ac_covered}/{item.ac_total} · {item.next_action}
                      {blockedGates.length ? ` · 门禁未过：${blockedGates.join(' / ')}` : ''}
                    </small>
                  </div>
                  <div className="admin-row__actions">
                    <button
                      className="admin-btn"
                      type="button"
                      onClick={() => onJump(item.engagement_id, target.view, target.anchor)}
                    >
                      {target.label}
                    </button>
                    <button className="ghost-btn" type="button" onClick={() => onOpenProject(item.engagement_id)}>
                      态势总览
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="note">暂无处于验证推进中的项目。</p>
        )}
      </WorkspaceModule>

      <WorkspaceModule
        testId="inbox-settled"
        title="已稳态（交付与运营门禁全绿）"
        kicker="已稳态 · 暗舱安静态"
        state="calm"
        badge={`${settled.length} 个项目`}
        badgeTone="ok"
        summary={
          settled.length > 0
            ? `${settled.length} 个项目已完成交付放行与运营就绪检查，当前运行平稳`
            : '暂无已进入稳态的项目'
        }
      >
        {settled.length > 0 ? (
          <div className="admin-table">
            {settled.map((item) => (
              <div className="admin-row" key={item.engagement_id}>
                <div className="admin-row__main">
                  <b>
                    {item.customer} · {item.title}
                  </b>
                  <small>
                    {internalLabel(item.lifecycle)} · 验收 {item.ac_covered}/{item.ac_total} · 密级 {item.data_level}
                  </small>
                </div>
                <button
                  className="ghost-btn"
                  type="button"
                  onClick={() => onJump(item.engagement_id, 'overview', 'module-handover')}
                >
                  进入交接复盘
                </button>
              </div>
            ))}
          </div>
        ) : (
          <p className="note">尚无处于全绿稳态的项目。</p>
        )}
      </WorkspaceModule>
    </div>
  )
}
