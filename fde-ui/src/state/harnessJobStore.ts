/**
 * 零外部依赖后台执行会话状态仓（React 19 useSyncExternalStore）。
 *
 * 严格性能契约：
 * - 无活跃任务时零定时器、零轮询、零重渲染（守住 5 秒静置 0 non-clock rerender 门禁）；
 * - 仅由 <BackgroundJobPill> 与 <HarnessStudioPanel> 按需订阅，绝不触发顶层 <App> 重渲染。
 */

export interface ActiveHarnessJob {
  engagementId: string
  sessionId: string
  acId: string
  phase: string
  label: string
  cancelRequested: boolean
}

type Listener = () => void

let currentJob: ActiveHarnessJob | null = null
const listeners = new Set<Listener>()

function emit(): void {
  for (const fn of listeners) {
    fn()
  }
}

export function subscribeHarnessJob(listener: Listener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function getActiveHarnessJob(): ActiveHarnessJob | null {
  return currentJob
}

export function setActiveHarnessJob(job: ActiveHarnessJob | null): void {
  if (
    currentJob === job ||
    (currentJob &&
      job &&
      currentJob.engagementId === job.engagementId &&
      currentJob.sessionId === job.sessionId &&
      currentJob.phase === job.phase &&
      currentJob.label === job.label &&
      currentJob.cancelRequested === job.cancelRequested)
  ) {
    return
  }
  currentJob = job
  emit()
}

export function clearActiveHarnessJob(sessionId?: string): void {
  if (!currentJob) return
  if (sessionId && currentJob.sessionId !== sessionId) return
  currentJob = null
  emit()
}
