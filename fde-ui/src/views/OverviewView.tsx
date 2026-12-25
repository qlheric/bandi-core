import { useState } from 'react'
import { activateEngagement, exportHandoverBundle, getHandoverReportHtml, saveSolutionManifest } from '../api'
import { PocShadowPanels } from '../components/PocShadowPanels'
import { V04DeliveryPanels } from '../components/V04DeliveryPanels'
import { VendorGovernancePanel } from '../components/VendorGovernancePanel'
import {
  EMPTY_GATES,
  EmptyState,
  errorText,
  GATE_PHASE_TEXT,
  gateItemClass,
  gateMetrics,
  gatePhase,
  GateRow,
  goLiveLabel,
  Panel,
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

const BLOCKER_LABELS: Record<string, string> = {
  discovery_gate_blocked: 'Discovery 门禁未通过',
  ard_missing: '未建 ARD',
  ard_not_locked: 'ARD 未锁定',
  ac_uncovered: '存在未覆盖 AC',
  ard_revision_ahead_of_published: 'ARD 已修订未重新发布',
  packet_missing: '缺少 GoLivePacket',
  release_unpublished: '未发布客户版本',
  client_signoff_pending: '等待客户双签',
  emergency_post_review_overdue: '紧急变更复盘逾期',
  shadow_gate_unmet: 'ShadowRun 硬门未通过',
  capability_gate_blocked: '岗位能力门禁未通过',
  handover_gate_unmet: '交接恢复演练未通过',
  operate_config_incomplete: 'Operate 监控/回归底线未就位',
  operating_profile_corrupt: '双视角配置文件损坏',
  vendor_governance_corrupt: '供应商治理账本损坏',
  vendor_receipt_corrupt: '外部回执字节完整性篡改或损坏',
  vendor_benchmark_missing: '缺少已登记买方冻结评测基准',
  vendor_submission_missing: '缺少已登记外部供应商提交',
  vendor_verdict_rejected: '外部评测回执触发红线一票否决',
  vendor_admission_pending: '等待独立复核人完成供应商绿灯准入',
}

export function OverviewView({
  detail,
  summary,
  coverage,
  validEvidence,
  onArd,
  onEvidence,
  onChanged,
}: {
  detail: EngagementDetail
  summary: EngagementSummary | null
  coverage: number
  validEvidence: Evidence[]
  onArd: () => void
  onEvidence: () => void
  onChanged?: () => void
}) {
  const openAcs = detail.acceptance.filter((item) => !item.covered)
  const invalid = detail.evidence.filter((item) => item.invalidated_by)
  const staleEvidence = detail.evidence.filter((item) => !item.invalidated_by && item.stale_after_ard_revision)
  const overdueIds = detail.readiness.emergency_post_review_overdue
  const gates: Gates = detail.gates ?? EMPTY_GATES
  const handoverPhase = gatePhase(gates.handover)
  const intake = detail.intake
  const manifest = detail.solution_manifest ?? null
  const isDraft = detail.engagement.stage === 'draft'
  const deliveryGates = detail.delivery_gates
  const activeBlockers = deliveryGates?.release_blockers ?? []

  // D-003 准入激活表单状态
  const [ndaRef, setNdaRef] = useState(intake?.nda_ref ?? '')
  const [sowRef, setSowRef] = useState(intake?.sow_ref ?? '')
  const [clientDri, setClientDri] = useState(intake?.client_dri ?? '')
  const [compliancePath, setCompliancePath] = useState(intake?.compliance_path ?? '')
  const [actBusy, setActBusy] = useState(false)
  const [actErr, setActErr] = useState('')
  const [actMsg, setActMsg] = useState('')

  // D-014 / D-015 SolutionManifest 编辑状态（v0.7 P1-7：保留完整 extensions 数组与 repo_ref/test_ref）
  const [manifestOpen, setManifestOpen] = useState(false)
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

  // v0.2-c 离线交接包导出状态
  const [bundleBusy, setBundleBusy] = useState(false)
  const [bundleErr, setBundleErr] = useState('')
  const [bundleMsg, setBundleMsg] = useState('')
  // v1.3.0 单文件离线 HTML 验收报告导出状态
  const [reportBusy, setReportBusy] = useState(false)
  const [reportErr, setReportErr] = useState('')
  const [reportMsg, setReportMsg] = useState('')
  // v2.0.0 阶段聚焦模式（默认按当前阶段展开必做面板，其余折叠，一键切换展开全部）
  const [focusMode, setFocusMode] = useState(true)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const phaseKey = detail.lifecycle?.internal_phase?.key ?? (isDraft ? 'phase0' : 'phase1')
  const isPhaseFocus = (panel: 'acceptance' | 'evidence' | 'gates' | 'handover' | 'intake' | 'manifest') => {
    if (!focusMode) return true
    if (phaseKey === 'phase0') return panel === 'intake' || panel === 'acceptance'
    if (phaseKey === 'phase1') return panel === 'acceptance' || panel === 'gates' || panel === 'intake'
    if (phaseKey === 'phase2') return panel === 'acceptance' || panel === 'evidence' || panel === 'gates'
    if (phaseKey === 'phase3') return panel === 'gates' || panel === 'handover' || panel === 'manifest'
    return panel === 'gates' || panel === 'handover' || panel === 'manifest'
  }
  const ctxSummary = detail.context_ledger
  const acRunSummary = detail.ac_runs_summary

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
        setReportMsg(`已生成脱敏离线 HTML 验收报告（SHA ${rep.report_sha256.slice(0, 12)}…，零外链）`)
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
        setBundleMsg(
          `离线交接包已导出：${b.filename}（${b.file_count} 文件，SHA ${b.bundle_sha256.slice(0, 12)}，可用 scripts/fde.py handover-verify 离线验真）`,
        )
      })
      .catch((cause: unknown) => setBundleErr(errorText(cause)))
      .finally(() => setBundleBusy(false))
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
        setActMsg('D-003 准入校验通过，已激活进入 Discovery（phase1 签认已入事件账）。')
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
        setMMsg(
          `SolutionManifest v${res.solution_manifest.version} 已保存（${res.solution_manifest.customization_tier}，跟随核心升级：${res.solution_manifest.upgrade_supported ? '支持' : '不支持/L3 Fork'}）。`,
        )
        setManifestOpen(false)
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

  return (
    <div className="overview">
      <section className="command">
        <div className="command__beam" />
        <div className="command__main">
          <span className="command__label">
            NEXT HUMAN DECISION · {detail.lifecycle?.internal_phase?.label ?? detail.engagement.stage.toUpperCase()}
          </span>
          <h2>
            {summary?.next_action === '进入运营复查' && deliveryGates && !deliveryGates.operate_ready
              ? '待补齐交付与运营硬门'
              : (summary?.next_action ?? '补齐项目基线')}
          </h2>
          <p>
            {openAcs.length
              ? `还有 ${openAcs.length} 条 AC 没有可核证据；先补证据，再谈上线。`
              : activeBlockers.length
                ? `当前放行阻塞（${activeBlockers.length} 项）：${activeBlockers.map((b) => BLOCKER_LABELS[b] ?? b).join('、')}。`
                : '所有交付放行硬门已满足；请核对 Operate 监控与复盘状态。'}
          </p>
          <div className="command__actions">
            <button type="button" onClick={onArd}>查看需求契约</button>
            <button type="button" onClick={onEvidence}>检查证据链</button>
            <button type="button" onClick={onDownloadHtmlReport} disabled={reportBusy}>
              {reportBusy ? '生成报告中…' : '导出离线 HTML 报告'}
            </button>
            <button
              type="button"
              onClick={() => {
                setFocusMode((v) => {
                  const next = !v
                  setAdvancedOpen(!next)
                  return next
                })
              }}
            >
              {focusMode ? `阶段聚焦（${phaseKey.toUpperCase()}）· 点此展开全部` : '已展开全部 · 切回阶段聚焦'}
            </button>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.6rem', marginTop: '0.45rem', fontSize: '0.78rem', opacity: 0.9 }}>
            <span>
              上下文台账：事实 <b>{ctxSummary?.active_facts_count ?? 0}</b> · 待确认 <b>{ctxSummary?.open_questions_count ?? 0}</b> · 回查提醒 <b>{ctxSummary?.open_impact_alerts_count ?? 0}</b>
            </span>
            <span>
              AC AI 执行：总 <b>{acRunSummary?.total_count ?? 0}</b> · 待复核 <b>{acRunSummary?.pending_review_count ?? 0}</b> · 已晋升 <b>{acRunSummary?.promoted_count ?? 0}</b>
            </span>
          </div>
          {reportErr && <p className="admin-error" style={{ marginTop: '0.4rem' }}>{reportErr}</p>}
          {reportMsg && <p className="admin-ok" style={{ marginTop: '0.4rem' }}>{reportMsg}</p>}
        </div>
        <div className="command__ring">
          <span>{coverage}%</span>
          <small>AC READY</small>
        </div>
      </section>

      <div className="overview__grid">
        {isPhaseFocus('acceptance') && (
        <Panel title="ACCEPTANCE READINESS" kicker="CONTRACT / AC">
          <div className="ac-list">
            {detail.acceptance.map((ac) => (
              <div className={`ac ${ac.covered ? 'is-covered' : ''}`} key={ac.ac_id}>
                <span className="ac__id">{ac.ac_id}</span>
                <div>
                  <b>{ac.statement}</b>
                  <small>{ac.verification}</small>
                </div>
                <span className={`ac__state ${ac.covered ? 'ok' : 'gap'}`}>
                  {ac.covered ? 'EVIDENCED' : 'GAP'}
                </span>
              </div>
            ))}
            {!detail.acceptance.length && (
              <EmptyState title="AC 还没锁定" body="先完成 ARD 的验收标准，否则不能正式构建。" />
            )}
          </div>
        </Panel>
        )}

        {isPhaseFocus('evidence') && (
        <Panel title="EVIDENCE BUS" kicker="CHAIN OF CUSTODY">
          <div className="stat-line">
            <span>VALID</span>
            <b>{String(validEvidence.length).padStart(2, '0')}</b>
            <span>INVALIDATED</span>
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
                  {evidence.stale_after_ard_revision ? ' · STALE' : ''}
                </span>
                <b>{evidence.ref}</b>
                <small>{evidence.ac_ids.join(' / ')}</small>
              </div>
            ))}
            {!detail.evidence.length && <p className="note">还没有证据。先跑门禁/eval，再把引用挂到 AC。</p>}
          </div>
        </Panel>
        )}

        {isPhaseFocus('gates') && (
        <Panel title="GATE / SHADOW" kicker="PROOF, NOT DEMO">
          <div className="gate-strip">
            <div><span>ARD</span><b>{detail.ard?.status === 'locked' ? 'LOCKED' : 'DRAFT'}</b></div>
            <div><span>EVAL</span><b>{validEvidence.some((e) => e.kind === 'eval') ? '已关联' : '未验证'}</b></div>
            <div><span>SHADOW</span><b>{detail.shadow_summary?.shadow_gate_ready ? 'READY' : validEvidence.some((e) => e.kind === 'shadow') ? '已关联' : '未验证'}</b></div>
            <div><span>SIGN-OFF</span><b>{detail.readiness.client_approved ? 'SIGNED' : 'WAITING'}</b></div>
          </div>
          <div className="gate-list">
            <GateRow label="Discovery" gate={gates.discovery} metrics={gateMetrics('discovery', gates)} />
            <GateRow label="岗位能力" gate={gates.capability} metrics={gateMetrics('capability', gates)} />
            <GateRow label="交接演练" gate={gates.handover} metrics={gateMetrics('handover', gates)} />
          </div>
          <div className="gate-strip" style={{ marginTop: '0.5rem' }}>
            <div><span>客户已签认</span><b>{detail.readiness.client_approved ? 'YES' : 'NO'}</b></div>
            <div><span>Portal 双签无逾期</span><b>{detail.readiness.ready ? 'YES' : 'NO'}</b></div>
            <div><span>交付放行就绪</span><b>{deliveryGates?.release_ready ? 'READY' : 'BLOCKED'}</b></div>
            <div><span>生产运营就绪</span><b>{deliveryGates?.operate_ready ? 'READY' : 'BLOCKED'}</b></div>
          </div>
          {deliveryGates && !deliveryGates.operate_ready && (
            <p className="note">
              门禁阻塞：{deliveryGates.operate_blockers.map((b) => BLOCKER_LABELS[b] ?? b).join('、')}
            </p>
          )}
          {detail.ard_revision_ahead_of_published && (
            <p className="warning">
              当前 ARD 已修订且领先于客户已发布快照：旧快照签认不可自动覆盖新版本，请重新发布客户版本并重新签认。
            </p>
          )}
          {staleEvidence.length > 0 && (
            <p className="warning">
              有 {staleEvidence.length} 条证据在 ARD 修订后已过时（AC 文本或验证方式变更），不再计入覆盖率。
            </p>
          )}
          {detail.readiness.emergency_overdue && (
            <p className="warning">
              紧急变更复盘逾期（涉及 {overdueIds.length ? overdueIds.join('、') : '—'}）：
              客户已签认且已放行不撤销；阻止进入 Operate 与下一次 release publish，
              请先用 cr post-review 登记复盘后恢复。
            </p>
          )}
          {invalid.length > 0 && (
            <p className="warning">变更后有 {invalid.length} 条旧证据失效；必须重新验证，不能直接上线。</p>
          )}
        </Panel>
        )}

        {isPhaseFocus('handover') && (
        <Panel title="HANDOVER" kicker="CUSTOMER CAN RUN IT" action={
            <button className="admin-btn" type="button" onClick={onExportBundle} disabled={bundleBusy}>
              {bundleBusy ? '导出中…' : '导出交接包'}
            </button>
          }
        >
          {bundleErr && <p className="admin-error">导出失败：{bundleErr}</p>}
          {bundleMsg && <p className="admin-ok">{bundleMsg}</p>}
          <ul className="checklist">
            <li className={detail.packet ? 'is-ok' : ''}>GoLivePacket</li>
            <li>
              Runbook / 回滚
              {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : ''}
            </li>
            <li className={detail.readiness.client_approved ? 'is-ok' : ''}>
              客户 owner 签字（{goLiveLabel(detail.readiness.go_live_state)}）
            </li>
            <li className={gateItemClass(gates.handover)}>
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
        </Panel>
        )}

        {isPhaseFocus('intake') && (
        <Panel
          title="INTAKE GATE"
          kicker="D-003 DRAFT → ACTIVE"
          action={<span className={`status-chip status-chip--${isDraft ? 'draft' : 'locked'}`}>{isDraft ? 'DRAFT' : 'ACTIVE'}</span>}
        >
          {actErr && <p className="admin-error">激活失败：{actErr}</p>}
          {actMsg && <p className="admin-ok">{actMsg}</p>}
          {isDraft ? (
            <form className="admin-form" onSubmit={onActivate}>
              <p className="note">Draft 态不可接客户数据或派发生产任务；补齐四项准入后激活进入 Discovery。</p>
              <label className="admin-field">
                <span>NDA 引用 *</span>
                <input value={ndaRef} onChange={(e) => setNdaRef(e.target.value)} placeholder="如 NDA-2026-001" required />
              </label>
              <label className="admin-field">
                <span>SOW 引用 *</span>
                <input value={sowRef} onChange={(e) => setSowRef(e.target.value)} placeholder="如 SOW-2026-001" required />
              </label>
              <label className="admin-field">
                <span>客户 DRI *</span>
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
              <li><span>NDA</span><b>{intake?.nda_ref || '未补录（历史项目）'}</b></li>
              <li><span>SOW</span><b>{intake?.sow_ref || '—'}</b></li>
              <li><span>客户 DRI</span><b>{intake?.client_dri || '—'}</b></li>
              <li><span>合规路径</span><b>{intake?.compliance_path || '—'}</b></li>
            </ul>
          )}
        </Panel>
        )}

        {isPhaseFocus('manifest') && (
        <Panel
          title="SOLUTION MANIFEST"
          kicker="D-014 / D-015 / D-038"
          action={
            <button
              className="admin-btn"
              type="button"
              onClick={() => {
                setMErr('')
                setManifestOpen((v) => !v)
              }}
            >
              {manifestOpen ? '收起' : manifest ? '编辑清单' : '+ 创建清单'}
            </button>
          }
        >
          {mErr && <p className="admin-error">保存失败：{mErr}</p>}
          {mMsg && <p className="admin-ok">{mMsg}</p>}
          {manifest?.status === 'corrupt' && (
            <p className="warning">solution-manifest.json 损坏（fail-closed）；请重新保存合法清单。</p>
          )}
          {manifest && manifest.status === 'valid' && !manifestOpen && (
            <ul className="packet-list">
              <li><span>交付版本 / Core</span><b>v{manifest.version} / core {manifest.core_version}</b></li>
              <li><span>定制层级 / 类型</span><b>{manifest.customization_tier} · {manifest.deliverable_kind}</b></li>
              <li><span>核心升级支持</span><b>{manifest.upgrade_supported ? '支持（非 Fork）' : '不支持（L3 Fork）'}</b></li>
              <li><span>回滚引用</span><b>{manifest.rollback_ref}</b></li>
              <li><span>扩展数量</span><b>{manifest.extensions?.length ?? 0}</b></li>
            </ul>
          )}
          {!manifest && !manifestOpen && (
            <p className="note">尚未配置 SolutionManifest。建议在进入交付/交接前声明 L0–L3 定制层级与回滚引用。</p>
          )}
          {manifestOpen && (
            <form className="admin-form" onSubmit={onSaveManifest}>
              <label className="admin-field">
                <span>交付物版本（SemVer）*</span>
                <input value={mVersion} onChange={(e) => setMVersion(e.target.value)} placeholder="0.1.0" required />
              </label>
              <label className="admin-field">
                <span>班底核心版本（SemVer）*</span>
                <input value={mCoreVersion} onChange={(e) => setMCoreVersion(e.target.value)} placeholder="0.2.0" required />
              </label>
              <label className="admin-field">
                <span>定制层级（D-014）</span>
                <select value={mTier} onChange={(e) => setMTier(e.target.value as CustomizationTier)}>
                  <option value="L0">L0 配置（推荐）</option>
                  <option value="L1">L1 组合</option>
                  <option value="L2">L2 扩展（需填扩展项）</option>
                  <option value="L3">L3 Fork（不承诺跟随核心升级）</option>
                </select>
              </label>
              <label className="admin-field">
                <span>交付物类型（D-016）</span>
                <select value={mKind} onChange={(e) => setMKind(e.target.value as DeliverableKind)}>
                  <option value="agent_app">agent_app</option>
                  <option value="workflow">workflow</option>
                  <option value="integration">integration</option>
                  <option value="mini_system">mini_system</option>
                </select>
              </label>
              <label className="admin-field">
                <span>回滚引用 / Tag *</span>
                <input value={mRollback} onChange={(e) => setMRollback(e.target.value)} placeholder="如 git:v0.1.0 或 scripts/rollback.ps1" required />
              </label>
              <label className="admin-field">
                <span>Runbook 引用</span>
                <input value={mRunbook} onChange={(e) => setMRunbook(e.target.value)} placeholder="如 docs/runbook.md" />
              </label>
              <div className="admin-field">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span>扩展清单（保留全部扩展与 repo_ref / test_ref{mTier === 'L2' ? '，L2 至少 1 项' : ''}）</span>
                  <button className="admin-btn" type="button" onClick={addExtensionRow}>
                    + 新增扩展
                  </button>
                </div>
                {mExtensions.map((ext, idx) => (
                  <div key={idx} style={{ display: 'grid', gridTemplateColumns: '1fr 5rem 1fr 1fr auto', gap: '0.35rem', marginTop: '0.3rem' }}>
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
              <button className="admin-btn admin-btn--primary" type="submit" disabled={mBusy}>
                {mBusy ? '保存中…' : '保存 SolutionManifest'}
              </button>
            </form>
          )}
        </Panel>
        )}
      </div>

      <details
        open={advancedOpen}
        onToggle={(ev) => setAdvancedOpen((ev.currentTarget as HTMLDetailsElement).open)}
        style={{ marginTop: '1rem' }}
      >
        <summary style={{ cursor: 'pointer', fontSize: '0.85rem', fontWeight: 600, opacity: 0.85, marginBottom: '0.75rem' }}>
          进阶治理面板（POC Contract · Shadow/Rollout · Data Opportunity · Scorecard &amp; Operate · 供应商治理 · 点击展开/折叠）
        </summary>
        <div className="overview__grid">
          <PocShadowPanels detail={detail} onChanged={onChanged} />
          <V04DeliveryPanels detail={detail} onChanged={onChanged} />
          <VendorGovernancePanel detail={detail} onChanged={onChanged} />
        </div>
      </details>
    </div>
  )
}
