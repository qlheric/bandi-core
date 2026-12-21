import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ApiError,
  getEngagement,
  issueInvite,
  listEngagements,
  listInvites,
  previewRelease,
  publishRelease,
  revokeInvite,
  setEvidenceVisibility,
} from './api'
import type {
  DataLevel,
  EngagementDetail,
  EngagementSummary,
  Evidence,
  Gates,
  GateStatus,
  GateSummary,
  InviteIssueResponse,
  InviteMeta,
  LifecycleProjection,
  Readiness,
  ReleasePreview,
} from './types'

type View = 'list' | 'overview' | 'ard' | 'evidence' | 'admin'

// TASK-089 / D-043：旧七段 STAGES 标签已停用；阶段展示只消费后端 lifecycle 投影
// （客户四步 customer_steps / 内部五段 internal_phases）。

const VIEW_META: Record<View, { index: string; title: string; sub: string }> = {
  list: { index: '01', title: 'DELIVERY BOARD', sub: '客户交付项目 / 只读态势' },
  overview: { index: '02', title: 'ENGAGEMENT', sub: '阶段 / 阻塞 / 下一决策' },
  ard: { index: '03', title: 'REQUIREMENT CONTRACT', sub: 'ARD / AC / 假设 / 变更' },
  evidence: { index: '04', title: 'EVIDENCE CHAIN', sub: '门禁 / eval / shadow / 签字' },
  // TASK-114：FDE 重型管理台第一片（仅内部 Console；所有写操作需内部 token 且显式确认）
  admin: { index: '05', title: 'ADMIN', sub: '发布 / 邀请 / 证据可见性（仅内部 Console）' },
}

