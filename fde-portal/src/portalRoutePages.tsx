import { lazy, Suspense, useEffect, useId, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import * as api from './api'
import { computeAcFingerprint, reconcileDraftOnRefresh, type DraftAcDecision } from './portalDraftBag'
import { AC_STATE, approvalRoleLabel, fmtTime, GO_LIVE_STATE, isValidEvidence, shortSha } from './portalHelpers'
import { Empty, GoLiveSteps, LoadingPanel, Panel, StateChip } from './portalPages'
import type { PortalAct } from './portalPages'
import type { AcStatus, Decision, EngagementView, PortalAttestation, SessionView } from './types'

const ArdDocumentCard = lazy(() => import('./portalRequestsPanels').then((m) => ({ default: m.ArdDocumentCard })))
const GoLiveRejectBox = lazy(() => import('./portalRequestsPanels').then((m) => ({ default: m.GoLiveRejectBox })))
const OfflineGoLiveForm = lazy(() => import('./PortalAccountPanel').then((m) => ({ default: m.OfflineGoLiveForm })))

export const SIGNATURE_MEANING_LABELS: Record<string, string> = {
  review: '技术/业务审阅确认（Review）',
  approval: '正式验收批准（Approval）',
  qa_release: '质量保证放行（QA Release）',
  risk_signoff: '风控/合规双签放行（Risk Sign-Off）',
  rejection: '明确驳回并留痕（Rejection）',
}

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
                    <td
                      className="mono"
                      title={e.sha256 ? `完整 SHA-256：${e.sha256}` : '无 SHA-256'}
                      data-full-sha256={e.sha256 || ''}
                    >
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
  signoffBlocked,
  signerName,
  act,
  snapshotSha,
  stagedDraft,
  onStageDraft,
  onRemoveDraft,
  onDecide,
}: {
  acId: string
  statement: string
  verification: string
  status?: AcStatus
  canDecide: boolean
  signoffBlocked?: boolean
  signerName: string
  act: PortalAct
  snapshotSha: string
  stagedDraft?: DraftAcDecision
  onStageDraft?: (acId: string, decision: Decision, comment: string, meaning: string) => void
  onRemoveDraft?: (acId: string) => void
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
  const [lockedSnapshotSha, setLockedSnapshotSha] = useState('')
  const state = status?.state || 'pending'
  const isDecided = state === 'approved' || state === 'rejected'
  const effectiveSha = lockedSnapshotSha || snapshotSha
  const shaDrifted = Boolean(pendingDecision && lockedSnapshotSha && lockedSnapshotSha !== snapshotSha)

  const openConfirm = (decision: Decision) => {
    setLockedSnapshotSha(snapshotSha)
    setPendingDecision(decision)
  }

  const decide = async (decision: Decision) => {
    if (decision === 'rejected' && !comment.trim()) return
    if (signoffBlocked) return
    setBusy(true)
    const chosenMeaning = decision === 'rejected' ? 'rejection' : meaning
    const ok = await act(
      () => onDecide(acId, effectiveSha, decision, comment.trim(), chosenMeaning, signerName),
      `${acId} 已${decision === 'approved' ? '批准' : '驳回'}`,
    )
    setBusy(false)
    setPendingDecision(null)
    setLockedSnapshotSha('')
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
              disabled={busy || isDecided || Boolean(signoffBlocked)}
              title={
                signoffBlocked
                  ? '环境真伪披露暂无法核实，请先重试加载后再签认'
                  : isDecided
                    ? '当前版本已归档决定，内容更新后自动解锁重审'
                    : undefined
              }
              onClick={() => openConfirm('approved')}
            >
              批准
            </button>
            <button
              type="button"
              className="btn btn-bad"
              disabled={busy || isDecided || Boolean(signoffBlocked)}
              title={
                signoffBlocked
                  ? '环境真伪披露暂无法核实，请先重试加载后再签认'
                  : isDecided
                    ? '当前版本已归档决定，内容更新后自动解锁重审'
                    : undefined
              }
              onClick={() => openConfirm('rejected')}
            >
              驳回
            </button>
          </div>
          {!isDecided && onStageDraft && (
            <div className="btn-row" data-testid={`ac-draft-controls-${acId}`}>
              <button
                type="button"
                className={`btn btn-ghost ${stagedDraft?.decision === 'approved' ? 'is-staged-ok' : ''}`}
                disabled={busy || Boolean(signoffBlocked)}
                onClick={() => onStageDraft(acId, 'approved', comment.trim(), meaning)}
                data-testid={`ac-stage-approve-${acId}`}
              >
                {stagedDraft?.decision === 'approved' ? '✓ 已暂存认可' : '暂存认可'}
              </button>
              <button
                type="button"
                className={`btn btn-ghost ${stagedDraft?.decision === 'rejected' ? 'is-staged-bad' : ''}`}
                disabled={busy || Boolean(signoffBlocked) || !comment.trim()}
                title={!comment.trim() ? '暂存驳回须先在上方填写原因' : '加入草稿袋统一提交'}
                onClick={() => onStageDraft(acId, 'rejected', comment.trim(), 'rejection')}
                data-testid={`ac-stage-reject-${acId}`}
              >
                {stagedDraft?.decision === 'rejected' ? '✓ 已暂存驳回' : '暂存驳回'}
              </button>
              {stagedDraft && onRemoveDraft && (
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => onRemoveDraft(acId)}
                  data-testid={`ac-unstage-${acId}`}
                >
                  移出草稿袋
                </button>
              )}
            </div>
          )}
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
                  {shaDrifted && (
                    <div className="mono small warn" role="alert">
                      提示：您打开确认框后交付顾问已发布新版快照，当前锁定指纹已过期，请取消并刷新核对最新版。
                    </div>
                  )}
                </>
              )
            }
            detailNote={`锁定快照指纹 ${shortSha(effectiveSha)}${comment.trim() ? `\n备注：${comment.trim()}` : ' · 未填备注'}`}
            confirmLabel={pendingDecision === 'rejected' ? '确认驳回并归档' : '确认批准并归档'}
            tone={pendingDecision === 'rejected' ? 'bad' : 'ok'}
            busy={busy}
            confirmDisabled={Boolean(signoffBlocked) || shaDrifted || (pendingDecision === 'rejected' && !comment.trim())}
            onConfirm={() => pendingDecision && void decide(pendingDecision)}
            onCancel={() => {
              if (!busy) {
                setPendingDecision(null)
                setLockedSnapshotSha('')
              }
            }}
          />
        </div>
      )}
    </div>
  )
}

