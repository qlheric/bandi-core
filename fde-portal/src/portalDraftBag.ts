// 纯内存审阅草稿袋（Draft Bag）：零浏览器持久化存储，跨刷新精确保留未变条款草稿。
import { isValidEvidence } from './portalHelpers'
import type { Decision, EngagementView } from './types'

export interface DraftAcDecision {
  acId: string
  decision: Decision
  comment: string
  signatureMeaning: string
  acFingerprint: string
}

/** 计算单条 AC 在当前已发布快照下的内容与有效客户证据指纹，用于并发刷新精确判定是否需重审。 */
export function computeAcFingerprint(view: EngagementView, acId: string): string {
  const ac = (view.acceptance || []).find((row) => row.ac_id === acId)
  if (!ac) return ''
  const linkedEv = (view.evidence || [])
    .filter((ev) => isValidEvidence(ev) && (ev.ac_ids || []).includes(acId))
    .map((ev) => `${ev.evidence_id}:${ev.sha256 || ''}:${ev.ref || ''}`)
    .sort()
    .join('|')
  return `${ac.statement}||${ac.verification || ''}||${linkedEv}`
}

/**
 * 并发快照刷新调和：
 * - 未发生条款文本或关联有效证据变更、且服务端尚未归档决定的 AC 草稿完整保留；
 * - 条款文本或证据已变更的 AC 从草稿袋移除并记入 `staleReReviewIds`，显式提示重新审阅；
 * - 服务端已归档或已删除的 AC 自动清理。
 */
export function reconcileDraftOnRefresh(
  prevDrafts: Record<string, DraftAcDecision>,
  _prevView: EngagementView | null,
  nextView: EngagementView,
): { drafts: Record<string, DraftAcDecision>; staleReReviewIds: string[] } {
  const nextDrafts: Record<string, DraftAcDecision> = {}
  const staleReReviewIds: string[] = []
  const statuses = nextView.approvals?.ac_statuses || {}
  const validAcIds = new Set((nextView.acceptance || []).map((a) => a.ac_id))

  for (const [acId, item] of Object.entries(prevDrafts)) {
    if (!validAcIds.has(acId)) continue
    const srvState = statuses[acId]?.state || 'pending'
    if (srvState === 'approved' || srvState === 'rejected') continue
    const nextFp = computeAcFingerprint(nextView, acId)
    if (nextFp !== item.acFingerprint) {
      staleReReviewIds.push(acId)
      continue
    }
    nextDrafts[acId] = item
  }
  return { drafts: nextDrafts, staleReReviewIds }
}
