import { useCallback, useRef, useState } from 'react'
import { m } from 'motion/react'
import { pollAcJobEvents } from '../api'
import { MOTION_TRANSITIONS } from '../motion/tokens'
import type { AcWorkerJob, AcWorkerJobEvent } from '../types'
import { errorText } from './shared'

export const JOB_STATUS_LABELS: Record<AcWorkerJob['status'], string> = {
  queued: '排队中',
  running: '后台执行中',
  awaiting_review: '待独立人类复核',
  completed: '已完成复核',
  failed: '执行失败',
  cancelled: '已取消',
  interrupted: '服务重启中断（可重试）',
}

export const TERMINAL_JOB_STATES = new Set<AcWorkerJob['status']>([
  'awaiting_review',
  'completed',
  'failed',
  'cancelled',
  'interrupted',
])

export function useAcJobStream(
  eid: string,
  callbacks: {
    onActiveJob: (job: AcWorkerJob) => void
    onStepProgress?: (patch: { status?: AcWorkerJob['status']; step_index?: number; step_total?: number }) => void
    onTerminalJob: (job: AcWorkerJob) => void
    onMessage: (text: string) => void
    onError: (text: string) => void
    onChanged?: () => void
  },
) {
  const [transcript, setTranscript] = useState<AcWorkerJobEvent[]>([])
  const [liveTokens, setLiveTokens] = useState('')
  const [drainingPaused, setDrainingPaused] = useState(false)
  const [streamTransport, setStreamTransport] = useState<'idle' | 'sse' | 'polling'>('idle')
  const pollRunRef = useRef(0)
  const pollAbortRef = useRef<AbortController | null>(null)
  const cbRef = useRef(callbacks)
  cbRef.current = callbacks

  const resetStream = useCallback(() => {
    pollRunRef.current += 1
    pollAbortRef.current?.abort()
    setTranscript([])
    setLiveTokens('')
    setDrainingPaused(false)
    setStreamTransport('idle')
  }, [])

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
              cbRef.current.onStepProgress?.({
                status: 'running',
                step_index: typeof parsed.step_index === 'number' ? parsed.step_index : undefined,
                step_total: typeof parsed.step_total === 'number' ? parsed.step_total : undefined,
              })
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
                cbRef.current.onStepProgress?.({ status: 'running' })
              }
            } catch {
              /* 忽略单条坏 token 帧 */
            }
          })
          es.addEventListener('done', (ev: MessageEvent) => {
            try {
              const payload = JSON.parse(String(ev.data || '{}')) as { job?: AcWorkerJob }
              if (payload.job) {
                cbRef.current.onTerminalJob(payload.job)
              } else {
                cbRef.current.onChanged?.()
              }
            } catch (err) {
              /* 终态 done 帧解析异常时记录告警并降级触发全量刷新 */
              console.warn('[AcJobStreamView] malformed done SSE frame; falling back to refresh', err)
              cbRef.current.onChanged?.()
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
        if (sseOutcome === 'hidden') continue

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
              cbRef.current.onActiveJob(res.job)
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
              cbRef.current.onTerminalJob(res.job)
              return
            }
            if (res.draining) {
              setStreamTransport('idle')
              setDrainingPaused(true)
              cbRef.current.onMessage(
                '服务正在优雅排空重启中，实时事件流已暂停；请稍后点击「重新连接进度」或刷新页面续接。',
              )
              return
            }
          } catch (cause: unknown) {
            if (pollRunRef.current !== token || controller.signal.aborted) return
            setStreamTransport('idle')
            cbRef.current.onError(`读取作业事件流失败：${errorText(cause)}`)
            return
          }
        }
      }
    },
    [eid],
  )

  return {
    transcript,
    liveTokens,
    drainingPaused,
    streamTransport,
    streamJobEvents,
    resetStream,
  }
}

export function AcJobStreamView({
  activeJob,
  recentJobs,
  transcript,
  liveTokens,
  drainingPaused,
  streamTransport,
  cancelling,
  busy,
  onReconnect,
  onCancel,
  onRetry,
}: {
  activeJob: AcWorkerJob | null
  recentJobs: AcWorkerJob[]
  transcript: AcWorkerJobEvent[]
  liveTokens: string
  drainingPaused: boolean
  streamTransport: 'idle' | 'sse' | 'polling'
  cancelling: boolean
  busy: boolean
  onReconnect: (runId: string) => void
  onCancel: () => void
  onRetry: (job: AcWorkerJob) => void
}) {
  const [showLiveTokens, setShowLiveTokens] = useState(true)
  const jobIsActive = Boolean(activeJob && !TERMINAL_JOB_STATES.has(activeJob.status))
  const jobCanRetry = Boolean(
    activeJob && (activeJob.status === 'cancelled' || activeJob.status === 'failed' || activeJob.status === 'interrupted'),
  )
  const stepTotal = Math.max(1, activeJob?.step_total || 4)
  const stepIndex = Math.min(stepTotal, Math.max(0, activeJob?.step_index || 0))

  return (
    <>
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
                  onClick={() => onReconnect(activeJob.run_id)}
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
                  onClick={onCancel}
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
                  onClick={() => onRetry(activeJob)}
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
              <div className="row-between">
                <small className="muted mono">实时 Token 流（已脱敏 · 仅内存瞬时推流 · {liveTokens.length} 字符）</small>
                <button
                  type="button"
                  className="ghost-btn"
                  aria-expanded={showLiveTokens}
                  onClick={() => setShowLiveTokens((v) => !v)}
                  data-testid="ac-job-live-tokens-toggle"
                >
                  {showLiveTokens ? '折叠实时流' : '展开实时流'}
                </button>
              </div>
              {showLiveTokens && (
                <pre className="code-preview" style={{ maxHeight: 160, overflowY: 'auto', marginTop: 4 }}>
                  {liveTokens}
                </pre>
              )}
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
                <button type="button" className="admin-btn" onClick={() => onRetry(j)}>
                  重试
                </button>
              </div>
            ))}
        </div>
      )}
    </>
  )
}
