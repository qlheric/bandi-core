import { useSyncExternalStore } from 'react'
import { getActiveHarnessJob, subscribeHarnessJob } from '../state/harnessJobStore'

const PHASE_LABEL: Record<string, string> = {
  running: '沙箱执行中',
  cancelling: '正在申请取消',
  awaiting_permission: '等待权限审批',
  awaiting_review: '待独立四眼复核',
}

/**
 * 顶栏叶子级后台运行胶囊：仅订阅 harnessJobStore，空载时返回 null，零定时器和零静置重渲染。
 */
export function BackgroundJobPill({
  onJump,
}: {
  onJump: (engagementId: string) => void
}) {
  const job = useSyncExternalStore(subscribeHarnessJob, getActiveHarnessJob, getActiveHarnessJob)
  if (!job) return null
  const phaseText = job.cancelRequested ? '正在申请取消' : (PHASE_LABEL[job.phase] || job.phase)
  const toneClass =
    job.phase === 'awaiting_permission'
      ? 'is-warn'
      : job.phase === 'awaiting_review'
        ? 'is-ok'
        : 'is-live'

  return (
    <button
      type="button"
      className={`topbar__job-pill ${toneClass}`}
      onClick={() => onJump(job.engagementId)}
      title={`查看后台 Harness 会话 ${job.sessionId}（${job.acId}）`}
      data-testid="topbar-bg-job-pill"
    >
      <span className="topbar__job-dot" aria-hidden="true" />
      <span>{job.acId} · {phaseText}</span>
    </button>
  )
}
