import { lazy, Suspense, useEffect, useState } from 'react'
import type React from 'react'
import {
  invalidateEvidence,
  promoteTaskToEvidence,
  recordEvidence,
  recordEvidenceFromEvalRun,
  runEngagementPatrol,
  upsertPacket,
} from '../api'
import { ActionConfirmModal, useConfirmDialog } from '../components/ActionConfirmModal'
import { AcWorkerPanel } from '../components/AcWorkerPanel'

const GovernanceExtrasPanel = lazy(() =>
  import('../components/GovernanceExtrasPanel').then((mod) => ({ default: mod.GovernanceExtrasPanel })),
)
const HarnessStudioPanel = lazy(() =>
  import('../components/HarnessStudioPanel').then((mod) => ({ default: mod.HarnessStudioPanel })),
)
import {
  effectivePacketStatus,
  EmptyState,
  errorText,
  goLiveLabel,
  Panel,
} from '../components/shared'
import { SlideOverSheet } from '../components/SlideOverSheet'
import { SubtabBar } from '../components/SubtabBar'
import type { EngagementDetail } from '../types'

const PACKET_STATUS_ZH: Record<string, string> = {
  missing: '未生成',
  draft: '草稿',
  ready: '已就绪待发布',
  signed: '客户已双签',
}

