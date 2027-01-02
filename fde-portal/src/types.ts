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

/** 21 CFR Part 11 §11.50 签名含义枚举 */
export type SignatureMeaning = 'review' | 'approval' | 'qa_release' | 'risk_signoff' | 'rejection'

/** _approval_view()：审批记录对客户的投影 */
export interface ApprovalView {
  approval_id: string
  kind: string
  subject_id: string
  step: string
  decision: string
  approver: string
  at: string
  comment?: string
  signature_meaning?: SignatureMeaning | string
  signer_display_name?: string
}

/** 单个 AC 的审批状态：pending / approved / rejected / outdated */
export interface AcStatus {
  state: string
  current: boolean
  inherited?: boolean
  inherited_from_snapshot?: string
  latest: ApprovalView | null
}

/** 客户可见成果顶层预览投影（不进不可变快照哈希） */
export interface EvidencePreviewItem {
  evidence_id: string
  display_title: string
  summary_zh: string
  preview_kind: 'image' | 'text' | 'prototype' | 'file' | string
  preview_url: string
  mime_type: string
  byte_size: number
  text_excerpt?: string
  offline_asset_path?: string
}

export interface OfflineApproverHint {
  email: string
  name: string
  approval_role?: string
}

/** Go-Live 串行双签或小微单老板终验视图 */
export interface GoLiveView {
  /** 当前正在展示的批准所属快照（可能是旧历史快照）；提交时**不要**用它，用顶层 snapshot_sha256 */
  snapshot_sha256: string
  current: boolean
  /** pending_business / pending_risk / approved / rejected / outdated */
  state: string
  governance_tier_mode?: string
  business: ApprovalView | null
  risk: ApprovalView | null
  solo_owner?: ApprovalView | null
  approved_by: string[]
}

export interface CrApprovalEntry {
  step: string
  email?: string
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
  /** v4.10：治理档位模式（solo_fast / enterprise_strict），不进快照哈希 */
  governance_tier_mode?: string
  /** v4.10：是否允许 solo_fast 单老板终验 */
  solo_signoff_allowed?: boolean
  /** v4.10：客户可见成果顶层预览元数据 */
  evidence_previews?: Record<string, EvidencePreviewItem>
  /** v4.10：离线验收包内受邀可拍板签署人提示（不含令牌） */
  offline_approvers?: OfflineApproverHint[]
}

export interface CrDraft {
  title: string
  description: string
  rationale: string
  expected_date: string
  affected_ac_ids: string[]
}

export type Decision = 'approved' | 'rejected'

/** GET /api/portal/attestation：独立脱敏只读治理与能力包证明（绝不并入 EngagementView 审批快照） */
export interface PortalAttestationPluginItem {
  plugin_id: string
  version: string
  plugin_kind: string
  content_sha256: string
  requires_local_only: boolean
  rubrics_count: number
}

export interface PortalVerifiedPatchItem {
  ac_id: string
  patch_sha256_prefix: string
  tier0_passed: boolean
  tier1_status: string
  sod_approved: boolean
  tdrl_attempts: number
  changed_files_count: number
  reviewed_at: string
}

export interface PortalLatestShadowDiff {
  diff_id: string
  verdict: string
  regression_blocked: boolean
  golden_case_count: number
  evaluated_case_count: number
  pass_rate_before: number
  pass_rate_after: number
  pass_rate_delta: number
  newly_failed_count: number
  newly_fixed_count: number
  created_at: string
}

export interface PortalDeliveryVerificationAttestation {
  schema_version: string
  status: 'none' | 'ready' | 'verified' | 'regression_blocked' | 'degraded' | 'corrupt' | string
  golden_case_count: number
  shadow_diff_count: number
  regression_blocked: boolean
  latest_shadow_diff: PortalLatestShadowDiff | null
  patch_verification_status: string
  verified_patch_count: number
  verified_patches_truncated: boolean
  invalidated_patch_count: number
  verified_patches: PortalVerifiedPatchItem[]
}

export interface PortalHonestyDisclosure {
  schema_version: string
  valid_evidence_count: number
  client_valid_evidence_count?: number
  internal_valid_evidence_count?: number
  runner_verified_count: number
  demo_only_count: number
  self_declared_only: boolean
  self_declared_dimensions?: string[]
  verification_sources?: string[]
  has_full_prod_mirror: boolean
  has_cold_browser: boolean
  has_dep_lock_verified: boolean
  observed_data_scales: string[]
  observed_surfaces: string[]
  missing_dimensions: string[]
  missing_labels_zh: string[]
  explicit_unverified_gaps: string[]
  honesty_banner_required: boolean
  honesty_statement: string
}

export interface PortalClauseItem {
  clause_id: string
  title: string
  summary?: string
  ac_ids: string[]
  stale_ac_ids?: string[]
  milestone?: string
}

export interface PortalMilestoneSignoffEntry {
  signoff_id: string
  decision: string
  approver: string
  comment?: string
  contract_final_acceptance: boolean
  at: string
}

export interface PortalMilestoneItem {
  milestone_id: string
  title: string
  description?: string
  payment_ratio?: string
  linked_ac_ids: string[]
  status: 'pending' | 'approved' | 'rejected' | string
  contract_final_acceptance: boolean
  stage_confirmation_label?: string
  updated_at?: string
  latest?: PortalMilestoneSignoffEntry | null
  signoffs_count?: number
}

export interface PortalPrototypeItem {
  prototype_id: string
  title: string
  description?: string
  linked_ac_ids: string[]
  sha256: string
  byte_size: number
  created_at: string
}

export interface PortalGoLiveAuthCapabilities {
  smtp_ready: boolean
  offline_code_available: boolean
  totp_enrolled: boolean
  account_activated: boolean
}

export interface PortalAttestation {
  schema_version: string
  engagement_id: string
  compliance_profile: string
  plugin_mount: {
    status: 'none' | 'active' | 'corrupt' | string
    active_bundle_sha256: string
    trust_tier: string
    requires_local_only: boolean
    allowed_data_levels: string[]
    rubrics_count: number
    redlines_count: number
    plugins: PortalAttestationPluginItem[]
  }
  receipts_attestation: {
    status: string
    data_quality_count: number
    data_quality_blocking_count: number
    tool_run_count: number
    verified_tool_run_count: number
    tool_run_blocking_count: number
    l3_acceptance: boolean
    dba_reviewed: boolean
  }
  delivery_verification_attestation?: PortalDeliveryVerificationAttestation
  honesty_disclosure?: PortalHonestyDisclosure
  clause_registry?: PortalClauseItem[]
  milestones?: PortalMilestoneItem[]
  prototypes?: PortalPrototypeItem[]
  go_live_auth_capabilities?: PortalGoLiveAuthCapabilities
}

export type PortalViewMode = 'boss_plain' | 'tech_audit'

export type PageKey = 'overview' | 'requirements' | 'evidence' | 'requests'
