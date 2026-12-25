import { useEffect, useState } from 'react'
import {
  dispatchAcRun,
  getAcContextPreview,
  listAllowedWorkspaces,
  promoteAcRunToEvidence,
  reviewAcRun,
} from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { errorText, Panel } from './shared'
import type { AllowedWorkspaceOption, EngagementDetail } from '../types'

export function AcWorkerPanel({
  detail,
  initialAcId,
  onChanged,
}: {
  detail: EngagementDetail
  initialAcId?: string
  onChanged?: () => void
}) {
  const eid = detail.engagement.engagement_id
  const summary = detail.ac_runs_summary
  const acOptions = detail.acceptance
  const [acId, setAcId] = useState(initialAcId || acOptions[0]?.ac_id || '')
  const [mode, setMode] = useState<'deterministic_workspace_check' | 'local_readonly_loop' | 'external_cli_receipt'>(
    'deterministic_workspace_check',
  )
  const [allowedWorkspaces, setAllowedWorkspaces] = useState<AllowedWorkspaceOption[]>([])
  const [workspace, setWorkspace] = useState('')
  const [customSubdir, setCustomSubdir] = useState('')
  const [instruction, setInstruction] = useState('')
  const [receiptJson, setReceiptJson] = useState('')
  const [previewSha, setPreviewSha] = useState('')
  const [previewPrompt, setPreviewPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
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
    if (initialAcId && acOptions.some((a) => a.ac_id === initialAcId)) {
      setAcId(initialAcId)
    }
  }, [initialAcId, acOptions])

  useEffect(() => {
    if (acOptions.length > 0 && !acOptions.some((a) => a.ac_id === acId)) {
      setAcId(acOptions[0].ac_id)
    }
  }, [detail.engagement.engagement_id, acOptions, acId])

  const runAction = async (fn: () => Promise<void>) => {
    if (busy) return
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      await fn()
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onPreviewContext = () => {
    if (!acId) {
      setErr('请先选择一个 AC')
      return
    }
    void runAction(async () => {
      const res = await getAcContextPreview(eid, acId)
      setPreviewSha(res.context_preview.context_sha256)
      setPreviewPrompt(res.context_preview.prompt)
      setMsg(`已装配四层上下文包（context_sha256=${res.context_preview.context_sha256.slice(0, 12)}…）`)
    })
  }

  const onDispatch = (event: React.FormEvent) => {
    event.preventDefault()
    if (!acId) {
      setErr('请先选择一个 AC')
      return
    }
    void runAction(async () => {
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
      setMsg(
        `已派发并完成 ${res.ac_run.run_id}（agent=${res.ac_run.builder_agent_id}/${res.ac_run.builder_model_family}，ctx=${res.ac_run.context_sha256.slice(0, 12)}）`,
      )
      setInstruction('')
      onChanged?.()
    })
  }

  const onReview = async (runId: string, decision: 'approved' | 'rejected') => {
    const note = await promptAction({
      kicker: 'INDEPENDENT REVIEW SIGN-OFF (SoD)',
      title: `${decision === 'approved' ? '批准' : '驳回'} AC 执行 ${runId}`,
      description: '输入独立复核意见（复核人身份由服务端按当前已鉴权令牌强制绑定，须使用与派单人不同的独立 reviewer/lead 账号登录）。',
      inputPlaceholder: decision === 'approved' ? '例如：已核对工作区证据与上下文口径一致' : '例如：缺少边界验证，退回补充',
      confirmLabel: decision === 'approved' ? '确认独立复核通过' : '确认驳回',
    })
    if (!note) return
    await runAction(async () => {
      const res = await reviewAcRun(eid, runId, {
        decision,
        review_note: note,
      })
      setMsg(
        `复核已写入事件账：${runId} (${res.ac_run.review?.decision} · ${res.ac_run.review?.reviewer_actor} · ${res.ac_run.review?.reviewer_agent_id}/${res.ac_run.review?.reviewer_model_family})`,
      )
      onChanged?.()
    })
  }

  const onPromote = (runId: string) => {
    void runAction(async () => {
      const res = await promoteAcRunToEvidence(eid, runId, { kind: 'report' })
      setMsg(`已晋升为内部 AC 绑定证据 ${res.evidence.evidence_id}（visibility=internal，已入事件账）`)
      onChanged?.()
    })
  }

  return (
    <Panel
      title="AC AI WORKER & CROSS-FAMILY REVIEW"
      kicker="v2.0 · CONTEXT-CONSTRAINED EXECUTION -> SoD -> EVIDENCE"
    >
      <ActionConfirmModal {...modalProps} />
      {err && <p className="admin-error">{err}</p>}
      {msg && <p className="admin-ok">{msg}</p>}
      {summary?.status === 'corrupt' && (
        <p className="admin-error">ac-runs 账本完整性异常（fail-closed）：{summary.error}</p>
      )}

      <div className="gate-strip mb-sm">
        <div><span>总派单</span><b>{summary?.total_count ?? 0}</b></div>
        <div><span>待独立复核</span><b>{summary?.pending_review_count ?? 0}</b></div>
        <div><span>复核通过</span><b>{summary?.approved_count ?? 0}</b></div>
        <div><span>已晋升证据</span><b>{summary?.promoted_count ?? 0}</b></div>
      </div>

      {acOptions.length > 0 ? (
        <form className="admin-form mb-md" onSubmit={onDispatch}>
          <div className="form-grid-2 admin-field--full">
            <label className="admin-field">
              <span>目标 AC *</span>
              <select value={acId} onChange={(e) => setAcId(e.target.value)} required>
                {acOptions.map((ac) => (
                  <option key={ac.ac_id} value={ac.ac_id}>
                    {ac.ac_id} · {ac.statement.slice(0, 36)}
                  </option>
                ))}
              </select>
            </label>
            <label className="admin-field">
              <span>受控执行模式（当前密级 {detail.engagement.data_level}）</span>
              <select
                value={mode}
                onChange={(e) =>
                  setMode(e.target.value as 'deterministic_workspace_check' | 'local_readonly_loop' | 'external_cli_receipt')
                }
              >
                <option value="deterministic_workspace_check">确定性囚禁只读工作区核查（全密级）</option>
                <option value="local_readonly_loop">私有化本地模型囚禁工具循环（worker:local-*）</option>
                <option value="external_cli_receipt" disabled={detail.engagement.data_level !== 'L1'}>
                  外部跨家族 CLI 候选回执（仅 L1 允许）
                </option>
              </select>
            </label>
          </div>
          {mode !== 'external_cli_receipt' ? (
            <div className="form-grid-2 admin-field--full">
              <label className="admin-field">
                <span>白名单只读工作区（{mode === 'local_readonly_loop' ? '必填' : '可选'}）</span>
                <select
                  value={workspace}
                  onChange={(e) => setWorkspace(e.target.value)}
                  required={mode === 'local_readonly_loop'}
                  aria-label="选择 AC 执行只读工作区"
                >
                  <option value="">{mode === 'local_readonly_loop' ? '请选择白名单只读工作区…' : '（不挂载外部目录，仅按台账核查）'}</option>
                  {allowedWorkspaces.map((ws) => (
                    <option key={ws.workspace_id} value={ws.workspace_id}>
                      {ws.label}
                    </option>
                  ))}
                  <option value="__custom_relative__">自定义当前项目内相对子目录…</option>
                </select>
              </label>
              <label className="admin-field">
                <span>补充任务指令（可选）</span>
                <input value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="例如 核对回测无前视泄漏证据" />
              </label>
              {workspace === '__custom_relative__' && (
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
            </div>
          ) : (
            <label className="admin-field admin-field--full">
              <span>L1 外部跨家族 CLI 回执 JSON（含 summary / artifact_ref / artifact_sha256）*</span>
              <textarea
                rows={3}
                value={receiptJson}
                onChange={(e) => setReceiptJson(e.target.value)}
                placeholder='{"summary":"...","artifact_ref":"reports/ac1.md","artifact_sha256":"<64hex>","facts_cited":["..."]}'
                required
              />
            </label>
          )}
          <div className="admin-row__actions admin-field--full">
            <button className="admin-btn" type="button" disabled={busy} onClick={onPreviewContext}>
              预览四层上下文包
            </button>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={busy}>
              {busy ? '派发执行中…' : '按 AC 派发 AI 员工'}
            </button>
          </div>
          {previewPrompt && (
            <details open className="admin-field--full mt-xs">
              <summary className="summary-toggle">
                上下文约束包预览（context_sha256=<code>{previewSha.slice(0, 16)}…</code>）
              </summary>
              <pre className="code-preview">
                {previewPrompt}
              </pre>
            </details>
          )}
        </form>
      ) : (
        <p className="note">请先在“03 需求”创建 ARD 与 AC 后再按 AC 派发 AI 员工。</p>
      )}

      <div className="admin-table">
        {(summary?.runs ?? []).map((run) => (
          <div className="admin-row row-top" key={run.run_id}>
            <div className="admin-row__main">
              <b>
                {run.ac_id} · {run.run_id} ({run.mode})
              </b>
              <small>
                构建：{run.builder_agent_id} ({run.builder_model_family}) · ctx={run.context_sha256.slice(0, 10)} · sha={run.artifact_sha256.slice(0, 10)}
              </small>
              <small>
                摘要：{run.summary}
              </small>
              <small>
                三态结论：事实 {run.findings.facts_cited.length} · 推测 {run.findings.assumptions.length} · 待确认 {run.findings.open_questions.length}
              </small>
              {run.review && (
                <small>
                  复核：{run.review.decision.toUpperCase()} · {run.review.reviewer_actor} ({run.review.reviewer_agent_id}/{run.review.reviewer_model_family}) · event={run.review.event_id}
                </small>
              )}
              {run.promoted_evidence_id && (
                <small className="text-ok">
                  已晋升为内部证据：{run.promoted_evidence_id}
                </small>
              )}
            </div>
            <div className="admin-row__actions actions-col">
              {run.status === 'completed' && !run.promoted_evidence_id && (!run.review || run.review.decision === 'rejected') && (
                <>
                  <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => void onReview(run.run_id, 'approved')}>
                    跨家族通过
                  </button>
                  <button className="admin-btn" type="button" disabled={busy} onClick={() => void onReview(run.run_id, 'rejected')}>
                    驳回
                  </button>
                </>
              )}
              {run.review?.decision === 'approved' && !run.promoted_evidence_id && (
                <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => onPromote(run.run_id)}>
                  晋升为 Evidence
                </button>
              )}
            </div>
          </div>
        ))}
        {!(summary?.runs?.length) && <p className="note">尚无 AC 级 AI 员工执行记录。</p>}
      </div>
    </Panel>
  )
}
