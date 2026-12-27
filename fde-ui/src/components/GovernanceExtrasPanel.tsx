import { useState } from 'react'
import type React from 'react'
import {
  executeEvalRun,
  getSystemHaStatus,
  recordL3Acceptance,
  renegotiateChangeQuota,
  savePatrolConfig,
} from '../api'
import { errorText, Panel } from './shared'
import type { EngagementDetail, HaSystemStatus } from '../types'

/**
 * v2.4.0 治理能力补齐面板（懒加载，不增大主 chunk）：
 * 补齐既有后端已上线但前端此前仅提示用 CLI 的 4 项核心能力：
 * 1) 确定性评测触发（POST /eval-runs）
 * 2) 自动回归巡检配置（POST /patrol/config）
 * 3) L3 独立复核签认（POST /l3-acceptance）
 * 4) 变更额度重新协商（POST /change-quota/renegotiate）
 */
export function GovernanceExtrasPanel({
  detail,
  onChanged,
  onNotify,
}: {
  detail: EngagementDetail
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const eid = detail.engagement.engagement_id
  const validEvidence = detail.evidence.filter((e) => !e.invalidated_by)

  // 1) 确定性评测触发
  const [evalSuite, setEvalSuite] = useState('smoke-regression')
  const [evalCaseId, setEvalCaseId] = useState('case-01')
  const [evalOutput, setEvalOutput] = useState('')
  const [evalExpected, setEvalExpected] = useState('')
  const [evalBusy, setEvalBusy] = useState(false)
  const [evalErr, setEvalErr] = useState('')
  const [evalMsg, setEvalMsg] = useState('')

  // 2) 自动回归巡检配置
  const [patrolSuite, setPatrolSuite] = useState(detail.patrol_summary?.suite_name || 'smoke-regression')
  const [patrolSchedule, setPatrolSchedule] = useState(detail.patrol_summary?.schedule || '0 */6 * * *')
  const [patrolMinRate, setPatrolMinRate] = useState('0.95')
  const [patrolCfgBusy, setPatrolCfgBusy] = useState(false)
  const [patrolCfgErr, setPatrolCfgErr] = useState('')
  const [patrolCfgMsg, setPatrolCfgMsg] = useState('')

  // 3) L3 独立复核签认
  const [l3Track, setL3Track] = useState<'domain_replay' | 'dba_readiness'>('domain_replay')
  const [l3EvId, setL3EvId] = useState(validEvidence[0]?.evidence_id ?? '')
  const [l3DatasetSha, setL3DatasetSha] = useState('')
  const [l3Submitter, setL3Submitter] = useState('')
  const [l3Reviewer, setL3Reviewer] = useState('')
  const [l3Notes, setL3Notes] = useState('')
  const [l3Busy, setL3Busy] = useState(false)
  const [l3Err, setL3Err] = useState('')
  const [l3Msg, setL3Msg] = useState('')

  // 4) 变更额度重新协商
  const [quotaMax, setQuotaMax] = useState('5')
  const [quotaClient, setQuotaClient] = useState('')
  const [quotaSow, setQuotaSow] = useState('')
  const [quotaReason, setQuotaReason] = useState('')
  const [quotaBusy, setQuotaBusy] = useState(false)
  const [quotaErr, setQuotaErr] = useState('')
  const [quotaMsg, setQuotaMsg] = useState('')

  // 5) v3.3.0 高可用连接池与 Rust 边缘宿主机体检（按需加载，零首屏开销）
  const [haStatus, setHaStatus] = useState<HaSystemStatus | null>(null)
  const [haBusy, setHaBusy] = useState(false)
  const [haErr, setHaErr] = useState('')

  const loadHaTelemetry = () => {
    if (haBusy) return
    setHaBusy(true)
    setHaErr('')
    getSystemHaStatus()
      .then((res) => setHaStatus(res))
      .catch((cause: unknown) => setHaErr(errorText(cause)))
      .finally(() => setHaBusy(false))
  }

  const onRunEval = (ev: React.FormEvent) => {
    ev.preventDefault()
    if (evalBusy) return
    setEvalBusy(true)
    setEvalErr('')
    setEvalMsg('')
    const expected = evalExpected
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    executeEvalRun(eid, {
      suite_name: evalSuite.trim() || 'smoke-regression',
      cases: [
        {
          case_id: evalCaseId.trim() || 'case-01',
          output_text: evalOutput.trim(),
          expected_substrings: expected,
        },
      ],
    })
      .then(() => {
        const text = `确定性评测批次（${evalSuite.trim()}）已执行并写入账本`
        setEvalMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setEvalErr(errorText(cause)))
      .finally(() => setEvalBusy(false))
  }

  const onSavePatrol = (ev: React.FormEvent) => {
    ev.preventDefault()
    if (patrolCfgBusy) return
    const rate = Number(patrolMinRate)
    if (!Number.isFinite(rate) || rate <= 0 || rate > 1) {
      setPatrolCfgErr('最低通过率必须在 (0, 1] 之间')
      return
    }
    setPatrolCfgBusy(true)
    setPatrolCfgErr('')
    setPatrolCfgMsg('')
    savePatrolConfig(eid, {
      suite_name: patrolSuite.trim(),
      schedule: patrolSchedule.trim(),
      min_pass_rate: rate,
    })
      .then(() => {
        const text = `已保存自动回归巡检策略（${patrolSuite.trim()} · ${patrolSchedule.trim()}）`
        setPatrolCfgMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setPatrolCfgErr(errorText(cause)))
      .finally(() => setPatrolCfgBusy(false))
  }

  const onRecordL3 = (ev: React.FormEvent) => {
    ev.preventDefault()
    if (l3Busy) return
    const picked = validEvidence.find((e) => e.evidence_id === l3EvId)
    if (!picked) {
      setL3Err('请选择一条带 SHA-256 的有效证据')
      return
    }
    setL3Busy(true)
    setL3Err('')
    setL3Msg('')
    recordL3Acceptance(eid, {
      review_track: l3Track,
      replay_evidence_id: picked.evidence_id,
      replay_evidence_sha256: picked.sha256,
      replay_dataset_sha256: l3DatasetSha.trim(),
      submitted_by: l3Submitter.trim(),
      reviewer: l3Reviewer.trim(),
      reviewer_role: l3Track === 'dba_readiness' ? 'independent_dba' : 'independent_domain_reviewer',
      notes: l3Notes.trim(),
    })
      .then(() => {
        const text = `L3 独立复核（${l3Track === 'dba_readiness' ? 'DBA 复核' : '领域回放复核'}）已签认入账`
        setL3Msg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setL3Err(errorText(cause)))
      .finally(() => setL3Busy(false))
  }

  const onRenegotiateQuota = (ev: React.FormEvent) => {
    ev.preventDefault()
    if (quotaBusy) return
    const nextCap = Number(quotaMax)
    if (!Number.isInteger(nextCap) || nextCap < 1) {
      setQuotaErr('新免费变更额度必须是正整数')
      return
    }
    setQuotaBusy(true)
    setQuotaErr('')
    setQuotaMsg('')
    renegotiateChangeQuota(eid, {
      new_max_free_changes: nextCap,
      approved_by_client: quotaClient.trim(),
      sow_amendment_ref: quotaSow.trim(),
      reason: quotaReason.trim(),
    })
      .then(() => {
        const text = `变更额度已重新协商为 ${nextCap} 次（附 SOW 补充协议 ${quotaSow.trim()}）`
        setQuotaMsg(text)
        onNotify?.('ok', text)
        onChanged?.()
      })
      .catch((cause: unknown) => setQuotaErr(errorText(cause)))
      .finally(() => setQuotaBusy(false))
  }

  return (
    <Panel
      id="section-governance-extras"
      testId="panel-governance-extras"
      title="进阶治理操作台（评测 · 巡检 · L3 独立复核 · 变更额度）"
      kicker="v2.4 全界面闭环 · 零 CLI 门槛"
    >
      <div className="stack-sm">
        <details className="advanced-disclosure" data-testid="disclosure-eval-run">
          <summary className="summary-toggle">▶ 触发确定性评测批次（EvalRun）</summary>
          <form className="admin-form mt-sm" onSubmit={onRunEval}>
            <div className="form-grid-2-auto">
              <input value={evalSuite} onChange={(e) => setEvalSuite(e.target.value)} placeholder="套件名称" required />
              <input value={evalCaseId} onChange={(e) => setEvalCaseId(e.target.value)} placeholder="用例编号" required />
            </div>
            <input
              value={evalOutput}
              onChange={(e) => setEvalOutput(e.target.value)}
              placeholder="待断言输出文本（脱敏摘要）"
              required
            />
            <input
              value={evalExpected}
              onChange={(e) => setEvalExpected(e.target.value)}
              placeholder="期望包含关键词（逗号分隔）"
            />
            {evalErr && <p className="error-banner">{evalErr}</p>}
            {evalMsg && <p className="admin-ok">{evalMsg}</p>}
            <button className="admin-btn admin-btn--primary" type="submit" disabled={evalBusy}>
              {evalBusy ? '执行中…' : '执行评测'}
            </button>
          </form>
        </details>

        <details className="advanced-disclosure" data-testid="disclosure-patrol-config">
          <summary className="summary-toggle">▶ 配置自动回归巡检策略（Patrol Config）</summary>
          <form className="admin-form mt-sm" onSubmit={onSavePatrol}>
            <div className="form-grid-3-auto">
              <input value={patrolSuite} onChange={(e) => setPatrolSuite(e.target.value)} placeholder="套件名" required />
              <input value={patrolSchedule} onChange={(e) => setPatrolSchedule(e.target.value)} placeholder="Cron（如 0 */6 * * *）" required />
              <input value={patrolMinRate} onChange={(e) => setPatrolMinRate(e.target.value)} placeholder="最低通过率 0.95" required />
            </div>
            {patrolCfgErr && <p className="error-banner">{patrolCfgErr}</p>}
            {patrolCfgMsg && <p className="admin-ok">{patrolCfgMsg}</p>}
            <button className="admin-btn admin-btn--primary" type="submit" disabled={patrolCfgBusy}>
              {patrolCfgBusy ? '保存中…' : '保存巡检配置'}
            </button>
          </form>
        </details>

        <details className="advanced-disclosure" data-testid="disclosure-l3-acceptance">
          <summary className="summary-toggle">▶ L3 独立复核签认（双人 SoD · 领域回放 / DBA）</summary>
          <form className="admin-form mt-sm" onSubmit={onRecordL3}>
            <div className="form-grid-2-auto">
              <select
                value={l3Track}
                onChange={(e) => setL3Track(e.target.value as 'domain_replay' | 'dba_readiness')}
              >
                <option value="domain_replay">领域回放独立复核（domain_replay）</option>
                <option value="dba_readiness">数据库 DBA 独立复核（dba_readiness）</option>
              </select>
              <select value={l3EvId} onChange={(e) => setL3EvId(e.target.value)} required>
                <option value="">选择回放证据…</option>
                {validEvidence.map((ev) => (
                  <option key={ev.evidence_id} value={ev.evidence_id}>
                    {ev.evidence_id} ({ev.kind})
                  </option>
                ))}
              </select>
            </div>
            <input
              value={l3DatasetSha}
              onChange={(e) => setL3DatasetSha(e.target.value)}
              placeholder="脱敏回放数据集 64 位 SHA-256 *"
              required
            />
            <div className="form-grid-2-auto">
              <input value={l3Submitter} onChange={(e) => setL3Submitter(e.target.value)} placeholder="提交人邮箱 *" required />
              <input value={l3Reviewer} onChange={(e) => setL3Reviewer(e.target.value)} placeholder="独立复核人邮箱（不可与提交人相同）*" required />
            </div>
            <input value={l3Notes} onChange={(e) => setL3Notes(e.target.value)} placeholder="复核意见（可选）" />
            {l3Err && <p className="error-banner">{l3Err}</p>}
            {l3Msg && <p className="admin-ok">{l3Msg}</p>}
            <button className="admin-btn admin-btn--primary" type="submit" disabled={l3Busy}>
              {l3Busy ? '提交中…' : '签认 L3 独立复核'}
            </button>
          </form>
        </details>

        <details className="advanced-disclosure" data-testid="disclosure-quota-renegotiate">
          <summary className="summary-toggle">▶ 变更额度重新协商（SOW 补充协议）</summary>
          <form className="admin-form mt-sm" onSubmit={onRenegotiateQuota}>
            <div className="form-grid-3-auto">
              <input type="number" min="1" value={quotaMax} onChange={(e) => setQuotaMax(e.target.value)} placeholder="新免费额度" required />
              <input value={quotaClient} onChange={(e) => setQuotaClient(e.target.value)} placeholder="客户审批人邮箱 *" required />
              <input value={quotaSow} onChange={(e) => setQuotaSow(e.target.value)} placeholder="SOW 补充协议号 *" required />
            </div>
            <input value={quotaReason} onChange={(e) => setQuotaReason(e.target.value)} placeholder="重新协商说明 *" required />
            {quotaErr && <p className="error-banner">{quotaErr}</p>}
            {quotaMsg && <p className="admin-ok">{quotaMsg}</p>}
            <button className="admin-btn admin-btn--primary" type="submit" disabled={quotaBusy}>
              {quotaBusy ? '提交中…' : '更新变更额度'}
            </button>
          </form>
        </details>

        <details
          className="advanced-disclosure"
          data-testid="disclosure-ha-edge-doctor"
          onToggle={(ev) => {
            if ((ev.currentTarget as HTMLDetailsElement).open && !haStatus && !haBusy) {
              loadHaTelemetry()
            }
          }}
        >
          <summary className="summary-toggle">▶ 高可用存储池与边缘体检态势（PG Pool · bandi-edge doctor）</summary>
          <div className="admin-form mt-sm">
            <div className="admin-row__actions">
              <button className="admin-btn" type="button" onClick={loadHaTelemetry} disabled={haBusy}>
                {haBusy ? '体检刷新中…' : '刷新 HA 与边缘体检'}
              </button>
            </div>
            {haErr && <p className="error-banner">{haErr}</p>}
            {haStatus && (
              <div className="stack-sm">
                <p className="small">
                  存储引擎：<code>{haStatus.storage.active_backend}</code>
                  {haStatus.storage.schema_version ? <> · Schema <code>{haStatus.storage.schema_version}</code></> : null}
                  {haStatus.storage.pg_pool ? (
                    <>
                      {' '}· 连接池 <code>{haStatus.storage.pg_pool.pool_size}/{haStatus.storage.pg_pool.max_size}</code>
                      （可用 {haStatus.storage.pg_pool.pool_available} / 等待 {haStatus.storage.pg_pool.requests_waiting} / 超时 {haStatus.storage.pg_pool.pool_timeouts}）
                    </>
                  ) : (
                    <> · File-First 本地模式</>
                  )}
                </p>
                {haStatus.edge_doctor && (
                  <p className="small">
                    边缘体检（<code>{haStatus.edge_doctor.engine}</code>）：
                    通过 {haStatus.edge_doctor.summary.passed} · 提醒 {haStatus.edge_doctor.summary.warned} · 失败 {haStatus.edge_doctor.summary.failed}
                    （共 {haStatus.edge_doctor.summary.total} 项）
                  </p>
                )}
              </div>
            )}
          </div>
        </details>
      </div>
    </Panel>
  )
}
