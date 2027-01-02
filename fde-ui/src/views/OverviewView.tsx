import { lazy, Suspense, useEffect, useState } from 'react'
import type React from 'react'
import {
  activateEngagement,
  downloadHandoverBundleZip,
  exportHandoverBundle,
  getHandoverReportHtml,
  prepareAcRework,
  saveSolutionManifest,
} from '../api'
import { PluginMountPanel } from '../components/PluginMountPanel'
import { PocShadowPanels } from '../components/PocShadowPanels'
import { SlideOverSheet } from '../components/SlideOverSheet'
import { SubtabBar } from '../components/SubtabBar'
import { CopyShaChip, CoverageRingCard } from '../components/TelemetryCharts'
import { V04DeliveryPanels } from '../components/V04DeliveryPanels'
import { WorkspaceModule } from '../components/WorkspaceModule'

const VendorGovernancePanel = lazy(() =>
  import('../components/VendorGovernancePanel').then((mod) => ({ default: mod.VendorGovernancePanel })),
)
const QuickDeliveryWizard = lazy(() =>
  import('../components/QuickDeliveryWizard').then((mod) => ({ default: mod.QuickDeliveryWizard })),
)
const ReadonlyToolsDrawer = lazy(() =>
  import('../components/ReadonlyToolsDrawer').then((mod) => ({ default: mod.ReadonlyToolsDrawer })),
)
import type { ModulePresentation } from '../components/WorkspaceModule'
import {
  BLOCKER_LABELS,
  EMPTY_GATES,
  EmptyState,
  errorText,
  GATE_PHASE_TEXT,
  gateItemClass,
  gateMetrics,
  gatePhase,
  GateRow,
  goLiveLabel,
} from '../components/shared'
import type {
  CustomizationTier,
  DeliverableKind,
  EngagementDetail,
  EngagementSummary,
  Evidence,
  Gates,
  SolutionManifestExtension,
} from '../types'

