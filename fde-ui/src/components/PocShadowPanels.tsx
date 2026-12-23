import { useState } from 'react'
import { decidePocContract, recordShadowRun, savePocContract } from '../api'
import { errorText, Panel } from './shared'
import type { EngagementDetail, ShadowStage, ShadowVerdict } from '../types'

export function PocShadowPanels({
  detail,
  onChanged,
}: {
  detail: EngagementDetail
  onChanged?: () => void
}) {
  const eid = detail.engagement.engagement_id
  const poc = detail.poc_contract ?? null
  const shadow = detail.shadow_summary

  // POC Contract 表单
  const [pocOpen, setPocOpen] = useState(false)
  const [goal, setGoal] = useState(poc?.goal ?? '')
  const [criteriaText, setCriteriaText] = useState(
    poc?.falsification_criteria?.join('\n') ?? '出现任何 DDL 写操作即终止\n精确率低于基线护栏即终止',
  )
  const [dri, setDri] = useState(poc?.client_dri ?? detail.intake?.client_dri ?? '')
  const [lead, setLead] = useState(poc?.fde_lead ?? 'lead@fde.local')
  const [startDate, setStartDate] = useState(poc?.start_date ?? new Date().toISOString().slice(0, 10))
  const [days, setDays] = useState(String(poc?.duration_days ?? 14))
  const [extBy, setExtBy] = useState(poc?.extension_approved_by ?? '')
  const [extReason, setExtReason] = useState(poc?.extension_reason ?? '')
  const [pocBusy, setPocBusy] = useState(false)
  const [pocErr, setPocErr] = useState('')
  const [pocMsg, setPocMsg] = useState('')

  // POC 联合决策
  const [decideOpen, setDecideOpen] = useState(false)
  const [decision, setDecision] = useState<'go' | 'conditional_go' | 'no_go'>('go')
  const [driSign, setDriSign] = useState(poc?.client_dri ?? detail.intake?.client_dri ?? '')
  const [leadSign, setLeadSign] = useState(poc?.fde_lead ?? 'lead@fde.local')
  const [decNote, setDecNote] = useState('')
  const [decBusy, setDecBusy] = useState(false)

  // ShadowRun 登记表单
  const [shadowOpen, setShadowOpen] = useState(false)
  const [runId, setRunId] = useState('')
  const [stage, setStage] = useState<ShadowStage>('shadow')
  const [canaryPct, setCanaryPct] = useState('10')
  const [samples, setSamples] = useState('500')
  const [divergences, setDivergences] = useState('0')
  const [critErrs, setCritErrs] = useState('0')
  const [rollbackTested, setRollbackTested] = useState(true)
  const [stopTriggered, setStopTriggered] = useState(false)
  const [verdict, setVerdict] = useState<ShadowVerdict>('pass')
  const [evRef, setEvRef] = useState('')
  const [shBusy, setShBusy] = useState(false)
  const [shErr, setShErr] = useState('')
  const [shMsg, setShMsg] = useState('')

  const onSavePoc = (event: React.FormEvent) => {
    event.preventDefault()
    if (pocBusy) return
    const criteria = criteriaText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean)
    const parsedDays = Number.parseInt(days, 10)
    setPocBusy(true)
    setPocErr('')
    setPocMsg('')
    savePocContract(eid, {
      goal: goal.trim(),
      falsification_criteria: criteria,
      client_dri: dri.trim(),
      fde_lead: lead.trim(),
      start_date: startDate.trim(),
      duration_days: Number.isFinite(parsedDays) ? parsedDays : 14,
      extension_approved_by: extBy.trim() || undefined,
      extension_reason: extReason.trim() || undefined,
    })
      .then((res) => {
        setPocMsg(`POC Contract 已保存（${res.poc_contract.start_date} ~ ${res.poc_contract.target_end_date}）`)
        setPocOpen(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setPocErr(errorText(cause)))
      .finally(() => setPocBusy(false))
  }

  const onDecidePoc = (event: React.FormEvent) => {
    event.preventDefault()
    if (decBusy) return
    setDecBusy(true)
    setPocErr('')
    setPocMsg('')
    decidePocContract(eid, {
      decision,
      client_dri_signoff: driSign.trim(),
      fde_lead_signoff: leadSign.trim(),
      decision_note: decNote.trim(),
    })
      .then((res) => {
        setPocMsg(`POC 联合决策已落定：${res.poc_contract.decision.toUpperCase()}`)
        setDecideOpen(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setPocErr(errorText(cause)))
      .finally(() => setDecBusy(false))
  }

  const onRecordShadow = (event: React.FormEvent) => {
    event.preventDefault()
    if (shBusy) return
    setShBusy(true)
    setShErr('')
    setShMsg('')
    recordShadowRun(eid, {
      run_id: runId.trim(),
      stage,
      canary_pct: stage === 'canary' ? Number.parseInt(canaryPct, 10) : undefined,
      sample_count: Number.parseInt(samples, 10) || 0,
      divergence_count: Number.parseInt(divergences, 10) || 0,
      critical_errors: Number.parseInt(critErrs, 10) || 0,
      rollback_tested: rollbackTested,
      stop_triggered: stopTriggered,
      verdict,
      evidence_ref: evRef.trim(),
    })
      .then((res) => {
        setShMsg(`ShadowRun ${res.shadow_run.run_id} 已入账（${res.shadow_run.stage} / ${res.shadow_run.verdict}）`)
        setRunId('')
        setEvRef('')
        setShadowOpen(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setShErr(errorText(cause)))
      .finally(() => setShBusy(false))
  }

  return (
    <>
      <Panel
        title="POC CONTRACT"
        kicker="D-043 / D-044 · 14-DAY GATE"
        action={
          <div className="admin-row__actions">
            {poc && poc.status === 'valid' && (
              <button className="admin-btn" type="button" onClick={() => setDecideOpen((v) => !v)}>
                {decideOpen ? '收起决策' : '联合决策'}
              </button>
            )}
            <button className="admin-btn" type="button" onClick={() => setPocOpen((v) => !v)}>
              {pocOpen ? '收起' : poc ? '编辑契约' : '+ 创建 POC 契约'}
            </button>
          </div>
        }
      >
        {pocErr && <p className="admin-error">操作失败：{pocErr}</p>}
        {pocMsg && <p className="admin-ok">{pocMsg}</p>}
        {poc?.status === 'corrupt' && (
          <p className="warning">poc-contract.json 已损坏（fail-closed）；请重新保存合法契约。</p>
        )}
        {poc && poc.status === 'valid' && !pocOpen && (
          <ul className="packet-list">
            <li><span>决策结论</span><b>{poc.decision.toUpperCase()}</b></li>
            <li><span>时间窗口</span><b>{poc.start_date} ~ {poc.target_end_date}（{poc.duration_days} 天）</b></li>
            <li><span>客户 DRI / Lead</span><b>{poc.client_dri} / {poc.fde_lead}</b></li>
            <li><span>预先证伪条件</span><b>{poc.falsification_criteria?.length ?? 0} 条</b></li>
          </ul>
        )}
        {!poc && !pocOpen && (
          <p className="note">尚未签定 POC Contract（默认 14 天上限，需预先写明证伪条件）。</p>
        )}
        {pocOpen && (
          <form className="admin-form" onSubmit={onSavePoc}>
            <label className="admin-field">
              <span>POC 目标 *</span>
              <input value={goal} onChange={(e) => setGoal(e.target.value)} required placeholder="如 两周验证脱敏慢查询索引建议" />
            </label>
            <label className="admin-field">
              <span>预先证伪条件（每行一条）*</span>
              <textarea rows={2} value={criteriaText} onChange={(e) => setCriteriaText(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>客户 DRI *</span>
              <input value={dri} onChange={(e) => setDri(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>FDE Lead *</span>
              <input value={lead} onChange={(e) => setLead(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>开始日期（YYYY-MM-DD）*</span>
              <input value={startDate} onChange={(e) => setStartDate(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>周期（天；默认 14，超 14 须填延期审批）*</span>
              <input type="number" min={1} max={90} value={days} onChange={(e) => setDays(e.target.value)} required />
            </label>
            {Number.parseInt(days, 10) > 14 && (
              <>
                <label className="admin-field">
                  <span>延期审批人 *</span>
                  <input value={extBy} onChange={(e) => setExtBy(e.target.value)} required />
                </label>
                <label className="admin-field">
                  <span>延期原因 *</span>
                  <input value={extReason} onChange={(e) => setExtReason(e.target.value)} required />
                </label>
              </>
            )}
            <button className="admin-btn admin-btn--primary" type="submit" disabled={pocBusy}>
              {pocBusy ? '保存中…' : '保存 POC Contract'}
            </button>
          </form>
        )}
        {decideOpen && (
          <form className="admin-form" onSubmit={onDecidePoc} style={{ marginTop: '0.75rem' }}>
            <label className="admin-field">
              <span>联合决策结论</span>
              <select value={decision} onChange={(e) => setDecision(e.target.value as 'go' | 'conditional_go' | 'no_go')}>
                <option value="go">go（通过进入私有化）</option>
                <option value="conditional_go">conditional_go（有条件通过）</option>
                <option value="no_go">no_go（证伪终止）</option>
              </select>
            </label>
            <label className="admin-field">
              <span>客户 DRI 签认 *</span>
              <input value={driSign} onChange={(e) => setDriSign(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>FDE Lead 签认 *</span>
              <input value={leadSign} onChange={(e) => setLeadSign(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>决策备注</span>
              <input value={decNote} onChange={(e) => setDecNote(e.target.value)} placeholder="可选" />
            </label>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={decBusy}>
              {decBusy ? '提交中…' : '确认联合决策'}
            </button>
          </form>
        )}
      </Panel>

      <Panel
        title="SHADOW RUN GATE"
        kicker="D-006 / D-046 · APPEND-ONLY"
        action={
          <button className="admin-btn" type="button" onClick={() => setShadowOpen((v) => !v)}>
            {shadowOpen ? '收起' : '+ 登记运行批次'}
          </button>
        }
      >
        {shErr && <p className="admin-error">登记失败：{shErr}</p>}
        {shMsg && <p className="admin-ok">{shMsg}</p>}
        {shadow?.status === 'corrupt' && (
          <p className="warning">shadow-runs.jsonl 已损坏（fail-closed）；硬门状态强制为未通过。</p>
        )}
        <ul className="packet-list">
          <li><span>Shadow 硬门（D-006）</span><b>{shadow?.shadow_gate_ready ? 'READY' : 'BLOCKED / 未过'}</b></li>
          <li><span>累计运行批次</span><b>{shadow?.run_count ?? 0}</b></li>
          {shadow?.latest_run && (
            <>
              <li><span>最新批次</span><b>{shadow.latest_run.run_id}（{shadow.latest_run.stage} / {shadow.latest_run.verdict}）</b></li>
              <li><span>偏差率 / 回滚验证</span><b>{(shadow.latest_run.divergence_rate * 100).toFixed(2)}% / {shadow.latest_run.rollback_tested ? '已验' : '未验'}</b></li>
            </>
          )}
        </ul>
        {shadowOpen && (
          <form className="admin-form" onSubmit={onRecordShadow} style={{ marginTop: '0.75rem' }}>
            <label className="admin-field">
              <span>批次 ID *</span>
              <input value={runId} onChange={(e) => setRunId(e.target.value)} required placeholder="如 sr-20261223-01" />
            </label>
            <label className="admin-field">
              <span>灰度阶段</span>
              <select value={stage} onChange={(e) => setStage(e.target.value as ShadowStage)}>
                <option value="sandbox_replay">sandbox_replay（沙箱回放）</option>
                <option value="shadow">shadow（影子运行·硬门）</option>
                <option value="canary">canary（金丝雀·必填 1-25%）</option>
                <option value="full_cutover">full_cutover（全量切流）</option>
              </select>
            </label>
            {stage === 'canary' && (
              <label className="admin-field">
                <span>金丝雀流量比例 canary_pct（1..25%，D-046 必填）*</span>
                <input
                  type="number"
                  min={1}
                  max={25}
                  value={canaryPct}
                  onChange={(e) => setCanaryPct(e.target.value)}
                  required
                />
              </label>
            )}
            <label className="admin-field">
              <span>样本量 / 偏差数 / 严重错误</span>
              <div style={{ display: 'flex', gap: '0.5rem' }}>
                <input type="number" min={1} value={samples} onChange={(e) => setSamples(e.target.value)} required />
                <input type="number" min={0} value={divergences} onChange={(e) => setDivergences(e.target.value)} required />
                <input type="number" min={0} value={critErrs} onChange={(e) => setCritErrs(e.target.value)} required />
              </div>
            </label>
            <label className="admin-field">
              <span>结论</span>
              <select value={verdict} onChange={(e) => setVerdict(e.target.value as ShadowVerdict)}>
                <option value="pass">pass</option>
                <option value="fail">fail</option>
                <option value="aborted">aborted</option>
              </select>
            </label>
            <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
              <input type="checkbox" checked={rollbackTested} onChange={(e) => setRollbackTested(e.target.checked)} />
              <span>已完成回滚演练（rollback_tested）</span>
            </label>
            <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
              <input type="checkbox" checked={stopTriggered} onChange={(e) => setStopTriggered(e.target.checked)} />
              <span>触发停止条件（stop_triggered）</span>
            </label>
            <label className="admin-field">
              <span>证据引用 *</span>
              <input value={evRef} onChange={(e) => setEvRef(e.target.value)} required placeholder="如 reports/shadow-01.md" />
            </label>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={shBusy}>
              {shBusy ? '写入中…' : '追加 ShadowRun 记录'}
            </button>
          </form>
        )}
      </Panel>
    </>
  )
}
