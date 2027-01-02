import * as api from './api'
import type { ChangeRequest, EngagementView, Evidence, SessionView } from './types'

export const AC_STATE: Record<string, string> = {
  pending: '待批准',
  approved: '已批准',
  rejected: '已驳回',
  outdated: '内容已更新 · 需重审',
}

export const GO_LIVE_STATE: Record<string, string> = {
  pending_business: '等待业务批准',
  pending_risk: '等待风险批准',
  approved: '已批准上线',
  rejected: '已驳回',
  outdated: '快照已过期',
}

export const CR_STATUS: Record<string, string> = {
  requested: '已提交 · 待 FDE 评估',
  pending_approval: '待客户批准',
  approved: '已批准',
  rejected: '已驳回',
}

export const RISK_TIER: Record<string, string> = {
  '': '未评估',
  standard: '标准（预授权）',
  normal: '普通',
  high: '高（业务→风险双签）',
  emergency: '紧急',
}

export const UPLOAD_STATUS: Record<string, string> = {
  received: '已接收',
  scanning: '扫描中',
  clean: '扫描通过',
  rejected: '扫描拒绝',
  failed: '扫描失败 · 未放行',
}

export function roleLabel(role: string, plain = false): string {
  if (plain) {
    if (role === 'client_approver') return '可拍板验收'
    if (role === 'client_reviewer') return '仅查看'
    return role || '—'
  }
  if (role === 'client_approver') return 'Approver'
  if (role === 'client_reviewer') return 'Reviewer'
  return role || '—'
}

export function dataLevelPlainLabel(level?: string | null): string {
  if (level === 'L1') return '常规项目'
  if (level === 'L2') return '重要项目'
  if (level === 'L3') return '核心保密项目'
  return '常规项目'
}

export function approvalRoleLabel(r: string): string {
  if (r === 'business') return '业务批准人'
  if (r === 'risk') return '风险批准人'
  return ''
}

export function shortSha(sha?: string): string {
  return sha ? sha.slice(0, 12) : '—'
}

export function fmtTime(iso?: string): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function fmtBytes(n: number): string {
  if (!Number.isFinite(n)) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}

export function isValidEvidence(e: Evidence): boolean {
  return !e.invalidated_by
}

export function formatPortalError(err: unknown): string {
  if (err instanceof api.PortalApiError) {
    if (err.code === 'snapshot_stale') return '内容已更新，请刷新后重新审阅（snapshot_stale）'
    if (err.code === 'csrf_failed') return '写操作凭证缺失或失效，请重新打开 FDE 发送的邀请链接（csrf_failed）'
    if (err.code === 'unauthenticated') return '会话已失效，请重新打开 FDE 发送的邀请链接（unauthenticated）'
    if (err.code === 'smtp_send_failed') return '验证码邮件发送失败，请稍后重试（smtp_send_failed）'
    if (err.code === 'smtp_not_configured') return 'OTP 通道未配置，暂不能在线完成 Go-Live 批准（smtp_not_configured）'
    return `${err.message}（${err.code}）`
  }
  return '发生未知错误'
}

export interface Derived {
  acIds: string[]
  covered: number
  validEvidence: number
  pendingAc: string[]
  rejectedAc: string[]
  pendingCr: ChangeRequest[]
  actionablePendingCr: ChangeRequest[]
  ownPendingCr: ChangeRequest[]
}

/** D-049：与后端 change_requests._resolve_step 同口径判断当前会话能否对该 CR 投批准/驳回票。 */
export function canSessionDecideCr(cr: ChangeRequest, session?: SessionView): boolean {
  if (!session || session.role !== 'client_approver' || cr.status !== 'pending_approval') return false
  const me = session.email.trim().toLowerCase()
  if (me && cr.submitted_by_email.trim().toLowerCase() === me) return false
  const done = (cr.approvals || []).filter((a) => a.decision === 'approved')
  if (me && done.some((a) => (a.email || '').trim().toLowerCase() === me)) return false
  if (cr.risk_tier === 'normal') return true
  if (cr.risk_tier === 'high') {
    const need = done.length === 0 ? 'business' : done.length === 1 ? 'risk' : ''
    return Boolean(need) && session.approval_role === need
  }
  if (cr.risk_tier === 'emergency') return done.length === 1
  return false
}

