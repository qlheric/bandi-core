// Client Portal 主壳：四页（Overview / Requirements / Evidence / Requests & Approvals）。
// v1.5.0：非核心展示页已拆至 portalPages.tsx 与 portalHelpers.ts；本文件聚焦会话兑换、
// 客户四步阶段投影、AC 快照绑定签认、Go-Live 邮箱 OTP 内存状态机与登出清理契约。

import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as api from './api'
import { usePortalStream } from './usePortalStream'
import { AC_STATE, approvalRoleLabel, computeNextStep, computeTodos, derivePortalMetrics, fmtTime, GO_LIVE_STATE, roleLabel, shortSha } from './portalHelpers'
import { ArdDocumentCard, Empty, ErrorPanel, EvidencePage, GoLiveSteps, GovernanceAttestationCard, LoadingPanel, OtpCountdown, OverviewSummaryCards, Panel, PortalConfirmDialog, PortalFlashToast, PortalPageFrame, PortalRail, PortalTopbar, SIGNATURE_MEANING_LABELS, SignatureMeaningField, Splash, StateChip } from './portalPages'
import type { PortalAct } from './portalPages'
import type { AcStatus, Decision, EngagementView, PageKey, PortalAttestation, SessionView } from './types'

const PortalGateSplash = lazy(() => import('./PortalAuthGate').then((m) => ({ default: m.PortalGateSplash })))
const RequestsSecondaryPanels = lazy(() => import('./portalRequestsPanels').then((m) => ({ default: m.RequestsSecondaryPanels })))
const GoLiveRejectBox = lazy(() => import('./portalRequestsPanels').then((m) => ({ default: m.GoLiveRejectBox })))

const PAGES: Array<{ key: PageKey; titleZh: string; label: string; code: string }> = [
  { key: 'overview', titleZh: '项目概览', label: 'Overview', code: '01' },
  { key: 'requirements', titleZh: '需求与验收', label: 'Requirements', code: '02' },
  { key: 'evidence', titleZh: '交付证据', label: 'Evidence', code: '03' },
  { key: 'requests', titleZh: '变更与审批', label: 'Requests & Approvals', code: '04' },
]

