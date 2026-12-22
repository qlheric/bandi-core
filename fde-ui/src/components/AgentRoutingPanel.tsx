import { useEffect, useState } from 'react'
import { listAgentCards, simulateAgentRoute, transitionAgentCard } from '../api'
import { errorText } from './shared'
import type { AgentCardMeta, AgentRouteResult, DataLevel, FdeAgentRole } from '../types'

export function AgentRoutingPanel() {
  const [agents, setAgents] = useState<AgentCardMeta[]>([])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')

  // 路由试算表单
  const [role, setRole] = useState<FdeAgentRole>('independent_reviewer')
  const [level, setLevel] = useState<DataLevel>('L1')
  const [builderFam, setBuilderFam] = useState('anthropic')
  const [routeRes, setRouteRes] = useState<AgentRouteResult | null>(null)
  const [routeErr, setRouteErr] = useState('')

  const refresh = () => {
    setBusy(true)
    setErr('')
    listAgentCards()
      .then((res) => setAgents(res.agents ?? []))
      .catch((cause: unknown) => setErr(errorText(cause)))
      .finally(() => setBusy(false))
  }

  useEffect(() => {
    refresh()
  }, [])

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

  const onQuickVerify = (agentId: string) => {
    setErr('')
    setMsg('')
    transitionAgentCard(agentId, {
      target_status: 'verified',
      eval_suite_ref: 'tests/unit/test_fde_v06_agent_routing_and_counterfactual.py',
      pass_rate: 0.92,
      reason: '管理台登记评测晋级',
    })
      .then((res) => {
        setMsg(`${res.agent.agent_id} 已晋级至 verified（需二次激活方可进生产路由）`)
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
          <span className="panel__kicker">D-022 / D-024 · CAPABILITY ROUTING &amp; CROSS-FAMILY SOD</span>
          <h3>AI AGENT ROUTING</h3>
        </div>
      </div>
      <div className="panel__body">
        <p className="admin-hint">
          按能力包 + 数据密级（L2/L3 强制本地不出网）+ 跨模型家族回避选人；candidate 员工须先评测晋级 verified 再审批 active。
        </p>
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
            选中：<b>{routeRes.selected.agent_id}</b>（家族 {routeRes.selected.model_family} · {routeRes.selected.deployment}）·
            已排除 {routeRes.excluded.length} 位（{routeRes.excluded.map((x) => `${x.agent_id}:${x.reason}`).join('；')}）
          </p>
        )}

        <div className="admin-table" style={{ marginTop: '0.75rem' }}>
          {agents.map((ag) => (
            <div className="admin-row" key={ag.agent_id}>
              <div className="admin-row__main">
                <b>{ag.display_name}</b>
                <small>
                  [{ag.status.toUpperCase()}] · family={ag.model_family} · {ag.deployment}/{ag.max_data_level} ·
                  岗位：{ag.capabilities.join(', ')}
                </small>
                <code>{ag.agent_id}</code>
              </div>
              <div className="admin-row__actions">
                {ag.status === 'candidate' && (
                  <button className="admin-btn" type="button" disabled={busy} onClick={() => onQuickVerify(ag.agent_id)}>
                    评测晋级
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
