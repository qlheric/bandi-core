import { useRef, useState } from 'react'
import type { DragEvent, FormEvent } from 'react'
import * as api from './api'
import {
  approvalRoleLabel,
  canSessionDecideCr,
  CR_STATUS,
  fmtBytes,
  fmtTime,
  formatPortalError,
  RISK_TIER,
  shortSha,
  UPLOAD_STATUS,
} from './portalHelpers'
import { Empty, Panel, StateChip } from './portalPages'
import { PortalConfirmDialog, SIGNATURE_MEANING_LABELS } from './portalRoutePages'
import type { PortalAct } from './portalPages'
import PortalAccountPanel from './PortalAccountPanel'
import type { ChangeRequest, CrDraft, Decision, EngagementView, PortalAttestation, PortalUpload, SessionView } from './types'

export function ArdDocumentCard({
  ard,
  plain = false,
}: {
  ard: NonNullable<EngagementView['ard']>
  plain?: boolean
}) {
  return (
    <Panel
      title={plain ? '本期交付目标与不做清单' : `需求文档 ARD v${ard.version}`}
      code="ARD"
      aside={!plain ? <StateChip state={ard.status} /> : <span className="small dim">第 {ard.version} 版</span>}
    >
      <dl className="ard">
        <dt>{plain ? '背景目标' : '问题'}</dt>
        <dd>{ard.problem || '—'}</dd>
        <dt>{plain ? '本期包含' : '范围'}</dt>
        <dd>{ard.scope || '—'}</dd>
        <dt>{plain ? '本期不做' : '非目标'}</dt>
        <dd>{ard.non_goals?.length ? <ul>{ard.non_goals.map((g) => <li key={g}>{g}</li>)}</ul> : '—'}</dd>
        {!plain && (
          <>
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
          </>
        )}
      </dl>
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
  const ownCr = cr.submitted_by_email.trim().toLowerCase() === session.email.trim().toLowerCase()
  const canDecide = canSessionDecideCr(cr, session)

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
        <dt>影响验收项</dt>
        <dd className="mono">{cr.affected_ac_ids.length ? cr.affected_ac_ids.join(', ') : '—'}</dd>
        <dt className="portal-tech-only">风险分档</dt>
        <dd className="portal-tech-only">{RISK_TIER[cr.risk_tier] ?? cr.risk_tier}</dd>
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
            detailNote={`${cr.title}${comment.trim() ? ` · 备注：${comment.trim()}` : ' · 未填备注'}`}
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
      <details className="offline-verify-guide portal-tech-only" data-testid="portal-offline-verify-guide">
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

export function RequestsSecondaryPanels({
  view,
  session,
  attestation,
  perspective = 'boss_plain',
  activeTab = 'final',
  offlineMode = false,
  act,
  notify,
  reload,
}: {
  view: EngagementView
  session: SessionView
  attestation: PortalAttestation | null
  perspective?: 'boss_plain' | 'tech_audit'
  activeTab?: 'final' | 'changes'
  offlineMode?: boolean
  act: PortalAct
  notify: (kind: 'ok' | 'bad', text: string) => void
  reload: () => Promise<void>
}) {
  if (activeTab === 'final') {
    if (offlineMode) return null
    return (
      <PortalAccountPanel
        view={view}
        session={session}
        attestation={attestation}
        perspective={perspective}
        act={act}
        reload={reload}
      />
    )
  }
  return (
    <>
      <ChangeRequestList view={view} session={session} act={act} />
      {!offlineMode && <ChangeRequestForm view={view} act={act} />}
      {!offlineMode && <UploadZone view={view} notify={notify} reload={reload} />}
    </>
  )
}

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
