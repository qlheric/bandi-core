import { useCallback, useEffect, useRef, useState } from 'react'
import type React from 'react'
import {
  compileGoldenCase,
  listEvalRuns,
  listGoldenCases,
  listShadowDiffs,
  runShadowDiff,
} from '../api'
import type {
  AcWorkerRun,
  AllowedWorkspaceOption,
  EvalRunIndexEntry,
  GoldenEvalCase,
  GoldenSourceType,
  ShadowDiffReport,
  ShadowDiffTrajectoryDrift,
} from '../types'
import { errorText } from './shared'

const SOURCE_TYPE_LABELS: Record<string, string> = {
  ac_run_failure: 'AC 执行失败 / 驳回',
  portal_cr_rejection: '客户 CR 驳回 / 高危变更',
  field_discovery_conflict: '现场摸底 SOP 冲突 / 注入预警',
  sla_log_anomaly: 'SLA 延迟 / 5xx 异常',
  manual: '手工登记',
}

function pct(val: number): string {
  return `${Math.round(val * 1000) / 10}%`
}

function formatTrajectoryDrift(item: ShadowDiffTrajectoryDrift | string): string {
  if (typeof item === 'string') return item
  const cid = item.case_id || 'unknown'
  if (item.kind === 'tool_set_drift') {
    const added = item.added_tools?.length ? `+${item.added_tools.join(',')}` : ''
    const removed = item.removed_tools?.length ? `-${item.removed_tools.join(',')}` : ''
    return `${cid} 工具漂移(${[added, removed].filter(Boolean).join(' ')})`
  }
  if (item.kind === 'step_inflation') {
    return `${cid} 步数膨胀(${item.steps_before ?? '?'}→${item.steps_after ?? '?'})`
  }
  if (item.kind === 'new_tool_not_allowed_attempt') {
    return `${cid} 新增越权工具尝试`
  }
  return `${cid}: ${item.kind}`
}

/**
 * 懒加载黄金回归集与 5 维盲态 Shadow-Diff 面板（v4.2.0 Wave 3）：
 * - 通过 React.lazy 按需加载，零首包体积增重；
 * - 一键从 4 类失败源编译脱敏黄金用例，执行 Before vs After 盲态影子对比并阻断任何新增退化。
 */
