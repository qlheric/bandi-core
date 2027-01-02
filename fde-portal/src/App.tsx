// Client Portal 主壳：四页（Overview / Requirements / Evidence / Requests & Approvals）。
// v1.5.0：非核心展示页已拆至 portalPages.tsx 与 portalHelpers.ts；本文件聚焦会话兑换、
// 客户四步阶段投影、AC 快照绑定签认、Go-Live 邮箱 OTP 内存状态机与登出清理契约。

import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as api from './api'
import { usePortalStream } from './usePortalStream'
import { approvalRoleLabel, computeNextStep, computeTodos, derivePortalMetrics, GO_LIVE_STATE, roleLabel } from './portalHelpers'
import { Empty, ErrorPanel, GovernanceAttestationCard, LoadingPanel, OverviewSummaryCards, Panel, PortalFlashToast, PortalPageFrame, PortalRail, PortalTopbar, Splash } from './portalPages'
import type { PortalAct } from './portalPages'
import type { EngagementView, PageKey, PortalAttestation, PortalViewMode, SessionView } from './types'

const PortalGateSplash = lazy(() => import('./PortalAuthGate').then((m) => ({ default: m.PortalGateSplash })))
const RequestsSecondaryPanels = lazy(() => import('./portalRequestsPanels').then((m) => ({ default: m.RequestsSecondaryPanels })))
const PortalBossExtras = lazy(() => import('./PortalBossExtras'))
const RequirementsPage = lazy(() => import('./portalRoutePages').then((m) => ({ default: m.RequirementsPage })))
const EvidencePage = lazy(() => import('./portalRoutePages').then((m) => ({ default: m.EvidencePage })))
const GoLiveZone = lazy(() => import('./portalRoutePages').then((m) => ({ default: m.GoLiveZone })))

const PAGES: Array<{ key: PageKey; titleZh: string; label: string; code: string }> = [
  { key: 'overview', titleZh: '项目概览', label: 'Overview', code: '01' },
  { key: 'requirements', titleZh: '需求与验收', label: 'Requirements', code: '02' },
  { key: 'evidence', titleZh: '交付证据', label: 'Evidence', code: '03' },
  { key: 'requests', titleZh: '变更与审批', label: 'Requests & Approvals', code: '04' },
]

function errorText(err: unknown): string {
  if (err instanceof api.PortalApiError) {
    if (err.code === 'snapshot_stale') return '当前版本已更新，点击刷新最新快照（snapshot_stale）'
    if (err.code === 'csrf_failed') return '操作凭证缺失或已失效，请重新打开交付顾问发给您的专属验收链接（csrf_failed）'
    if (err.code === 'unauthenticated') return '登录已失效，请重新打开交付顾问发给您的专属验收链接（unauthenticated）'
    if (err.code === 'smtp_send_failed') return '验证码邮件发送失败，请稍后重试（smtp_send_failed）'
    if (err.code === 'smtp_not_configured') return 'OTP 通道未配置，暂不能在线完成 Go-Live 批准（smtp_not_configured）'
    return `${err.message}（${err.code}）`
  }
  return '发生未知错误'
}