function readRoute(): { view: View; id: string } {
  const raw = window.location.hash.replace(/^#\/?/, '')
  const [id, view] = raw.split('/')
  if (!id) return { view: 'list', id: '' }
  if (view === 'ard' || view === 'evidence' || view === 'admin') return { view, id }
  return { view: 'overview', id }
}

function setRoute(id: string, view: View) {
  window.location.hash = id ? `#/${encodeURIComponent(id)}/${view}` : '#/'
}

function dataTone(level: DataLevel) {
  return level === 'L1' ? 'safe' : level === 'L2' ? 'warn' : 'danger'
}

/** 当前内部阶段短码（未知 index=-1 时给 '—'） */
function internalShort(lifecycle: LifecycleProjection) {
  return lifecycle.internal_phase?.short ?? '—'
}

/** 当前内部阶段标签（未知 index=-1 时给未知提示） */
function internalLabel(lifecycle: LifecycleProjection) {
  return lifecycle.internal_phase?.label ?? '阶段未知'
}

// TASK-073：客户签认唯一权威 = readiness（Portal 当前发布上的 AC 全批 + Go-Live 双签）。
// raw packet.status 只是 FDE 准备材料：手工 signed 一律降级为 ready，不冒充客户已签。
// TASK-088：客户签认看 client_approved（实际双签），不因复盘逾期导致 ready=false 而显示客户未签。
function effectivePacketStatus(raw: string | undefined, readiness: Readiness) {
  if (!raw) return 'missing'
  if (readiness.client_approved) return 'signed'
  return raw === 'draft' ? 'draft' : 'ready'
}

const GO_LIVE_LABEL: Record<string, string> = {
  unpublished: '未发布客户版本',
  pending_business: '待业务签',
  pending_risk: '待风险签',
  approved: '客户双签完成',
  rejected: '客户已拒绝',
  outdated: '版本已过期',
}

function goLiveLabel(state: string) {
  return GO_LIVE_LABEL[state] ?? state
}

// TASK-103：三个派生门禁（Discovery Brief / 岗位能力矩阵 / 交接恢复演练）。
// 唯一口径：ready === true 且 status === 'ready' 才算 READY；
// 绝不把 present（有文件）/ latest_version（有版本号）当作通过依据。
type GateKey = 'discovery' | 'capability' | 'handover'
type GatePhase = 'none' | GateStatus

const EMPTY_GATES: Gates = { discovery: null, capability: null, handover: null }

/** 门禁展示态：null → none（未开始）；只有 ready+ready 才 ready；其余一律 fail-closed */
function gatePhase(gate: GateSummary | null): GatePhase {
  if (!gate) return 'none'
  if (gate.status === 'ready' && gate.ready === true) return 'ready'
  if (gate.status === 'corrupt') return 'corrupt'
  return 'blocked'
}

const GATE_PHASE_TEXT: Record<GatePhase, string> = {
  none: '未开始',
  ready: 'READY',
  blocked: 'BLOCKED',
  corrupt: 'CORRUPT',
}

/** 列表项样式：只有明确 ready 才 is-ok；blocked/corrupt 单独着色；null 保持普通项 */
function gateItemClass(gate: GateSummary | null) {
  const phase = gatePhase(gate)
  if (phase === 'ready') return 'is-ok'
  if (phase === 'corrupt') return 'is-corrupt'
  if (phase === 'blocked') return 'is-blocked'
  return ''
}

/** 门禁摘要里的可选计数（只是补充信息，不参与 ready 判定） */
function gateMetrics(key: GateKey, gates: Gates): string[] {
  if (key === 'discovery') {
    const gate = gates.discovery
    if (!gate || gate.status === 'corrupt') return []
    const parts: string[] = []
    if (gate.missing_required_roles?.length) {
      parts.push(`缺角色 ${gate.missing_required_roles.join('、')}`)
    }
    if (typeof gate.outcome_metrics_count === 'number') {
      parts.push(`${gate.outcome_metrics_count} 结果指标`)
    }
    return parts
  }
  if (key === 'capability') {
    const gate = gates.capability
    if (!gate || gate.status === 'corrupt') return []
    const parts: string[] = []
    if (typeof gate.passed_count === 'number' && typeof gate.capability_count === 'number') {
      parts.push(`${gate.passed_count}/${gate.capability_count} 能力通过`)
    }
    if (gate.roles_without_passing?.length) {
      parts.push(`无通过能力 ${gate.roles_without_passing.join('、')}`)
    }
    return parts
  }
  const gate = gates.handover
  if (!gate || gate.status === 'corrupt') return []
  const parts: string[] = []
  if (typeof gate.evidence_count === 'number') {
    parts.push(`${gate.evidence_count} 条证据`)
  }
  return parts
}

/** 列表页：只列已经存在且未通过的门禁（未开始不刷屏，next_action 已提示补齐） */
function pendingGateLabels(gates: Gates | undefined): string[] {
  if (!gates) return []
  const pairs: Array<[string, GateSummary | null]> = [
    ['Discovery', gates.discovery],
    ['岗位能力', gates.capability],
    ['交接演练', gates.handover],
  ]
  return pairs
    .filter(([, gate]) => {
      const phase = gatePhase(gate)
      return phase === 'blocked' || phase === 'corrupt'
    })
    .map(([label]) => label)
}

function formatTime(date: Date) {
  return date.toLocaleTimeString('zh-CN', { hour12: false })
}

/** TASK-114：把 API 错误安全地格式化为 `code: message`（不打印原始响应体）。 */
function errorText(cause: unknown): string {
  if (cause instanceof ApiError) {
    return cause.code ? `${cause.code}: ${cause.message}` : cause.message
  }
  return cause instanceof Error ? cause.message : '操作失败'
}

function Metric({
  label,
  value,
  hint,
  tone = 'cyan',
}: {
  label: string
  value: string
  hint: string
  tone?: 'cyan' | 'amber' | 'red' | 'green'
}) {
  return (
    <div className={`metric metric--${tone}`}>
      <span className="metric__label">{label}</span>
      <strong className="metric__value">{value}</strong>
      <span className="metric__hint">{hint}</span>
    </div>
  )
}

function StageTrack({ lifecycle }: { lifecycle: LifecycleProjection }) {
  // TASK-089：内部五段阶段条，只消费 lifecycle.internal_phases / internal_index
  const active = lifecycle.internal_index
  return (
    <div
      className="stage-track stage-track--internal"
      style={{ gridTemplateColumns: `repeat(${lifecycle.internal_phases.length}, minmax(0, 1fr))` }}
      aria-label={`当前内部阶段：${internalLabel(lifecycle)}`}
    >
      {lifecycle.internal_phases.map((item, index) => (
        <div
          className={`stage-track__node ${index < active ? 'is-done' : ''} ${
            index === active ? 'is-active' : ''
          }`}
          key={item.key}
        >
          <span className="stage-track__dot" />
          <span className="stage-track__label">{item.label}</span>
          <span className="stage-track__short">{item.short}</span>
        </div>
      ))}
    </div>
  )
}

function DataBadge({ level }: { level: DataLevel }) {
  return <span className={`data-badge data-badge--${dataTone(level)}`}>{level}</span>
}

function Progress({ covered, total }: { covered: number; total: number }) {
  const pct = total ? Math.round((covered / total) * 100) : 0
  return (
    <div className="progress">
      <div className="progress__bar">
        <span style={{ width: `${pct}%` }} />
      </div>
      <span className="progress__text">
        {covered}/{total} AC
      </span>
    </div>
  )
}

function Panel({
  title,
  kicker,
  children,
  className = '',
  action,
}: {
  title: string
  kicker: string
  children: React.ReactNode
  className?: string
  action?: React.ReactNode
}) {
  return (
    <section className={`panel ${className}`}>
      <header className="panel__head">
        <div>
          <span className="panel__kicker">{kicker}</span>
          <h2>{title}</h2>
        </div>
        {action}
      </header>
      {children}
    </section>
  )
}

function EmptyState({ title, body }: { title: string; body: string }) {
  return (
    <div className="empty">
      <span className="empty__mark">∅</span>
      <strong>{title}</strong>
      <p>{body}</p>
    </div>
  )
}

/** TASK-103：单块门禁——未开始 / READY / BLOCKED / CORRUPT，阻塞原因不隐藏 */
function GateRow({
  label,
  gate,
  metrics,
}: {
  label: string
  gate: GateSummary | null
  metrics: string[]
}) {
  const phase = gatePhase(gate)
  return (
    <div className={`gate-item gate-item--${phase}`}>
      <div className="gate-item__head">
        <span>{label}</span>
        <b>{GATE_PHASE_TEXT[phase]}</b>
        {phase === 'ready' && gate && gate.latest_version !== null && (
          <small>v{gate.latest_version}</small>
        )}
      </div>
      {phase === 'none' && <p className="gate-item__reasons">未生成 · 未开始（尚未通过）</p>}
      {phase === 'corrupt' && (
        <p className="gate-item__reasons">
          门禁文件损坏（{gate?.blocked_reasons.join('、') || 'gate_file_corrupt'}）
        </p>
      )}
      {phase === 'blocked' && (
        <p className="gate-item__reasons">{gate?.blocked_reasons.join('、') || '未给出阻塞原因'}</p>
      )}
      {metrics.length > 0 && <small className="gate-item__metrics">{metrics.join(' · ')}</small>}
    </div>
  )
}

function App() {
  const [items, setItems] = useState<EngagementSummary[]>([])
  const [detail, setDetail] = useState<EngagementDetail | null>(null)
  const [view, setViewState] = useState<View>(() => readRoute().view)
  const [selected, setSelected] = useState(() => readRoute().id)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [clock, setClock] = useState(() => new Date())
  // TASK-114：管理操作成功后递增以重新加载详情/列表（不自动发布）
  const [reloadSeq, setReloadSeq] = useState(0)
  // TASK-114：记录已加载的 engagement_id；同项目刷新（reloadSeq）不切 loading，避免 AdminView 卸载丢失提示
  const loadedIdRef = useRef('')

  useEffect(() => {
    const timer = window.setInterval(() => setClock(new Date()), 1000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    const onHash = () => {
      const route = readRoute()
      setViewState(route.view)
      setSelected(route.id)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    let alive = true
    // 仅切换项目时显示 loading；同项目 reload 保持挂载，不丢 AdminView 状态/提示
    if (loadedIdRef.current !== selected) setLoading(true)
    setError('')
    Promise.all([listEngagements(), selected ? getEngagement(selected) : Promise.resolve(null)])
      .then(([nextItems, nextDetail]) => {
        if (!alive) return
        setItems(nextItems)
        setDetail(nextDetail)
        loadedIdRef.current = selected
        if (!selected && nextItems.length) {
          const first = nextItems[0].engagement_id
          setSelected(first)
        }
      })
      .catch((cause: unknown) => {
        if (!alive) return
        loadedIdRef.current = selected
        setError(cause instanceof Error ? cause.message : '读取失败')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [selected, reloadSeq])

  const selectedSummary = useMemo(
    () => items.find((item) => item.engagement_id === selected) ?? null,
    [items, selected],
  )

  const go = (id: string, next: View) => {
    setSelected(id)
    setViewState(next)
    setRoute(id, next)
  }

  const reload = () => setReloadSeq((n) => n + 1)

  const current = detail?.engagement
  const acTotal = detail?.acceptance.length ?? 0
  const acCovered = detail?.acceptance.filter((item) => item.covered).length ?? 0
  const validEvidence = detail?.evidence.filter((item) => !item.invalidated_by) ?? []
  const coverage = acTotal ? Math.round((acCovered / acTotal) * 100) : 0

  return (
    <div className="shell">
      <aside className="rail">
        <div className="rail__brand">
          <span className="rail__glyph">B</span>
          <span className="rail__line" />
          <span className="rail__word">BANDI</span>
        </div>
        <nav className="rail__nav" aria-label="FDE 工作台导航">
          <button
            className={`rail__item ${view === 'list' ? 'is-active' : ''}`}
            onClick={() => go('', 'list')}
            type="button"
          >
            <span>01</span>
            <b>项目</b>
          </button>
          <button
            className={`rail__item ${view === 'overview' ? 'is-active' : ''}`}
            disabled={!selected}
            onClick={() => selected && go(selected, 'overview')}
            type="button"
          >
            <span>02</span>
            <b>作战台</b>
          </button>
          <button
            className={`rail__item ${view === 'ard' ? 'is-active' : ''}`}
            disabled={!selected}
            onClick={() => selected && go(selected, 'ard')}
            type="button"
          >
            <span>03</span>
            <b>需求</b>
          </button>
          <button
            className={`rail__item ${view === 'evidence' ? 'is-active' : ''}`}
            disabled={!selected}
            onClick={() => selected && go(selected, 'evidence')}
            type="button"
          >
            <span>04</span>
            <b>证据</b>
          </button>
          {/* TASK-114：管理页（写操作需内部 token + 显式确认；不对客户 Portal 暴露） */}
          <button
            className={`rail__item ${view === 'admin' ? 'is-active' : ''}`}
            disabled={!selected}
            onClick={() => selected && go(selected, 'admin')}
            type="button"
          >
            <span>05</span>
            <b>管理</b>
          </button>
        </nav>
        <div className="rail__foot">
          <span className="pulse" />
          <span>LOCAL / INTERNAL · TOKEN-GATED</span>
        </div>
      </aside>

      <div className="frame">
        <header className="topbar">
          <div className="topbar__id">
            <span className="topbar__mark">FDE // OPERATIONS</span>
            <span className="topbar__sep" />
            <span>{current?.customer ?? 'NO ENGAGEMENT SELECTED'}</span>
          </div>
          <div className="topbar__right">
            <span className="topbar__clock">{formatTime(clock)} CST</span>
            <span className="topbar__status">
              <i />
              {error ? 'LINK FAULT' : 'SYSTEM NOMINAL'}
            </span>
          </div>
        </header>

        <main className="main">
          <div className="page-head">
            <div>
              <span className="page-head__index">{VIEW_META[view].index}</span>
              <h1>{VIEW_META[view].title}</h1>
              <p>{VIEW_META[view].sub}</p>
            </div>
            {view !== 'list' && current && (
              <button className="ghost-btn" onClick={() => go('', 'list')} type="button">
                ← 返回项目列表
              </button>
            )}
          </div>

          {error && (
            <div className="fault">
              <strong>DATA LINK FAULT</strong>
              <span>{error}</span>
              <button type="button" onClick={() => setSelected(selected)}>
                重试
              </button>
            </div>
          )}

          {loading && (
            <div className="loading">
              <span className="loading__bar" />
              <span>READING EVIDENCE BUS…</span>
            </div>
          )}

          {!loading && view === 'list' && (
            <ListView
              items={items}
              selected={selected}
              onOpen={(id) => go(id, 'overview')}
            />
          )}

          {!loading && view !== 'list' && !current && (
            <EmptyState title="未选择项目" body="从项目列表进入一个 Engagement，或先创建草稿。" />
          )}

          {!loading && view !== 'list' && current && (
            <>
              <section className="eng-head">
                <div>
                  <span className="eng-head__customer">{current.customer}</span>
                  <h2>{current.title}</h2>
                  <div className="eng-head__meta">
                    <span>{current.engagement_id}</span>
                    <span>{internalShort(detail.lifecycle)} · {internalLabel(detail.lifecycle)}</span>
                    <span>客户步骤 {detail.lifecycle.customer_step?.short ?? '—'} · {detail.lifecycle.customer_step?.label ?? '未知'}</span>
                    <DataBadge level={current.data_level} />
                  </div>
                </div>
                <div className="eng-head__tabs">
                  {(['overview', 'ard', 'evidence', 'admin'] as View[]).map((tab) => (
                    <button
                      key={tab}
                      type="button"
                      className={view === tab ? 'is-active' : ''}
                      onClick={() => go(current.engagement_id, tab)}
                    >
                      {tab === 'overview'
                        ? '作战台'
                        : tab === 'ard'
                          ? '需求契约'
                          : tab === 'evidence'
                            ? '证据链'
                            : '管理'}
                    </button>
                  ))}
                </div>
              </section>

              <StageTrack lifecycle={detail.lifecycle} />

              {view === 'overview' && (
                <Overview
                  detail={detail}
                  summary={selectedSummary}
                  coverage={coverage}
                  validEvidence={validEvidence}
                  onArd={() => go(current.engagement_id, 'ard')}
                  onEvidence={() => go(current.engagement_id, 'evidence')}
                />
              )}
              {view === 'ard' && <ArdView detail={detail} />}
              {view === 'evidence' && <EvidenceView detail={detail} />}
              {view === 'admin' && (
                // key=engagement_id：切换项目时组件重挂 ⇒ 一次性邀请链接只在内存、自动清零
                <AdminView
                  key={current.engagement_id}
                  engagementId={current.engagement_id}
                  detail={detail}
                  onChanged={reload}
                />
              )}
            </>
          )}
        </main>
      </div>
    </div>
  )
}

function ListView({
  items,
  selected,
  onOpen,
}: {
  items: EngagementSummary[]
  selected: string
  onOpen: (id: string) => void
}) {
  const [filter, setFilter] = useState<'all' | 'attention' | 'active'>('all')
  const visible = items.filter((item) => {
    if (filter === 'attention') return item.next_action.includes('补') || item.next_action.includes('签')
    if (filter === 'active') return item.lifecycle.internal_phase?.key !== 'phase4'
    return true
  })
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
            // TASK-103：next_action 已由 API 反映门禁；这里只补充已存在且未通过的门禁名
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
          <Panel title="READINESS" kicker="FLEET TELEMETRY">
            <div className="metric-grid">
              <Metric label="ACTIVE" value={String(items.length).padStart(2, '0')} hint="engagements" />
              <Metric
                label="AC COVERAGE"
                value={`${items.length ? Math.round((items.reduce((n, i) => n + i.ac_covered, 0) / Math.max(1, items.reduce((n, i) => n + i.ac_total, 0))) * 100) : 0}%`}
                hint="all projects"
                tone="green"
              />
              <Metric
                label="NEEDS HUMAN"
                value={String(items.filter((i) => i.next_action.includes('签')).length).padStart(2, '0')}
                hint="sign-off queue"
                tone="amber"
              />
              <Metric
                label="DATA POLICY"
                value="FAIL-CLOSED"
                hint="L2/L3 blocked"
                tone="red"
              />
            </div>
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

function Overview({
  detail,
  summary,
  coverage,
  validEvidence,
  onArd,
  onEvidence,
}: {
  detail: EngagementDetail
  summary: EngagementSummary | null
  coverage: number
  validEvidence: Evidence[]
  onArd: () => void
  onEvidence: () => void
}) {
  const openAcs = detail.acceptance.filter((item) => !item.covered)
  const invalid = detail.evidence.filter((item) => item.invalidated_by)
  const overdueIds = detail.readiness.emergency_post_review_overdue
  // TASK-103：旧响应没有 gates 时按“三块未开始”处理，不崩、也不算通过
  const gates: Gates = detail.gates ?? EMPTY_GATES
  const handoverPhase = gatePhase(gates.handover)
  return (
    <div className="overview">
      <section className="command">
        <div className="command__beam" />
        <div className="command__main">
          <span className="command__label">NEXT HUMAN DECISION</span>
          <h2>{summary?.next_action ?? '补齐项目基线'}</h2>
          <p>
            {openAcs.length
              ? `还有 ${openAcs.length} 条 AC 没有可核证据；先补证据，再谈上线。`
              : '所有 AC 已有有效证据；检查 GoLivePacket 和 Handover 后进入签字。'}
          </p>
          <div className="command__actions">
            <button type="button" onClick={onArd}>查看需求契约</button>
            <button type="button" onClick={onEvidence}>检查证据链</button>
          </div>
        </div>
        <div className="command__ring">
          <span>{coverage}%</span>
          <small>AC READY</small>
        </div>
      </section>

      <div className="overview__grid">
        <Panel title="ACCEPTANCE READINESS" kicker="CONTRACT / AC">
          <div className="ac-list">
            {detail.acceptance.map((ac) => (
              <div className={`ac ${ac.covered ? 'is-covered' : ''}`} key={ac.ac_id}>
                <span className="ac__id">{ac.ac_id}</span>
                <div>
                  <b>{ac.statement}</b>
                  <small>{ac.verification}</small>
                </div>
                <span className={`ac__state ${ac.covered ? 'ok' : 'gap'}`}>
                  {ac.covered ? 'EVIDENCED' : 'GAP'}
                </span>
              </div>
            ))}
            {!detail.acceptance.length && (
              <EmptyState title="AC 还没锁定" body="先完成 ARD 的验收标准，否则不能正式构建。" />
            )}
          </div>
        </Panel>

        <Panel title="EVIDENCE BUS" kicker="CHAIN OF CUSTODY">
          <div className="stat-line">
            <span>VALID</span>
            <b>{String(validEvidence.length).padStart(2, '0')}</b>
            <span>INVALIDATED</span>
            <b className="is-warn">{String(invalid.length).padStart(2, '0')}</b>
          </div>
          <div className="evidence-mini">
            {detail.evidence.slice(0, 4).map((evidence) => (
              <div className={evidence.invalidated_by ? 'is-invalid' : ''} key={evidence.evidence_id}>
                <span>{evidence.kind.toUpperCase()}</span>
                <b>{evidence.ref}</b>
                <small>{evidence.ac_ids.join(' / ')}</small>
              </div>
            ))}
            {!detail.evidence.length && <p className="note">还没有证据。先跑门禁/eval，再把引用挂到 AC。</p>}
          </div>
        </Panel>

        <Panel title="GATE / SHADOW" kicker="PROOF, NOT DEMO">
          <div className="gate-strip">
            <div><span>ARD</span><b>{detail.ard?.status === 'locked' ? 'LOCKED' : 'DRAFT'}</b></div>
            <div><span>EVAL</span><b>{validEvidence.some((e) => e.kind === 'eval') ? '已关联' : '未验证'}</b></div>
            <div><span>SHADOW</span><b>{validEvidence.some((e) => e.kind === 'shadow') ? '已关联' : '未验证'}</b></div>
            <div><span>SIGN-OFF</span><b>{detail.readiness.client_approved ? 'SIGNED' : 'WAITING'}</b></div>
          </div>
          {/* TASK-103：Discovery / 岗位能力 / 交接演练 三块派生门禁（未开始/READY/BLOCKED/CORRUPT） */}
          <div className="gate-list">
            <GateRow label="Discovery" gate={gates.discovery} metrics={gateMetrics('discovery', gates)} />
            <GateRow label="岗位能力" gate={gates.capability} metrics={gateMetrics('capability', gates)} />
            <GateRow label="交接演练" gate={gates.handover} metrics={gateMetrics('handover', gates)} />
          </div>
          <p className="note">可进入运营（readiness.ready）：{detail.readiness.ready ? '是' : '否'}</p>
          {detail.readiness.emergency_overdue && (
            <p className="warning">
              紧急变更复盘逾期（涉及 {overdueIds.length ? overdueIds.join('、') : '—'}）：
              客户已签认且已放行不撤销；阻止进入 Operate 与下一次 release publish，
              请先用 cr post-review 登记复盘后恢复。
            </p>
          )}
          {invalid.length > 0 && (
            <p className="warning">变更后有 {invalid.length} 条旧证据失效；必须重新验证，不能直接上线。</p>
          )}
        </Panel>

        <Panel title="HANDOVER" kicker="CUSTOMER CAN RUN IT">
          <ul className="checklist">
            <li className={detail.packet ? 'is-ok' : ''}>GoLivePacket</li>
            <li>
              Runbook / 回滚
              {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : ''}
            </li>
            <li className={detail.readiness.client_approved ? 'is-ok' : ''}>
              客户 owner 签字（{goLiveLabel(detail.readiness.go_live_state)}）
            </li>
            {/* TASK-103：交接恢复演练门禁；只有 ready+ready 才 is-ok，未开始/阻塞/损坏照实标出 */}
            <li className={gateItemClass(gates.handover)}>
              交接恢复演练（{GATE_PHASE_TEXT[handoverPhase]}）
              {handoverPhase === 'none' && '：未开始 / 未生成'}
              {handoverPhase === 'corrupt' && '：门禁文件损坏'}
              {handoverPhase === 'blocked' && gates.handover && (
                <>
                  {gates.handover.missing_actions?.length
                    ? `：缺动作 ${gates.handover.missing_actions.join('、')}`
                    : `：${gates.handover.blocked_reasons.join('、') || '门禁未通过'}`}
                  {typeof gates.handover.evidence_count === 'number'
                    ? ` · ${gates.handover.evidence_count} 条证据`
                    : ''}
                </>
              )}
              {handoverPhase === 'ready' && gates.handover?.latest_version != null &&
                ` · v${gates.handover.latest_version}`}
            </li>
          </ul>
        </Panel>
      </div>
    </div>
  )
}

function ArdView({ detail }: { detail: EngagementDetail }) {
  const ard = detail.ard
  if (!ard) {
    return <EmptyState title="ARD 尚未生成" body="先完成 Discovery，再锁定问题、范围、非目标和 AC。" />
  }
  return (
    <div className="ard-grid">
      <Panel
        title={`ARD v${ard.version}`}
        kicker="REQUIREMENT CONTRACT"
        action={<span className={`status-chip status-chip--${ard.status}`}>{ard.status.toUpperCase()}</span>}
      >
        <div className="ard-block">
          <span>PROBLEM</span>
          <p>{ard.problem}</p>
        </div>
        <div className="ard-block">
          <span>SCOPE</span>
          <p>{ard.scope}</p>
        </div>
        <div className="ard-split">
          <div>
            <span>NON-GOALS</span>
            <ul>{ard.non_goals.map((item) => <li key={item}>{item}</li>)}</ul>
          </div>
          <div>
            <span>ASSUMPTIONS</span>
            <ul>
              {ard.assumptions.map((item, index) => (
                <li key={index}>
                  {item.text} <small>{item.owner} / {item.validate_by}</small>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </Panel>

      <Panel title="ACCEPTANCE CRITERIA" kicker="AC / DEFINITION OF DONE">
        <div className="criteria">
          {detail.acceptance.map((ac) => (
            <article className={`criterion ${ac.covered ? 'is-covered' : ''}`} key={ac.ac_id}>
              <header>
                <span>{ac.ac_id}</span>
                <span className={ac.covered ? 'ok' : 'gap'}>{ac.covered ? 'COVERED' : 'GAP'}</span>
              </header>
              <b>{ac.statement}</b>
              <p>{ac.verification}</p>
              <footer>
                {ac.evidence_ids.length ? ac.evidence_ids.map((id) => <code key={id}>{id}</code>) : 'NO EVIDENCE'}
              </footer>
            </article>
          ))}
        </div>
      </Panel>
    </div>
  )
}

function EvidenceView({ detail }: { detail: EngagementDetail }) {
  const packet = detail.packet
  const readiness = detail.readiness
  const effective = effectivePacketStatus(packet?.status, readiness)
  const validEvidence = detail.evidence.filter((e) => !e.invalidated_by)
  return (
    <div className="evidence-grid">
      <Panel title="EVIDENCE CHAIN" kicker={`${detail.evidence.length} ARTIFACTS`}>
        {detail.evidence.length ? (
          <div className="timeline">
            {detail.evidence.map((item) => (
              <article className={`timeline__item ${item.invalidated_by ? 'is-invalid' : ''}`} key={item.evidence_id}>
                <span className="timeline__node" />
                <div>
                  <header>
                    <b>{item.kind.toUpperCase()}</b>
                    <code>{item.evidence_id}</code>
                    {item.invalidated_by && <span className="chip chip--red">INVALIDATED</span>}
                  </header>
                  <p>{item.ref}</p>
                  <footer>
                    <span>AC {item.ac_ids.join(' / ')}</span>
                    <span>{item.sha256 ? item.sha256.slice(0, 12) : 'NO HASH'}</span>
                  </footer>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <EmptyState title="证据链为空" body="跑一次门禁/eval/shadow，把可核引用挂到 AC。" />
        )}
      </Panel>

      <div className="evidence-side">
        <Panel title="GO-LIVE PACKET" kicker="SIGN-OFF">
          {packet ? (
            <>
              <div className={`packet-status packet-status--${effective}`}>{effective.toUpperCase()}</div>
              <ul className="packet-list">
                <li><span>Evidence</span><b>{packet.evidence_ids.length}</b></li>
                <li><span>客户 AC 批准</span><b>{readiness.ac_approved}/{readiness.ac_total}</b></li>
                <li><span>客户 Go-Live 双签</span><b>{goLiveLabel(readiness.go_live_state)}</b></li>
                <li><span>FDE 准备状态</span><b>{effective === 'draft' ? 'draft' : 'ready'}</b></li>
              </ul>
            </>
          ) : (
            <EmptyState title="未生成上线包" body="AC 和证据齐了，再生成 GoLivePacket。" />
          )}
        </Panel>
        <Panel title="HANDOVER TRIAD" kicker="CUSTOMER OWNS IT">
          <ul className="checklist">
            <li>
              Runbook 实测
              {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : '（未验证）'}
            </li>
            <li className={readiness.client_approved ? 'is-ok' : ''}>
              客户 owner 签字（{goLiveLabel(readiness.go_live_state)}）
            </li>
            <li>
              培训 / 独立操作
              {validEvidence.some((e) => e.kind === 'training') ? '（已关联，未验证）' : '（未验证）'}
            </li>
            <li>回滚演练</li>
          </ul>
        </Panel>
      </div>
    </div>
  )
}

// ================================================================ TASK-114：管理页（第一片）

/** 邀请状态展示（只读派生；不改变内核状态机）。 */
function inviteState(row: InviteMeta): string {
  if (row.revoked_at) return '已撤销'
  if (row.used_at) return '已使用'
  if (row.expires_at) {
    const expires = new Date(row.expires_at).getTime()
    if (Number.isFinite(expires) && expires <= Date.now()) return '已过期'
  }
  return '未使用'
}

/**
 * 管理（ADMIN）页：Release 预览/显式发布、客户邀请、证据可见性。
 *
 * 安全约定（TASK-114）：
 * - 一次性邀请链接只存在本组件状态（内存），不写 localStorage / sessionStorage / cookie / URL / console；
 *   刷新列表、撤销、切换项目（组件重挂）即清空；绝不自动发布、绝不自动接受邀请或自动改可见性；
 * - 所有写操作进入后端既有 X-Console-Token 闸，错误只显示安全 code/message。
 */
function AdminView({
  engagementId,
  detail,
  onChanged,
}: {
  engagementId: string
  detail: EngagementDetail
  onChanged: () => void
}) {
  const [preview, setPreview] = useState<ReleasePreview | null>(null)
  const [previewErr, setPreviewErr] = useState('')
  const [previewBusy, setPreviewBusy] = useState(false)
  const [publishBusy, setPublishBusy] = useState(false)
  const [publishMsg, setPublishMsg] = useState('')
  const [publishErr, setPublishErr] = useState('')

  const [invites, setInvites] = useState<InviteMeta[]>([])
  const [invitesBusy, setInvitesBusy] = useState(false)
  const [invitesErr, setInvitesErr] = useState('')
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [role, setRole] = useState<'client_reviewer' | 'client_approver'>('client_reviewer')
  const [approvalRole, setApprovalRole] = useState<'' | 'business' | 'risk'>('')
  const [ttlHours, setTtlHours] = useState('24')
  const [issueBusy, setIssueBusy] = useState(false)
  const [issueErr, setIssueErr] = useState('')
  // 一次性邀请链接：只放组件内存，不持久化
  const [issued, setIssued] = useState<InviteIssueResponse | null>(null)
  const [revokeBusy, setRevokeBusy] = useState('')
  const [revokeErr, setRevokeErr] = useState('')

  const [evidenceBusy, setEvidenceBusy] = useState('')
  const [evidenceErr, setEvidenceErr] = useState('')
  const [evidenceMsg, setEvidenceMsg] = useState('')

  const loadPreview = () => {
    setPreviewBusy(true)
    setPreviewErr('')
    previewRelease(engagementId)
      .then(setPreview)
      .catch((cause: unknown) => setPreviewErr(errorText(cause)))
      .finally(() => setPreviewBusy(false))
  }

  const loadInvites = (clearIssued = true) => {
    setInvitesBusy(true)
    setInvitesErr('')
    listInvites(engagementId)
      .then((rows) => {
        setInvites(rows)
        // 列表刷新后清空本地上一次一次性邀请链接（只显示一次）；签发后的自动刷新除外
        if (clearIssued) setIssued(null)
      })
      .catch((cause: unknown) => setInvitesErr(errorText(cause)))
      .finally(() => setInvitesBusy(false))
  }

  // 进入管理页只做只读加载（预览 + 邀请列表）；绝不自动发布
  useEffect(() => {
    loadPreview()
    loadInvites()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engagementId])

  const blockers = preview?.publish_blockers ?? []

  const onPublish = () => {
    if (publishBusy) return
    const ok = window.confirm(
      '确认将当前白名单候选发布到客户 Portal？发布后将生成不可变快照并更新客户当前版本。',
    )
    if (!ok) return
    setPublishBusy(true)
    setPublishErr('')
    setPublishMsg('')
    publishRelease(engagementId)
      .then((res) => {
        setPublishMsg(`已发布：sha=${res.snapshot_sha256.slice(0, 12)}… captured_at=${res.captured_at}`)
        onChanged()
        loadPreview()
      })
      .catch((cause: unknown) => setPublishErr(errorText(cause)))
      .finally(() => setPublishBusy(false))
  }

  const onIssue = (event: React.FormEvent) => {
    event.preventDefault()
    if (issueBusy) return
    const ttl = Number(ttlHours)
    if (!Number.isFinite(ttl) || ttl <= 0) {
      setIssueErr('ttl_hours 必须大于 0')
      return
    }
    setIssueBusy(true)
    setIssueErr('')
    setIssued(null)
    issueInvite(engagementId, {
      email: email.trim(),
      name: name.trim(),
      role,
      approval_role: role === 'client_reviewer' ? '' : approvalRole,
      ttl_hours: ttl,
    })
      .then((res) => {
        setIssued(res)
        setEmail('')
        setName('')
        loadInvites(false)
      })
      .catch((cause: unknown) => setIssueErr(errorText(cause)))
      .finally(() => setIssueBusy(false))
  }

  const onRevoke = (inviteId: string) => {
    if (revokeBusy) return
    if (!window.confirm('确认撤销该邀请？其未撤销会话也会一并撤销。')) return
    setRevokeBusy(inviteId)
    setRevokeErr('')
    revokeInvite(engagementId, inviteId)
      .then(() => loadInvites())
      .catch((cause: unknown) => setRevokeErr(errorText(cause)))
      .finally(() => setRevokeBusy(''))
  }

  const onSetVisibility = (evidenceId: string, visibility: 'client' | 'internal') => {
    if (evidenceBusy) return
    setEvidenceBusy(evidenceId)
    setEvidenceErr('')
    setEvidenceMsg('')
    setEvidenceVisibility(engagementId, evidenceId, visibility)
      .then((res) => {
        setEvidenceMsg(
          `证据 ${res.evidence.evidence_id} 可见性已改为 ${res.evidence.visibility}（仅候选；需到 Release 显式发布才进入客户 Portal 当前版本）`,
        )
        onChanged()
        loadPreview()
      })
      .catch((cause: unknown) => setEvidenceErr(errorText(cause)))
      .finally(() => setEvidenceBusy(''))
  }

  return (
    <div className="admin-grid">
      <Panel
        title="RELEASE"
        kicker="PUBLISH TO CLIENT PORTAL"
        action={
          <button className="ghost-btn" type="button" onClick={loadPreview} disabled={previewBusy}>
            {previewBusy ? '读取中…' : '刷新预览'}
          </button>
        }
      >
        <p className="admin-hint">
          预览只读：比较当前已发布版本与白名单候选；发布必须显式点击并确认。操作仅内部 Console 有权限。
        </p>
        {previewErr && <p className="admin-error">预览失败：{previewErr}</p>}
        {preview && (
          <>
            <ul className="packet-list">
              <li>
                <span>当前已发布 sha</span>
                <b>{preview.published ? preview.published.snapshot_sha256.slice(0, 12) + '…' : '（尚未发布）'}</b>
              </li>
              {preview.published && (
                <>
                  <li><span>发布时间</span><b>{preview.published.published_at || '—'}</b></li>
                  <li><span>发布人</span><b>{preview.published.published_by || '—'}</b></li>
                </>
              )}
              <li><span>候选 sha</span><b>{preview.candidate_sha256.slice(0, 12)}…</b></li>
              <li><span>是否有变化</span><b>{preview.changed ? '是（可发布新版本）' : '否（与当前发布一致）'}</b></li>
            </ul>
            {blockers.length > 0 && (
              <div className="warning">
                发布阻塞项（需先补齐，发布将被后端拒绝）：
                <ul className="admin-blockers">
                  {blockers.map((item) => <li key={item}>{item}</li>)}
                </ul>
              </div>
            )}
          </>
        )}
        <div className="admin-actions">
          <button
            className="admin-btn admin-btn--primary"
            type="button"
            onClick={onPublish}
            disabled={publishBusy || (preview !== null && blockers.length > 0)}
          >
            {publishBusy ? '发布中…' : '发布到客户 Portal'}
          </button>
        </div>
        {publishMsg && <p className="admin-ok">{publishMsg}</p>}
        {publishErr && <p className="admin-error">发布失败：{publishErr}</p>}
      </Panel>

      <Panel
        title="INVITATIONS"
        kicker="ONE-TIME CLIENT INVITE"
        action={
          <button className="ghost-btn" type="button" onClick={() => loadInvites()} disabled={invitesBusy}>
            {invitesBusy ? '读取中…' : '刷新列表'}
          </button>
        }
      >
        <form className="admin-form" onSubmit={onIssue}>
          <label>
            <span>EMAIL</span>
            <input
              type="text"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="client@example.com"
              autoComplete="off"
            />
          </label>
          <label>
            <span>NAME</span>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="客户联系人"
              autoComplete="off"
            />
          </label>
          <label>
            <span>ROLE</span>
            <select
              value={role}
              onChange={(e) => {
                const next = e.target.value as 'client_reviewer' | 'client_approver'
                setRole(next)
                if (next === 'client_reviewer') setApprovalRole('')
              }}
            >
              <option value="client_reviewer">client_reviewer（只评论）</option>
              <option value="client_approver">client_approver（可批准）</option>
            </select>
          </label>
          <label>
            <span>APPROVAL_ROLE</span>
            <select
              value={approvalRole}
              onChange={(e) => setApprovalRole(e.target.value as '' | 'business' | 'risk')}
              disabled={role === 'client_reviewer'}
            >
              <option value="">（无）</option>
              <option value="business">business</option>
              <option value="risk">risk</option>
            </select>
          </label>
          <label>
            <span>TTL_HOURS</span>
            <input
              type="number"
              min="1"
              value={ttlHours}
              onChange={(e) => setTtlHours(e.target.value)}
            />
          </label>
          <button className="admin-btn admin-btn--primary" type="submit" disabled={issueBusy}>
            {issueBusy ? '签发中…' : '签发邀请'}
          </button>
        </form>
        {issueErr && <p className="admin-error">签发失败：{issueErr}</p>}
        {issued && (
          <div className="admin-once" role="status">
            <strong>一次性邀请链接（仅本次显示）</strong>
            <p className="admin-hint">
              只显示一次，刷新/切走后不再显示，请立即发送；不要写入仓库/日志/聊天。
              链接只在当前页面内存中，未写入 localStorage / cookie / URL。
            </p>
            <textarea readOnly rows={3} value={issued.invite_url} aria-label="一次性邀请链接" />
            <small>
              {issued.email} · {issued.role}
              {issued.approval_role ? ` / ${issued.approval_role}` : ''} · 过期 {issued.expires_at}
            </small>
          </div>
        )}
        {revokeErr && <p className="admin-error">撤销失败：{revokeErr}</p>}
        {invitesErr && <p className="admin-error">读取邀请失败：{invitesErr}</p>}
        {invites.length > 0 ? (
          <div className="admin-table">
            {invites.map((row) => {
              const state = inviteState(row)
              const canRevoke = !row.revoked_at && !row.used_at
              return (
                <div className="admin-row" key={row.invite_id}>
                  <div className="admin-row__main">
                    <b>{row.email}</b>
                    <small>
                      {row.name} · {row.role}
                      {row.approval_role ? ` / ${row.approval_role}` : ''} · {state} · 过期 {row.expires_at || '—'}
                    </small>
                    <code>{row.invite_id}</code>
                  </div>
                  <button
                    className="admin-btn"
                    type="button"
                    disabled={!canRevoke || revokeBusy === row.invite_id}
                    onClick={() => onRevoke(row.invite_id)}
                  >
                    {revokeBusy === row.invite_id ? '撤销中…' : '撤销'}
                  </button>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="note">还没有邀请记录。</p>
        )}
      </Panel>

      <Panel title="EVIDENCE VISIBILITY" kicker="CANDIDATE ONLY · NOT PUBLISHED">
        <p className="admin-hint">
          仅修改候选，需到 Release 显式发布才会进入客户 Portal 当前版本；本操作不会自动发布。
          失效证据不可切换（按钮禁用）。
        </p>
        {evidenceErr && <p className="admin-error">切换失败：{evidenceErr}</p>}
        {evidenceMsg && <p className="admin-ok">{evidenceMsg}</p>}
        {detail.evidence.length > 0 ? (
          <div className="admin-table">
            {detail.evidence.map((item) => {
              const vis = item.visibility ?? 'internal'
              const invalid = Boolean(item.invalidated_by)
              const busy = evidenceBusy === item.evidence_id
              return (
                <div className="admin-row" key={item.evidence_id}>
                  <div className="admin-row__main">
                    <b>{item.kind.toUpperCase()} · {item.evidence_id}</b>
                    <small>
                      可见性：{vis} {invalid ? '· 已失效' : ''} · AC {item.ac_ids.join(' / ')}
                    </small>
                  </div>
                  <div className="admin-row__actions">
                    <button
                      className={`admin-btn ${vis === 'internal' ? 'is-active' : ''}`}
                      type="button"
                      disabled={invalid || busy || vis === 'internal'}
                      onClick={() => onSetVisibility(item.evidence_id, 'internal')}
                    >
                      设为 internal
                    </button>
                    <button
                      className={`admin-btn ${vis === 'client' ? 'is-active' : ''}`}
                      type="button"
                      disabled={invalid || busy || vis === 'client'}
                      onClick={() => onSetVisibility(item.evidence_id, 'client')}
                    >
                      设为 client
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="note">还没有证据。</p>
        )}
      </Panel>
    </div>
  )
}

export default App
