import { useEffect, useState } from 'react'
import {
  promoteCatalogTemplate,
  recordCatalogFeedback,
  recordCatalogReuse,
  reviewCatalogTemplate,
} from '../api'
import type { EngagementSummary } from '../types'
import { errorText } from './shared'

export function TemplateLifecyclePanel({
  engagementId = '',
  engagements = [],
  onChanged,
}: {
  engagementId?: string
  engagements?: EngagementSummary[]
  onChanged?: () => void
}) {
  const [mode, setMode] = useState<'reuse' | 'feedback' | 'review' | 'promote'>('reuse')
  const [selectedReuseEngId, setSelectedReuseEngId] = useState(engagementId)
  const [tplId, setTplId] = useState('')
  const [baseVer, setBaseVer] = useState('0.1.0')
  const [newVer, setNewVer] = useState('0.2.0')

  useEffect(() => {
    if (engagementId) {
      setSelectedReuseEngId(engagementId)
    } else if (engagements.length > 0 && !engagements.some((e) => e.engagement_id === selectedReuseEngId)) {
      setSelectedReuseEngId('')
    }
  }, [engagementId, engagements, selectedReuseEngId])

  // 复用记账字段
  const [customerRef, setCustomerRef] = useState('')
  const [evidenceRef, setEvidenceRef] = useState('')
  const [reuseSuccess, setReuseSuccess] = useState(true)
  const [notes, setNotes] = useState('')

  // 产品回流字段
  const [kbRefs, setKbRefs] = useState('')
  const [cmpRefs, setCmpRefs] = useState('')
  const [lessonRefs, setLessonRefs] = useState('')

  // 独立复核与人审升格字段
  const [targetLevel, setTargetLevel] = useState<'accelerator' | 'certified_solution'>('accelerator')
  const [reviewDecision, setReviewDecision] = useState<'approved' | 'rejected'>('approved')
  const [reviewNote, setReviewNote] = useState('')
  const [reviewedBy, setReviewedBy] = useState('')
  const [reason, setReason] = useState('')
  const [requireVerifiedReview, setRequireVerifiedReview] = useState(false)

  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')

  const splitRefs = (raw: string) =>
    raw
      .split(/[\n,，]/)
      .map((s) => s.trim())
      .filter(Boolean)

  const onSubmit = (event: React.FormEvent) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setErr('')
    setMsg('')

    if (mode === 'reuse') {
      const targetEngagementId = (engagementId || selectedReuseEngId).trim()
      if (!targetEngagementId) {
        setErr('复用记账必须显式关联一个真实交付项目（不允许提交伪项目编号）')
        setBusy(false)
        return
      }
      recordCatalogReuse({
        template_id: tplId.trim(),
        base_version: baseVer.trim(),
        new_version: newVer.trim(),
        engagement_id: targetEngagementId,
        customer_ref: customerRef.trim(),
        success: reuseSuccess,
        evidence_ref: evidenceRef.trim(),
        notes: notes.trim(),
      })
        .then((res) => {
          setMsg(
            `已派生不可变新版本 ${res.saved.template_id}@${res.saved.version}（保持 level=${String(res.template.level)}，累计成功复用 ${res.report.successful_reuses} 条）`,
          )
          setCustomerRef('')
          setEvidenceRef('')
          setNotes('')
          onChanged?.()
        })
        .catch((cause: unknown) => setErr(errorText(cause)))
        .finally(() => setBusy(false))
      return
    }

    if (mode === 'feedback') {
      recordCatalogFeedback({
        template_id: tplId.trim(),
        base_version: baseVer.trim(),
        new_version: newVer.trim(),
        knowledge_refs: splitRefs(kbRefs),
        component_refs: splitRefs(cmpRefs),
        lesson_refs: splitRefs(lessonRefs),
      })
        .then((res) => {
          setMsg(
            `已派生不可变新版本 ${res.saved.template_id}@${res.saved.version}（产品回流引用总数 ${res.report.feedback_ref_count}）`,
          )
          setKbRefs('')
          setCmpRefs('')
          setLessonRefs('')
          onChanged?.()
        })
        .catch((cause: unknown) => setErr(errorText(cause)))
        .finally(() => setBusy(false))
      return
    }

    if (mode === 'review') {
      reviewCatalogTemplate({
        template_id: tplId.trim(),
        base_version: baseVer.trim(),
        target_level: targetLevel,
        decision: reviewDecision,
        note: reviewNote.trim(),
      })
        .then((res) => {
          setMsg(
            `已签认两阶段独立复核凭证：${res.review.template_id}@${res.review.base_version} → ${res.review.target_level}（decision=${res.review.decision}，reviewer=${res.review.reviewer}，sha256=${res.review.attestation_sha256.slice(0, 12)}）`,
          )
          setReviewNote('')
          onChanged?.()
        })
        .catch((cause: unknown) => setErr(errorText(cause)))
        .finally(() => setBusy(false))
      return
    }

    promoteCatalogTemplate({
      template_id: tplId.trim(),
      base_version: baseVer.trim(),
      new_version: newVer.trim(),
      target_level: targetLevel,
      reviewed_by: reviewedBy.trim(),
      reason: reason.trim(),
      require_verified_review: requireVerifiedReview,
    })
      .then((res) => {
        const pr = (res.template as { promotion_record?: { review_attestation_mode?: string } }).promotion_record
        const modeTag = pr?.review_attestation_mode ? `，复核模式=${pr.review_attestation_mode}` : ''
        setMsg(
          `模板人审升格成功：${res.saved.template_id}@${res.saved.version} → ${String(res.template.level)}（旧版本原封保留${modeTag}）`,
        )
        setReviewedBy('')
        setReason('')
        onChanged?.()
      })
      .catch((cause: unknown) => setErr(errorText(cause)))
      .finally(() => setBusy(false))
  }

  const effectiveReuseEngId = (engagementId || selectedReuseEngId).trim()

  return (
    <div className="panel" data-testid="panel-template-lifecycle">
      <div className="panel__head">
        <div>
          <span className="panel__kicker">不可变模板版本演进 · 复用与升格</span>
          <h3>模板版本演进与升格</h3>
        </div>
      </div>
      <div className="panel__body">
        <p className="admin-hint">
          绝不覆盖既有版本：所有复用记账、回流挂接与等级升格一律派生递增 SemVer 新版本；升格仅限负责人/管理员，强制满足契约门禁与独立复核人（禁止自审）。
        </p>
        <div className="tabs mb-sm">
          <button type="button" className={mode === 'reuse' ? 'is-active' : ''} onClick={() => setMode('reuse')}>
            复用记账
          </button>
          <button type="button" className={mode === 'feedback' ? 'is-active' : ''} onClick={() => setMode('feedback')}>
            回流引用
          </button>
          <button type="button" className={mode === 'review' ? 'is-active' : ''} onClick={() => setMode('review')}>
            独立复核签认
          </button>
          <button type="button" className={mode === 'promote' ? 'is-active' : ''} onClick={() => setMode('promote')}>
            人审升格
          </button>
        </div>
        {err && <p className="admin-error">操作失败：{err}</p>}
        {msg && <p className="admin-ok">{msg}</p>}
        <form className="admin-form" onSubmit={onSubmit}>
          <label className="admin-field">
            <span>模板编号 *</span>
            <input value={tplId} onChange={(e) => setTplId(e.target.value)} required placeholder="如 pg-index-advisor-pattern" />
          </label>
          <label className="admin-field">
            <span>{mode === 'review' ? '基线版本 *' : '基线版本 → 新版本 *'}</span>
            <div className="row-inline">
              <input value={baseVer} onChange={(e) => setBaseVer(e.target.value)} required placeholder="0.1.0" />
              {mode !== 'review' && (
                <input value={newVer} onChange={(e) => setNewVer(e.target.value)} required placeholder="0.2.0" />
              )}
            </div>
          </label>

          {mode === 'reuse' && (
            <>
              {!engagementId && (
                <label className="admin-field">
                  <span>关联真实交付项目 *</span>
                  <select
                    value={selectedReuseEngId}
                    onChange={(e) => setSelectedReuseEngId(e.target.value)}
                    required
                    data-testid="tpl-reuse-engagement-select"
                  >
                    <option value="">请选择一个真实交付项目…</option>
                    {engagements.map((eng) => (
                      <option key={eng.engagement_id} value={eng.engagement_id}>
                        {eng.engagement_id} · {eng.customer} · {eng.title}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label className="admin-field">
                <span>脱敏客户代号（customer_ref，严禁邮箱/手机号）*</span>
                <input value={customerRef} onChange={(e) => setCustomerRef(e.target.value)} required placeholder="如 cust-fin-01" />
              </label>
              <label className="admin-field">
                <span>可核验收证据引用（evidence_ref）*</span>
                <input value={evidenceRef} onChange={(e) => setEvidenceRef(e.target.value)} required placeholder="如 ev:eval-run-01" />
              </label>
              <label className="admin-field">
                <span>复用结果</span>
                <select value={reuseSuccess ? '1' : '0'} onChange={(e) => setReuseSuccess(e.target.value === '1')}>
                  <option value="1">成功复用（计入契约门槛）</option>
                  <option value="0">未成功（诚实记账，不计入门槛）</option>
                </select>
              </label>
              <label className="admin-field">
                <span>备注</span>
                <input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="可选脱敏备注" />
              </label>
            </>
          )}

          {mode === 'feedback' && (
            <>
              <label className="admin-field">
                <span>知识库回流引用（逗号分隔）</span>
                <input value={kbRefs} onChange={(e) => setKbRefs(e.target.value)} placeholder="如 kb:pg-index-playbook" />
              </label>
              <label className="admin-field">
                <span>组件回流引用（逗号分隔）</span>
                <input value={cmpRefs} onChange={(e) => setCmpRefs(e.target.value)} placeholder="如 cmp:readonly-explain-v2" />
              </label>
              <label className="admin-field">
                <span>复盘教训引用（逗号分隔）</span>
                <input value={lessonRefs} onChange={(e) => setLessonRefs(e.target.value)} placeholder="如 lesson:join-alias-trap" />
              </label>
            </>
          )}

          {mode === 'review' && (
            <>
              <label className="admin-field">
                <span>复核目标等级 *</span>
                <select
                  value={targetLevel}
                  onChange={(e) => setTargetLevel(e.target.value as 'accelerator' | 'certified_solution')}
                >
                  <option value="accelerator">accelerator</option>
                  <option value="certified_solution">certified_solution</option>
                </select>
              </label>
              <label className="admin-field">
                <span>复核结论</span>
                <select
                  value={reviewDecision}
                  onChange={(e) => setReviewDecision(e.target.value as 'approved' | 'rejected')}
                >
                  <option value="approved">approved（批准签认）</option>
                  <option value="rejected">rejected（驳回）</option>
                </select>
              </label>
              <label className="admin-field">
                <span>复核意见（脱敏）</span>
                <input value={reviewNote} onChange={(e) => setReviewNote(e.target.value)} placeholder="如 契约指标与跨客户复用核验通过" />
              </label>
            </>
          )}

          {mode === 'promote' && (
            <>
              <label className="admin-field">
                <span>目标等级（仅允许单步升格）*</span>
                <select
                  value={targetLevel}
                  onChange={(e) => setTargetLevel(e.target.value as 'accelerator' | 'certified_solution')}
                >
                  <option value="accelerator">accelerator（需 ≥1 成功复用 + ≥1 回流）</option>
                  <option value="certified_solution">certified_solution（需 ≥2 不同客户复用 + ≥1 回流）</option>
                </select>
              </label>
              <label className="admin-field">
                <span>独立复核人邮箱（reviewed_by，不可等于当前操作人）*</span>
                <input value={reviewedBy} onChange={(e) => setReviewedBy(e.target.value)} required placeholder="如 reviewer@corp.local" />
              </label>
              <label className="admin-field">
                <span>升格审批理由</span>
                <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="如 跨客户复验通过" />
              </label>
              <label style={{ display: 'flex', gap: '0.45rem', alignItems: 'center', fontSize: '0.85rem' }}>
                <input
                  type="checkbox"
                  checked={requireVerifiedReview}
                  onChange={(e) => setRequireVerifiedReview(e.target.checked)}
                />
                <span>强制校验两阶段独立复核凭证（需复核人先签认）</span>
              </label>
            </>
          )}

          <button
            className="admin-btn admin-btn--primary"
            type="submit"
            disabled={busy || (mode === 'reuse' && !effectiveReuseEngId)}
          >
            {busy
              ? '提交中…'
              : mode === 'reuse'
                ? '派生新版本并登记复用'
                : mode === 'feedback'
                  ? '派生新版本并追加回流'
                  : mode === 'review'
                    ? '签认两阶段独立复核凭证'
                    : '提交人审单步升格'}
          </button>
        </form>
      </div>
    </div>
  )
}
