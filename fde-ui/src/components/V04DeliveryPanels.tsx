import { useState } from 'react'
import { recordPostLaunchReview, saveDataOpportunityMap, saveScorecard } from '../api'
import { Panel, errorText } from './shared'
import type {
  AdoptionPlan,
  DataLevel,
  EngagementDetail,
  OpportunityAccessMode,
  OpportunitySystemType,
  ScorecardDimensionEntry,
  ScorecardDimensionKey,
} from '../types'

const DIMENSIONS: Array<{ key: ScorecardDimensionKey; label: string; defaultGate: ScorecardDimensionEntry['gate_type'] }> = [
  { key: 'ac', label: 'AC 验收', defaultGate: 'hard_gate' },
  { key: 'dod', label: 'DoD 完成定义', defaultGate: 'hard_gate' },
  { key: 'adoption', label: '业务采用度', defaultGate: 'scorecard' },
  { key: 'value', label: '业务价值', defaultGate: 'post_launch_review' },
  { key: 'risk_compliance', label: '风险与合规', defaultGate: 'scorecard' },
  { key: 'operability', label: '可运维性', defaultGate: 'scorecard' },
  { key: 'economics', label: '投入产出', defaultGate: 'scorecard' },
]

type DimFormState = Record<
  ScorecardDimensionKey,
  { score: string; evidence_level: ScorecardDimensionEntry['evidence_level']; note: string }
>

function initialDimForm(existing?: Record<ScorecardDimensionKey, ScorecardDimensionEntry>): DimFormState {
  const out = {} as DimFormState
  for (const { key } of DIMENSIONS) {
    const prev = existing?.[key]
    out[key] = {
      score: prev && Number.isFinite(prev.score) ? String(prev.score) : '',
      evidence_level: prev?.evidence_level ?? 'E0',
      note: prev?.note ?? '',
    }
  }
  return out
}

