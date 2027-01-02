import { lazy, Suspense, useEffect, useId, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import * as api from './api'
import { computeAcFingerprint, reconcileDraftOnRefresh, type DraftAcDecision } from './portalDraftBag'
import { submitSoloFinalSignoff, prototypePreviewUrl } from './portalExtrasApi'
import { NumberTicker } from './motion/NumberTicker'
import { AC_STATE, approvalRoleLabel, computeNextStep, computeTodos, derivePortalMetrics, fmtTime, GO_LIVE_STATE, isValidEvidence, shortSha } from './portalHelpers'
import { Empty, GoLiveSteps, LoadingPanel, Metric, Panel, StateChip } from './portalPages'
import type { PortalAct } from './portalPages'
import type {
  AcStatus,
  Decision,
  EngagementView,
  EvidencePreviewItem,
  PortalAttestation,
  PortalPrototypeItem,
  PortalViewMode,
  SessionView,
} from './types'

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

export interface LightboxImageItem {
  id: string
  title: string
  summary: string
  url: string
}

/** 原生 <dialog> 高清交付成品大图灯箱（支持同条 AC 多图切换对照与 Esc 关闭）。 */
export function ImageLightbox({
  items,
  index,
  onChangeIndex,
  onClose,
}: {
  items: LightboxImageItem[]
  index: number | null
  onChangeIndex: (next: number) => void
  onClose: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const isOpen = index !== null && index >= 0 && index < items.length
  const current = isOpen ? items[index] : null

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (isOpen) {
      if (!dialog.open) dialog.showModal()
    } else if (dialog.open) {
      dialog.close()
    }
  }, [isOpen])

  return (
    <dialog
      ref={dialogRef}
      className="portal-lightbox"
      aria-labelledby={titleId}
      data-testid="portal-image-lightbox"
      onClose={() => {
        if (isOpen) onClose()
      }}
    >
      {current && (
        <>
          <div className="portal-dialog-head">
            <div>
              <div className="brand-mark">交付成果原图预览</div>
              <h2 id={titleId} className="portal-dialog-title" style={{ marginTop: 4 }}>
                {current.title}
              </h2>
            </div>
            <button type="button" className="btn btn-ghost" onClick={() => dialogRef.current?.close()} data-testid="portal-lightbox-close">
              关闭
            </button>
          </div>
          <div className="lightbox-stage">
            <img src={current.url} alt={current.title} />
          </div>
          <div className="lightbox-foot">
            <div className="small dim">
              {current.summary}
              {items.length > 1 && index !== null ? ` · 第 ${index + 1} / ${items.length} 张` : ''}
            </div>
            {items.length > 1 && index !== null && (
              <div className="btn-row">
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => onChangeIndex((index - 1 + items.length) % items.length)}
                  data-testid="portal-lightbox-prev"
                >
                  ← 上一张
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => onChangeIndex((index + 1) % items.length)}
                  data-testid="portal-lightbox-next"
                >
                  下一张 →
                </button>
              </div>
            )}
          </div>
        </>
      )}
    </dialog>
  )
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
          <div className="brand-mark">{kicker || '验收确认'}</div>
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

