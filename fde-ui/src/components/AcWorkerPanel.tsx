import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import type React from 'react'
import { m } from 'motion/react'
import {
  cancelAcJob,
  getAcContextPreview,
  listAcJobs,
  listAllowedWorkspaces,
  pollAcJobEvents,
  promoteAcRunToEvidence,
  reviewAcRun,
  runAcAiReview,
  startAcBatchJobs,
  startAcJob,
} from '../api'
import type { AcBatchDispatchResponse } from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { errorText, Panel } from './shared'
import { NumberTicker } from '../motion/NumberTicker'
import { MOTION_TRANSITIONS } from '../motion/tokens'
import type {
  AcWorkerJob,
  AcWorkerJobEvent,
  AllowedWorkspaceOption,
  EngagementDetail,
} from '../types'

const PatchDiffViewer = lazy(() => import('./PatchDiffViewer'))

type WorkerMode = 'deterministic_workspace_check' | 'local_readonly_loop' | 'local_patch_proposal' | 'external_cli_receipt'

const MODE_LABELS: Record<WorkerMode, string> = {
  deterministic_workspace_check: '本地确定性工作区核查',
  local_readonly_loop: '私有化本地模型只读循环',
  local_patch_proposal: '沙箱化可验证代码补丁提案（R3 零改原仓）',
  external_cli_receipt: '外部跨家族 CLI 回执接入（仅 L1）',
}

const JOB_STATUS_LABELS: Record<AcWorkerJob['status'], string> = {
  queued: '排队中',
  running: '后台执行中',
  awaiting_review: '待独立人类复核',
  completed: '已完成复核',
  failed: '执行失败',
  cancelled: '已取消',
  interrupted: '服务重启中断（可重试）',
}