export function V04DeliveryPanels({
  detail,
  onChanged,
}: {
  detail: EngagementDetail
  onChanged?: () => void
}) {
  const eid = detail.engagement.engagement_id
  const opp = detail.data_opportunity ?? null
  const valOp = detail.value_operate ?? null
  const rollout = detail.shadow_summary?.rollout
  const quota = detail.change_quota
  const realism = detail.realism_ladder

  // D-029 Data Opportunity Map 快速登记表单
  const [oppOpen, setOppOpen] = useState(false)
  const [srcId, setSrcId] = useState('src-pg-readonly')
  const [srcName, setSrcName] = useState('')
  const [srcType, setSrcType] = useState<OpportunitySystemType>('database')
  const [srcLevel, setSrcLevel] = useState<DataLevel>('L2')
  const [srcAccess, setSrcAccess] = useState<OpportunityAccessMode>('desensitized_export')
  const [srcQual, setSrcQual] = useState('4')
  const [srcVal, setSrcVal] = useState('5')
  const [srcPain, setSrcPain] = useState('')
  const [srcUse, setSrcUse] = useState('')
  const [oppSummary, setOppSummary] = useState('')
  const [oppBusy, setOppBusy] = useState(false)
  const [oppErr, setOppErr] = useState('')

  // v0.7 P1-7：七维逐项填写，严禁单分广播与默认勾选监控/漂移
  const [scOpen, setScOpen] = useState(false)
  const [dimForm, setDimForm] = useState<DimFormState>(() => initialDimForm(valOp?.scorecard?.dimensions))
  const [scGuardrail, setScGuardrail] = useState(
    valOp?.scorecard?.goodhart_guardrails?.[0] ?? '抽样人工复核误报率不超过 5%，禁止仅按吞吐量考核',
  )
  const [adStage, setAdStage] = useState<AdoptionPlan['stage']>(valOp?.scorecard?.adoption_plan?.stage ?? 'assisted')
  const [adWorkflow, setAdWorkflow] = useState(valOp?.scorecard?.adoption_plan?.embedded_workflow ?? 'DBA 慢查询周审工单')
  const [adTarget, setAdTarget] = useState(
    valOp?.scorecard?.adoption_plan && Number.isFinite(valOp.scorecard.adoption_plan.target_rate)
      ? String(valOp.scorecard.adoption_plan.target_rate)
      : '0.7',
  )
  const [opMon, setOpMon] = useState(valOp?.scorecard?.operate_config?.monitoring_enabled ?? false)
  const [opDrift, setOpDrift] = useState(valOp?.scorecard?.operate_config?.drift_check_enabled ?? false)
  const [opReg, setOpReg] = useState(valOp?.scorecard?.operate_config?.regression_suite_ref ?? '')
  const [opSla, setOpSla] = useState(valOp?.scorecard?.operate_config?.sla_target ?? '')
  const [opRb, setOpRb] = useState(valOp?.scorecard?.operate_config?.rollback_runbook_ref ?? '')
  const [scBusy, setScBusy] = useState(false)
  const [scErr, setScErr] = useState('')

  // 30/60/90 天复盘
  const [plrOpen, setPlrOpen] = useState(false)
  const [plrId, setPlrId] = useState('rev-30d-1')
  const [plrWin, setPlrWin] = useState<'30d' | '60d' | '90d'>('30d')
  const [plrRate, setPlrRate] = useState('')
  const [plrVal, setPlrVal] = useState('')
  const [plrReg, setPlrReg] = useState(false)
  const [plrDrift, setPlrDrift] = useState(false)
  const [plrDec, setPlrDec] = useState<'continue' | 'tune' | 'rollback'>('continue')
  const [plrBusy, setPlrBusy] = useState(false)
  const [plrErr, setPlrErr] = useState('')

  const onSaveOpportunity = (event: React.FormEvent) => {
    event.preventDefault()
    if (oppBusy) return
    setOppBusy(true)
    setOppErr('')
    const parsedQual = Number(srcQual)
    const parsedVal = Number(srcVal)
    const existing = opp?.sources ?? []
    const nextSources = [
      ...existing.filter((s) => s.source_id !== srcId.trim()),
      {
        source_id: srcId.trim(),
        name: srcName.trim(),
        system_type: srcType,
        data_level: srcLevel,
        access_mode: srcAccess,
        quality_score: Number.isFinite(parsedQual) ? parsedQual : 3,
        opportunity_score: Number.isFinite(parsedVal) ? parsedVal : 3,
        pain_point: srcPain.trim(),
        proposed_use_case: srcUse.trim(),
        blockers: [],
      },
    ]
    saveDataOpportunityMap(eid, { sources: nextSources, summary: oppSummary.trim() })
      .then(() => {
        setOppOpen(false)
        setSrcName('')
        setSrcPain('')
        setSrcUse('')
        onChanged?.()
      })
      .catch((cause: unknown) => setOppErr(errorText(cause)))
      .finally(() => setOppBusy(false))
  }

  const onSaveScorecard = (event: React.FormEvent) => {
    event.preventDefault()
    if (scBusy) return
    setScErr('')
    const dims = {} as Record<ScorecardDimensionKey, ScorecardDimensionEntry>
    for (const { key, label, defaultGate } of DIMENSIONS) {
      const row = dimForm[key]
      if (row.score.trim() === '') {
        setScErr(`请填写「${label}」实测得分（0-100，不允许空白自动补分）`)
        return
      }
      const parsed = Number(row.score)
      if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100) {
        setScErr(`「${label}」得分必须是 0-100 的数字`)
        return
      }
      dims[key] = {
        score: parsed,
        evidence_level: row.evidence_level,
        gate_type: defaultGate,
        note: row.note.trim(),
      }
    }
    const parsedTarget = Number(adTarget)
    if (adTarget.trim() === '' || !Number.isFinite(parsedTarget) || parsedTarget < 0 || parsedTarget > 1) {
      setScErr('目标采用率必须是 0-1 之间的数字（含 0）')
      return
    }
    setScBusy(true)
    saveScorecard(eid, {
      dimensions: dims,
      goodhart_guardrails: [scGuardrail.trim()],
      adoption_plan: {
        stage: adStage,
        embedded_workflow: adWorkflow.trim(),
        target_rate: parsedTarget,
        current_rate: 0,
      },
      operate_config: {
        monitoring_enabled: opMon,
        regression_suite_ref: opReg.trim(),
        drift_check_enabled: opDrift,
        sla_target: opSla.trim(),
        rollback_runbook_ref: opRb.trim(),
      },
    })
      .then(() => {
        setScOpen(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setScErr(errorText(cause)))
      .finally(() => setScBusy(false))
  }

  const onRecordPlr = (event: React.FormEvent) => {
    event.preventDefault()
    if (plrBusy) return
    const parsedRate = Number(plrRate)
    if (plrRate.trim() === '' || !Number.isFinite(parsedRate) || parsedRate < 0 || parsedRate > 1) {
      setPlrErr('实测采用率必须是 0-1 之间的数字（含 0）')
      return
    }
    setPlrBusy(true)
    setPlrErr('')
    recordPostLaunchReview(eid, {
      review_id: plrId.trim(),
      window: plrWin,
      actual_adoption_rate: parsedRate,
      value_summary: plrVal.trim(),
      regression_passed: plrReg,
      drift_detected: plrDrift,
      decision: plrDec,
    })
      .then(() => {
        setPlrOpen(false)
        setPlrVal('')
        onChanged?.()
      })
      .catch((cause: unknown) => setPlrErr(errorText(cause)))
      .finally(() => setPlrBusy(false))
  }

  return (
    <>
      <Panel
        title="DATA OPPORTUNITY MAP"
        kicker="D-029 · BEFORE ARD"
        action={
          <button className="admin-btn" type="button" onClick={() => setOppOpen((v) => !v)}>
            {oppOpen ? '收起' : '登记数据源'}
          </button>
        }
      >
        {oppErr && <p className="admin-error">保存失败：{oppErr}</p>}
        {opp?.status === 'corrupt' ? (
          <p className="warning">data-opportunity-map.json 损坏（fail-closed，ready_for_ard=false）。</p>
        ) : opp ? (
          <div className="gate-strip">
            <div><span>ARD 就绪</span><b>{opp.ready_for_ard ? 'READY' : 'BLOCKED'}</b></div>
            <div><span>最高密级</span><b>{opp.highest_data_level}</b></div>
            <div><span>可用 / 总数</span><b>{opp.accessible_count} / {opp.source_count}</b></div>
            <div><span>版本</span><b>v{opp.version ?? 1}</b></div>
          </div>
        ) : (
          <p className="note">尚未做 ARD 前数据机会评估（D-029）。缺省密级按 L3 fail-closed。</p>
        )}
        {opp?.top_opportunities?.length ? (
          <ul className="checklist">
            {opp.top_opportunities.map((item) => (
              <li className="is-ok" key={item.source_id}>
                <code>{item.source_id}</code> · <b>{item.name}</b>（{item.data_level} · 优先级 {item.priority_score}）— {item.proposed_use_case}
              </li>
            ))}
          </ul>
        ) : null}
        {oppOpen && (
          <form className="admin-form" onSubmit={onSaveOpportunity}>
            <label className="admin-field">
              <span>SOURCE_ID *</span>
              <input value={srcId} onChange={(e) => setSrcId(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>数据源名称 *</span>
              <input value={srcName} onChange={(e) => setSrcName(e.target.value)} required placeholder="如 订单慢查询日志" />
            </label>
            <div className="admin-field">
              <span>类型 / 密级 / 访问方式</span>
              <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                <select value={srcType} onChange={(e) => setSrcType(e.target.value as OpportunitySystemType)} aria-label="数据源系统类型">
                  <option value="database">database</option>
                  <option value="warehouse">warehouse</option>
                  <option value="api">api</option>
                  <option value="logs">logs</option>
                  <option value="documents">documents</option>
                  <option value="spreadsheet">spreadsheet</option>
                  <option value="other">other</option>
                </select>
                <select value={srcLevel} onChange={(e) => setSrcLevel(e.target.value as DataLevel)} aria-label="数据源密级">
                  <option value="L1">L1</option>
                  <option value="L2">L2</option>
                  <option value="L3">L3</option>
                </select>
                <select value={srcAccess} onChange={(e) => setSrcAccess(e.target.value as OpportunityAccessMode)} aria-label="数据源访问方式">
                  <option value="desensitized_export">desensitized_export</option>
                  <option value="readonly_replica">readonly_replica</option>
                  <option value="api_readonly">api_readonly</option>
                  <option value="blocked">blocked</option>
                </select>
              </div>
            </div>
            <div className="admin-field">
              <span>质量分(1-5) / 机会分(1-5)</span>
              <div style={{ display: 'flex', gap: '0.4rem' }}>
                <input type="number" min={1} max={5} value={srcQual} onChange={(e) => setSrcQual(e.target.value)} aria-label="数据质量分(1-5)" />
                <input type="number" min={1} max={5} value={srcVal} onChange={(e) => setSrcVal(e.target.value)} aria-label="业务机会分(1-5)" />
              </div>
            </div>
            <label className="admin-field">
              <span>业务痛点 *</span>
              <input value={srcPain} onChange={(e) => setSrcPain(e.target.value)} required placeholder="慢查询人工排查耗时 4h" />
            </label>
            <label className="admin-field">
              <span>拟落地用例 *</span>
              <input value={srcUse} onChange={(e) => setSrcUse(e.target.value)} required placeholder="只读索引建议与回放验证" />
            </label>
            <label className="admin-field">
              <span>总体评估摘要</span>
              <input value={oppSummary} onChange={(e) => setOppSummary(e.target.value)} placeholder="可选" />
            </label>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={oppBusy}>
              {oppBusy ? '保存中…' : '保存数据机会地图'}
            </button>
          </form>
        )}
      </Panel>

      <Panel
        title="SCORECARD & OPERATE"
        kicker="D-035 / D-033 / D-037 / D-046"
        action={
          <div style={{ display: 'flex', gap: '0.4rem' }}>
            <button className="admin-btn" type="button" onClick={() => setScOpen((v) => !v)}>
              {scOpen ? '收起记分卡' : '编辑记分卡'}
            </button>
            <button className="admin-btn" type="button" onClick={() => setPlrOpen((v) => !v)}>
              {plrOpen ? '收起复盘' : '+ 30/60/90d 复盘'}
            </button>
          </div>
        }
      >
        {scErr && <p className="admin-error">记分卡失败：{scErr}</p>}
        {plrErr && <p className="admin-error">复盘失败：{plrErr}</p>}
        {rollout && (
          <div className="gate-strip" style={{ marginBottom: '0.5rem' }}>
            <div><span>灰度四段</span><b>{rollout.stages_passed.join(' → ') || '未启动'}</b></div>
            <div><span>下一段</span><b>{rollout.next_stage}</b></div>
            <div><span>不可逆保护</span><b>{rollout.high_risk_irreversible ? '禁自动全量' : '常规'}</b></div>
          </div>
        )}
        {valOp?.status === 'corrupt' ? (
          <p className="warning">记分卡或复盘账本已损坏（fail-closed，operate_readiness=false）。</p>
        ) : valOp?.scorecard ? (
          <div className="gate-strip">
            <div><span>七维均分</span><b>{valOp.scorecard.average_score ?? 0}</b></div>
            <div><span>OPERATE 就绪</span><b>{valOp.operate_readiness ? 'READY' : 'BLOCKED'}</b></div>
            <div><span>ADOPTION</span><b>{valOp.scorecard.adoption_plan?.stage ?? '—'}</b></div>
            <div><span>已复盘窗口</span><b>{valOp.windows_completed.join(' / ') || '无'}</b></div>
          </div>
        ) : (
          <p className="note">尚未配置七维记分卡与 Operate 监控/回归底线（D-035/D-037）。</p>
        )}
        {valOp?.scorecard?.operate_missing?.length ? (
          <p className="warning">Operate 缺口：{valOp.scorecard.operate_missing.join('、')}</p>
        ) : null}
        {quota && (
          <div className="gate-strip" style={{ marginTop: '0.5rem' }}>
            <div><span>D-004 变更配额</span><b>{quota.used_count} / {quota.quota_limit}</b></div>
            <div><span>基线 / 比例</span><b>{quota.baseline_points} · {Math.round(quota.max_change_ratio * 100)}%</b></div>
            <div><span>需重谈范围</span><b>{quota.renegotiation_required ? (quota.exceeded ? '是（已超限）' : '是（已用尽）') : '否'}</b></div>
          </div>
        )}
        {realism && (
          <div className="gate-strip" style={{ marginTop: '0.5rem' }}>
            <div><span>D-019 真实度阶梯</span><b>{realism.current_level}</b></div>
            <div><span>下一阶梯</span><b>{realism.next_level}</b></div>
            <div><span>真实 L3 签认</span><b>{realism.l3_acceptance ? 'TRUE' : 'FALSE'}</b></div>
          </div>
        )}
        {realism?.next_blocker && <p className="note">晋级阻塞：{realism.next_blocker}</p>}
        {scOpen && (
          <form className="admin-form" onSubmit={onSaveScorecard}>
            <div className="admin-field">
              <span>七维逐项实测分（0-100）与证据等级（默认 E0，严禁单分广播）*</span>
              <div style={{ display: 'grid', gap: '0.35rem' }}>
                {DIMENSIONS.map(({ key, label }) => (
                  <div key={key} style={{ display: 'flex', gap: '0.4rem', alignItems: 'center', flexWrap: 'wrap' }}>
                    <span style={{ minWidth: '6.5rem', fontSize: '0.8rem' }}>{label}</span>
                    <input
                      data-dim-score={key}
                      type="number"
                      min={0}
                      max={100}
                      placeholder="0-100"
                      value={dimForm[key].score}
                      onChange={(e) =>
                        setDimForm((prev) => ({
                          ...prev,
                          [key]: { ...prev[key], score: e.target.value },
                        }))
                      }
                      style={{ width: '5rem' }}
                      required
                    />
                    <select
                      data-dim-level={key}
                      value={dimForm[key].evidence_level}
                      onChange={(e) =>
                        setDimForm((prev) => ({
                          ...prev,
                          [key]: {
                            ...prev[key],
                            evidence_level: e.target.value as ScorecardDimensionEntry['evidence_level'],
                          },
                        }))
                      }
                    >
                      <option value="E0">E0</option>
                      <option value="E1">E1</option>
                      <option value="E2">E2</option>
                      <option value="E3">E3</option>
                      <option value="E4">E4</option>
                    </select>
                    <input
                      data-dim-note={key}
                      value={dimForm[key].note}
                      onChange={(e) =>
                        setDimForm((prev) => ({
                          ...prev,
                          [key]: { ...prev[key], note: e.target.value },
                        }))
                      }
                      placeholder="证据依据（可选）"
                      style={{ flex: 1, minWidth: '8rem' }}
                    />
                  </div>
                ))}
              </div>
            </div>
            <label className="admin-field">
              <span>Goodhart 防刷分护栏 *</span>
              <input value={scGuardrail} onChange={(e) => setScGuardrail(e.target.value)} required />
            </label>
            <label className="admin-field">
              <span>Adoption 阶段 / 嵌入工作流 / 目标采用率</span>
              <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                <select value={adStage} onChange={(e) => setAdStage(e.target.value as AdoptionPlan['stage'])}>
                  <option value="assisted">assisted</option>
                  <option value="supervised">supervised</option>
                  <option value="autonomous">autonomous</option>
                </select>
                <input value={adWorkflow} onChange={(e) => setAdWorkflow(e.target.value)} required />
                <input type="number" step="0.05" min={0} max={1} value={adTarget} onChange={(e) => setAdTarget(e.target.value)} required />
              </div>
            </label>
            <label className="admin-field">
              <span>回归套件 / SLA / 回滚手册</span>
              <input value={opReg} onChange={(e) => setOpReg(e.target.value)} placeholder="回归套件引用（如 tests/unit/test_fde_index_advisor.py）" />
              <input value={opSla} onChange={(e) => setOpSla(e.target.value)} placeholder="SLA 目标（如 P95 < 5s / 99.5%）" />
              <input value={opRb} onChange={(e) => setOpRb(e.target.value)} placeholder="回滚手册引用（如 docs/runbook.md#rollback）" />
            </label>
            <div style={{ display: 'flex', gap: '1rem', fontSize: '0.85rem' }}>
              <label><input type="checkbox" data-op-mon="1" checked={opMon} onChange={(e) => setOpMon(e.target.checked)} /> 监控已启用</label>
              <label><input type="checkbox" data-op-drift="1" checked={opDrift} onChange={(e) => setOpDrift(e.target.checked)} /> 漂移检测已启用</label>
            </div>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={scBusy}>
              {scBusy ? '保存中…' : '保存七维记分卡'}
            </button>
          </form>
        )}
        {plrOpen && (
          <form className="admin-form" onSubmit={onRecordPlr}>
            <label className="admin-field">
              <span>REVIEW_ID / 窗口 / 决定</span>
              <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                <input value={plrId} onChange={(e) => setPlrId(e.target.value)} required />
                <select value={plrWin} onChange={(e) => setPlrWin(e.target.value as '30d' | '60d' | '90d')}>
                  <option value="30d">30d</option>
                  <option value="60d">60d</option>
                  <option value="90d">90d</option>
                </select>
                <select value={plrDec} onChange={(e) => setPlrDec(e.target.value as 'continue' | 'tune' | 'rollback')}>
                  <option value="continue">continue</option>
                  <option value="tune">tune</option>
                  <option value="rollback">rollback</option>
                </select>
              </div>
            </label>
            <label className="admin-field">
              <span>实测采用率 (0-1) *</span>
              <input type="number" step="0.05" min={0} max={1} value={plrRate} onChange={(e) => setPlrRate(e.target.value)} placeholder="填写实测值，如 0.75" required />
            </label>
            <label className="admin-field">
              <span>价值兑现摘要 *</span>
              <input value={plrVal} onChange={(e) => setPlrVal(e.target.value)} required placeholder="如 慢查询平均定位时长缩短 60%" />
            </label>
            <div style={{ display: 'flex', gap: '1rem', fontSize: '0.85rem' }}>
              <label><input type="checkbox" checked={plrReg} onChange={(e) => setPlrReg(e.target.checked)} /> 回归通过</label>
              <label><input type="checkbox" checked={plrDrift} onChange={(e) => setPlrDrift(e.target.checked)} /> 发现漂移</label>
            </div>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={plrBusy}>
              {plrBusy ? '提交中…' : '登记运营复盘'}
            </button>
          </form>
        )}
      </Panel>
    </>
  )
}
