import { useEffect, useState } from 'react'
import type React from 'react'
import {
  assessChangeRequest,
  emergencyLeadChangeRequest,
  recordChangeRequestPostReview,
} from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { crStatusLabel, parseEvidenceRefs, postReviewOverdue } from './adminHelpers'
import { errorText } from './shared'
import type { AssessRiskTier, ChangeRequest } from '../types'

export function ChangeRequestPanel({
  engagementId,
  crs,
  crsBusy,
  crsErr,
  onReloadCrs,
  onChanged,
  onReloadPreview,
  onNotify,
}: {
  engagementId: string
  crs: ChangeRequest[]
  crsBusy: boolean
  crsErr: string
  onReloadCrs: () => void
  onChanged: () => void
  onReloadPreview: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [selectedCrId, setSelectedCrId] = useState('')
  const [assessTier, setAssessTier] = useState<AssessRiskTier>('normal')
  const [assessImpact, setAssessImpact] = useState('')
  const [assessCatalogRef, setAssessCatalogRef] = useState('')
  const [assessCatalogVersion, setAssessCatalogVersion] = useState('')
  const [assessBusy, setAssessBusy] = useState(false)
  const [assessErr, setAssessErr] = useState('')
  const [assessMsg, setAssessMsg] = useState('')
  const [leadDecision, setLeadDecision] = useState<'approved' | 'rejected'>('approved')
  const [leadComment, setLeadComment] = useState('')
  const [leadBusy, setLeadBusy] = useState(false)
  const [leadErr, setLeadErr] = useState('')
  const [leadMsg, setLeadMsg] = useState('')
  const [reviewSummary, setReviewSummary] = useState('')
  const [reviewRefsText, setReviewRefsText] = useState('')
  const [reviewBusy, setReviewBusy] = useState(false)
  const [reviewErr, setReviewErr] = useState('')
  const [reviewMsg, setReviewMsg] = useState('')
  const { confirmAction, modalProps } = useConfirmDialog()

  useEffect(() => {
    setSelectedCrId((prev) => (prev && crs.some((row) => row.cr_id === prev) ? prev : (crs[0]?.cr_id ?? '')))
  }, [crs])

  useEffect(() => {
    setAssessTier('normal')
    setAssessImpact('')
    setAssessCatalogRef('')
    setAssessCatalogVersion('')
    setLeadDecision('approved')
    setLeadComment('')
    setReviewSummary('')
    setReviewRefsText('')
    setAssessErr('')
    setAssessMsg('')
    setLeadErr('')
    setLeadMsg('')
    setReviewErr('')
    setReviewMsg('')
  }, [selectedCrId])

  const selectedCr = crs.find((row) => row.cr_id === selectedCrId) ?? null
  const leadDone = selectedCr ? selectedCr.approvals.some((a) => a.step === 'fde_lead') : false
  const leadCanSubmit = Boolean(selectedCr && selectedCr.status === 'pending_approval' && !leadDone)
  const hasPostReview = Boolean(selectedCr && selectedCr.post_review && selectedCr.post_review.reviewed_at)
  const reviewCanSubmit = Boolean(
    selectedCr && selectedCr.status === 'approved' && selectedCr.post_review_due_at && !hasPostReview,
  )

  const onAssess = (event: React.FormEvent) => {
    event.preventDefault()
    if (!selectedCr || assessBusy) return
    if (!assessImpact.trim()) {
      setAssessErr('影响分析必填')
      return
    }
    setAssessBusy(true)
    setAssessErr('')
    setAssessMsg('')
    assessChangeRequest(engagementId, selectedCr.cr_id, {
      risk_tier: assessTier,
      impact_analysis: assessImpact,
      catalog_ref: assessTier === 'standard' ? assessCatalogRef : '',
      catalog_version: assessTier === 'standard' ? assessCatalogVersion : '',
    })
      .then((res) => {
        const text = `变更单 ${res.change_request.cr_id} 评估已记录：status=${res.change_request.status} 风险档=${res.change_request.risk_tier}（FDE 评估不自动批准客户 CR）`
        setAssessMsg(text)
        onNotify?.('ok', text)
        onReloadCrs()
        onChanged()
        onReloadPreview()
      })
      .catch((cause: unknown) => setAssessErr(errorText(cause)))
      .finally(() => setAssessBusy(false))
  }

  const onEmergencyLead = (event: React.FormEvent) => {
    event.preventDefault()
    if (!selectedCr || leadBusy) return
    void confirmAction({
      kicker: '紧急变更 · FDE Lead 首签',
      title: '确认 FDE Lead 紧急首签',
      description: '确认以 FDE Lead 身份记录该紧急变更单的首次签批？该操作由后端固定 actor_role=fde_lead，不代表客户决定。',
      confirmLabel: '确认记录首签',
    }).then((ok) => {
      if (!ok) return
      setLeadBusy(true)
      setLeadErr('')
      setLeadMsg('')
      emergencyLeadChangeRequest(engagementId, selectedCr.cr_id, {
        decision: leadDecision,
        comment: leadComment,
      })
        .then((res) => {
          const text = `FDE Lead 首签已记录（decision=${leadDecision}）：status=${res.change_request.status}，后续步骤由客户在门户自行决定`
          setLeadMsg(text)
          onNotify?.('ok', text)
          onReloadCrs()
          onChanged()
          onReloadPreview()
        })
        .catch((cause: unknown) => setLeadErr(errorText(cause)))
        .finally(() => setLeadBusy(false))
    })
  }

  const onPostReview = (event: React.FormEvent) => {
    event.preventDefault()
    if (!selectedCr || reviewBusy) return
    const refs = parseEvidenceRefs(reviewRefsText)
    setReviewBusy(true)
    setReviewErr('')
    setReviewMsg('')
    recordChangeRequestPostReview(engagementId, selectedCr.cr_id, {
      summary: reviewSummary,
      evidence_refs: refs,
    })
      .then((res) => {
        const text = `紧急变更单 ${res.change_request.cr_id} 的复盘已登记（不可重复覆盖；仅内部记录，不替代客户审批）`
        setReviewMsg(text)
        onNotify?.('ok', text)
        setReviewSummary('')
        setReviewRefsText('')
        onReloadCrs()
        onChanged()
        onReloadPreview()
      })
      .catch((cause: unknown) => setReviewErr(errorText(cause)))
      .finally(() => setReviewBusy(false))
  }

  return (
    <div id="section-change-requests" className="panel admin-cr" data-testid="panel-change-requests">
      <ActionConfirmModal {...modalProps} />
      <header className="panel__head">
        <div>
          <span className="panel__kicker">FDE 评估 · 紧急 Lead 首签 · 24h 复盘</span>
          <h2>变更单治理（CR）</h2>
        </div>
        <button
          className="ghost-btn"
          type="button"
          onClick={onReloadCrs}
          disabled={crsBusy}
          data-testid="cr-refresh-btn"
        >
          {crsBusy ? '读取中…' : '刷新变更单'}
        </button>
      </header>
      <p className="admin-hint">
        仅内部工作台：变更单列表只读显示。FDE 评估不自动批准客户 CR（standard 档需命中预授权目录，由后端最终校验）；FDE Lead 首签仅对 emergency 档，由后端固定 actor_role=fde_lead；紧急复盘为紧急变更批准后的内部记录，不替代客户审批。客户决定仍在客户门户完成。
      </p>
      {crsErr && <p className="admin-error">读取变更单失败：{crsErr}</p>}
      {crs.length > 0 ? (
        <div className="admin-table">
          {crs.map((row) => {
            const tier = row.risk_tier || '未评估'
            const due = row.post_review_due_at || ''
            const overdue = postReviewOverdue(due)
            const reviewed = Boolean(row.post_review && row.post_review.reviewed_at)
            const selected = row.cr_id === selectedCrId
            return (
              <div
                className={`admin-row admin-cr__row ${selected ? 'is-selected' : ''}`}
                key={row.cr_id}
                data-testid={`cr-row-${row.cr_id}`}
              >
                <div className="admin-row__main">
                  <b>{row.title || row.cr_id}</b>
                  <small>
                    状态：{crStatusLabel(row.status)} · 风险档：{tier}
                    {row.assessed_by ? ` · 评估人 ${row.assessed_by}` : ''}
                    {row.impact_analysis ? ` · 影响：${row.impact_analysis}` : ''}
                  </small>
                  <small>
                    {due ? `复盘期限：${due}${reviewed ? ' · 已复盘' : overdue ? ' · 复盘逾期' : ' · 未复盘'}` : '无复盘期限'}
                    {row.catalog_ref ? ` · 目录 ${row.catalog_ref}@${row.catalog_version}` : ''}
                    {row.approvals && row.approvals.length > 0
                      ? ` · 签批步骤：${row.approvals.map((a) => `${a.step}:${a.decision}`).join(' → ')}`
                      : ''}
                  </small>
                  {reviewed && row.post_review.summary && (
                    <small>
                      复盘：{row.post_review.summary} · 引用 {(row.post_review.evidence_refs ?? []).join(', ') || '—'}
                      {row.post_review.reviewed_by ? ` · 登记人 ${row.post_review.reviewed_by}` : ''}
                      {row.post_review.reviewed_at ? ` @ ${row.post_review.reviewed_at}` : ''}
                    </small>
                  )}
                  <code>{row.cr_id}</code>
                </div>
                <div className="admin-row__actions">
                  <button
                    className={`admin-btn ${selected ? 'is-active' : ''}`}
                    type="button"
                    onClick={() => setSelectedCrId(row.cr_id)}
                    data-testid={`cr-select-${row.cr_id}`}
                  >
                    {selected ? '当前选中' : '选择操作'}
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      ) : (
        <p className="note">{crsBusy ? '正在读取变更单列表…' : '还没有客户变更单。'}</p>
      )}

      {selectedCr && (
        <div className="admin-cr__ops" data-testid="cr-ops-area">
          <p className="admin-hint">
            当前操作变更单：<code>{selectedCr.cr_id}</code> · {selectedCr.title} · 状态 {selectedCr.status} · 风险档{' '}
            {selectedCr.risk_tier || '未评估'}
          </p>

          <div className="admin-cr__op" data-testid="cr-op-assess">
            <strong>FDE 评估</strong>
            <p className="admin-hint">
              仅 status=requested 可评估；standard 档必须命中预授权目录（catalog_ref + catalog_version），否则后端拒绝；normal / high / emergency 进入待客户批准。FDE 评估不自动批准客户 CR。
            </p>
            <form className="admin-form" onSubmit={onAssess}>
              <label>
                <span>风险分级</span>
                <select
                  value={assessTier}
                  onChange={(e) => setAssessTier(e.target.value as AssessRiskTier)}
                  data-testid="cr-assess-tier"
                >
                  <option value="standard">标准变更（standard · 需预授权目录）</option>
                  <option value="normal">常规变更（normal）</option>
                  <option value="high">高风险变更（high）</option>
                  <option value="emergency">紧急热修（emergency）</option>
                </select>
              </label>
              <label>
                <span>影响分析</span>
                <textarea
                  rows={2}
                  value={assessImpact}
                  onChange={(e) => setAssessImpact(e.target.value)}
                  placeholder="影响分析（必填）"
                  data-testid="cr-assess-impact"
                />
              </label>
              {assessTier === 'standard' && (
                <>
                  <label>
                    <span>预授权目录编号</span>
                    <input
                      type="text"
                      value={assessCatalogRef}
                      onChange={(e) => setAssessCatalogRef(e.target.value)}
                      placeholder="预授权目录条目编号"
                      autoComplete="off"
                      data-testid="cr-assess-catalog-ref"
                    />
                  </label>
                  <label>
                    <span>预授权目录版本</span>
                    <input
                      type="text"
                      value={assessCatalogVersion}
                      onChange={(e) => setAssessCatalogVersion(e.target.value)}
                      placeholder="预授权目录版本"
                      autoComplete="off"
                      data-testid="cr-assess-catalog-ver"
                    />
                  </label>
                </>
              )}
              <button
                className="admin-btn admin-btn--primary"
                type="submit"
                disabled={assessBusy || selectedCr.status !== 'requested'}
                data-testid="cr-assess-submit"
              >
                {assessBusy ? '提交中…' : '提交 FDE 评估'}
              </button>
            </form>
            {assessErr && <p className="admin-error">评估失败：{assessErr}</p>}
            {assessMsg && <p className="admin-ok">{assessMsg}</p>}
          </div>

          {selectedCr.risk_tier === 'emergency' && (
            <div className="admin-cr__op" data-testid="cr-op-lead">
              <strong>紧急 Lead 首签（FDE Lead 身份，仅 emergency 档）</strong>
              <p className="admin-hint">
                仅在 emergency 变更单处于待审批且尚无 fde_lead 步骤时可用；提交前会再次确认。该步骤由后端固定 actor_role=fde_lead，不代表客户批准，也不允许选择客户身份。
              </p>
              <form className="admin-form" onSubmit={onEmergencyLead}>
                <label>
                  <span>签批结论</span>
                  <select
                    value={leadDecision}
                    onChange={(e) => setLeadDecision(e.target.value as 'approved' | 'rejected')}
                    data-testid="cr-lead-decision"
                  >
                    <option value="approved">批准（approved）</option>
                    <option value="rejected">驳回（rejected）</option>
                  </select>
                </label>
                <label>
                  <span>签批备注</span>
                  <textarea
                    rows={2}
                    value={leadComment}
                    onChange={(e) => setLeadComment(e.target.value)}
                    placeholder="签批备注（可选）"
                    data-testid="cr-lead-comment"
                  />
                </label>
                <button
                  className="admin-btn admin-btn--primary"
                  type="submit"
                  disabled={leadBusy || !leadCanSubmit}
                  data-testid="cr-lead-submit"
                >
                  {leadBusy ? '提交中…' : '记录 FDE Lead 首签'}
                </button>
              </form>
              {leadErr && <p className="admin-error">首签失败：{leadErr}</p>}
              {leadMsg && <p className="admin-ok">{leadMsg}</p>}
            </div>
          )}

          {selectedCr.risk_tier === 'emergency' && (
            <div className="admin-cr__op" data-testid="cr-op-review">
              <strong>紧急复盘登记（仅 emergency 变更批准后）</strong>
              <p className="admin-hint">
                仅已批准且带 24h 复盘期限的 emergency 变更可登记；已登记过复盘不可重复覆盖（后端拒绝）。复盘为内部记录，不替代客户审批。
              </p>
              <form className="admin-form" onSubmit={onPostReview}>
                <label>
                  <span>复盘结论</span>
                  <textarea
                    rows={2}
                    value={reviewSummary}
                    onChange={(e) => setReviewSummary(e.target.value)}
                    placeholder="复盘结论（必填）"
                    data-testid="cr-review-summary"
                  />
                </label>
                <label>
                  <span>关联证据引用</span>
                  <textarea
                    rows={2}
                    value={reviewRefsText}
                    onChange={(e) => setReviewRefsText(e.target.value)}
                    placeholder="每行或逗号分隔一条引用标识"
                    data-testid="cr-review-refs"
                  />
                </label>
                <button
                  className="admin-btn admin-btn--primary"
                  type="submit"
                  disabled={reviewBusy || !reviewCanSubmit}
                  data-testid="cr-review-submit"
                >
                  {reviewBusy ? '提交中…' : '登记紧急复盘'}
                </button>
              </form>
              {reviewErr && <p className="admin-error">复盘登记失败：{reviewErr}</p>}
              {reviewMsg && <p className="admin-ok">{reviewMsg}</p>}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
