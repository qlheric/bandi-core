import { lazy, Suspense, useEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import { SlidingIndicator } from './motion/SlidingIndicator'
import {
  dataLevelPlainLabel,
  fmtTime,
  shortSha,
} from './portalHelpers'
import type {
  ApprovalView,
  EngagementView,
  PortalAttestation,
  PortalViewMode,
  SessionView,
} from './types'

export type PortalAct = (fn: () => Promise<unknown>, okText: string) => Promise<boolean>

export function PortalRail({
  pages,
  page,
  eng,
  session,
  isApprover,
  perspective = 'boss_plain',
  offlineMode = false,
  logoutBusy,
  logoutError,
  roleText,
  approvalRoleText,
  onLogout,
}: {
  pages: Array<{ key: string; titleZh: string; bossTitleZh?: string; label: string; code: string }>
  page: string
  eng: EngagementView['engagement'] | undefined
  session: SessionView
  isApprover: boolean
  perspective?: PortalViewMode
  offlineMode?: boolean
  logoutBusy: boolean
  logoutError: string
  roleText: string
  approvalRoleText: string
  onLogout: () => void
}) {
  const navRef = useRef<HTMLElement>(null)
  const isBoss = perspective === 'boss_plain'

  return (
    <aside className="rail">
      <div className="brand-mark">{isBoss ? '班底 · 客户验收端' : 'BANDI // 客户验收门户'}</div>
      <div className="rail-id">
        <div className="rail-customer">{eng?.customer || '—'}</div>
        <div className="rail-title">{eng?.title || '项目加载中'}</div>
        <div className="rail-badges">
          <span className="badge badge-level" title="项目级别">
            {isBoss ? dataLevelPlainLabel(eng?.data_level) : `DATA ${eng?.data_level || '—'}`}
          </span>
          <span className={`badge ${isApprover ? 'badge-approver' : 'badge-reviewer'}`}>{roleText}</span>
          {approvalRoleText && !isBoss && <span className="badge badge-step">{approvalRoleText}</span>}
          {offlineMode && <span className="badge badge-step">离线验收包</span>}
        </div>
      </div>
      <nav ref={navRef} className="rail-nav" aria-label="客户验收导航">
        <SlidingIndicator containerRef={navRef} activeKey={page} />
        {pages.map((p) => (
          <a
            key={p.key}
            href={`#${p.key}`}
            className={page === p.key ? 'is-active' : ''}
            title={p.key === 'requirements' && isApprover ? '待我批准的验收标准' : undefined}
          >
            <span className="nav-code">{p.code}</span>
            <span className="nav-text">
              <strong>{isBoss && p.bossTitleZh ? p.bossTitleZh : p.titleZh}</strong>
              <small className="portal-tech-only">{p.label}</small>
            </span>
          </a>
        ))}
      </nav>
      <div className="rail-user">
        <div className="mono dim">{isBoss ? '当前验收人' : '当前签署人'}</div>
        <div className="rail-user-name">{session.name || session.email}</div>
        <div className="mono dim small">{session.email}</div>
        <button type="button" className="btn btn-ghost" disabled={logoutBusy} onClick={onLogout}>
          {offlineMode ? '返回入口页' : logoutBusy ? '退出中…' : '安全退出'}
        </button>
        {logoutError && (
          <div className="warn small" role="alert">
            退出失败：{logoutError}
          </div>
        )}
      </div>
    </aside>
  )
}

const BRIEF_MEANING_LABELS: Record<string, string> = {
  review: '技术/业务审阅确认（Review）',
  approval: '正式验收批准（Approval）',
  qa_release: '质量保证放行（QA Release）',
  risk_signoff: '风控/合规双签放行（Risk Sign-Off）',
  rejection: '明确驳回并留痕（Rejection）',
}

export function PortalTopbar({
  engagementId,
  snapshotSha,
  titleZh,
  titleEn,
  loading,
  streamState = 'connecting',
  theme,
  perspective = 'boss_plain',
  onTogglePerspective,
  onToggleTheme,
  onReload,
}: {
  engagementId: string
  snapshotSha?: string
  titleZh: string
  titleEn: string
  loading: boolean
  streamState?: 'connecting' | 'live' | 'fallback'
  theme: 'metallic' | 'dark'
  perspective?: PortalViewMode
  onTogglePerspective?: () => void
  onToggleTheme: () => void
  onReload: () => void
}) {
  const streamLabel = streamState === 'live' ? '实时推送中' : streamState === 'fallback' ? '自动同步中' : '连接实时流…'
  const isBoss = perspective === 'boss_plain'
  return (
    <header className="topbar">
      <div>
        <div className="mono dim small">
          项目编号 · {engagementId}
          {snapshotSha ? <span className="portal-tech-only"> · 当前快照 {shortSha(snapshotSha)}</span> : ''}
        </div>
        <div className="page-title-row">
          <span className="page-title__zh">{titleZh}</span>
          <h1 className="page-title portal-tech-only">{titleEn}</h1>
        </div>
      </div>
      <div className="topbar-actions">
        <span className="mono small dim portal-tech-only" data-testid="portal-stream-status" aria-live="off">
          {streamLabel}
        </span>
        {loading && <span className="pulse mono">同步中…</span>}
        {onTogglePerspective && (
          <button
            type="button"
            className="btn btn-ghost"
            onClick={onTogglePerspective}
            title="在老板白话与审计视图之间切换"
            data-testid="portal-perspective-toggle"
          >
            {isBoss ? '老板白话' : '审计视图'}
          </button>
        )}
        <button
          type="button"
          className="btn btn-ghost"
          onClick={onToggleTheme}
          title={theme === 'metallic' ? '切换至深枪铁暗色外观' : '切换至浅钛灰亮色外观'}
        >
          {theme === 'metallic' ? '深色外观' : '浅色外观'}
        </button>
        <button type="button" className="btn btn-ghost" onClick={onReload} disabled={loading}>
          刷新
        </button>
      </div>
      {loading && <span className="portal-progress" aria-hidden="true" />}
    </header>
  )
}

export function PortalFlashToast({
  flash,
  onClose,
}: {
  flash: { kind: 'ok' | 'bad'; text: string } | null
  onClose: () => void
}) {
  if (!flash) return null
  return (
    <div
      key={`${flash.kind}:${flash.text}`}
      className={`flash flash-enter ${flash.kind === 'ok' ? 'is-ok' : 'is-bad'}`}
      role="status"
      data-testid="portal-flash-toast"
    >
      <span className="flash-glyph" aria-hidden="true">
        {flash.kind === 'ok' ? '✓' : '!'}
      </span>
      <span>{flash.text}</span>
      <button type="button" className="flash-close" aria-label="关闭提示" onClick={onClose}>
        ×
      </button>
    </div>
  )
}

export function PortalPageFrame({
  pageKey,
  children,
}: {
  pageKey: string
  children: ReactNode
}) {
  const hasPaintedRef = useRef(false)
  useEffect(() => {
    hasPaintedRef.current = true
  }, [])
  return (
    <div
      key={pageKey}
      className={`portal-stage ${hasPaintedRef.current ? 'portal-stage-enter' : ''}`.trim()}
    >
      {children}
    </div>
  )
}

export function Splash({ title, text, tone }: { title: string; text: string; tone?: 'bad' }) {
  return (
    <main className="splash">
      <div className={`splash-card ${tone === 'bad' ? 'is-bad' : ''}`}>
        <div className="brand-mark">BANDI // 客户交付验收门户</div>
        <h1>{title}</h1>
        <p>{text}</p>
      </div>
    </main>
  )
}

const DeliveryVerificationProofCard = lazy(() => import('./portalDeliveryProof'))

/** 客户侧只读交付验真与升级对比铁证（合规证明主体已随 PortalBossExtras 懒加载，绝不改动审批快照） */
export function GovernanceAttestationCard({ attestation }: { attestation: PortalAttestation | null }) {
  const dv = attestation?.delivery_verification_attestation
  const hasDeliveryProof = Boolean(
    dv &&
      (dv.golden_case_count > 0 ||
        dv.shadow_diff_count > 0 ||
        dv.verified_patch_count > 0 ||
        dv.invalidated_patch_count > 0 ||
        dv.status === 'corrupt' ||
        dv.status === 'degraded'),
  )
  if (!hasDeliveryProof || !dv) return null
  return (
    <Suspense fallback={null}>
      <DeliveryVerificationProofCard dv={dv} />
    </Suspense>
  )
}

export function Panel({
  title,
  code,
  children,
  aside,
}: {
  title: string
  code?: string
  children: ReactNode
  aside?: ReactNode
}) {
  return (
    <section className="panel">
      <header className="panel-head">
        <h2>
          {code && <span className="panel-code">{code}</span>}
          {title}
        </h2>
        {aside}
      </header>
      <div className="panel-body">{children}</div>
    </section>
  )
}

export function Empty({ text }: { text: string }) {
  return <div className="empty mono">{text}</div>
}

export function LoadingPanel() {
  return (
    <div className="panel loading-panel" style={{ minHeight: 240 }}>
      <span className="pulse mono">正在加载已发布交付快照…</span>
    </div>
  )
}

export function ErrorPanel({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <div className="panel error-panel">
      <p>{text}</p>
      <button type="button" className="btn" onClick={onRetry}>
        重试
      </button>
    </div>
  )
}

export function StateChip({ state, label }: { state: string; label?: string }) {
  return (
    <span key={state || 'none'} className={`chip chip-${state || 'none'}`}>
      {label || state || '—'}
    </span>
  )
}

export function Metric({
  label,
  value,
  sub,
  tone,
  testId,
}: {
  label: string
  value: ReactNode
  sub?: ReactNode
  tone?: 'bad'
  testId?: string
}) {
  return (
    <div className={`metric ${tone === 'bad' ? 'is-bad' : ''}`} data-testid={testId}>
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
      {sub && <div className="metric-sub">{sub}</div>}
    </div>
  )
}

export function ApprovalLine({ a, plain = false }: { a: ApprovalView | null; plain?: boolean }) {
  if (!a) return <span className="dim">尚无决定</span>
  const meaningText = !plain && a.signature_meaning ? BRIEF_MEANING_LABELS[a.signature_meaning] || a.signature_meaning : ''
  return (
    <span>
      <StateChip state={a.decision} label={a.decision === 'approved' ? (plain ? '已认可' : '批准') : (plain ? '需修改' : '驳回')} />{' '}
      <span className="mono small">
        {a.signer_display_name || a.approver} · {fmtTime(a.at)}
        {meaningText ? ` · ${meaningText}` : ''}
      </span>
    </span>
  )
}

export function GoLiveSteps({
  gl,
  plain = false,
  soloFast = false,
}: {
  gl: EngagementView['approvals']['go_live']
  plain?: boolean
  soloFast?: boolean
}) {
  if (soloFast || gl.solo_owner) {
    return (
      <div className="gl-steps">
        <div className={`gl-step ${gl.solo_owner ? `is-${gl.solo_owner.decision}` : ''}`}>
          <div className="gl-step-title">{plain ? '负责人最终验收确认' : '单负责人终验（solo_fast）'}</div>
          <ApprovalLine a={gl.solo_owner ?? null} plain={plain} />
        </div>
        <div className="gl-meta mono small dim portal-tech-only">
          快照指纹 {shortSha(gl.snapshot_sha256)}
          {gl.current ? '' : ' · 已过期'}
        </div>
      </div>
    )
  }
  return (
    <div className="gl-steps">
      <div className={`gl-step ${gl.business ? `is-${gl.business.decision}` : ''}`}>
        <div className="mono small dim portal-tech-only">STEP 1 · BUSINESS</div>
        <div className="gl-step-title">业务批准</div>
        <ApprovalLine a={gl.business} plain={plain} />
      </div>
      <div className="gl-arrow mono">──▶</div>
      <div className={`gl-step ${gl.risk ? `is-${gl.risk.decision}` : ''}`}>
        <div className="mono small dim portal-tech-only">STEP 2 · RISK</div>
        <div className="gl-step-title">风险批准</div>
        <ApprovalLine a={gl.risk} plain={plain} />
      </div>
      <div className="gl-meta mono small dim portal-tech-only">
        快照指纹 {shortSha(gl.snapshot_sha256)}
        {gl.current ? '' : ' · 已过期'}
      </div>
    </div>
  )
}

