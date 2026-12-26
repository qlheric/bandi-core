import { useEffect, useId, useState } from 'react'
import type React from 'react'
import {
  createEngagement,
  getGovernanceTier,
  getSystemEdgeStatus,
  intakeDocument,
  setGovernanceTier,
} from '../api'
import { errorText } from './shared'
import { SlideOverSheet } from './SlideOverSheet'
import { CopyShaChip } from './TelemetryCharts'
import type {
  DataLevel,
  DocumentIntakeResponse,
  EdgeSystemStatus,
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
  const [step, setStep] = useState<1 | 2 | 3>(1)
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

  useEffect(() => {
    if (!open) return
    setStep1Err('')
    setDocErr('')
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
    if (!open || !targetId || createNewMode) return
    getGovernanceTier(targetId)
      .then((res) => {
        setTierView(res.governance_tier)
        setTierMode(res.governance_tier.mode)
      })
      .catch(() => {
        /* 无历史配置时保留向导默认选项 */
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
      busy={step1Busy || docBusy}
      width="lg"
      kicker="非开发 3 步开干向导 · v2.5.0"
      title="三步完成受控交付冷启动"
      subtitle="选规模模式 → 拖入文档或表格脱敏体检 → 直达客户签收与离线验真；四条安全铁箍全程锁死。"
      testId="quick-delivery-wizard-sheet"
      onClose={onClose}
    >
      <div className="wizard-steps" aria-label="向导进度">
        <ol className="admin-row__actions" style={{ listStyle: 'none', padding: 0, margin: '0 0 16px', gap: '8px' }}>
          {(
            [
              [1, '1. 选项目与治理档位'],
              [2, '2. 拖文档脱敏体检'],
              [3, '3. 进入签收与归档'],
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

          <div className="admin-row__actions">
            <button className="admin-btn" type="button" onClick={() => setStep(1)}>
              ← 上一步
            </button>
            <button className="admin-btn admin-btn--primary" type="button" onClick={() => setStep(3)} data-testid="wizard-step-2-next">
              进入第 3 步：签收与归档 →
            </button>
          </div>
        </div>
      )}

      {step === 3 && (
        <div className="admin-form" data-testid="wizard-step-3-pane">
          <div className="admin-table">
            <div className="admin-row">
              <div className="admin-row__main">
                <b>项目已就绪：{targetId}</b>
                <small>
                  治理档位：{tierView?.label ?? tierMode} · 四条铁箍全部生效
                  {docResult ? ` · 已完成 ${docResult.document.filename} 脱敏入账` : ''}
                </small>
              </div>
            </div>
          </div>

          <ol style={{ paddingLeft: '20px', lineHeight: 1.7 }}>
            {(tierView?.recommended_workflow_steps ?? [
              '1. 在总览页核对需求边界与只读工具回执',
              '2. 在「客户发布与门户」生成只读/签收链接发给客户审阅',
              '3. 交付收尾导出离线归档包，用 bandi-edge verify-bundle 独立验真',
            ]).map((line, idx) => (
              <li key={idx}>{line}</li>
            ))}
          </ol>

          <p className="note">
            离线独立验真命令：<code>bandi-edge verify-bundle bandi-handover-{targetId}.zip</code>（零 Python 依赖即可核对全包 SHA-256 与事件哈希链）。
          </p>

          <div className="admin-row__actions">
            <button className="admin-btn" type="button" onClick={() => setStep(2)}>
              ← 返回文档体检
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