export function RequirementsPage({
  view,
  session,
  attestation = null,
  act,
  signoffBlocked,
}: {
  view: EngagementView
  session: SessionView
  attestation?: PortalAttestation | null
  act: PortalAct
  signoffBlocked: boolean
}) {
  const ard = view.ard
  const isApprover = session.role === 'client_approver'
  const statuses = view.approvals?.ac_statuses || {}

  // 纯内存审阅草稿袋（零浏览器持久化存储）：支持逐条暂存后单事务批签，严禁一键全批
  const [drafts, setDrafts] = useState<Record<string, DraftAcDecision>>({})
  const [staleIds, setStaleIds] = useState<string[]>([])
  const [batchOpen, setBatchOpen] = useState(false)
  const [batchBusy, setBatchBusy] = useState(false)
  const [batchLockedSha, setBatchLockedSha] = useState('')
  const [honestyAck, setHonestyAck] = useState(false)
  const prevViewRef = useRef<EngagementView | null>(null)

  useEffect(() => {
    if (prevViewRef.current && prevViewRef.current !== view) {
      setDrafts((cur) => {
        if (Object.keys(cur).length === 0) return cur
        const res = reconcileDraftOnRefresh(cur, prevViewRef.current, view)
        if (res.staleReReviewIds.length > 0) {
          setStaleIds(res.staleReReviewIds)
        }
        return res.drafts
      })
    }
    prevViewRef.current = view
  }, [view])

  const stagedList = useMemo(() => Object.values(drafts), [drafts])
  const approveCount = stagedList.filter((d) => d.decision === 'approved').length
  const rejectCount = stagedList.filter((d) => d.decision === 'rejected').length
  const honestyRequired = Boolean(attestation?.honesty_disclosure?.honesty_banner_required)
  const batchShaDrifted = Boolean(batchOpen && batchLockedSha && batchLockedSha !== view.snapshot_sha256)

  const stageDraft = (acId: string, decision: Decision, comment: string, meaning: string) => {
    if (decision === 'rejected' && !comment.trim()) return
    const fp = computeAcFingerprint(view, acId)
    setDrafts((prev) => ({
      ...prev,
      [acId]: { acId, decision, comment: comment.trim(), signatureMeaning: decision === 'rejected' ? 'rejection' : meaning, acFingerprint: fp },
    }))
    setStaleIds((prev) => prev.filter((id) => id !== acId))
  }

  const removeDraft = (acId: string) => {
    setDrafts((prev) => {
      const next = { ...prev }
      delete next[acId]
      return next
    })
  }

  const submitBatch = async () => {
    if (batchBusy || stagedList.length === 0 || signoffBlocked || batchShaDrifted) return
    if (honestyRequired && !honestyAck) return
    setBatchBusy(true)
    const ok = await act(
      () =>
        api.decideAcBatch(
          batchLockedSha || view.snapshot_sha256,
          stagedList.map((d) => ({
            ac_id: d.acId,
            decision: d.decision,
            comment: d.comment,
            signature_meaning: d.signatureMeaning,
          })),
          honestyAck,
        ),
      `已按单事务统一提交 ${stagedList.length} 条验收决定（认可 ${approveCount} / 驳回 ${rejectCount}）`,
    )
    setBatchBusy(false)
    if (ok) {
      setDrafts({})
      setStaleIds([])
      setBatchOpen(false)
      setHonestyAck(false)
      setBatchLockedSha('')
    }
  }

  if (!ard) {
    return (
      <Panel title="需求文档（ARD）" code="ARD">
        <Empty text="交付顾问尚未发布需求文档" />
      </Panel>
    )
  }

  return (
    <div className="grid">
      <Suspense fallback={null}><ArdDocumentCard ard={ard} /></Suspense>
      {staleIds.length > 0 && (
        <div className="flash is-bad" role="alert" data-testid="portal-draft-stale-banner">
          <span>以下条款或证据已更新，已从草稿袋移出，请重新审阅：{staleIds.join('、')}</span>
        </div>
      )}
      <Panel
        title="验收标准（AC）"
        code="AC"
        aside={
          <span className="mono small dim">
            {isApprover ? '可逐条拍板，或暂存草稿袋后统一提交' : '只读（Reviewer）'}
          </span>
        }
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
                signoffBlocked={signoffBlocked}
                signerName={session.name || session.email}
                act={act}
                snapshotSha={view.snapshot_sha256}
                stagedDraft={drafts[ac.ac_id]}
                onStageDraft={isApprover ? stageDraft : undefined}
                onRemoveDraft={isApprover ? removeDraft : undefined}
                onDecide={(acId, snapshotSha, decision, comment, chosenMeaning, signer) =>
                  api.decideAc(acId, snapshotSha, decision, comment, chosenMeaning, signer)
                }
              />
            ))}
          </div>
        )}
        {isApprover && stagedList.length > 0 && (
          <div className="draft-bag-bar" data-testid="portal-draft-bag">
            <div>
              <strong>审阅草稿袋（纯内存暂存）</strong>
              <span className="small dim">
                {' '}· 已暂存认可 {approveCount} 条 / 驳回 {rejectCount} 条（需逐条点击暂存，不提供一键全批）
              </span>
            </div>
            <div className="btn-row">
              <button
                type="button"
                className="btn btn-ghost"
                disabled={batchBusy}
                onClick={() => setDrafts({})}
                data-testid="portal-draft-clear-btn"
              >
                清空草稿袋
              </button>
              <button
                type="button"
                className="btn btn-ok"
                disabled={batchBusy || signoffBlocked}
                onClick={() => {
                  setBatchLockedSha(view.snapshot_sha256)
                  setHonestyAck(false)
                  setBatchOpen(true)
                }}
                data-testid="portal-draft-submit-btn"
              >
                统一提交（{stagedList.length} 项）
              </button>
            </div>
          </div>
        )}
      </Panel>
      <PortalConfirmDialog
        open={batchOpen}
        title={`确认按单事务统一提交 ${stagedList.length} 条验收决定`}
        description="本次提交将在服务端同一事务内锁定当前快照原子归档；若期间快照已更新，整批将拒绝写入并提示您重新核对。"
        extraContent={
          <div className="otp-flow">
            <ul className="small">
              {stagedList.map((item) => (
                <li key={item.acId}>
                  <strong>{item.acId}</strong>：{item.decision === 'approved' ? '认可' : '驳回'}
                  {item.comment ? `（${item.comment}）` : ''}
                </li>
              ))}
            </ul>
            {honestyRequired && (
              <label className="small" style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                <input
                  type="checkbox"
                  checked={honestyAck}
                  onChange={(e) => setHonestyAck(e.target.checked)}
                  data-testid="portal-batch-honesty-ack"
                />
                <span>
                  我已阅读并知悉当前版本存在未覆盖实测维度（{attestation?.honesty_disclosure?.missing_labels_zh?.join('、') || '见诚实披露卡'}），仍确认提交以上逐条审阅决定。
                </span>
              </label>
            )}
            {batchShaDrifted && (
              <div className="mono small warn" role="alert">
                提示：确认期间交付顾问已发布新版快照，请关闭并刷新核对最新版。
              </div>
            )}
          </div>
        }
        detailNote={`锁定快照指纹 ${shortSha(batchLockedSha || view.snapshot_sha256)}`}
        confirmLabel="确认原子提交"
        tone={rejectCount > 0 && approveCount === 0 ? 'bad' : 'ok'}
        busy={batchBusy}
        confirmDisabled={Boolean(signoffBlocked) || batchShaDrifted || (honestyRequired && !honestyAck)}
        onConfirm={() => void submitBatch()}
        onCancel={() => {
          if (!batchBusy) {
            setBatchOpen(false)
            setBatchLockedSha('')
          }
        }}
      />
    </div>
  )
}

