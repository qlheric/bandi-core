import { useState } from 'react'
import {
  adjudicateVendorSubmission,
  importExternalReceipt,
  saveOperatingProfile,
} from '../api'
import type {
  ComplianceProfile,
  EngagementDetail,
  OperatingMode,
} from '../types'
import { errorText, Panel } from './shared'

const MODE_LABELS: Record<OperatingMode, string> = {
  delivery: '乙方对外交付（delivery）',
  buyer_governance: '甲方采管治理（buyer_governance）',
  hybrid: '甲乙协同模式（hybrid）',
}

const COMPLIANCE_LABELS: Record<ComplianceProfile, string> = {
  standard: '标准工程合规（standard）',
  alcoa_plus: '医药 / GxP ALCOA+（alcoa_plus）',
  finance_strict: '金融严监管（finance_strict）',
}

const STATUS_BADGE: Record<string, string> = {
  verified: 'ok',
  admitted: 'ok',
  not_required: 'ok',
  unverified: 'warn',
  conditional: 'warn',
  pending: 'warn',
  submitted: 'warn',
  rejected: 'bad',
  returned: 'bad',
  blocked: 'bad',
  corrupt: 'bad',
}

export function VendorGovernancePanel({
  detail,
  onChanged,
}: {
  detail: EngagementDetail
  onChanged?: () => void
}) {
  const eid = detail.engagement.engagement_id
  const profile = detail.operating_profile
  const receipts = detail.external_receipts_summary
  const vg = detail.vendor_governance
  const gate = vg?.vendor_gate

  const [mode, setMode] = useState<OperatingMode>(profile?.operating_mode ?? 'delivery')
  const [compliance, setCompliance] = useState<ComplianceProfile>(profile?.compliance_profile ?? 'standard')
  const [gateRequired, setGateRequired] = useState<boolean>(Boolean(profile?.vendor_gate_required))
  const [profBusy, setProfBusy] = useState(false)
  const [profErr, setProfErr] = useState('')
  const [profMsg, setProfMsg] = useState('')

  const [receiptOpen, setReceiptOpen] = useState(false)
  const [receiptKind, setReceiptKind] = useState<'data_quality' | 'vendor_eval'>('vendor_eval')
  const [receiptJson, setReceiptJson] = useState('')
  const [candidateId, setCandidateId] = useState('')
  const [sourceId, setSourceId] = useState('')
  const [impBusy, setImpBusy] = useState(false)
  const [impErr, setImpErr] = useState('')
  const [impMsg, setImpMsg] = useState('')

  const [adjSubId, setAdjSubId] = useState('')
  const [adjDecision, setAdjDecision] = useState<'admitted' | 'conditional' | 'returned'>('returned')
  const [adjActor, setAdjActor] = useState('')
  const [adjReviewer, setAdjReviewer] = useState('')
  const [adjReason, setAdjReason] = useState('')
  const [adjBusy, setAdjBusy] = useState(false)
  const [adjErr, setAdjErr] = useState('')
  const [adjMsg, setAdjMsg] = useState('')

  const onSaveProfile = (e: React.FormEvent) => {
    e.preventDefault()
    if (profBusy) return
    setProfBusy(true)
    setProfErr('')
    setProfMsg('')
    saveOperatingProfile(eid, {
      operating_mode: mode,
      compliance_profile: compliance,
      vendor_gate_required: gateRequired,
    })
      .then(() => {
        setProfMsg('已更新双视角与供应商准入门禁配置（operating-profile.json）。')
        onChanged?.()
      })
      .catch((err) => setProfErr(errorText(err)))
      .finally(() => setProfBusy(false))
  }

  const onImportReceipt = (e: React.FormEvent) => {
    e.preventDefault()
    if (impBusy || !receiptJson.trim()) return
    setImpBusy(true)
    setImpErr('')
    setImpMsg('')
    importExternalReceipt(eid, {
      receipt_kind: receiptKind,
      receipt_json: receiptJson,
      candidate_id: candidateId.trim() || undefined,
      source_id: sourceId.trim() || undefined,
    })
      .then((res) => {
        const rec = res.receipt as { receipt_sha256?: string; verification_status?: string }
        setImpMsg(`已验真落盘：sha=${String(rec.receipt_sha256 ?? '').slice(0, 12)} status=${String(rec.verification_status ?? '')}`)
        setReceiptJson('')
        onChanged?.()
      })
      .catch((err) => setImpErr(errorText(err)))
      .finally(() => setImpBusy(false))
  }

  const onAdjudicate = (e: React.FormEvent) => {
    e.preventDefault()
    if (adjBusy || !adjSubId || !adjReason.trim()) return
    setAdjBusy(true)
    setAdjErr('')
    setAdjMsg('')
    adjudicateVendorSubmission(eid, adjSubId, {
      decision: adjDecision,
      reason: adjReason.trim(),
      adjudicator: adjActor.trim() || undefined,
      reviewed_by: adjReviewer.trim() || undefined,
      conditions: adjDecision === 'conditional' ? [adjReason.trim()] : undefined,
      return_reasons: adjDecision === 'returned' ? [adjReason.trim()] : undefined,
    })
      .then(() => {
        setAdjMsg(`裁决已落账并入主哈希链：${adjSubId} → ${adjDecision}`)
        setAdjReason('')
        onChanged?.()
      })
      .catch((err) => setAdjErr(errorText(err)))
      .finally(() => setAdjBusy(false))
  }

  const submissions = vg?.submissions ?? []
  const benchmarks = vg?.trusted_benchmarks ?? []
  const receiptItems = receipts?.items ?? []

  return (
    <Panel
      kicker="DUAL-MODE · EXTERNAL RECEIPTS · VENDOR GATE"
      title="双视角配置 · 外部回执与供应商准入治理（v1.8.0）"
      action={
        <span className={`pill pill--${STATUS_BADGE[gate?.status ?? 'not_required'] ?? 'warn'}`}>
          {gate?.vendor_gate_required ? `门禁启用 · ${gate.status}` : `可选治理 · ${gate?.status ?? 'not_required'}`}
        </span>
      }
    >
      <div className="kv" style={{ marginBottom: '0.6rem' }}>
        <span>运行视角</span>
        <span>{MODE_LABELS[profile?.operating_mode ?? 'delivery']}</span>
        <span>合规口径</span>
        <span>{COMPLIANCE_LABELS[profile?.compliance_profile ?? 'standard']}</span>
        <span>冻结基准 / 外部回执</span>
        <span>
          基准 {benchmarks.length} 份 · 数据体检 {receipts?.data_quality_count ?? 0} 份 · 供应商评测 {receipts?.vendor_eval_count ?? 0} 份（已核验 {receipts?.verified_vendor_eval_count ?? 0}）
        </span>
        <span>准入提交统计</span>
        <span>
          共 {gate?.submissions_count ?? 0} 份 · 绿灯准入 {gate?.admitted_count ?? 0} · 黄灯留观 {gate?.conditional_count ?? 0} · 红灯退回 {gate?.returned_count ?? 0}
        </span>
      </div>

      {gate && gate.blockers.length > 0 && (
        <div className="error-banner" style={{ marginBottom: '0.6rem' }}>
          供应商门禁阻塞项：{gate.blockers.join(' / ')}
        </div>
      )}

      <form onSubmit={onSaveProfile} style={{ display: 'flex', flexWrap: 'wrap', gap: '0.45rem', alignItems: 'center', marginBottom: '0.7rem' }}>
        <select value={mode} onChange={(e) => setMode(e.target.value as OperatingMode)} aria-label="运行视角">
          <option value="delivery">乙方交付 delivery</option>
          <option value="buyer_governance">甲方治理 buyer_governance</option>
          <option value="hybrid">甲乙协同 hybrid</option>
        </select>
        <select value={compliance} onChange={(e) => setCompliance(e.target.value as ComplianceProfile)} aria-label="合规口径">
          <option value="standard">标准 standard</option>
          <option value="alcoa_plus">医药 ALCOA+</option>
          <option value="finance_strict">金融严监管</option>
        </select>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem', fontSize: '0.82rem' }}>
          <input
            type="checkbox"
            checked={gateRequired}
            onChange={(e) => setGateRequired(e.target.checked)}
          />
          纳入 release_ready 硬门
        </label>
        <button className="admin-btn admin-btn--primary" type="submit" disabled={profBusy}>
          {profBusy ? '保存中…' : '保存双视角配置'}
        </button>
        <button className="admin-btn" type="button" onClick={() => setReceiptOpen((v) => !v)}>
          {receiptOpen ? '收起回执导入' : '导入外部只读回执'}
        </button>
      </form>
      {profErr && <div className="error-banner">{profErr}</div>}
      {profMsg && <div className="muted" style={{ marginBottom: '0.5rem' }}>{profMsg}</div>}

      {receiptOpen && (
        <form onSubmit={onImportReceipt} style={{ display: 'grid', gap: '0.4rem', marginBottom: '0.75rem', padding: '0.6rem', border: '1px solid var(--line)', borderRadius: '6px' }}>
          <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
            <select value={receiptKind} onChange={(e) => setReceiptKind(e.target.value as 'data_quality' | 'vendor_eval')}>
              <option value="vendor_eval">VendorEvalReceipt v1.0（zh-agent-bench）</option>
              <option value="data_quality">DataQualityReceipt v1.0（zhclean）</option>
            </select>
            {receiptKind === 'vendor_eval' ? (
              <input
                value={candidateId}
                onChange={(e) => setCandidateId(e.target.value)}
                placeholder="candidate_id（多候选回执必填）"
              />
            ) : (
              <input
                value={sourceId}
                onChange={(e) => setSourceId(e.target.value)}
                placeholder="可选：关联 Data Opportunity source_id"
              />
            )}
          </div>
          <textarea
            rows={4}
            value={receiptJson}
            onChange={(e) => setReceiptJson(e.target.value)}
            placeholder="粘贴标准 JSON 回执原文（自动算字节 SHA-256、剥离原始 PII 与 task_catalog，永不改变 l3_acceptance=false）"
          />
          <div>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={impBusy}>
              {impBusy ? '验真落盘中…' : '验真并不可变落盘'}
            </button>
          </div>
          {impErr && <div className="error-banner">{impErr}</div>}
          {impMsg && <div className="muted">{impMsg}</div>}
        </form>
      )}

      {receiptItems.length > 0 && (
        <div style={{ marginBottom: '0.65rem' }}>
          <div className="muted" style={{ fontSize: '0.8rem', marginBottom: '0.25rem' }}>已入库外部只读回执（原始字节 SHA-256 验真）</div>
          {receiptItems.slice(-5).map((item) => (
            <div key={`${item.receipt_sha256}:${item.candidate_id || item.source_id || ''}`} style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', fontSize: '0.82rem', padding: '0.25rem 0', borderBottom: '1px solid var(--line)' }}>
              <span>
                <code>{item.receipt_sha256.slice(0, 12)}</code> · {item.receipt_kind} · {item.candidate_id || item.source_id || item.producer}
              </span>
              <span className={`pill pill--${STATUS_BADGE[item.verification_status] ?? 'warn'}`}>
                {item.verification_status} / {item.verdict}
              </span>
            </div>
          ))}
        </div>
      )}

      {submissions.length > 0 && (
        <div>
          <div className="muted" style={{ fontSize: '0.8rem', marginBottom: '0.25rem' }}>供应商 / 候选准入台账（强制独立复核 SoD，绝不混入客户 Portal）</div>
          {submissions.map((sub) => (
            <div key={sub.submission_id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', fontSize: '0.82rem', padding: '0.3rem 0', borderBottom: '1px solid var(--line)' }}>
              <span>
                <strong>{sub.vendor_name}</strong> (<code>{sub.submission_id}</code> · {sub.candidate_id}) · 制品 <code>{sub.artifact_sha256.slice(0, 10)}</code> · 基准 <code>{sub.benchmark_id}</code>
              </span>
              <span style={{ display: 'inline-flex', gap: '0.4rem', alignItems: 'center' }}>
                <span className={`pill pill--${STATUS_BADGE[sub.status] ?? 'warn'}`}>{sub.status}</span>
                <button className="admin-btn" type="button" onClick={() => setAdjSubId(sub.submission_id)}>
                  裁决
                </button>
              </span>
            </div>
          ))}

          {adjSubId && (
            <form onSubmit={onAdjudicate} style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', marginTop: '0.55rem', paddingTop: '0.5rem', borderTop: '1px dashed var(--line)' }}>
              <span className="muted" style={{ fontSize: '0.8rem' }}>裁决对象：<code>{adjSubId}</code></span>
              <select value={adjDecision} onChange={(e) => setAdjDecision(e.target.value as 'admitted' | 'conditional' | 'returned')}>
                <option value="admitted">绿灯准入 admitted</option>
                <option value="conditional">黄灯留观 conditional</option>
                <option value="returned">红灯退回 returned</option>
              </select>
              <input
                value={adjActor}
                onChange={(e) => setAdjActor(e.target.value)}
                placeholder="可选：裁决人邮箱（主令牌可用，命名操作员自动锁定）"
              />
              <input
                value={adjReviewer}
                onChange={(e) => setAdjReviewer(e.target.value)}
                placeholder="独立复核人邮箱（admitted 必填）"
              />
              <input
                value={adjReason}
                onChange={(e) => setAdjReason(e.target.value)}
                placeholder="裁决依据 / 留观条件 / 退回原因"
                required
              />
              <button className="admin-btn admin-btn--primary" type="submit" disabled={adjBusy}>
                {adjBusy ? '提交中…' : '提交裁决'}
              </button>
              {adjErr && <div className="error-banner" style={{ width: '100%' }}>{adjErr}</div>}
              {adjMsg && <div className="muted" style={{ width: '100%' }}>{adjMsg}</div>}
            </form>
          )}
        </div>
      )}
    </Panel>
  )
}
