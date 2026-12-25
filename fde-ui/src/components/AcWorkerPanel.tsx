import { useEffect, useState } from 'react'
import type React from 'react'
import {
  dispatchAcRun,
  getAcContextPreview,
  listAllowedWorkspaces,
  promoteAcRunToEvidence,
  reviewAcRun,
} from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { errorText, Panel } from './shared'
import { NumberTicker } from '../motion/NumberTicker'
import type { AllowedWorkspaceOption, EngagementDetail } from '../types'

type WorkerMode = 'deterministic_workspace_check' | 'local_readonly_loop' | 'external_cli_receipt'

const MODE_LABELS: Record<WorkerMode, string> = {
  deterministic_workspace_check: '本地确定性工作区核查',
  local_readonly_loop: '私有化本地模型只读循环',
  external_cli_receipt: '外部跨家族 CLI 回执接入（仅 L1）',
}

export function AcWorkerPanel({
  detail,
  initialAcId,
  onChanged,
  onNotify,
}: {
  detail: EngagementDetail
  initialAcId?: string
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const eid = detail.engagement.engagement_id
  const dataLevel = detail.engagement.data_level
  const summary = detail.ac_runs_summary
  const acOptions = detail.acceptance
  const [acId, setAcId] = useState(initialAcId || acOptions[0]?.ac_id || '')
  const [mode, setMode] = useState<WorkerMode>('deterministic_workspace_check')
  const [allowedWorkspaces, setAllowedWorkspaces] = useState<AllowedWorkspaceOption[]>([])
  const [workspace, setWorkspace] = useState('')
  const [customSubdir, setCustomSubdir] = useState('')
  const [instruction, setInstruction] = useState('')
  const [receiptJson, setReceiptJson] = useState('')
  const [previewSha, setPreviewSha] = useState('')
  const [previewPrompt, setPreviewPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [busyStep, setBusyStep] = useState('')
  const [err, setErr] = useState('')
  const [errSeq, setErrSeq] = useState(0)
  const [msg, setMsg] = useState('')
  const { promptAction, modalProps } = useConfirmDialog()

  useEffect(() => {
    let alive = true
    listAllowedWorkspaces(eid)
      .then((res) => {
        if (!alive) return
        setAllowedWorkspaces(res.workspaces ?? [])
      })
      .catch(() => {
        if (!alive) return
        setAllowedWorkspaces([
          {
            workspace_id: '.',
            name: 'engagement-root',
            label: '当前项目受管目录（.）',
            scope: 'engagement_relative',
            readonly: true,
          },
        ])
      })
    return () => {
      alive = false
    }
  }, [eid])

  useEffect(() => {
    if (dataLevel !== 'L1' && mode === 'external_cli_receipt') {
      setMode('deterministic_workspace_check')
    }
  }, [dataLevel, mode])

  useEffect(() => {
    if (initialAcId && acOptions.some((a) => a.ac_id === initialAcId)) {
      setAcId(initialAcId)
    }
  }, [initialAcId, acOptions])

  useEffect(() => {
    if (acOptions.length > 0 && !acOptions.some((a) => a.ac_id === acId)) {
      setAcId(acOptions[0].ac_id)
    }
  }, [detail.engagement.engagement_id, acOptions, acId])

  const runAction = async (stepLabel: string, fn: () => Promise<void>) => {
    if (busy) return
    setBusy(true)
    setBusyStep(stepLabel)
    setErr('')
    setMsg('')
    try {
      await fn()
    } catch (cause: unknown) {
      setErr(errorText(cause))
      setErrSeq((n) => n + 1)
    } finally {
      setBusy(false)
      setBusyStep('')
    }
  }

  const onPreviewContext = () => {
    if (!acId) {
      setErr('请先选择一个验收标准')
      setErrSeq((n) => n + 1)
      return
    }
    void runAction('正在装配四层上下文约束包…', async () => {
      const res = await getAcContextPreview(eid, acId)
      setPreviewSha(res.context_preview.context_sha256)
      setPreviewPrompt(res.context_preview.prompt)
      setMsg(`已装配四层上下文包（上下文指纹 ${res.context_preview.context_sha256.slice(0, 12)}…）`)
    })
  }

  const onDispatch = (event: React.FormEvent) => {
    event.preventDefault()
    if (!acId) {
      setErr('请先选择一个验收标准')
      setErrSeq((n) => n + 1)
      return
    }
    void runAction(`正在执行 ${acId} 受控核查并落盘产物指纹…`, async () => {
      let extReceipt: Record<string, unknown> | undefined
      if (mode === 'external_cli_receipt') {
        try {
          const parsed = JSON.parse(receiptJson)
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
            throw new Error('回执必须是 JSON 对象')
          }
          extReceipt = parsed as Record<string, unknown>
        } catch (parseErr: unknown) {
          throw new Error(`外部回执 JSON 解析失败：${parseErr instanceof Error ? parseErr.message : String(parseErr)}`)
        }
      }
      const resolvedWorkspace =
        workspace === '__custom_relative__' ? customSubdir.trim() : workspace.trim()
      const res = await dispatchAcRun(eid, {
        ac_id: acId,
        mode,
        workspace: resolvedWorkspace || undefined,
        instruction: instruction.trim() || undefined,
        external_receipt: extReceipt,
      })
      const text = `已完成派发 ${res.ac_run.run_id}（构建员工 ${res.ac_run.builder_agent_id} · 模型家族 ${res.ac_run.builder_model_family}）`
      setMsg(text)
      onNotify?.('ok', text)
      setInstruction('')
      onChanged?.()
    })
  }

  const onReview = async (runId: string, decision: 'approved' | 'rejected') => {
    const note = await promptAction({
      kicker: '四眼原则 · 跨家族独立复核',
      title: `${decision === 'approved' ? '批准' : '驳回'} AI 执行结果 ${runId}`,
      description: '输入独立复核意见（复核人身份由服务端按当前已鉴权令牌强制绑定，须使用与派单人不同的独立复核账号）。',
      inputPlaceholder: decision === 'approved' ? '例如：已核对工作区证据与上下文口径一致' : '例如：缺少边界验证，退回补充',
      confirmLabel: decision === 'approved' ? '确认独立复核通过' : '确认驳回',
    })
    if (!note) return
    await runAction(`正在写入 ${runId} 独立复核事件账…`, async () => {
      const res = await reviewAcRun(eid, runId, {
        decision,
        review_note: note,
      })
      const text = `独立复核已写入事件账：${runId}（${res.ac_run.review?.decision === 'approved' ? '通过' : '驳回'} · 复核人 ${res.ac_run.review?.reviewer_actor}）`
      setMsg(text)
      onNotify?.('ok', text)
      onChanged?.()
    })
  }

  const onPromote = (runId: string) => {
    void runAction(`正在将 ${runId} 晋升为不可篡改内部证据…`, async () => {
      const res = await promoteAcRunToEvidence(eid, runId, { kind: 'report' })
      const text = `已转为内部验收证据 ${res.evidence.evidence_id}（默认仅内部可见，已写入事件账）`
      setMsg(text)
      onNotify?.('ok', text)
      onChanged?.()
    })
  }

  const autoRouteExplain =
    dataLevel === 'L1'
      ? `当前密级 ${dataLevel}，默认选用「${MODE_LABELS[mode]}」，可在下方高级选项切换私有化本地模型或外部跨家族回执。`
      : `当前密级 ${dataLevel}，已自动选用「${MODE_LABELS[mode]}」（严格零出网，仅允许本地核查或私有化本地模型，已禁用外部云端回执）。`

  return (
    <Panel
      testId="panel-ac-worker"
      title="按验收标准派发 AI 员工"
      kicker="受控上下文约束执行 · 跨家族独立复核 · 晋升为证据"
    >
      <ActionConfirmModal {...modalProps} />
      {err && <p key={errSeq} className="admin-error is-shake" role="alert">{err}</p>}
      {msg && <p className="admin-ok">{msg}</p>}
      {busy && (
        <div className="step-progress" role="status" aria-live="polite" data-testid="ac-worker-progress">
          <span className="step-progress__label">{busyStep || '正在执行 AI 员工任务…'}</span>
          <span className="step-progress__track" aria-hidden="true">
            <i className="step-progress__scan" />
          </span>
        </div>
      )}
      {summary?.status === 'corrupt' && (
        <p className="admin-error">AI 执行账本完整性异常（已阻断）：{summary.error}</p>
      )}

      <div className="gate-strip mb-sm">
        <div><span>累计派单</span><b><NumberTicker value={summary?.total_count ?? 0} /></b></div>
        <div><span>待独立复核</span><b><NumberTicker value={summary?.pending_review_count ?? 0} /></b></div>
        <div><span>复核通过</span><b><NumberTicker value={summary?.approved_count ?? 0} /></b></div>
        <div><span>已转为证据</span><b><NumberTicker value={summary?.promoted_count ?? 0} /></b></div>
      </div>

      {acOptions.length > 0 ? (
        <form className="admin-form mb-md" onSubmit={onDispatch} data-testid="ac-worker-form">
          <div className="form-grid-2 admin-field--full">
            <label className="admin-field">
              <span>目标验收标准 *</span>
              <select value={acId} onChange={(e) => setAcId(e.target.value)} required data-testid="ac-worker-ac-select">
                {acOptions.map((ac) => (
                  <option key={ac.ac_id} value={ac.ac_id}>
                    {ac.ac_id} · {ac.statement.slice(0, 36)}
                  </option>
                ))}
              </select>
            </label>
            <label className="admin-field">
              <span>补充任务指令（可选）</span>
              <input
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                placeholder="例如：核对回测是否存在前视数据泄漏"
              />
            </label>
          </div>

          <p className="note admin-field--full" data-testid="ac-worker-auto-route-hint">
            {autoRouteExplain}
          </p>

          <details className="admin-field--full advanced-disclosure" data-testid="ac-worker-advanced">
            <summary className="summary-toggle">高级执行选项（切换执行模式 / 挂载只读工作区）</summary>
            <div className="form-grid-2 mt-xs">
              <label className="admin-field">
                <span>执行模式（当前密级 {dataLevel}）</span>
                <select
                  value={mode}
                  onChange={(e) => setMode(e.target.value as WorkerMode)}
                  data-testid="ac-worker-mode-select"
                >
                  <option value="deterministic_workspace_check">本地确定性工作区核查（全密级）</option>
                  <option value="local_readonly_loop">私有化本地模型只读循环（零出网）</option>
                  <option value="external_cli_receipt" disabled={dataLevel !== 'L1'}>
                    外部跨家族 CLI 回执接入（仅 L1 允许）
                  </option>
                </select>
              </label>

              {mode !== 'external_cli_receipt' && (
                <label className="admin-field">
                  <span>白名单只读工作区（{mode === 'local_readonly_loop' ? '必填' : '可选'}）</span>
                  <select
                    value={workspace}
                    onChange={(e) => setWorkspace(e.target.value)}
                    required={mode === 'local_readonly_loop'}
                    aria-label="选择 AC 执行只读工作区"
                  >
                    <option value="">
                      {mode === 'local_readonly_loop' ? '请选择白名单只读工作区…' : '（不挂载外部目录，仅按台账核查）'}
                    </option>
                    {allowedWorkspaces.map((ws) => (
                      <option key={ws.workspace_id} value={ws.workspace_id}>
                        {ws.label}
                      </option>
                    ))}
                    <option value="__custom_relative__">自定义当前项目内相对子目录…</option>
                  </select>
                </label>
              )}

              {mode !== 'external_cli_receipt' && workspace === '__custom_relative__' && (
                <label className="admin-field admin-field--full">
                  <span>项目内安全相对子目录 *</span>
                  <input
                    value={customSubdir}
                    onChange={(e) => setCustomSubdir(e.target.value)}
                    placeholder="例如 repo 或 src（仅允许项目内相对路径）"
                    required
                  />
                </label>
              )}

              {mode === 'external_cli_receipt' && (
                <label className="admin-field admin-field--full">
                  <span>L1 外部跨家族回执 JSON（含 summary / artifact_ref / artifact_sha256）*</span>
                  <textarea
                    rows={3}
                    value={receiptJson}
                    onChange={(e) => setReceiptJson(e.target.value)}
                    placeholder='{"summary":"...","artifact_ref":"reports/ac1.md","artifact_sha256":"<64位十六进制>","facts_cited":["..."]}'
                    required
                  />
                </label>
              )}
            </div>
          </details>

          <div className="admin-row__actions admin-field--full">
            <button className="admin-btn" type="button" disabled={busy} onClick={onPreviewContext}>
              预览四层上下文包
            </button>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={busy} data-testid="ac-worker-dispatch-btn">
              {busy ? '正在执行…' : '派发 AI 员工'}
            </button>
          </div>
          {previewPrompt && (
            <details open className="admin-field--full mt-xs">
              <summary className="summary-toggle">
                上下文约束包预览（上下文指纹{' '}
                <code title={previewSha}>{previewSha.slice(0, 16)}…</code>，悬停查看完整哈希）
              </summary>
              <pre className="code-preview">{previewPrompt}</pre>
            </details>
          )}
        </form>
      ) : (
        <p className="note">请先在「02 资料与需求」创建需求契约与验收标准后再派发 AI 员工。</p>
      )}

      <div className="admin-table">
        {(summary?.runs ?? []).map((run) => {
          const crossFamilyVerified = Boolean(
            run.review &&
              run.review.reviewer_model_family &&
              run.review.reviewer_model_family !== run.builder_model_family,
          )
          return (
            <div className="admin-row row-top" key={run.run_id} data-testid={`ac-run-row-${run.run_id}`}>
              <div className="admin-row__main">
                <div className="inbox-row__head">
                  <b>
                    {run.ac_id} · {run.run_id}
                  </b>
                  <span className="pill">{MODE_LABELS[run.mode as WorkerMode] ?? run.mode}</span>
                  {crossFamilyVerified && (
                    <span className="pill pill--ok" title="金融四眼原则：构建模型家族与独立复核模型家族相互回避">
                      四眼双家族：{run.builder_model_family} ≠ {run.review?.reviewer_model_family}
                    </span>
                  )}
                </div>
                <small>
                  构建员工：{run.builder_agent_id}（{run.builder_model_family}） ·{' '}
                  <span title={`完整上下文 SHA-256：${run.context_sha256}`}>
                    上下文指纹 <code>{run.context_sha256.slice(0, 10)}…</code>
                  </span>{' '}
                  ·{' '}
                  <span title={`完整产物 SHA-256：${run.artifact_sha256}`}>
                    产物指纹 <code>{run.artifact_sha256.slice(0, 10)}…</code>
                  </span>
                </small>
                <small>执行摘要：{run.summary}</small>
                <small>
                  三态结论：核实事实 {run.findings.facts_cited.length} · 暂时推测 {run.findings.assumptions.length} · 待确认问题 {run.findings.open_questions.length}
                </small>
                {run.review && (
                  <small>
                    独立复核：{run.review.decision === 'approved' ? '已通过' : '已驳回'} · 复核人 {run.review.reviewer_actor}（
                    {run.review.reviewer_agent_id}/{run.review.reviewer_model_family}） · 事件 {run.review.event_id}
                  </small>
                )}
                {run.promoted_evidence_id && (
                  <small className="text-ok">已转为内部证据：{run.promoted_evidence_id}</small>
                )}
              </div>
              <div className="admin-row__actions actions-col">
                {run.status === 'completed' && !run.promoted_evidence_id && (!run.review || run.review.decision === 'rejected') && (
                  <>
                    <button
                      className="admin-btn admin-btn--primary"
                      type="button"
                      disabled={busy}
                      onClick={() => void onReview(run.run_id, 'approved')}
                    >
                      独立复核通过
                    </button>
                    <button
                      className="admin-btn"
                      type="button"
                      disabled={busy}
                      onClick={() => void onReview(run.run_id, 'rejected')}
                    >
                      驳回
                    </button>
                  </>
                )}
                {run.review?.decision === 'approved' && !run.promoted_evidence_id && (
                  <button
                    className="admin-btn admin-btn--primary"
                    type="button"
                    disabled={busy}
                    onClick={() => onPromote(run.run_id)}
                  >
                    转为证据
                  </button>
                )}
              </div>
            </div>
          )
        })}
        {!(summary?.runs?.length) && <p className="note">尚无验收标准级 AI 员工执行记录。</p>}
      </div>
    </Panel>
  )
}
