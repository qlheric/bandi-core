import { lazy, Suspense, useEffect, useId, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { NumberTicker } from './motion/NumberTicker'
import { SlidingIndicator } from './motion/SlidingIndicator'
import {
  AC_STATE,
  fmtTime,
  isValidEvidence,
  shortSha,
} from './portalHelpers'
import type {
  AcStatus,
  ApprovalView,
  Decision,
  EngagementView,
  PortalAttestation,
  SessionView,
} from './types'

export type PortalAct = (fn: () => Promise<unknown>, okText: string) => Promise<boolean>

export function PortalRail({
  pages,
  page,
  eng,
  session,
  isApprover,
  logoutBusy,
  logoutError,
  roleText,
  approvalRoleText,
  onLogout,
}: {
  pages: Array<{ key: string; titleZh: string; label: string; code: string }>
  page: string
  eng: EngagementView['engagement'] | undefined
  session: SessionView
  isApprover: boolean
  logoutBusy: boolean
  logoutError: string
  roleText: string
  approvalRoleText: string
  onLogout: () => void
}) {
  const navRef = useRef<HTMLElement>(null)

  return (
    <aside className="rail">
      <div className="brand-mark">BANDI // 客户验收门户</div>
      <div className="rail-id">
        <div className="rail-customer">{eng?.customer || '—'}</div>
        <div className="rail-title">{eng?.title || '项目加载中'}</div>
        <div className="rail-badges">
          <span className="badge badge-level" title="数据等级">
            DATA {eng?.data_level || '—'}
          </span>
          <span className={`badge ${isApprover ? 'badge-approver' : 'badge-reviewer'}`}>{roleText}</span>
          {approvalRoleText && <span className="badge badge-step">{approvalRoleText}</span>}
        </div>
      </div>
      <nav ref={navRef} className="rail-nav" aria-label="客户验收导航">
        <SlidingIndicator containerRef={navRef} activeKey={page} />
        {pages.map((p) => (
          <a key={p.key} href={`#${p.key}`} className={page === p.key ? 'is-active' : ''}>
            <span className="nav-code">{p.code}</span>
            <span className="nav-text">
              <strong>{p.titleZh}</strong>
              <small>{p.label}</small>
            </span>
          </a>
        ))}
      </nav>
      <div className="rail-user">
        <div className="mono dim">当前签署人</div>
        <div className="rail-user-name">{session.name || session.email}</div>
        <div className="mono dim small">{session.email}</div>
        <button type="button" className="btn btn-ghost" disabled={logoutBusy} onClick={onLogout}>
          {logoutBusy ? '退出中…' : '安全退出'}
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

export const SIGNATURE_MEANING_LABELS: Record<string, string> = {
  review: '技术/业务审阅确认（Review）',
  approval: '正式验收批准（Approval）',
  qa_release: '质量保证放行（QA Release）',
  risk_signoff: '风控/合规双签放行（Risk Sign-Off）',
  rejection: '明确驳回并留痕（Rejection）',
}

/** 21 CFR Part 11 §11.50 签名含义与三要素显现字段（遵循原生 label/select 语义绑定）。 */
export function SignatureMeaningField({
  value,
  onChange,
  signerName,
  decision = 'approved',
  disabled = false,
}: {
  value: string
  onChange: (next: string) => void
  signerName: string
  decision?: Decision
  disabled?: boolean
}) {
  const selectId = useId()
  const isReject = decision === 'rejected'
  const effective = isReject ? 'rejection' : value || 'approval'
  return (
    <div className="otp-flow" data-testid="part11-signature-manifestation">
      <label className="otp-input" htmlFor={selectId}>
        <span className="mono small dim">签名含义（21 CFR Part 11 §11.50）</span>
        <select
          id={selectId}
          className="input"
          value={effective}
          disabled={disabled || isReject}
          onChange={(e) => onChange(e.target.value)}
        >
          {isReject ? (
            <option value="rejection">{SIGNATURE_MEANING_LABELS.rejection}</option>
          ) : (
            <>
              <option value="approval">{SIGNATURE_MEANING_LABELS.approval}</option>
              <option value="review">{SIGNATURE_MEANING_LABELS.review}</option>
              <option value="qa_release">{SIGNATURE_MEANING_LABELS.qa_release}</option>
              <option value="risk_signoff">{SIGNATURE_MEANING_LABELS.risk_signoff}</option>
            </>
          )}
        </select>
      </label>
      <div className="mono small dim">
        三要素显现：签署人「{signerName || '当前签署人'}」 · 含义「{SIGNATURE_MEANING_LABELS[effective] || effective}」 · 提交时锚定 UTC 时间戳与快照 SHA
      </div>
    </div>
  )
}

/** 原生 <dialog> 客户签认二次确认弹窗（明示不可撤销归档与补偿路径，零 storage/外链）。 */
export function PortalConfirmDialog({
  open,
  kicker,
  title,
  description,
  detailNote,
  extraContent,
  confirmLabel,
  tone = 'ok',
  busy = false,
  confirmDisabled = false,
  onConfirm,
  onCancel,
}: {
  open: boolean
  kicker?: string
  title: string
  description: string
  detailNote?: string
  extraContent?: ReactNode
  confirmLabel: string
  tone?: 'ok' | 'bad'
  busy?: boolean
  confirmDisabled?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const cancelBtnRef = useRef<HTMLButtonElement>(null)
  const titleId = useId()

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open) {
      if (!dialog.open) dialog.showModal()
      if (tone === 'bad') cancelBtnRef.current?.focus()
    } else if (dialog.open) {
      dialog.close()
    }
  }, [open, tone])

  const handleClose = () => {
    const dialog = dialogRef.current
    if (dialog) dialog.returnValue = ''
    if (open) onCancel()
  }

  return (
    <dialog
      ref={dialogRef}
      className={`portal-dialog ${tone === 'bad' ? 'portal-dialog-danger' : ''}`}
      aria-labelledby={titleId}
      onClose={handleClose}
    >
      <div className="portal-dialog-head">
        <div>
          <div className="brand-mark">{kicker || 'BANDI // ACCEPTANCE CONFIRMATION'}</div>
          <h1 id={titleId} className="portal-dialog-title">
            {title}
          </h1>
        </div>
        <button
          type="button"
          className="btn btn-ghost"
          disabled={busy}
          onClick={() => dialogRef.current?.close()}
        >
          关闭
        </button>
      </div>
      <p className="portal-dialog-desc">{description}</p>
      {extraContent}
      {detailNote && <p className="portal-dialog-note mono small">{detailNote}</p>}
      <div className="portal-dialog-actions">
        <button
          ref={cancelBtnRef}
          type="button"
          className="btn btn-ghost"
          disabled={busy}
          onClick={() => dialogRef.current?.close()}
        >
          取消
        </button>
        <button
          type="button"
          className={`btn ${tone === 'bad' ? 'btn-bad' : 'btn-ok'}`}
          disabled={busy || confirmDisabled}
          onClick={onConfirm}
        >
          {busy ? '提交中…' : confirmLabel}
        </button>
      </div>
    </dialog>
  )
}

/** 邮箱 OTP 剩余有效期只读倒计时显示组件（仅作前端视觉提示，不自动重发/提交）。 */
export function OtpCountdown({ expiresAt }: { expiresAt: number | null }) {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (!expiresAt) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [expiresAt])

  if (!expiresAt) return null
  const remainSec = Math.max(0, Math.ceil((expiresAt - now) / 1000))
  const mm = String(Math.floor(remainSec / 60)).padStart(2, '0')
  const ss = String(remainSec % 60).padStart(2, '0')
  return (
    <div className={`mono small ${remainSec === 0 ? 'warn' : 'dim'}`} role="timer" aria-live="off">
      {remainSec > 0 ? `验证码剩余有效时间 ${mm}:${ss}` : '当前验证码已超时，请点击“重新发送邮箱验证码”'}
    </div>
  )
}

