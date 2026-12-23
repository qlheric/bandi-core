import { useEffect, useState } from 'react'
import {
  listAgentCards,
  listCapabilityPacks,
  listEvalRuns,
  promoteAgentWithEvalRun,
  simulateAgentRoute,
  transitionAgentCard,
} from '../api'
import { errorText } from './shared'
import type {
  AgentCardMeta,
  AgentRouteResult,
  CapabilityPackMeta,
  DataLevel,
  EvalRunIndexEntry,
  FdeAgentRole,
} from '../types'

export function AgentRoutingPanel({ engagementId }: { engagementId?: string } = {}) {
  const [agents, setAgents] = useState<AgentCardMeta[]>([])
  const [packs, setPacks] = useState<CapabilityPackMeta[]>([])
  const [evalRuns, setEvalRuns] = useState<EvalRunIndexEntry[]>([])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')

  // 路由试算表单
  const [role, setRole] = useState<FdeAgentRole>('independent_reviewer')
  const [level, setLevel] = useState<DataLevel>('L1')
  const [builderFam, setBuilderFam] = useState('anthropic')
  const [routeRes, setRouteRes] = useState<AgentRouteResult | null>(null)
  const [routeErr, setRouteErr] = useState('')

  // v0.7/v0.8：显式评测晋级表单（支持直接绑定已落盘 EvalRun 或手填 64 位 SHA-256，均强制独立复核人禁自审）
  const [verifyTargetId, setVerifyTargetId] = useState('')
  const [selectedRunId, setSelectedRunId] = useState('')
  const [evalSuiteRef, setEvalSuiteRef] = useState('')
  const [evalArtifactSha, setEvalArtifactSha] = useState('')
  const [passRateStr, setPassRateStr] = useState('')
  const [reviewedBy, setReviewedBy] = useState('')
  const [verifyReason, setVerifyReason] = useState('')

  const refresh = () => {
    setBusy(true)
    setErr('')
    listAgentCards()
      .then((res) => setAgents(res.agents ?? []))
      .catch((cause: unknown) => setErr(errorText(cause)))
      .finally(() => setBusy(false))
    listCapabilityPacks(false)
      .then((res) => setPacks(res.packs ?? []))
      .catch(() => {
        /* 只读展示失败不阻塞主表格 */
      })
    if (engagementId) {
      listEvalRuns(engagementId)
        .then((res) => setEvalRuns(res.eval_summary?.runs ?? []))
        .catch(() => setEvalRuns([]))
    } else {
      setEvalRuns([])
    }
  }

  useEffect(() => {
    refresh()
  }, [engagementId])

  const eligibleRuns = evalRuns.filter(
    (run) =>
      !run.regression_detected &&
      (run.unknown_cases ?? 0) === 0 &&
      run.pass_rate >= 0.85,
  )

  const onRoute = (event: React.FormEvent) => {
    event.preventDefault()
    setRouteErr('')
    setRouteRes(null)
    simulateAgentRoute({
      role,
      data_level: level,
      builder_model_family: builderFam.trim() || undefined,
    })
      .then((res) => setRouteRes(res.routing))
      .catch((cause: unknown) => setRouteErr(errorText(cause)))
  }

  const resetVerifyForm = () => {
    setVerifyTargetId('')
    setSelectedRunId('')
    setEvalSuiteRef('')
    setEvalArtifactSha('')
    setPassRateStr('')
    setReviewedBy('')
    setVerifyReason('')
  }

  const onSubmitVerify = (event: React.FormEvent) => {
    event.preventDefault()
    if (!verifyTargetId) return
    setErr('')
    setMsg('')

    if (engagementId && selectedRunId) {
      promoteAgentWithEvalRun(engagementId, selectedRunId, {
        agent_id: verifyTargetId,
        reviewed_by: reviewedBy.trim(),
        reason: verifyReason.trim(),
      })
        .then((res) => {
          setMsg(
            `${res.agent.agent_id} 已凭实测 EvalRun ${res.eval_run_id}（sha256=${res.artifact_sha256.slice(0, 12)}，通过率 ${(res.pass_rate * 100).toFixed(1)}%）晋级 verified`,
          )
          resetVerifyForm()
          refresh()
        })
        .catch((cause: unknown) => setErr(errorText(cause)))
      return
    }

    const parsedRate = Number(passRateStr)
    if (!Number.isFinite(parsedRate)) {
      setErr('请填写合法的实测通过率（如 0.91）或选择已验真的 EvalRun 批次')
      return
    }
    transitionAgentCard(verifyTargetId, {
      target_status: 'verified',
      eval_suite_ref: evalSuiteRef.trim(),
      eval_artifact_sha256: evalArtifactSha.trim().toLowerCase(),
      pass_rate: parsedRate,
      reviewed_by: reviewedBy.trim(),
      reason: verifyReason.trim(),
    })
      .then((res) => {
        setMsg(`${res.agent.agent_id} 已凭实测产物晋级至 verified（需二次审批激活方可进生产路由）`)
        resetVerifyForm()
        refresh()
      })
      .catch((cause: unknown) => setErr(errorText(cause)))
  }

  const onQuickActivate = (agentId: string) => {
    setErr('')
    setMsg('')
    transitionAgentCard(agentId, { target_status: 'active', reason: 'FDE Lead 审批激活' })
      .then((res) => {
        setMsg(`${res.agent.agent_id} 已激活进入生产路由`)
        refresh()
      })
      .catch((cause: unknown) => setErr(errorText(cause)))
  }

  return (
    <div className="panel">
      <div className="panel__head">
        <div>
          <span className="panel__kicker">D-022 / D-023 / D-024 · CAPABILITY PACKS &amp; CROSS-FAMILY SOD</span>
          <h3>AI AGENT ROUTING</h3>
        </div>
      </div>
      <div className="panel__body">
        <p className="admin-hint">
          按 D-023 五岗位能力包 + 数据密级（L2/L3 强制 worker:local-* 本地隔离执行器）+ 跨模型家族回避选人；candidate 员工可凭已验真 EvalRun 或 64 位 SHA-256 与独立复核人晋级 verified 后再审批 active。
        </p>
        {packs.length > 0 && (
          <div className="gate-strip" style={{ marginBottom: '0.65rem' }}>
            {packs.map((pk) => (
              <div key={pk.role}>
                <span>{pk.role}</span>
                <b>
                  {pk.allowed_tools.length} 工具 · {pk.readonly_only ? '只读' : '读写'} ·{' '}
                  {pk.requires_cross_family_review ? '跨家族审' : '常规'} · {pk.pack_sha256.slice(0, 8)}
                </b>
              </div>
            ))}
          </div>
        )}
        {err && <p className="admin-error">员工卡错误：{err}</p>}
        {msg && <p className="admin-ok">{msg}</p>}

        <form className="admin-form" onSubmit={onRoute}>
          <label className="admin-field">
            <span>试算岗位 / 数据分级 / 构建者家族（评审回避用）</span>
            <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
              <select value={role} onChange={(e) => setRole(e.target.value as FdeAgentRole)}>
                <option value="discovery_ard">discovery_ard</option>
                <option value="builder">builder</option>
                <option value="independent_reviewer">independent_reviewer</option>
                <option value="ops_handover">ops_handover</option>
                <option value="fde_lead">fde_lead</option>
              </select>
              <select value={level} onChange={(e) => setLevel(e.target.value as DataLevel)}>
                <option value="L1">L1（公开/脱敏）</option>
                <option value="L2">L2（客户机密·仅本地）</option>
                <option value="L3">L3（强监管·仅本地）</option>
              </select>
              <input
                value={builderFam}
                onChange={(e) => setBuilderFam(e.target.value)}
                placeholder="如 anthropic"
                style={{ width: '8rem' }}
              />
              <button className="admin-btn admin-btn--primary" type="submit">
                试算路由
              </button>
            </div>
          </label>
        </form>
        {routeErr && <p className="admin-error">路由被拒：{routeErr}</p>}
        {routeRes && (
          <p className="admin-ok">
            选中：<b>{routeRes.selected.agent_id}</b>（执行器 {routeRes.selected.executor_ref || '—'} · 家族 {routeRes.selected.model_family} · {routeRes.selected.deployment} ·{' '}
            {routeRes.eval_backed ? '含评测背书' : '默认基线卡·无实测评测'}）·
            已排除 {routeRes.excluded.length} 位（{routeRes.excluded.map((x) => `${x.agent_id}:${x.reason}`).join('；')}）
          </p>
        )}

        {verifyTargetId && (
          <form className="admin-form" onSubmit={onSubmitVerify} style={{ marginTop: '0.75rem' }}>
            <p className="admin-hint">
              正在为候选员工 <b>{verifyTargetId}</b> 登记实测评测晋级（禁止自审，需绑定已验真 EvalRun 或提供 64 位产物 SHA-256）：
            </p>
            {engagementId && eligibleRuns.length > 0 && (
              <label className="admin-field">
                <span>直接绑定本项目已落盘 EvalRun（推荐 · 自动校验磁盘 SHA-256）</span>
                <select value={selectedRunId} onChange={(e) => setSelectedRunId(e.target.value)}>
                  <option value="">-- 手动填写套件与 SHA-256 --</option>
                  {eligibleRuns.map((run) => (
                    <option key={run.run_id} value={run.run_id}>
                      {run.run_id} · {run.suite_name} · 通过率 {(run.pass_rate * 100).toFixed(1)}% · sha256:{run.artifact_sha256.slice(0, 10)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {!selectedRunId && (
              <>
                <label className="admin-field">
                  <span>评测套件引用（eval_suite_ref）*</span>
                  <input
                    value={evalSuiteRef}
                    onChange={(e) => setEvalSuiteRef(e.target.value)}
                    placeholder="如 reports/eval-20261223.json"
                    required
                  />
                </label>
                <label className="admin-field">
                  <span>评测产物 SHA-256（64 位十六进制）*</span>
                  <input
                    value={evalArtifactSha}
                    onChange={(e) => setEvalArtifactSha(e.target.value)}
                    placeholder="64 位小写 sha256 hex"
                    pattern="[0-9a-fA-F]{64}"
                    required
                  />
                </label>
                <label className="admin-field">
                  <span>实测通过率（0.85 - 1.0）*</span>
                  <input
                    type="number"
                    step="0.01"
                    min={0}
                    max={1}
                    value={passRateStr}
                    onChange={(e) => setPassRateStr(e.target.value)}
                    placeholder="填写实测值，不预填"
                    required
                  />
                </label>
              </>
            )}
            <label className="admin-field">
              <span>独立复核人邮箱（reviewed_by，不可等于当前操作人）*</span>
              <input
                value={reviewedBy}
                onChange={(e) => setReviewedBy(e.target.value)}
                placeholder="如 reviewer@corp.local"
                required
              />
            </label>
            <label className="admin-field">
              <span>晋级说明</span>
              <input value={verifyReason} onChange={(e) => setVerifyReason(e.target.value)} placeholder="可选" />
            </label>
            <div style={{ display: 'flex', gap: '0.5rem' }}>
              <button className="admin-btn admin-btn--primary" type="submit" disabled={busy}>
                {selectedRunId ? '凭 EvalRun 验真晋级' : '提交实测评测晋级'}
              </button>
              <button className="admin-btn" type="button" onClick={resetVerifyForm}>
                取消
              </button>
            </div>
          </form>
        )}

        <div className="admin-table" style={{ marginTop: '0.75rem' }}>
          {agents.map((ag) => (
            <div className="admin-row" key={ag.agent_id}>
              <div className="admin-row__main">
                <b>{ag.display_name}</b>
                <small>
                  [{ag.status.toUpperCase()}] · {ag.eval_records?.length ? `评测 ${ag.eval_records.length} 条` : ag.origin === 'baseline_seeded' ? '默认基线卡' : '未评测'} · family={ag.model_family} · {ag.deployment}/{ag.max_data_level} ·
                  执行器：{ag.executor_ref || '—'} · 岗位：{ag.capabilities.join(', ')}
                </small>
                <code>{ag.agent_id}</code>
              </div>
              <div className="admin-row__actions">
                {ag.status === 'candidate' && (
                  <button
                    className="admin-btn"
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      setErr('')
                      setMsg('')
                      setVerifyTargetId(ag.agent_id)
                    }}
                  >
                    填写评测晋级
                  </button>
                )}
                {ag.status === 'verified' && (
                  <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => onQuickActivate(ag.agent_id)}>
                    审批激活
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