function errorText(err: unknown): string {
  if (err instanceof api.PortalApiError) {
    if (err.code === 'snapshot_stale') return '当前版本已更新，点击刷新最新快照（snapshot_stale）'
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
  return PAGES.find((p) => p.key === raw)?.key || 'overview'
}

type Boot =
  | { phase: 'loading' }
  | { phase: 'need_invite' }
  | { phase: 'denied'; message: string }
  | { phase: 'ready'; session: SessionView }
  | { phase: 'logged_out' }

const DENIED_MESSAGE = '邀请链接无效/已过期，请联系 FDE 重发'
const NEED_INVITE_MESSAGE = '客户交付验收门户按“一项目一邀请”隔离，请打开 FDE 发送的专属邀请链接，或在下方粘贴邀请链接/访问令牌进入。'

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
    return <Splash title="正在验证访问凭证" text="正在建立客户交付验收会话…" />
  }
  if (boot.phase === 'need_invite' || boot.phase === 'denied' || boot.phase === 'logged_out') {
    const gate =
      boot.phase === 'need_invite'
        ? { title: '需要项目邀请凭证', text: NEED_INVITE_MESSAGE, actionLabel: '输入邀请链接 / 令牌' }
        : boot.phase === 'denied'
          ? { title: '访问受限', text: boot.message, tone: 'bad' as const, actionLabel: '重新输入邀请链接 / 令牌' }
          : { title: '会话已安全退出', text: '已安全退出。如需再次访问，请使用 FDE 发送的邀请链接。', actionLabel: '使用邀请链接 / 令牌重新进入', actionGhost: true }
    return (
      <Suspense fallback={<Splash title="正在验证访问凭证" text="正在加载访问门禁…" />}>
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
  const [attestation, setAttestation] = useState<PortalAttestation | null>(null)
  const [logoutBusy, setLogoutBusy] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const [loadError, setLoadError] = useState('')
  const [loading, setLoading] = useState(true)
  const [flash, setFlash] = useState<{ kind: 'ok' | 'bad'; text: string } | null>(null)
  const flashTimer = useRef<number | undefined>(undefined)

  const reload = useCallback(async () => {
    setLoading(true)
    try {
      const [v, attRes] = await Promise.all([
        api.getEngagement(),
        api.getAttestation().catch(() => null),
      ])
      setView(v)
      setAttestation(attRes)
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
  const streamState = usePortalStream(true, () => {
    void reload()
  })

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
    <div className="shell">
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
          onToggleTheme={onToggleTheme}
          onReload={() => void reload()}
        />

        <PortalFlashToast flash={flash} onClose={() => setFlash(null)} />

        {loadError && !view && <ErrorPanel text={loadError} onRetry={() => void reload()} />}
        {!view && !loadError && <LoadingPanel />}
        {view && (
          <PortalPageFrame pageKey={page}>
            {loadError && <div className="flash is-bad">{loadError}</div>}
            {page === 'overview' && <OverviewPage view={view} session={session} attestation={attestation} />}
            {page === 'requirements' && <RequirementsPage view={view} session={session} act={act} />}
            {page === 'evidence' && <EvidencePage view={view} />}
            {page === 'requests' && (
              <div className="grid">
                <Suspense fallback={<LoadingPanel />}><RequestsSecondaryPanels view={view} session={session} act={act} notify={notify} reload={reload} /></Suspense>
                <GoLiveZone view={view} session={session} reload={reload} act={act} />
              </div>
            )}
          </PortalPageFrame>
        )}
      </main>
    </div>
  )
}

function OverviewPage({ view, session, attestation }: { view: EngagementView; session: SessionView; attestation: PortalAttestation | null }) {
  const d = useMemo(() => derivePortalMetrics(view), [view])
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
        todoList={computeTodos(view, session, d)}
        goLiveStateLabel={(st) => GO_LIVE_STATE[st] || st}
      />
      <GovernanceAttestationCard attestation={attestation} />
    </div>
  )
}

function RequirementsPage({ view, session, act }: { view: EngagementView; session: SessionView; act: PortalAct }) {
  const ard = view.ard
  const isApprover = session.role === 'client_approver'
  const statuses = view.approvals?.ac_statuses || {}

  if (!ard) {
    return (
      <Panel title="需求文档（ARD）" code="ARD">
        <Empty text="FDE 尚未发布需求文档" />
      </Panel>
    )
  }

  return (
    <div className="grid">
      <ArdDocumentCard ard={ard} />
      <Panel
        title="验收标准（AC）"
        code="AC"
        aside={<span className="mono small dim">{isApprover ? '你可以批准 / 驳回' : '只读（Reviewer）'}</span>}
      >
        {view.acceptance.length === 0 ? (
          <Empty text="尚无验收标准" />
        ) : (
          <div className="ac-list">
            {view.acceptance.map((ac) => (
              <AcRow
                key={ac.ac_id}
                acId={ac.ac_id}
                statement={ac.statement}
                verification={ac.verification}
                status={statuses[ac.ac_id]}
                canDecide={isApprover}
                signerName={session.name || session.email}
                act={act}
                snapshotSha={view.snapshot_sha256}
              />
            ))}
          </div>
        )}
      </Panel>
    </div>
  )
}

function AcRow({
  acId,
  statement,
  verification,
  status,
  canDecide,
  signerName,
  act,
  snapshotSha,
}: {
  acId: string
  statement: string
  verification: string
  status?: AcStatus
  canDecide: boolean
  signerName: string
  act: PortalAct
  snapshotSha: string
}) {
  const [comment, setComment] = useState('')
  const [meaning, setMeaning] = useState('approval')
  const [busy, setBusy] = useState(false)
  const [pendingDecision, setPendingDecision] = useState<Decision | null>(null)
  const state = status?.state || 'pending'

  const decide = async (decision: Decision) => {
    setBusy(true)
    const chosenMeaning = decision === 'rejected' ? 'rejection' : meaning
    const ok = await act(
      () => api.decideAc(acId, snapshotSha, decision, comment.trim(), chosenMeaning, signerName),
      `${acId} 已${decision === 'approved' ? '批准' : '驳回'}`,
    )
    setBusy(false)
    setPendingDecision(null)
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
          {status?.latest && (
            <span className="mono small dim">
              {status.latest.signer_display_name || status.latest.approver} · {fmtTime(status.latest.at)}
              {status.latest.signature_meaning ? ` · ${SIGNATURE_MEANING_LABELS[status.latest.signature_meaning] || status.latest.signature_meaning}` : ''}
            </span>
          )}
        </div>
      </div>
      {canDecide && (
        <div className="ac-actions">
          <input
            className="input"
            placeholder="备注（驳回请写原因）"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            maxLength={2000}
          />
          <div className="btn-row">
            <button type="button" className="btn btn-ok" disabled={busy} onClick={() => setPendingDecision('approved')}>
              批准
            </button>
            <button type="button" className="btn btn-bad" disabled={busy} onClick={() => setPendingDecision('rejected')}>
              驳回
            </button>
          </div>
          <PortalConfirmDialog
            open={pendingDecision !== null}
            title={pendingDecision === 'rejected' ? `确认驳回 ${acId}` : `确认批准 ${acId}`}
            description={
              pendingDecision === 'rejected'
                ? '驳回意见将绑定当前快照并写入不可篡改审批记录，无法直接撤销；需 FDE 整改并发布新版本快照后重新审阅。'
                : '批准决定将绑定当前快照并写入不可篡改归档记录，不可直接撤销；如需调整须提交变更请求（CR）或由 FDE 发布新版本重审。'
            }
            extraContent={pendingDecision && (
              <SignatureMeaningField value={meaning} onChange={setMeaning} signerName={signerName} decision={pendingDecision} disabled={busy} />
            )}
            detailNote={`快照指纹 ${shortSha(snapshotSha)}${comment.trim() ? ` · 备注：${comment.trim().slice(0, 80)}` : ' · 未填备注'}`}
            confirmLabel={pendingDecision === 'rejected' ? '确认驳回并归档' : '确认批准并归档'}
            tone={pendingDecision === 'rejected' ? 'bad' : 'ok'}
            busy={busy}
            onConfirm={() => pendingDecision && void decide(pendingDecision)}
            onCancel={() => !busy && setPendingDecision(null)}
          />
        </div>
      )}
    </div>
  )
}

function GoLiveZone({ view, session, reload, act }: { view: EngagementView; session: SessionView; reload: () => Promise<void>; act: PortalAct }) {
  const gl = view.approvals?.go_live
  const isApprover = session.role === 'client_approver'
  const myStep = session.approval_role
  const myTurn =
    !!gl &&
    ((gl.state === 'pending_business' && myStep === 'business') ||
      (gl.state === 'pending_risk' && myStep === 'risk'))
  const smtpReady = Boolean(view.smtp_ready)

  const [challengeId, setChallengeId] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [goLiveMeaning, setGoLiveMeaning] = useState(() => (myStep === 'risk' ? 'risk_signoff' : 'approval'))
  const [otpNote, setOtpNote] = useState('')
  const [otpError, setOtpError] = useState('')
  const [otpExpiresAt, setOtpExpiresAt] = useState<number | null>(null)
  const [sending, setSending] = useState(false)
  const [approving, setApproving] = useState(false)
  const otpInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    setChallengeId('')
    setOtpCode('')
    setOtpNote('')
    setOtpError('')
    setOtpExpiresAt(null)
    setSending(false)
    setApproving(false)
  }, [view.snapshot_sha256, session.email, session.approval_role, view.smtp_ready])

  useEffect(() => {
    if (challengeId) otpInputRef.current?.focus()
  }, [challengeId])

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
        setOtpExpiresAt(null)
        setOtpError('验证码申请失败：服务端未返回 challenge（otp_challenge_missing）')
        return
      }
      setChallengeId(cid)
      setOtpCode('')
      setOtpExpiresAt(Date.now() + 10 * 60 * 1000)
      setOtpNote('验证码已发送，请查收邮箱（10 分钟内有效）')
      otpInputRef.current?.focus()
    } catch (err) {
      setChallengeId('')
      setOtpExpiresAt(null)
      setOtpError(`发送验证码失败：${errorText(err)}`)
    } finally {
      setSending(false)
    }
  }

  const approve = async () => {
    if (approving || sending || !challengeId || !api.isOtpCode(otpCode)) return
    setApproving(true)
    setOtpError('')
    setOtpNote('')
    try {
      await api.decideGoLive(view.snapshot_sha256, 'approved', '', challengeId, otpCode, goLiveMeaning, session.name || session.email)
      setChallengeId('')
      setOtpCode('')
      setOtpExpiresAt(null)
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
      {gl && gl.approved_by.length > 0 && <div className="mono small dim">已批准：{gl.approved_by.join(' → ')}</div>}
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
        {isApprover && myStep && smtpReady && !myTurn && <div className="dim small">当前不是你的批准步骤。</div>}
        {isApprover && myStep && smtpReady && myTurn && (
          <div className="otp-flow">
            <div className="btn-row">
              <button type="button" className="btn" disabled={sending || approving} onClick={() => void sendOtp()}>
                {sending ? '发送中…' : challengeId ? '重新发送邮箱验证码' : '发送邮箱验证码'}
              </button>
            </div>
            {otpNote && <div className="dim small" role="status">{otpNote}</div>}
            {challengeId && <OtpCountdown expiresAt={otpExpiresAt} />}
            <label className="otp-input">
              <span className="mono small dim">邮箱验证码（6 位数字）</span>
              <input
                ref={otpInputRef}
                className="input"
                type="password"
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder="6 位数字"
                maxLength={6}
                value={otpCode}
                disabled={approving}
                onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
              />
            </label>
            <SignatureMeaningField value={goLiveMeaning} onChange={setGoLiveMeaning} signerName={session.name || session.email} disabled={approving} />
            <div className="btn-row">
              <button type="button" className="btn btn-ok" disabled={approving || sending || !challengeId || !api.isOtpCode(otpCode)} onClick={() => void approve()}>
                {approving ? '批准中…' : `以${approvalRoleLabel(myStep)}身份批准 Go-Live`}
              </button>
            </div>
            {!challengeId && <div className="dim small">请先发送验证码并查收邮箱，再输入验证码完成批准。</div>}
            {otpError && <div className="warn small" role="alert">{otpError}</div>}
          </div>
        )}
        {isApprover && myStep && myTurn && <Suspense fallback={null}><GoLiveRejectBox snapshotSha={view.snapshot_sha256} stepLabel={approvalRoleLabel(myStep)} act={act} /></Suspense>}
        <div className="dim small">说明：本门户提供 21 CFR Part 11 §11.50 签名含义与三要素显现技术控制，须配合甲方 QMS SOP 使用，不构成法定监管认证。</div>
      </div>
    </Panel>
  )
}
