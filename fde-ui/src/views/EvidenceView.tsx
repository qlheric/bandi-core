import { useState } from 'react'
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
import {
  effectivePacketStatus,
  EmptyState,
  errorText,
  goLiveLabel,
  Panel,
} from '../components/shared'
import type { EngagementDetail } from '../types'

export function EvidenceView({
  detail,
  initialAcId,
  onChanged,
}: {
  detail: EngagementDetail
  initialAcId?: string
  onChanged?: () => void
}) {
  const [promoteBusy, setPromoteBusy] = useState('')
  const [promoteErr, setPromoteErr] = useState('')
  const [promoteMsg, setPromoteMsg] = useState('')

  // 登记内部证据表单状态
  const [showAddEv, setShowAddEv] = useState(false)
  const [evId, setEvId] = useState('')
  const [evKind, setEvKind] = useState('eval')
  const [evAcText, setEvAcText] = useState(detail.acceptance[0]?.ac_id ?? '')
  const [evRef, setEvRef] = useState('')
  const [evSha, setEvSha] = useState('')
  const [evBusy, setEvBusy] = useState(false)
  const [evErr, setEvErr] = useState('')
  const [evMsg, setEvMsg] = useState('')

  // 作废证据状态
  const [invBusy, setInvBusy] = useState('')
  const { promptAction, modalProps } = useConfirmDialog()
  const acTotal = detail.acceptance.length
  const acCovered = detail.acceptance.filter((a) => a.covered).length
  const acPct = acTotal > 0 ? Math.round((acCovered / acTotal) * 100) : 0

  // GoLivePacket 组装状态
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

  // v0.9 Operate 自动回归巡检
  const [patrolBusy, setPatrolBusy] = useState(false)
  const [patrolErr, setPatrolErr] = useState('')
  const [patrolMsg, setPatrolMsg] = useState('')

  // v1.1 凭已验真 EvalRun 独立补登记内部 AC 证据
  const [evalEvAcText, setEvalEvAcText] = useState(detail.acceptance[0]?.ac_id ?? '')
  const [evalEvBusy, setEvalEvBusy] = useState(false)
  const [evalEvErr, setEvalEvErr] = useState('')
  const [evalEvMsg, setEvalEvMsg] = useState('')

  const onRecordEvalEvidence = (runId: string) => {
    if (evalEvBusy) return
    const acIds = evalEvAcText
      .split(/[,\s/]+/)
      .map((item) => item.trim())
      .filter(Boolean)
    if (!acIds.length) {
      setEvalEvErr('请填写至少 1 个 AC ID')
      return
    }
    setEvalEvBusy(true)
    setEvalEvErr('')
    setEvalEvMsg('')
    recordEvidenceFromEvalRun(detail.engagement.engagement_id, runId, acIds)
      .then((res) => {
        setEvalEvMsg(`已凭 EvalRun ${runId} 补登记内部证据 ${res.evidence.evidence_id}（visibility=internal）`)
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
        setPatrolMsg(
          `巡检 ${pr.patrol_id} 完成：${pr.status === 'healthy' ? '健康' : '检出告警'}（通过率 ${(pr.pass_rate * 100).toFixed(1)}%，sha256=${pr.artifact_sha256.slice(0, 12)}）`,
        )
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
        setPromoteMsg(`已将任务 ${taskId} 转为内部证据 ${res.evidence.evidence_id}（visibility=internal，不自动发布）`)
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
        setEvMsg(`已登记内部证据 ${res.evidence.evidence_id}（visibility=internal，已写入事件账）。`)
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
      kicker: 'D-039 · IMMUTABLE INVALIDATION',
      title: `确认作废证据 ${evidenceId}`,
      description: '依据 D-039 审计不可删除铁律，本操作仅标记该证据失效并保留原证据文件，历史账链可完整追溯。',
      inputLabel: '作废原因',
      inputPlaceholder: '如 scope_changed / superseded_by_new_run',
      defaultValue: 'scope_changed',
      confirmLabel: '确认作废证据',
      tone: 'danger',
    })
    if (reason === null) return
    setInvBusy(evidenceId)
    setEvErr('')
    setEvMsg('')
    invalidateEvidence(detail.engagement.engagement_id, evidenceId, {
      invalidated_by: 'fde@local',
      reason: reason.trim() || 'invalidated',
    })
      .then(() => {
        setEvMsg(`证据 ${evidenceId} 已作废（原文件保留）。`)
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
        setPktMsg(`GoLivePacket 已保存（status=${res.packet.status}，包含 ${res.packet.evidence_ids.length} 条有效证据）。`)
        setShowPacketForm(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setPktErr(errorText(cause)))
      .finally(() => setPktBusy(false))
  }

  return (
    <div className="evidence-grid">
      <ActionConfirmModal {...modalProps} />
      <div style={{ gridColumn: '1 / -1' }}>
        <AcWorkerPanel detail={detail} initialAcId={initialAcId} onChanged={onChanged} />
      </div>
      <Panel
        title="EVIDENCE CHAIN"
        kicker={`${detail.evidence.length} ARTIFACTS · AC 覆盖 ${acCovered}/${acTotal} (${acPct}%)`}
        action={
          <div className="admin-row__actions">
            <span className={`pill ${acTotal > 0 && acCovered === acTotal ? 'pill--ok' : 'pill--warn'}`}>
              AC 覆盖 {acCovered}/{acTotal} ({acPct}%)
            </span>
            <button
              className="admin-btn admin-btn--primary"
              type="button"
              onClick={() => {
                setEvErr('')
                setShowAddEv((v) => !v)
              }}
            >
              {showAddEv ? '收起' : '+ 登记内部证据'}
            </button>
          </div>
        }
      >
        {evErr && <p className="admin-error">操作失败：{evErr}</p>}
        {evMsg && <p className="admin-ok">{evMsg}</p>}
        {showAddEv && (
          <form className="admin-form" onSubmit={onAddEvidence} style={{ marginBottom: '1rem' }}>
            <p className="note">新登记证据默认 visibility=internal，不会自动进入客户 Portal；需在管理台显式切为 client 并发布。</p>
            <label className="admin-field">
              <span>证据 ID *</span>
              <input value={evId} onChange={(e) => setEvId(e.target.value)} placeholder="如 ev-eval-01" required />
            </label>
            <label className="admin-field">
              <span>类型（kind）*</span>
              <select value={evKind} onChange={(e) => setEvKind(e.target.value)}>
                <option value="eval">eval</option>
                <option value="gate">gate</option>
                <option value="shadow">shadow</option>
                <option value="runbook">runbook</option>
                <option value="training">training</option>
                <option value="report">report</option>
              </select>
            </label>
            <label className="admin-field">
              <span>关联 AC ID（逗号分隔）*</span>
              <input value={evAcText} onChange={(e) => setEvAcText(e.target.value)} placeholder="如 AC-1, AC-2" required />
            </label>
            <label className="admin-field">
              <span>可核引用（ref）*</span>
              <input value={evRef} onChange={(e) => setEvRef(e.target.value)} placeholder="如 reports/eval-01.md" required />
            </label>
            <label className="admin-field">
              <span>SHA-256（可选）</span>
              <input value={evSha} onChange={(e) => setEvSha(e.target.value)} placeholder="产物摘要（可选）" />
            </label>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={evBusy}>
              {evBusy ? '登记中…' : '保存内部证据'}
            </button>
          </form>
        )}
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
                      <span className="chip chip--red">INVALIDATED</span>
                    ) : (
                      <button
                        className="admin-btn"
                        type="button"
                        disabled={invBusy === item.evidence_id}
                        onClick={() => void onInvalidate(item.evidence_id)}
                      >
                        {invBusy === item.evidence_id ? '作废中…' : '作废'}
                      </button>
                    )}
                  </header>
                  <p>{item.ref}</p>
                  <footer>
                    <span>AC {item.ac_ids.join(' / ')}</span>
                    <span>{item.sha256 ? item.sha256.slice(0, 12) : 'NO HASH'}</span>
                  </footer>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <EmptyState title="证据链为空" body="跑一次门禁/eval/shadow，把可核引用挂到 AC。" />
        )}
      </Panel>

      <div className="evidence-side">
        <Panel
          title="GO-LIVE PACKET"
          kicker="SIGN-OFF"
          action={
            <button
              className="admin-btn"
              type="button"
              onClick={() => {
                setPktErr('')
                if (!showPacketForm) {
                  setSelectedEvIds(
                    packet?.evidence_ids?.length
                      ? packet.evidence_ids
                      : validEvidence.map((e) => e.evidence_id),
                  )
                }
                setShowPacketForm((v) => !v)
              }}
            >
              {showPacketForm ? '收起' : packet ? '更新上线包' : '+ 组装上线包'}
            </button>
          }
        >
          {pktErr && <p className="admin-error">保存上线包失败：{pktErr}</p>}
          {pktMsg && <p className="admin-ok">{pktMsg}</p>}
          {showPacketForm && (
            <form className="admin-form" onSubmit={onSavePacket} style={{ marginBottom: '0.75rem' }}>
              <p className="note">FDE 仅可设置 draft / ready；客户最终签认权威仍在 Portal 双签。</p>
              <div className="admin-field">
                <span>选择纳入的有效证据</span>
                {validEvidence.length ? (
                  validEvidence.map((e) => (
                    <label key={e.evidence_id} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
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
                  <p className="note">尚无有效证据（ready 态至少需 1 条）。</p>
                )}
              </div>
              <label className="admin-field">
                <span>FDE 准备状态</span>
                <select value={pktStatus} onChange={(e) => setPktStatus(e.target.value as 'draft' | 'ready')}>
                  <option value="draft">draft（草稿）</option>
                  <option value="ready">ready（已备齐待发）</option>
                </select>
              </label>
              <button className="admin-btn admin-btn--primary" type="submit" disabled={pktBusy}>
                {pktBusy ? '保存中…' : '保存 GoLivePacket'}
              </button>
            </form>
          )}
          {packet ? (
            <>
              <div className={`packet-status packet-status--${effective}`}>{effective.toUpperCase()}</div>
              <ul className="packet-list">
                <li><span>Evidence</span><b>{packet.evidence_ids.length}</b></li>
                <li><span>客户 AC 批准</span><b>{readiness.ac_approved}/{readiness.ac_total}</b></li>
                <li><span>客户 Go-Live 双签</span><b>{goLiveLabel(readiness.go_live_state)}</b></li>
                <li><span>FDE 准备状态</span><b>{effective === 'draft' ? 'draft' : 'ready'}</b></li>
              </ul>
            </>
          ) : (
            <EmptyState title="未生成上线包" body="AC 和证据齐了，再生成 GoLivePacket。" />
          )}
        </Panel>
        <Panel title="LINKED TASKS" kicker="BANDI EXECUTION TRACE">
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
                        状态 {task.status} · AC {task.ac_ids.join(' / ') || '未绑定'}
                        {task.artifact_hash ? ` · SHA ${task.artifact_hash.slice(0, 12)}` : ''}
                      </small>
                      <code>{task.task_id}</code>
                    </div>
                    <button
                      className="admin-btn"
                      type="button"
                      disabled={!promotable || promoteBusy === task.task_id}
                      onClick={() => onPromoteTask(task.task_id)}
                    >
                      {promoteBusy === task.task_id ? '转换中…' : '转为内部证据'}
                    </button>
                  </div>
                )
              })}
            </div>
          ) : (
            <p className="note">尚无绑定到该 Engagement 的班底任务。</p>
          )}
        </Panel>
        <Panel title="EVAL RUNS" kicker="D-022 / D-028 · VERSIONED EVAL LEDGER">
          {detail.eval_summary && detail.eval_summary.status === 'corrupt' ? (
            <p className="admin-error">评测索引已损坏（fail-closed）：{detail.eval_summary.error || 'corrupt'}</p>
          ) : detail.eval_summary && detail.eval_summary.latest_run ? (
            <>
              <ul className="packet-list">
                <li><span>运行批次</span><b>{detail.eval_summary.run_count}</b></li>
                <li><span>最新 Run</span><b>{detail.eval_summary.latest_run.run_id}</b></li>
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
                <li><span>SHA-256</span><b><code>{detail.eval_summary.latest_run.artifact_sha256.slice(0, 12)}</code></b></li>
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
                  <div style={{ display: 'flex', gap: '0.4rem', marginTop: '0.5rem', flexWrap: 'wrap' }}>
                    <input
                      value={evalEvAcText}
                      onChange={(e) => setEvalEvAcText(e.target.value)}
                      placeholder="AC ID（如 AC-1）"
                      style={{ flex: '1 1 120px' }}
                    />
                    <button
                      className="admin-btn"
                      type="button"
                      disabled={evalEvBusy}
                      onClick={() => onRecordEvalEvidence(detail.eval_summary!.latest_run!.run_id)}
                    >
                      {evalEvBusy ? '登记中…' : '补登记内部证据'}
                    </button>
                  </div>
                )}
              {detail.eval_summary.latest_run.failure_clusters &&
                detail.eval_summary.latest_run.failure_clusters.length > 0 && (
                  <div className="admin-table" style={{ marginTop: '0.5rem' }}>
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
            <p className="note">尚无版本化确定性 EvalRun 记录（可通过 CLI `fde.py eval-run` 或 API 执行）。</p>
          )}
        </Panel>
        <Panel
          title="OPERATE PATROL"
          kicker="D-028 / D-037 · AUTO REGRESSION PATROL"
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
            <p className="admin-error">巡检配置或记录损坏（fail-closed）：{detail.patrol_summary.error || 'corrupt'}</p>
          ) : detail.patrol_summary && detail.patrol_summary.configured ? (
            <>
              <ul className="packet-list">
                <li><span>套件 / 周期</span><b>{detail.patrol_summary.suite_name} · {detail.patrol_summary.schedule}</b></li>
                <li><span>巡检状态</span><b>{detail.patrol_summary.alert_active ? '告警中（阻断健康态）' : detail.patrol_summary.status}</b></li>
                <li><span>累计巡检</span><b>{detail.patrol_summary.run_count} 次</b></li>
                {detail.patrol_summary.latest_run && (
                  <>
                    <li><span>最近通过率</span><b>{(detail.patrol_summary.latest_run.pass_rate * 100).toFixed(1)}%</b></li>
                    <li><span>产物 SHA-256</span><b><code>{detail.patrol_summary.latest_run.artifact_sha256.slice(0, 12)}</code></b></li>
                  </>
                )}
              </ul>
              {detail.patrol_summary.latest_run && detail.patrol_summary.latest_run.drift_reasons.length > 0 && (
                <div className="warning" style={{ marginTop: '0.5rem' }}>
                  巡检检出漂移/异常：{detail.patrol_summary.latest_run.drift_reasons.join('；')}
                </div>
              )}
            </>
          ) : (
            <p className="note">尚未配置自动回归巡检（可通过 CLI `fde.py patrol-config` 或 API 配置）。</p>
          )}
        </Panel>
        <Panel title="HANDOVER TRIAD" kicker="CUSTOMER OWNS IT">
          <ul className="checklist">
            <li>
              Runbook 实测
              {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : '（未验证）'}
            </li>
            <li className={readiness.client_approved ? 'is-ok' : ''}>
              客户 owner 签字（{goLiveLabel(readiness.go_live_state)}）
            </li>
            <li>
              培训 / 独立操作
              {validEvidence.some((e) => e.kind === 'training') ? '（已关联，未验证）' : '（未验证）'}
            </li>
            <li>回滚演练</li>
          </ul>
        </Panel>
      </div>
    </div>
  )
}
