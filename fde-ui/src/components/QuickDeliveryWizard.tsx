import { useEffect, useId, useRef, useState } from 'react'
import type React from 'react'
import {
  createEngagement,
  getGovernanceTier,
  getSystemEdgeStatus,
  intakeDocument,
  listAllowedWorkspaces,
  runFieldDiscovery,
  setGovernanceTier,
} from '../api'
import { errorText } from './shared'
import { SlideOverSheet } from './SlideOverSheet'
import { CopyShaChip } from './TelemetryCharts'
import type {
  AllowedWorkspaceOption,
  DataLevel,
  DocumentIntakeResponse,
  EdgeSystemStatus,
  FieldDiscoveryReport,
  GovernanceTierMode,
  GovernanceTierView,
} from '../types'

export interface WizardEngagementOption {
  engagement_id: string
  customer: string
  title: string
  data_level: DataLevel
}

const MAX_BROWSER_DOC_BYTES = 8 * 1024 * 1024

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  const chunkSize = 0x8000
  let binary = ''
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, i + chunkSize)
    binary += String.fromCharCode(...slice)
  }
  return window.btoa(binary)
}

export function QuickDeliveryWizard({
  open,
  items,
  defaultEngagementId = '',
  onClose,
  onOpenEngagement,
  onChanged,
  onNotify,
}: {
  open: boolean
  items: WizardEngagementOption[]
  defaultEngagementId?: string
  onClose: () => void
  onOpenEngagement?: (id: string) => void
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const idPrefix = useId()
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1)
  const [targetId, setTargetId] = useState(defaultEngagementId)
  const [createNewMode, setCreateNewMode] = useState(false)
  const [newCustomer, setNewCustomer] = useState('')
  const [newTitle, setNewTitle] = useState('')
  const [newLevel, setNewLevel] = useState<DataLevel>('L2')
  const [tierMode, setTierMode] = useState<GovernanceTierMode>('solo_fast')
  const [tierView, setTierView] = useState<GovernanceTierView | null>(null)
  const [edgeStatus, setEdgeStatus] = useState<EdgeSystemStatus | null>(null)
  const [step1Busy, setStep1Busy] = useState(false)
  const [step1Err, setStep1Err] = useState('')

  const [applyToLedger, setApplyToLedger] = useState(true)
  const [docBusy, setDocBusy] = useState(false)
  const [docErr, setDocErr] = useState('')
  const [docResult, setDocResult] = useState<DocumentIntakeResponse | null>(null)
  const [dragActive, setDragActive] = useState(false)

  const [workspaces, setWorkspaces] = useState<AllowedWorkspaceOption[]>([])
  const [selectedWs, setSelectedWs] = useState('.')
  const [includeSqliteSchema, setIncludeSqliteSchema] = useState(true)
  const [discBusy, setDiscBusy] = useState(false)
  const [discErr, setDiscErr] = useState('')
  const [discResult, setDiscResult] = useState<FieldDiscoveryReport | null>(null)
  const wsReqRef = useRef(0)
  const discReqRef = useRef(0)

  useEffect(() => {
    if (!open) return
    setStep(1)
    setStep1Err('')
    setDocBusy(false)
    setDocErr('')
    setDocResult(null)
    setDiscErr('')
    setDiscResult(null)
    const chosen = defaultEngagementId || items[0]?.engagement_id || ''
    setTargetId(chosen)
    setCreateNewMode(!chosen)
    getSystemEdgeStatus()
      .then((res) => setEdgeStatus(res))
      .catch(() => {
        /* 边缘状态仅为辅助徽章展示，不影响主向导流 */
      })
  }, [open, defaultEngagementId, items])

  useEffect(() => {
    if (!open) return
    // 切换项目或新建项目时立即清空上个项目的文档入账、摸底与白名单状态，防止跨项目串台
    discReqRef.current += 1
    setDocBusy(false)
    setDocErr('')
    setDocResult(null)
    setDiscBusy(false)
    setDiscErr('')
    setDiscResult(null)
    setWorkspaces([])
    setSelectedWs('.')
    if (!targetId || createNewMode) return
    const reqId = ++wsReqRef.current
    getGovernanceTier(targetId)
      .then((res) => {
        if (wsReqRef.current !== reqId) return
        setTierView(res.governance_tier)
        setTierMode(res.governance_tier.mode)
      })
      .catch(() => {
        /* 无历史配置时保留向导默认选项 */
      })
    listAllowedWorkspaces(targetId)
      .then((res) => {
        if (wsReqRef.current !== reqId) return
        const list = res.workspaces ?? []
        setWorkspaces(list)
        setSelectedWs(list.length > 0 ? list[0].workspace_id : '.')
      })
      .catch(() => {
        if (wsReqRef.current !== reqId) return
        /* 白名单工作区拉取失败时显式重置为当前项目受管目录（.） */
        setWorkspaces([])
        setSelectedWs('.')
      })
  }, [open, targetId, createNewMode])

  const onConfirmStep1 = async (event: React.FormEvent) => {
    event.preventDefault()
    if (step1Busy) return
    setStep1Busy(true)
    setStep1Err('')
    try {
      let activeId = targetId.trim()
      if (createNewMode) {
        const suffix = Date.now().toString(36).slice(-4)
        const generatedId = `eng-${new Date().getFullYear()}-${suffix}`
        const created = await createEngagement({
          tenant_id: 'default',
          engagement_id: generatedId,
          customer: newCustomer.trim(),
          title: newTitle.trim(),
          data_level: newLevel,
        })
        activeId = created.engagement.engagement_id
        setTargetId(activeId)
        setCreateNewMode(false)
        onChanged?.()
      }
      if (!activeId) {
        setStep1Err('请先选择一个现有项目，或填写新项目名称。')
        setStep1Busy(false)
        return
      }
      const saved = await setGovernanceTier(activeId, {
        mode: tierMode,
        note: tierMode === 'solo_fast' ? '3 步开干向导启用极速档位' : '3 步开干向导启用企业严控档位',
      })
      setTierView(saved.governance_tier)
      onNotify?.('ok', `项目 ${activeId} 已配置为 ${saved.governance_tier.label}`)
      setStep(2)
    } catch (cause: unknown) {
      setStep1Err(errorText(cause))
    } finally {
      setStep1Busy(false)
    }
  }

  const processSelectedFile = async (file: File) => {
    if (!targetId) {
      setDocErr('请先在第 1 步确定目标项目。')
      return
    }
    if (file.size > MAX_BROWSER_DOC_BYTES) {
      setDocErr('浏览器直传单文件上限 8 MiB；更大文件请使用 CLI 或白名单工作区路径。')
      return
    }
    setDocBusy(true)
    setDocErr('')
    setDocResult(null)
    try {
      const buf = await file.arrayBuffer()
      const b64 = arrayBufferToBase64(buf)
      const res = await intakeDocument(targetId, {
        filename: file.name,
        content_base64: b64,
        apply_to_ledger: applyToLedger,
        title: `向导摄取：${file.name}`,
      })
      setDocResult(res)
      onNotify?.(
        'ok',
        `已完成脱敏解析（${res.document.parser_backend} · ${res.document.chunks_count} 个证据分块）`,
      )
      onChanged?.()
    } catch (cause: unknown) {
      setDocErr(errorText(cause))
    } finally {
      setDocBusy(false)
    }
  }

  const onFileInputChange = (ev: React.ChangeEvent<HTMLInputElement>) => {
    const file = ev.target.files?.[0]
    if (file) {
      void processSelectedFile(file)
    }
  }

  const onDropFile = (ev: React.DragEvent<HTMLDivElement>) => {
    ev.preventDefault()
    setDragActive(false)
    const file = ev.dataTransfer.files?.[0]
    if (file) {
      void processSelectedFile(file)
    }
  }

  const onRunFieldDiscovery = async () => {
    if (!targetId || discBusy) return
    const reqId = ++discReqRef.current
    const activeTarget = targetId
    setDiscBusy(true)
    setDiscErr('')
    try {
      const res = await runFieldDiscovery(activeTarget, {
        workspace: selectedWs || '.',
        apply: applyToLedger,
        include_sqlite_schema: includeSqliteSchema,
      })
      if (discReqRef.current !== reqId) return
      setDiscResult(res.discovery)
      const cats = res.discovery.risk_heatmap.categories
      onNotify?.(
        'ok',
        `Day-1 混合源现场摸底完成（扫描 ${res.discovery.scanned_files_count} 文件 · SOP冲突 ${cats.sop_conflicts} · PII源 ${cats.pii_exposures} · 注入预警 ${cats.injection_alerts}）`,
      )
      if (applyToLedger) onChanged?.()
    } catch (cause: unknown) {
      if (discReqRef.current !== reqId) return
      setDiscErr(errorText(cause))
    } finally {
      if (discReqRef.current === reqId) setDiscBusy(false)
    }
  }

  const finishWizard = () => {
    const chosen = targetId.trim()
    onClose()
    if (chosen) {
      onOpenEngagement?.(chosen)
    }
  }

  return (
    <SlideOverSheet
      open={open}
      busy={step1Busy || docBusy || discBusy}
      width="lg"
      kicker="非开发 4 步开干向导 · v4.2.0"
      title="四步贯通受控交付全闭环"
      subtitle="选档摸底 → 锁 ARD 边界 → 沙箱自修与四眼验真 → 黄金回归与离线可回滚交付包。"
      testId="quick-delivery-wizard-sheet"
      onClose={onClose}
    >
      <div className="wizard-steps" aria-label="向导进度">
        <ol className="admin-row__actions" style={{ listStyle: 'none', padding: 0, margin: '0 0 16px', gap: '8px', flexWrap: 'wrap' }}>
          {(
            [
              [1, '1. 选档与摸底准备'],
              [2, '2. 混合源摸底与锁 ARD'],
              [3, '3. 沙箱自修与四眼验真'],
              [4, '4. 黄金回归与导出交付包'],
            ] as const
          ).map(([num, label]) => (
            <li key={num}>
              <button
                type="button"
                className={step === num ? 'admin-btn admin-btn--primary' : 'admin-btn'}
                aria-current={step === num ? 'step' : undefined}
                onClick={() => {
                  if (num === 1 || targetId) setStep(num)
                }}
                data-testid={`wizard-step-tab-${num}`}
              >
                {label}
              </button>
            </li>
          ))}
        </ol>
      </div>

      {edgeStatus && (
        <div className="pill" style={{ marginBottom: '12px' }} aria-live="polite">
          边缘引擎：<b>{edgeStatus.edge.engine === 'rust_bandi_edge' ? `Rust bandi-edge v${edgeStatus.edge.version}` : 'Python 标准库回退'}</b>
          {' · '}
          文档解析：<b>{edgeStatus.docling.sidecar_configured ? 'Docling MIT Sidecar' : '离线标准库回退'}</b>
        </div>
      )}

      {step === 1 && (
        <form className="admin-form" onSubmit={onConfirmStep1} data-testid="wizard-step-1-form">
          <div className="admin-row__actions">
            <button
              type="button"
              className={!createNewMode ? 'admin-btn admin-btn--primary' : 'admin-btn'}
              onClick={() => setCreateNewMode(false)}
              disabled={items.length === 0}
            >
              选用现有项目（{items.length}）
            </button>
            <button
              type="button"
              className={createNewMode ? 'admin-btn admin-btn--primary' : 'admin-btn'}
              onClick={() => setCreateNewMode(true)}
            >
              + 一步新建项目
            </button>
          </div>

          {!createNewMode ? (
            <label htmlFor={`${idPrefix}-select-eng`}>
              目标交付项目
              <select
                id={`${idPrefix}-select-eng`}
                value={targetId}
                onChange={(e) => setTargetId(e.target.value)}
                required
                data-testid="wizard-select-engagement"
              >
                {items.map((it) => (
                  <option key={it.engagement_id} value={it.engagement_id}>
                    {it.customer} · {it.title} ({it.engagement_id} / {it.data_level})
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <div className="admin-grid">
              <label htmlFor={`${idPrefix}-cust`}>
                客户名称
                <input
                  id={`${idPrefix}-cust`}
                  value={newCustomer}
                  onChange={(e) => setNewCustomer(e.target.value)}
                  placeholder="例如：华东某制造客户"
                  required
                />
              </label>
              <label htmlFor={`${idPrefix}-title`}>
                交付标题
                <input
                  id={`${idPrefix}-title`}
                  value={newTitle}
                  onChange={(e) => setNewTitle(e.target.value)}
                  placeholder="例如：质检文档脱敏与知识库交付"
                  required
                />
              </label>
              <label htmlFor={`${idPrefix}-level`}>
                数据密级
                <select
                  id={`${idPrefix}-level`}
                  value={newLevel}
                  onChange={(e) => setNewLevel(e.target.value as DataLevel)}
                >
                  <option value="L3">L3 · 强监管/私有化本地隔离</option>
                  <option value="L2">L2 · 客户内部敏感（禁止明文出公网）</option>
                  <option value="L1">L1 · 公开或合成演示数据</option>
                </select>
              </label>
            </div>
          )}

          <fieldset style={{ border: '1px solid var(--border)', borderRadius: '8px', padding: '12px' }}>
            <legend>选择团队规模与治理档位（可随时切换）</legend>
            <div className="admin-grid">
              <label htmlFor={`${idPrefix}-tier-solo`} style={{ cursor: 'pointer' }}>
                <input
                  id={`${idPrefix}-tier-solo`}
                  type="radio"
                  name="wizard-tier"
                  checked={tierMode === 'solo_fast'}
                  onChange={() => setTierMode('solo_fast')}
                  data-testid="wizard-tier-solo"
                />{' '}
                <b>小团队极速版（solo_fast）</b>
                <small style={{ display: 'block', opacity: 0.8 }}>
                  隐藏繁琐审批面板，3 步完成文档入账、脱敏证据与客户签收。
                </small>
              </label>
              <label htmlFor={`${idPrefix}-tier-ent`} style={{ cursor: 'pointer' }}>
                <input
                  id={`${idPrefix}-tier-ent`}
                  type="radio"
                  name="wizard-tier"
                  checked={tierMode === 'enterprise_strict'}
                  onChange={() => setTierMode('enterprise_strict')}
                  data-testid="wizard-tier-enterprise"
                />{' '}
                <b>企业严控版（enterprise_strict）</b>
                <small style={{ display: 'block', opacity: 0.8 }}>
                  全量门禁、双人四眼复核、供应商门禁与 ALCOA+ 离线合规包。
                </small>
              </label>
            </div>
          </fieldset>

          <div className="note" style={{ marginTop: '8px' }}>
            <b>四条不可豁免铁箍（两档均强制锁定）：</b>
            L2/L3 密级断路 · 只读工具沙箱禁写生产库 · SHA-256 不可变证据链 · 落盘前自动脱敏 PII/密钥。
          </div>

          {step1Err && (
            <p className="admin-error" role="alert">
              {step1Err}
            </p>
          )}

          <div className="admin-row__actions">
            <button className="admin-btn admin-btn--primary" type="submit" disabled={step1Busy} data-testid="wizard-step-1-next">
              {step1Busy ? '保存中…' : '保存档位并进入第 2 步 →'}
            </button>
            <button className="admin-btn" type="button" onClick={onClose}>
              稍后再说
            </button>
          </div>
        </form>
      )}

      {step === 2 && (
        <div className="admin-form" data-testid="wizard-step-2-pane">
          <p className="note">
            当前项目：<b>{targetId}</b> · 档位：<b>{tierView?.label ?? tierMode}</b>
          </p>
          <div
            onDragOver={(e) => {
              e.preventDefault()
              setDragActive(true)
            }}
            onDragLeave={() => setDragActive(false)}
            onDrop={onDropFile}
            style={{
              border: `2px dashed ${dragActive ? 'var(--accent, #2563eb)' : 'var(--border)'}`,
              borderRadius: '10px',
              padding: '20px',
              textAlign: 'center',
            }}
          >
            <p style={{ margin: '0 0 8px' }}>
              拖入客户需求文档或数据表（支持 <code>.docx / .xlsx / .pptx / .pdf / .md / .csv / .txt</code>）
            </p>
            <label htmlFor={`${idPrefix}-doc-file`} className="admin-btn admin-btn--primary" style={{ display: 'inline-block', cursor: 'pointer' }}>
              {docBusy ? '脱敏解析中…' : '选择本地文档立即体检'}
            </label>
            <input
              id={`${idPrefix}-doc-file`}
              type="file"
              accept=".md,.txt,.csv,.json,.docx,.xlsx,.pptx,.pdf"
              onChange={onFileInputChange}
              style={{ display: 'none' }}
              data-testid="wizard-doc-file-input"
            />
            <p id={`${idPrefix}-doc-hint`} className="note" style={{ marginTop: '8px' }}>
              解析全程不发公网；落盘前自动擦除手机号、身份证、邮箱、密钥与宿主机路径。
            </p>
          </div>

          <label htmlFor={`${idPrefix}-apply-ledger`} style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <input
              id={`${idPrefix}-apply-ledger`}
              type="checkbox"
              checked={applyToLedger}
              onChange={(e) => setApplyToLedger(e.target.checked)}
              aria-describedby={`${idPrefix}-doc-hint`}
            />
            解析后自动登记为项目「原始资料」并写入 SHA-256 指纹
          </label>

          {docErr && (
            <p className="admin-error" role="alert">
              解析失败：{docErr}
            </p>
          )}

          {docResult && (
            <div className="admin-table" aria-live="polite" data-testid="wizard-doc-result">
              <div className="admin-row">
                <div className="admin-row__main">
                  <b>{docResult.document.filename}</b>
                  <small>
                    引擎：{docResult.document.parser_backend} · 分块：{docResult.document.chunks_count} · 已脱敏：{docResult.document.pii_scrubbed ? '是' : '否'}
                    {docResult.document.pii_detected_kinds.length > 0
                      ? `（已擦除：${docResult.document.pii_detected_kinds.join(', ')}）`
                      : ''}
                  </small>
                </div>
                <CopyShaChip sha={docResult.document.source_sha256} label="源文件 SHA" />
              </div>
              <pre
                style={{
                  maxHeight: '180px',
                  overflow: 'auto',
                  padding: '10px',
                  margin: '8px 0 0',
                  borderRadius: '6px',
                  background: 'var(--bg-subtle, rgba(128,128,128,0.08))',
                  whiteSpace: 'pre-wrap',
                  fontSize: '12px',
                }}
              >
                {docResult.document.markdown_preview.slice(0, 1200)}
              </pre>
            </div>
          )}

          <fieldset
            style={{ border: '1px solid var(--border)', borderRadius: '8px', padding: '12px', marginTop: '12px' }}
            data-testid="wizard-field-discovery-box"
          >
            <legend>Day-1 一键混合源现场摸底（代码 + SOP 冲突 + 脏数据 + 注入预警）</legend>
            <p className="note" style={{ marginTop: 0 }}>
              单次只读扫描白名单工作区（最高 5,000 文件 Rust 符号提取），自动识别跨 SOP 数值冲突、CSV/JSONL 脏表与 PII、只读 SQLite 表结构（零明细读取）与提示注入陷阱；<strong>绝不自动锁定 ARD</strong>。
            </p>
            <div className="admin-grid">
              <label htmlFor={`${idPrefix}-disc-ws`}>
                受控只读白名单工作区
                <select
                  id={`${idPrefix}-disc-ws`}
                  value={selectedWs}
                  onChange={(e) => setSelectedWs(e.target.value)}
                  data-testid="wizard-discovery-workspace"
                >
                  {(workspaces.length > 0
                    ? workspaces
                    : [{ workspace_id: '.', name: 'engagement-root', label: '当前项目受管目录（.）', scope: 'engagement_relative', readonly: true }]
                  ).map((w) => (
                    <option key={w.workspace_id} value={w.workspace_id}>
                      {w.label}
                    </option>
                  ))}
                </select>
              </label>
              <label htmlFor={`${idPrefix}-disc-sqlite`} style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <input
                  id={`${idPrefix}-disc-sqlite`}
                  type="checkbox"
                  checked={includeSqliteSchema}
                  onChange={(e) => setIncludeSqliteSchema(e.target.checked)}
                />
                只读提取 SQLite 表结构与行数（零明细行读取）
              </label>
            </div>
            <div className="admin-row__actions" style={{ marginTop: '8px' }}>
              <button
                type="button"
                className="admin-btn admin-btn--primary"
                disabled={discBusy}
                onClick={() => void onRunFieldDiscovery()}
                data-testid="wizard-run-field-discovery-btn"
              >
                {discBusy ? '混合源摸底扫描中…' : '一键混合源现场摸底'}
              </button>
            </div>
            {discErr && (
              <p className="admin-error" role="alert">
                现场摸底失败：{discErr}
              </p>
            )}
            {discResult && (
              <div className="admin-table" style={{ marginTop: '10px' }} aria-live="polite" data-testid="wizard-discovery-result">
                <div className="admin-row">
                  <div className="admin-row__main">
                    <b>
                      {discResult.repo_name} · 风险等级：{discResult.risk_heatmap.overall_level.toUpperCase()}
                    </b>
                    <small>
                      扫描 {discResult.scanned_files_count} 文件 · 符号 {discResult.code_symbols_summary.symbol_count ?? 0}（{discResult.code_symbols_summary.engine || 'fallback'}） · 候选 AC {discResult.ard_draft_candidates.length} 条
                    </small>
                  </div>
                  <CopyShaChip sha={discResult.discovery_sha256} label="摸底报告 SHA" />
                </div>
                <div className="admin-row__actions" style={{ flexWrap: 'wrap', gap: '6px', marginTop: '6px' }}>
                  <span className="pill">SOP 冲突：{discResult.risk_heatmap.categories.sop_conflicts}</span>
                  <span className="pill">含 PII 数据源：{discResult.risk_heatmap.categories.pii_exposures}</span>
                  <span className="pill">提示注入预警：{discResult.risk_heatmap.categories.injection_alerts}</span>
                  <span className="pill">已跳过敏感文件：{discResult.risk_heatmap.categories.sensitive_files_skipped}</span>
                </div>
                {discResult.sop_conflicts.length > 0 && (
                  <ul className="admin-blockers" style={{ marginTop: '6px' }}>
                    {discResult.sop_conflicts.slice(0, 4).map((c, idx) => (
                      <li key={idx}>
                        <b>[SOP 冲突]</b> {c.summary}
                      </li>
                    ))}
                  </ul>
                )}
                {discResult.injection_alerts.length > 0 && (
                  <ul className="admin-blockers" style={{ marginTop: '6px' }}>
                    {discResult.injection_alerts.slice(0, 4).map((a, idx) => (
                      <li key={idx}>
                        <b>[注入预警 · {a.verdict}]</b> {a.ref} — {a.action}
                      </li>
                    ))}
                  </ul>
                )}
                {discResult.data_quality_findings.length > 0 && (
                  <div className="note" style={{ marginTop: '6px' }}>
                    数据表体检（{discResult.data_quality_findings.length} 份，零明文外泄）：
                    {discResult.data_quality_findings
                      .slice(0, 4)
                      .map((d) => `${d.rel_path}(评分 ${d.quality_score}/5${d.has_pii ? ',含PII' : ''})`)
                      .join(' · ')}
                  </div>
                )}
              </div>
            )}
          </fieldset>

          <div className="admin-row__actions">
            <button className="admin-btn" type="button" onClick={() => setStep(1)}>
              ← 上一步
            </button>
            <button className="admin-btn admin-btn--primary" type="button" onClick={() => setStep(3)} data-testid="wizard-step-2-next">
              进入第 3 步：锁 ARD 与沙箱自修 →
            </button>
          </div>
        </div>
      )}

      {step === 3 && (
        <div className="admin-form" data-testid="wizard-step-3-pane">
          <div className="admin-table">
            <div className="admin-row">
              <div className="admin-row__main">
                <b>Step 3 · 锁 ARD 边界与沙箱自修验真（{targetId}）</b>
                <small>
                  治理档位：{tierView?.label ?? tierMode} · Rust Repo-Map 稳定前缀 + 多语言离线 Docker TDRL 自修 + 反作弊禁改测试锁
                </small>
              </div>
            </div>
          </div>

          <ol style={{ paddingLeft: '20px', lineHeight: 1.7 }}>
            <li>在「02 资料与需求」复核摸底候选 AC 并人工锁定 ARD 版本（系统绝不自动锁 ARD）。</li>
            <li>在「04 证据与 AI 员工」按 AC 派发「沙箱化可验证代码补丁提案」，可选 6 种离线 Docker 运行器与 0–2 轮 TDRL 自修；原仓 0 字节写入、测试文件物理禁改。</li>
            <li>由与派单人不同的独立复核账号完成跨家族四眼签认后，即可在补丁 Diff 审阅器一键导出离线可回滚交接包 ZIP。</li>
          </ol>

          <div className="admin-row__actions">
            <button className="admin-btn" type="button" onClick={() => setStep(2)}>
              ← 返回文档与摸底
            </button>
            <button className="admin-btn admin-btn--primary" type="button" onClick={() => setStep(4)} data-testid="wizard-step-3-next">
              进入第 4 步：黄金回归与导出交付包 →
            </button>
          </div>
        </div>
      )}

      {step === 4 && (
        <div className="admin-form" data-testid="wizard-step-4-pane">
          <div className="admin-table">
            <div className="admin-row">
              <div className="admin-row__main">
                <b>Step 4 · 黄金回归防退化与离线交付闭环（{targetId}）</b>
                <small>
                  治理档位：{tierView?.label ?? tierMode} · 四条铁箍全部生效
                  {docResult ? ` · 已完成 ${docResult.document.filename} 脱敏入账` : ''}
                  {discResult ? ` · 已完成 ${discResult.scanned_files_count} 文件混合源摸底` : ''}
                </small>
              </div>
            </div>
          </div>

          <ol style={{ paddingLeft: '20px', lineHeight: 1.7 }}>
            {(tierView?.recommended_workflow_steps ?? [
              '1. 将所有失败运行 / 驳回 CR / 摸底冲突一键沉淀为脱敏黄金回归用例',
              '2. 运行 5 维盲态 Shadow-Diff，确认 0 新增失败且客户端 /attestation 铁证就绪',
              '3. 在「客户发布与门户」发给甲方审阅签收，并导出离线归档包与补丁交接包',
            ]).map((line, idx) => (
              <li key={idx}>{line}</li>
            ))}
          </ol>

          <p className="note">
            离线独立验真命令：<code>bandi-edge verify-bundle bandi-handover-{targetId}.zip</code> · 补丁包验真：
            <code>bandi-edge verify-patch-pack bandi-patch-handoff-&lt;run_id&gt;.zip</code>
          </p>

          <div className="admin-row__actions">
            <button className="admin-btn" type="button" onClick={() => setStep(3)}>
              ← 返回沙箱自修指引
            </button>
            <button className="admin-btn admin-btn--primary" type="button" onClick={finishWizard} data-testid="wizard-finish-btn">
              打开项目工作区 →
            </button>
          </div>
        </div>
      )}
    </SlideOverSheet>
  )
}
