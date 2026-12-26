import { useEffect, useId, useRef, useState } from 'react'
import type { DragEvent, FormEvent, ReactNode } from 'react'
import { AnimatePresence, m } from 'motion/react'
import * as api from './api'
import { NumberTicker } from './motion/NumberTicker'
import { SlidingIndicator } from './motion/SlidingIndicator'
import { MOTION_TRANSITIONS, MOTION_VARIANTS } from './motion/tokens'
import {
  approvalRoleLabel,
  CR_STATUS,
  fmtBytes,
  fmtTime,
  formatPortalError,
  isValidEvidence,
  RISK_TIER,
  shortSha,
  UPLOAD_STATUS,
} from './portalHelpers'
import type {
  ApprovalView,
  ChangeRequest,
  CrDraft,
  Decision,
  EngagementView,
  PortalAttestation,
  PortalUpload,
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
          disabled={busy}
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
  return (
    <AnimatePresence>
      {flash && (
        <m.div
          key={`${flash.kind}:${flash.text}`}
          className={`flash ${flash.kind === 'ok' ? 'is-ok' : 'is-bad'}`}
          role="status"
          data-testid="portal-flash-toast"
          initial={MOTION_VARIANTS.flash.initial}
          animate={MOTION_VARIANTS.flash.animate}
          exit={MOTION_VARIANTS.flash.exit}
        >
          <m.span
            className="flash-glyph"
            aria-hidden="true"
            initial={{ scale: 0.65, opacity: 0 }}
            animate={{ scale: 1, opacity: 1 }}
            transition={MOTION_TRANSITIONS.snappy}
          >
            {flash.kind === 'ok' ? '✓' : '!'}
          </m.span>
          <span>{flash.text}</span>
          <button type="button" className="flash-close" aria-label="关闭提示" onClick={onClose}>
            ×
          </button>
        </m.div>
      )}
    </AnimatePresence>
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
    <m.div
      key={pageKey}
      className="portal-stage"
      initial={hasPaintedRef.current ? MOTION_VARIANTS.pageSwap.initial : false}
      animate={MOTION_VARIANTS.pageSwap.animate}
    >
      {children}
    </m.div>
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

/** 客户侧只读能力与治理证明卡（仅展示脱敏标识/哈希/隔离锁与回执聚合计数，严禁暴露 Rubric 正文或供应商细节） */
export function GovernanceAttestationCard({ attestation }: { attestation: PortalAttestation | null }) {
  if (!attestation) return null
  const pm = attestation.plugin_mount
  const rc = attestation.receipts_attestation
  const hasContent =
    pm.status !== 'none' ||
    attestation.compliance_profile !== 'standard' ||
    rc.data_quality_count > 0 ||
    rc.tool_run_count > 0
  if (!hasContent) return null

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
    <m.span
      key={state || 'none'}
      className={`chip chip-${state || 'none'}`}
      initial={false}
      animate={{ scale: 1, opacity: 1 }}
      transition={MOTION_TRANSITIONS.snappy}
    >
      {label || state || '—'}
    </m.span>
  )
}

export function Metric({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="metric">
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

export function ChangeRequestList({
  view,
  session,
  act,
}: {
  view: EngagementView
  session: SessionView
  act: PortalAct
}) {
  const items = view.change_requests
  return (
    <Panel title="变更请求（CR）" code="CR" aside={<span className="mono small dim">{items.length} 条</span>}>
      {items.length === 0 ? (
        <Empty text="还没有变更请求" />
      ) : (
        <div className="cr-list">
          {items.map((cr) => (
            <CrCard key={cr.cr_id} cr={cr} session={session} act={act} />
          ))}
        </div>
      )}
    </Panel>
  )
}

function CrCard({ cr, session, act }: { cr: ChangeRequest; session: SessionView; act: PortalAct }) {
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [pendingDecision, setPendingDecision] = useState<Decision | null>(null)
  const isApprover = session.role === 'client_approver'
  const ownCr = cr.submitted_by_email === session.email
  const canDecide = isApprover && cr.status === 'pending_approval' && !ownCr

  const decide = async (decision: Decision) => {
    setBusy(true)
    const ok = await act(
      () => api.decideChangeRequest(cr.cr_id, decision, session.approval_role, comment.trim()),
      `CR「${cr.title}」已${decision === 'approved' ? '批准' : '驳回'}`,
    )
    setBusy(false)
    setPendingDecision(null)
    if (ok) setComment('')
  }

  return (
    <article className={`cr-card is-${cr.status}`}>
      <header className="cr-head">
        <div>
          <div className="cr-title">{cr.title}</div>
          <div className="mono small dim">
            {cr.cr_id} · 提交于 {fmtTime(cr.created_at)}
            {ownCr ? ' · 本人提交' : ''}
          </div>
        </div>
        <StateChip state={cr.status} label={CR_STATUS[cr.status] || cr.status} />
      </header>
      <p className="cr-desc">{cr.description}</p>
      <dl className="cr-meta">
        {cr.rationale && (
          <>
            <dt>理由</dt>
            <dd>{cr.rationale}</dd>
          </>
        )}
        {cr.expected_date && (
          <>
            <dt>期望日期</dt>
            <dd className="mono">{cr.expected_date}</dd>
          </>
        )}
        <dt>影响 AC</dt>
        <dd className="mono">{cr.affected_ac_ids.length ? cr.affected_ac_ids.join(', ') : '—'}</dd>
        <dt>风险分档</dt>
        <dd>{RISK_TIER[cr.risk_tier] ?? cr.risk_tier}</dd>
        {cr.impact_analysis && (
          <>
            <dt>影响评估</dt>
            <dd>{cr.impact_analysis}</dd>
          </>
        )}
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
          <input
            className="input"
            placeholder="决定备注（可选）"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            maxLength={2000}
          />
          <div className="btn-row">
            <button type="button" className="btn btn-ok" disabled={busy} onClick={() => setPendingDecision('approved')}>
              批准{session.approval_role ? `（${approvalRoleLabel(session.approval_role)}）` : ''}
            </button>
            <button type="button" className="btn btn-bad" disabled={busy} onClick={() => setPendingDecision('rejected')}>
              驳回
            </button>
          </div>
          <PortalConfirmDialog
            open={pendingDecision !== null}
            title={pendingDecision === 'rejected' ? `确认驳回变更单 ${cr.cr_id}` : `确认批准变更单 ${cr.cr_id}`}
            description={
              pendingDecision === 'rejected'
                ? '驳回意见将写入不可篡改审批账本，不可直接撤销；变更请求将终止。'
                : '批准决定将写入不可篡改审批账本，并按风险档位推进变更单生效。'
            }
            detailNote={`${cr.title}${comment.trim() ? ` · 备注：${comment.trim().slice(0, 80)}` : ' · 未填备注'}`}
            confirmLabel={pendingDecision === 'rejected' ? '确认驳回变更单' : '确认批准变更单'}
            tone={pendingDecision === 'rejected' ? 'bad' : 'ok'}
            busy={busy}
            onConfirm={() => pendingDecision && void decide(pendingDecision)}
            onCancel={() => !busy && setPendingDecision(null)}
          />
        </div>
      )}
      {isApprover && cr.status === 'pending_approval' && ownCr && (
        <div className="mono small dim">本人提交的 CR 不能由本人批准</div>
      )}
    </article>
  )
}

const EMPTY_DRAFT: CrDraft = { title: '', description: '', rationale: '', expected_date: '', affected_ac_ids: [] }

export function ChangeRequestForm({ view, act }: { view: EngagementView; act: PortalAct }) {
  const [draft, setDraft] = useState<CrDraft>(EMPTY_DRAFT)
  const [busy, setBusy] = useState(false)
  const acIds = view.acceptance.map((a) => a.ac_id).filter(Boolean)

  const toggleAc = (id: string) => {
    setDraft((d) => ({
      ...d,
      affected_ac_ids: d.affected_ac_ids.includes(id)
        ? d.affected_ac_ids.filter((x) => x !== id)
        : [...d.affected_ac_ids, id],
    }))
  }

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!draft.title.trim() || !draft.description.trim()) return
    setBusy(true)
    const ok = await act(
      () =>
        api.submitChangeRequest({
          ...draft,
          title: draft.title.trim(),
          description: draft.description.trim(),
          rationale: draft.rationale.trim(),
        }),
      '变更请求已提交，等待 FDE 评估',
    )
    setBusy(false)
    if (ok) setDraft(EMPTY_DRAFT)
  }

  return (
    <Panel title="提交变更请求" code="NEW">
      <form className="form" onSubmit={(e) => void onSubmit(e)}>
        <label>
          <span>标题 *</span>
          <input
            className="input"
            required
            maxLength={200}
            value={draft.title}
            onChange={(e) => setDraft({ ...draft, title: e.target.value })}
          />
        </label>
        <label>
          <span>描述 *</span>
          <textarea
            className="input"
            required
            rows={4}
            maxLength={5000}
            value={draft.description}
            onChange={(e) => setDraft({ ...draft, description: e.target.value })}
          />
        </label>
        <label>
          <span>理由</span>
          <textarea
            className="input"
            rows={2}
            maxLength={5000}
            value={draft.rationale}
            onChange={(e) => setDraft({ ...draft, rationale: e.target.value })}
          />
        </label>
        <label>
          <span>期望日期</span>
          <input
            className="input"
            type="date"
            value={draft.expected_date}
            onChange={(e) => setDraft({ ...draft, expected_date: e.target.value })}
          />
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

export function UploadZone({
  view,
  notify,
  reload,
}: {
  view: EngagementView
  notify: (kind: 'ok' | 'bad', text: string) => void
  reload: () => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [last, setLast] = useState<PortalUpload | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const dragDepthRef = useRef(0)

  const onPick = async (file: File | undefined) => {
    if (!file) return
    setBusy(true)
    try {
      const res = await api.uploadFile(file)
      setLast(res.upload)
      if (res.upload.status === 'clean') notify('ok', `「${res.upload.original_filename}」上传并扫描通过`)
      else notify('bad', `「${res.upload.original_filename}」已接收，但状态为：${UPLOAD_STATUS[res.upload.status] || res.upload.status}`)
      await reload()
    } catch (err) {
      notify('bad', `上传失败：${formatPortalError(err)}`)
    } finally {
      setBusy(false)
      if (inputRef.current) inputRef.current.value = ''
    }
  }

  const onDragEnter = (ev: DragEvent<HTMLLabelElement>) => {
    ev.preventDefault()
    ev.stopPropagation()
    if (busy) return
    dragDepthRef.current += 1
    setDragging(true)
  }

  const onDragOver = (ev: DragEvent<HTMLLabelElement>) => {
    ev.preventDefault()
    ev.stopPropagation()
    if (!busy && ev.dataTransfer) {
      ev.dataTransfer.dropEffect = 'copy'
      if (!dragging) setDragging(true)
    }
  }

  const onDragLeave = (ev: DragEvent<HTMLLabelElement>) => {
    ev.preventDefault()
    ev.stopPropagation()
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1)
    if (dragDepthRef.current === 0) setDragging(false)
  }

  const onDrop = (ev: DragEvent<HTMLLabelElement>) => {
    ev.preventDefault()
    ev.stopPropagation()
    dragDepthRef.current = 0
    setDragging(false)
    if (busy) return
    const file = ev.dataTransfer?.files?.[0]
    if (file) void onPick(file)
  }

  return (
    <Panel title="文件上传" code="UPL" aside={<span className="mono small dim">≤25MB · {api.ALLOWED_EXTENSIONS.join(' ')}</span>}>
      <label
        className={`dropzone ${busy ? 'is-busy' : ''} ${dragging ? 'is-dragging' : ''}`}
        onDragEnter={onDragEnter}
        onDragOver={onDragOver}
        onDragLeave={onDragLeave}
        onDrop={onDrop}
      >
        <input
          ref={inputRef}
          type="file"
          accept={api.ALLOWED_EXTENSIONS.join(',')}
          disabled={busy}
          onChange={(e) => void onPick(e.target.files?.[0])}
        />
        <span className="mono">
          {busy
            ? '上传并安全扫描中…'
            : dragging
              ? '松开鼠标立即上传并进入隔离区安全扫描'
              : '拖拽文件至此或点击选择文件上传（上传后进入隔离区扫描）'}
        </span>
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
            <thead>
              <tr>
                <th>文件</th>
                <th>大小</th>
                <th>状态</th>
                <th>SHA-256</th>
                <th>时间</th>
                <th></th>
              </tr>
            </thead>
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
                  <td>
                    {u.status === 'clean' ? (
                      <a className="link" href={api.uploadDownloadUrl(u.upload_id)}>
                        下载
                      </a>
                    ) : (
                      <span className="dim small">不可下载</span>
                    )}
                  </td>
                </tr>
              ))}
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

