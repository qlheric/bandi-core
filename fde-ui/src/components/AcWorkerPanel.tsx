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
import { AcBatchLauncher } from './AcBatchLauncher'
import type { BatchDispatchPayload, LauncherDraftOptions, SingleDispatchPayload, WorkerMode } from './AcBatchLauncher'
import { AcJobStreamView, TERMINAL_JOB_STATES, useAcJobStream } from './AcJobStreamView'
import { AcRunReviewBox } from './AcRunReviewBox'
import { errorText, Panel } from './shared'
import { NumberTicker } from '../motion/NumberTicker'
import type { AcWorkerJob, AllowedWorkspaceOption, EngagementDetail } from '../types'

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

      <AcRunReviewBox
        key={eid}
        engagementId={eid}
        runs={summary?.runs ?? []}
        busy={busy}
        allowedWorkspaces={allowedWorkspaces}
        getDefaultWorkspace={() => latestDraftRef.current.workspace}
        onTriggerAiReview={onTriggerAiReview}
        onReview={(runId, decision) => void onReview(runId, decision)}
        onPromote={onPromote}
        onSeedGolden={(runId) => {
          setGoldenSeedRunId(runId)
          setShowGoldenEval(true)
        }}
        onChanged={onChanged}
        onNotify={onNotify}
      />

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