const TERMINAL_STATES = new Set<AcWorkerJob['status']>([
  'awaiting_review',
  'completed',
  'failed',
  'cancelled',
  'interrupted',
])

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
  const [dispatchKind, setDispatchKind] = useState<'single' | 'batch'>('single')
  const [batchAcIds, setBatchAcIds] = useState<string[]>([])
  const [batchDependsText, setBatchDependsText] = useState('')
  const [batchConcurrency, setBatchConcurrency] = useState(4)
  const [batchResult, setBatchResult] = useState<AcBatchDispatchResponse | null>(null)
  const [mode, setMode] = useState<WorkerMode>('deterministic_workspace_check')
  const [autoAiReview, setAutoAiReview] = useState(true)
  const [enableMcpTools, setEnableMcpTools] = useState(false)
  const [streamTokens, setStreamTokens] = useState(true)
  const [runDockerTests, setRunDockerTests] = useState(false)
  const [dockerRunner, setDockerRunner] = useState<'unittest' | 'pytest'>('unittest')
  const [dockerTargetsText, setDockerTargetsText] = useState('')
  const [expandedPatchRunId, setExpandedPatchRunId] = useState('')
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

  // Phase 3 + v4.1：Alma 式单任务折叠 Transcript 作业态与实时瞬时 Token 流
  const [activeJob, setActiveJob] = useState<AcWorkerJob | null>(null)
  const [transcript, setTranscript] = useState<AcWorkerJobEvent[]>([])
  const [liveTokens, setLiveTokens] = useState('')
  const [recentJobs, setRecentJobs] = useState<AcWorkerJob[]>([])
  const [cancelling, setCancelling] = useState(false)
  const [drainingPaused, setDrainingPaused] = useState(false)
  const [streamTransport, setStreamTransport] = useState<'idle' | 'sse' | 'polling'>('idle')
  const pollRunRef = useRef(0)
  const pollAbortRef = useRef<AbortController | null>(null)
  const onChangedRef = useRef(onChanged)
  const onNotifyRef = useRef(onNotify)
  onChangedRef.current = onChanged
  onNotifyRef.current = onNotify

  const { promptAction, modalProps } = useConfirmDialog()

  const streamJobEvents = useCallback(
    async (runId: string) => {
      pollAbortRef.current?.abort()
      const controller = new AbortController()
      pollAbortRef.current = controller
      const token = ++pollRunRef.current
      let cursor = 0
      let tokenCursor = 0
      let backoffMs = 1500
      let lastJobSig = ''
      setTranscript([])
      setLiveTokens('')
      setDrainingPaused(false)

      // v3.4.0：优先订阅原生 ASGI SSE 事件流（携带 after_seq 断点续流 + 页签隐藏真正暂停并释放连接槽）
      const waitUntilVisible = (): Promise<boolean> => {
        if (typeof document === 'undefined' || !document.hidden) return Promise.resolve(true)
        setStreamTransport('idle')
        return new Promise<boolean>((resolve) => {
          const finish = (ok: boolean) => {
            document.removeEventListener('visibilitychange', onVis)
            controller.signal.removeEventListener('abort', onAb)
            resolve(ok)
          }
          const onVis = () => {
            if (!document.hidden) finish(true)
          }
          const onAb = () => finish(false)
          document.addEventListener('visibilitychange', onVis)
          controller.signal.addEventListener('abort', onAb, { once: true })
        })
      }

      const trySse = async (): Promise<'completed' | 'partial' | 'hidden' | 'aborted'> => {
        if (typeof document !== 'undefined' && document.hidden) return 'hidden'
        if (typeof window.EventSource !== 'function') return 'partial'
        return new Promise<'completed' | 'partial' | 'hidden' | 'aborted'>((resolve) => {
          const url = `/api/fde/engagements/${encodeURIComponent(eid)}/ac-runs/jobs/${encodeURIComponent(runId)}/stream?after_seq=${cursor}&after_tseq=${tokenCursor}`
          const es = new EventSource(url)
          setStreamTransport('sse')
          const onVisibility = () => {
            if (typeof document !== 'undefined' && document.hidden) {
              setStreamTransport('idle')
              cleanup()
              resolve('hidden')
            }
          }
          const cleanup = () => {
            es.close()
            controller.signal.removeEventListener('abort', onAbort)
            if (typeof document !== 'undefined') {
              document.removeEventListener('visibilitychange', onVisibility)
            }
          }
          const onAbort = () => {
            setStreamTransport('idle')
            cleanup()
            resolve('aborted')
          }
          controller.signal.addEventListener('abort', onAbort, { once: true })
          if (typeof document !== 'undefined') {
            document.addEventListener('visibilitychange', onVisibility)
          }
          es.addEventListener('step', (ev: MessageEvent) => {
            if (pollRunRef.current !== token) {
              cleanup()
              resolve('aborted')
              return
            }
            try {
              const parsed = JSON.parse(String(ev.data || '{}')) as AcWorkerJobEvent
              if (typeof parsed.seq === 'number') {
                cursor = Math.max(cursor, parsed.seq)
                setTranscript((prev) => (prev.some((x) => x.seq === parsed.seq) ? prev : [...prev, parsed]))
              }
            } catch {
              /* 忽略单条坏帧 */
            }
          })
          es.addEventListener('token', (ev: MessageEvent) => {
            if (pollRunRef.current !== token) return
            try {
              const parsed = JSON.parse(String(ev.data || '{}')) as { tseq?: number; text?: string }
              if (typeof parsed.tseq === 'number') {
                if (parsed.tseq <= tokenCursor) return
                tokenCursor = parsed.tseq
              }
              if (typeof parsed.text === 'string' && parsed.text) {
                setLiveTokens((prev) => (prev + parsed.text).slice(-8000))
              }
            } catch {
              /* 忽略单条坏 token 帧 */
            }
          })
          es.addEventListener('done', (ev: MessageEvent) => {
            try {
              const payload = JSON.parse(String(ev.data || '{}')) as { job?: AcWorkerJob }
              if (payload.job) {
                const job = payload.job
                setActiveJob(job)
                setRecentJobs((prev) => [job, ...prev.filter((j) => j.run_id !== job.run_id)].slice(0, 6))
                if (job.status === 'awaiting_review') {
                  const text = `异步作业 ${job.run_id} 已完成并进入待独立复核${job.ai_review_verdict ? `（跨家族 AI 实审：${job.ai_review_verdict}）` : ''}`
                  setMsg(text)
                  onNotifyRef.current?.('ok', text)
                } else if (job.status === 'failed') {
                  setErr(`作业执行失败：${job.error_message || job.error_code}`)
                  setErrSeq((n) => n + 1)
                } else if (job.status === 'cancelled') {
                  setMsg(`作业 ${job.run_id} 已取消`)
                  onNotifyRef.current?.('info', `作业 ${job.run_id} 已取消`)
                }
                onChangedRef.current?.()
              }
            } catch {
              /* done 事件 JSON 解析失败时仍触发父级刷新以同步终态 */
              onChangedRef.current?.()
            }
            setStreamTransport('idle')
            cleanup()
            resolve('completed')
          })
          es.onerror = () => {
            cleanup()
            resolve('partial')
          }
        })
      }

      while (pollRunRef.current === token && !controller.signal.aborted) {
        if (typeof document !== 'undefined' && document.hidden) {
          const resumed = await waitUntilVisible()
          if (!resumed || pollRunRef.current !== token || controller.signal.aborted) return
        }
        const sseOutcome = await trySse()
        if (
          sseOutcome === 'completed' ||
          sseOutcome === 'aborted' ||
          pollRunRef.current !== token ||
          controller.signal.aborted
        ) {
          return
        }
        if (sseOutcome === 'hidden') {
          continue
        }

        while (pollRunRef.current === token && !controller.signal.aborted) {
          if (typeof document !== 'undefined' && document.hidden) {
            const resumed = await waitUntilVisible()
            if (!resumed || pollRunRef.current !== token || controller.signal.aborted) return
            break
          }
          setStreamTransport('polling')
          try {
            const res = await pollAcJobEvents(eid, runId, {
              after_seq: cursor,
              wait_ms: backoffMs,
              signal: controller.signal,
            })
            if (pollRunRef.current !== token) return
            const jobSig = `${res.job.status}|${res.job.updated_at || ''}|${res.next_seq}`
            if (jobSig !== lastJobSig) {
              lastJobSig = jobSig
              setActiveJob(res.job)
            }
            if (res.events.length > 0) {
              backoffMs = 1500
              setTranscript((prev) => {
                const seen = new Set(prev.map((e) => e.seq))
                const merged = [...prev]
                for (const ev of res.events) {
                  if (!seen.has(ev.seq)) merged.push(ev)
                }
                return merged
              })
              cursor = res.next_seq
            } else {
              backoffMs = Math.min(3500, backoffMs + 500)
            }
            if (res.terminal) {
              setStreamTransport('idle')
              setDrainingPaused(false)
              setRecentJobs((prev) => [res.job, ...prev.filter((j) => j.run_id !== res.job.run_id)].slice(0, 6))
              if (res.job.status === 'awaiting_review') {
                const text = `异步作业 ${res.job.run_id} 已完成并进入待独立复核${res.job.ai_review_verdict ? `（跨家族 AI 实审：${res.job.ai_review_verdict}）` : ''}`
                setMsg(text)
                onNotifyRef.current?.('ok', text)
              } else if (res.job.status === 'failed') {
                setErr(`作业执行失败：${res.job.error_message || res.job.error_code}`)
                setErrSeq((n) => n + 1)
              } else if (res.job.status === 'cancelled') {
                setMsg(`作业 ${res.job.run_id} 已取消`)
                onNotifyRef.current?.('info', `作业 ${res.job.run_id} 已取消`)
              }
              onChangedRef.current?.()
              return
            }
            if (res.draining) {
              setStreamTransport('idle')
              setDrainingPaused(true)
              setMsg('服务正在优雅排空重启中，实时事件流已暂停；请稍后点击「重新连接进度」或刷新页面续接。')
              return
            }
          } catch (cause: unknown) {
            if (pollRunRef.current !== token || controller.signal.aborted) return
            setStreamTransport('idle')
            setErr(`读取作业事件流失败：${errorText(cause)}`)
            setErrSeq((n) => n + 1)
            return
          }
        }
      }
    },
    [eid],
  )

  useEffect(() => {
    let alive = true
    pollRunRef.current += 1
    pollAbortRef.current?.abort()
    setActiveJob(null)
    setTranscript([])
    setLiveTokens('')
    setRecentJobs([])
    setBatchResult(null)
    setDrainingPaused(false)
    setPreviewSha('')
    setPreviewPrompt('')
    setErr('')
    setMsg('')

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
    listAcJobs(eid)
      .then((res) => {
        if (!alive) return
        const rows = res.jobs ?? []
        setRecentJobs(rows.slice(0, 6))
        if (rows.length > 0 && !TERMINAL_STATES.has(rows[0].status)) {
          setActiveJob(rows[0])
          void streamJobEvents(rows[0].run_id)
        }
      })
      .catch(() => {
        /* 无历史异步作业时不阻断主面板 */
      })
    return () => {
      alive = false
      pollRunRef.current += 1
      pollAbortRef.current?.abort()
    }
  }, [eid, streamJobEvents])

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

  const dispatchAsyncJob = async (override?: { ac_id?: string; mode?: WorkerMode; instruction?: string }) => {
    const targetAc = override?.ac_id || acId
    const targetMode = override?.mode || mode
    const targetInstr = override?.instruction !== undefined ? override.instruction : instruction
    if (!targetAc) {
      setErr('请先选择一个验收标准')
      setErrSeq((n) => n + 1)
      return
    }
    let extReceipt: Record<string, unknown> | undefined
    if (targetMode === 'external_cli_receipt') {
      try {
        const parsed = JSON.parse(receiptJson)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('回执必须是 JSON 对象')
        }
        extReceipt = parsed as Record<string, unknown>
      } catch (parseErr: unknown) {
        setErr(`外部回执 JSON 解析失败：${parseErr instanceof Error ? parseErr.message : String(parseErr)}`)
        setErrSeq((n) => n + 1)
        return
      }
    }
    const resolvedWorkspace =
      workspace === '__custom_relative__' ? customSubdir.trim() : workspace.trim()

    const usesLocalModel = targetMode === 'local_readonly_loop' || targetMode === 'local_patch_proposal'
    const parsedDockerTargets = dockerTargetsText
      .split(/[,\s]+/)
      .map((s) => s.trim())
      .filter(Boolean)
    await runAction(`正在投递 ${targetAc} 异步 AI 员工后台作业…`, async () => {
      const res = await startAcJob(eid, {
        ac_id: targetAc,
        mode: targetMode,
        workspace: resolvedWorkspace || undefined,
        instruction: targetInstr.trim() || undefined,
        external_receipt: extReceipt,
        auto_ai_review: autoAiReview,
        enable_mcp_readonly_tools: usesLocalModel ? enableMcpTools : false,
        stream_tokens: usesLocalModel ? streamTokens : false,
        run_docker_tests: targetMode === 'local_patch_proposal' ? runDockerTests : false,
        docker_runner: targetMode === 'local_patch_proposal' ? dockerRunner : undefined,
        docker_test_targets:
          targetMode === 'local_patch_proposal' && parsedDockerTargets.length > 0
            ? parsedDockerTargets
            : undefined,
      })
      setActiveJob(res.job)
      setRecentJobs((prev) => [res.job, ...prev.filter((j) => j.run_id !== res.job.run_id)].slice(0, 6))
      setInstruction('')
      void streamJobEvents(res.job.run_id)
    })
  }

  const parseBatchDepends = (): Record<string, string[]> | undefined => {
    const raw = batchDependsText.trim()
    if (!raw) return undefined
    const deps: Record<string, string[]> = {}
    for (const part of raw.split(/[;\n]+/)) {
      const seg = part.trim()
      if (!seg || !seg.includes(':')) continue
      const [lhs, rhs] = seg.split(':', 2)
      const target = lhs.trim()
      const prereqs = rhs
        .split(',')
        .map((x) => x.trim())
        .filter(Boolean)
      if (target && prereqs.length > 0) {
        deps[target] = prereqs
      }
    }
    return Object.keys(deps).length > 0 ? deps : undefined
  }

  const dispatchBatchJobs = async () => {
    const selectedAcs = batchAcIds.length > 0 ? batchAcIds : acOptions.map((a) => a.ac_id)
    if (selectedAcs.length === 0) {
      setErr('请至少勾选 1 个验收标准')
      setErrSeq((n) => n + 1)
      return
    }
    const batchMode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'local_patch_proposal' =
      mode === 'local_readonly_loop' || mode === 'local_patch_proposal'
        ? mode
        : 'deterministic_workspace_check'
    const resolvedWorkspace =
      workspace === '__custom_relative__' ? customSubdir.trim() : workspace.trim()
    const parsedDockerTargets = dockerTargetsText
      .split(/[,\s]+/)
      .map((s) => s.trim())
      .filter(Boolean)
    await runAction(`正在 DAG 批量扇出 ${selectedAcs.length} 条 AC 作业…`, async () => {
      const res = await startAcBatchJobs(eid, {
        ac_ids: selectedAcs,
        depends_on: parseBatchDepends(),
        mode: batchMode,
        workspace: resolvedWorkspace || undefined,
        instruction: instruction.trim() || undefined,
        auto_ai_review: autoAiReview,
        max_concurrency: batchConcurrency,
        enable_mcp_readonly_tools: batchMode !== 'deterministic_workspace_check' ? enableMcpTools : false,
        stream_tokens: batchMode !== 'deterministic_workspace_check' ? streamTokens : false,
        run_docker_tests: batchMode === 'local_patch_proposal' ? runDockerTests : false,
        docker_runner: batchMode === 'local_patch_proposal' ? dockerRunner : undefined,
        docker_test_targets:
          batchMode === 'local_patch_proposal' && parsedDockerTargets.length > 0
            ? parsedDockerTargets
            : undefined,
      })
      setBatchResult(res)
      if (res.jobs.length > 0) {
        setActiveJob(res.jobs[0])
        setRecentJobs((prev) => {
          const merged = [...res.jobs, ...prev.filter((j) => !res.run_ids.includes(j.run_id))]
          return merged.slice(0, 8)
        })
        void streamJobEvents(res.jobs[0].run_id)
      }
      const notice = `已扇出 DAG 批次 ${res.batch_id}：共 ${res.count} 条 AC，分 ${res.layers.length} 层并行执行`
      setMsg(notice)
      onNotify?.('ok', notice)
    })
  }

  const onDispatch = (event: React.FormEvent) => {
    event.preventDefault()
    if (dispatchKind === 'batch') {
      void dispatchBatchJobs()
      return
    }
    void dispatchAsyncJob()
  }

  const onCancelActiveJob = async () => {
    if (!activeJob || cancelling) return
    setCancelling(true)
    try {
      const res = await cancelAcJob(eid, activeJob.run_id)
      setActiveJob(res.job)
      setMsg(`已请求取消作业 ${res.job.run_id}`)
    } catch (cause: unknown) {
      setErr(`取消作业失败：${errorText(cause)}`)
      setErrSeq((n) => n + 1)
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

  const jobIsActive = Boolean(activeJob && !TERMINAL_STATES.has(activeJob.status))
  const jobCanRetry = Boolean(
    activeJob && (activeJob.status === 'cancelled' || activeJob.status === 'failed' || activeJob.status === 'interrupted'),
  )
  const stepTotal = Math.max(1, activeJob?.step_total || 4)
  const stepIndex = Math.min(stepTotal, Math.max(0, activeJob?.step_index || 0))

  return (
    <Panel
      testId="panel-ac-worker"
      title="按验收标准派发 AI 员工"
      kicker="有界异步后台执行 · 折叠 Transcript · 跨家族只读实审 · 晋升为证据"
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
          <div className="ops-actions admin-field--full" role="group" aria-label="派单模式切换">
            <button
              type="button"
              className={`admin-btn ${dispatchKind === 'single' ? 'admin-btn--primary' : ''}`}
              onClick={() => setDispatchKind('single')}
              data-testid="ac-worker-kind-single"
            >
              单 AC 精准派发
            </button>
            <button
              type="button"
              className={`admin-btn ${dispatchKind === 'batch' ? 'admin-btn--primary' : ''}`}
              onClick={() => {
                setDispatchKind('batch')
                if (batchAcIds.length === 0) {
                  setBatchAcIds(acOptions.map((a) => a.ac_id))
                }
              }}
              data-testid="ac-worker-kind-batch"
            >
              多 AC DAG 批量扇出（{acOptions.length} 条）
            </button>
          </div>

          {dispatchKind === 'single' ? (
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
          ) : (
            <div className="admin-field--full" data-testid="ac-worker-batch-panel">
              <div className="ops-chips mb-xs">
                {acOptions.map((ac) => {
                  const checked = batchAcIds.includes(ac.ac_id)
                  return (
                    <label key={ac.ac_id} className="inline-check" style={{ marginRight: 10 }}>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) =>
                          setBatchAcIds((prev) =>
                            e.target.checked ? [...prev, ac.ac_id] : prev.filter((x) => x !== ac.ac_id),
                          )
                        }
                      />
                      <span>{ac.ac_id}</span>
                    </label>
                  )
                })}
              </div>
              <div className="form-grid-2">
                <label className="admin-field">
                  <span>拓扑前置依赖（可选，格式 AC-3:AC-1,AC-2）</span>
                  <input
                    value={batchDependsText}
                    onChange={(e) => setBatchDependsText(e.target.value)}
                    placeholder="留空则全量第 0 层并发扇出"
                    data-testid="ac-batch-depends-input"
                  />
                </label>
                <label className="admin-field">
                  <span>同层并发度（1–8）</span>
                  <input
                    type="number"
                    min={1}
                    max={8}
                    value={batchConcurrency}
                    onChange={(e) => setBatchConcurrency(Math.max(1, Math.min(8, Number(e.target.value) || 4)))}
                  />
                </label>
              </div>
              <label className="admin-field mt-xs">
                <span>共享批次任务指令（可选）</span>
                <input
                  value={instruction}
                  onChange={(e) => setInstruction(e.target.value)}
                  placeholder="例如：共享前缀 KV-Cache 批量核查全部验收标准"
                />
              </label>
            </div>
          )}

          <p className="note admin-field--full" data-testid="ac-worker-auto-route-hint">
            {autoRouteExplain}
          </p>

          <label className="inline-check admin-field--full">
            <input
              type="checkbox"
              checked={autoAiReview}
              onChange={(e) => setAutoAiReview(e.target.checked)}
              data-testid="ac-worker-auto-ai-review-toggle"
            />
            <span>执行完成后自动触发跨模型家族只读 AI 实审（生成 review-artifact.md + SHA-256 绑定事件账，仍须人类独立复核拍板）</span>
          </label>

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
                  <option value="local_patch_proposal">沙箱化可验证代码补丁提案（R3 零修改原仓）</option>
                  <option value="external_cli_receipt" disabled={dataLevel !== 'L1'}>
                    外部跨家族 CLI 回执接入（仅 L1 允许）
                  </option>
                </select>
              </label>

              {mode !== 'external_cli_receipt' && (
                <label className="admin-field">
                  <span>白名单只读工作区（{mode === 'local_readonly_loop' || mode === 'local_patch_proposal' ? '必填' : '可选'}）</span>
                  <select
                    value={workspace}
                    onChange={(e) => setWorkspace(e.target.value)}
                    required={mode === 'local_readonly_loop' || mode === 'local_patch_proposal'}
                    aria-label="选择 AC 执行只读工作区"
                  >
                    <option value="">
                      {mode === 'local_readonly_loop' || mode === 'local_patch_proposal'
                        ? '请选择白名单只读工作区…'
                        : '（不挂载外部目录，仅按台账核查）'}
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

              {(mode === 'local_readonly_loop' || mode === 'local_patch_proposal') && (
                <div className="admin-field admin-field--full">
                  <label className="inline-check">
                    <input
                      type="checkbox"
                      checked={enableMcpTools}
                      onChange={(e) => setEnableMcpTools(e.target.checked)}
                      data-testid="ac-worker-mcp-tools-toggle"
                    />
                    <span>启用受控只读 MCP 工具（SQLite/CSV/Git/Docling/Rust WASM 沙箱，策略收口防越权）</span>
                  </label>
                  <label className="inline-check mt-xs">
                    <input
                      type="checkbox"
                      checked={streamTokens}
                      onChange={(e) => setStreamTokens(e.target.checked)}
                      data-testid="ac-worker-stream-tokens-toggle"
                    />
                    <span>开启实时 Token SSE 流（仅内存有界环形推送，零 DB 写放大）</span>
                  </label>
                  {mode === 'local_patch_proposal' && (
                    <div className="mt-xs" data-testid="ac-worker-patch-docker-box">
                      <label className="inline-check">
                        <input
                          type="checkbox"
                          checked={runDockerTests}
                          onChange={(e) => setRunDockerTests(e.target.checked)}
                          data-testid="ac-worker-docker-verify-toggle"
                        />
                        <span>可选：在 Tier-1 隔离 Docker 容器运行单测（需服务端启用 BANDI_PATCH_DOCKER_VERIFIER=1；默认仅运行 Tier-0 零 RCE 静态验真）</span>
                      </label>
                      {runDockerTests && (
                        <div className="form-grid-2 mt-xs">
                          <label className="admin-field">
                            <span>隔离容器测试框架</span>
                            <select
                              value={dockerRunner}
                              onChange={(e) => setDockerRunner(e.target.value as 'unittest' | 'pytest')}
                            >
                              <option value="unittest">python -m unittest（零额外依赖）</option>
                              <option value="pytest">python -m pytest（需验证镜像内建 pytest）</option>
                            </select>
                          </label>
                          <label className="admin-field">
                            <span>指定安全相对测试路径（可选，空格/逗号分隔）</span>
                            <input
                              value={dockerTargetsText}
                              onChange={(e) => setDockerTargetsText(e.target.value)}
                              placeholder="留空则默认发现 test_*.py"
                            />
                          </label>
                        </div>
                      )}
                    </div>
                  )}
                </div>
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
            <button className="admin-btn admin-btn--primary" type="submit" disabled={busy || (dispatchKind === 'single' && jobIsActive)} data-testid="ac-worker-dispatch-btn">
              {dispatchKind === 'batch'
                ? busy
                  ? 'DAG 扇出中…'
                  : `DAG 批量派发（${batchAcIds.length || acOptions.length} 条 AC）`
                : jobIsActive
                  ? `正在执行（${stepIndex}/${stepTotal} 步）…`
                  : busy
                    ? '投递中…'
                    : '异步派发 AI 员工'}
            </button>
          </div>
          {batchResult && (
            <div className="ops-card admin-field--full mt-xs" data-testid="ac-batch-result-card">
              <strong>
                DAG 批次 {batchResult.batch_id}（共 {batchResult.count} 条 AC · {batchResult.layers.length} 层）
              </strong>
              <div className="ops-chips mt-xs">
                {batchResult.layers.map((layer, idx) => (
                  <span key={idx} className="pill">
                    L{idx}: {layer.join(' + ')}
                  </span>
                ))}
              </div>
              <div className="ops-chips mt-xs">
                {batchResult.jobs.map((j) => (
                  <button
                    key={j.run_id}
                    type="button"
                    className="ghost-btn"
                    onClick={() => {
                      setActiveJob(j)
                      void streamJobEvents(j.run_id)
                    }}
                  >
                    观测 {j.ac_id} ({j.run_id.slice(-6)})
                  </button>
                ))}
              </div>
            </div>
          )}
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

      {activeJob && (
        <section className="transcript-card mb-md" data-testid="ac-job-transcript-card">
          <div className="row-between row-top">
            <div className="admin-row__main">
              <div className="inbox-row__head">
                <b>
                  {activeJob.ac_id} · {activeJob.run_id}
                </b>
                <span
                  className={`pill ${
                    activeJob.status === 'awaiting_review' || activeJob.status === 'completed'
                      ? 'pill--ok'
                      : activeJob.status === 'failed' || activeJob.status === 'interrupted'
                        ? 'pill--bad'
                        : 'pill--warn'
                  }`}
                  data-testid="ac-job-status-pill"
                >
                  {JOB_STATUS_LABELS[activeJob.status] ?? activeJob.status}
                </span>
                <span className="pill">{activeJob.adapter_id}</span>
                {jobIsActive && streamTransport !== 'idle' && (
                  <span
                    className={`pill ${streamTransport === 'sse' ? 'pill--ok sse-pill' : ''}`}
                    data-testid="ac-job-transport-pill"
                  >
                    {streamTransport === 'sse' ? '实时 SSE 推流' : '有界轮询续传'}
                  </span>
                )}
              </div>
              <small>
                步骤 {stepIndex}/{stepTotal} · 构建员工 {activeJob.builder_agent_id}（{activeJob.builder_model_family}）
                {activeJob.ai_review_verdict ? ` · 跨家族 AI 实审：${activeJob.ai_review_verdict}` : ''}
              </small>
            </div>
            <div className="admin-row__actions">
              {jobIsActive && drainingPaused && (
                <button
                  type="button"
                  className="admin-btn admin-btn--primary"
                  onClick={() => void streamJobEvents(activeJob.run_id)}
                  data-testid="ac-job-reconnect-btn"
                >
                  重新连接进度
                </button>
              )}
              {jobIsActive && (
                <button
                  type="button"
                  className="admin-btn admin-btn--danger"
                  disabled={cancelling}
                  onClick={() => void onCancelActiveJob()}
                  data-testid="ac-job-cancel-btn"
                >
                  {cancelling ? '取消中…' : '取消作业'}
                </button>
              )}
              {jobCanRetry && (
                <button
                  type="button"
                  className="admin-btn admin-btn--primary"
                  disabled={busy}
                  onClick={() =>
                    void dispatchAsyncJob({
                      ac_id: activeJob.ac_id,
                      mode: activeJob.mode,
                      instruction: activeJob.instruction,
                    })
                  }
                  data-testid="ac-job-retry-btn"
                >
                  一键重试
                </button>
              )}
            </div>
          </div>

          <div className="step-segments mt-xs" role="progressbar" aria-valuenow={stepIndex} aria-valuemax={stepTotal}>
            {Array.from({ length: stepTotal }, (_, idx) => (
              <span
                key={idx}
                className={`step-segments__bar ${idx < stepIndex ? 'is-done' : ''} ${
                  jobIsActive && idx === stepIndex ? 'is-active' : ''
                }`}
              />
            ))}
          </div>

          {activeJob.ai_review_summary && (
            <p className="note mt-xs" data-testid="ac-job-ai-review-line">
              {activeJob.ai_review_summary}
            </p>
          )}

          {liveTokens && (
            <div className="mt-xs" data-testid="ac-job-live-tokens">
              <small className="muted mono">实时 Token 流（已脱敏 · 仅内存瞬时推流）</small>
              <pre className="code-preview" style={{ maxHeight: 160, overflowY: 'auto', marginTop: 4 }}>
                {liveTokens}
              </pre>
            </div>
          )}

          <details open className="mt-xs" data-testid="ac-job-transcript-details">
            <summary className="summary-toggle">
              折叠工具调用 Transcript（共 {transcript.length} 条有序事件）
            </summary>
            <ol className="transcript-list">
              {transcript.map((ev) => (
                <m.li
                  key={ev.seq}
                  className="transcript-item"
                  initial={{ opacity: 0, y: 4 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={MOTION_TRANSITIONS.snappy}
                >
                  <div className="transcript-item__head">
                    <span className="mono">#{ev.seq}</span>
                    {ev.tool && <span className="pill">{ev.tool}</span>}
                    <b>{ev.title}</b>
                  </div>
                  {ev.detail && <small>{ev.detail}</small>}
                  {ev.output_slice && <code className="transcript-item__slice">{ev.output_slice}</code>}
                </m.li>
              ))}
              {transcript.length === 0 && <li className="transcript-item">等待后台事件流落盘…</li>}
            </ol>
          </details>
        </section>
      )}

      {!activeJob && recentJobs.some((j) => j.status === 'interrupted') && (
        <div className="warning mb-sm" data-testid="interrupted-jobs-banner">
          <b>检测到因服务重启中断的历史作业，可一键恢复重试：</b>
          {recentJobs
            .filter((j) => j.status === 'interrupted')
            .slice(0, 3)
            .map((j) => (
              <div key={j.run_id} className="row-between mt-xs">
                <span>
                  {j.ac_id} · {j.run_id}（{j.error_message || '服务重启中断'}）
                </span>
                <button
                  type="button"
                  className="admin-btn"
                  onClick={() => void dispatchAsyncJob({ ac_id: j.ac_id, mode: j.mode, instruction: j.instruction })}
                >
                  重试
                </button>
              </div>
            ))}
        </div>
      )}

      <div className="admin-table">
        {(summary?.runs ?? []).map((run) => {
          const humanFourEyes = Boolean(
            run.review &&
              run.review.cross_family_verified &&
              run.review.reviewer_model_family &&
              run.review.reviewer_model_family !== run.builder_model_family,
          )
          const aiCrossFamily = Boolean(
            run.ai_review &&
              run.ai_review.cross_family_verified &&
              run.ai_review.verifier_model_family &&
              run.ai_review.verifier_model_family !== run.builder_model_family,
          )
          return (
            <div className="admin-row row-top" key={run.run_id} data-testid={`ac-run-row-${run.run_id}`}>
              <div className="admin-row__main">
                <div className="inbox-row__head">
                  <b>
                    {run.ac_id} · {run.run_id}
                  </b>
                  <span className="pill">{MODE_LABELS[run.mode as WorkerMode] ?? run.mode}</span>
                  {aiCrossFamily && run.ai_review && (
                    <span
                      className="pill pill--warn"
                      data-testid="ac-badge-ai-cross-family"
                      title="跨模型家族只读 AI 辅助实审（不替代独立人类签认）"
                    >
                      AI 跨家族实审：{run.builder_model_family} ≠ {run.ai_review.verifier_model_family}
                      {run.ai_review.verifier_mode === 'local_model_readonly' ? ' · 本地模型实审' : ''}
                    </span>
                  )}
                  {run.ai_review?.rubric_binding?.plugin_drift_between_exec_and_review && (
                    <span
                      className="pill pill--bad"
                      data-testid="ac-badge-plugin-drift"
                      title="执行与复核期间挂载的能力包快照发生变化，建议重新执行或复核"
                    >
                      ⚠ 插件快照漂移
                    </span>
                  )}
                  {run.ai_review?.rubric_binding && !run.ai_review.rubric_binding.plugin_drift_between_exec_and_review && run.ai_review.rubric_binding.applied_rubric_ids.length > 0 && (
                    <span
                      className="pill pill--ok"
                      data-testid="ac-badge-rubrics-applied"
                      title={`已注入 Rubric：${run.ai_review.rubric_binding.applied_rubric_ids.join(', ')}`}
                    >
                      Rubric ×{run.ai_review.rubric_binding.applied_rubric_ids.length}
                    </span>
                  )}
                  {humanFourEyes && run.review && (
                    <span
                      className="pill pill--ok"
                      data-testid="ac-badge-human-four-eyes"
                      title="金融四眼原则：构建模型家族与独立复核模型家族相互回避，且派单人与人类签认人相互独立"
                    >
                      人类四眼双家族签认：{run.builder_model_family} ≠ {run.review.reviewer_model_family} · 派单人 ≠ 签认人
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
                {run.ai_review && (
                  <details className="ai-review-box mt-xs" data-testid={`ac-ai-review-${run.run_id}`}>
                    <summary className="summary-toggle">
                      跨家族 AI 实审报告（{run.ai_review.verdict} · {run.ai_review.verifier_agent_id}/{run.ai_review.verifier_model_family} · {run.ai_review.verifier_mode} · 指纹{' '}
                      <code title={run.ai_review.review_artifact_sha256}>
                        {run.ai_review.review_artifact_sha256.slice(0, 10)}…
                      </code>
                      ）
                    </summary>
                    <p className="note mt-xs">{run.ai_review.summary}</p>
                    {run.ai_review.rubric_binding && (
                      <div className="note mt-xs" data-testid={`ac-ai-rubrics-${run.run_id}`}>
                        <b>插件 Rubric 绑定：</b>
                        已应用 {run.ai_review.rubric_binding.applied_rubric_ids.length} 份（
                        {run.ai_review.rubric_binding.applied_rubric_ids.join(', ') || '无'}）
                        {run.ai_review.rubric_binding.applied_redline_codes.length > 0 && (
                          <> · 红线 {run.ai_review.rubric_binding.applied_redline_codes.join(', ')}</>
                        )}
                        {run.ai_review.rubric_binding.plugin_drift_between_exec_and_review && (
                          <> · <b>检测到执行与复核间插件漂移</b></>
                        )}
                      </div>
                    )}
                    {run.ai_review.findings.length > 0 && (
                      <ul className="admin-blockers">
                        {run.ai_review.findings.map((f, idx) => (
                          <li key={idx}>{f}</li>
                        ))}
                      </ul>
                    )}
                    {run.ai_review.risks.length > 0 && (
                      <ul className="admin-blockers">
                        {run.ai_review.risks.map((rk, idx) => (
                          <li key={idx}>⚠ {rk}</li>
                        ))}
                      </ul>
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
                {run.promoted_evidence_id && (
                  <small className="text-ok">已转为内部证据：{run.promoted_evidence_id}</small>
                )}
                {run.patch_proposal && (
                  <div className="mt-xs">
                    <button
                      type="button"
                      className="ghost-btn"
                      onClick={() =>
                        setExpandedPatchRunId((prev) => (prev === run.run_id ? '' : run.run_id))
                      }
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
                  <button
                    className="admin-btn"
                    type="button"
                    disabled={busy}
                    onClick={() => onTriggerAiReview(run.run_id)}
                    data-testid={`ac-run-ai-review-btn-${run.run_id}`}
                  >
                    跨家族 AI 实审
                  </button>
                )}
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