/** v2.4.0 三重防误操作 Go-Live 驳回区：仅轮到当前审批人时可见 + 必填理由≥10字 + 不可逆快照终结二次弹窗。 */
export function GoLiveRejectBox({
  snapshotSha,
  stepLabel,
  act,
}: {
  snapshotSha: string
  stepLabel: string
  act: PortalAct
}) {
  const [openForm, setOpenForm] = useState(false)
  const [reason, setReason] = useState('')
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const trimmed = reason.trim()
  const validReason = trimmed.length >= 10

  const doReject = async () => {
    if (busy || !validReason) return
    setBusy(true)
    const ok = await act(
      () => api.decideGoLive(snapshotSha, 'rejected', trimmed, '', '', 'rejection'),
      `已以${stepLabel}身份驳回当前快照的 Go-Live 申请`,
    )
    setBusy(false)
    setConfirmOpen(false)
    if (ok) {
      setReason('')
      setOpenForm(false)
    }
  }

  return (
    <div style={{ marginTop: '0.75rem', paddingTop: '0.65rem', borderTop: '1px dashed var(--line)' }}>
      {!openForm ? (
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => setOpenForm(true)}
          data-testid="golive-open-reject-btn"
        >
          以{stepLabel}身份驳回本次上线（需填原因）
        </button>
      ) : (
        <div className="otp-flow" data-testid="golive-reject-box">
          <label className="otp-input">
            <span className="mono small dim">驳回原因（必填，至少 10 个字；将永久记入不可篡改审批账本）</span>
            <input
              className="input"
              placeholder="请写明整改要求或风险阻断项（≥10字）…"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={2000}
              disabled={busy}
              data-testid="golive-reject-reason-input"
            />
          </label>
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-bad"
              disabled={busy || !validReason}
              onClick={() => setConfirmOpen(true)}
              data-testid="golive-reject-submit-btn"
            >
              {busy ? '提交中…' : `确认驳回（${trimmed.length}/10 字）`}
            </button>
            <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => setOpenForm(false)}>
              取消
            </button>
          </div>
          <PortalConfirmDialog
            open={confirmOpen}
            title={`不可逆操作：以${stepLabel}身份驳回 Go-Live`}
            description="驳回后当前已发布快照（Snapshot）的上线审批流将立即终止且无法恢复；FDE 团队必须完成整改并重新发布新版本快照后方可重新发起审批。"
            detailNote={`快照指纹 ${shortSha(snapshotSha)} · 签名含义：${SIGNATURE_MEANING_LABELS.rejection} · 驳回原因：${trimmed.slice(0, 100)}`}
            confirmLabel="确认永久驳回本次快照"
            tone="bad"
            busy={busy}
            onConfirm={() => void doReject()}
            onCancel={() => !busy && setConfirmOpen(false)}
          />
        </div>
      )}
    </div>
  )
}