export function GoldenShadowEvalPanel({
  engagementId,
  runs,
  allowedWorkspaces,
  initialSourceRunId = '',
  onNotify,
}: {
  engagementId: string
  runs: AcWorkerRun[]
  allowedWorkspaces: AllowedWorkspaceOption[]
  initialSourceRunId?: string
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [goldenCases, setGoldenCases] = useState<GoldenEvalCase[]>([])
  const [shadowDiffs, setShadowDiffs] = useState<ShadowDiffReport[]>([])
  const [evalRuns, setEvalRuns] = useState<EvalRunIndexEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')

  const [sourceType, setSourceType] = useState<Exclude<GoldenSourceType, 'manual'>>('ac_run_failure')
  const [sourceId, setSourceId] = useState(initialSourceRunId)
  const [targetPath, setTargetPath] = useState('')
  const [forbiddenText, setForbiddenText] = useState('')
  const [metricPath, setMetricPath] = useState('latency_p95_ms')
  const [maxThreshold, setMaxThreshold] = useState('200')

  const [baselineRunId, setBaselineRunId] = useState('')
  const [candidateMode, setCandidateMode] = useState<'run' | 'workspace'>('run')
  const [candidateRunId, setCandidateRunId] = useState('')
  const [candidateWorkspace, setCandidateWorkspace] = useState('.')

  const reqSeqRef = useRef(0)
  const seededRef = useRef(false)

  useEffect(() => {
    seededRef.current = false
    setBaselineRunId('')
    setCandidateRunId('')
  }, [engagementId])

  useEffect(() => {
    if (initialSourceRunId) {
      setSourceType('ac_run_failure')
      setSourceId(initialSourceRunId)
    }
  }, [initialSourceRunId])

  const loadAll = useCallback(async () => {
    const seq = ++reqSeqRef.current
    setLoading(true)
    setErr('')
    try {
      const [gRes, dRes, eRes] = await Promise.all([
        listGoldenCases(engagementId),
        listShadowDiffs(engagementId),
        listEvalRuns(engagementId).catch(() => ({
          engagement_id: engagementId,
          eval_summary: { runs: [] as EvalRunIndexEntry[] },
        })),
      ])
      if (reqSeqRef.current !== seq) return
      setGoldenCases(gRes.golden_cases ?? [])
      setShadowDiffs(dRes.shadow_diffs ?? [])
      // 后端 summarize_eval_runs 按追加顺序返回（旧→新），此处反转为新→旧供展示与默认选型
      const eRunsNewestFirst = [...(eRes.eval_summary?.runs ?? [])].reverse()
      setEvalRuns(eRunsNewestFirst)
      if (!seededRef.current && eRunsNewestFirst.length > 0) {
        seededRef.current = true
        if (eRunsNewestFirst.length >= 2) {
          setCandidateRunId((cur) => cur || eRunsNewestFirst[0].run_id)
          setBaselineRunId((cur) => cur || eRunsNewestFirst[1].run_id)
        } else {
          setBaselineRunId((cur) => cur || eRunsNewestFirst[0].run_id)
        }
      }
    } catch (cause: unknown) {
      if (reqSeqRef.current !== seq) return
      setErr(errorText(cause))
    } finally {
      if (reqSeqRef.current === seq) setLoading(false)
    }
  }, [engagementId])

  useEffect(() => {
    void loadAll()
    return () => {
      reqSeqRef.current += 1
    }
  }, [loadAll])

  const failedRuns = runs.filter((r) => r.status === 'failed' || r.review?.decision === 'rejected')

  const onCompile = async (ev: React.FormEvent) => {
    ev.preventDefault()
    if (busy) return
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      const parsedThreshold =
        sourceType === 'sla_log_anomaly' && maxThreshold.trim() !== ''
          ? Number(maxThreshold)
          : undefined
      const res = await compileGoldenCase(engagementId, {
        source_type: sourceType,
        source_id: sourceId.trim() || undefined,
        target_path: targetPath.trim() || undefined,
        forbidden_text: forbiddenText.trim() || undefined,
        metric_path: sourceType === 'sla_log_anomaly' ? metricPath.trim() || undefined : undefined,
        max_threshold:
          parsedThreshold !== undefined && Number.isFinite(parsedThreshold) ? parsedThreshold : undefined,
      })
      const label = res.idempotent
        ? `命中幂等指纹，已复用既有黄金用例 ${res.golden_case.case_id}`
        : `已编译脱敏黄金用例 ${res.golden_case.case_id}（SHA ${res.golden_case.compiled_sha256.slice(0, 12)}…）`
      setMsg(label)
      onNotify?.('ok', label)
      await loadAll()
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onRunShadowDiff = async (ev: React.FormEvent) => {
    ev.preventDefault()
    if (busy || !baselineRunId.trim()) return
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      const res = await runShadowDiff(engagementId, {
        baseline_run_id: baselineRunId.trim(),
        candidate_run_id: candidateMode === 'run' ? candidateRunId.trim() || undefined : undefined,
        candidate_workspace: candidateMode === 'workspace' ? candidateWorkspace.trim() || '.' : undefined,
      })
      const sd = res.shadow_diff
      const text = sd.regression_blocked
        ? `Shadow-Diff ${sd.diff_id} 检出退化并阻断放行（新增失败 ${sd.newly_failed_cases.length} 项）`
        : `Shadow-Diff ${sd.diff_id} 完成：${sd.verdict}（${pct(sd.pass_rate_before)} → ${pct(sd.pass_rate_after)}）`
      setMsg(text)
      onNotify?.(sd.regression_blocked ? 'error' : 'ok', text)
      await loadAll()
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="ops-card mt-md" data-testid="golden-shadow-eval-panel">
      <div className="row-between">
        <div>
          <strong>失败沉淀黄金回归集 × 5 维盲态 Shadow-Diff 防退化门禁</strong>
          <div className="note">
            零 LLM 确定性断言 · 53/53 零共享盘 HA · 任一新增失败或缺失基线用例即硬阻断（REGRESSION_BLOCKED）。
          </div>
        </div>
        <button type="button" className="ghost-btn" disabled={loading || busy} onClick={() => void loadAll()}>
          {loading ? '同步中…' : '刷新账本'}
        </button>
      </div>

      {err && <p className="admin-error mt-xs" role="alert">{err}</p>}
      {msg && <p className="admin-ok mt-xs">{msg}</p>}

      <div className="form-grid-2 mt-sm">
        <form className="admin-form" onSubmit={onCompile} data-testid="golden-compile-form">
          <b>① 从失败来源一键沉淀黄金用例</b>
          <label className="admin-field">
            <span>失败来源类型</span>
            <select
              value={sourceType}
              disabled={busy}
              onChange={(e) => setSourceType(e.target.value as Exclude<GoldenSourceType, 'manual'>)}
              data-testid="golden-source-type-select"
            >
              <option value="ac_run_failure">{SOURCE_TYPE_LABELS.ac_run_failure}</option>
              <option value="portal_cr_rejection">{SOURCE_TYPE_LABELS.portal_cr_rejection}</option>
              <option value="field_discovery_conflict">{SOURCE_TYPE_LABELS.field_discovery_conflict}</option>
              <option value="sla_log_anomaly">{SOURCE_TYPE_LABELS.sla_log_anomaly}</option>
            </select>
          </label>
          <label className="admin-field">
            <span>来源记录 ID（AC Run / CR / 摸底报告 ID）</span>
            <input
              value={sourceId}
              disabled={busy}
              onChange={(e) => setSourceId(e.target.value)}
              placeholder={failedRuns[0]?.run_id || '例如 acrun_xxxx 或 CR-xxxx'}
              data-testid="golden-source-id-input"
            />
          </label>
          {failedRuns.length > 0 && sourceType === 'ac_run_failure' && (
            <div className="ops-chips">
              {failedRuns.slice(0, 4).map((r) => (
                <button
                  key={r.run_id}
                  type="button"
                  className="ghost-btn"
                  disabled={busy}
                  onClick={() => setSourceId(r.run_id)}
                >
                  选用 {r.ac_id} ({r.run_id.slice(-6)})
                </button>
              ))}
            </div>
          )}
          <div className="form-grid-2">
            <label className="admin-field">
              <span>校验目标文件（可选）</span>
              <input
                value={targetPath}
                disabled={busy}
                onChange={(e) => setTargetPath(e.target.value)}
                placeholder="例如 report.json"
              />
            </label>
            {sourceType === 'sla_log_anomaly' ? (
              <label className="admin-field">
                <span>指标路径 / 上界阈值</span>
                <div className="ops-actions">
                  <input
                    value={metricPath}
                    disabled={busy}
                    onChange={(e) => setMetricPath(e.target.value)}
                    placeholder="latency_p95_ms"
                  />
                  <input
                    type="number"
                    value={maxThreshold}
                    disabled={busy}
                    onChange={(e) => setMaxThreshold(e.target.value)}
                    style={{ maxWidth: 84 }}
                  />
                </div>
              </label>
            ) : (
              <label className="admin-field">
                <span>负向禁词（可选，严拒含 PII/密钥）</span>
                <input
                  value={forbiddenText}
                  disabled={busy}
                  onChange={(e) => setForbiddenText(e.target.value)}
                  placeholder="例如 UNVERIFIED_LEAK"
                />
              </label>
            )}
          </div>
          <button
            type="submit"
            className="admin-btn admin-btn--primary"
            disabled={busy}
            data-testid="golden-compile-submit-btn"
          >
            {busy ? '编译脱敏中…' : '编译并入库黄金用例'}
          </button>
        </form>

        <form className="admin-form" onSubmit={onRunShadowDiff} data-testid="shadow-diff-form">
          <b>② 执行 5 维盲态 Shadow-Diff 对比</b>
          <label className="admin-field">
            <span>基线 EvalRun ID *</span>
            <input
              list={`eval-runs-${engagementId}`}
              value={baselineRunId}
              disabled={busy}
              onChange={(e) => setBaselineRunId(e.target.value)}
              placeholder="输入或选择基线 EvalRun ID"
              required
              data-testid="shadow-diff-baseline-input"
            />
            <datalist id={`eval-runs-${engagementId}`}>
              {evalRuns.map((er) => (
                <option key={er.run_id} value={er.run_id}>
                  {er.suite_name} ({pct(er.pass_rate)})
                </option>
              ))}
            </datalist>
          </label>
          <div className="ops-actions">
            <button
              type="button"
              className={`ghost-btn ${candidateMode === 'run' ? 'admin-btn--primary' : ''}`}
              disabled={busy}
              onClick={() => setCandidateMode('run')}
            >
              对比候选 EvalRun
            </button>
            <button
              type="button"
              className={`ghost-btn ${candidateMode === 'workspace' ? 'admin-btn--primary' : ''}`}
              disabled={busy}
              onClick={() => setCandidateMode('workspace')}
            >
              直接在工作区实跑候选
            </button>
          </div>
          {candidateMode === 'run' ? (
            <label className="admin-field">
              <span>候选 EvalRun ID *</span>
              <input
                list={`eval-runs-${engagementId}`}
                value={candidateRunId}
                disabled={busy}
                onChange={(e) => setCandidateRunId(e.target.value)}
                placeholder="输入或选择候选 EvalRun ID"
                required
                data-testid="shadow-diff-candidate-input"
              />
            </label>
          ) : (
            <label className="admin-field">
              <span>白名单候选工作区</span>
              <select
                value={candidateWorkspace}
                disabled={busy}
                onChange={(e) => setCandidateWorkspace(e.target.value)}
                data-testid="shadow-diff-workspace-select"
              >
                <option value=".">当前项目受管目录（.）</option>
                {allowedWorkspaces.map((w) => (
                  <option key={w.workspace_id} value={w.workspace_id}>
                    {w.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="submit"
            className="admin-btn admin-btn--primary"
            disabled={busy || !baselineRunId.trim()}
            data-testid="shadow-diff-submit-btn"
          >
            {busy ? '盲态对拍中…' : '运行 5 维 Shadow-Diff 回归门禁'}
          </button>
        </form>
      </div>

      <div className="mt-sm" data-testid="golden-cases-list">
        <small className="muted">已验真黄金回归用例（{goldenCases.length} 条）</small>
        {goldenCases.length === 0 ? (
          <p className="note mt-xs">尚无黄金回归用例，可从上方失败源一键沉淀。</p>
        ) : (
          <div className="ops-chips mt-xs">
            {goldenCases.slice(0, 8).map((gc) => {
              const assertCount = Array.isArray(gc.eval_case?.assertions) ? gc.eval_case.assertions.length : 0
              return (
                <span key={gc.case_id} className="pill" title={`compiled_sha256: ${gc.compiled_sha256}`}>
                  {gc.case_id} · {SOURCE_TYPE_LABELS[gc.source_type] || gc.source_type} · {assertCount} 断言 ·{' '}
                  <code>{gc.compiled_sha256.slice(0, 8)}</code>
                </span>
              )
            })}
          </div>
        )}
      </div>

      <div className="mt-sm" data-testid="shadow-diff-cards">
        <small className="muted">盲态 Shadow-Diff 对比账本（{shadowDiffs.length} 份）</small>
        {shadowDiffs.length === 0 ? (
          <p className="note mt-xs">尚无 Shadow-Diff 对比报告。</p>
        ) : (
          <div className="admin-table mt-xs">
            {shadowDiffs.slice(0, 5).map((sd) => (
              <div className="admin-row row-top" key={sd.diff_id} data-testid={`shadow-diff-row-${sd.diff_id}`}>
                <div className="admin-row__main">
                  <div className="inbox-row__head">
                    <b>{sd.diff_id}</b>
                    <span
                      className={`pill ${
                        sd.regression_blocked
                          ? 'pill--bad'
                          : sd.verdict === 'IMPROVED'
                            ? 'pill--ok'
                            : 'pill--warn'
                      }`}
                    >
                      {sd.regression_blocked ? 'REGRESSION_BLOCKED（硬阻断）' : sd.verdict}
                    </span>
                    <span className="pill">
                      通过率：{pct(sd.pass_rate_before)} → {pct(sd.pass_rate_after)}（
                      {sd.pass_rate_delta >= 0 ? '+' : ''}
                      {pct(sd.pass_rate_delta)}）
                    </span>
                  </div>
                  <small>
                    基线 {sd.baseline_run_id} vs 候选 {sd.candidate_run_id} · 新增失败 {sd.newly_failed_cases.length} · 新修通过 {sd.newly_fixed_cases.length}
                    {sd.latency_delta_ms !== null ? ` · 耗时变化 ${sd.latency_delta_ms >= 0 ? '+' : ''}${sd.latency_delta_ms}ms` : ''}
                    {sd.token_cost_delta !== null ? ` · Token 变化 ${sd.token_cost_delta >= 0 ? '+' : ''}${sd.token_cost_delta}` : ''}
                  </small>
                  {sd.newly_failed_cases.length > 0 && (
                    <small className="admin-error">退化用例：{sd.newly_failed_cases.join(', ')}</small>
                  )}
                  {sd.trajectory_drift_findings.length > 0 && (
                    <small>
                      轨迹漂移：{sd.trajectory_drift_findings.slice(0, 3).map(formatTrajectoryDrift).join('；')}
                    </small>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  )
}

export default GoldenShadowEvalPanel
