// Client Portal 主界面：四页（Overview / Requirements / Evidence / Requests & Approvals）。
//
// 使用说明：
// - FDE 发出的邀请链接形如 /portal/?token=<raw>；页面加载时先把 token 从地址栏抹掉，再 POST 兑换。
// - 无 token 时 GET /api/portal/session 判断是否已有会话；401 显示“邀请链接无效/已过期”。
// - 导航用 location.hash（#overview 等），不引入 router 依赖。
// - 所有写操作完成后重新拉取 /api/portal/engagement，界面只展示后端返回的客户可见数据。
// - TASK-113：Go-Live 批准前需邮箱 OTP（view.smtp_ready=true 时：申请验证码 → 用户手动输入 → 批准）；
//   challenge_id / OTP code 只存在 GoLiveZone 组件内存，绝不写 localStorage / sessionStorage / cookie / URL / console。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import * as api from './api'
import type {
  AcStatus,
  ApprovalView,
  ChangeRequest,
  CrDraft,
  Decision,
  EngagementView,
  Evidence,
  PageKey,
  PortalUpload,
  SessionView,
} from './types'

// ---------------------------------------------------------------- 常量 / 文案

const PAGES: Array<{ key: PageKey; label: string; code: string }> = [
  { key: 'overview', label: 'Overview', code: '01' },
  { key: 'requirements', label: 'Requirements', code: '02' },
  { key: 'evidence', label: 'Evidence', code: '03' },
  { key: 'requests', label: 'Requests & Approvals', code: '04' },
]

// TASK-089 / D-043：客户交付阶段条只消费后端 lifecycle 投影的客户四步
// （view.lifecycle.customer_steps / customer_index）；旧七段 STAGES 已移除。

const AC_STATE: Record<string, string> = {
  pending: '待批准',
  approved: '已批准',
  rejected: '已驳回',
  outdated: '内容已更新 · 需重审',
}

const GO_LIVE_STATE: Record<string, string> = {
  pending_business: '等待业务批准',
  pending_risk: '等待风险批准',
  approved: '已批准上线',
  rejected: '已驳回',
  outdated: '快照已过期',
}

const CR_STATUS: Record<string, string> = {
  requested: '已提交 · 待 FDE 评估',
  pending_approval: '待客户批准',
  approved: '已批准',
  rejected: '已驳回',
}

const RISK_TIER: Record<string, string> = {
  '': '未评估',
  standard: '标准（预授权）',
  normal: '普通',
  high: '高（业务→风险双签）',
  emergency: '紧急',
}

const UPLOAD_STATUS: Record<string, string> = {
  received: '已接收',
  scanning: '扫描中',
  clean: '扫描通过',
  rejected: '扫描拒绝',
  failed: '扫描失败 · 未放行',
}

// TASK-113：Go-Live OTP 通道是否就绪由后端顶层 EngagementView.smtp_ready 决定
// （缺失时 Boolean(undefined) => false，安全降级 fail-closed）；不再使用前端常量硬编码开关。

// ---------------------------------------------------------------- 小工具

function roleLabel(role: string): string {
  if (role === 'client_approver') return 'Approver'
  if (role === 'client_reviewer') return 'Reviewer'
  return role || '—'
}

function approvalRoleLabel(r: string): string {
  if (r === 'business') return '业务批准人'
  if (r === 'risk') return '风险批准人'
  return ''
}

function shortSha(sha?: string): string {
  return sha ? sha.slice(0, 12) : '—'
}

function fmtTime(iso?: string): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function fmtBytes(n: number): string {
  if (!Number.isFinite(n)) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}

/** 把错误统一成界面文案：code + message（snapshot_stale 等给可操作提示） */
function errorText(err: unknown): string {
  if (err instanceof api.PortalApiError) {
    if (err.code === 'snapshot_stale') return '内容已更新，请刷新后重新审阅（snapshot_stale）'
    if (err.code === 'csrf_failed') return '写操作凭证缺失或失效，请重新打开 FDE 发送的邀请链接（csrf_failed）'
    if (err.code === 'unauthenticated') return '会话已失效，请重新打开 FDE 发送的邀请链接（unauthenticated）'
    if (err.code === 'smtp_send_failed') return '验证码邮件发送失败，请稍后重试（smtp_send_failed）'
    if (err.code === 'smtp_not_configured') return 'OTP 通道未配置，暂不能在线完成 Go-Live 批准（smtp_not_configured）'
    return `${err.message}（${err.code}）`
  }
  return '发生未知错误'
}

