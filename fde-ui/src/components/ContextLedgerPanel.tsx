import { useEffect, useState } from 'react'
import {
  addContextAssumption,
  addContextConfirmed,
  addContextFact,
  addContextInterface,
  addContextPrototype,
  addContextPrototypeFeedback,
  addContextQuestion,
  clearContextImpactAlert,
  getPrototypeSafePreview,
  intakeRepo,
  listAllowedWorkspaces,
  resolveContextAssumption,
  resolveContextQuestion,
  reviseContextFact,
  runRepoArchaeology,
} from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { errorText, Panel } from './shared'
import type {
  AllowedWorkspaceOption,
  ArchaeologyResult,
  DataLevel,
  EngagementDetail,
  PrototypeSafePreview,
  RepoIntakeResult,
} from '../types'

export type ContextSubTab = 'facts' | 'sources' | 'triage' | 'interfaces' | 'prototypes'

export function ContextLedgerPanel({
  detail,
  initialTab = 'facts',
  defaultShowIntake = false,
  onChanged,
  onApplyAcDrafts,
}: {
  detail: EngagementDetail
  initialTab?: ContextSubTab
  defaultShowIntake?: boolean
  onChanged?: () => void
  onApplyAcDrafts?: (drafts: Array<{ ac_id: string; statement: string; verification: string }>) => void
}) {
  const eid = detail.engagement.engagement_id
  const ctx = detail.context_ledger
  const [tab, setTab] = useState<ContextSubTab>(initialTab)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const { promptAction, modalProps } = useConfirmDialog()

  // Repo Intake（白名单只读工作区下拉，零宿主机硬编码路径）
  const [showIntake, setShowIntake] = useState(defaultShowIntake)

  useEffect(() => {
    setTab(initialTab)
  }, [initialTab])

  useEffect(() => {
    setShowIntake(defaultShowIntake)
  }, [defaultShowIntake])
  const [allowedWorkspaces, setAllowedWorkspaces] = useState<AllowedWorkspaceOption[]>([])
  const [wsConfigured, setWsConfigured] = useState(false)
  const [selectedWs, setSelectedWs] = useState('.')
  const [customSubdir, setCustomSubdir] = useState('')
  const [intakeRes, setIntakeRes] = useState<RepoIntakeResult | null>(null)

  useEffect(() => {
    let alive = true
    setProtoPreview(null)
    setQuickFeedback('')
    setArchaeologyRes(null)
    setIntakeRes(null)
    setErr('')
    setMsg('')
    listAllowedWorkspaces(eid)
      .then((res) => {
        if (!alive) return
        const rows = res.workspaces ?? []
        setAllowedWorkspaces(rows)
        setWsConfigured(Boolean(res.configured))
        const preferred =
          rows.find((w) => w.scope === 'allowed_root') ??
          rows.find((w) => w.workspace_id !== '.') ??
          rows[0]
        if (preferred) setSelectedWs(preferred.workspace_id)
      })
      .catch(() => {
        if (!alive) return
        setAllowedWorkspaces([
          {
            workspace_id: '.',
            name: 'engagement-root',
            label: '当前项目受管目录（.）',
            scope: 'engagement_relative',
            readonly: true,
          },
        ])
        setWsConfigured(false)
      })
    return () => {
      alive = false
    }
  }, [eid])

  // Add Fact
  const [factCat, setFactCat] = useState('business_rule')
  const [factStmt, setFactStmt] = useState('')
  const [factSrc, setFactSrc] = useState('')
  const [factAcs, setFactAcs] = useState('')

  // Add Assumption / Question
  const [asmStmt, setAsmStmt] = useState('')
  const [asmPlan, setAsmPlan] = useState('')
  const [qText, setQText] = useState('')
  const [qOwner, setQOwner] = useState('client_dri')
  const [qSev, setQSev] = useState<'normal' | 'high'>('normal')
  const [qAcs, setQAcs] = useState('')

  // Confirmed / Interface
  const [cnfTitle, setCnfTitle] = useState('')
  const [cnfDecision, setCnfDecision] = useState('')
  const [ifcSys, setIfcSys] = useState('')
  const [ifcRef, setIfcRef] = useState('')
  const [ifcProto, setIfcProto] = useState('rest')
  const [ifcMode, setIfcMode] = useState<'read_only' | 'write_action'>('read_only')
  const [ifcLevel, setIfcLevel] = useState<DataLevel>(detail.engagement.data_level)
  const [ifcPolicy, setIfcPolicy] = useState('')

  // Prototype + Phase 3 离线安全原型试看 & 快速反馈条
  const [protoTitle, setProtoTitle] = useState('')
  const [protoRef, setProtoRef] = useState('')
  const [protoSha, setProtoSha] = useState('')
  const [protoPreview, setProtoPreview] = useState<PrototypeSafePreview | null>(null)
  const [quickFeedback, setQuickFeedback] = useState('')
  const [archaeologyRes, setArchaeologyRes] = useState<ArchaeologyResult | null>(null)
  const [expandedSourceId, setExpandedSourceId] = useState('')

  const splitIds = (raw: string) =>
    raw
      .split(/[,\s]+/)
      .map((x) => x.trim())
      .filter(Boolean)

  const runAction = async (fn: () => Promise<void>) => {
    if (busy) return
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      await fn()
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const resolvedRepoPath = selectedWs === '__custom_relative__' ? customSubdir.trim() : selectedWs

  const onRunIntake = (apply: boolean) => {
    if (!resolvedRepoPath) {
      setErr('请先选择一个白名单只读工作区或填写项目内相对子目录')
      return
    }
    void runAction(async () => {
      const res = await intakeRepo(eid, { repo_path: resolvedRepoPath, apply })
      setIntakeRes(res.intake_result)
      setMsg(
        apply
          ? `只读摄取已落盘至上下文台账：新增资料 ${res.intake_result.applied_summary.raw_sources_added}、推测 ${res.intake_result.applied_summary.assumptions_added}、待确认问题 ${res.intake_result.applied_summary.open_questions_added}、接口 ${res.intake_result.applied_summary.system_interfaces_added}`
          : `只读预览完成（扫描 ${res.intake_result.scanned_files_count} 文件，自动屏蔽敏感文件/目录 ${res.intake_result.skipped_sensitive_count} 项，零落盘）`,
      )
      if (apply) onChanged?.()
    })
  }

  const onRunArchaeology = (generateArdDraft: boolean) => {
    if (!resolvedRepoPath) {
      setErr('请先选择一个白名单只读工作区或填写项目内相对子目录')
      return
    }
    void runAction(async () => {
      const res = await runRepoArchaeology(eid, {
        repo_path: resolvedRepoPath,
        apply: true,
        generate_ard_draft: generateArdDraft,
      })
      const arch = res.archaeology
      setArchaeologyRes(arch)
      setIntakeRes(arch.intake_result)
      setMsg(
        arch.created_ard
          ? `自动考古完成（结构态=${arch.structure_state} · 证据态=${arch.evidence_state}），已写入三态台账并生成 ARD 草稿（须人工核对后锁版）`
          : `自动考古完成（结构态=${arch.structure_state} · 证据态=${arch.evidence_state}，核实事实 +${arch.confirmed_facts_added}）`,
      )
      if (!arch.created_ard && arch.ard_draft.acceptance.length > 0 && onApplyAcDrafts) {
        onApplyAcDrafts(arch.ard_draft.acceptance)
      }
      onChanged?.()
    })
  }

  const onOpenProtoPreview = (protoId: string) => {
    void runAction(async () => {
      const res = await getPrototypeSafePreview(eid, protoId)
      setProtoPreview(res.preview)
      setQuickFeedback('')
      setMsg(`已加载离线安全原型「${res.preview.title}」（强沙箱 allow-scripts · 零外链 · 零同源）`)
    })
  }

  const onSubmitQuickProtoFeedback = (ev: React.FormEvent) => {
    ev.preventDefault()
    if (!protoPreview || !quickFeedback.trim()) return
    const targetPid = protoPreview.prototype_id
    const targetTitle = protoPreview.title
    const text = quickFeedback.trim()
    void runAction(async () => {
      await addContextPrototypeFeedback(eid, targetPid, {
        reviewer: detail.intake?.client_dri || 'client_dri',
        summary: text,
        decision_impact: '离线原型试看快速反馈反哺 ARD',
        promote_to_confirmed: true,
      })
      setQuickFeedback('')
      setMsg(`原型「${targetTitle}」试用反馈已沉淀为确认记录，可直接用于修订 ARD`)
      onChanged?.()
    })
  }

  const onReviseFact = async (factId: string, currentStmt: string) => {
    const newStmt = await promptAction({
      kicker: 'FACT REVISION & AC IMPACT BACK-CHECK',
      title: `订正业务事实 ${factId}`,
      description: `当前内容：${currentStmt}\n输入订正后的新业务事实，系统将保留旧版并自动触发关联 AC 回查提醒。`,
      inputPlaceholder: '输入订正后的事实描述…',
      confirmLabel: '保存订正并回查 AC',
    })
    if (!newStmt) return
    await runAction(async () => {
      const res = await reviseContextFact(eid, factId, {
        new_statement: newStmt,
        reason: '客户口径订正',
      })
      const alert = res.impact_alert as { impacted_ac_ids?: string[] } | null
      setMsg(
        alert?.impacted_ac_ids?.length
          ? `事实已订正，已自动触发 AC 影响回查提醒：${alert.impacted_ac_ids.join(', ')}`
          : '事实已订正（旧版本已标记 superseded）',
      )
      onChanged?.()
    })
  }

  const onResolveQuestion = async (questionId: string, qTitle: string) => {
    const resolution = await promptAction({
      kicker: 'RESOLVE OPEN QUESTION',
      title: `确认关闭问题 ${questionId}`,
      description: `${qTitle}\n输入客户确认结论，将自动转正为有效业务事实并记录确认结论。`,
      inputPlaceholder: '例如：该字段指业务发生时点快照，非实时状态',
      confirmLabel: '确认并转正为业务事实',
    })
    if (!resolution) return
    await runAction(async () => {
      await resolveContextQuestion(eid, questionId, {
        resolution,
        promote_to_fact: true,
        record_confirmed: true,
      })
      setMsg(`问题 ${questionId} 已确认闭环并转正为业务事实`)
      onChanged?.()
    })
  }

  const onAddProtoFeedback = async (protoId: string, title: string) => {
    const summary = await promptAction({
      kicker: 'PROTOTYPE CLIENT FEEDBACK',
      title: `登记原型试用反馈 · ${title}`,
      description: '输入客户真实操作交互原型后的反馈，将同步沉淀为“确认记录”供修订 ARD。',
      inputPlaceholder: '例如：审批流需先走风控复核再入账',
      confirmLabel: '记录反馈并转确认记录',
    })
    if (!summary) return
    await runAction(async () => {
      await addContextPrototypeFeedback(eid, protoId, {
        reviewer: detail.intake?.client_dri || 'client_dri',
        summary,
        decision_impact: '原型实测反推 ARD 修订',
        promote_to_confirmed: true,
      })
      setMsg(`原型 ${protoId} 试用反馈已记入并沉淀为确认记录`)
      onChanged?.()
    })
  }

  const openAlerts = (ctx?.impact_alerts ?? []).filter((a) => a.status === 'open')
  const activeFacts = (ctx?.business_facts ?? []).filter((f) => f.status === 'active')
  const openAssumptions = (ctx?.assumptions ?? []).filter((a) => a.status === 'open')
  const openQuestions = (ctx?.open_questions ?? []).filter((q) => q.status === 'open')

  // 双态证据指示（借鉴 FF-FDE-Delivery-Workbench：structureState 结构完整度 vs evidenceState 证据确定态）
  const structureReady =
    (ctx?.raw_sources_count ?? 0) > 0 &&
    activeFacts.length > 0 &&
    Boolean(detail.ard)
  const structureStateLabel = structureReady
    ? '结构齐备（资料 + 事实 + ARD 已贯通）'
    : (ctx?.raw_sources_count ?? 0) > 0 || activeFacts.length > 0
      ? '结构建设中（待补齐资料/事实或 ARD）'
      : '尚未摄取资料与上下文'
  const evidenceStateLabel =
    openQuestions.length === 0 && openAssumptions.length === 0 && activeFacts.length > 0
      ? '事实已核实（无未决推测与疑问）'
      : `已核实 ${activeFacts.length} · 暂时推测 ${openAssumptions.length} · 待确认 ${openQuestions.length}`

  return (
    <Panel
      testId="panel-context-ledger"
      title="业务上下文台账与仓库只读摄取"
      kicker="四层上下文 · 三态事实 · 双态完备度指示"
      action={
        <button className="admin-btn admin-btn--primary" type="button" onClick={() => setShowIntake((v) => !v)}>
          {showIntake ? '收起仓库摄取' : '只读摄取仓库'}
        </button>
      }
    >
      <ActionConfirmModal {...modalProps} />
      {err && <p className="admin-error">{err}</p>}
      {msg && <p className="admin-ok">{msg}</p>}
      {ctx?.status === 'corrupt' && (
        <p className="admin-error">context-ledger.json 损坏（已阻断）：{ctx.error}</p>
      )}

      <div className="dual-state-bar mb-sm" data-testid="context-dual-state">
        <div className="dual-state-item">
          <span>结构完整态</span>
          <b className={structureReady ? 'text-ok' : ''}>{structureStateLabel}</b>
        </div>
        <div className="dual-state-item">
          <span>证据确定态</span>
          <b>{evidenceStateLabel}</b>
        </div>
      </div>

      <div className="gate-strip mb-sm">
        <div><span>原始资料</span><b>{ctx?.raw_sources_count ?? 0}</b></div>
        <div><span>现有事实</span><b>{ctx?.active_facts_count ?? 0}</b></div>
        <div><span>暂时推测</span><b>{ctx?.open_assumptions_count ?? 0}</b></div>
        <div><span>待确认问题</span><b>{ctx?.open_questions_count ?? 0}</b></div>
        <div><span>系统接口</span><b>{ctx?.system_interfaces_count ?? 0}</b></div>
        <div><span>交互原型</span><b>{ctx?.prototypes_count ?? 0}</b></div>
      </div>

      {openAlerts.length > 0 && (
        <div className="warning mb-sm">
          <b>业务口径订正影响回查（{openAlerts.length} 条未清理）</b>
          {openAlerts.map((alert) => (
            <div key={alert.alert_id} className="row-between mt-xs">
              <span>{alert.summary}（影响 AC：{alert.impacted_ac_ids.join(', ')}）</span>
              <button
                className="admin-btn"
                type="button"
                disabled={busy}
                onClick={() =>
                  void runAction(async () => {
                    await clearContextImpactAlert(eid, alert.alert_id, '已核对受影响 AC')
                    setMsg(`已清理回查提醒 ${alert.alert_id}`)
                    onChanged?.()
                  })
                }
              >
                标记已复核
              </button>
            </div>
          ))}
        </div>
      )}

      {showIntake && (
        <div className="admin-form box-framed">
          <p className="note admin-field--full">
            严格只读扫描白名单工作区（自动屏蔽 <code>.env</code> / 密钥 / <code>.git</code> / 越界符号链接），绝不改目标仓、绝不自动锁 ARD。
            {!wsConfigured && ' 当前未配置外部 BANDI_ALLOWED_INTAKE_ROOTS，默认仅可选当前项目受管目录及安全相对子目录。'}
          </p>
          <label className="admin-field admin-field--full">
            <span>白名单只读工作区 *</span>
            <select value={selectedWs} onChange={(e) => setSelectedWs(e.target.value)} aria-label="选择白名单只读工作区">
              {allowedWorkspaces.map((ws) => (
                <option key={ws.workspace_id} value={ws.workspace_id}>
                  {ws.label}
                </option>
              ))}
              <option value="__custom_relative__">自定义当前项目内相对子目录…</option>
            </select>
          </label>
          {selectedWs === '__custom_relative__' && (
            <label className="admin-field admin-field--full">
              <span>项目内安全相对子目录 *</span>
              <input
                value={customSubdir}
                onChange={(e) => setCustomSubdir(e.target.value)}
                placeholder="例如 repo 或 docs/specs（仅允许项目内相对路径）"
              />
            </label>
          )}
          <div className="admin-row__actions admin-field--full">
            <button className="admin-btn" type="button" disabled={busy} onClick={() => onRunIntake(false)}>
              {busy ? '扫描中…' : '仅预览（零落盘）'}
            </button>
            <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => onRunIntake(true)}>
              {busy ? '摄取中…' : '摄取进上下文台账'}
            </button>
            <button
              className="admin-btn"
              type="button"
              disabled={busy}
              onClick={() => onRunArchaeology(true)}
              data-testid="run-archaeology-ard-btn"
            >
              {busy ? '考古中…' : '自动考古 + 生成 ARD 草案'}
            </button>
          </div>
          {archaeologyRes && (
            <p className="note admin-field--full mt-xs" data-testid="archaeology-state-summary">
              自动考古双态评估：结构完整态 <code>{archaeologyRes.structure_state}</code> · 证据确定态{' '}
              <code>{archaeologyRes.evidence_state}</code> · 新增核实事实 {archaeologyRes.confirmed_facts_added} 条
              {archaeologyRes.created_ard ? ' · 已生成 ARD 草案（待人工锁版）' : ''}
            </p>
          )}
          {intakeRes && (
            <div className="admin-field--full mt-sm">
              <ul className="packet-list">
                <li><span>仓库 / 扫描文件</span><b>{intakeRes.repo_name} · {intakeRes.scanned_files_count} 文件</b></li>
                <li><span>安全屏蔽</span><b>敏感 {intakeRes.skipped_sensitive_count} · 逃逸符号链接 {intakeRes.skipped_symlink_count}</b></li>
                <li><span>识别候选</span><b>资料 {intakeRes.raw_sources_draft.length} · AC {intakeRes.ard_ac_drafts.length} · 证据 {intakeRes.evidence_drafts.length} · 外部回执 {intakeRes.external_receipt_candidates.length}</b></li>
              </ul>
              {intakeRes.raw_sources_draft.length > 0 && (
                <div className="admin-table mt-xs">
                  {intakeRes.raw_sources_draft.slice(0, 5).map((src) => (
                    <div className="admin-row" key={src.ref}>
                      <div className="admin-row__main">
                        <b>[{src.kind}] {src.ref}</b>
                        <small>{src.excerpt.slice(0, 120)} · sha={src.sha256.slice(0, 10)}</small>
                      </div>
                    </div>
                  ))}
                </div>
              )}
              {intakeRes.ard_ac_drafts.length > 0 && onApplyAcDrafts && (
                <button
                  className="admin-btn mt-xs"
                  type="button"
                  onClick={() => onApplyAcDrafts(intakeRes.ard_ac_drafts)}
                >
                  将 {intakeRes.ard_ac_drafts.length} 条候选 AC 载入新建 ARD 草稿
                </button>
              )}
            </div>
          )}
        </div>
      )}

      <div className="admin-row__actions mb-sm">
        <button className={`admin-btn ${tab === 'facts' ? 'admin-btn--primary' : ''}`} type="button" onClick={() => setTab('facts')}>
          现有事实 ({activeFacts.length})
        </button>
        <button
          className={`admin-btn ${tab === 'sources' ? 'admin-btn--primary' : ''}`}
          type="button"
          onClick={() => setTab('sources')}
          data-testid="context-tab-sources"
        >
          原始资料 ({ctx?.raw_sources_count ?? 0})
        </button>
        <button className={`admin-btn ${tab === 'triage' ? 'admin-btn--primary' : ''}`} type="button" onClick={() => setTab('triage')}>
          推测 ({openAssumptions.length}) &amp; 待确认 ({openQuestions.length})
        </button>
        <button className={`admin-btn ${tab === 'interfaces' ? 'admin-btn--primary' : ''}`} type="button" onClick={() => setTab('interfaces')}>
          确认记录 ({ctx?.confirmed_records_count ?? 0}) &amp; 接口 ({ctx?.system_interfaces_count ?? 0})
        </button>
        <button
          className={`admin-btn ${tab === 'prototypes' ? 'admin-btn--primary' : ''}`}
          type="button"
          onClick={() => setTab('prototypes')}
          data-testid="context-tab-prototypes"
        >
          交互原型 ({ctx?.prototypes_count ?? 0})
        </button>
      </div>

      {tab === 'sources' && (
        <div className="admin-table" data-testid="context-raw-sources-list">
          {(ctx?.raw_sources ?? []).map((s) => {
            const isOpen = expandedSourceId === s.source_id
            return (
              <div className="admin-row row-top raw-source-row" key={s.source_id} data-testid={`raw-source-row-${s.source_id}`}>
                <div className="admin-row__main">
                  <b>[{s.kind}] {s.title}</b>
                  <small>
                    {s.ref} · {s.bytes_size ?? 0} B
                    {s.sha256 ? ` · sha=${s.sha256.slice(0, 12)}` : ''}
                  </small>
                </div>
                <div className="admin-row__actions">
                  <button
                    type="button"
                    className="ghost-btn"
                    aria-expanded={isOpen}
                    onClick={() => setExpandedSourceId((cur) => (cur === s.source_id ? '' : s.source_id))}
                    data-testid={`raw-source-toggle-${s.source_id}`}
                  >
                    {isOpen ? '收起内容' : '查看摘录与全文指纹'}
                  </button>
                </div>
                {isOpen && (
                  <div className="admin-row__full mt-xs" data-testid={`raw-source-detail-${s.source_id}`}>
                    <small className="muted mono">
                      source_id: {s.source_id} · 完整 SHA-256: {s.sha256 || '—'} · 登记人: {s.recorded_by || '—'} · 时间: {s.recorded_at || '—'}
                    </small>
                    <pre className="code-preview mt-xs" style={{ maxHeight: 280, overflowY: 'auto' }}>
                      {s.excerpt || '（该资料暂无脱敏正文摘录）'}
                    </pre>
                  </div>
                )}
              </div>
            )
          })}
          {!(ctx?.raw_sources ?? []).length && (
            <p className="note">尚无原始资料；点击右上角「只读摄取仓库」即可扫描文档与代码摘要。</p>
          )}
        </div>
      )}

      {tab === 'facts' && (
        <div>
          <form
            className="admin-form"
            onSubmit={(e) => {
              e.preventDefault()
              void runAction(async () => {
                await addContextFact(eid, {
                  category: factCat,
                  statement: factStmt.trim(),
                  source_refs: splitIds(factSrc),
                  linked_ac_ids: splitIds(factAcs),
                })
                setFactStmt('')
                setFactSrc('')
                setFactAcs('')
                setMsg('已登记带依据业务事实')
                onChanged?.()
              })
            }}
          >
            <div className="form-grid-fact admin-field--full">
              <select value={factCat} onChange={(e) => setFactCat(e.target.value)} aria-label="事实分类">
                <option value="business_rule">业务规则</option>
                <option value="terminology">术语口径</option>
                <option value="constraint">硬约束</option>
                <option value="workflow">流程事实</option>
              </select>
              <input value={factStmt} onChange={(e) => setFactStmt(e.target.value)} placeholder="登记可核查的现有业务事实 *" required />
            </div>
            <div className="form-grid-3-auto admin-field--full">
              <input value={factSrc} onChange={(e) => setFactSrc(e.target.value)} placeholder="原文依据（如 PRD.md）" />
              <input value={factAcs} onChange={(e) => setFactAcs(e.target.value)} placeholder="关联 AC（如 AC-1, AC-2）" />
              <button className="admin-btn admin-btn--primary" type="submit" disabled={busy}>+ 登记事实</button>
            </div>
          </form>
          <div className="admin-table mt-sm">
            {activeFacts.map((f) => (
              <div className="admin-row" key={f.fact_id}>
                <div className="admin-row__main">
                  <b>[{f.category}] {f.statement}</b>
                  <small>{f.fact_id} · r{f.revision} · 依据：{f.source_refs.join(', ') || '—'} · AC：{f.linked_ac_ids.join(', ') || '—'}</small>
                </div>
                <button className="admin-btn" type="button" disabled={busy} onClick={() => void onReviseFact(f.fact_id, f.statement)}>
                  订正并回查
                </button>
              </div>
            ))}
            {!activeFacts.length && <p className="note">暂无有效业务事实；可手工登记或先运行“只读摄取仓库”。</p>}
          </div>
        </div>
      )}

      {tab === 'triage' && (
        <div className="stack-md">
          <form
            className="admin-form"
            onSubmit={(e) => {
              e.preventDefault()
              void runAction(async () => {
                await addContextQuestion(eid, {
                  question: qText.trim(),
                  owner: qOwner.trim() || 'client_dri',
                  severity: qSev,
                  linked_ac_ids: splitIds(qAcs),
                })
                setQText('')
                setQAcs('')
                setMsg('已登记待确认问题')
                onChanged?.()
              })
            }}
          >
            <div className="form-grid-triage admin-field--full">
              <input value={qText} onChange={(e) => setQText(e.target.value)} placeholder="登记待确认问题（例：该字段指当前态还是历史快照？）*" required />
              <select value={qSev} onChange={(e) => setQSev(e.target.value as 'normal' | 'high')} aria-label="问题级别">
                <option value="normal">普通</option>
                <option value="high">高优</option>
              </select>
              <input value={qOwner} onChange={(e) => setQOwner(e.target.value)} placeholder="责任人" />
            </div>
            <div className="form-grid-2-auto admin-field--full">
              <input value={qAcs} onChange={(e) => setQAcs(e.target.value)} placeholder="关联 AC（如 AC-1）" />
              <button className="admin-btn admin-btn--primary" type="submit" disabled={busy}>+ 登记问题</button>
            </div>
          </form>
          <div className="admin-table">
            {openQuestions.map((q) => (
              <div className="admin-row" key={q.question_id}>
                <div className="admin-row__main">
                  <b>[{q.severity === 'high' ? '高优' : '待确认'}] {q.question}</b>
                  <small>{q.question_id} · owner={q.owner} · AC：{q.linked_ac_ids.join(', ') || '—'}</small>
                </div>
                <button className="admin-btn" type="button" disabled={busy} onClick={() => void onResolveQuestion(q.question_id, q.question)}>
                  确认转正
                </button>
              </div>
            ))}
          </div>

          <form
            className="admin-form"
            onSubmit={(e) => {
              e.preventDefault()
              void runAction(async () => {
                await addContextAssumption(eid, {
                  statement: asmStmt.trim(),
                  verification_plan: asmPlan.trim(),
                })
                setAsmStmt('')
                setAsmPlan('')
                setMsg('已登记暂时推测')
                onChanged?.()
              })
            }}
          >
            <div className="form-grid-3-auto admin-field--full">
              <input value={asmStmt} onChange={(e) => setAsmStmt(e.target.value)} placeholder="登记暂时推测 *" required />
              <input value={asmPlan} onChange={(e) => setAsmPlan(e.target.value)} placeholder="验证方式" />
              <button className="admin-btn" type="submit" disabled={busy}>+ 登记推测</button>
            </div>
          </form>
          <div className="admin-table">
            {openAssumptions.map((a) => (
              <div className="admin-row" key={a.assumption_id}>
                <div className="admin-row__main">
                  <b>[推测] {a.statement}</b>
                  <small>{a.assumption_id} · 验证：{a.verification_plan || '—'}</small>
                </div>
                <div className="admin-row__actions">
                  <button
                    className="admin-btn"
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void runAction(async () => {
                        await resolveContextAssumption(eid, a.assumption_id, { action: 'promote', note: '已核实转正' })
                        setMsg(`推测 ${a.assumption_id} 已转正为业务事实`)
                        onChanged?.()
                      })
                    }
                  >
                    转正
                  </button>
                  <button
                    className="admin-btn"
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void runAction(async () => {
                        await resolveContextAssumption(eid, a.assumption_id, { action: 'refute', note: '现场核查已证伪' })
                        setMsg(`推测 ${a.assumption_id} 已标记证伪`)
                        onChanged?.()
                      })
                    }
                  >
                    证伪
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {tab === 'interfaces' && (
        <div className="stack-md">
          <form
            className="admin-form"
            onSubmit={(e) => {
              e.preventDefault()
              void runAction(async () => {
                await addContextInterface(eid, {
                  system_name: ifcSys.trim(),
                  interface_ref: ifcRef.trim(),
                  protocol: ifcProto,
                  access_mode: ifcMode,
                  data_level: ifcLevel,
                  approval_policy: ifcPolicy.trim(),
                })
                setIfcSys('')
                setIfcRef('')
                setIfcPolicy('')
                setMsg('已登记已有系统接口边界')
                onChanged?.()
              })
            }}
          >
            <div className="form-grid-ifc admin-field--full">
              <input value={ifcSys} onChange={(e) => setIfcSys(e.target.value)} placeholder="系统名（如 ERP / MCP）*" required />
              <input value={ifcRef} onChange={(e) => setIfcRef(e.target.value)} placeholder="接口/契约路径 *" required />
              <select value={ifcProto} onChange={(e) => setIfcProto(e.target.value)} aria-label="协议">
                <option value="rest">REST</option>
                <option value="mcp">MCP</option>
                <option value="sql_readonly">SQL 只读</option>
                <option value="file">File</option>
                <option value="queue">Queue</option>
              </select>
              <select value={ifcMode} onChange={(e) => setIfcMode(e.target.value as 'read_only' | 'write_action')} aria-label="读写模式">
                <option value="read_only">read_only</option>
                <option value="write_action">write_action</option>
              </select>
            </div>
            <div className="form-grid-ifc-sub admin-field--full">
              <select value={ifcLevel} onChange={(e) => setIfcLevel(e.target.value as DataLevel)} aria-label="接口密级">
                <option value="L1">L1</option>
                <option value="L2">L2</option>
                <option value="L3">L3</option>
              </select>
              <input
                value={ifcPolicy}
                onChange={(e) => setIfcPolicy(e.target.value)}
                placeholder={ifcMode === 'write_action' ? 'write_action 必填审批与回滚策略 *' : '可选审批说明'}
                required={ifcMode === 'write_action'}
              />
              <button className="admin-btn admin-btn--primary" type="submit" disabled={busy}>+ 登记接口</button>
            </div>
          </form>
          <div className="admin-table">
            {(ctx?.system_interfaces ?? []).map((ifc) => (
              <div className="admin-row" key={ifc.interface_id}>
                <div className="admin-row__main">
                  <b>[{ifc.access_mode} / {ifc.protocol} / {ifc.data_level}] {ifc.system_name} · {ifc.interface_ref}</b>
                  <small>{ifc.approval_policy ? `审批门禁：${ifc.approval_policy}` : ifc.notes || '只读查询边界'}</small>
                </div>
              </div>
            ))}
          </div>

          <form
            className="admin-form"
            onSubmit={(e) => {
              e.preventDefault()
              void runAction(async () => {
                await addContextConfirmed(eid, {
                  title: cnfTitle.trim(),
                  decision: cnfDecision.trim(),
                  confirmed_by: detail.intake?.client_dri || 'client_dri',
                })
                setCnfTitle('')
                setCnfDecision('')
                setMsg('已写入确认记录')
                onChanged?.()
              })
            }}
          >
            <div className="form-grid-3-auto admin-field--full">
              <input value={cnfTitle} onChange={(e) => setCnfTitle(e.target.value)} placeholder="确认记录标题 *" required />
              <input value={cnfDecision} onChange={(e) => setCnfDecision(e.target.value)} placeholder="各方确认结论 *" required />
              <button className="admin-btn" type="submit" disabled={busy}>+ 确认记录</button>
            </div>
          </form>
          <div className="admin-table">
            {(ctx?.confirmed_records ?? []).map((c) => (
              <div className="admin-row" key={c.record_id}>
                <div className="admin-row__main">
                  <b>{c.title}</b>
                  <small>{c.decision} · 确认人：{c.confirmed_by}</small>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {tab === 'prototypes' && (
        <div className="stack-md">
          <form
            className="admin-form"
            onSubmit={(e) => {
              e.preventDefault()
              void runAction(async () => {
                await addContextPrototype(eid, {
                  title: protoTitle.trim(),
                  artifact_ref: protoRef.trim(),
                  artifact_sha256: protoSha.trim() || undefined,
                })
                setProtoTitle('')
                setProtoRef('')
                setProtoSha('')
                setMsg('已登记交互原型验证件')
                onChanged?.()
              })
            }}
          >
            <div className="form-grid-proto admin-field--full">
              <input value={protoTitle} onChange={(e) => setProtoTitle(e.target.value)} placeholder="原型名称 *" required />
              <input value={protoRef} onChange={(e) => setProtoRef(e.target.value)} placeholder="离线 HTML/快照路径 *" required />
              <input value={protoSha} onChange={(e) => setProtoSha(e.target.value)} placeholder="可选 64 位 SHA-256" />
              <button className="admin-btn admin-btn--primary" type="submit" disabled={busy}>+ 登记原型</button>
            </div>
          </form>
          <div className="admin-table">
            {(ctx?.prototypes ?? []).map((p) => (
              <div className="admin-row" key={p.prototype_id}>
                <div className="admin-row__main">
                  <b>{p.title} ({p.status})</b>
                  <small>
                    {p.artifact_ref}
                    {p.artifact_sha256 ? ` · sha=${p.artifact_sha256.slice(0, 12)}` : ''}
                    {p.feedback_notes.length ? ` · 反馈 ${p.feedback_notes.length} 条` : ''}
                    {p.promoted_record_id ? ` · 已沉淀 ${p.promoted_record_id}` : ''}
                  </small>
                </div>
                <div className="admin-row__actions">
                  <button
                    className="admin-btn admin-btn--primary"
                    type="button"
                    disabled={busy}
                    onClick={() => onOpenProtoPreview(p.prototype_id)}
                    data-testid={`proto-preview-btn-${p.prototype_id}`}
                  >
                    安全离线试看
                  </button>
                  <button className="admin-btn" type="button" disabled={busy} onClick={() => void onAddProtoFeedback(p.prototype_id, p.title)}>
                    + 客户反馈
                  </button>
                </div>
              </div>
            ))}
          </div>

          {protoPreview && (
            <section className="proto-sandbox" data-testid="prototype-sandbox-viewer">
              <div className="row-between row-top mb-sm">
                <div className="admin-row__main">
                  <div className="inbox-row__head">
                    <b>离线原型试看 · {protoPreview.title}</b>
                    <span className="pill pill--ok">强沙箱 allow-scripts · 禁同源 · 禁外链</span>
                  </div>
                  <small>
                    {protoPreview.artifact_ref} ·{' '}
                    <span title={`完整原型 SHA-256：${protoPreview.sha256}`}>
                      SHA-256 <code>{protoPreview.sha256.slice(0, 12)}…</code>
                    </span>{' '}
                    · {protoPreview.bytes_size} 字节
                  </small>
                </div>
                <button type="button" className="ghost-btn" onClick={() => setProtoPreview(null)}>
                  关闭预览
                </button>
              </div>
              <iframe
                title={`离线原型沙箱试看：${protoPreview.title}`}
                srcDoc={protoPreview.html}
                sandbox="allow-scripts"
                referrerPolicy="no-referrer"
                className="proto-sandbox__iframe"
                data-testid="prototype-sandbox-iframe"
              />
              <form
                className="proto-feedback-bar mt-sm"
                onSubmit={onSubmitQuickProtoFeedback}
                data-testid="prototype-quick-feedback-form"
              >
                <input
                  value={quickFeedback}
                  onChange={(e) => setQuickFeedback(e.target.value)}
                  placeholder="记录试用反馈（一键沉淀为确认记录并反哺 ARD，例如：审批需增加风控复核节点）…"
                  aria-label="记录原型试用反馈"
                  data-testid="prototype-quick-feedback-input"
                  required
                />
                <button
                  type="submit"
                  className="admin-btn admin-btn--primary"
                  disabled={busy || !quickFeedback.trim()}
                  data-testid="prototype-quick-feedback-submit"
                >
                  沉淀为确认记录
                </button>
              </form>
            </section>
          )}

          {!(ctx?.prototypes ?? []).length && (
            <p className="note">尚无交互原型；可在上方登记离线 HTML 原型并在沙箱中安全试看。</p>
          )}
        </div>
      )}
    </Panel>
  )
}