export function OverviewView({
  detail,
  coverage,
  validEvidence,
  highlightedAnchor = '',
  uiMode = 'guided',
  externalDrawer = '',
  onClearExternalDrawer,
  onToggleUiMode,
  onOpenCopilot,
  onArd,
  onEvidence,
  onStartRework,
  onChanged,
  onNotify,
}: {
  detail: EngagementDetail
  summary: EngagementSummary | null
  coverage: number
  validEvidence: Evidence[]
  highlightedAnchor?: string
  uiMode?: 'guided' | 'expert'
  externalDrawer?: 'readonly_tools' | 'quick_wizard' | ''
  onClearExternalDrawer?: () => void
  onToggleUiMode?: () => void
  onOpenCopilot?: () => void
  onArd: () => void
  onEvidence: () => void
  onStartRework?: (acId: string, suggestedInstruction: string) => void
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const openAcs = detail.acceptance.filter((item) => !item.covered)
  const invalid = detail.evidence.filter((item) => item.invalidated_by)
  const staleEvidence = detail.evidence.filter((item) => !item.invalidated_by && item.stale_after_ard_revision)
  const rejectedFeedback = Object.values(detail.client_ac_feedback ?? {}).filter((item) => item.state === 'rejected')
  const [reworkBusyAc, setReworkBusyAc] = useState('')
  const [reworkErr, setReworkErr] = useState('')
  const overdueIds = detail.readiness.emergency_post_review_overdue
  const gates: Gates = detail.gates ?? EMPTY_GATES
  const discoveryPhase = gatePhase(gates.discovery)
  const capabilityPhase = gatePhase(gates.capability)
  const handoverPhase = gatePhase(gates.handover)
  const intake = detail.intake
  const manifest = detail.solution_manifest ?? null
  const isDraft = detail.engagement.stage === 'draft'
  const deliveryGates = detail.delivery_gates
  const phaseKey = detail.lifecycle?.internal_phase?.key ?? (isDraft ? 'phase0' : 'phase1')

  // 准入激活表单状态
  const [ndaRef, setNdaRef] = useState(intake?.nda_ref ?? '')
  const [sowRef, setSowRef] = useState(intake?.sow_ref ?? '')
  const [clientDri, setClientDri] = useState(intake?.client_dri ?? '')
  const [compliancePath, setCompliancePath] = useState(intake?.compliance_path ?? '')
  const [actBusy, setActBusy] = useState(false)
  const [actErr, setActErr] = useState('')
  const [actMsg, setActMsg] = useState('')

  // SolutionManifest 右抽屉编辑状态（保留完整 extensions 数组与 repo_ref/test_ref）
  const [manifestSheetOpen, setManifestSheetOpen] = useState(false)
  const [mVersion, setMVersion] = useState(manifest?.version ?? '0.1.0')
  const [mCoreVersion, setMCoreVersion] = useState(manifest?.core_version ?? '0.2.0')
  const [mTier, setMTier] = useState<CustomizationTier>(manifest?.customization_tier ?? 'L0')
  const [mKind, setMKind] = useState<DeliverableKind>(manifest?.deliverable_kind ?? 'agent_app')
  const [mRollback, setMRollback] = useState(manifest?.rollback_ref ?? '')
  const [mRunbook, setMRunbook] = useState(manifest?.runbook_ref ?? '')
  const [mExtensions, setMExtensions] = useState<SolutionManifestExtension[]>(
    () =>
      (manifest?.extensions ?? []).map((ext) => ({
        name: ext.name ?? '',
        version: ext.version ?? '0.1.0',
        repo_ref: ext.repo_ref ?? '',
        test_ref: ext.test_ref ?? '',
      })),
  )
  const [mBusy, setMBusy] = useState(false)
  const [mErr, setMErr] = useState('')
  const [mMsg, setMMsg] = useState('')

  // 离线交接包 / 单文件离线验收报告导出
  const [bundleBusy, setBundleBusy] = useState(false)
  const [bundleErr, setBundleErr] = useState('')
  const [bundleMsg, setBundleMsg] = useState('')
  const [bundleSha, setBundleSha] = useState('')
  const [zipBusy, setZipBusy] = useState(false)
  const [reportBusy, setReportBusy] = useState(false)
  const [reportErr, setReportErr] = useState('')
  const [reportMsg, setReportMsg] = useState('')

  // v2.4.0：detail 经 reload() 刷新后同步表单初值，避免用户看到陈旧表单缓存
  useEffect(() => {
    setNdaRef(intake?.nda_ref ?? '')
    setSowRef(intake?.sow_ref ?? '')
    setClientDri(intake?.client_dri ?? '')
    setCompliancePath(intake?.compliance_path ?? '')
  }, [intake?.nda_ref, intake?.sow_ref, intake?.client_dri, intake?.compliance_path])

  // v3.2.0：支持副驾直接拉起 3 步向导或只读工具抽屉
  useEffect(() => {
    if (externalDrawer === 'readonly_tools') {
      setToolsDrawerOpen(true)
      onClearExternalDrawer?.()
    } else if (externalDrawer === 'quick_wizard') {
      setWizardOpen(true)
      onClearExternalDrawer?.()
    }
  }, [externalDrawer, onClearExternalDrawer])

  useEffect(() => {
    if (!manifest) return
    setMVersion(manifest.version ?? '0.1.0')
    setMCoreVersion(manifest.core_version ?? '0.2.0')
    setMTier(manifest.customization_tier ?? 'L0')
    setMKind(manifest.deliverable_kind ?? 'agent_app')
    setMRollback(manifest.rollback_ref ?? '')
    setMRunbook(manifest.runbook_ref ?? '')
    setMExtensions(
      (manifest.extensions ?? []).map((ext) => ({
        name: ext.name ?? '',
        version: ext.version ?? '0.1.0',
        repo_ref: ext.repo_ref ?? '',
        test_ref: ext.test_ref ?? '',
      })),
    )
  }, [manifest?.version, manifest?.core_version, manifest?.customization_tier, manifest?.deliverable_kind, manifest?.rollback_ref, manifest?.runbook_ref])

  // 动态暗舱聚焦 vs 一键展开全部模块 + 四页「一屏一件事」分段页签
  const [expandAll, setExpandAll] = useState(false)
  const [toolsDrawerOpen, setToolsDrawerOpen] = useState(false)
  const [wizardOpen, setWizardOpen] = useState(false)
  const OPS_ANCHORS = new Set([
    'module-intake',
    'module-gates',
    'module-handover',
    'module-evidence-mini',
    'module-manifest',
    'module-plugin-mount',
    'module-advanced-governance',
  ])
  const [overviewTab, setOverviewTab] = useState<'progress' | 'ops'>(() =>
    OPS_ANCHORS.has(highlightedAnchor) ? 'ops' : 'progress',
  )

  useEffect(() => {
    if (OPS_ANCHORS.has(highlightedAnchor)) {
      setOverviewTab('ops')
    } else if (highlightedAnchor === 'module-client-rejections' || highlightedAnchor === 'module-acceptance') {
      setOverviewTab('progress')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [highlightedAnchor])
  const ctxSummary = detail.context_ledger
  const acRunSummary = detail.ac_runs_summary
  const pluginMount = detail.plugin_mount
  const toolRunBlocking = detail.external_receipts_summary?.tool_run_blocking_count ?? 0
  const pluginMountState: ModulePresentation =
    pluginMount?.status === 'corrupt' ||
    pluginMount?.trust_tier === 'untrusted_dev' ||
    toolRunBlocking > 0 ||
    pluginMount?.status === 'active'
      ? 'focus'
      : 'calm'

  // 空客暗舱三态自动决策：阻塞/当前阶段焦点自动展开，通过项或历史项退居安静单行胶囊
  const intakeState: ModulePresentation = isDraft ? 'focus' : 'historical'
  const acState: ModulePresentation =
    openAcs.length > 0 || detail.acceptance.length === 0 ? 'focus' : 'calm'
  const anyGateAlert =
    discoveryPhase === 'blocked' ||
    discoveryPhase === 'corrupt' ||
    capabilityPhase === 'blocked' ||
    capabilityPhase === 'corrupt' ||
    handoverPhase === 'blocked' ||
    handoverPhase === 'corrupt' ||
    Boolean(deliveryGates && (!deliveryGates.release_ready || !deliveryGates.operate_ready))
  const gatesState: ModulePresentation = anyGateAlert || phaseKey === 'phase1' || phaseKey === 'phase2' ? 'focus' : 'calm'
  // 交接准备：若已进入交付/运营期，或交接演练门禁已处于明确态（ready/blocked/corrupt），自动置顶展开
  const handoverState: ModulePresentation =
    phaseKey === 'phase3' || phaseKey === 'phase4' || handoverPhase !== 'none' ? 'focus' : 'calm'
  const evidenceState: ModulePresentation =
    phaseKey === 'phase2' || invalid.length > 0 || staleEvidence.length > 0 ? 'focus' : 'calm'
  const manifestState: ModulePresentation =
    manifest?.status === 'corrupt' || phaseKey === 'phase3' || phaseKey === 'phase4' ? 'focus' : 'calm'

  const onDownloadHtmlReport = () => {
    if (reportBusy) return
    setReportBusy(true)
    setReportErr('')
    setReportMsg('')
    getHandoverReportHtml(detail.engagement.engagement_id)
      .then((res) => {
        const rep = res.handover_report
        const blob = new Blob([rep.html], { type: 'text/html;charset=utf-8' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `handover-report-${rep.engagement_id}.html`
        document.body.appendChild(a)
        a.click()
        document.body.removeChild(a)
        URL.revokeObjectURL(url)
        const text = `已生成脱敏离线验收报告（指纹 ${rep.report_sha256.slice(0, 12)}…，零外链）`
        setReportMsg(text)
        onNotify?.('ok', text)
      })
      .catch((cause: unknown) => setReportErr(errorText(cause)))
      .finally(() => setReportBusy(false))
  }

  const onExportBundle = () => {
    if (bundleBusy) return
    setBundleBusy(true)
    setBundleErr('')
    setBundleMsg('')
    exportHandoverBundle(detail.engagement.engagement_id, false)
      .then((res) => {
        const b = res.bundle
        setBundleSha(b.bundle_sha256 || '')
        const text = `离线交接包已导出：${b.filename}（${b.file_count} 文件，支持离线验真）`
        setBundleMsg(text)
        onNotify?.('ok', text)
      })
      .catch((cause: unknown) => setBundleErr(errorText(cause)))
      .finally(() => setBundleBusy(false))
  }

  const onDownloadBundleZip = () => {
    if (zipBusy) return
    setZipBusy(true)
    setBundleErr('')
    downloadHandoverBundleZip(detail.engagement.engagement_id, false)
      .then((res) => {
        const text = `已下载脱敏交付归档包 ${res.filename}（${Math.max(1, Math.round(res.bytes / 1024))} KB）`
        setBundleMsg(text)
        onNotify?.('ok', text)
      })
      .catch((cause: unknown) => setBundleErr(errorText(cause)))
      .finally(() => setZipBusy(false))
  }

  const onActivate = (event: React.FormEvent) => {
    event.preventDefault()
    if (actBusy) return
    setActBusy(true)
    setActErr('')
    setActMsg('')
    activateEngagement(detail.engagement.engagement_id, {
      nda_ref: ndaRef.trim(),
      sow_ref: sowRef.trim(),
      client_dri: clientDri.trim(),
      compliance_path: compliancePath.trim(),
    })
      .then(() => {
        const text = '四项准入校验通过，已激活进入发现阶段。'
        setActMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setActErr(errorText(cause)))
      .finally(() => setActBusy(false))
  }

  const onSaveManifest = (event: React.FormEvent) => {
    event.preventDefault()
    if (mBusy) return
    setMBusy(true)
    setMErr('')
    setMMsg('')
    const extensions = mExtensions
      .map((ext) => ({
        name: ext.name.trim(),
        version: ext.version.trim() || '0.1.0',
        repo_ref: ext.repo_ref.trim(),
        test_ref: ext.test_ref.trim(),
      }))
      .filter((ext) => ext.name.length > 0)
    saveSolutionManifest(detail.engagement.engagement_id, {
      version: mVersion.trim(),
      core_version: mCoreVersion.trim(),
      customization_tier: mTier,
      deliverable_kind: mKind,
      extensions,
      rollback_ref: mRollback.trim(),
      runbook_ref: mRunbook.trim(),
    })
      .then((res) => {
        const text = `交付物清单 v${res.solution_manifest.version} 已保存（${res.solution_manifest.customization_tier}，跟随核心升级：${res.solution_manifest.upgrade_supported ? '支持' : '不支持/独立分支'}）。`
        setMMsg(text)
        onNotify?.('ok', text)
        setManifestSheetOpen(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setMErr(errorText(cause)))
      .finally(() => setMBusy(false))
  }

  const addExtensionRow = () => {
    setMExtensions((prev) => [...prev, { name: '', version: '0.1.0', repo_ref: '', test_ref: '' }])
  }

  const updateExtensionRow = (index: number, patch: Partial<SolutionManifestExtension>) => {
    setMExtensions((prev) => prev.map((row, idx) => (idx === index ? { ...row, ...patch } : row)))
  }

  const removeExtensionRow = (index: number) => {
    setMExtensions((prev) => prev.filter((_, idx) => idx !== index))
  }

  const handlePrepareRework = (acId: string) => {
    if (reworkBusyAc) return
    setReworkBusyAc(acId)
    setReworkErr('')
    prepareAcRework(detail.engagement.engagement_id, acId)
      .then((res) => {
        const invCnt = res.rework.invalidated_evidence_ids.length
        onNotify?.(
          'ok',
          `${acId} 已作废 ${invCnt} 条旧证据，并带入客户驳回意见前往 AI 工位重修`,
        )
        onChanged?.()
        onStartRework?.(acId, res.rework.suggested_instruction)
      })
      .catch((cause: unknown) => {
        const msg = errorText(cause)
        setReworkErr(msg)
        onNotify?.('error', `准备重修失败：${msg}`)
      })
      .finally(() => setReworkBusyAc(''))
  }

  const effectiveExpandAll = expandAll || uiMode === 'expert'
  const opsAlertCount =
    (isDraft ? 1 : 0) +
    (deliveryGates?.release_blockers?.length ?? 0) +
    (invalid.length > 0 ? 1 : 0) +
    (staleEvidence.length > 0 ? 1 : 0)

  return (
    <div className="overview" data-testid="view-overview" data-ui-mode={uiMode}>
      {uiMode === 'guided' && (
        <section className="guided-banner guided-banner--slim" data-testid="guided-mode-banner" aria-label="交付视图提示">
          <div>
            <strong>当前为低噪交付视图</strong>
            <span className="muted"> · 默认聚焦进度与验收清单，运维与进阶治理面板归入「诊断与运维」。</span>
          </div>
          <div className="guided-banner__actions">
            {onToggleUiMode && (
              <button type="button" className="ghost-btn" onClick={onToggleUiMode} data-testid="guided-switch-expert-btn">
                切至专业视图
              </button>
            )}
          </div>
        </section>
      )}

      <SubtabBar
        ariaLabel="态势总览分段导航"
        testId="overview-subtabs"
        active={overviewTab}
        onChange={setOverviewTab}
        items={[
          {
            key: 'progress',
            label: '当前进度',
            badge: rejectedFeedback.length > 0 ? `驳回 ${rejectedFeedback.length}` : `${coverage}%`,
          },
          {
            key: 'ops',
            label: '诊断与运维',
            badge: opsAlertCount > 0 ? `${opsAlertCount} 项待处理` : '健康',
          },
        ]}
      />

      {reportErr && <p className="admin-error">{reportErr}</p>}
      {reportMsg && <p className="admin-ok">{reportMsg}</p>}

      {overviewTab === 'progress' && (
        <>
          <div className="overview-kpi-grid" data-testid="overview-kpi-grid">
            <div className="overview-kpi-card">
              <span>当前项目阶段</span>
              <strong>{isDraft ? '草稿待激活' : detail.lifecycle?.customer_step?.label || detail.engagement.stage}</strong>
              <small>{detail.engagement.data_level} 密级 · 上下文事实 {ctxSummary?.active_facts_count ?? 0} 条</small>
            </div>
            <div className="overview-kpi-card">
              <span>验收标准覆盖</span>
              <strong>{detail.acceptance.length - openAcs.length} / {detail.acceptance.length}（{coverage}%）</strong>
              <small>有效证据 {validEvidence.length} 条 · 待补 {openAcs.length} 项</small>
            </div>
            <div className="overview-kpi-card">
              <span>客户签收进展</span>
              <strong>
                {rejectedFeedback.length > 0
                  ? `已驳回 ${rejectedFeedback.length} 项`
                  : `${detail.readiness.ac_approved} / ${detail.readiness.ac_total} 已认可`}
              </strong>
              <small>最终签收：{goLiveLabel(detail.readiness.go_live_state)}</small>
            </div>
            <div className="overview-kpi-card">
              <span>放行与交接</span>
              <strong>{deliveryGates?.release_ready ? '放行就绪' : `待清零 ${deliveryGates?.release_blockers?.length ?? 0} 项`}</strong>
              <small>AI 工位待复核 {acRunSummary?.pending_review_count ?? 0} 项</small>
            </div>
          </div>

          <div className="overview__grid">
            {rejectedFeedback.length > 0 && (
              <WorkspaceModule
                id="module-client-rejections"
                testId="module-client-rejections"
                title="客户门户驳回整改清单"
                kicker="客户打回整改闭环"
                state="focus"
                forceExpanded
                highlighted={highlightedAnchor === 'module-client-rejections'}
                badge={`已驳回 ${rejectedFeedback.length} 条`}
                badgeTone="danger"
                summary={`客户在门户明确驳回 ${rejectedFeedback.map((f) => f.ac_id).join('、')}，请作废旧证据并带驳回意见整改重修`}
              >
                {reworkErr && <p className="admin-error">重修准备失败：{reworkErr}</p>}
                <div className="ac-list" data-testid="client-rejections-list">
                  {rejectedFeedback.map((fb) => (
                    <div className="ac" key={fb.ac_id} data-testid={`client-rejection-row-${fb.ac_id}`}>
                      <span className="ac__id">{fb.ac_id}</span>
                      <div>
                        <b>
                          驳回人：{fb.approver || '客户签署人'} · {fb.at}
                        </b>
                        <small style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                          驳回原因：{fb.comment || '（客户未填写备注）'}
                        </small>
                      </div>
                      <button
                        type="button"
                        className="admin-btn admin-btn--primary"
                        disabled={reworkBusyAc !== ''}
                        onClick={() => handlePrepareRework(fb.ac_id)}
                        data-testid={`prepare-rework-btn-${fb.ac_id}`}
                      >
                        {reworkBusyAc === fb.ac_id ? '作废旧证据中…' : '作废旧证据并带原因重修 →'}
                      </button>
                    </div>
                  ))}
                </div>
              </WorkspaceModule>
            )}

            <WorkspaceModule
              id="module-acceptance"
              testId="module-acceptance"
              title="验收标准就绪"
              kicker="契约与证据覆盖"
              state={acState}
              forceExpanded
              highlighted={highlightedAnchor === 'module-acceptance'}
              badge={`${coverage}%（${detail.acceptance.length - openAcs.length}/${detail.acceptance.length}）`}
              badgeTone={openAcs.length === 0 && detail.acceptance.length > 0 ? 'ok' : 'warn'}
              summary={
                detail.acceptance.length === 0
                  ? '尚未锁定验收标准'
                  : openAcs.length === 0
                    ? `全部 ${detail.acceptance.length} 条验收标准均有有效证据覆盖`
                    : `还有 ${openAcs.length} 条验收标准缺证据`
              }
            >
              <div className="svg-telemetry">
                <CoverageRingCard
                  pct={coverage}
                  covered={detail.acceptance.length - openAcs.length}
                  total={detail.acceptance.length}
                  releaseReady={Boolean(deliveryGates?.release_ready)}
                  blockersCount={deliveryGates?.release_blockers?.length ?? 0}
                />
              </div>
              <div className="ac-list">
                {detail.acceptance.map((ac) => {
                  const cState = ac.client_state || detail.client_ac_feedback?.[ac.ac_id]?.state || ''
                  const cComment = ac.client_comment || detail.client_ac_feedback?.[ac.ac_id]?.comment || ''
                  const isClientRejected = cState === 'rejected'
                  const isClientApproved = cState === 'approved'
                  return (
                    <div className={`ac ${ac.covered && !isClientRejected ? 'is-covered' : ''}`} key={ac.ac_id}>
                      <span className="ac__id">{ac.ac_id}</span>
                      <div>
                        <b>{ac.statement}</b>
                        <small>{ac.verification}</small>
                        {isClientRejected && cComment && (
                          <small className="admin-error" style={{ display: 'block', marginTop: 4 }}>
                            客户驳回：{cComment}
                          </small>
                        )}
                      </div>
                      <span className={`ac__state ${isClientRejected ? 'gap' : ac.covered ? 'ok' : 'gap'}`}>
                        {isClientRejected
                          ? '客户已驳回'
                          : isClientApproved
                            ? '客户已批'
                            : cState === 'outdated'
                              ? '待客户重审'
                              : ac.covered
                                ? '有证据'
                                : '缺证据'}
                      </span>
                    </div>
                  )
                })}
                {!detail.acceptance.length && (
                  <EmptyState title="验收标准尚未锁定" body="请先在「02 资料与需求」创建并锁定需求契约（ARD）。" />
                )}
              </div>
            </WorkspaceModule>
          </div>
        </>
      )}

      {overviewTab === 'ops' && (
        <>
          <div className="overview-toolbar">
            <div className="overview-toolbar__stats">
              <span className="pill">
                上下文事实 <b>{ctxSummary?.active_facts_count ?? 0}</b> · 待确认 <b>{ctxSummary?.open_questions_count ?? 0}</b>
              </span>
              {(ctxSummary?.open_impact_alerts_count ?? 0) > 0 && (
                <span className="pill pill--warn">口径回查 {ctxSummary?.open_impact_alerts_count}</span>
              )}
              <span className="pill">
                AI 工位：总 <b>{acRunSummary?.total_count ?? 0}</b> · 待复核 <b>{acRunSummary?.pending_review_count ?? 0}</b> · 已转证据 <b>{acRunSummary?.promoted_count ?? 0}</b>
              </span>
              {pluginMount?.status === 'active' && (
                <span className={`pill ${pluginMount.trust_tier === 'untrusted_dev' ? 'pill--warn' : 'pill--ok'}`}>
                  能力包 <b>{pluginMount.plugins.length}</b> · Rubric <b>{pluginMount.rubrics_count}</b>
                  {pluginMount.requires_local_only ? ' · 本地隔离' : ''}
                </span>
              )}
              {pluginMount?.status === 'corrupt' && (
                <span className="pill pill--bad">能力包快照损坏</span>
              )}
            </div>
            <div className="overview-toolbar__actions">
              <button
                className="ghost-btn"
                type="button"
                onClick={() => setWizardOpen(true)}
                data-testid="overview-open-wizard-btn"
              >
                3 步向导
              </button>
              <button
                className="ghost-btn"
                type="button"
                onClick={() => setToolsDrawerOpen(true)}
                data-testid="overview-open-tools-btn"
              >
                只读工具沙箱
              </button>
              {onOpenCopilot && (
                <button
                  className="ghost-btn"
                  type="button"
                  onClick={onOpenCopilot}
                  data-testid="overview-open-copilot-btn"
                >
                  离线 FDE 副驾
                </button>
              )}
              <button className="ghost-btn" type="button" onClick={onArd}>
                资料与需求
              </button>
              <button className="ghost-btn" type="button" onClick={onEvidence}>
                AI 工位与证据
              </button>
              <button className="ghost-btn" type="button" onClick={onDownloadHtmlReport} disabled={reportBusy}>
                {reportBusy ? '生成报告中…' : '导出离线验收报告'}
              </button>
              <button
                className="ghost-btn"
                type="button"
                onClick={() => setExpandAll((v) => !v)}
                data-testid="overview-expand-all-btn"
              >
                {expandAll ? '切回暗舱聚焦' : '展开全部模块'}
              </button>
            </div>
          </div>

          <div className="overview__grid">
            <WorkspaceModule
              id="module-intake"
              testId="module-intake"
              title="立项准入核对"
              kicker="合规隔离门禁 · 草稿转激活"
              state={intakeState}
              forceExpanded={expandAll}
              highlighted={highlightedAnchor === 'module-intake'}
              badge={isDraft ? '待激活' : '已激活'}
              badgeTone={isDraft ? 'danger' : 'ok'}
              summary={
                isDraft
                  ? '项目处于草稿隔离态，需补齐 NDA / SOW / 客户负责人 / 合规路径'
                  : `已激活 · 客户负责人 ${intake?.client_dri || '历史项目'} · 合规路径 ${intake?.compliance_path || '已登记'}`
              }
            >
              {actErr && <p className="admin-error">激活失败：{actErr}</p>}
              {actMsg && <p className="admin-ok">{actMsg}</p>}
              {isDraft ? (
                <form className="admin-form" onSubmit={onActivate} data-testid="intake-activate-form">
                  <p className="note">草稿态不可接入客户数据或派发生产任务；补齐四项准入后激活进入发现阶段。</p>
                  <label className="admin-field">
                    <span>NDA 引用 *</span>
                    <input value={ndaRef} onChange={(e) => setNdaRef(e.target.value)} placeholder="如 NDA-2026-001" required />
                  </label>
                  <label className="admin-field">
                    <span>SOW 引用 *</span>
                    <input value={sowRef} onChange={(e) => setSowRef(e.target.value)} placeholder="如 SOW-2026-001" required />
                  </label>
                  <label className="admin-field">
                    <span>客户负责人（DRI）*</span>
                    <input value={clientDri} onChange={(e) => setClientDri(e.target.value)} placeholder="如 zhang@acme.com" required />
                  </label>
                  <label className="admin-field">
                    <span>安全合规路径 *</span>
                    <input value={compliancePath} onChange={(e) => setCompliancePath(e.target.value)} placeholder="如 脱敏离线包+私有化部署" required />
                  </label>
                  <button className="admin-btn admin-btn--primary" type="submit" disabled={actBusy}>
                    {actBusy ? '校验激活中…' : '补齐准入并激活'}
                  </button>
                </form>
              ) : (
                <ul className="packet-list">
                  <li><span>NDA 协议</span><b>{intake?.nda_ref || '未补录（历史项目）'}</b></li>
                  <li><span>SOW 说明书</span><b>{intake?.sow_ref || '—'}</b></li>
                  <li><span>客户负责人</span><b>{intake?.client_dri || '—'}</b></li>
                  <li><span>合规路径</span><b>{intake?.compliance_path || '—'}</b></li>
                </ul>
              )}
            </WorkspaceModule>

            <WorkspaceModule
              id="module-gates"
              testId="module-gates"
              title="门禁与放行状态"
              kicker="以证据为准，不凭演示放行"
              state={gatesState}
              forceExpanded={expandAll}
              highlighted={highlightedAnchor === 'module-gates'}
              badge={deliveryGates?.release_ready ? '放行就绪' : '存在阻塞'}
              badgeTone={deliveryGates?.release_ready ? 'ok' : 'warn'}
              summary={
                deliveryGates?.release_ready
                  ? '三段门禁与放行条件均已通过'
                  : `当前有 ${deliveryGates?.release_blockers?.length ?? 0} 项放行阻塞待清零`
              }
            >
              <div className="gate-strip">
                <div><span>需求契约</span><b>{detail.ard?.status === 'locked' ? '已锁定' : '草稿'}</b></div>
                <div><span>评测证据</span><b>{validEvidence.some((e) => e.kind === 'eval') ? '已关联' : '未验证'}</b></div>
                <div><span>影子运行</span><b>{detail.shadow_summary?.shadow_gate_ready ? '已通过' : validEvidence.some((e) => e.kind === 'shadow') ? '已关联' : '未验证'}</b></div>
                <div><span>客户签字</span><b>{detail.readiness.client_approved ? '已签字' : '等待签字'}</b></div>
              </div>
              <div className="gate-list">
                <GateRow label="Discovery" gate={gates.discovery} metrics={gateMetrics('discovery', gates)} />
                <GateRow label="岗位能力" gate={gates.capability} metrics={gateMetrics('capability', gates)} />
                <GateRow label="交接演练" gate={gates.handover} metrics={gateMetrics('handover', gates)} />
              </div>
              <div className="gate-strip mt-xs">
                <div><span>客户已签认</span><b>{detail.readiness.client_approved ? '是' : '否'}</b></div>
                <div><span>双签无逾期</span><b>{detail.readiness.ready ? '是' : '否'}</b></div>
                <div><span>交付放行</span><b>{deliveryGates?.release_ready ? '就绪' : '阻塞'}</b></div>
                <div><span>生产运营</span><b>{deliveryGates?.operate_ready ? '就绪' : '阻塞'}</b></div>
              </div>
              {deliveryGates && !deliveryGates.operate_ready && (
                <p className="note">
                  门禁阻塞：{deliveryGates.operate_blockers.map((b) => BLOCKER_LABELS[b] ?? b).join('、')}
                </p>
              )}
              {detail.ard_revision_ahead_of_published && (
                <p className="warning">
                  当前需求契约已修订且领先于客户已发布快照：旧快照签认不可自动覆盖新版本，请重新发布客户版本并重新签认。
                </p>
              )}
              {staleEvidence.length > 0 && (
                <p className="warning">
                  有 {staleEvidence.length} 条证据在需求修订后已过时（验收文本或验证方式变更），不再计入覆盖率。
                </p>
              )}
              {detail.readiness.emergency_overdue && (
                <p className="warning">
                  紧急变更复盘逾期（涉及 {overdueIds.length ? overdueIds.join('、') : '—'}）：
                  客户已签认且已放行不撤销；阻止进入运营与下一次发布，请先在「04 发布与签收」登记复盘后恢复。
                </p>
              )}
              {invalid.length > 0 && (
                <p className="warning">变更后有 {invalid.length} 条旧证据已标记失效；必须重新验证，不能直接上线。</p>
              )}
            </WorkspaceModule>

            <WorkspaceModule
              id="module-handover"
              testId="module-handover"
              title="交接准备"
              kicker="确保客户接得住、跑得稳"
              state={handoverState}
              forceExpanded={expandAll}
              highlighted={highlightedAnchor === 'module-handover'}
              badge={GATE_PHASE_TEXT[handoverPhase]}
              badgeTone={handoverPhase === 'ready' ? 'ok' : handoverPhase === 'none' ? 'neutral' : 'danger'}
              summary={`交接恢复演练：${GATE_PHASE_TEXT[handoverPhase]} · 客户签字：${goLiveLabel(detail.readiness.go_live_state)}`}
              action={
                <div className="admin-row__actions">
                  <button className="admin-btn" type="button" onClick={onExportBundle} disabled={bundleBusy}>
                    {bundleBusy ? '导出中…' : '落盘交接包'}
                  </button>
                  <button
                    className="admin-btn admin-btn--primary"
                    type="button"
                    onClick={onDownloadBundleZip}
                    disabled={zipBusy}
                    data-testid="download-handover-zip-btn"
                  >
                    {zipBusy ? '打包下载中…' : '下载 ZIP 归档'}
                  </button>
                </div>
              }
            >
              {bundleErr && <p className="admin-error">导出失败：{bundleErr}</p>}
              {bundleMsg && (
                <p className="admin-ok">
                  {bundleMsg} {bundleSha && <CopyShaChip label="ZIP SHA" sha={bundleSha} />}
                </p>
              )}
              <ul className="checklist">
                <li className={detail.packet ? 'is-ok' : ''}>上线交付包（GoLivePacket）</li>
                <li>
                  运维手册 / 回滚脚本
                  {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : ''}
                </li>
                <li className={detail.readiness.client_approved ? 'is-ok' : ''}>
                  客户 owner 签字（{goLiveLabel(detail.readiness.go_live_state)}）
                </li>
                <li className={gateItemClass(gates.handover)} data-gate-phase={handoverPhase}>
                  交接恢复演练（{GATE_PHASE_TEXT[handoverPhase]}）
                  {handoverPhase === 'none' && '：未开始 / 未生成'}
                  {handoverPhase === 'corrupt' && '：门禁文件损坏'}
                  {handoverPhase === 'blocked' && gates.handover && (
                    <>
                      {gates.handover.missing_actions?.length
                        ? `：缺动作 ${gates.handover.missing_actions.join('、')}`
                        : `：${gates.handover.blocked_reasons.join('、') || '门禁未通过'}`}
                      {typeof gates.handover.evidence_count === 'number'
                        ? ` · ${gates.handover.evidence_count} 条证据`
                        : ''}
                    </>
                  )}
                  {handoverPhase === 'ready' && gates.handover?.latest_version != null &&
                    ` · v${gates.handover.latest_version}`}
                </li>
              </ul>
            </WorkspaceModule>

            <WorkspaceModule
              id="module-evidence-mini"
              testId="module-evidence-mini"
              title="近期证据动态"
              kicker="可追溯证据账链"
              state={uiMode === 'guided' ? 'calm' : evidenceState}
              forceExpanded={effectiveExpandAll}
              highlighted={highlightedAnchor === 'module-evidence-mini'}
              badge={`有效 ${validEvidence.length} · 失效 ${invalid.length}`}
              badgeTone={validEvidence.length > 0 && invalid.length === 0 ? 'ok' : 'warn'}
              summary={`当前有效证据 ${validEvidence.length} 条，已标记失效 ${invalid.length} 条`}
            >
              <div className="stat-line">
                <span>有效证据</span>
                <b>{String(validEvidence.length).padStart(2, '0')}</b>
                <span>已标记失效</span>
                <b className="is-warn">{String(invalid.length).padStart(2, '0')}</b>
              </div>
              <div className="evidence-mini">
                {detail.evidence.slice(0, 4).map((evidence) => (
                  <div
                    className={evidence.invalidated_by || evidence.stale_after_ard_revision ? 'is-invalid' : ''}
                    key={evidence.evidence_id}
                  >
                    <span>
                      {evidence.kind.toUpperCase()}
                      {evidence.stale_after_ard_revision ? ' · 已过时' : ''}
                    </span>
                    <b>{evidence.ref}</b>
                    <small>{evidence.ac_ids.join(' / ')}</small>
                  </div>
                ))}
                {!detail.evidence.length && <p className="note">还没有证据。请先在「03 AI 工位与证据」补齐可核证据。</p>}
              </div>
            </WorkspaceModule>

            <WorkspaceModule
              id="module-manifest"
              testId="module-manifest"
              title="交付物清单（SolutionManifest）"
              kicker="定制层级与回滚基线"
              state={uiMode === 'guided' ? 'calm' : manifestState}
              forceExpanded={effectiveExpandAll}
              highlighted={highlightedAnchor === 'module-manifest'}
              badge={manifest?.status === 'valid' ? `v${manifest.version} · ${manifest.customization_tier}` : manifest?.status === 'corrupt' ? '文件损坏' : '未配置'}
              badgeTone={manifest?.status === 'valid' ? 'ok' : manifest?.status === 'corrupt' ? 'danger' : 'neutral'}
              summary={
                manifest?.status === 'valid'
                  ? `交付版本 v${manifest.version} · 定制层级 ${manifest.customization_tier} · 回滚引用 ${manifest.rollback_ref}`
                  : '尚未声明交付物定制层级与回滚引用'
              }
              action={
                <button
                  className="admin-btn"
                  type="button"
                  onClick={() => {
                    setMErr('')
                    setManifestSheetOpen(true)
                  }}
                  data-testid="open-manifest-sheet-btn"
                >
                  {manifest ? '编辑清单' : '+ 创建清单'}
                </button>
              }
            >
              {mErr && <p className="admin-error">保存失败：{mErr}</p>}
              {mMsg && <p className="admin-ok">{mMsg}</p>}
              {manifest?.status === 'corrupt' && (
                <p className="warning">solution-manifest.json 损坏（已阻断）；请通过右侧抽屉重新保存合法清单。</p>
              )}
              {manifest && manifest.status === 'valid' && (
                <ul className="packet-list">
                  <li><span>交付版本 / 核心版本</span><b>v{manifest.version} / core {manifest.core_version}</b></li>
                  <li><span>定制层级 / 类型</span><b>{manifest.customization_tier} · {manifest.deliverable_kind}</b></li>
                  <li><span>跟随核心升级</span><b>{manifest.upgrade_supported ? '支持（非 Fork）' : '不支持（L3 Fork）'}</b></li>
                  <li><span>回滚引用</span><b>{manifest.rollback_ref}</b></li>
                  <li><span>扩展数量</span><b>{manifest.extensions?.length ?? 0}</b></li>
                </ul>
              )}
              {!manifest && (
                <p className="note">尚未配置交付物清单。建议在进入交付/交接前声明 L0–L3 定制层级与回滚引用。</p>
              )}
            </WorkspaceModule>

            <WorkspaceModule
              id="module-plugin-mount"
              testId="module-plugin-mount"
              title="能力包与工具治理（Plugin Slots）"
              kicker="不可变挂载快照 · 本地隔离锁 · ToolReceipt"
              state={uiMode === 'guided' ? 'calm' : pluginMountState}
              forceExpanded={effectiveExpandAll}
              highlighted={highlightedAnchor === 'module-plugin-mount'}
              badge={
                pluginMount?.status === 'corrupt'
                  ? '快照损坏'
                  : pluginMount?.status === 'active'
                    ? `${pluginMount.plugins.length} 包 · ${pluginMount.requires_local_only ? 'LOCAL ONLY' : '已挂载'}`
                    : '未挂载'
              }
              badgeTone={
                pluginMount?.status === 'corrupt' || pluginMount?.trust_tier === 'untrusted_dev' || toolRunBlocking > 0
                  ? 'danger'
                  : pluginMount?.status === 'active'
                    ? 'ok'
                    : 'neutral'
              }
              summary={
                pluginMount?.status === 'active'
                  ? `已挂载 ${pluginMount.plugins.length} 个能力包（${pluginMount.rubrics_count} 份 Rubric / ${pluginMount.redlines_count} 条红线），ToolReceipt 已验真 ${detail.external_receipts_summary?.verified_tool_run_count ?? 0}/${detail.external_receipts_summary?.tool_run_count ?? 0}`
                  : pluginMount?.status === 'corrupt'
                    ? '插件挂载快照验真失败（已阻断发布）'
                    : '未挂载外部能力包（兼容 v2.1.0 零漂移模式）'
              }
            >
              <PluginMountPanel detail={detail} embedded />
            </WorkspaceModule>
          </div>

          <WorkspaceModule
            id="module-advanced-governance"
            testId="module-advanced-governance"
            title="进阶治理面板"
            kicker="POC 合同 · 影子运行 · 数据机会地图 · 七维记分卡 · 供应商治理"
            state="calm"
            forceExpanded={effectiveExpandAll}
            highlighted={highlightedAnchor === 'module-advanced-governance'}
            summary="按需展开查看 POC 合同、Shadow/Rollout、Data Opportunity Map、七维记分卡与外部供应商治理"
            className="mt-md"
          >
            <div className="overview__grid">
              <PocShadowPanels detail={detail} onChanged={onChanged} />
              <V04DeliveryPanels detail={detail} onChanged={onChanged} />
              <Suspense fallback={<p className="note">正在加载供应商治理面板…</p>}>
                <VendorGovernancePanel detail={detail} onChanged={onChanged} />
              </Suspense>
            </div>
          </WorkspaceModule>
        </>
      )}

      <SlideOverSheet
        open={manifestSheetOpen}
        busy={mBusy}
        title={manifest ? '编辑交付物清单' : '创建交付物清单'}
        kicker="SolutionManifest · 定制边界与回滚基线"
        testId="sheet-solution-manifest"
        width="lg"
        onClose={() => setManifestSheetOpen(false)}
      >
        <form className="admin-form" onSubmit={onSaveManifest} data-testid="manifest-form">
          <label className="admin-field">
            <span>交付物版本（SemVer）*</span>
            <input value={mVersion} onChange={(e) => setMVersion(e.target.value)} placeholder="0.1.0" required />
          </label>
          <label className="admin-field">
            <span>班底核心版本（SemVer）*</span>
            <input value={mCoreVersion} onChange={(e) => setMCoreVersion(e.target.value)} placeholder="0.2.0" required />
          </label>
          <label className="admin-field">
            <span>定制层级</span>
            <select value={mTier} onChange={(e) => setMTier(e.target.value as CustomizationTier)}>
              <option value="L0">L0 配置（推荐）</option>
              <option value="L1">L1 组合</option>
              <option value="L2">L2 扩展（需填扩展项）</option>
              <option value="L3">L3 独立分支（不承诺跟随核心升级）</option>
            </select>
          </label>
          <label className="admin-field">
            <span>交付物类型</span>
            <select value={mKind} onChange={(e) => setMKind(e.target.value as DeliverableKind)}>
              <option value="agent_app">AI 应用（agent_app）</option>
              <option value="workflow">工作流（workflow）</option>
              <option value="integration">系统集成（integration）</option>
              <option value="mini_system">轻量系统（mini_system）</option>
            </select>
          </label>
          <label className="admin-field">
            <span>回滚引用 / Tag *</span>
            <input value={mRollback} onChange={(e) => setMRollback(e.target.value)} placeholder="如 git:v0.1.0 或 scripts/rollback.ps1" required />
          </label>
          <label className="admin-field">
            <span>运维手册（Runbook）引用</span>
            <input value={mRunbook} onChange={(e) => setMRunbook(e.target.value)} placeholder="如 docs/runbook.md" />
          </label>
          <div className="admin-field">
            <div className="row-between">
              <span>扩展清单（保留 repo_ref / test_ref{mTier === 'L2' ? '，L2 至少 1 项' : ''}）</span>
              <button className="admin-btn" type="button" onClick={addExtensionRow}>
                + 新增扩展
              </button>
            </div>
            {mExtensions.map((ext, idx) => (
              <div key={idx} className="ext-row mt-xs">
                <input
                  value={ext.name}
                  onChange={(e) => updateExtensionRow(idx, { name: e.target.value })}
                  placeholder="扩展名"
                  required={mTier === 'L2'}
                />
                <input
                  value={ext.version}
                  onChange={(e) => updateExtensionRow(idx, { version: e.target.value })}
                  placeholder="0.1.0"
                  required={mTier === 'L2'}
                />
                <input
                  value={ext.repo_ref}
                  onChange={(e) => updateExtensionRow(idx, { repo_ref: e.target.value })}
                  placeholder="repo_ref"
                />
                <input
                  value={ext.test_ref}
                  onChange={(e) => updateExtensionRow(idx, { test_ref: e.target.value })}
                  placeholder="test_ref"
                />
                <button className="admin-btn" type="button" onClick={() => removeExtensionRow(idx)}>
                  删
                </button>
              </div>
            ))}
          </div>
          {mErr && <p className="admin-error">保存失败：{mErr}</p>}
          <div className="admin-row__actions">
            <button className="admin-btn admin-btn--primary" type="submit" disabled={mBusy}>
              {mBusy ? '保存中…' : '保存交付物清单'}
            </button>
            <button className="admin-btn" type="button" onClick={() => setManifestSheetOpen(false)}>
              取消
            </button>
          </div>
        </form>
      </SlideOverSheet>

      {toolsDrawerOpen && (
        <Suspense fallback={null}>
          <ReadonlyToolsDrawer
            open={toolsDrawerOpen}
            engagementId={detail.engagement.engagement_id}
            onClose={() => setToolsDrawerOpen(false)}
            onNotify={onNotify}
          />
        </Suspense>
      )}

      {wizardOpen && (
        <Suspense fallback={null}>
          <QuickDeliveryWizard
            open={wizardOpen}
            items={[
              {
                engagement_id: detail.engagement.engagement_id,
                customer: detail.engagement.customer,
                title: detail.engagement.title,
                data_level: detail.engagement.data_level,
              },
            ]}
            defaultEngagementId={detail.engagement.engagement_id}
            onClose={() => setWizardOpen(false)}
            onChanged={onChanged}
            onNotify={onNotify}
          />
        </Suspense>
      )}
    </div>
  )
}