function readPage(): PageKey {
  const raw = window.location.hash.replace(/^#\/?/, '')
  return (PAGES.find((p) => p.key === raw)?.key) || 'overview'
}

/** 有效证据：未显式作废的 */
function isValidEvidence(e: Evidence): boolean {
  return !e.invalidated_by
}

// ---------------------------------------------------------------- 启动状态

type Boot =
  | { phase: 'loading' }
  | { phase: 'denied'; message: string }
  | { phase: 'ready'; session: SessionView }
  | { phase: 'logged_out' }

const DENIED_MESSAGE = '邀请链接无效/已过期，请联系 FDE 重发'

// 邀请 token 只能兑换一次：模块级标记防止 StrictMode 开发态重复执行 effect 时二次兑换
let redeemStarted = false

/** 读取并立即从地址栏移除 ?token=（保留 hash），返回 token（可能为空） */
function takeInviteToken(): string {
  const url = new URL(window.location.href)
  const token = url.searchParams.get('token') || ''
  if (url.searchParams.has('token')) {
    url.searchParams.delete('token')
    const query = url.searchParams.toString()
    window.history.replaceState(null, '', url.pathname + (query ? `?${query}` : '') + url.hash)
  }
  return token
}

// ================================================================ App

export default function App() {
  const [boot, setBoot] = useState<Boot>({ phase: 'loading' })
  const [page, setPage] = useState<PageKey>(readPage)

  // 启动：有 token 走兑换；否则查现有会话
  useEffect(() => {
    if (redeemStarted) return
    redeemStarted = true
    const token = takeInviteToken()
    const run = async () => {
      try {
        if (token) {
          const res = await api.redeem(token)
          setBoot({ phase: 'ready', session: res.session })
        } else {
          const res = await api.getSession()
          setBoot({ phase: 'ready', session: res.session })
        }
      } catch (err) {
        if (err instanceof api.PortalApiError && err.status === 0) {
          setBoot({ phase: 'denied', message: errorText(err) })
        } else {
          setBoot({ phase: 'denied', message: DENIED_MESSAGE })
        }
      }
    }
    void run()
  }, [])

  // hash 导航
  useEffect(() => {
    const onHash = () => setPage(readPage())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  // TASK-075：只有服务端确认撤销（api.logout 成功 resolve）才进入 logged_out；
  // 失败时把错误抛给 Portal，由其在侧栏展示真实原因，不假装“已安全退出”。
  const onLogout = useCallback(async () => {
    await api.logout()
    setBoot({ phase: 'logged_out' })
  }, [])

  if (boot.phase === 'loading') {
    return <Splash title="CONNECTING" text="正在验证访问凭证…" />
  }
  if (boot.phase === 'denied') {
    return <Splash title="ACCESS DENIED" text={boot.message} tone="bad" />
  }
  if (boot.phase === 'logged_out') {
    return <Splash title="SESSION CLOSED" text="已安全退出。如需再次访问，请使用 FDE 发送的邀请链接。" />
  }
  return <Portal session={boot.session} page={page} onLogout={onLogout} />
}

function Splash({ title, text, tone }: { title: string; text: string; tone?: 'bad' }) {
  return (
    <main className="splash">
      <div className={`splash-card ${tone === 'bad' ? 'is-bad' : ''}`}>
        <div className="brand-mark">BANDI // CLIENT PORTAL</div>
        <h1>{title}</h1>
        <p>{text}</p>
      </div>
    </main>
  )
}

// ================================================================ 已登录外壳

function Portal({ session, page, onLogout }: { session: SessionView; page: PageKey; onLogout: () => Promise<void> }) {
  const [view, setView] = useState<EngagementView | null>(null)
  const [logoutBusy, setLogoutBusy] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const [loadError, setLoadError] = useState('')
  const [loading, setLoading] = useState(true)
  const [flash, setFlash] = useState<{ kind: 'ok' | 'bad'; text: string } | null>(null)
  const flashTimer = useRef<number | undefined>(undefined)

  const reload = useCallback(async () => {
    setLoading(true)
    try {
      const v = await api.getEngagement()
      setView(v)
      setLoadError('')
    } catch (err) {
      setLoadError(errorText(err))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  const notify = useCallback((kind: 'ok' | 'bad', text: string) => {
    setFlash({ kind, text })
    window.clearTimeout(flashTimer.current)
    flashTimer.current = window.setTimeout(() => setFlash(null), 6000)
  }, [])

  /** 执行一次写操作：成功提示 + 刷新；失败如实展示 error.code/message */
  const act = useCallback(async (fn: () => Promise<unknown>, okText: string): Promise<boolean> => {
    try {
      await fn()
      notify('ok', okText)
      await reload()
      return true
    } catch (err) {
      notify('bad', errorText(err))
      if (err instanceof api.PortalApiError && err.code === 'snapshot_stale') await reload()
      return false
    }
  }, [notify, reload])

  /** 退出：成功后 App 切到 logged_out（本组件随之卸载）；失败保持登录界面并显示真实错误 */
  const doLogout = useCallback(async () => {
    setLogoutBusy(true)
    setLogoutError('')
    try {
      await onLogout()
    } catch (err) {
      setLogoutError(errorText(err))
      setLogoutBusy(false)
    }
  }, [onLogout])

  const eng = view?.engagement
  const isApprover = session.role === 'client_approver'

  return (
    <div className="shell">
      <aside className="rail">
        <div className="brand-mark">BANDI // CLIENT PORTAL</div>
        <div className="rail-id">
          <div className="rail-customer">{eng?.customer || '—'}</div>
          <div className="rail-title">{eng?.title || '项目加载中'}</div>
          <div className="rail-badges">
            <span className="badge badge-level" title="数据等级">DATA {eng?.data_level || '—'}</span>
            <span className={`badge ${isApprover ? 'badge-approver' : 'badge-reviewer'}`}>{roleLabel(session.role)}</span>
            {session.approval_role && <span className="badge badge-step">{approvalRoleLabel(session.approval_role)}</span>}
          </div>
        </div>
        <nav className="rail-nav">
          {PAGES.map((p) => (
            <a key={p.key} href={`#${p.key}`} className={page === p.key ? 'is-active' : ''}>
              <span className="nav-code">{p.code}</span>
              <span>{p.label}</span>
            </a>
          ))}
        </nav>
        <div className="rail-user">
          <div className="mono dim">OPERATOR</div>
          <div className="rail-user-name">{session.name || session.email}</div>
          <div className="mono dim small">{session.email}</div>
          <button type="button" className="btn btn-ghost" disabled={logoutBusy} onClick={() => void doLogout()}>
            {logoutBusy ? '退出中…' : '退出'}
          </button>
          {logoutError && <div className="warn small" role="alert">退出失败：{logoutError}</div>}
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div>
            <div className="mono dim small">ENGAGEMENT · {eng?.engagement_id || session.engagement_id}</div>
            <h1 className="page-title">{PAGES.find((p) => p.key === page)?.label}</h1>
          </div>
          <div className="topbar-actions">
            {loading && <span className="pulse mono">SYNC…</span>}
            <button type="button" className="btn btn-ghost" onClick={() => void reload()} disabled={loading}>刷新</button>
          </div>
        </header>

        {flash && <div className={`flash ${flash.kind === 'ok' ? 'is-ok' : 'is-bad'}`} role="status">{flash.text}</div>}

        {loadError && !view && <ErrorPanel text={loadError} onRetry={() => void reload()} />}
        {!view && !loadError && <LoadingPanel />}
        {view && (
          <>
            {loadError && <div className="flash is-bad">{loadError}</div>}
            {page === 'overview' && <OverviewPage view={view} session={session} />}
            {page === 'requirements' && <RequirementsPage view={view} session={session} act={act} />}
            {page === 'evidence' && <EvidencePage view={view} />}
            {page === 'requests' && <RequestsPage view={view} session={session} act={act} notify={notify} reload={reload} />}
          </>
        )}
      </main>
    </div>
  )
}

type Act = (fn: () => Promise<unknown>, okText: string) => Promise<boolean>

// ---------------------------------------------------------------- 通用面板

function Panel({ title, code, children, aside }: { title: string; code?: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>{code && <span className="panel-code">{code}</span>}{title}</h2>
        {aside}
      </header>
      <div className="panel-body">{children}</div>
    </section>
  )
}

function Empty({ text }: { text: string }) {
  return <div className="empty mono">{text}</div>
}

function LoadingPanel() {
  return <div className="panel loading-panel"><span className="pulse mono">LOADING ENGAGEMENT DATA…</span></div>
}

function ErrorPanel({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <div className="panel error-panel">
      <p>{text}</p>
      <button type="button" className="btn" onClick={onRetry}>重试</button>
    </div>
  )
}

function StateChip({ state, label }: { state: string; label?: string }) {
  return <span className={`chip chip-${state || 'none'}`}>{label || state || '—'}</span>
}

function Metric({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="metric">
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
      {sub && <div className="metric-sub">{sub}</div>}
    </div>
  )
}

function ApprovalLine({ a }: { a: ApprovalView | null }) {
  if (!a) return <span className="dim">尚无决定</span>
  return (
    <span>
      <StateChip state={a.decision} label={a.decision === 'approved' ? '批准' : '驳回'} />{' '}
      <span className="mono small">{a.approver} · {fmtTime(a.at)}</span>
    </span>
  )
}

// ---------------------------------------------------------------- 派生数据

interface Derived {
  acIds: string[]
  covered: number
  validEvidence: number
  pendingAc: string[]
  pendingCr: ChangeRequest[]
}

function derive(view: EngagementView): Derived {
  const acIds = view.acceptance.map((a) => a.ac_id).filter(Boolean)
  const valid = view.evidence.filter(isValidEvidence)
  const coveredSet = new Set<string>()
  for (const e of valid) for (const id of e.ac_ids || []) coveredSet.add(id)
  const statuses = view.approvals?.ac_statuses || {}
  return {
    acIds,
    covered: acIds.filter((id) => coveredSet.has(id)).length,
    validEvidence: valid.length,
    pendingAc: acIds.filter((id) => {
      const s = statuses[id]?.state || 'pending'
      return s === 'pending' || s === 'outdated'
    }),
    pendingCr: view.change_requests.filter((c) => c.status === 'pending_approval'),
  }
}

function nextStep(view: EngagementView, session: SessionView, d: Derived): string {
  const isApprover = session.role === 'client_approver'
  const gl = view.approvals?.go_live
  if (!view.ard) return '等待 FDE 发布需求文档（ARD）'
  if (d.pendingAc.length > 0) {
    return isApprover ? `审阅并决定 ${d.pendingAc.length} 条验收标准（AC）` : `审阅 ${d.pendingAc.length} 条待批准的验收标准，可通过变更请求提出意见`
  }
  if (isApprover && d.pendingCr.length > 0) return `决定 ${d.pendingCr.length} 个待批准的变更请求`
  if (gl?.state === 'pending_business') {
    return session.approval_role === 'business' ? '完成 Go-Live 业务批准（需邮箱 OTP）' : '等待业务批准人完成 Go-Live 批准'
  }
  if (gl?.state === 'pending_risk') {
    return session.approval_role === 'risk' ? '完成 Go-Live 风险批准（需邮箱 OTP）' : '等待风险批准人完成 Go-Live 批准'
  }
  if (gl?.state === 'approved') return 'Go-Live 已双签批准，等待 FDE 执行上线'
  if (gl?.state === 'rejected') return 'Go-Live 已被驳回，等待 FDE 处理'
  return '暂无需要你处理的事项'
}

function todos(view: EngagementView, session: SessionView, d: Derived): string[] {
  const out: string[] = []
  const isApprover = session.role === 'client_approver'
  if (isApprover && d.pendingAc.length) out.push(`AC 待决定：${d.pendingAc.join('、')}`)
  if (isApprover && d.pendingCr.length) out.push(`CR 待决定：${d.pendingCr.map((c) => c.title).join('、')}`)
  const failed = view.uploads.filter((u) => u.status === 'failed' || u.status === 'rejected')
  if (failed.length) out.push(`${failed.length} 个上传未通过扫描，请联系 FDE 或改用其它格式重传`)
  if (d.acIds.length && d.covered < d.acIds.length) out.push(`${d.acIds.length - d.covered} 条 AC 尚无有效证据（由 FDE 补充）`)
  return out
}

// ================================================================ 01 Overview

function OverviewPage({ view, session }: { view: EngagementView; session: SessionView }) {
  const d = useMemo(() => derive(view), [view])
  // TASK-089：交付阶段 = 客户四步；未知 index=-1 给空/未知提示不崩
  const steps = view.lifecycle?.customer_steps ?? []
  const stepIdx = view.lifecycle?.customer_index ?? -1
  const gl = view.approvals?.go_live
  const list = todos(view, session, d)

  return (
    <div className="grid">
      <Panel title="交付阶段" code="STG">
        {steps.length ? (
          <ol className="stagebar" style={{ gridTemplateColumns: `repeat(${steps.length}, minmax(0, 1fr))` }}>
            {steps.map((s, i) => (
              <li key={s.key} className={i < stepIdx ? 'is-done' : i === stepIdx ? 'is-current' : ''}>
                <span className="stage-dot" />
                <span className="stage-label">{s.label}</span>
                <span className="mono small dim">{s.short}</span>
              </li>
            ))}
          </ol>
        ) : (
          <Empty text="交付阶段未知" />
        )}
        {stepIdx < 0 && <Empty text="交付阶段未知：当前步骤未映射" />}
      </Panel>

      <Panel title="当前下一步" code="NXT">
        <div className="next-step">{nextStep(view, session, d)}</div>
      </Panel>

      <div className="metrics">
        <Metric label="AC 覆盖" value={`${d.covered}/${d.acIds.length}`} sub="有有效证据的验收标准" />
        <Metric label="有效证据" value={d.validEvidence} sub="客户可见且未作废" />
        <Metric label="待批 AC" value={d.pendingAc.length} sub="待批准 / 需重审" />
        <Metric label="进行中 CR" value={view.change_requests.filter((c) => c.status !== 'approved' && c.status !== 'rejected').length} sub="变更请求" />
      </div>

      <Panel title="Go-Live 批准" code="GOL" aside={gl && <StateChip state={gl.state} label={GO_LIVE_STATE[gl.state] || gl.state} />}>
        {gl ? <GoLiveSteps gl={gl} /> : <Empty text="暂无 Go-Live 信息" />}
      </Panel>

      <Panel title="待办提示" code="TODO">
        {list.length ? (
          <ul className="todo">{list.map((t) => <li key={t}>{t}</li>)}</ul>
        ) : (
          <Empty text="没有待办事项" />
        )}
      </Panel>
    </div>
  )
}

function GoLiveSteps({ gl }: { gl: EngagementView['approvals']['go_live'] }) {
  return (
    <div className="gl-steps">
      <div className={`gl-step ${gl.business ? `is-${gl.business.decision}` : ''}`}>
        <div className="mono small dim">STEP 1 · BUSINESS</div>
        <div className="gl-step-title">业务批准</div>
        <ApprovalLine a={gl.business} />
      </div>
      <div className="gl-arrow mono">──▶</div>
      <div className={`gl-step ${gl.risk ? `is-${gl.risk.decision}` : ''}`}>
        <div className="mono small dim">STEP 2 · RISK</div>
        <div className="gl-step-title">风险批准</div>
        <ApprovalLine a={gl.risk} />
      </div>
      <div className="gl-meta mono small dim">
        快照 {shortSha(gl.snapshot_sha256)}{gl.current ? '' : ' · 已过期'}
      </div>
    </div>
  )
}

// ================================================================ 02 Requirements

function RequirementsPage({ view, session, act }: { view: EngagementView; session: SessionView; act: Act }) {
  const ard = view.ard
  const isApprover = session.role === 'client_approver'
  const statuses = view.approvals?.ac_statuses || {}

  if (!ard) {
    return <Panel title="需求文档（ARD）" code="ARD"><Empty text="FDE 尚未发布需求文档" /></Panel>
  }

  return (
    <div className="grid">
      <Panel title={`需求文档 ARD v${ard.version}`} code="ARD" aside={<StateChip state={ard.status} />}>
        <dl className="ard">
          <dt>问题</dt><dd>{ard.problem || '—'}</dd>
          <dt>范围</dt><dd>{ard.scope || '—'}</dd>
          <dt>非目标</dt>
          <dd>{ard.non_goals?.length ? <ul>{ard.non_goals.map((g) => <li key={g}>{g}</li>)}</ul> : '—'}</dd>
          <dt>假设</dt>
          <dd>
            {ard.assumptions?.length ? (
              <ul>
                {ard.assumptions.map((a, i) => (
                  <li key={i}>
                    {Object.entries(a).map(([k, v]) => (
                      <span key={k} className="kv"><span className="mono dim">{k}</span> {String(v)}</span>
                    ))}
                  </li>
                ))}
              </ul>
            ) : '—'}
          </dd>
        </dl>
      </Panel>

      <Panel title="验收标准（AC）" code="AC" aside={<span className="mono small dim">{isApprover ? '你可以批准 / 驳回' : '只读（Reviewer）'}</span>}>
        {view.acceptance.length === 0 ? (
          <Empty text="尚无验收标准" />
        ) : (
          <div className="ac-list">
            {view.acceptance.map((ac) => (
              <AcRow key={ac.ac_id} acId={ac.ac_id} statement={ac.statement} verification={ac.verification}
                status={statuses[ac.ac_id]} canDecide={isApprover} act={act}
                snapshotSha={view.snapshot_sha256} />
            ))}
          </div>
        )}
      </Panel>
    </div>
  )
}

function AcRow({ acId, statement, verification, status, canDecide, act, snapshotSha }: {
  acId: string; statement: string; verification: string; status?: AcStatus; canDecide: boolean; act: Act
  /** 客户当前审阅的版本（EngagementView 顶层 snapshot_sha256）；过期时后端 409，act() 自动刷新 */
  snapshotSha: string
}) {
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const state = status?.state || 'pending'

  const decide = async (decision: Decision) => {
    setBusy(true)
    const ok = await act(() => api.decideAc(acId, snapshotSha, decision, comment.trim()),
      `${acId} 已${decision === 'approved' ? '批准' : '驳回'}`)
    setBusy(false)
    if (ok) setComment('')
  }

  return (
    <div className={`ac-row is-${state}`}>
      <div className="ac-id mono">{acId}</div>
      <div className="ac-main">
        <div className="ac-statement">{statement}</div>
        <div className="mono small dim">验证方式：{verification || '—'}</div>
        <div className="ac-status">
          <StateChip state={state} label={AC_STATE[state] || state} />{' '}
          {status?.latest && <span className="mono small dim">{status.latest.approver} · {fmtTime(status.latest.at)}</span>}
        </div>
      </div>
      {canDecide && (
        <div className="ac-actions">
          <input className="input" placeholder="备注（驳回请写原因）" value={comment}
            onChange={(e) => setComment(e.target.value)} maxLength={2000} />
          <div className="btn-row">
            <button type="button" className="btn btn-ok" disabled={busy} onClick={() => void decide('approved')}>批准</button>
            <button type="button" className="btn btn-bad" disabled={busy} onClick={() => void decide('rejected')}>驳回</button>
          </div>
        </div>
      )}
    </div>
  )
}

// ================================================================ 03 Evidence

function EvidencePage({ view }: { view: EngagementView }) {
  const items = view.evidence
  return (
    <Panel title="客户可见证据" code="EVD" aside={<span className="mono small dim">{items.filter(isValidEvidence).length} 有效 / {items.length} 总计</span>}>
      {items.length === 0 ? (
        <Empty text="暂无客户可见证据" />
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr><th>类型</th><th>引用</th><th>关联 AC</th><th>SHA-256</th><th>状态</th></tr>
            </thead>
            <tbody>
              {items.map((e) => {
                const invalid = !isValidEvidence(e)
                return (
                  <tr key={e.evidence_id} className={invalid ? 'is-invalid' : ''}>
                    <td className="mono">{e.kind}</td>
                    <td className="mono break">{e.ref}</td>
                    <td className="mono">{(e.ac_ids || []).join(', ') || '—'}</td>
                    <td className="mono" title="前 12 位">{shortSha(e.sha256)}</td>
                    <td>{invalid ? <StateChip state="invalidated" label="已作废" /> : <StateChip state="valid" label="有效" />}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  )
}

// ================================================================ 04 Requests & Approvals

function RequestsPage({ view, session, act, notify, reload }: {
  view: EngagementView; session: SessionView; act: Act
  notify: (kind: 'ok' | 'bad', text: string) => void; reload: () => Promise<void>
}) {
  return (
    <div className="grid">
      <ChangeRequestList view={view} session={session} act={act} />
      <ChangeRequestForm view={view} act={act} />
      <UploadZone view={view} notify={notify} reload={reload} />
      <GoLiveZone view={view} session={session} reload={reload} />
    </div>
  )
}

function ChangeRequestList({ view, session, act }: { view: EngagementView; session: SessionView; act: Act }) {
  const items = view.change_requests
  return (
    <Panel title="变更请求（CR）" code="CR" aside={<span className="mono small dim">{items.length} 条</span>}>
      {items.length === 0 ? (
        <Empty text="还没有变更请求" />
      ) : (
        <div className="cr-list">
          {items.map((cr) => <CrCard key={cr.cr_id} cr={cr} session={session} act={act} />)}
        </div>
      )}
    </Panel>
  )
}

function CrCard({ cr, session, act }: { cr: ChangeRequest; session: SessionView; act: Act }) {
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const isApprover = session.role === 'client_approver'
  const ownCr = cr.submitted_by_email === session.email
  const canDecide = isApprover && cr.status === 'pending_approval' && !ownCr

  const decide = async (decision: Decision) => {
    setBusy(true)
    const ok = await act(() => api.decideChangeRequest(cr.cr_id, decision, session.approval_role, comment.trim()),
      `CR「${cr.title}」已${decision === 'approved' ? '批准' : '驳回'}`)
    setBusy(false)
    if (ok) setComment('')
  }

  return (
    <article className={`cr-card is-${cr.status}`}>
      <header className="cr-head">
        <div>
          <div className="cr-title">{cr.title}</div>
          <div className="mono small dim">{cr.cr_id} · 提交于 {fmtTime(cr.created_at)}{ownCr ? ' · 本人提交' : ''}</div>
        </div>
        <StateChip state={cr.status} label={CR_STATUS[cr.status] || cr.status} />
      </header>
      <p className="cr-desc">{cr.description}</p>
      <dl className="cr-meta">
        {cr.rationale && <><dt>理由</dt><dd>{cr.rationale}</dd></>}
        {cr.expected_date && <><dt>期望日期</dt><dd className="mono">{cr.expected_date}</dd></>}
        <dt>影响 AC</dt><dd className="mono">{cr.affected_ac_ids.length ? cr.affected_ac_ids.join(', ') : '—'}</dd>
        <dt>风险分档</dt><dd>{RISK_TIER[cr.risk_tier] ?? cr.risk_tier}</dd>
        {cr.impact_analysis && <><dt>影响评估</dt><dd>{cr.impact_analysis}</dd></>}
      </dl>
      {cr.approvals.length > 0 && (
        <ul className="cr-approvals mono small">
          {cr.approvals.map((a, i) => (
            <li key={i}>
              <StateChip state={a.decision} label={a.decision === 'approved' ? '批准' : '驳回'} /> 步骤 {a.step}
              {a.approval_role ? ` · ${approvalRoleLabel(a.approval_role)}` : ''} · {fmtTime(a.at)}
              {a.comment ? ` · ${a.comment}` : ''}
            </li>
          ))}
        </ul>
      )}
      {canDecide && (
        <div className="cr-actions">
          <input className="input" placeholder="决定备注（可选）" value={comment}
            onChange={(e) => setComment(e.target.value)} maxLength={2000} />
          <div className="btn-row">
            <button type="button" className="btn btn-ok" disabled={busy} onClick={() => void decide('approved')}>
              批准{session.approval_role ? `（${approvalRoleLabel(session.approval_role)}）` : ''}
            </button>
            <button type="button" className="btn btn-bad" disabled={busy} onClick={() => void decide('rejected')}>驳回</button>
          </div>
        </div>
      )}
      {isApprover && cr.status === 'pending_approval' && ownCr && (
        <div className="mono small dim">本人提交的 CR 不能由本人批准</div>
      )}
    </article>
  )
}

const EMPTY_DRAFT: CrDraft = { title: '', description: '', rationale: '', expected_date: '', affected_ac_ids: [] }

function ChangeRequestForm({ view, act }: { view: EngagementView; act: Act }) {
  const [draft, setDraft] = useState<CrDraft>(EMPTY_DRAFT)
  const [busy, setBusy] = useState(false)
  const acIds = view.acceptance.map((a) => a.ac_id).filter(Boolean)

  const toggleAc = (id: string) => {
    setDraft((d) => ({
      ...d,
      affected_ac_ids: d.affected_ac_ids.includes(id) ? d.affected_ac_ids.filter((x) => x !== id) : [...d.affected_ac_ids, id],
    }))
  }

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!draft.title.trim() || !draft.description.trim()) return
    setBusy(true)
    const ok = await act(() => api.submitChangeRequest({
      ...draft, title: draft.title.trim(), description: draft.description.trim(), rationale: draft.rationale.trim(),
    }), '变更请求已提交，等待 FDE 评估')
    setBusy(false)
    if (ok) setDraft(EMPTY_DRAFT)
  }

  return (
    <Panel title="提交变更请求" code="NEW">
      <form className="form" onSubmit={(e) => void onSubmit(e)}>
        <label>
          <span>标题 *</span>
          <input className="input" required maxLength={200} value={draft.title}
            onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
        </label>
        <label>
          <span>描述 *</span>
          <textarea className="input" required rows={4} maxLength={5000} value={draft.description}
            onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
        </label>
        <label>
          <span>理由</span>
          <textarea className="input" rows={2} maxLength={5000} value={draft.rationale}
            onChange={(e) => setDraft({ ...draft, rationale: e.target.value })} />
        </label>
        <label>
          <span>期望日期</span>
          <input className="input" type="date" value={draft.expected_date}
            onChange={(e) => setDraft({ ...draft, expected_date: e.target.value })} />
        </label>
        <fieldset className="ac-pick">
          <legend>影响 AC</legend>
          {acIds.length === 0 && <span className="dim small">暂无 AC</span>}
          {acIds.map((id) => (
            <label key={id} className={`pick ${draft.affected_ac_ids.includes(id) ? 'is-on' : ''}`}>
              <input type="checkbox" checked={draft.affected_ac_ids.includes(id)} onChange={() => toggleAc(id)} />
              <span className="mono">{id}</span>
            </label>
          ))}
        </fieldset>
        <div className="btn-row">
          <button type="submit" className="btn" disabled={busy || !draft.title.trim() || !draft.description.trim()}>
            {busy ? '提交中…' : '提交 CR'}
          </button>
        </div>
      </form>
    </Panel>
  )
}

function UploadZone({ view, notify, reload }: {
  view: EngagementView; notify: (kind: 'ok' | 'bad', text: string) => void; reload: () => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [last, setLast] = useState<PortalUpload | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  const onPick = async (file: File | undefined) => {
    if (!file) return
    setBusy(true)
    try {
      const res = await api.uploadFile(file)
      setLast(res.upload)
      // 状态如实展示：只有 clean 才算放行，failed/rejected 不假装成功
      if (res.upload.status === 'clean') notify('ok', `「${res.upload.original_filename}」上传并扫描通过`)
      else notify('bad', `「${res.upload.original_filename}」已接收，但状态为：${UPLOAD_STATUS[res.upload.status] || res.upload.status}`)
      await reload()
    } catch (err) {
      notify('bad', `上传失败：${errorText(err)}`)
    } finally {
      setBusy(false)
      if (inputRef.current) inputRef.current.value = ''
    }
  }

  return (
    <Panel title="文件上传" code="UPL" aside={<span className="mono small dim">≤25MB · {api.ALLOWED_EXTENSIONS.join(' ')}</span>}>
      <label className={`dropzone ${busy ? 'is-busy' : ''}`}>
        <input ref={inputRef} type="file" accept={api.ALLOWED_EXTENSIONS.join(',')} disabled={busy}
          onChange={(e) => void onPick(e.target.files?.[0])} />
        <span className="mono">{busy ? 'UPLOADING · SCANNING…' : '选择文件上传（上传后进入隔离区扫描）'}</span>
      </label>
      {last && (
        <div className={`upload-result is-${last.status}`}>
          <span className="mono">{last.original_filename}</span> →{' '}
          <StateChip state={last.status} label={UPLOAD_STATUS[last.status] || last.status} />
          {last.scanner_detail && <span className="mono small dim"> {last.scanner_detail}</span>}
        </div>
      )}
      <h3 className="sub">上传记录</h3>
      {view.uploads.length === 0 ? (
        <Empty text="暂无上传" />
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>文件</th><th>大小</th><th>状态</th><th>SHA-256</th><th>时间</th><th></th></tr></thead>
            <tbody>
              {view.uploads.map((u) => (
                <tr key={u.upload_id}>
                  <td className="break">{u.original_filename}</td>
                  <td className="mono">{fmtBytes(u.byte_size)}</td>
                  <td>
                    <StateChip state={u.status} label={UPLOAD_STATUS[u.status] || u.status} />
                    {u.scanner_detail && <div className="mono small dim">{u.scanner_detail}</div>}
                  </td>
                  <td className="mono">{shortSha(u.sha256)}</td>
                  <td className="mono small">{fmtTime(u.created_at)}</td>
                  <td>{u.status === 'clean' ? <a className="link" href={api.uploadDownloadUrl(u.upload_id)}>下载</a> : <span className="dim small">不可下载</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  )
}

function GoLiveZone({ view, session, reload }: { view: EngagementView; session: SessionView; reload: () => Promise<void> }) {
  const gl = view.approvals?.go_live
  const isApprover = session.role === 'client_approver'
  const myStep = session.approval_role
  const myTurn = !!gl && ((gl.state === 'pending_business' && myStep === 'business') || (gl.state === 'pending_risk' && myStep === 'risk'))
  // TASK-113：OTP 通道就绪只看后端顶层 smtp_ready；缺失 / 非 true 一律按未配置（fail-closed）
  const smtpReady = Boolean(view.smtp_ready)

  // OTP 状态只存在本组件内存：绝不写 localStorage / sessionStorage / cookie / URL / console / 日志
  const [challengeId, setChallengeId] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [otpNote, setOtpNote] = useState('')
  const [otpError, setOtpError] = useState('')
  const [sending, setSending] = useState(false)
  const [approving, setApproving] = useState(false)

  // 清零（TASK-113）：快照 / 会话邮箱 / 审批身份 / 通道就绪状态任一变化，旧 challenge 与输入不得带到下一步
  useEffect(() => {
    setChallengeId('')
    setOtpCode('')
    setOtpNote('')
    setOtpError('')
    setSending(false)
    setApproving(false)
  }, [view.snapshot_sha256, session.email, session.approval_role, view.smtp_ready])

  /** 申请验证码：只在内存保存 challenge_id；失败显示安全错误（不重试、不伪造） */
  const sendOtp = async () => {
    if (sending || approving) return
    setSending(true)
    setOtpError('')
    setOtpNote('')
    try {
      const res = await api.requestGoLiveOtp(view.snapshot_sha256)
      const cid = res && typeof res.challenge_id === 'string' ? res.challenge_id : ''
      if (!cid) {
        setChallengeId('')
        setOtpError('验证码申请失败：服务端未返回 challenge（otp_challenge_missing）')
        return
      }
      setChallengeId(cid)
      setOtpCode('')
      setOtpNote('验证码已发送，请查收邮箱（10 分钟内有效）')
    } catch (err) {
      setChallengeId('')
      setOtpError(`发送验证码失败：${errorText(err)}`)
    } finally {
      setSending(false)
    }
  }

  /** 用用户手动输入的 6 位验证码完成当前批准步骤：成功才清内存并刷新；失败如实展示，不自动重试 */
  const approve = async () => {
    if (approving || sending || !challengeId || !api.isOtpCode(otpCode)) return
    setApproving(true)
    setOtpError('')
    setOtpNote('')
    try {
      await api.decideGoLive(view.snapshot_sha256, 'approved', '', challengeId, otpCode)
      setChallengeId('')
      setOtpCode('')
      await reload()
    } catch (err) {
      setOtpError(`批准失败：${errorText(err)}`)
      if (err instanceof api.PortalApiError && err.code === 'snapshot_stale') await reload()
    } finally {
      setApproving(false)
    }
  }

  return (
    <Panel title="Go-Live 批准" code="GOL" aside={gl && <StateChip state={gl.state} label={GO_LIVE_STATE[gl.state] || gl.state} />}>
      {!gl ? <Empty text="暂无 Go-Live 信息" /> : <GoLiveSteps gl={gl} />}
      {gl && gl.approved_by.length > 0 && (
        <div className="mono small dim">已批准：{gl.approved_by.join(' → ')}</div>
      )}
      <div className="gl-action">
        {!isApprover && <div className="dim small">Reviewer 无 Go-Live 批准权限。</div>}
        {isApprover && !myStep && <div className="dim small">你的邀请未分配 Go-Live 双签身份（业务 / 风险）。</div>}
        {isApprover && myStep && !smtpReady && (
          <>
            <button type="button" className="btn btn-ok" disabled title="OTP 通道未配置">
              以{approvalRoleLabel(myStep)}身份批准 Go-Live
            </button>
            <div className="warn small">OTP 通道未配置，暂不能在线完成 Go-Live 批准，请联系 FDE。</div>
          </>
        )}
        {isApprover && myStep && smtpReady && !myTurn && (
          <div className="dim small">当前不是你的批准步骤。</div>
        )}
        {isApprover && myStep && smtpReady && myTurn && (
          <div className="otp-flow">
            <div className="btn-row">
              <button type="button" className="btn" disabled={sending || approving} onClick={() => void sendOtp()}>
                {sending ? '发送中…' : (challengeId ? '重新发送邮箱验证码' : '发送邮箱验证码')}
              </button>
            </div>
            {otpNote && <div className="dim small" role="status">{otpNote}</div>}
            <label className="otp-input">
              <span className="mono small dim">邮箱验证码（6 位数字）</span>
              <input className="input" type="password" inputMode="numeric" autoComplete="one-time-code"
                placeholder="6 位数字" maxLength={6} value={otpCode} disabled={approving}
                onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6))} />
            </label>
            <div className="btn-row">
              <button type="button" className="btn btn-ok"
                disabled={approving || sending || !challengeId || !api.isOtpCode(otpCode)}
                onClick={() => void approve()}>
                {approving ? '批准中…' : `以${approvalRoleLabel(myStep)}身份批准 Go-Live`}
              </button>
            </div>
            {!challengeId && <div className="dim small">请先发送验证码并查收邮箱，再输入验证码完成批准。</div>}
            {otpError && <div className="warn small" role="alert">{otpError}</div>}
          </div>
        )}
        <div className="dim small">说明：此处为业务流程批准记录，不构成法律电子签名。</div>
      </div>
    </Panel>
  )
}