export function derivePortalMetrics(view: EngagementView, session?: SessionView): Derived {
  const acIds = view.acceptance.map((a) => a.ac_id).filter(Boolean)
  const valid = view.evidence.filter(isValidEvidence)
  const coveredSet = new Set<string>()
  for (const e of valid) for (const id of e.ac_ids || []) coveredSet.add(id)
  const statuses = view.approvals?.ac_statuses || {}
  const pendingCr = view.change_requests.filter((c) => c.status === 'pending_approval')
  const me = (session?.email || '').trim().toLowerCase()
  const ownPendingCr = me ? pendingCr.filter((c) => c.submitted_by_email.trim().toLowerCase() === me) : []
  const actionablePendingCr = session ? pendingCr.filter((c) => canSessionDecideCr(c, session)) : pendingCr
  return {
    acIds,
    covered: acIds.filter((id) => coveredSet.has(id)).length,
    validEvidence: valid.length,
    pendingAc: acIds.filter((id) => {
      const s = statuses[id]?.state || 'pending'
      return s === 'pending' || s === 'outdated'
    }),
    rejectedAc: acIds.filter((id) => (statuses[id]?.state || '') === 'rejected'),
    pendingCr,
    actionablePendingCr,
    ownPendingCr,
  }
}

export function computeNextStep(view: EngagementView, session: SessionView, d: Derived, plain = false): string {
  const isApprover = session.role === 'client_approver'
  const gl = view.approvals?.go_live
  const soloFast = Boolean(view.solo_signoff_allowed || view.governance_tier_mode === 'solo_fast')
  if (!view.ard) return plain ? '交付顾问正在整理本期需求与验收清单，请稍候' : '等待 FDE 发布需求文档（ARD）'
  if (d.rejectedAc.length > 0) {
    return `您已对 ${d.rejectedAc.length} 项提出修改意见（${d.rejectedAc.join('、')}），顾问修改完成后会再次发给您确认`
  }
  if (d.pendingAc.length > 0) {
    return isApprover
      ? plain
        ? `还有 ${d.pendingAc.length} 项验收标准待您查看成品并确认`
        : `审阅并决定 ${d.pendingAc.length} 条验收标准（AC）`
      : `有 ${d.pendingAc.length} 项验收标准待审阅，您可查看交付成果或提出意见`
  }
  if (isApprover && d.actionablePendingCr.length > 0) return `有 ${d.actionablePendingCr.length} 条变更意见待您确认`
  if (gl?.state === 'approved') return plain ? '本期交付已全部完成最终验收确认' : 'Go-Live 已批准，等待交付顾问执行上线'
  if (gl?.state === 'rejected') return plain ? '本次终验已退回整改，等待顾问更新' : 'Go-Live 已被驳回，等待 FDE 处理'
  if (soloFast) {
    return isApprover ? '全部验收项已认可，可以前往完成最终验收确认' : '全部验收项已认可，等待负责人完成最终验收确认'
  }
  if (gl?.state === 'pending_business') {
    return session.approval_role === 'business' ? '完成业务终验批准' : '等待业务批准人完成终验批准'
  }
  if (gl?.state === 'pending_risk') {
    return session.approval_role === 'risk' ? '完成风险终验批准' : '等待风险批准人完成终验批准'
  }
  return '暂无需要您处理的事项'
}

export function computeTodos(view: EngagementView, session: SessionView, d: Derived): string[] {
  const out: string[] = []
  const isApprover = session.role === 'client_approver'
  if (d.rejectedAc.length) out.push(`已驳回待整改：${d.rejectedAc.join('、')}`)
  if (isApprover && d.pendingAc.length) out.push(`AC 待决定：${d.pendingAc.join('、')}`)
  if (isApprover && d.actionablePendingCr.length) out.push(`CR 待决定：${d.actionablePendingCr.map((c) => c.title).join('、')}`)
  const failed = view.uploads.filter((u) => u.status === 'failed' || u.status === 'rejected')
  if (failed.length) out.push(`${failed.length} 个上传未通过扫描，请联系 FDE 或改用其它格式重传`)
  if (d.acIds.length && d.covered < d.acIds.length) out.push(`${d.acIds.length - d.covered} 条 AC 尚无有效证据（由 FDE 补充）`)
  return out
}

/** 从用户粘贴的完整邀请链接、路径查询串或纯令牌中提取 raw token（纯内存，不落盘）。 */
export function extractInviteToken(raw: string): string {
  const trimmed = raw.trim()
  if (!trimmed) return ''
  try {
    const parsed = new URL(trimmed, window.location.origin)
    const fromQuery = (parsed.searchParams.get('token') || '').trim()
    if (fromQuery) return fromQuery
  } catch {
    /* 纯令牌或片段查询串 ⇒ 回退正则提取 */
  }
  const match = trimmed.match(/(?:^|[?&#])token=([^&#\s]+)/)
  if (match && match[1]) {
    try {
      return decodeURIComponent(match[1]).trim()
    } catch {
      /* 非法百分号编码（URIError）⇒ 安全回退为原始令牌片段，交由后端校验 */
      return match[1].trim()
    }
  }
  return trimmed
}
