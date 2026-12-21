// Client Portal 前端类型：与 v2/portal/http_api.py 的客户可见投影一一对应（只读字段）。
// 约定：后端 dataclass 的 tuple 在 JSON 中为数组；时间均为 UTC ISO 字符串。

/** 客户侧两种角色（D-052）：只评论 / 可批准 */
export type PortalRole = 'client_reviewer' | 'client_approver'

/** session_view()：会话的客户可见字段（不含任何哈希） */
export interface SessionView {
  session_id: string
  email: string
  name: string
  role: PortalRole | string
  engagement_id: string
  /** Go-Live 双签身份："" | "business" | "risk" */
  approval_role: string
}

/** GET /api/portal/session */
export interface SessionResponse {
  authenticated: boolean
  session: SessionView
}

/** POST /api/portal/auth/redeem 成功响应；csrf_token 只在此处返回一次 */
export interface RedeemResponse {
  ok: boolean
  session: SessionView
  csrf_token: string
}

/** TASK-089 / D-043：生命周期投影（v2/fde/lifecycle.py 的唯一映射输出；source=legacy_stage_mapping / unknown） */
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

/** snapshots.ENGAGEMENT_FIELDS */
export interface EngagementInfo {
  tenant_id: string | null
  engagement_id: string | null
  customer: string | null
  title: string | null
  stage: string | null
  data_level: string | null
}

export interface AcceptanceCriterion {
  ac_id: string
  statement: string
  verification: string
  owner?: string
}

/** 最新 ARD（已去易变字段） */
export interface Ard {
  engagement_id: string
  version: number
  problem: string
  scope: string
  non_goals: string[]
  acceptance: AcceptanceCriterion[]
  assumptions?: Array<Record<string, unknown>>
  status: string
}

/** 客户可见证据（后端只给 visibility=client 且未作废的） */
export interface Evidence {
  evidence_id: string
  engagement_id?: string
  ac_ids: string[]
  kind: string
  ref: string
  sha256?: string
  invalidated_by?: string
  visibility?: string
}

export interface Packet {
  engagement_id?: string
  status: string
  evidence_ids: string[]
}

/** _approval_view()：审批记录对客户的投影 */
export interface ApprovalView {
  approval_id: string
  kind: string
  subject_id: string
  step: string
  decision: string
  approver: string
  at: string
}

/** 单个 AC 的审批状态：pending / approved / rejected / outdated */
export interface AcStatus {
  state: string
  current: boolean
  latest: ApprovalView | null
}

/** Go-Live 串行双签视图 */
export interface GoLiveView {
  /** 当前正在展示的批准所属快照（可能是旧历史快照）；提交时**不要**用它，用顶层 snapshot_sha256 */
  snapshot_sha256: string
  current: boolean
  /** pending_business / pending_risk / approved / rejected / outdated */
  state: string
  business: ApprovalView | null
  risk: ApprovalView | null
  approved_by: string[]
}

export interface CrApprovalEntry {
  step: string
  role?: string
  approval_role?: string
  decision: string
  comment?: string
  at?: string
}

export interface ChangeRequest {
  cr_id: string
  engagement_id: string
  title: string
  description: string
  rationale: string
  expected_date: string
  affected_ac_ids: string[]
  submitted_by_email: string
  /** requested / pending_approval / approved / rejected */
  status: string
  risk_tier: string
  impact_analysis: string
  created_at: string
  updated_at: string
  approvals: CrApprovalEntry[]
}

/** 上传元数据（stored_name 已被后端去掉） */
export interface PortalUpload {
  upload_id: string
  engagement_id: string
  uploaded_by_email: string
  original_filename: string
  byte_size: number
  extension: string
  content_type: string
  /** received / scanning / clean / rejected / failed */
  status: string
  scanner_detail: string
  sha256: string
  created_at: string
  updated_at: string
}

/** GET /api/portal/engagement：engagement_view() */
export interface EngagementView {
  /** 客户当前审阅的内容版本（64 位小写 hex）；所有批准 / OTP 请求必须原样回传（TASK-069） */
  snapshot_sha256: string
  engagement: EngagementInfo | null
  ard: Ard | null
  acceptance: AcceptanceCriterion[]
  evidence: Evidence[]
  packet: Packet | null
  approvals: {
    ac_statuses: Record<string, AcStatus>
    go_live: GoLiveView
  }
  change_requests: ChangeRequest[]
  uploads: PortalUpload[]
  /** TASK-089：D-043 客户四步 / 内部五段投影（派生字段，不来自签认事件） */
  lifecycle: LifecycleProjection
  /** TASK-113：Go-Live OTP 通道是否就绪（后端顶层字段；缺失时前端按 false 安全降级，fail-closed） */
  smtp_ready: boolean
}

export interface CrDraft {
  title: string
  description: string
  rationale: string
  expected_date: string
  affected_ac_ids: string[]
}

export type Decision = 'approved' | 'rejected'

export type PageKey = 'overview' | 'requirements' | 'evidence' | 'requests'