function readPage(): PageKey {
  const raw = window.location.hash.replace(/^#\/?/, '')
  return PAGES.find((p) => p.key === raw)?.key || 'overview'
}

type Boot =
  | { phase: 'loading' }
  | { phase: 'need_invite' }
  | { phase: 'denied'; message: string }
  | { phase: 'ready'; session: SessionView }
  | { phase: 'logged_out' }

const DENIED_MESSAGE = '验收链接无效或已过期，请联系交付顾问重新发送'
const NEED_INVITE_MESSAGE = '客户验收页面按“一项目一邀请”独立开放，请打开交付顾问发给您的专属验收链接，或在下方粘贴专属验收链接或邀请码进入。'

type AttestationState =
  | { status: 'loading'; data: null; error: '' }
  | { status: 'loaded'; data: PortalAttestation; error: '' }
  | { status: 'not_supported'; data: null; error: '' }
  | { status: 'fetch_error'; data: null; error: string }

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

export default function App() {
  const [boot, setBoot] = useState<Boot>({ phase: 'loading' })
  const [page, setPage] = useState<PageKey>(readPage)
  const [theme, setTheme] = useState<'metallic' | 'dark'>('metallic')
  const redeemStartedRef = useRef(false)

  useEffect(() => {
    if (theme === 'dark') document.documentElement.setAttribute('data-theme', 'dark')
    else document.documentElement.removeAttribute('data-theme')
  }, [theme])

  useEffect(() => {
    if (redeemStartedRef.current) return
    redeemStartedRef.current = true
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
        } else if (!token) {
          setBoot({ phase: 'need_invite' })
        } else {
          setBoot({ phase: 'denied', message: DENIED_MESSAGE })
        }
      }
    }
    void run()
  }, [])

  useEffect(() => {
    const onHash = () => setPage(readPage())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const onLogout = useCallback(async () => {
    await api.logout()
    setBoot({ phase: 'logged_out' })
  }, [])

  const resolveInviteError = useCallback(
    (err: unknown) => (err instanceof api.PortalApiError && err.status === 0 ? errorText(err) : DENIED_MESSAGE),
    [],
  )

  if (boot.phase === 'loading') {
    return <Splash title="正在验证您的专属验收链接" text="正在打开您的专属验收页面…" />
  }
  if (boot.phase === 'need_invite' || boot.phase === 'denied' || boot.phase === 'logged_out') {
    const gate =
      boot.phase === 'need_invite'
        ? { title: '需要项目邀请凭证', text: NEED_INVITE_MESSAGE, actionLabel: '输入专属验收链接或邀请码' }
        : boot.phase === 'denied'
          ? { title: '访问受限', text: boot.message, tone: 'bad' as const, actionLabel: '重新输入专属验收链接或邀请码' }
          : { title: '已安全退出', text: '已安全退出。如需再次访问，请使用交付顾问发给您的专属验收链接。', actionLabel: '使用专属验收链接或邀请码重新进入', actionGhost: true }
    return (
      <Suspense fallback={<Splash title="正在验证您的专属验收链接" text="正在打开验收页面…" />}>
        <PortalGateSplash {...gate} onRedeemed={(session) => setBoot({ phase: 'ready', session })} onResolveError={resolveInviteError} />
      </Suspense>
    )
  }
  return (
    <Portal
      session={boot.session}
      page={page}
      theme={theme}
      onToggleTheme={() => setTheme((prev) => (prev === 'metallic' ? 'dark' : 'metallic'))}
      onLogout={onLogout}
      onSessionExpired={() => setBoot({ phase: 'need_invite' })}
    />
  )
}

function Portal({
  session,
  page,
  theme,
  onToggleTheme,
  onLogout,
  onSessionExpired,
}: {
  session: SessionView
  page: PageKey
  theme: 'metallic' | 'dark'
  onToggleTheme: () => void
  onLogout: () => Promise<void>
  onSessionExpired: () => void
}) {
  const [view, setView] = useState<EngagementView | null>(null)
  const [perspective, setPerspective] = useState<PortalViewMode>('boss_plain')
  const [attestationState, setAttestationState] = useState<AttestationState>({
    status: 'loading',
    data: null,
    error: '',
  })
  const [hasRemoteUpdate, setHasRemoteUpdate] = useState(false)
  const [logoutBusy, setLogoutBusy] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const [loadError, setLoadError] = useState('')
  const [loading, setLoading] = useState(true)
  const [flash, setFlash] = useState<{ kind: 'ok' | 'bad'; text: string } | null>(null)
  const flashTimer = useRef<number | undefined>(undefined)

  const reload = useCallback(async () => {
    setLoading(true)
    try {
      const [v, attSettled] = await Promise.all([
        api.getEngagement(),
        api
          .getAttestation()
          .then((data): AttestationState =>
            data ? { status: 'loaded', data, error: '' } : { status: 'not_supported', data: null, error: '' },
          )
          .catch((attErr): AttestationState => ({
            status: 'fetch_error',
            data: null,
            error: errorText(attErr),
          })),
      ])
      setView(v)
      setAttestationState(attSettled)
      setHasRemoteUpdate(false)
      setLoadError('')
    } catch (err) {
      if (err instanceof api.PortalApiError && (err.status === 401 || err.code === 'unauthenticated' || err.code === 'session_changed')) {
        api.clearCsrf()
        onSessionExpired()
        return
      }
      setLoadError(errorText(err))
    } finally {
      setLoading(false)
    }
  }, [onSessionExpired])

  useEffect(() => {
    void reload()
  }, [reload])
  // SSE 收到新快照通知时绝不静默整页重载清光表单，改为非阻断提示条由客户点击刷新核对
  const streamState = usePortalStream(true, () => {
    setHasRemoteUpdate(true)
  })
  const attestation = attestationState.status === 'loaded' ? attestationState.data : null
  const signoffBlocked = attestationState.status === 'fetch_error'

  const notify = useCallback((kind: 'ok' | 'bad', text: string) => {
    setFlash({ kind, text })
    window.clearTimeout(flashTimer.current)
    flashTimer.current = window.setTimeout(() => setFlash(null), 6000)
  }, [])

  const act = useCallback<PortalAct>(
    async (fn, okText) => {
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
    },
    [notify, reload],
  )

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
  const activePage = PAGES.find((p) => p.key === page) ?? PAGES[0]

  return (
    <div className="shell" data-perspective={perspective}>
      <PortalRail
        pages={PAGES}
        page={page}
        eng={eng}
        session={session}
        isApprover={isApprover}
        logoutBusy={logoutBusy}
        logoutError={logoutError}
        roleText={roleLabel(session.role)}
        approvalRoleText={session.approval_role ? approvalRoleLabel(session.approval_role) : ''}
        onLogout={() => void doLogout()}
      />

      <main className="main">
        <PortalTopbar
          engagementId={eng?.engagement_id || session.engagement_id}
          snapshotSha={view?.snapshot_sha256}
          titleZh={activePage.titleZh}
          titleEn={activePage.label}
          loading={loading}
          streamState={streamState}
          theme={theme}
          perspective={perspective}
          onTogglePerspective={() => setPerspective((prev) => (prev === 'boss_plain' ? 'tech_audit' : 'boss_plain'))}
          onToggleTheme={onToggleTheme}
          onReload={() => void reload()}
        />

        <PortalFlashToast flash={flash} onClose={() => setFlash(null)} />

        {hasRemoteUpdate && (
          <div className="flash" role="status" data-testid="portal-sse-update-banner" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
            <span>交付顾问刚发布了新版快照或审批状态已更新，当前页面未自动清空您正在填写的内容。</span>
            <button type="button" className="btn btn-ghost" onClick={() => void reload()} data-testid="portal-sse-refresh-btn">
              刷新核对最新版
            </button>
          </div>
        )}

        {attestationState.status === 'fetch_error' && (
          <div className="flash is-bad" role="alert" data-testid="portal-attestation-error-card" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
            <span>
              <strong>暂无法核实环境真伪披露：</strong>
              {attestationState.error}。为避免在未核实测试缺口前误签，当前已临时禁止提交最终签认，请重试加载。
            </span>
            <button type="button" className="btn btn-ghost" onClick={() => void reload()} data-testid="portal-attestation-retry-btn">
              重试加载披露
            </button>
          </div>
        )}

        {loadError && !view && <ErrorPanel text={loadError} onRetry={() => void reload()} />}
        {!view && !loadError && <LoadingPanel />}
        {view && (
          <PortalPageFrame pageKey={page}>
            {loadError && <div className="flash is-bad">{loadError}</div>}
            {page === 'overview' && (
              <OverviewPage
                view={view}
                session={session}
                attestation={attestation}
                perspective={perspective}
                onChangePerspective={setPerspective}
                act={act}
              />
            )}
            {page === 'requirements' && (
              <Suspense fallback={<LoadingPanel />}>
                <RequirementsPage
                  view={view}
                  session={session}
                  attestation={attestation}
                  act={act}
                  signoffBlocked={signoffBlocked}
                />
              </Suspense>
            )}
            {page === 'evidence' && (
              <Suspense fallback={<LoadingPanel />}>
                <EvidencePage view={view} />
              </Suspense>
            )}
            {page === 'requests' && (
              <div className="grid">
                <Suspense fallback={<LoadingPanel />}>
                  <GoLiveZone
                    view={view}
                    session={session}
                    attestation={attestation}
                    signoffBlocked={signoffBlocked}
                    reload={reload}
                    act={act}
                    errorText={errorText}
                  />
                </Suspense>
                <Suspense fallback={<LoadingPanel />}><RequestsSecondaryPanels view={view} session={session} attestation={attestation} act={act} notify={notify} reload={reload} /></Suspense>
              </div>
            )}
          </PortalPageFrame>
        )}
      </main>
    </div>
  )
}

function OverviewPage({
  view,
  session,
  attestation,
  perspective,
  onChangePerspective,
  act,
}: {
  view: EngagementView
  session: SessionView
  attestation: PortalAttestation | null
  perspective: PortalViewMode
  onChangePerspective: (next: PortalViewMode) => void
  act: PortalAct
}) {
  const d = useMemo(() => derivePortalMetrics(view, session), [view, session])
  const steps = view.lifecycle?.customer_steps ?? []
  const stepIdx = view.lifecycle?.customer_index ?? -1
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
        ) : <Empty text="交付阶段未知" />}
        {stepIdx < 0 && <Empty text="交付阶段未知：当前步骤未映射" />}
      </Panel>
      <OverviewSummaryCards
        view={view}
        session={session}
        nextStepText={computeNextStep(view, session, d)}
        covered={d.covered}
        acTotal={d.acIds.length}
        validEvidence={d.validEvidence}
        pendingAcCount={d.pendingAc.length}
        rejectedAc={d.rejectedAc}
        todoList={computeTodos(view, session, d)}
        goLiveStateLabel={(st) => GO_LIVE_STATE[st] || st}
      />
      <Suspense fallback={null}>
        <PortalBossExtras
          view={view}
          session={session}
          attestation={attestation}
          viewMode={perspective}
          onChangeViewMode={onChangePerspective}
          act={act}
        />
      </Suspense>
      <GovernanceAttestationCard attestation={attestation} />
    </div>
  )
}
