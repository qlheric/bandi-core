import { useRef, useState } from 'react'
import {
  adjudicateVendorSubmission,
  bindVendorSubmissionReceipt,
  createVendorSubmission,
  importExternalReceipt,
  registerVendorBenchmark,
  saveOperatingProfile,
} from '../api'
import type {
  ComplianceProfile,
  EngagementDetail,
  OperatingMode,
} from '../types'
import { errorText, Panel } from './shared'

const MAX_RECEIPT_UPLOAD_BYTES = 2 * 1024 * 1024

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
  const oppSources = detail.data_opportunity?.sources ?? []

  const [mode, setMode] = useState<OperatingMode>(profile?.operating_mode ?? 'delivery')
  const [compliance, setCompliance] = useState<ComplianceProfile>(profile?.compliance_profile ?? 'standard')
  const [gateRequired, setGateRequired] = useState<boolean>(Boolean(profile?.vendor_gate_required))
  const [profBusy, setProfBusy] = useState(false)
  const [profErr, setProfErr] = useState('')
  const [profMsg, setProfMsg] = useState('')

  // 登记买方冻结评测基准（v1.10 实战闭环：全 UI 可操作，零强制 CLI）
  const [benchOpen, setBenchOpen] = useState(false)
  const [benchId, setBenchId] = useState('')
  const [benchScenario, setBenchScenario] = useState('pharma_compliance')
  const [benchSplit, setBenchSplit] = useState<'blind' | 'dev'>('blind')
  const [benchDatasetSha, setBenchDatasetSha] = useState('')
  const [benchManifestSha, setBenchManifestSha] = useState('')
  const [benchTaskCount, setBenchTaskCount] = useState('32')
  const [benchNote, setBenchNote] = useState('')
  const [benchBusy, setBenchBusy] = useState(false)
  const [benchErr, setBenchErr] = useState('')
  const [benchMsg, setBenchMsg] = useState('')

  // 外部回执导入（支持本地 .json 文件直读 + 粘贴双模式）
  const [receiptOpen, setReceiptOpen] = useState(false)
  const [receiptKind, setReceiptKind] = useState<'data_quality' | 'vendor_eval' | 'tool_run'>('vendor_eval')
  const [receiptJson, setReceiptJson] = useState('')
  const [receiptFileName, setReceiptFileName] = useState('')
  const [candidateId, setCandidateId] = useState('')
  const [sourceId, setSourceId] = useState('')
  const [runScope, setRunScope] = useState('')
  const [receiptBenchmarkId, setReceiptBenchmarkId] = useState('')
  const [impBusy, setImpBusy] = useState(false)
  const [impErr, setImpErr] = useState('')
  const [impMsg, setImpMsg] = useState('')
  const fileInputRef = useRef<HTMLInputElement>(null)

  // 登记供应商 / 候选提交 + 绑定回执
  const [subOpen, setSubOpen] = useState(false)
  const [subId, setSubId] = useState('')
  const [subVendorId, setSubVendorId] = useState('')
  const [subVendorName, setSubVendorName] = useState('')
  const [subCandidateId, setSubCandidateId] = useState('')
  const [subArtifactSha, setSubArtifactSha] = useState('')
  const [subBenchmarkId, setSubBenchmarkId] = useState('')
  const [subLabel, setSubLabel] = useState('')
  const [subBusy, setSubBusy] = useState(false)
  const [subErr, setSubErr] = useState('')
  const [subMsg, setSubMsg] = useState('')

  const [bindSubId, setBindSubId] = useState('')
  const [bindReceiptSha, setBindReceiptSha] = useState('')
  const [bindBusy, setBindBusy] = useState(false)
  const [bindErr, setBindErr] = useState('')
  const [bindMsg, setBindMsg] = useState('')

  const [adjSubId, setAdjSubId] = useState('')
  const [adjDecision, setAdjDecision] = useState<'admitted' | 'conditional' | 'returned'>('returned')
  const [adjActor, setAdjActor] = useState('')
  const [adjReviewer, setAdjReviewer] = useState('')
  const [adjReason, setAdjReason] = useState('')
  const [adjBusy, setAdjBusy] = useState(false)
  const [adjErr, setAdjErr] = useState('')
  const [adjMsg, setAdjMsg] = useState('')

  const submissions = vg?.submissions ?? []
  const benchmarks = vg?.trusted_benchmarks ?? []
  const receiptItems = receipts?.items ?? []
  const vendorEvalReceipts = receiptItems.filter((item) => item.receipt_kind === 'vendor_eval')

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

  const onRegisterBenchmark = (e: React.FormEvent) => {
    e.preventDefault()
    if (benchBusy) return
    const parsedCount = Number(benchTaskCount)
    if (!Number.isInteger(parsedCount) || parsedCount <= 0) {
      setBenchErr('task_count 必须是正整数')
      return
    }
    setBenchBusy(true)
    setBenchErr('')
    setBenchMsg('')
    registerVendorBenchmark(eid, {
      benchmark_id: benchId.trim(),
      scenario: benchScenario.trim(),
      split: benchSplit,
      dataset_sha256: benchDatasetSha.trim().toLowerCase(),
      manifest_sha256: benchManifestSha.trim().toLowerCase(),
      task_count: parsedCount,
      note: benchNote.trim() || undefined,
    })
      .then(() => {
        setBenchMsg(`已不可变登记买方冻结基准：${benchId.trim()}（${benchSplit} · ${parsedCount} 题）`)
        setBenchId('')
        setBenchDatasetSha('')
        setBenchManifestSha('')
        setBenchNote('')
        setBenchOpen(false)
        onChanged?.()
      })
      .catch((err) => setBenchErr(errorText(err)))
      .finally(() => setBenchBusy(false))
  }

  const onPickReceiptFile = (file: File | undefined) => {
    if (!file) return
    setImpErr('')
    if (file.size > MAX_RECEIPT_UPLOAD_BYTES) {
      setImpErr(`回执文件超过 2 MiB 上限（当前 ${(file.size / 1024).toFixed(1)} KiB），请核对是否为标准回执 JSON。`)
      if (fileInputRef.current) fileInputRef.current.value = ''
      return
    }
    file
      .text()
      .then((content) => {
        setReceiptJson(content)
        setReceiptFileName(`${file.name} (${(file.size / 1024).toFixed(1)} KiB)`)
      })
      .catch((err) => setImpErr(`读取本地文件失败：${errorText(err)}`))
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
      candidate_id: receiptKind === 'vendor_eval' ? (candidateId.trim() || undefined) : undefined,
      benchmark_id: receiptKind === 'vendor_eval' ? (receiptBenchmarkId.trim() || undefined) : undefined,
      source_id: receiptKind === 'data_quality' ? (sourceId.trim() || undefined) : undefined,
      run_scope: receiptKind === 'tool_run' ? (runScope.trim() || undefined) : undefined,
    })
      .then((res) => {
        const rec = res.receipt as { receipt_sha256?: string; verification_status?: string }
        setImpMsg(`已验真落盘：sha=${String(rec.receipt_sha256 ?? '').slice(0, 12)} status=${String(rec.verification_status ?? '')}`)
        setReceiptJson('')
        setReceiptFileName('')
        if (fileInputRef.current) fileInputRef.current.value = ''
        onChanged?.()
      })
      .catch((err) => setImpErr(errorText(err)))
      .finally(() => setImpBusy(false))
  }

  const onCreateSubmission = (e: React.FormEvent) => {
    e.preventDefault()
    if (subBusy) return
    const targetBench = subBenchmarkId.trim() || (benchmarks[0]?.benchmark_id ?? '')
    if (!targetBench) {
      setSubErr('请先登记至少 1 份买方冻结评测基准（benchmark_id）')
      return
    }
    setSubBusy(true)
    setSubErr('')
    setSubMsg('')
    createVendorSubmission(eid, {
      submission_id: subId.trim(),
      vendor_id: subVendorId.trim(),
      vendor_name: subVendorName.trim(),
      candidate_id: subCandidateId.trim(),
      artifact_sha256: subArtifactSha.trim().toLowerCase(),
      benchmark_id: targetBench,
      artifact_label: subLabel.trim() || undefined,
    })
      .then(() => {
        setSubMsg(`已登记外部候选提交：${subId.trim()}（${subVendorName.trim()}）`)
        setSubId('')
        setSubVendorId('')
        setSubVendorName('')
        setSubCandidateId('')
        setSubArtifactSha('')
        setSubLabel('')
        setSubOpen(false)
        onChanged?.()
      })
      .catch((err) => setSubErr(errorText(err)))
      .finally(() => setSubBusy(false))
  }

  const onBindReceipt = (e: React.FormEvent) => {
    e.preventDefault()
    if (bindBusy || !bindSubId || !bindReceiptSha.trim()) return
    setBindBusy(true)
    setBindErr('')
    setBindMsg('')
    bindVendorSubmissionReceipt(eid, bindSubId, bindReceiptSha.trim().toLowerCase())
      .then(() => {
        setBindMsg(`已不可改绑绑定回执：${bindSubId} ↔ ${bindReceiptSha.trim().slice(0, 12)}`)
        setBindSubId('')
        setBindReceiptSha('')
        onChanged?.()
      })
      .catch((err) => setBindErr(errorText(err)))
      .finally(() => setBindBusy(false))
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
          基准 {benchmarks.length} 份 · 数据体检 {receipts?.data_quality_count ?? 0} 份 · 供应商评测 {receipts?.vendor_eval_count ?? 0} 份（已核验 {receipts?.verified_vendor_eval_count ?? 0}） · 工具回执 {receipts?.tool_run_count ?? 0} 份（已验真 {receipts?.verified_tool_run_count ?? 0}）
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
        <button className="admin-btn" type="button" onClick={() => setBenchOpen((v) => !v)}>
          {benchOpen ? '收起冻结基准' : '+ 登记冻结基准'}
        </button>
        <button className="admin-btn" type="button" onClick={() => setReceiptOpen((v) => !v)}>
          {receiptOpen ? '收起回执导入' : '导入外部只读回执'}
        </button>
        <button className="admin-btn" type="button" onClick={() => setSubOpen((v) => !v)}>
          {subOpen ? '收起供应商提交' : '+ 登记供应商提交'}
        </button>
      </form>
      {profErr && <div className="error-banner">{profErr}</div>}
      {profMsg && <div className="muted" style={{ marginBottom: '0.5rem' }}>{profMsg}</div>}
      {benchMsg && <div className="admin-ok" style={{ marginBottom: '0.5rem' }}>{benchMsg}</div>}
      {subMsg && <div className="admin-ok" style={{ marginBottom: '0.5rem' }}>{subMsg}</div>}
      {bindMsg && <div className="admin-ok" style={{ marginBottom: '0.5rem' }}>{bindMsg}</div>}

      {benchOpen && (
        <form onSubmit={onRegisterBenchmark} className="admin-form" style={{ marginBottom: '0.75rem', padding: '0.7rem', border: '1px solid var(--line)', borderRadius: '6px' }}>
          <label>
            <span>基准 ID（benchmark_id）*</span>
            <input value={benchId} onChange={(e) => setBenchId(e.target.value)} placeholder="如 zh-agent-bench-blind-v2" required />
          </label>
          <label>
            <span>场景与切分（scenario / split）*</span>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: '0.4rem' }}>
              <input value={benchScenario} onChange={(e) => setBenchScenario(e.target.value)} aria-label="评测场景" required />
              <select value={benchSplit} onChange={(e) => setBenchSplit(e.target.value as 'blind' | 'dev')} aria-label="评测集切分">
                <option value="blind">blind（正式盲测）</option>
                <option value="dev">dev（开发调试）</option>
              </select>
            </div>
          </label>
          <label>
            <span>数据集 SHA-256（64位小写 hex）*</span>
            <input value={benchDatasetSha} onChange={(e) => setBenchDatasetSha(e.target.value)} placeholder="dataset_sha256" required />
          </label>
          <label>
            <span>清单 SHA-256（64位小写 hex）*</span>
            <input value={benchManifestSha} onChange={(e) => setBenchManifestSha(e.target.value)} placeholder="manifest_sha256" required />
          </label>
          <label>
            <span>题目数（task_count）*</span>
            <input type="number" min={1} value={benchTaskCount} onChange={(e) => setBenchTaskCount(e.target.value)} required />
          </label>
          <label>
            <span>备注（可选）</span>
            <input value={benchNote} onChange={(e) => setBenchNote(e.target.value)} placeholder="说明冻结日期与来源版本" />
          </label>
          <div style={{ gridColumn: '1 / -1', display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={benchBusy}>
              {benchBusy ? '登记中…' : '不可变登记冻结基准'}
            </button>
            {benchErr && <span className="error-banner">{benchErr}</span>}
          </div>
        </form>
      )}

      {receiptOpen && (
        <form onSubmit={onImportReceipt} style={{ display: 'grid', gap: '0.45rem', marginBottom: '0.75rem', padding: '0.7rem', border: '1px solid var(--line)', borderRadius: '6px' }}>
          <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap', alignItems: 'center' }}>
            <select
              value={receiptKind}
              onChange={(e) => setReceiptKind(e.target.value as 'data_quality' | 'vendor_eval' | 'tool_run')}
              aria-label="外部回执类型"
            >
              <option value="vendor_eval">VendorEvalReceipt v1.0（zh-agent-bench）</option>
              <option value="data_quality">DataQualityReceipt v1.0（zhclean）</option>
              <option value="tool_run">ToolReceipt v1.0（外部只读微工具 / WF）</option>
            </select>
            {receiptKind === 'vendor_eval' ? (
              <>
                <input
                  value={candidateId}
                  onChange={(e) => setCandidateId(e.target.value)}
                  aria-label="候选 ID"
                  placeholder="candidate_id（多候选回执必填）"
                />
                {benchmarks.length > 0 && (
                  <select
                    value={receiptBenchmarkId}
                    onChange={(e) => setReceiptBenchmarkId(e.target.value)}
                    aria-label="关联买方冻结基准"
                  >
                    <option value="">自动匹配已登记冻结基准</option>
                    {benchmarks.map((b) => (
                      <option key={b.benchmark_id} value={b.benchmark_id}>
                        {b.benchmark_id} ({b.split} · {b.task_count}题)
                      </option>
                    ))}
                  </select>
                )}
              </>
            ) : receiptKind === 'tool_run' ? (
              <input
                value={runScope}
                onChange={(e) => setRunScope(e.target.value)}
                aria-label="工具执行范围"
                placeholder="可选：run_scope（如 ac-1 / wf-9）"
              />
            ) : (
              <>
                <input
                  value={sourceId}
                  onChange={(e) => setSourceId(e.target.value)}
                  aria-label="关联数据源 ID"
                  list="bandi-opportunity-source-ids"
                  placeholder="可选：关联 Data Opportunity source_id"
                />
                {oppSources.length > 0 && (
                  <datalist id="bandi-opportunity-source-ids">
                    {oppSources.map((src) => (
                      <option key={src.source_id} value={src.source_id}>
                        {src.name}
                      </option>
                    ))}
                  </datalist>
                )}
              </>
            )}
          </div>
          <div className="file-drop-row">
            <label className="admin-btn" style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <span>选择本地 JSON 文件（≤2 MiB）</span>
              <input
                ref={fileInputRef}
                type="file"
                accept=".json,application/json"
                aria-label="选择外部回执 JSON 文件"
                style={{ display: 'none' }}
                onChange={(e) => onPickReceiptFile(e.target.files?.[0])}
              />
            </label>
            <span className="muted" style={{ fontSize: '0.8rem' }}>
              {receiptFileName ? `已载入：${receiptFileName}` : '支持大回执文件直选（如 300KB+ zh-agent-bench 盲测回执），或在下方直接粘贴原文'}
            </span>
          </div>
          <textarea
            rows={4}
            value={receiptJson}
            onChange={(e) => setReceiptJson(e.target.value)}
            aria-label="外部回执 JSON 原文"
            placeholder="粘贴标准 JSON 回执原文（或点上方按钮选本地 .json 文件；自动算字节 SHA-256、剥离原始 PII 与 task_catalog，永不改变 l3_acceptance=false）"
          />
          <div>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={impBusy || !receiptJson.trim()}>
              {impBusy ? '验真落盘中…' : '验真并不可变落盘'}
            </button>
          </div>
          {impErr && <div className="error-banner">{impErr}</div>}
          {impMsg && <div className="admin-ok">{impMsg}</div>}
        </form>
      )}

      {subOpen && (
        <form onSubmit={onCreateSubmission} className="admin-form" style={{ marginBottom: '0.75rem', padding: '0.7rem', border: '1px solid var(--line)', borderRadius: '6px' }}>
          <label>
            <span>提交单 ID（submission_id）*</span>
            <input value={subId} onChange={(e) => setSubId(e.target.value)} placeholder="如 sub-vendor-a-01" required />
          </label>
          <label>
            <span>供应商 ID（vendor_id）*</span>
            <input value={subVendorId} onChange={(e) => setSubVendorId(e.target.value)} placeholder="如 vendor-acme" required />
          </label>
          <label>
            <span>供应商名称（vendor_name）*</span>
            <input value={subVendorName} onChange={(e) => setSubVendorName(e.target.value)} placeholder="如 候选商 A" required />
          </label>
          <label>
            <span>候选模型/方案 ID（candidate_id）*</span>
            <input value={subCandidateId} onChange={(e) => setSubCandidateId(e.target.value)} placeholder="须与回执 candidate_id 一致" required />
          </label>
          <label>
            <span>交付制品 SHA-256（64位小写 hex）*</span>
            <input value={subArtifactSha} onChange={(e) => setSubArtifactSha(e.target.value)} placeholder="artifact_sha256" required />
          </label>
          <label>
            <span>绑定冻结基准（benchmark_id）*</span>
            {benchmarks.length > 0 ? (
              <select
                value={subBenchmarkId || benchmarks[0].benchmark_id}
                onChange={(e) => setSubBenchmarkId(e.target.value)}
                aria-label="绑定买方冻结基准"
              >
                {benchmarks.map((b) => (
                  <option key={b.benchmark_id} value={b.benchmark_id}>
                    {b.benchmark_id} ({b.split})
                  </option>
                ))}
              </select>
            ) : (
              <input value={subBenchmarkId} onChange={(e) => setSubBenchmarkId(e.target.value)} placeholder="请先登记冻结基准" required />
            )}
          </label>
          <label style={{ gridColumn: '1 / -1' }}>
            <span>制品标签（可选）</span>
            <input value={subLabel} onChange={(e) => setSubLabel(e.target.value)} placeholder="如 vendor-a-release-v1.2" />
          </label>
          <div style={{ gridColumn: '1 / -1', display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={subBusy}>
              {subBusy ? '登记中…' : '登记外部供应商提交'}
            </button>
            {subErr && <span className="error-banner">{subErr}</span>}
          </div>
        </form>
      )}

      {benchmarks.length > 0 && (
        <div style={{ marginBottom: '0.65rem' }}>
          <div className="muted" style={{ fontSize: '0.8rem', marginBottom: '0.25rem' }}>已登记买方冻结评测基准（不可变 SHA-256）</div>
          {benchmarks.map((b) => (
            <div key={b.benchmark_id} style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', fontSize: '0.82rem', padding: '0.22rem 0', borderBottom: '1px solid var(--line)' }}>
              <span>
                <code>{b.benchmark_id}</code> · {b.scenario} ({b.split} · {b.task_count}题) · dataset <code>{b.dataset_sha256.slice(0, 12)}</code>
              </span>
              <span className="pill pill--ok">FROZEN</span>
            </div>
          ))}
        </div>
      )}

      {receiptItems.length > 0 && (
        <div style={{ marginBottom: '0.65rem' }}>
          <div className="muted" style={{ fontSize: '0.8rem', marginBottom: '0.25rem' }}>已入库外部只读回执（原始字节 SHA-256 验真）</div>
          {receiptItems.slice(-6).map((item) => (
            <div key={`${item.receipt_sha256}:${item.candidate_id || item.source_id || item.tool_id || ''}`} style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', fontSize: '0.82rem', padding: '0.25rem 0', borderBottom: '1px solid var(--line)' }}>
              <span>
                <code>{item.receipt_sha256.slice(0, 12)}</code> · {item.receipt_kind} ·{' '}
                {item.receipt_kind === 'tool_run'
                  ? `${item.tool_id || item.producer}${item.plugin_id ? ` (${item.plugin_id})` : ''}${item.current_plugin_binding ? ` [${item.current_plugin_binding}]` : ''}`
                  : item.candidate_id || item.source_id || item.producer}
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
                {sub.linked_receipt_sha256 ? <> · 回执 <code>{sub.linked_receipt_sha256.slice(0, 10)}</code></> : ' · 未绑定回执'}
              </span>
              <span style={{ display: 'inline-flex', gap: '0.4rem', alignItems: 'center' }}>
                <span className={`pill pill--${STATUS_BADGE[sub.status] ?? 'warn'}`}>{sub.status}</span>
                {!sub.linked_receipt_sha256 && (
                  <button
                    className="admin-btn"
                    type="button"
                    onClick={() => {
                      setBindSubId(sub.submission_id)
                      setBindErr('')
                      const matched = vendorEvalReceipts.find((r) => r.candidate_id === sub.candidate_id)
                      setBindReceiptSha(matched?.receipt_sha256 ?? '')
                    }}
                  >
                    绑定回执
                  </button>
                )}
                <button className="admin-btn" type="button" onClick={() => setAdjSubId(sub.submission_id)}>
                  裁决
                </button>
              </span>
            </div>
          ))}

          {bindSubId && (
            <form onSubmit={onBindReceipt} style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', marginTop: '0.55rem', paddingTop: '0.5rem', borderTop: '1px dashed var(--line)' }}>
              <span className="muted" style={{ fontSize: '0.8rem' }}>绑定提交：<code>{bindSubId}</code></span>
              {vendorEvalReceipts.length > 0 ? (
                <select
                  value={bindReceiptSha}
                  onChange={(e) => setBindReceiptSha(e.target.value)}
                  aria-label="选择已入库评测回执"
                  required
                >
                  <option value="">选择外部评测回执 SHA-256…</option>
                  {vendorEvalReceipts.map((r) => (
                    <option key={`${r.receipt_sha256}:${r.candidate_id}`} value={r.receipt_sha256}>
                      {r.receipt_sha256.slice(0, 12)} · {r.candidate_id} ({r.verification_status})
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  value={bindReceiptSha}
                  onChange={(e) => setBindReceiptSha(e.target.value)}
                  aria-label="外部评测回执 SHA-256"
                  placeholder="64位回执 SHA-256"
                  required
                />
              )}
              <button className="admin-btn admin-btn--primary" type="submit" disabled={bindBusy}>
                {bindBusy ? '绑定中…' : '不可改绑绑定'}
              </button>
              <button className="admin-btn" type="button" onClick={() => setBindSubId('')}>
                取消
              </button>
              {bindErr && <div className="error-banner" style={{ width: '100%' }}>{bindErr}</div>}
            </form>
          )}

          {adjSubId && (
            <form onSubmit={onAdjudicate} style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', marginTop: '0.55rem', paddingTop: '0.5rem', borderTop: '1px dashed var(--line)' }}>
              <span className="muted" style={{ fontSize: '0.8rem' }}>裁决对象：<code>{adjSubId}</code></span>
              <select
                value={adjDecision}
                onChange={(e) => setAdjDecision(e.target.value as 'admitted' | 'conditional' | 'returned')}
                aria-label="供应商准入裁决结论"
              >
                <option value="admitted">绿灯准入 admitted</option>
                <option value="conditional">黄灯留观 conditional</option>
                <option value="returned">红灯退回 returned</option>
              </select>
              <input
                value={adjActor}
                onChange={(e) => setAdjActor(e.target.value)}
                aria-label="裁决人邮箱"
                placeholder="可选：裁决人邮箱（主令牌可用，命名操作员自动锁定）"
              />
              <input
                value={adjReviewer}
                onChange={(e) => setAdjReviewer(e.target.value)}
                aria-label="独立复核人邮箱"
                placeholder="独立复核人邮箱（admitted 必填）"
              />
              <input
                value={adjReason}
                onChange={(e) => setAdjReason(e.target.value)}
                aria-label="裁决依据"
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
