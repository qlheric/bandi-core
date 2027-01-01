import type { GovernanceTierView, InviteMeta } from '../types'

/** 邀请状态展示（只读派生；不改变内核状态机）。 */
export function inviteState(row: InviteMeta): string {
  if (row.revoked_at) return '已撤销'
  if (row.used_at) return '已使用'
  if (row.expires_at) {
    const expires = new Date(row.expires_at).getTime()
    if (Number.isFinite(expires) && expires <= Date.now()) return '已过期'
  }
  return '未使用'
}

/** TASK-115：紧急复盘 evidence_refs 输入 → string[]（按换行/逗号拆分、去空白、去空值；允许 [] 交后端内核校验）。 */
export function parseEvidenceRefs(text: string): string[] {
  const out: string[] = []
  for (const part of text.split(/[\n,，]/)) {
    const ref = part.trim()
    if (ref && !out.includes(ref)) out.push(ref)
  }
  return out
}

/** TASK-115：CR 状态展示标签（只读展示，不改变后端状态机）。 */
export function crStatusLabel(status: string): string {
  if (status === 'requested') return 'requested（待 FDE 评估）'
  if (status === 'pending_approval') return 'pending_approval（待批准）'
  if (status === 'approved') return 'approved（已批准）'
  if (status === 'rejected') return 'rejected（已拒绝）'
  return status || '—'
}

/** TASK-115：紧急复盘是否逾期（无期限不显示逾期；期限不可解析按逾期 fail-closed 展示）。 */
export function postReviewOverdue(dueAt: string): boolean {
  if (!dueAt) return false
  const due = new Date(dueAt).getTime()
  if (!Number.isFinite(due)) return true
  return Date.now() >= due
}

/** TASK-117：模板等级中文标注（只做展示，不改变 level 语义）。 */
export function templateLevelLabel(level: string): string {
  if (level === 'pattern') return '模式'
  if (level === 'accelerator') return '加速器'
  if (level === 'certified_solution') return '认证方案'
  return level || '未知'
}

/** TASK-117：模板 limitations 字段的只读摘要（非字符串数组 → 空列表）。 */
export function templateLimitations(template: Record<string, unknown>): string[] {
  const raw = template.limitations
  if (!Array.isArray(raw)) return []
  return raw.filter((item): item is string => typeof item === 'string')
}

/** v4.4 Change 5：仅在项目治理档位声明 collapsed_enterprise_panels=true（solo_fast）时默认折叠企业重卡；核心面板永不折叠。 */
export function shouldCollapseEnterprisePanels(tier: GovernanceTierView | null | undefined): boolean {
  if (!tier) return false
  return Boolean(tier.relaxable_ceremonies?.collapsed_enterprise_panels)
}
