import { useEffect, useState } from 'react'
import {
  dispatchAcRun,
  getAcContextPreview,
  promoteAcRunToEvidence,
  reviewAcRun,
} from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { errorText, Panel } from './shared'
import type { EngagementDetail } from '../types'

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
  const [workspace, setWorkspace] = useState('')
  const [instruction, setInstruction] = useState('')
  const [receiptJson, setReceiptJson] = useState('')
  const [previewSha, setPreviewSha] = useState('')
  const [previewPrompt, setPreviewPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const { promptAction, modalProps } = useConfirmDialog()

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
      const res = await dispatchAcRun(eid, {
        ac_id: acId,
        mode,
        workspace: workspace.trim() || undefined,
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

      <div className="gate-strip" style={{ marginBottom: '0.65rem' }}>
        <div><span>总派单</span><b>{summary?.total_count ?? 0}</b></div>
        <div><span>待独立复核</span><b>{summary?.pending_review_count ?? 0}</b></div>
        <div><span>复核通过</span><b>{summary?.approved_count ?? 0}</b></div>
        <div><span>已晋升证据</span><b>{summary?.promoted_count ?? 0}</b></div>
      </div>

      {acOptions.length > 0 ? (
        <form className="admin-form" onSubmit={onDispatch} style={{ marginBottom: '0.75rem' }}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.4rem' }}>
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
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.4rem' }}>
              <label className="admin-field">
                <span>只读目标工作区（可选；local_readonly_loop 必填）</span>
                <input
                  value={workspace}
                  onChange={(e) => setWorkspace(e.target.value)}
                  placeholder="例如 G:\workagent1\quant-lens"
                  required={mode === 'local_readonly_loop'}
                />
              </label>
              <label className="admin-field">
                <span>补充任务指令（可选）</span>
                <input value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="例如 核对回测无前视泄漏证据" />
              </label>
            </div>
          ) : (
            <label className="admin-field">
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
          <div className="admin-row__actions">
            <button className="admin-btn" type="button" disabled={busy} onClick={onPreviewContext}>
              预览四层上下文包
            </button>
            <button className="admin-btn admin-btn--primary" type="submit" disabled={busy}>
              {busy ? '派发执行中…' : '按 AC 派发 AI 员工'}
            </button>
          </div>
          {previewPrompt && (
            <details open style={{ marginTop: '0.4rem' }}>
              <summary style={{ cursor: 'pointer', fontSize: '0.8rem' }}>
                上下文约束包预览（context_sha256=<code>{previewSha.slice(0, 16)}…</code>）
              </summary>
              <pre style={{ maxHeight: '180px', overflow: 'auto', fontSize: '0.75rem', padding: '0.5rem', background: 'var(--bg-subtle)' }}>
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
          <div className="admin-row" key={run.run_id} style={{ alignItems: 'flex-start' }}>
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
                <small style={{ color: 'var(--ok)' }}>
                  已晋升为内部证据：{run.promoted_evidence_id}
                </small>
              )}
            </div>
            <div className="admin-row__actions" style={{ flexDirection: 'column', alignItems: 'flex-end' }}>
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