export function GoLiveZone({
  view,
  session,
  attestation,
  signoffBlocked,
  reload,
  act,
  errorText,
}: {
  view: EngagementView
  session: SessionView
  attestation: PortalAttestation | null
  signoffBlocked: boolean
  reload: () => Promise<void>
  act: PortalAct
  errorText: (err: unknown) => string
}) {
  const gl = view.approvals?.go_live
  const isApprover = session.role === 'client_approver'
  const myStep = session.approval_role
  const myTurn =
    !!gl &&
    (((gl.state === 'pending_business' || gl.state === 'outdated') && myStep === 'business') ||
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
    if (approving || sending || signoffBlocked || !challengeId || !api.isOtpCode(otpCode)) return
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
        {isApprover && myStep && !myTurn && (
          <div className="dim small">
            当前不是你的批准步骤。
            {!smtpReady && gl?.state === 'pending_business' && myStep === 'risk'
              ? '（待业务方批准完成后，可直接使用预签的离线核验码或已绑定 TOTP 完成风险批准）'
              : ''}
          </div>
        )}
        {isApprover && myStep && !smtpReady && myTurn && (
          <div data-testid="golive-offline-inline-host">
            <div className="dim small" style={{ marginBottom: 8 }}>
              邮箱 OTP 通道未配置，已自动切换为无公网离线 Go-Live 双签通道（支持 FDE 一次性离线核验码或已绑定离线 TOTP）：
            </div>
            <Suspense fallback={<LoadingPanel />}>
              <OfflineGoLiveForm view={view} session={session} attestation={attestation} act={act} />
            </Suspense>
          </div>
        )}
        {isApprover && myStep && smtpReady && myTurn && (
          <div className="otp-flow">
            <div className="btn-row">
              <button type="button" className="btn" disabled={sending || approving || signoffBlocked} onClick={() => void sendOtp()}>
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
              <button
                type="button"
                className="btn btn-ok"
                disabled={approving || sending || signoffBlocked || !challengeId || !api.isOtpCode(otpCode)}
                onClick={() => void approve()}
              >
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