export function EvidencePage({
  view,
  perspective = 'boss_plain',
}: {
  view: EngagementView
  perspective?: PortalViewMode
}) {
  const items = view.evidence
  const previews = view.evidence_previews || {}
  const isBoss = perspective === 'boss_plain'
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null)

  const galleryImages = useMemo<LightboxImageItem[]>(() => {
    const out: LightboxImageItem[] = []
    for (const ev of items) {
      if (!isValidEvidence(ev)) continue
      const p = previews[ev.evidence_id]
      if (p && p.preview_kind === 'image' && p.preview_url) {
        out.push({
          id: ev.evidence_id,
          title: p.display_title || ev.evidence_id,
          summary: p.summary_zh || `对应 ${(ev.ac_ids || []).join('、')}`,
          url: p.preview_url,
        })
      }
    }
    return out
  }, [items, previews])

  if (isBoss) {
    const validItems = items.filter(isValidEvidence)
    return (
      <Panel
        title="本期交付成果画廊"
        aside={<span className="small dim">共 {validItems.length} 份成品</span>}
      >
        {validItems.length === 0 ? (
          <Empty text="顾问暂未上传可预览的交付成果" />
        ) : (
          <div className="deliverable-gallery" data-testid="portal-deliverable-gallery">
            {validItems.map((e) => {
              const prev: EvidencePreviewItem | undefined = previews[e.evidence_id]
              const imgIdx = galleryImages.findIndex((g) => g.id === e.evidence_id)
              const hasImg = imgIdx >= 0
              const hasText = Boolean(prev && prev.preview_kind === 'text' && prev.text_excerpt)
              return (
                <article key={e.evidence_id} className="gallery-card" data-testid={`gallery-card-${e.evidence_id}`}>
                  {hasImg ? (
                    <button
                      type="button"
                      className="gallery-media"
                      onClick={() => setLightboxIdx(imgIdx)}
                      title="点击放大查看高清成品图"
                    >
                      <img src={prev.preview_url} alt={prev.display_title || e.evidence_id} loading="lazy" />
                    </button>
                  ) : (
                    <div className="gallery-media" style={{ cursor: 'default' }}>
                      <div className="gallery-media-placeholder">
                        {hasText ? '文档与验收说明（下方展开阅读）' : '已归档交付成果记录'}
                      </div>
                    </div>
                  )}
                  <div className="gallery-card-body">
                    <div className="gallery-card-title">{prev?.display_title || e.ref}</div>
                    <div className="gallery-card-summary">{prev?.summary_zh || `关联 ${(e.ac_ids || []).join('、') || '本期交付'}`}</div>
                    {hasText && prev?.text_excerpt && (
                      <details className="ac-text-preview">
                        <summary>展开查看说明正文</summary>
                        <pre>{prev.text_excerpt}</pre>
                      </details>
                    )}
                    <div className="gallery-card-foot">
                      <span className="chip chip-valid">{(e.ac_ids || []).join(' · ') || '交付成果'}</span>
                      {hasImg && (
                        <button
                          type="button"
                          className="btn btn-ghost small"
                          onClick={() => setLightboxIdx(imgIdx)}
                        >
                          放大看原图
                        </button>
                      )}
                    </div>
                  </div>
                </article>
              )
            })}
          </div>
        )}
        <ImageLightbox
          items={galleryImages}
          index={lightboxIdx}
          onChangeIndex={setLightboxIdx}
          onClose={() => setLightboxIdx(null)}
        />
      </Panel>
    )
  }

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
  perspective = 'boss_plain',
  linkedPreviews = [],
  linkedPrototypes = [],
  offlineMode = false,
  canDecide,
  signoffBlocked,
  signerName,
  act,
  snapshotSha,
  stagedDraft,
  onStageDraft,
  onRemoveDraft,
  onOpenLightbox,
  onDecide,
}: {
  acId: string
  statement: string
  verification: string
  status?: AcStatus
  perspective?: PortalViewMode
  linkedPreviews?: EvidencePreviewItem[]
  linkedPrototypes?: PortalPrototypeItem[]
  offlineMode?: boolean
  canDecide: boolean
  signoffBlocked?: boolean
  signerName: string
  act: PortalAct
  snapshotSha: string
  stagedDraft?: DraftAcDecision
  onStageDraft?: (acId: string, decision: Decision, comment: string, meaning: string) => void
  onRemoveDraft?: (acId: string) => void
  onOpenLightbox?: (images: LightboxImageItem[], startIdx: number) => void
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
  const [openProtoId, setOpenProtoId] = useState('')
  const isBoss = perspective === 'boss_plain'
  const state = status?.state || 'pending'
  const isDecided = state === 'approved' || state === 'rejected'
  const effectiveSha = lockedSnapshotSha || snapshotSha
  const shaDrifted = Boolean(pendingDecision && lockedSnapshotSha && lockedSnapshotSha !== snapshotSha)

  const imagePreviews = useMemo<LightboxImageItem[]>(
    () =>
      linkedPreviews
        .filter((p) => p.preview_kind === 'image' && p.preview_url)
        .map((p) => ({
          id: p.evidence_id,
          title: p.display_title || p.evidence_id,
          summary: p.summary_zh || `关联 ${acId}`,
          url: p.preview_url,
        })),
    [linkedPreviews, acId],
  )
  const textPreviews = useMemo(
    () => linkedPreviews.filter((p) => p.preview_kind === 'text' && p.text_excerpt),
    [linkedPreviews],
  )

  const openConfirm = (decision: Decision) => {
    setLockedSnapshotSha(snapshotSha)
    setPendingDecision(decision)
  }

  const decide = async (decision: Decision) => {
    if (decision === 'rejected' && !comment.trim()) return
    if (signoffBlocked) return
    setBusy(true)
    const chosenMeaning = decision === 'rejected' ? 'rejection' : isBoss ? 'approval' : meaning
    const ok = await act(
      () => onDecide(acId, effectiveSha, decision, comment.trim(), chosenMeaning, signerName),
      `${acId} 已${decision === 'approved' ? (isBoss ? '认可' : '批准') : (isBoss ? '提交修改意见' : '驳回')}`,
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
        <div className="small dim">验收方式：{verification || '—'}</div>
        <div className="ac-status">
          <StateChip
            state={state}
            label={
              isBoss
                ? state === 'approved'
                  ? '已认可'
                  : state === 'rejected'
                    ? '待修改'
                    : state === 'outdated'
                      ? '有更新 · 请重看'
                      : '待确认'
                : AC_STATE[state] || state
            }
          />{' '}
          {status?.inherited && (
            <span className="mono small dim" title={`沿用快照 ${status.inherited_from_snapshot || ''}`}>
              （内容未变 · 保留原结论）{' '}
            </span>
          )}
          {status?.latest && (
            <span className="mono small dim">
              {status.latest.signer_display_name || status.latest.approver} · {fmtTime(status.latest.at)}
              {!isBoss && status.latest.signature_meaning
                ? ` · ${SIGNATURE_MEANING_LABELS[status.latest.signature_meaning] || status.latest.signature_meaning}`
                : ''}
            </span>
          )}
        </div>
        {status?.latest?.comment && (
          <div className={`ac-comment is-${status.latest.decision}`} data-testid={`ac-comment-${acId}`}>
            <span className="mono small dim">
              {status.latest.decision === 'rejected' ? '修改意见：' : '确认备注：'}
            </span>
            {status.latest.comment}
          </div>
        )}

        {(imagePreviews.length > 0 || textPreviews.length > 0 || linkedPrototypes.length > 0) && (
          <div className="ac-deliverables" data-testid={`ac-deliverables-${acId}`}>
            <div className="ac-deliverables-label">
              交付成果预览（点击缩略图可放大对照验收）
            </div>
            {imagePreviews.length > 0 && (
              <div className="ac-thumb-strip">
                {imagePreviews.map((img, idx) => (
                  <button
                    key={img.id}
                    type="button"
                    className="deliverable-thumb-btn"
                    onClick={() => onOpenLightbox?.(imagePreviews, idx)}
                    data-testid={`ac-thumb-${acId}-${img.id}`}
                    title={`点击放大查看：${img.title}`}
                  >
                    <img className="deliverable-thumb-img" src={img.url} alt={img.title} loading="lazy" />
                    <div className="deliverable-thumb-meta">{img.title}</div>
                  </button>
                ))}
              </div>
            )}
            {textPreviews.map((tp) => (
              <details key={tp.evidence_id} className="ac-text-preview" data-testid={`ac-text-preview-${tp.evidence_id}`}>
                <summary>查看说明文档：{tp.display_title}</summary>
                <pre>{tp.text_excerpt}</pre>
              </details>
            ))}
            {!offlineMode && linkedPrototypes.length > 0 && (
              <div className="btn-row">
                {linkedPrototypes.map((proto) => (
                  <button
                    key={proto.prototype_id}
                    type="button"
                    className="btn btn-ghost small"
                    onClick={() => setOpenProtoId((cur) => (cur === proto.prototype_id ? '' : proto.prototype_id))}
                  >
                    {openProtoId === proto.prototype_id ? '收起交互原型' : `预览交互原型：${proto.title}`}
                  </button>
                ))}
              </div>
            )}
            {!offlineMode && openProtoId && (
              <iframe
                sandbox=""
                referrerPolicy="no-referrer"
                title={openProtoId}
                src={prototypePreviewUrl(openProtoId)}
                style={{ width: '100%', height: 340, border: '1px solid var(--line)', borderRadius: 6, background: '#fff' }}
              />
            )}
          </div>
        )}
      </div>
      {canDecide && (
        <div className="ac-actions">
          <input
            className="input"
            placeholder={isDecided && !offlineMode ? '本项已完成确认' : '填写意见（需要修改时必填）'}
            value={comment}
            disabled={busy || (isDecided && !offlineMode)}
            onChange={(e) => setComment(e.target.value)}
            maxLength={2000}
          />
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-ok"
              disabled={busy || (isDecided && !offlineMode) || Boolean(signoffBlocked)}
              title={
                signoffBlocked
                  ? '环境披露暂无法核实，请先重试加载后再确认'
                  : isDecided && !offlineMode
                    ? '当前版本已记录决定，顾问更新后会重新解锁'
                    : undefined
              }
              onClick={() => openConfirm('approved')}
              data-testid={`ac-approve-btn-${acId}`}
            >
              {isBoss ? '认可' : '批准'}
            </button>
            <button
              type="button"
              className="btn btn-bad"
              disabled={busy || (isDecided && !offlineMode) || Boolean(signoffBlocked)}
              title={
                signoffBlocked
                  ? '环境披露暂无法核实，请先重试加载后再确认'
                  : isDecided && !offlineMode
                    ? '当前版本已记录决定，顾问更新后会重新解锁'
                    : undefined
              }
              onClick={() => openConfirm('rejected')}
              data-testid={`ac-reject-btn-${acId}`}
            >
              {isBoss ? '提修改意见' : '驳回'}
            </button>
          </div>
          {(!isDecided || offlineMode) && onStageDraft && (
            <div className="btn-row" data-testid={`ac-draft-controls-${acId}`}>
              <button
                type="button"
                className={`btn btn-ghost ${stagedDraft?.decision === 'approved' ? 'is-staged-ok' : ''}`}
                disabled={busy || Boolean(signoffBlocked)}
                onClick={() => onStageDraft(acId, 'approved', comment.trim(), isBoss ? 'approval' : meaning)}
                data-testid={`ac-stage-approve-${acId}`}
              >
                {stagedDraft?.decision === 'approved' ? '✓ 已暂存认可' : '暂存认可'}
              </button>
              <button
                type="button"
                className={`btn btn-ghost ${stagedDraft?.decision === 'rejected' ? 'is-staged-bad' : ''}`}
                disabled={busy || Boolean(signoffBlocked) || !comment.trim()}
                title={!comment.trim() ? '暂存修改意见须先在上方写明原因' : '加入草稿袋统一提交'}
                onClick={() => onStageDraft(acId, 'rejected', comment.trim(), 'rejection')}
                data-testid={`ac-stage-reject-${acId}`}
              >
                {stagedDraft?.decision === 'rejected' ? '✓ 已暂存修改' : '暂存修改'}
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
          {isDecided && !offlineMode && (
            <div className="small dim">当前版本已确认，顾问更新成品后会自动开放复核</div>
          )}
          <PortalConfirmDialog
            open={pendingDecision !== null}
            kicker={isBoss ? '验收确认' : 'BANDI // ACCEPTANCE CONFIRMATION'}
            title={
              pendingDecision === 'rejected'
                ? isBoss
                  ? `提交 ${acId} 的修改意见`
                  : `确认驳回 ${acId}`
                : isBoss
                  ? `确认认可 ${acId}`
                  : `确认批准 ${acId}`
            }
            description={
              isBoss
                ? pendingDecision === 'rejected'
                  ? '请写下哪里不满意或需要修改的具体意见，提交后顾问会按您的意见修改并重新发给您确认。'
                  : '确认认可这条验收标准吗？确认后会记录到本次验收结果中；如后续要调整，可随时联系顾问发起变更。'
                : pendingDecision === 'rejected'
                  ? '驳回意见将绑定当前快照并写入不可篡改审批记录，无法直接撤销；需交付顾问整改并发布新版本快照后重新审阅。'
                  : '批准决定将绑定当前快照并写入不可篡改归档记录，不可直接撤销；如需调整须提交变更请求（CR）或由交付顾问发布新版本重审。'
            }
            extraContent={
              pendingDecision && (
                <>
                  {!isBoss && (
                    <SignatureMeaningField
                      value={meaning}
                      onChange={setMeaning}
                      signerName={signerName}
                      decision={pendingDecision}
                      disabled={busy}
                    />
                  )}
                  <label className="otp-input" style={{ width: '100%' }}>
                    <span className="small dim">
                      {pendingDecision === 'rejected' ? '具体修改意见（必填）' : '补充备注（可选）'}
                    </span>
                    <textarea
                      className="input"
                      style={{ width: '100%', letterSpacing: 'normal', fontFamily: 'var(--body)', fontWeight: 400 }}
                      rows={2}
                      placeholder={pendingDecision === 'rejected' ? '请写明希望修改的地方，例如画面细节、交互逻辑等' : '可选填写您的补充说明'}
                      value={comment}
                      disabled={busy}
                      maxLength={2000}
                      data-testid={`ac-dialog-comment-${acId}`}
                      onChange={(e) => setComment(e.target.value)}
                    />
                  </label>
                  {pendingDecision === 'rejected' && !comment.trim() && (
                    <div className="small warn" role="alert">
                      {isBoss ? '请先填写具体修改意见后再提交' : '驳回必须填写原因后方可提交'}
                    </div>
                  )}
                  {shaDrifted && (
                    <div className="small warn" role="alert">
                      顾问刚更新了版本，请关闭弹窗并刷新核对最新版。
                    </div>
                  )}
                </>
              )
            }
            detailNote={
              isBoss
                ? comment.trim()
                  ? `您的备注：${comment.trim()}`
                  : undefined
                : `锁定快照指纹 ${shortSha(effectiveSha)}${comment.trim() ? `\n备注：${comment.trim()}` : ' · 未填备注'}`
            }
            confirmLabel={
              pendingDecision === 'rejected'
                ? isBoss
                  ? '提交修改意见'
                  : '确认驳回并归档'
                : isBoss
                  ? '确认认可'
                  : '确认批准并归档'
            }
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
  perspective = 'boss_plain',
  offlineMode = false,
  onOfflineApplyDecisions,
  act,
  signoffBlocked,
}: {
  view: EngagementView
  session: SessionView
  attestation?: PortalAttestation | null
  perspective?: PortalViewMode
  offlineMode?: boolean
  onOfflineApplyDecisions?: (
    items: Array<{ ac_id: string; decision: Decision; comment: string; signature_meaning: string }>,
    honestyAck: boolean,
  ) => void
  act: PortalAct
  signoffBlocked: boolean
}) {
  const ard = view.ard
  const isApprover = session.role === 'client_approver'
  const isBoss = perspective === 'boss_plain'
  const statuses = view.approvals?.ac_statuses || {}
  const previewsMap = view.evidence_previews || {}
  const prototypes = attestation?.prototypes || []

  // 纯内存审阅草稿袋（零浏览器持久化存储）：支持逐条暂存后单事务批签，严禁一键全批
  const [drafts, setDrafts] = useState<Record<string, DraftAcDecision>>({})
  const [staleIds, setStaleIds] = useState<string[]>([])
  const [batchOpen, setBatchOpen] = useState(false)
  const [batchBusy, setBatchBusy] = useState(false)
  const [batchLockedSha, setBatchLockedSha] = useState('')
  const [honestyAck, setHonestyAck] = useState(false)
  const [lightboxItems, setLightboxItems] = useState<LightboxImageItem[]>([])
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null)
  const prevViewRef = useRef<EngagementView | null>(null)

  useEffect(() => {
    if (prevViewRef.current && prevViewRef.current !== view && !offlineMode) {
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
  }, [view, offlineMode])

  const stagedList = useMemo(() => Object.values(drafts), [drafts])
  const approveCount = stagedList.filter((d) => d.decision === 'approved').length
  const rejectCount = stagedList.filter((d) => d.decision === 'rejected').length
  const honestyRequired = Boolean(attestation?.honesty_disclosure?.honesty_banner_required)
  const batchShaDrifted = Boolean(!offlineMode && batchOpen && batchLockedSha && batchLockedSha !== view.snapshot_sha256)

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
    if (offlineMode && onOfflineApplyDecisions) {
      onOfflineApplyDecisions(
        stagedList.map((d) => ({
          ac_id: d.acId,
          decision: d.decision,
          comment: d.comment,
          signature_meaning: d.signatureMeaning,
        })),
        honestyAck,
      )
      setDrafts({})
      setStaleIds([])
      setBatchOpen(false)
      setHonestyAck(false)
      return
    }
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
      `已统一提交 ${stagedList.length} 条验收决定（认可 ${approveCount} / 修改意见 ${rejectCount}）`,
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
      <Panel title={isBoss ? '本期需求说明' : '需求文档（ARD）'} code="ARD">
        <Empty text="交付顾问尚未发布需求说明" />
      </Panel>
    )
  }

  return (
    <div className="grid">
      <Suspense fallback={null}><ArdDocumentCard ard={ard} plain={isBoss} /></Suspense>
      {staleIds.length > 0 && (
        <div className="flash is-bad" role="alert" data-testid="portal-draft-stale-banner">
          <span>以下条款或成果已更新，已从草稿袋移出，请重新查看：{staleIds.join('、')}</span>
        </div>
      )}
      <Panel
        title={isBoss ? '逐条验收清单（边看成品边确认）' : '验收标准（AC）'}
        code="AC"
        aside={
          <span className="small dim">
            {isApprover ? '可逐条直接确认，或先暂存草稿袋后一次提交' : isBoss ? '仅查看' : '只读（Reviewer）'}
          </span>
        }
      >
        {view.acceptance.length === 0 ? (
          <Empty text="尚无验收标准" />
        ) : (
          <div className="ac-list">
            {view.acceptance.map((ac) => {
              const linkedPrev = view.evidence
                .filter((ev) => isValidEvidence(ev) && (ev.ac_ids || []).includes(ac.ac_id))
                .map((ev) => previewsMap[ev.evidence_id])
                .filter((p): p is EvidencePreviewItem => Boolean(p && (p.preview_url || p.text_excerpt)))
              const linkedProtos = prototypes.filter((pr) => (pr.linked_ac_ids || []).includes(ac.ac_id))
              return (
                <AcRow
                  key={ac.ac_id}
                  acId={ac.ac_id}
                  statement={ac.statement}
                  verification={ac.verification}
                  status={statuses[ac.ac_id]}
                  perspective={perspective}
                  linkedPreviews={linkedPrev}
                  linkedPrototypes={linkedProtos}
                  offlineMode={offlineMode}
                  canDecide={isApprover}
                  signoffBlocked={signoffBlocked}
                  signerName={session.name || session.email}
                  act={act}
                  snapshotSha={view.snapshot_sha256}
                  stagedDraft={drafts[ac.ac_id]}
                  onStageDraft={isApprover ? stageDraft : undefined}
                  onRemoveDraft={isApprover ? removeDraft : undefined}
                  onOpenLightbox={(imgs, startIdx) => {
                    setLightboxItems(imgs)
                    setLightboxIdx(startIdx)
                  }}
                  onDecide={(acId, snapshotSha, decision, comment, chosenMeaning, signer) => {
                    if (offlineMode && onOfflineApplyDecisions) {
                      onOfflineApplyDecisions(
                        [{ ac_id: acId, decision, comment, signature_meaning: chosenMeaning }],
                        true,
                      )
                      return Promise.resolve({ ok: true })
                    }
                    return api.decideAc(acId, snapshotSha, decision, comment, chosenMeaning, signer)
                  }}
                />
              )
            })}
          </div>
        )}
        {isApprover && stagedList.length > 0 && (
          <div className="draft-bag-bar" data-testid="portal-draft-bag">
            <div>
              <strong>待提交清单</strong>
              <span className="small dim">
                {' '}· 已暂存认可 {approveCount} 条 / 修改意见 {rejectCount} 条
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
                清空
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
        kicker={isBoss ? '统一确认验收结果' : 'BANDI // ATOMIC BATCH SIGNOFF'}
        title={`确认提交已选的 ${stagedList.length} 条验收决定`}
        description={
          isBoss
            ? '确认后将一次性记录以下每一项的认可或修改意见；如后续需要调整，随时可联系顾问修改。'
            : '本次提交将在服务端同一事务内锁定当前快照原子归档；若期间快照已更新，整批将拒绝写入并提示您重新核对。'
        }
        extraContent={
          <div className="otp-flow">
            <ul className="small">
              {stagedList.map((item) => (
                <li key={item.acId}>
                  <strong>{item.acId}</strong>：{item.decision === 'approved' ? '认可' : '提修改意见'}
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
                  我已知晓当前版本仍有部分测试场景待补充（{attestation?.honesty_disclosure?.missing_labels_zh?.join('、') || '见首页说明'}），确认提交以上逐条验收结果。
                </span>
              </label>
            )}
            {batchShaDrifted && (
              <div className="small warn" role="alert">
                提示：确认期间交付顾问已发布新版，请关闭并刷新核对最新版。
              </div>
            )}
          </div>
        }
        detailNote={isBoss ? undefined : `锁定快照指纹 ${shortSha(batchLockedSha || view.snapshot_sha256)}`}
        confirmLabel={isBoss ? '确认统一提交' : '确认原子提交'}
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
      <ImageLightbox
        items={lightboxItems}
        index={lightboxIdx}
        onChangeIndex={setLightboxIdx}
        onClose={() => setLightboxIdx(null)}
      />
    </div>
  )
}

export function GoLiveZone({
  view,
  session,
  attestation,
  perspective = 'boss_plain',
  offlineMode = false,
  onOfflineFinalSignoff,
  signoffBlocked,
  reload,
  act,
  errorText,
}: {
  view: EngagementView
  session: SessionView
  attestation: PortalAttestation | null
  perspective?: PortalViewMode
  offlineMode?: boolean
  onOfflineFinalSignoff?: (decision: Decision, comment: string) => void
  signoffBlocked: boolean
  reload: () => Promise<void>
  act: PortalAct
  errorText: (err: unknown) => string
}) {
  const gl = view.approvals?.go_live
  const isApprover = session.role === 'client_approver'
  const isBoss = perspective === 'boss_plain'
  const soloFast = Boolean(view.solo_signoff_allowed || view.governance_tier_mode === 'solo_fast')
  const myStep = session.approval_role
  const myTurn =
    !!gl &&
    (((gl.state === 'pending_business' || gl.state === 'outdated') && myStep === 'business') ||
      (gl.state === 'pending_risk' && myStep === 'risk'))
  const smtpReady = Boolean(view.smtp_ready)

  const acIds = view.acceptance.map((a) => a.ac_id).filter(Boolean)
  const acStatuses = view.approvals?.ac_statuses || {}
  const approvedAcCount = acIds.filter((id) => acStatuses[id]?.state === 'approved').length
  const allAcsApproved = acIds.length > 0 && approvedAcCount === acIds.length

  const [challengeId, setChallengeId] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [goLiveMeaning, setGoLiveMeaning] = useState(() => (myStep === 'risk' ? 'risk_signoff' : 'approval'))
  const [otpNote, setOtpNote] = useState('')
  const [otpError, setOtpError] = useState('')
  const [otpExpiresAt, setOtpExpiresAt] = useState<number | null>(null)
  const [sending, setSending] = useState(false)
  const [approving, setApproving] = useState(false)
  const otpInputRef = useRef<HTMLInputElement>(null)

  const [soloConfirm, setSoloConfirm] = useState<Decision | null>(null)
  const [soloComment, setSoloComment] = useState('')
  const [soloBusy, setSoloBusy] = useState(false)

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

  const submitSoloFinal = async (decision: Decision) => {
    if (soloBusy || signoffBlocked) return
    if (decision === 'rejected' && !soloComment.trim()) return
    if (offlineMode && onOfflineFinalSignoff) {
      onOfflineFinalSignoff(decision, soloComment.trim())
      setSoloConfirm(null)
      setSoloComment('')
      return
    }
    setSoloBusy(true)
    const ok = await act(
      () =>
        submitSoloFinalSignoff(
          view.snapshot_sha256,
          decision,
          soloComment.trim(),
          decision === 'rejected' ? 'rejection' : 'approval',
          session.name || session.email,
        ),
      decision === 'approved' ? '本期全部交付已完成最终验收确认' : '已提交整期整改退回意见',
    )
    setSoloBusy(false)
    if (ok) {
      setSoloConfirm(null)
      setSoloComment('')
    }
  }

  if (soloFast) {
    const pct = acIds.length > 0 ? Math.round((approvedAcCount / acIds.length) * 100) : 0
    const isDone = gl?.state === 'approved'
    const isRejected = gl?.state === 'rejected'
    return (
      <Panel
        title={isBoss ? '最终验收确认' : '单负责人最终验收确认（solo_fast）'}
        code="GOL"
        aside={
          gl && (
            <StateChip
              state={gl.state}
              label={isDone ? '已完成最终验收' : isRejected ? '已退回整改' : allAcsApproved ? '可最终确认' : '等待逐项确认'}
            />
          )
        }
      >
        <div className={`solo-final-box ${isDone ? 'is-done' : ''}`} data-testid="portal-solo-final-box">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <strong>验收清单完成进度：{approvedAcCount} / {acIds.length} 项已认可（{pct}%）</strong>
            {!isDone && !allAcsApproved && (
              <a href="#requirements" className="btn btn-ghost small">
                去「02 验收清单」继续确认 →
              </a>
            )}
          </div>
          <div className="solo-progress-bar" aria-hidden="true">
            <div className="solo-progress-fill" style={{ width: `${pct}%` }} />
          </div>

          {isDone ? (
            <div data-testid="portal-solo-final-done">
              <p style={{ margin: '0 0 6px', fontWeight: 700 }}>
                ✓ 本期全部交付已通过您的最终验收确认。
              </p>
              {gl?.solo_owner && (
                <div className="small dim">
                  确认人：{gl.solo_owner.signer_display_name || gl.solo_owner.approver} · 时间：{fmtTime(gl.solo_owner.at)}
                  {gl.solo_owner.comment ? ` · 备注：${gl.solo_owner.comment}` : ''}
                </div>
              )}
              {!isBoss && gl?.snapshot_sha256 && (
                <div className="mono small dim" style={{ marginTop: 6 }}>
                  锚定快照指纹：{gl.snapshot_sha256}
                </div>
              )}
            </div>
          ) : isRejected ? (
            <div className="warn small">
              本次终验已退回整改（{gl?.solo_owner?.comment || '待顾问修改后重发'}），顾问更新版本后即可重新确认。
            </div>
          ) : !isApprover ? (
            <div className="small dim">当前账号仅可查看，最终验收确认需由项目负责人账号完成。</div>
          ) : !allAcsApproved ? (
            <div className="small dim">
              请先在「02 验收清单」完成全部 {acIds.length} 项验收标准的确认，全部认可后即可在此一步完成最终验收。
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <p className="small" style={{ margin: 0 }}>
                全部 {acIds.length} 项验收标准均已获得您的认可。确认无误后点击下方按钮即可完成本期最终验收，无需复杂验证码或多人会签。
              </p>
              <div className="btn-row">
                <button
                  type="button"
                  className="btn btn-ok"
                  disabled={soloBusy || signoffBlocked}
                  onClick={() => setSoloConfirm('approved')}
                  data-testid="portal-solo-final-approve-btn"
                >
                  确认本期全部交付验收完成
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={soloBusy || signoffBlocked}
                  onClick={() => setSoloConfirm('rejected')}
                  data-testid="portal-solo-final-reject-btn"
                >
                  暂不通过，退回整改
                </button>
              </div>
            </div>
          )}
        </div>

        <PortalConfirmDialog
          open={soloConfirm !== null}
          kicker={isBoss ? '最终验收确认' : 'SOLO OWNER FINAL SIGNOFF'}
          title={soloConfirm === 'rejected' ? '退回本期交付整改' : '确认本期全部交付验收完成'}
          description={
            soloConfirm === 'rejected'
              ? '请写明需要整期调整的原因，顾问修改并重新发布后，您可以再次确认。'
              : '确认后即标志本期全部交付成果已通过您的最终验收，记录将永久安全留档。'
          }
          extraContent={
            <label className="otp-input" style={{ width: '100%' }}>
              <span className="small dim">{soloConfirm === 'rejected' ? '退回整改说明（必填）' : '终验寄语或备注（可选）'}</span>
              <textarea
                className="input"
                style={{ width: '100%', letterSpacing: 'normal', fontFamily: 'var(--body)', fontWeight: 400 }}
                rows={2}
                value={soloComment}
                disabled={soloBusy}
                maxLength={1000}
                placeholder={soloConfirm === 'rejected' ? '请说明需修改的问题' : '例如：本期成品满意，确认交付完成'}
                onChange={(e) => setSoloComment(e.target.value)}
                data-testid="portal-solo-final-comment"
              />
            </label>
          }
          detailNote={isBoss ? undefined : `锁定快照指纹 ${shortSha(view.snapshot_sha256)}`}
          confirmLabel={soloConfirm === 'rejected' ? '确认退回整改' : '确认最终验收完成'}
          tone={soloConfirm === 'rejected' ? 'bad' : 'ok'}
          busy={soloBusy}
          confirmDisabled={signoffBlocked || (soloConfirm === 'rejected' && !soloComment.trim())}
          onConfirm={() => soloConfirm && void submitSoloFinal(soloConfirm)}
          onCancel={() => !soloBusy && setSoloConfirm(null)}
        />
        <div className="dim small portal-tech-only">说明：本门户提供 21 CFR Part 11 §11.50 签名含义与三要素显现技术控制，须配合甲方 QMS SOP 使用，不构成法定监管认证。</div>
      </Panel>
    )
  }

  return (
    <Panel title="Go-Live 批准" code="GOL" aside={gl && <StateChip state={gl.state} label={GO_LIVE_STATE[gl.state] || gl.state} />}>
      {!gl ? <Empty text="暂无 Go-Live 信息" /> : <GoLiveSteps gl={gl} plain={isBoss} />}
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
        <div className="dim small portal-tech-only">说明：本门户提供 21 CFR Part 11 §11.50 签名含义与三要素显现技术控制，须配合甲方 QMS SOP 使用，不构成法定监管认证。</div>
      </div>
    </Panel>
  )
}

export function OverviewSummarySection({
  view,
  session,
  perspective = 'boss_plain',
}: {
  view: EngagementView
  session: SessionView
  perspective?: PortalViewMode
}) {
  const d = useMemo(() => derivePortalMetrics(view, session), [view, session])
  const isBoss = perspective === 'boss_plain'
  const nextStepText = computeNextStep(view, session, d, isBoss)
  const todoList = computeTodos(view, session, d)
  const gl = view.approvals?.go_live
  const openCrCount = view.change_requests.filter((c) => c.status !== 'approved' && c.status !== 'rejected').length
  const isApprover = session.role === 'client_approver'
  const acTotal = d.acIds.length
  const approvedCount = Object.values(view.approvals?.ac_statuses || {}).filter((s) => s.state === 'approved').length
  const allApproved = acTotal > 0 && approvedCount >= acTotal && d.rejectedAc.length === 0
  const soloFast = Boolean(view.solo_signoff_allowed || view.governance_tier_mode === 'solo_fast')
  const ctaHref = allApproved ? '#requests' : '#requirements'
  const ctaLabel =
    gl?.state === 'approved'
      ? '查看验收完成记录 →'
      : allApproved
        ? '去完成最终验收确认 →'
        : isApprover
          ? '去逐条看成果并确认 →'
          : '去查看验收清单与成果 →'

  return (
    <>
      <section className="boss-hero-card" data-testid="portal-boss-hero-card">
        <div className="boss-hero-main">
          <div className="boss-hero-kicker">{isBoss ? '当前验收进度' : 'NXT · 当前下一步'}</div>
          <h2 className="boss-hero-headline">{nextStepText}</h2>
          <p className="boss-hero-sub">
            {acTotal > 0
              ? `共 ${acTotal} 项验收标准，已认可 ${approvedCount} 项，已提交 ${d.validEvidence} 份客户交付成果。`
              : '顾问发布需求清单后，您将可在此逐项查看交付成品并确认。'}
          </p>
        </div>
        <a
          href={ctaHref}
          className={`btn boss-hero-cta ${allApproved ? 'btn-ok' : ''}`}
          data-testid="portal-hero-primary-cta"
        >
          {ctaLabel}
        </a>
      </section>

      <div className="metrics">
        <Metric
          label={isBoss ? '已确认验收项' : '验收标准覆盖'}
          value={
            <>
              <NumberTicker value={isBoss ? approvedCount : d.covered} />/<NumberTicker value={acTotal} />
            </>
          }
          sub={isBoss ? `其中 ${d.covered} 项已附交付成果` : '已有有效证据的验收标准'}
        />
        <Metric label={isBoss ? '交付成果' : '有效证据'} value={<NumberTicker value={d.validEvidence} />} sub={isBoss ? '可点击放大查看原图与说明' : '客户可见且未失效'} />
        <Metric label={isBoss ? '待您确认' : '待我批准的验收标准'} value={<NumberTicker value={d.pendingAc.length} />} sub={isBoss ? '点“验收清单”逐条拍板' : '待批准 / 需重审'} />
        {d.rejectedAc.length > 0 && (
          <Metric
            label={isBoss ? '已提修改意见' : '已驳回验收标准'}
            value={<NumberTicker value={d.rejectedAc.length} />}
            sub={d.rejectedAc.join('、')}
            tone="bad"
            testId="portal-metric-rejected"
          />
        )}
        {!isBoss && <Metric label="进行中变更单" value={<NumberTicker value={openCrCount} />} sub="变更请求" />}
      </div>

      {(!isBoss || !soloFast || gl?.state === 'approved') && (
        <Panel
          title={isBoss ? '最终验收状态' : 'Go-Live 批准'}
          code="GOL"
          aside={
            gl && (
              <StateChip
                state={gl.state}
                label={
                  isBoss
                    ? gl.state === 'approved'
                      ? '已完成最终验收'
                      : gl.state === 'rejected'
                        ? '已退回整改'
                        : '待最终确认'
                    : GO_LIVE_STATE[gl.state] || gl.state
                }
              />
            )
          }
        >
          {gl ? <GoLiveSteps gl={gl} plain={isBoss} soloFast={soloFast} /> : <Empty text="暂无最终验收信息" />}
        </Panel>
      )}

      {!isBoss && (
        <Panel title="待办提示" code="TODO">
          {todoList.length ? <ul className="todo">{todoList.map((t) => <li key={t}>{t}</li>)}</ul> : <Empty text="没有待办事项" />}
        </Panel>
      )}
    </>
  )
}
