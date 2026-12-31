import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import {
  cancelAcJob,
  getAcContextPreview,
  listAcJobs,
  listAllowedWorkspaces,
  promoteAcRunToEvidence,
  reviewAcRun,
  runAcAiReview,
  startAcBatchJobs,
  startAcJob,
} from '../api'
import type { AcBatchDispatchResponse } from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { AcBatchLauncher, WORKER_MODE_LABELS } from './AcBatchLauncher'
import type { BatchDispatchPayload, LauncherDraftOptions, SingleDispatchPayload, WorkerMode } from './AcBatchLauncher'
import { AcJobStreamView, TERMINAL_JOB_STATES, useAcJobStream } from './AcJobStreamView'
import { errorText, Panel } from './shared'
import { NumberTicker } from '../motion/NumberTicker'
import type { AcWorkerJob, AllowedWorkspaceOption, EngagementDetail } from '../types'

const PatchDiffViewer = lazy(() => import('./PatchDiffViewer'))
const GoldenShadowEvalPanel = lazy(() => import('./GoldenShadowEvalPanel'))

export function AcWorkerPanel({
  detail,
  initialAcId,
  initialInstruction,
  onChanged,
  onNotify,
}: {
  detail: EngagementDetail
  initialAcId?: string
  initialInstruction?: string
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const eid = detail.engagement.engagement_id
  const dataLevel = detail.engagement.data_level
  const summary = detail.ac_runs_summary
  const acOptions = detail.acceptance
  const [acId, setAcId] = useState(initialAcId || acOptions[0]?.ac_id || '')
  const [mode, setMode] = useState<WorkerMode>('deterministic_workspace_check')
  const [batchResult, setBatchResult] = useState<AcBatchDispatchResponse | null>(null)
  const [expandedPatchRunId, setExpandedPatchRunId] = useState('')
  const [showGoldenEval, setShowGoldenEval] = useState(false)
  const [goldenSeedRunId, setGoldenSeedRunId] = useState('')
  const [allowedWorkspaces, setAllowedWorkspaces] = useState<AllowedWorkspaceOption[]>([])
  const [previewSha, setPreviewSha] = useState('')
  const [previewPrompt, setPreviewPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [busyStep, setBusyStep] = useState('')
  const [err, setErr] = useState('')
  const [errSeq, setErrSeq] = useState(0)
  const [msg, setMsg] = useState('')
  const [activeJob, setActiveJob] = useState<AcWorkerJob | null>(null)
  const [recentJobs, setRecentJobs] = useState<AcWorkerJob[]>([])
  const [cancelling, setCancelling] = useState(false)
  const onChangedRef = useRef(onChanged)
  const onNotifyRef = useRef(onNotify)
  const lastDispatchByRunRef = useRef<Map<string, SingleDispatchPayload>>(new Map())
  const latestDraftRef = useRef<LauncherDraftOptions>({
    auto_ai_review: true,
    enable_mcp_readonly_tools: false,
    stream_tokens: true,
    run_docker_tests: false,
    docker_runner: 'unittest',
    max_repair_rounds: 2,
  })
  onChangedRef.current = onChanged
  onNotifyRef.current = onNotify

  const handleDraftSync = useCallback((draft: LauncherDraftOptions) => {
    latestDraftRef.current = draft
  }, [])

  const { promptAction, modalProps } = useConfirmDialog()

  const showError = (text: string) => {
    setErr(text)
    setErrSeq((n) => n + 1)
    onNotifyRef.current?.('error', text)
  }

  const { transcript, liveTokens, drainingPaused, streamTransport, streamJobEvents, resetStream } =
    useAcJobStream(eid, {
      onActiveJob: (job) => setActiveJob(job),
      onTerminalJob: (job) => {
        setActiveJob(job)
        setRecentJobs((prev) => [job, ...prev.filter((j) => j.run_id !== job.run_id)].slice(0, 6))
        if (job.status === 'awaiting_review') {
          const text = `异步作业 ${job.run_id} 已完成并进入待独立复核${job.ai_review_verdict ? `（跨家族 AI 实审：${job.ai_review_verdict}）` : ''}`
          setMsg(text)
          onNotifyRef.current?.('ok', text)
        } else if (job.status === 'failed') {
          showError(`作业执行失败：${job.error_message || job.error_code}`)
        } else if (job.status === 'cancelled') {
          setMsg(`作业 ${job.run_id} 已取消`)
          onNotifyRef.current?.('info', `作业 ${job.run_id} 已取消`)
        }
        onChangedRef.current?.()
      },
      onMessage: (text) => setMsg(text),
      onError: showError,
      onChanged: () => onChangedRef.current?.(),
    })

  useEffect(() => {
    let alive = true
    resetStream()
    setActiveJob(null)
    setRecentJobs([])
    setBatchResult(null)
    setPreviewSha('')
    setPreviewPrompt('')
    setErr('')
    setMsg('')

    listAllowedWorkspaces(eid)
      .then((res) => {
        if (alive) setAllowedWorkspaces(res.workspaces ?? [])
      })
      .catch(() => {
        if (!alive) return
        setAllowedWorkspaces([
          { workspace_id: '.', name: 'engagement-root', label: '当前项目受管目录（.）', scope: 'engagement_relative', readonly: true },
        ])
      })

    listAcJobs(eid)
      .then((res) => {
        if (!alive) return
        const rows = res.jobs ?? []
        setRecentJobs(rows.slice(0, 6))
        if (rows.length > 0 && !TERMINAL_JOB_STATES.has(rows[0].status)) {
          setActiveJob(rows[0])
          void streamJobEvents(rows[0].run_id)
        }
      })
      .catch(() => {
        /* 无历史异步作业时不阻断主面板 */
      })

    return () => {
      alive = false
      resetStream()
    }
  }, [eid, streamJobEvents, resetStream])

  useEffect(() => {
    if (dataLevel !== 'L1' && mode === 'external_cli_receipt') {
      setMode('deterministic_workspace_check')
    }
  }, [dataLevel, mode])

  useEffect(() => {
    if (initialAcId && acOptions.some((a) => a.ac_id === initialAcId)) setAcId(initialAcId)
  }, [initialAcId, acOptions])

  useEffect(() => {
    if (initialInstruction) setMode('local_patch_proposal')
  }, [initialInstruction])

  useEffect(() => {
    if (acOptions.length > 0 && !acOptions.some((a) => a.ac_id === acId)) setAcId(acOptions[0].ac_id)
  }, [detail.engagement.engagement_id, acOptions, acId])

  const runAction = async (stepLabel: string, fn: () => Promise<void>): Promise<boolean> => {
    if (busy) return false
    setBusy(true)
    setBusyStep(stepLabel)
    setErr('')
    setMsg('')
    try {
      await fn()
      return true
    } catch (cause: unknown) {
      showError(errorText(cause))
      return false
    } finally {
      setBusy(false)
      setBusyStep('')
    }
  }

  const onPreviewContext = () => {
    if (!acId) return showError('请先选择一个验收标准')
    void runAction('正在装配四层上下文约束包…', async () => {
      const res = await getAcContextPreview(eid, acId)
      setPreviewSha(res.context_preview.context_sha256)
      setPreviewPrompt(res.context_preview.prompt)
      setMsg(`已装配四层上下文包（上下文指纹 ${res.context_preview.context_sha256.slice(0, 12)}…）`)
    })
  }

  const onDispatchSingle = async (payload: SingleDispatchPayload): Promise<boolean> => {
    return runAction(`正在投递 ${payload.ac_id} 异步 AI 员工后台作业…`, async () => {
      const res = await startAcJob(eid, payload)
      lastDispatchByRunRef.current.set(res.job.run_id, payload)
      setActiveJob(res.job)
      setRecentJobs((prev) => [res.job, ...prev.filter((j) => j.run_id !== res.job.run_id)].slice(0, 6))
      void streamJobEvents(res.job.run_id)
    })
  }

  const onDispatchBatch = async (payload: BatchDispatchPayload): Promise<boolean> => {
    return runAction(`正在 DAG 批量扇出 ${payload.ac_ids.length} 条 AC 作业…`, async () => {
      const res = await startAcBatchJobs(eid, payload)
      setBatchResult(res)
      for (const j of res.jobs) {
        lastDispatchByRunRef.current.set(j.run_id, {
          ac_id: j.ac_id,
          mode: payload.mode,
          workspace: payload.workspace,
          instruction: payload.instruction,
          auto_ai_review: payload.auto_ai_review,
          enable_mcp_readonly_tools: payload.enable_mcp_readonly_tools,
          stream_tokens: payload.stream_tokens,
          run_docker_tests: payload.run_docker_tests,
          docker_runner: payload.docker_runner,
          docker_test_targets: payload.docker_test_targets,
          max_repair_rounds: payload.max_repair_rounds,
        })
      }
      if (res.jobs.length > 0) {
        setActiveJob(res.jobs[0])
        setRecentJobs((prev) => [...res.jobs, ...prev.filter((j) => !res.run_ids.includes(j.run_id))].slice(0, 8))
        void streamJobEvents(res.jobs[0].run_id)
      }
      const notice = `已扇出 DAG 批次 ${res.batch_id}：共 ${res.count} 条 AC，分 ${res.layers.length} 层并行执行`
      setMsg(notice)
      onNotify?.('ok', notice)
    })
  }

  const onCancelActiveJob = async () => {
    if (!activeJob || cancelling) return
    setCancelling(true)
    try {
      const res = await cancelAcJob(eid, activeJob.run_id)
      setActiveJob(res.job)
      setMsg(`已请求取消作业 ${res.job.run_id}`)
    } catch (cause: unknown) {
      showError(`取消作业失败：${errorText(cause)}`)
    } finally {
      setCancelling(false)
    }
  }

  const onTriggerAiReview = (runId: string) => {
    void runAction(`正在执行 ${runId} 跨家族只读 AI 实审…`, async () => {
      const res = await runAcAiReview(eid, runId)
      const text = `跨家族只读 AI 实审完成：${res.ai_review.verifier_agent_id}（${res.ai_review.verifier_model_family}）· 结论 ${res.ai_review.verdict}`
      setMsg(text)
      onNotify?.('ok', text)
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
      const res = await reviewAcRun(eid, runId, { decision, review_note: note })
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

  const jobIsActive = Boolean(activeJob && !TERMINAL_JOB_STATES.has(activeJob.status))
  const stepTotal = Math.max(1, activeJob?.step_total || 4)
  const stepIndex = Math.min(stepTotal, Math.max(0, activeJob?.step_index || 0))

  return (
    <Panel
      testId="panel-ac-worker"
      title="按验收标准派发 AI 员工"
      kicker="有界异步后台执行 · Repo-Map TDRL 沙箱自修 · 跨家族实审 · 黄金回归防退化"
    >
      <ActionConfirmModal {...modalProps} />
      {err && <p key={errSeq} className="admin-error is-shake" role="alert">{err}</p>}
      {msg && <p className="admin-ok">{msg}</p>}
      {busy && (
        <div className="step-progress" role="status" aria-live="polite" data-testid="ac-worker-progress">
          <span className="step-progress__label">{busyStep || '正在执行 AI 员工任务…'}</span>
          <span className="step-progress__track" aria-hidden="true"><i className="step-progress__scan" /></span>
        </div>
      )}
      {summary?.status === 'corrupt' && <p className="admin-error">AI 执行账本完整性异常（已阻断）：{summary.error}</p>}

      <div className="gate-strip mb-sm">
        <div><span>累计派单</span><b><NumberTicker value={summary?.total_count ?? 0} /></b></div>
        <div><span>待独立复核</span><b><NumberTicker value={summary?.pending_review_count ?? 0} /></b></div>
        <div><span>复核通过</span><b><NumberTicker value={summary?.approved_count ?? 0} /></b></div>
        <div><span>已转为证据</span><b><NumberTicker value={summary?.promoted_count ?? 0} /></b></div>
      </div>

      {acOptions.length > 0 ? (
        <AcBatchLauncher
          acOptions={acOptions}
          dataLevel={dataLevel}
          allowedWorkspaces={allowedWorkspaces}
          acId={acId}
          setAcId={setAcId}
          initialInstruction={initialInstruction}
          mode={mode}
          setMode={setMode}
          previewSha={previewSha}
          previewPrompt={previewPrompt}
          batchResult={batchResult}
          busy={busy}
          jobIsActive={jobIsActive}
          stepIndex={stepIndex}
          stepTotal={stepTotal}
          onPreviewContext={onPreviewContext}
          onDispatchSingle={onDispatchSingle}
          onDispatchBatch={onDispatchBatch}
          onDraftSync={handleDraftSync}
          onError={showError}
          onWatchJob={(j) => {
            setActiveJob(j)
            void streamJobEvents(j.run_id)
          }}
        />
      ) : (
        <p className="note">请先在「02 资料与需求」创建需求契约与验收标准后再派发 AI 员工。</p>
      )}

      <AcJobStreamView
        activeJob={activeJob}
        recentJobs={recentJobs}
        transcript={transcript}
        liveTokens={liveTokens}
        drainingPaused={drainingPaused}
        streamTransport={streamTransport}
        cancelling={cancelling}
        busy={busy}
        onReconnect={(runId) => void streamJobEvents(runId)}
        onCancel={() => void onCancelActiveJob()}
        onRetry={(j) => {
          const prev = lastDispatchByRunRef.current.get(j.run_id)
          const draft = latestDraftRef.current
          const isLocal = j.mode === 'local_readonly_loop' || j.mode === 'local_patch_proposal'
          const isPatch = j.mode === 'local_patch_proposal'
          void onDispatchSingle({
            ac_id: j.ac_id,
            mode: j.mode,
            instruction: j.instruction,
            workspace: prev?.workspace ?? draft.workspace,
            external_receipt: j.mode === 'external_cli_receipt' ? (prev?.external_receipt ?? draft.external_receipt) : undefined,
            auto_ai_review: prev?.auto_ai_review ?? j.auto_ai_review,
            enable_mcp_readonly_tools: isLocal ? (prev?.enable_mcp_readonly_tools ?? draft.enable_mcp_readonly_tools) : false,
            stream_tokens: isLocal ? (prev?.stream_tokens ?? draft.stream_tokens) : false,
            run_docker_tests: isPatch ? (prev?.run_docker_tests ?? draft.run_docker_tests) : false,
            docker_runner: isPatch ? (prev?.docker_runner ?? draft.docker_runner) : undefined,
            docker_test_targets: isPatch ? (prev?.docker_test_targets ?? draft.docker_test_targets) : undefined,
            max_repair_rounds: isPatch ? (prev?.max_repair_rounds ?? draft.max_repair_rounds) : undefined,
          })
        }}
      />

      <div className="admin-table">
        {(summary?.runs ?? []).map((run) => {
          const humanFourEyes = Boolean(
            run.review?.cross_family_verified &&
              run.review.reviewer_model_family &&
              run.review.reviewer_model_family !== run.builder_model_family,
          )
          const aiCrossFamily = Boolean(
            run.ai_review?.cross_family_verified &&
              run.ai_review.verifier_model_family &&
              run.ai_review.verifier_model_family !== run.builder_model_family,
          )
          const sodApproved = Boolean(humanFourEyes && run.review?.decision === 'approved')
          const canSeedGolden = run.status === 'failed' || run.review?.decision === 'rejected'
          return (
            <div className="admin-row row-top" key={run.run_id} data-testid={`ac-run-row-${run.run_id}`}>
              <div className="admin-row__main">
                <div className="inbox-row__head">
                  <b>{run.ac_id} · {run.run_id}</b>
                  <span className="pill">{WORKER_MODE_LABELS[run.mode as WorkerMode] ?? run.mode}</span>
                  {aiCrossFamily && run.ai_review && (
                    <span className="pill pill--warn" data-testid="ac-badge-ai-cross-family" title="跨模型家族只读 AI 辅助实审（不替代独立人类签认）">
                      AI 跨家族实审：{run.builder_model_family} ≠ {run.ai_review.verifier_model_family}
                      {run.ai_review.verifier_mode === 'local_model_readonly' ? ' · 本地模型实审' : ''}
                    </span>
                  )}
                  {run.ai_review?.rubric_binding?.plugin_drift_between_exec_and_review && (
                    <span className="pill pill--bad" data-testid="ac-badge-plugin-drift" title="执行与复核期间挂载的能力包快照发生变化，建议重新执行或复核">⚠ 插件快照漂移</span>
                  )}
                  {run.ai_review?.rubric_binding && !run.ai_review.rubric_binding.plugin_drift_between_exec_and_review && run.ai_review.rubric_binding.applied_rubric_ids.length > 0 && (
                    <span className="pill pill--ok" data-testid="ac-badge-rubrics-applied" title={`已注入 Rubric：${run.ai_review.rubric_binding.applied_rubric_ids.join(', ')}`}>
                      Rubric ×{run.ai_review.rubric_binding.applied_rubric_ids.length}
                    </span>
                  )}
                  {humanFourEyes && run.review && (
                    <span className="pill pill--ok" data-testid="ac-badge-human-four-eyes" title="金融四眼原则：构建模型家族与独立复核模型家族相互回避，且派单人与人类签认人相互独立">
                      人类四眼双家族签认：{run.builder_model_family} ≠ {run.review.reviewer_model_family} · 派单人 ≠ 签认人
                    </span>
                  )}
                </div>
                <small>
                  构建员工：{run.builder_agent_id}（{run.builder_model_family}） · 上下文指纹{' '}
                  <code title={run.context_sha256}>{run.context_sha256.slice(0, 10)}…</code> · 产物指纹{' '}
                  <code title={run.artifact_sha256}>{run.artifact_sha256.slice(0, 10)}…</code>
                </small>
                <small>执行摘要：{run.summary}</small>
                <small>
                  三态结论：核实事实 {run.findings.facts_cited.length} · 暂时推测 {run.findings.assumptions.length} · 待确认问题 {run.findings.open_questions.length}
                </small>
                {run.ai_review && (
                  <details className="ai-review-box mt-xs" data-testid={`ac-ai-review-${run.run_id}`}>
                    <summary className="summary-toggle">
                      跨家族 AI 实审报告（{run.ai_review.verdict} · {run.ai_review.verifier_agent_id}/{run.ai_review.verifier_model_family} · {run.ai_review.verifier_mode} · 指纹{' '}
                      <code title={run.ai_review.review_artifact_sha256}>{run.ai_review.review_artifact_sha256.slice(0, 10)}…</code>）
                    </summary>
                    <p className="note mt-xs">{run.ai_review.summary}</p>
                    {run.ai_review.rubric_binding && (
                      <div className="note mt-xs" data-testid={`ac-ai-rubrics-${run.run_id}`}>
                        <b>插件 Rubric 绑定：</b>
                        已应用 {run.ai_review.rubric_binding.applied_rubric_ids.length} 份（{run.ai_review.rubric_binding.applied_rubric_ids.join(', ') || '无'}）
                        {run.ai_review.rubric_binding.applied_redline_codes.length > 0 && <> · 红线 {run.ai_review.rubric_binding.applied_redline_codes.join(', ')}</>}
                        {run.ai_review.rubric_binding.plugin_drift_between_exec_and_review && <> · <b>检测到执行与复核间插件漂移</b></>}
                      </div>
                    )}
                    {run.ai_review.findings.length > 0 && (
                      <ul className="admin-blockers">{run.ai_review.findings.map((f, i) => <li key={i}>{f}</li>)}</ul>
                    )}
                    {run.ai_review.risks.length > 0 && (
                      <ul className="admin-blockers">{run.ai_review.risks.map((rk, i) => <li key={i}>⚠ {rk}</li>)}</ul>
                    )}
                  </details>
                )}
                {run.review && (
                  <small>
                    独立复核：{run.review.decision === 'approved' ? '已通过' : '已驳回'} · 复核人 {run.review.reviewer_actor}（
                    {run.review.reviewer_agent_id}/{run.review.reviewer_model_family}
                    {run.review.review_mode ? ` · ${run.review.review_mode}` : ''}） · 事件 {run.review.event_id}
                  </small>
                )}
                {run.promoted_evidence_id && <small className="text-ok">已转为内部证据：{run.promoted_evidence_id}</small>}
                {run.patch_proposal && (
                  <div className="mt-xs">
                    <button
                      type="button"
                      className="ghost-btn"
                      onClick={() => setExpandedPatchRunId((prev) => (prev === run.run_id ? '' : run.run_id))}
                      data-testid={`ac-run-patch-toggle-${run.run_id}`}
                    >
                      {expandedPatchRunId === run.run_id
                        ? '收起补丁 Diff 审阅器'
                        : `查看沙箱补丁 Diff（${run.patch_proposal.changed_files.length} 文件 · +${run.patch_proposal.diff_stats.lines_added}/-${run.patch_proposal.diff_stats.lines_removed}）`}
                    </button>
                    {expandedPatchRunId === run.run_id && (
                      <Suspense fallback={<p className="note mt-xs">正在加载补丁 Diff 审阅器…</p>}>
                        <PatchDiffViewer
                          engagementId={eid}
                          runId={run.run_id}
                          sodApproved={sodApproved}
                          parentRunId={run.parent_run_id}
                          takeoverKind={run.takeover_kind}
                          patchAuthorActor={run.patch_author_actor}
                          defaultWorkspace={latestDraftRef.current.workspace}
                          allowedWorkspaces={allowedWorkspaces}
                          onDerivedRunCreated={() => onChanged?.()}
                          onClose={() => setExpandedPatchRunId('')}
                          onNotify={onNotify}
                        />
                      </Suspense>
                    )}
                  </div>
                )}
              </div>
              <div className="admin-row__actions actions-col">
                {run.status === 'completed' && !run.ai_review && !run.promoted_evidence_id && (
                  <button className="admin-btn" type="button" disabled={busy} onClick={() => onTriggerAiReview(run.run_id)} data-testid={`ac-run-ai-review-btn-${run.run_id}`}>
                    跨家族 AI 实审
                  </button>
                )}
                {run.status === 'completed' && !run.promoted_evidence_id && (!run.review || run.review.decision === 'rejected') && (
                  <>
                    <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => void onReview(run.run_id, 'approved')}>独立复核通过</button>
                    <button className="admin-btn" type="button" disabled={busy} onClick={() => void onReview(run.run_id, 'rejected')}>驳回</button>
                  </>
                )}
                {run.review?.decision === 'approved' && !run.promoted_evidence_id && (
                  <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => onPromote(run.run_id)}>转为证据</button>
                )}
                {canSeedGolden && (
                  <button
                    className="ghost-btn"
                    type="button"
                    onClick={() => {
                      setGoldenSeedRunId(run.run_id)
                      setShowGoldenEval(true)
                    }}
                    data-testid={`ac-run-seed-golden-${run.run_id}`}
                  >
                    沉淀为黄金用例
                  </button>
                )}
              </div>
            </div>
          )
        })}
        {!(summary?.runs?.length) && <p className="note">尚无验收标准级 AI 员工执行记录。</p>}
      </div>

      <div className="mt-md">
        <button
          type="button"
          className="ghost-btn"
          onClick={() => setShowGoldenEval((v) => !v)}
          data-testid="toggle-golden-shadow-eval-btn"
        >
          {showGoldenEval ? '收起黄金回归集与 Shadow-Diff 门禁面板' : '展开黄金回归集 × 5 维盲态 Shadow-Diff 防退化面板（按需懒加载）'}
        </button>
        {showGoldenEval && (
          <Suspense fallback={<p className="note mt-xs">正在加载黄金回归集与 Shadow-Diff 面板…</p>}>
            <GoldenShadowEvalPanel
              engagementId={eid}
              runs={summary?.runs ?? []}
              allowedWorkspaces={allowedWorkspaces}
              initialSourceRunId={goldenSeedRunId}
              onNotify={onNotify}
            />
          </Suspense>
        )}
      </div>
    </Panel>
  )
}