export function PortalTopbar({
  engagementId,
  snapshotSha,
  titleZh,
  titleEn,
  loading,
  streamState = 'connecting',
  theme,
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
  onToggleTheme: () => void
  onReload: () => void
}) {
  const streamLabel = streamState === 'live' ? '实时推送中' : streamState === 'fallback' ? '自动同步中' : '连接实时流…'
  return (
    <header className="topbar">
      <div>
        <div className="mono dim small">
          项目编号 · {engagementId}
          {snapshotSha ? ` · 当前快照 ${shortSha(snapshotSha)}` : ''}
        </div>
        <div className="page-title-row">
          <span className="page-title__zh">{titleZh}</span>
          <h1 className="page-title">{titleEn}</h1>
        </div>
      </div>
      <div className="topbar-actions">
        <span className="mono small dim" data-testid="portal-stream-status" aria-live="off">
          {streamLabel}
        </span>
        {loading && <span className="pulse mono">同步中…</span>}
        <button type="button" className="btn btn-ghost" onClick={onToggleTheme}>
          {theme === 'metallic' ? '深枪铁' : '浅钛灰'}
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

export function OverviewSummaryCards({
  view,
  session,
  nextStepText,
  covered,
  acTotal,
  validEvidence,
  pendingAcCount,
  rejectedAc = [],
  todoList,
  goLiveStateLabel,
}: {
  view: EngagementView
  session: SessionView
  nextStepText: string
  covered: number
  acTotal: number
  validEvidence: number
  pendingAcCount: number
  rejectedAc?: string[]
  todoList: string[]
  goLiveStateLabel: (state: string) => string
}) {
  const gl = view.approvals?.go_live
  const openCrCount = view.change_requests.filter((c) => c.status !== 'approved' && c.status !== 'rejected').length
  void session
  return (
    <>
      <Panel title="当前下一步" code="NXT">
        <div className="next-step">{nextStepText}</div>
      </Panel>

      <div className="metrics">
        <Metric
          label="验收标准覆盖"
          value={
            <>
              <NumberTicker value={covered} />/<NumberTicker value={acTotal} />
            </>
          }
          sub="已有有效证据的验收标准"
        />
        <Metric label="有效证据" value={<NumberTicker value={validEvidence} />} sub="客户可见且未失效" />
        <Metric label="待我批准的验收标准" value={<NumberTicker value={pendingAcCount} />} sub="待批准 / 需重审" />
        {rejectedAc.length > 0 && (
          <Metric
            label="已驳回验收标准"
            value={<NumberTicker value={rejectedAc.length} />}
            sub={rejectedAc.join('、')}
            tone="bad"
            testId="portal-metric-rejected"
          />
        )}
        <Metric label="进行中变更单" value={<NumberTicker value={openCrCount} />} sub="变更请求" />
      </div>

      <Panel title="Go-Live 批准" code="GOL" aside={gl && <StateChip state={gl.state} label={goLiveStateLabel(gl.state)} />}>
        {gl ? <GoLiveSteps gl={gl} /> : <Empty text="暂无 Go-Live 信息" />}
      </Panel>

      <Panel title="待办提示" code="TODO">
        {todoList.length ? <ul className="todo">{todoList.map((t) => <li key={t}>{t}</li>)}</ul> : <Empty text="没有待办事项" />}
      </Panel>
    </>
  )
}

const COMPLIANCE_PROFILE_LABEL: Record<string, string> = {
  standard: '标准工程合规',
  alcoa_plus: '医药 GxP ALCOA+',
  finance_strict: '金融严监管',
}

const DeliveryVerificationProofCard = lazy(() => import('./portalDeliveryProof'))

/** 客户侧只读能力与治理证明卡 + 懒加载交付验证与升级对比铁证（100% 来自独立 /api/portal/attestation，绝不改动审批快照） */
export function GovernanceAttestationCard({ attestation }: { attestation: PortalAttestation | null }) {
  if (!attestation) return null
  const pm = attestation.plugin_mount
  const rc = attestation.receipts_attestation
  const dv = attestation.delivery_verification_attestation
  const hasGovContent =
    pm.status !== 'none' ||
    attestation.compliance_profile !== 'standard' ||
    rc.data_quality_count > 0 ||
    rc.tool_run_count > 0
  const hasDeliveryProof = Boolean(
    dv &&
      (dv.golden_case_count > 0 ||
        dv.shadow_diff_count > 0 ||
        dv.verified_patch_count > 0 ||
        dv.invalidated_patch_count > 0 ||
        dv.status === 'corrupt' ||
        dv.status === 'degraded'),
  )
  if (!hasGovContent && !hasDeliveryProof) return null

  const statusTone =
    pm.status === 'corrupt' || rc.data_quality_blocking_count > 0 || rc.tool_run_blocking_count > 0
      ? 'rejected'
      : pm.status === 'active'
        ? 'approved'
        : 'pending'
  const statusText =
    pm.status === 'corrupt'
      ? '挂载校验异常'
      : pm.requires_local_only
        ? '本地隔离锁已生效'
        : pm.status === 'active'
          ? '能力包已验真'
          : '标准治理基线'

  return (
    <>
      {hasGovContent && (
        <Panel
          title="能力包与合规治理证明"
          code="GOV"
          aside={<StateChip state={statusTone} label={statusText} />}
        >
          <div className="mono small dim" style={{ marginBottom: '0.6rem' }}>
            合规口径：{COMPLIANCE_PROFILE_LABEL[attestation.compliance_profile] || attestation.compliance_profile}
            {pm.active_bundle_sha256 ? ` · 能力快照 ${shortSha(pm.active_bundle_sha256)}` : ''}
            {pm.requires_local_only ? ' · 仅本地模型隔离' : ''}
            {` · L3 独立复核：${rc.l3_acceptance ? '已签认' : '待签认'} · DBA 复核：${rc.dba_reviewed ? '已确认' : '待复核'}`}
          </div>
          {pm.status === 'corrupt' && (
            <div className="warn small" style={{ marginBottom: '0.6rem' }}>
              当前项目能力包快照完整性校验未通过，已暂停自动放行并通知交付团队核查。
            </div>
          )}
          {pm.plugins.length > 0 && (
            <ul className="todo" style={{ marginBottom: '0.6rem' }} data-testid="portal-attestation-plugins">
              {pm.plugins.map((p) => (
                <li key={`${p.plugin_id}@${p.version}`}>
                  <strong>{p.plugin_id}@{p.version}</strong>
                  {' · '}
                  <span className="mono small dim">
                    {p.plugin_kind === 'vertical' ? '行业合规包' : '工程专长包'} · sha {shortSha(p.content_sha256)} · {p.rubrics_count} 项清单
                    {p.requires_local_only ? ' · 仅本地模型执行' : ''}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <div className="mono small dim" data-testid="portal-attestation-receipts">
            数据体检回执：{rc.data_quality_count} 份{rc.data_quality_blocking_count > 0 ? `（阻塞 ${rc.data_quality_blocking_count}）` : '（0 阻塞）'}
            {' · '}
            工具验真回执：{rc.verified_tool_run_count}/{rc.tool_run_count} 份
            {rc.tool_run_blocking_count > 0 ? `（阻塞 ${rc.tool_run_blocking_count}）` : '（0 阻塞）'}
          </div>
        </Panel>
      )}

      {hasDeliveryProof && dv && (
        <Suspense fallback={null}>
          <DeliveryVerificationProofCard dv={dv} />
        </Suspense>
      )}
    </>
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
    <div className="panel loading-panel">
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

export function ApprovalLine({ a }: { a: ApprovalView | null }) {
  if (!a) return <span className="dim">尚无决定</span>
  const meaningText = a.signature_meaning ? SIGNATURE_MEANING_LABELS[a.signature_meaning] || a.signature_meaning : ''
  return (
    <span>
      <StateChip state={a.decision} label={a.decision === 'approved' ? '批准' : '驳回'} />{' '}
      <span className="mono small">
        {a.signer_display_name || a.approver} · {fmtTime(a.at)}
        {meaningText ? ` · ${meaningText}` : ''}
      </span>
    </span>
  )
}

export function GoLiveSteps({ gl }: { gl: EngagementView['approvals']['go_live'] }) {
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
        快照指纹 {shortSha(gl.snapshot_sha256)}
        {gl.current ? '' : ' · 已过期'}
      </div>
    </div>
  )
}

export function ArdDocumentCard({ ard }: { ard: NonNullable<EngagementView['ard']> }) {
  return (
    <Panel title={`需求文档 ARD v${ard.version}`} code="ARD" aside={<StateChip state={ard.status} />}>
      <dl className="ard">
        <dt>问题</dt>
        <dd>{ard.problem || '—'}</dd>
        <dt>范围</dt>
        <dd>{ard.scope || '—'}</dd>
        <dt>非目标</dt>
        <dd>{ard.non_goals?.length ? <ul>{ard.non_goals.map((g) => <li key={g}>{g}</li>)}</ul> : '—'}</dd>
        <dt>假设</dt>
        <dd>
          {ard.assumptions?.length ? (
            <ul>
              {ard.assumptions.map((a, i) => (
                <li key={i}>
                  {Object.entries(a).map(([k, v]) => (
                    <span key={k} className="kv">
                      <span className="mono dim">{k}</span> {String(v)}
                    </span>
                  ))}
                </li>
              ))}
            </ul>
          ) : (
            '—'
          )}
        </dd>
      </dl>
    </Panel>
  )
}

export function EvidencePage({ view }: { view: EngagementView }) {
  const items = view.evidence
  return (
    <Panel
      title="客户可见证据"
      code="EVD"
      aside={
        <span className="mono small dim">
          {items.filter(isValidEvidence).length} 有效 / {items.length} 总计
        </span>
      }
    >
      {items.length === 0 ? (
        <Empty text="暂无客户可见证据" />
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>类型</th>
                <th>引用</th>
                <th>关联 AC</th>
                <th>SHA-256</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {items.map((e) => {
                const invalid = !isValidEvidence(e)
                return (
                  <tr key={e.evidence_id} className={invalid ? 'is-invalid' : ''}>
                    <td className="mono">{e.kind}</td>
                    <td className="mono break">{e.ref}</td>
                    <td className="mono">{(e.ac_ids || []).join(', ') || '—'}</td>
                    <td className="mono" title="前 12 位">
                      {shortSha(e.sha256)}
                    </td>
                    <td>{invalid ? <StateChip state="invalidated" label="已作废" /> : <StateChip state="valid" label="有效" />}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      <details className="offline-verify-guide" data-testid="portal-offline-verify-guide">
        <summary className="mono small dim">审计师离线验签指引（断网独立核验交付包）</summary>
        <p className="small dim">
          收到 FDE 导出的脱敏交接包或 ALCOA+ 合规包后，可在完全断网的机器上用零依赖原生 Rust 单二进制独立核验
          SHA-256 清单、事件哈希链与零外链纯度：
        </p>
        <pre className="mono small">bandi-edge verify-bundle handover-pack.zip</pre>
      </details>
    </Panel>
  )
}

export function AcRow({
  acId,
  statement,
  verification,
  status,
  canDecide,
  signerName,
  act,
  snapshotSha,
  onDecide,
}: {
  acId: string
  statement: string
  verification: string
  status?: AcStatus
  canDecide: boolean
  signerName: string
  act: PortalAct
  snapshotSha: string
  onDecide: (
    acId: string,
    snapshotSha: string,
    decision: Decision,
    comment: string,
    meaning: string,
    signerName: string,
  ) => Promise<unknown>
}) {
  const [comment, setComment] = useState('')
  const [meaning, setMeaning] = useState('approval')
  const [busy, setBusy] = useState(false)
  const [pendingDecision, setPendingDecision] = useState<Decision | null>(null)
  const state = status?.state || 'pending'
  const isDecided = state === 'approved' || state === 'rejected'

  const decide = async (decision: Decision) => {
    if (decision === 'rejected' && !comment.trim()) return
    setBusy(true)
    const chosenMeaning = decision === 'rejected' ? 'rejection' : meaning
    const ok = await act(
      () => onDecide(acId, snapshotSha, decision, comment.trim(), chosenMeaning, signerName),
      `${acId} 已${decision === 'approved' ? '批准' : '驳回'}`,
    )
    setBusy(false)
    setPendingDecision(null)
    if (ok) setComment('')
  }

  return (
    <div className={`ac-row is-${state}`} data-testid={`ac-row-${acId}`}>
      <div className="ac-id mono">{acId}</div>
      <div className="ac-main">
        <div className="ac-statement">{statement}</div>
        <div className="mono small dim">验证方式：{verification || '—'}</div>
        <div className="ac-status">
          <StateChip state={state} label={AC_STATE[state] || state} />{' '}
          {status?.inherited && (
            <span className="mono small dim" title={`沿用快照 ${status.inherited_from_snapshot || ''}`}>
              （内容未变 · 沿用已审结论）{' '}
            </span>
          )}
          {status?.latest && (
            <span className="mono small dim">
              {status.latest.signer_display_name || status.latest.approver} · {fmtTime(status.latest.at)}
              {status.latest.signature_meaning
                ? ` · ${SIGNATURE_MEANING_LABELS[status.latest.signature_meaning] || status.latest.signature_meaning}`
                : ''}
            </span>
          )}
        </div>
        {status?.latest?.comment && (
          <div className={`ac-comment is-${status.latest.decision}`} data-testid={`ac-comment-${acId}`}>
            <span className="mono small dim">
              {status.latest.decision === 'rejected' ? '驳回原因：' : '审阅备注：'}
            </span>
            {status.latest.comment}
          </div>
        )}
      </div>
      {canDecide && (
        <div className="ac-actions">
          <input
            className="input"
            placeholder={isDecided ? '当前版本已归档决定' : '备注（驳回请写原因）'}
            value={comment}
            disabled={busy || isDecided}
            onChange={(e) => setComment(e.target.value)}
            maxLength={2000}
          />
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-ok"
              disabled={busy || isDecided}
              title={isDecided ? '当前版本已归档决定，内容更新后自动解锁重审' : undefined}
              onClick={() => setPendingDecision('approved')}
            >
              批准
            </button>
            <button
              type="button"
              className="btn btn-bad"
              disabled={busy || isDecided}
              title={isDecided ? '当前版本已归档决定，内容更新后自动解锁重审' : undefined}
              onClick={() => setPendingDecision('rejected')}
            >
              驳回
            </button>
          </div>
          {isDecided && (
            <div className="mono small dim">当前版本已归档决定，内容更新并重发后自动解锁重审</div>
          )}
          <PortalConfirmDialog
            open={pendingDecision !== null}
            title={pendingDecision === 'rejected' ? `确认驳回 ${acId}` : `确认批准 ${acId}`}
            description={
              pendingDecision === 'rejected'
                ? '驳回意见将绑定当前快照并写入不可篡改审批记录，无法直接撤销；需交付顾问整改并发布新版本快照后重新审阅。'
                : '批准决定将绑定当前快照并写入不可篡改归档记录，不可直接撤销；如需调整须提交变更请求（CR）或由交付顾问发布新版本重审。'
            }
            extraContent={
              pendingDecision && (
                <>
                  <SignatureMeaningField
                    value={meaning}
                    onChange={setMeaning}
                    signerName={signerName}
                    decision={pendingDecision}
                    disabled={busy}
                  />
                  <label className="otp-input">
                    <span className="mono small dim">
                      {pendingDecision === 'rejected' ? '驳回原因（必填）' : '审阅备注（可选）'}
                    </span>
                    <textarea
                      className="input"
                      rows={2}
                      placeholder={pendingDecision === 'rejected' ? '请填写具体驳回原因' : '可选填审阅意见'}
                      value={comment}
                      disabled={busy}
                      maxLength={2000}
                      data-testid={`ac-dialog-comment-${acId}`}
                      onChange={(e) => setComment(e.target.value)}
                    />
                  </label>
                  {pendingDecision === 'rejected' && !comment.trim() && (
                    <div className="mono small warn" role="alert">驳回必须填写原因后方可提交</div>
                  )}
                </>
              )
            }
            detailNote={`快照指纹 ${shortSha(snapshotSha)}${comment.trim() ? `\n备注：${comment.trim()}` : ' · 未填备注'}`}
            confirmLabel={pendingDecision === 'rejected' ? '确认驳回并归档' : '确认批准并归档'}
            tone={pendingDecision === 'rejected' ? 'bad' : 'ok'}
            busy={busy}
            confirmDisabled={pendingDecision === 'rejected' && !comment.trim()}
            onConfirm={() => pendingDecision && void decide(pendingDecision)}
            onCancel={() => !busy && setPendingDecision(null)}
          />
        </div>
      )}
    </div>
  )
}

