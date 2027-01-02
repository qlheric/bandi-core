import type React from 'react'
import { ApiError } from '../api/core'
import type {
  DataLevel,
  Gates,
  GateStatus,
  GateSummary,
  LifecycleProjection,
  Readiness,
} from '../types'

export const BLOCKER_LABELS: Record<string, string> = {
  discovery_gate_blocked: '发现阶段门禁未通过',
  ard_missing: '未建需求契约（ARD）',
  ard_not_locked: '需求契约未锁定',
  ac_uncovered: '存在未覆盖验收标准',
  ard_revision_ahead_of_published: '需求契约已修订未重新发布',
  packet_missing: '缺少上线交付包',
  release_unpublished: '未发布客户版本',
  client_ac_rejected: '客户门户已驳回验收标准',
  client_signoff_pending: '等待客户业务/风控双签',
  emergency_post_review_overdue: '紧急变更 24 小时复盘已逾期',
  shadow_gate_unmet: '影子运行硬门未通过',
  capability_gate_blocked: '岗位能力门禁未通过',
  handover_gate_unmet: '交接恢复演练未通过',
  operate_config_incomplete: '运营监控/回归底线未就位',
  operating_profile_corrupt: '双视角配置文件损坏',
  vendor_governance_corrupt: '供应商治理账本损坏',
  vendor_receipt_corrupt: '外部回执字节完整性篡改或损坏',
  vendor_benchmark_missing: '缺少已登记买方冻结评测基准',
  vendor_submission_missing: '缺少已登记外部供应商提交',
  vendor_verdict_rejected: '外部评测回执触发红线一票否决',
  vendor_admission_pending: '等待独立复核人完成供应商绿灯准入',
}

/** 兼容带对象后缀的阻塞码（如 emergency_post_review_overdue:CR-001）前缀匹配与人话渲染。 */
export function blockerBaseCode(code: string): string {
  const idx = code.indexOf(':')
  return idx >= 0 ? code.slice(0, idx) : code
}

export function blockerLabel(code: string): string {
  if (BLOCKER_LABELS[code]) return `${BLOCKER_LABELS[code]}（${code}）`
  const idx = code.indexOf(':')
  if (idx > 0) {
    const base = code.slice(0, idx)
    const target = code.slice(idx + 1)
    if (BLOCKER_LABELS[base]) return `${BLOCKER_LABELS[base]}（${target}）`
  }
  return code
}

export function dataTone(level: DataLevel) {
  return level === 'L1' ? 'safe' : level === 'L2' ? 'warn' : 'danger'
}

/** 当前内部阶段短码（未知 index=-1 时给 '—'） */
export function internalShort(lifecycle: LifecycleProjection) {
  return lifecycle.internal_phase?.short ?? '—'
}

/** 当前内部阶段标签（未知 index=-1 时给未知提示） */
export function internalLabel(lifecycle: LifecycleProjection) {
  return lifecycle.internal_phase?.label ?? '阶段未知'
}

// TASK-073 / TASK-088：客户签认唯一权威 = readiness（Portal 当前发布上的 AC 全批 + Go-Live 双签）。
export function effectivePacketStatus(raw: string | undefined, readiness: Readiness) {
  if (!raw) return 'missing'
  if (readiness.client_approved) return 'signed'
  return raw === 'draft' ? 'draft' : 'ready'
}

export const GO_LIVE_LABEL: Record<string, string> = {
  unpublished: '未发布客户版本',
  pending_business: '待业务签',
  pending_risk: '待风险签',
  approved: '客户双签完成',
  rejected: '客户已拒绝',
  outdated: '版本已过期',
}

export function goLiveLabel(state: string) {
  return GO_LIVE_LABEL[state] ?? state
}

// TASK-103：三个派生门禁（Discovery Brief / 岗位能力矩阵 / 交接恢复演练）。
// 唯一口径：ready === true 且 status === 'ready' 才算 READY；
// 绝不把 present（有文件）/ latest_version（有版本号）当作通过依据。
export type GateKey = 'discovery' | 'capability' | 'handover'
export type GatePhase = 'none' | GateStatus

export const EMPTY_GATES: Gates = { discovery: null, capability: null, handover: null }

/** 门禁展示态：null → none（未开始）；只有 ready+ready 才 ready；其余一律 fail-closed */
export function gatePhase(gate: GateSummary | null): GatePhase {
  if (!gate) return 'none'
  if (gate.status === 'ready' && gate.ready === true) return 'ready'
  if (gate.status === 'corrupt') return 'corrupt'
  return 'blocked'
}

export const GATE_PHASE_TEXT: Record<GatePhase, string> = {
  none: '未开始',
  ready: '已通过',
  blocked: '受阻',
  corrupt: '损坏',
}

/** 列表项样式：只有明确 ready 才 is-ok；blocked/corrupt 单独着色；null 保持普通项 */
export function gateItemClass(gate: GateSummary | null) {
  const phase = gatePhase(gate)
  if (phase === 'ready') return 'is-ok'
  if (phase === 'corrupt') return 'is-corrupt'
  if (phase === 'blocked') return 'is-blocked'
  return ''
}

/** 门禁摘要里的可选计数（只是补充信息，不参与 ready 判定） */
export function gateMetrics(key: GateKey, gates: Gates): string[] {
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
export function pendingGateLabels(gates: Gates | undefined): string[] {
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

export function formatTime(date: Date) {
  return date.toLocaleTimeString('zh-CN', { hour12: false })
}

/** TASK-114：把 API 错误安全地格式化为 `code: message`（不打印原始响应体）。 */
export function errorText(cause: unknown): string {
  if (cause instanceof ApiError) {
    return cause.code ? `${cause.code}: ${cause.message}` : cause.message
  }
  return cause instanceof Error ? cause.message : '操作失败'
}

export function Metric({
  label,
  value,
  hint,
  tone = 'cyan',
}: {
  label: string
  value: React.ReactNode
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

export function StageTrack({ lifecycle }: { lifecycle: LifecycleProjection }) {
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

export function DataBadge({ level }: { level: DataLevel }) {
  return <span className={`data-badge data-badge--${dataTone(level)}`}>{level}</span>
}

export function Progress({ covered, total }: { covered: number; total: number }) {
  const ratio = total ? Math.max(0, Math.min(1, covered / total)) : 0
  return (
    <div className="progress">
      <div className="progress__bar">
        <span style={{ transform: `scaleX(${ratio})` }} />
      </div>
      <span className="progress__text">
        {covered}/{total} AC
      </span>
    </div>
  )
}

export function Panel({
  id,
  testId,
  title,
  kicker,
  children,
  className = '',
  action,
}: {
  id?: string
  testId?: string
  title: string
  kicker: string
  children: React.ReactNode
  className?: string
  action?: React.ReactNode
}) {
  return (
    <section id={id} data-testid={testId} className={`panel ${className}`}>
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

export function EmptyState({ title, body }: { title: string; body: string }) {
  return (
    <div className="empty">
      <span className="empty__mark">∅</span>
      <strong>{title}</strong>
      <p>{body}</p>
    </div>
  )
}

/** 门禁行——未开始 / 已通过 / 受阻 / 损坏，阻塞原因不隐藏 */
export function GateRow({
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
    <div className={`gate-item gate-item--${phase}`} data-gate-phase={phase} data-gate-label={label}>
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
