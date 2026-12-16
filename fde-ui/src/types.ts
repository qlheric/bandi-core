export type DataLevel = 'L1' | 'L2' | 'L3'
export type Stage = 'draft' | 'discovery' | 'design' | 'build' | 'prove' | 'go_live' | 'operate'

// TASK-089 / D-043：生命周期投影（v2/fde/lifecycle.py 的唯一映射输出；source=legacy_stage_mapping / unknown）
export interface LifecycleStep {
  key: string
  label: string
  short: string
}

export interface LifecycleProjection {
  legacy_stage: string
  /** legacy_stage_mapping（已知旧 stage 兼容映射）/ unknown（未知或缺失） */
  source: string
  internal_phase: LifecycleStep | null
  customer_step: LifecycleStep | null
  internal_phases: LifecycleStep[]
  customer_steps: LifecycleStep[]
  internal_index: number
  customer_index: number
}

// TASK-073：客户批准唯一权威 = Portal 审批记录（当前已发布快照）派生；GoLivePacket 不参与
export type GoLiveState =
  | 'unpublished'
  | 'pending_business'
  | 'pending_risk'
  | 'approved'
  | 'rejected'
  | 'outdated'

export interface Readiness {
  published: boolean
  snapshot_sha256: string
  ac_total: number
  ac_approved: number
  ac_rejected: number
  ac_pending: number
  ac_outdated: number
  ac_ready: boolean
  go_live_state: GoLiveState
  client_approved: boolean
  /** TASK-088：已批准紧急 CR 中 24h 复盘未到期/未完成的 cr_id */
  emergency_post_review_pending: string[]
  /** TASK-088：已批准紧急 CR 中复盘逾期未登记的 cr_id */
  emergency_post_review_overdue: string[]
  /** TASK-088：是否存在紧急变更复盘逾期（不撤销 client_approved，但阻止进入 Operate / 下一次发布） */
  emergency_overdue: boolean
  /** 唯一“可进运营”客户批准结论 */
  ready: boolean
}

export interface EngagementSummary {
  tenant_id: string
  engagement_id: string
  customer: string
  title: string
  stage: Stage
  data_level: DataLevel
  latest_ard_version: number
  ac_total: number
  ac_covered: number
  /** 派生有效状态：signed 只来自 readiness.ready，手工 signed 降级为 ready */
  packet_status: 'missing' | 'draft' | 'ready' | 'signed'
  next_action: string
  readiness: Readiness
  /** TASK-089：D-043 客户四步 / 内部五段投影（派生字段，不来自签认事件） */
  lifecycle: LifecycleProjection
}

export interface AcceptanceCriterion {
  ac_id: string
  statement: string
  verification: string
  owner: string
  covered: boolean
  evidence_ids: string[]
}

export interface Ard {
  engagement_id: string
  version: number
  problem: string
  scope: string
  non_goals: string[]
  assumptions: Array<Record<string, string>>
  acceptance: Array<Omit<AcceptanceCriterion, 'covered' | 'evidence_ids'>>
  status: 'draft' | 'locked' | 'superseded'
}

export interface Evidence {
  evidence_id: string
  engagement_id: string
  ac_ids: string[]
  kind: string
  ref: string
  sha256: string
  invalidated_by: string
  created_at: string
}

export interface GoLivePacket {
  engagement_id: string
  status: 'draft' | 'ready' | 'signed'
  evidence_ids: string[]
  signoffs: Array<Record<string, string>>
}

export interface EngagementDetail {
  engagement: {
    tenant_id: string
    engagement_id: string
    customer: string
    title: string
    stage: Stage
    data_level: DataLevel
  }
  ard: Ard | null
  acceptance: AcceptanceCriterion[]
  evidence: Evidence[]
  /** FDE 内部准备材料（raw），不是客户签认依据 */
  packet: GoLivePacket | null
  readiness: Readiness
  /** TASK-089：顶层 D-043 生命周期投影 */
  lifecycle: LifecycleProjection
}