export function EvidenceView({
  detail,
  uiMode = 'guided',
  initialAcId,
  initialInstruction,
  highlightedAnchor = '',
  onChanged,
  onNotify,
}: {
  detail: EngagementDetail
  uiMode?: 'guided' | 'expert'
  initialAcId?: string
  initialInstruction?: string
  highlightedAnchor?: string
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [evTab, setEvTab] = useState<'studio' | 'deliverables' | 'advanced'>(() => {
    if (highlightedAnchor === 'module-evidence-chain' || highlightedAnchor === 'module-golive-packet') {
      return 'deliverables'
    }
    if (highlightedAnchor === 'module-ac-worker' && uiMode === 'expert') {
      return 'advanced'
    }
    return 'studio'
  })

  useEffect(() => {
    if (highlightedAnchor === 'module-evidence-chain' || highlightedAnchor === 'module-golive-packet') {
      setEvTab('deliverables')
    } else if (highlightedAnchor === 'module-ac-worker' && uiMode === 'expert') {
      setEvTab('advanced')
    } else if (highlightedAnchor === 'module-ac-worker') {
      setEvTab('studio')
    }
  }, [highlightedAnchor, uiMode])
  const [promoteBusy, setPromoteBusy] = useState('')
  const [promoteErr, setPromoteErr] = useState('')
  const [promoteMsg, setPromoteMsg] = useState('')

  // 登记内部证据右抽屉状态（UX③：支持点选未覆盖 AC 芯片）
  const [showAddEv, setShowAddEv] = useState(false)
  const [evId, setEvId] = useState('')
  const [evKind, setEvKind] = useState('eval')
  const uncoveredAcs = detail.acceptance.filter((a) => !a.covered)
  const [selectedAcIds, setSelectedAcIds] = useState<string[]>(() =>
    uncoveredAcs.length ? [uncoveredAcs[0].ac_id] : detail.acceptance[0] ? [detail.acceptance[0].ac_id] : [],
  )
  const [evAcText, setEvAcText] = useState(() =>
    uncoveredAcs.length ? uncoveredAcs[0].ac_id : (detail.acceptance[0]?.ac_id ?? ''),
  )
  const [evRef, setEvRef] = useState('')
  const [evSha, setEvSha] = useState('')
  const [evBusy, setEvBusy] = useState(false)
  const [evErr, setEvErr] = useState('')
  const [evMsg, setEvMsg] = useState('')

  // 标记失效状态
  const [invBusy, setInvBusy] = useState('')
  const { promptAction, modalProps } = useConfirmDialog()
  const acTotal = detail.acceptance.length
  const acCovered = detail.acceptance.filter((a) => a.covered).length
  const acPct = acTotal > 0 ? Math.round((acCovered / acTotal) * 100) : 0

  // 上线交付包右抽屉状态
  const [showPacketForm, setShowPacketForm] = useState(false)
  const packet = detail.packet
  const readiness = detail.readiness
  const effective = effectivePacketStatus(packet?.status, readiness)
  const validEvidence = detail.evidence.filter((e) => !e.invalidated_by && !e.stale_after_ard_revision)
  const linkedTasks = detail.linked_tasks ?? []
  const [selectedEvIds, setSelectedEvIds] = useState<string[]>(() =>
    packet?.evidence_ids?.length
      ? packet.evidence_ids
      : validEvidence.map((e) => e.evidence_id),
  )
  const [pktStatus, setPktStatus] = useState<'draft' | 'ready'>(
    packet?.status === 'draft' ? 'draft' : 'ready',
  )
  const [pktBusy, setPktBusy] = useState(false)
  const [pktErr, setPktErr] = useState('')
  const [pktMsg, setPktMsg] = useState('')

  // 自动回归巡检
  const [patrolBusy, setPatrolBusy] = useState(false)
  const [patrolErr, setPatrolErr] = useState('')
  const [patrolMsg, setPatrolMsg] = useState('')

  // 凭已验真 EvalRun 独立补登记内部 AC 证据
  const [evalEvAcText, setEvalEvAcText] = useState(detail.acceptance[0]?.ac_id ?? '')
  const [evalEvBusy, setEvalEvBusy] = useState(false)
  const [evalEvErr, setEvalEvErr] = useState('')
  const [evalEvMsg, setEvalEvMsg] = useState('')

  const toggleAcChip = (acId: string) => {
    setSelectedAcIds((prev) => {
      const next = prev.includes(acId) ? prev.filter((id) => id !== acId) : [...prev, acId]
      setEvAcText(next.join(', '))
      return next
    })
  }

  const onAcTextChange = (val: string) => {
    setEvAcText(val)
    const parsed = val
      .split(/[,\s/]+/)
      .map((s) => s.trim())
      .filter(Boolean)
    setSelectedAcIds(parsed)
  }

  const onRecordEvalEvidence = (runId: string) => {
    if (evalEvBusy) return
    const acIds = evalEvAcText
      .split(/[,\s/]+/)
      .map((item) => item.trim())
      .filter(Boolean)
    if (!acIds.length) {
      setEvalEvErr('请填写至少 1 个验收标准编号')
      return
    }
    setEvalEvBusy(true)
    setEvalEvErr('')
    setEvalEvMsg('')
    recordEvidenceFromEvalRun(detail.engagement.engagement_id, runId, acIds)
      .then((res) => {
        const text = `已凭评测批次 ${runId} 补登记内部证据 ${res.evidence.evidence_id}（仅内部可见）`
        setEvalEvMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setEvalEvErr(errorText(cause)))
      .finally(() => setEvalEvBusy(false))
  }

  const onRunPatrol = () => {
    if (patrolBusy) return
    setPatrolBusy(true)
    setPatrolErr('')
    setPatrolMsg('')
    runEngagementPatrol(detail.engagement.engagement_id)
      .then((res) => {
        const pr = res.patrol_run
        const text = `巡检 ${pr.patrol_id} 完成：${pr.status === 'healthy' ? '健康' : '检出告警'}（通过率 ${(pr.pass_rate * 100).toFixed(1)}%，产物指纹 ${pr.artifact_sha256.slice(0, 12)}…）`
        setPatrolMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setPatrolErr(errorText(cause)))
      .finally(() => setPatrolBusy(false))
  }

  const onPromoteTask = (taskId: string) => {
    if (promoteBusy) return
    setPromoteBusy(taskId)
    setPromoteErr('')
    setPromoteMsg('')
    promoteTaskToEvidence(detail.engagement.engagement_id, taskId)
      .then((res) => {
        const text = `已将任务 ${taskId} 转为内部证据 ${res.evidence.evidence_id}（仅内部可见，不自动发布）`
        setPromoteMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setPromoteErr(errorText(cause)))
      .finally(() => setPromoteBusy(''))
  }

  const onAddEvidence = (event: React.FormEvent) => {
    event.preventDefault()
    if (evBusy) return
    const acIds = evAcText
      .split(/[,\s/]+/)
      .map((item) => item.trim())
      .filter(Boolean)
    setEvBusy(true)
    setEvErr('')
    setEvMsg('')
    recordEvidence(detail.engagement.engagement_id, {
      evidence_id: evId.trim(),
      ac_ids: acIds,
      kind: evKind.trim(),
      ref: evRef.trim(),
      sha256: evSha.trim() || undefined,
    })
      .then((res) => {
        const text = `已登记内部证据 ${res.evidence.evidence_id}（默认仅内部可见，已写入事件账）。`
        setEvMsg(text)
        onNotify?.('ok', text)
        setEvId('')
        setEvRef('')
        setEvSha('')
        setShowAddEv(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setEvErr(errorText(cause)))
      .finally(() => setEvBusy(false))
  }

  const onInvalidate = async (evidenceId: string) => {
    if (invBusy) return
    const reason = await promptAction({
      kicker: '审计不可删除 · 标记失效',
      title: `标记失效（原记录保留，可追溯）· ${evidenceId}`,
      description: '依据审计不可删除原则，本操作仅将证据标记为失效并完整保留原记录，历史账链可追溯。',
      inputLabel: '失效原因',
      inputPlaceholder: '如 需求范围变更 / 已被新评测结果替代',
      defaultValue: 'scope_changed',
      confirmLabel: '确认标记失效',
      tone: 'danger',
    })
    if (reason === null) return
    setInvBusy(evidenceId)
    setEvErr('')
    setEvMsg('')
    invalidateEvidence(detail.engagement.engagement_id, evidenceId, {
      reason: reason.trim() || 'invalidated',
    })
      .then(() => {
        const text = `证据 ${evidenceId} 已标记失效（原记录保留，可追溯）。`
        setEvMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setEvErr(errorText(cause)))
      .finally(() => setInvBusy(''))
  }

  const togglePacketEv = (evidenceId: string) => {
    setSelectedEvIds((prev) =>
      prev.includes(evidenceId) ? prev.filter((id) => id !== evidenceId) : [...prev, evidenceId],
    )
  }

  const onSavePacket = (event: React.FormEvent) => {
    event.preventDefault()
    if (pktBusy) return
    setPktBusy(true)
    setPktErr('')
    setPktMsg('')
    upsertPacket(detail.engagement.engagement_id, selectedEvIds, pktStatus)
      .then((res) => {
        const text = `上线交付包已保存（状态=${res.packet.status}，包含 ${res.packet.evidence_ids.length} 条有效证据）。`
        setPktMsg(text)
        onNotify?.('ok', text)
        setShowPacketForm(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setPktErr(errorText(cause)))
      .finally(() => setPktBusy(false))
  }

  return (
    <div className="evidence-grid" data-testid="view-evidence" data-ui-mode={uiMode}>
      <ActionConfirmModal {...modalProps} />

      <div className="panel-span-full">
        <SubtabBar
          ariaLabel="AI 工位与证据分段导航"
          testId="evidence-subtabs"
          active={evTab}
          onChange={setEvTab}
          items={[
            {
              key: 'studio',
              label: 'AI 工作室',
              badge: detail.ac_runs_summary?.pending_review_count
                ? `待复核 ${detail.ac_runs_summary.pending_review_count}`
                : '主工位',
            },
            {
              key: 'deliverables',
              label: '交付成果与证据',
              badge: `${validEvidence.length} 有效`,
            },
            {
              key: 'advanced',
              label: '高级评测与旧版工位',
              badge: linkedTasks.length ? `${linkedTasks.length} 任务` : '运维工具',
            },
          ]}
        />
      </div>

      {evTab === 'studio' && (
        <div id="module-harness-studio" className="panel-span-full">
          <Suspense fallback={<div className="panel" style={{ minHeight: 220 }}><p className="note">正在准备班底 Harness 执行工位…</p></div>}>
            <HarnessStudioPanel
              key={detail.engagement.engagement_id}
              detail={detail}
              initialAcId={initialAcId}
              initialGoal={initialInstruction}
              onChanged={onChanged}
              onNotify={onNotify}
            />
          </Suspense>
        </div>
      )}

      <SlideOverSheet
        open={showAddEv}
        busy={evBusy}
        title="登记内部验收证据"
        kicker="默认仅内部可见 · 写入不可篡改事件账"
        subtitle="点击下方验收标准芯片即可快速关联，无需手敲编号。"
        testId="sheet-add-evidence"
        width="md"
        onClose={() => setShowAddEv(false)}
      >
        <form className="admin-form" onSubmit={onAddEvidence} data-testid="add-evidence-form">
          <p className="note">新登记证据默认仅内部可见，不会自动暴露给客户门户；需在「04 发布与签收」显式切为客户可见并发布。</p>
          <label className="admin-field">
            <span>证据编号 *</span>
            <input value={evId} onChange={(e) => setEvId(e.target.value)} placeholder="如 ev-eval-01" required />
          </label>
          <label className="admin-field">
            <span>证据类型 *</span>
            <select value={evKind} onChange={(e) => setEvKind(e.target.value)}>
              <option value="eval">评测结果（eval）</option>
              <option value="gate">门禁核查（gate）</option>
              <option value="shadow">影子运行（shadow）</option>
              <option value="runbook">运维手册（runbook）</option>
              <option value="training">培训记录（training）</option>
              <option value="report">独立报告（report）</option>
            </select>
          </label>
          {detail.acceptance.length > 0 && (
            <div className="admin-field">
              <span>快速点选关联验收标准（优先展示缺证据项）</span>
              <div className="chip-picker" data-testid="evidence-ac-chips">
                {[...uncoveredAcs, ...detail.acceptance.filter((a) => a.covered)].map((ac) => {
                  const active = selectedAcIds.includes(ac.ac_id)
                  return (
                    <button
                      key={ac.ac_id}
                      type="button"
                      className={`ac-chip ${active ? 'is-selected' : ''} ${ac.covered ? 'is-covered' : 'is-gap'}`}
                      onClick={() => toggleAcChip(ac.ac_id)}
                      title={ac.statement}
                    >
                      {active ? '✓ ' : '+ '}
                      {ac.ac_id}（{ac.covered ? '有证据' : '缺证据'}）
                    </button>
                  )
                })}
              </div>
            </div>
          )}
          <label className="admin-field">
            <span>关联验收标准编号（逗号分隔）*</span>
            <input value={evAcText} onChange={(e) => onAcTextChange(e.target.value)} placeholder="如 AC-1, AC-2" required />
          </label>
          <label className="admin-field">
            <span>可核证据引用（路径或报告标识）*</span>
            <input value={evRef} onChange={(e) => setEvRef(e.target.value)} placeholder="如 reports/eval-01.md" required />
          </label>
          <label className="admin-field">
            <span>产物 SHA-256 指纹（可选）</span>
            <input value={evSha} onChange={(e) => setEvSha(e.target.value)} placeholder="64 位摘要（可选）" />
          </label>
          {evErr && <p className="admin-error">登记失败：{evErr}</p>}
          <div className="admin-row__actions">
            <button className="admin-btn admin-btn--primary" type="submit" disabled={evBusy}>
              {evBusy ? '登记中…' : '保存内部证据'}
            </button>
            <button className="admin-btn" type="button" onClick={() => setShowAddEv(false)}>
              取消
            </button>
          </div>
        </form>
      </SlideOverSheet>

      <SlideOverSheet
        open={showPacketForm}
        busy={pktBusy}
        title={packet ? '更新上线交付包' : '组装上线交付包'}
        kicker="GoLivePacket · 客户最终签认仍在客户门户完成"
        testId="sheet-golive-packet"
        width="md"
        onClose={() => setShowPacketForm(false)}
      >
        <form className="admin-form" onSubmit={onSavePacket} data-testid="golive-packet-form">
          <p className="note">FDE 仅可设置草稿或就绪态；客户最终签认权威仍在客户门户双签。</p>
          <div className="admin-field">
            <span>选择纳入的有效证据</span>
            {validEvidence.length ? (
              validEvidence.map((e) => (
                <label key={e.evidence_id} className="inline-check">
                  <input
                    type="checkbox"
                    checked={selectedEvIds.includes(e.evidence_id)}
                    onChange={() => togglePacketEv(e.evidence_id)}
                  />
                  <code>{e.evidence_id}</code>
                  <small>{e.kind} · {e.ac_ids.join('/')}</small>
                </label>
              ))
            ) : (
              <p className="note">尚无有效证据（设为就绪态至少需纳入 1 条）。</p>
            )}
          </div>
          <label className="admin-field">
            <span>交付包准备状态</span>
            <select value={pktStatus} onChange={(e) => setPktStatus(e.target.value as 'draft' | 'ready')}>
              <option value="draft">草稿（draft）</option>
              <option value="ready">已备齐待发（ready）</option>
            </select>
          </label>
          {pktErr && <p className="admin-error">保存上线包失败：{pktErr}</p>}
          <div className="admin-row__actions">
            <button className="admin-btn admin-btn--primary" type="submit" disabled={pktBusy}>
              {pktBusy ? '保存中…' : '保存上线交付包'}
            </button>
            <button className="admin-btn" type="button" onClick={() => setShowPacketForm(false)}>
              取消
            </button>
          </div>
        </form>
      </SlideOverSheet>

      {evTab === 'deliverables' && (
        <>
          <Panel
            id="module-evidence-chain"
            testId="module-evidence-chain"
            title="证据链账本"
            kicker={`共 ${detail.evidence.length} 条产物 · 验收覆盖 ${acCovered}/${acTotal} (${acPct}%)`}
            className={highlightedAnchor === 'module-evidence-chain' ? 'anchor-highlight' : ''}
            action={
              <div className="admin-row__actions">
                <span className={`pill ${acTotal > 0 && acCovered === acTotal ? 'pill--ok' : 'pill--warn'}`}>
                  验收覆盖 {acCovered}/{acTotal} ({acPct}%)
                </span>
                <button
                  className="admin-btn admin-btn--primary"
                  type="button"
                  onClick={() => {
                    setEvErr('')
                    setShowAddEv(true)
                  }}
                  data-testid="open-add-evidence-btn"
                >
                  + 登记内部证据
                </button>
              </div>
            }
          >
            {evErr && <p className="admin-error">操作失败：{evErr}</p>}
            {evMsg && <p className="admin-ok">{evMsg}</p>}
            {detail.evidence.length ? (
              <div className="timeline">
                {detail.evidence.map((item) => (
                  <article className={`timeline__item ${item.invalidated_by ? 'is-invalid' : ''}`} key={item.evidence_id}>
                    <span className="timeline__node" />
                    <div>
                      <header>
                        <b>{item.kind.toUpperCase()}</b>
                        <code>{item.evidence_id}</code>
                        {item.invalidated_by ? (
                          <span className="chip chip--red">已标记失效</span>
                        ) : (
                          <button
                            className="admin-btn"
                            type="button"
                            disabled={invBusy === item.evidence_id}
                            onClick={() => void onInvalidate(item.evidence_id)}
                            data-testid={`invalidate-ev-${item.evidence_id}`}
                          >
                            {invBusy === item.evidence_id ? '处理中…' : '标记失效'}
                          </button>
                        )}
                      </header>
                      <p>{item.ref}</p>
                      <footer>
                        <span>验收标准 {item.ac_ids.join(' / ')}</span>
                        <span title={item.sha256 || '未提供指纹'}>
                          {item.sha256 ? `产物指纹 ${item.sha256.slice(0, 12)}…` : '未提供指纹'}
                        </span>
                      </footer>
                    </div>
                  </article>
                ))}
              </div>
            ) : (
              <EmptyState title="证据链为空" body="请先在「AI 工作室」派发任务，或点击右上角「+ 登记内部证据」。" />
            )}
          </Panel>

          <div className="evidence-side">
            <Panel
              id="module-golive-packet"
              testId="module-golive-packet"
              title="上线交付包"
              kicker="发布前封装 · 双签权威在门户"
              className={highlightedAnchor === 'module-golive-packet' ? 'anchor-highlight' : ''}
              action={
                <button
                  className="admin-btn"
                  type="button"
                  onClick={() => {
                    setPktErr('')
                    setSelectedEvIds(
                      packet?.evidence_ids?.length
                        ? packet.evidence_ids
                        : validEvidence.map((e) => e.evidence_id),
                    )
                    setShowPacketForm(true)
                  }}
                  data-testid="open-packet-sheet-btn"
                >
                  {packet ? '更新上线包' : '+ 组装上线包'}
                </button>
              }
            >
              {pktMsg && <p className="admin-ok">{pktMsg}</p>}
              {packet ? (
                <>
                  <div className={`packet-status packet-status--${effective}`}>
                    {PACKET_STATUS_ZH[effective] ?? effective}
                  </div>
                  <ul className="packet-list">
                    <li><span>纳入证据</span><b>{packet.evidence_ids.length} 条</b></li>
                    <li><span>客户验收批准</span><b>{readiness.ac_approved}/{readiness.ac_total}</b></li>
                    <li><span>客户上线双签</span><b>{goLiveLabel(readiness.go_live_state)}</b></li>
                    <li><span>准备状态</span><b>{effective === 'draft' ? '草稿' : '已就绪'}</b></li>
                  </ul>
                </>
              ) : (
                <EmptyState title="尚未生成上线交付包" body="验收证据补齐后，点击右上角「+ 组装上线包」。" />
              )}
            </Panel>
          </div>
        </>
      )}

      {evTab === 'advanced' && (
        <>
          <div
            id="module-ac-worker"
            className={`panel-span-full ${highlightedAnchor === 'module-ac-worker' ? 'anchor-highlight' : ''}`}
          >
            <AcWorkerPanel
              key={detail.engagement.engagement_id}
              detail={detail}
              initialAcId={initialAcId}
              initialInstruction={initialInstruction}
              onChanged={onChanged}
              onNotify={onNotify}
            />
          </div>

          <div className="evidence-side panel-span-full">
            <Panel title="关联执行任务" kicker="班底任务回溯">
              {promoteErr && <p className="admin-error">转证据失败：{promoteErr}</p>}
              {promoteMsg && <p className="admin-ok">{promoteMsg}</p>}
              {linkedTasks.length > 0 ? (
                <div className="admin-table">
                  {linkedTasks.map((task) => {
                    const promotable = (task.status === 'done' || task.status === 'verified') && task.ac_ids.length > 0
                    return (
                      <div className="admin-row" key={task.task_id}>
                        <div className="admin-row__main">
                          <b>{task.title || task.task_id}</b>
                          <small>
                            状态 {task.status} · 验收标准 {task.ac_ids.join(' / ') || '未绑定'}
                            {task.artifact_hash ? ` · 产物指纹 ${task.artifact_hash.slice(0, 12)}…` : ''}
                          </small>
                          <code>{task.task_id}</code>
                        </div>
                        <button
                          className="admin-btn"
                          type="button"
                          disabled={!promotable || promoteBusy === task.task_id}
                          onClick={() => onPromoteTask(task.task_id)}
                        >
                          {promoteBusy === task.task_id ? '转换中…' : '转为证据'}
                        </button>
                      </div>
                    )
                  })}
                </div>
              ) : (
                <p className="note">尚无绑定到该项目的班底执行任务。</p>
              )}
            </Panel>

            <Panel title="确定性评测批次（EvalRun）" kicker="版本化评测账本">
              {detail.eval_summary && detail.eval_summary.status === 'corrupt' ? (
                <p className="admin-error">评测索引已损坏（已阻断）：{detail.eval_summary.error || 'corrupt'}</p>
              ) : detail.eval_summary && detail.eval_summary.latest_run ? (
                <>
                  <ul className="packet-list">
                    <li><span>运行批次</span><b>{detail.eval_summary.run_count} 次</b></li>
                    <li><span>最新批次</span><b>{detail.eval_summary.latest_run.run_id}</b></li>
                    <li>
                      <span>最新通过率</span>
                      <b>
                        {(detail.eval_summary.latest_run.pass_rate * 100).toFixed(1)}%（
                        {(detail.eval_summary.latest_run.failed_cases ?? 0) === 0 &&
                        (detail.eval_summary.latest_run.unknown_cases ?? 0) === 0
                          ? '全量通过'
                          : '存在未通过项'}
                        ）
                      </b>
                    </li>
                    <li>
                      <span>产物指纹</span>
                      <b title={detail.eval_summary.latest_run.artifact_sha256}>
                        <code>{detail.eval_summary.latest_run.artifact_sha256.slice(0, 12)}…</code>
                      </b>
                    </li>
                    <li>
                      <span>回归监测</span>
                      <b>{detail.eval_summary.regression_detected ? '检测到回归（阻断晋级）' : '无回归'}</b>
                    </li>
                  </ul>
                  {evalEvErr && <p className="admin-error">补登证据失败：{evalEvErr}</p>}
                  {evalEvMsg && <p className="admin-ok">{evalEvMsg}</p>}
                  {(detail.eval_summary.latest_run.failed_cases ?? 0) === 0 &&
                    (detail.eval_summary.latest_run.unknown_cases ?? 0) === 0 &&
                    !detail.eval_summary.regression_detected && (
                      <div className="row-inline mt-sm">
                        <input
                          value={evalEvAcText}
                          onChange={(e) => setEvalEvAcText(e.target.value)}
                          placeholder="验收标准编号（如 AC-1）"
                          className="input-flex"
                        />
                        <button
                          className="admin-btn"
                          type="button"
                          disabled={evalEvBusy}
                          onClick={() => onRecordEvalEvidence(detail.eval_summary!.latest_run!.run_id)}
                        >
                          {evalEvBusy ? '登记中…' : '补登记为证据'}
                        </button>
                      </div>
                    )}
                  {detail.eval_summary.latest_run.failure_clusters &&
                    detail.eval_summary.latest_run.failure_clusters.length > 0 && (
                      <div className="admin-table mt-sm">
                        {detail.eval_summary.latest_run.failure_clusters.map((fc, idx) => (
                          <div className="admin-row" key={`${fc.reason_type}-${fc.target}-${idx}`}>
                            <div className="admin-row__main">
                              <b>{fc.reason_type} · {fc.target}</b>
                              <small>影响 {fc.count} 条用例：{fc.case_ids.join(', ')}</small>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                </>
              ) : (
                <p className="note">尚无版本化确定性评测记录（可通过命令行 `fde.py eval-run` 或接口执行）。</p>
              )}
            </Panel>

            <Panel
              title="运营自动回归巡检"
              kicker="上线后持续漂移哨兵"
              action={
                detail.patrol_summary?.configured ? (
                  <button className="admin-btn" type="button" disabled={patrolBusy} onClick={onRunPatrol}>
                    {patrolBusy ? '巡检中…' : '立即巡检'}
                  </button>
                ) : undefined
              }
            >
              {patrolErr && <p className="admin-error">巡检失败：{patrolErr}</p>}
              {patrolMsg && <p className="admin-ok">{patrolMsg}</p>}
              {detail.patrol_summary && detail.patrol_summary.status === 'corrupt' ? (
                <p className="admin-error">巡检配置或记录损坏（已阻断）：{detail.patrol_summary.error || 'corrupt'}</p>
              ) : detail.patrol_summary && detail.patrol_summary.configured ? (
                <>
                  <ul className="packet-list">
                    <li><span>套件 / 周期</span><b>{detail.patrol_summary.suite_name} · {detail.patrol_summary.schedule}</b></li>
                    <li><span>巡检状态</span><b>{detail.patrol_summary.alert_active ? '告警中（阻断健康态）' : '健康'}</b></li>
                    <li><span>累计巡检</span><b>{detail.patrol_summary.run_count} 次</b></li>
                    {detail.patrol_summary.latest_run && (
                      <>
                        <li><span>最近通过率</span><b>{(detail.patrol_summary.latest_run.pass_rate * 100).toFixed(1)}%</b></li>
                        <li>
                          <span>产物指纹</span>
                          <b title={detail.patrol_summary.latest_run.artifact_sha256}>
                            <code>{detail.patrol_summary.latest_run.artifact_sha256.slice(0, 12)}…</code>
                          </b>
                        </li>
                      </>
                    )}
                  </ul>
                  {detail.patrol_summary.latest_run && detail.patrol_summary.latest_run.drift_reasons.length > 0 && (
                    <div className="warning mt-sm">
                      巡检检出漂移/异常：{detail.patrol_summary.latest_run.drift_reasons.join('；')}
                    </div>
                  )}
                </>
              ) : (
                <p className="note">尚未配置自动回归巡检（可通过命令行 `fde.py patrol-config` 或接口配置）。</p>
              )}
            </Panel>

            <Panel title="交接三件套核查" kicker="确保客户可独立接管">
              <ul className="checklist">
                <li>
                  运维手册实测
                  {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : '（未验证）'}
                </li>
                <li className={readiness.client_approved ? 'is-ok' : ''}>
                  客户负责人签字（{goLiveLabel(readiness.go_live_state)}）
                </li>
                <li>
                  客户培训与独立操作
                  {validEvidence.some((e) => e.kind === 'training') ? '（已关联，未验证）' : '（未验证）'}
                </li>
                <li>回滚演练验证</li>
              </ul>
            </Panel>

            <Suspense fallback={<p className="note">正在加载进阶治理操作台…</p>}>
              <GovernanceExtrasPanel detail={detail} onChanged={onChanged} onNotify={onNotify} />
            </Suspense>
          </div>
        </>
      )}
    </div>
  )
}
