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

/** v0.7 P0-6：三段交付门禁真相（消除单一 ready 过载；v1.8.0 追加可选供应商准入门禁字段） */
export interface DeliveryGates {
  client_approved: boolean
  release_ready: boolean
  release_blockers: string[]
  operate_ready: boolean
  operate_blockers: string[]
  vendor_gate_required?: boolean
  vendor_admitted?: boolean
  vendor_blockers?: string[]
}

// TASK-103：TASK-102 派生 gates 摘要（只读、无正文；键名与 v2/fde/api.py 的响应一致）
// 三块取值：null（无任何版本 / 未开始）或摘要对象；status 只有三态。
export type GateStatus = 'ready' | 'blocked' | 'corrupt'

/** 三块门禁的共同字段（块为 null 时整块不出现） */
export interface GateSummary {
  present: true
  /** 最新有效版本号；corrupt 时为 null（不得回退到旧的 ready 版本） */
  latest_version: number | null
  status: GateStatus
  ready: boolean
  /** 门禁 blocker；corrupt 固定为 gate_file_corrupt */
  blocked_reasons: string[]
}

/** Discovery Brief 门禁（corrupt 时可选计数缺省） */
export interface DiscoveryGate extends GateSummary {
  missing_required_roles?: string[]
  outcome_metrics_count?: number
}

/** 岗位能力矩阵门禁（corrupt 时可选计数缺省） */
export interface CapabilityGate extends GateSummary {
  role_count?: number
  capability_count?: number
  passed_count?: number
  roles_without_passing?: string[]
}

/** 交接恢复演练门禁（corrupt 时可选计数缺省） */
export interface HandoverGate extends GateSummary {
  missing_actions?: string[]
  evidence_count?: number
}

/** 固定三键、顺序固定 */
export interface Gates {
  discovery: DiscoveryGate | null
  capability: CapabilityGate | null
  handover: HandoverGate | null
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
  delivery_gates?: DeliveryGates
  ard_revision_ahead_of_published?: boolean
  /** TASK-089：D-043 客户四步 / 内部五段投影（派生字段，不来自签认事件） */
  lifecycle: LifecycleProjection
  /** TASK-103：派生门禁摘要（与详情同源；无文件时三块 null） */
  gates: Gates
}

export type CsaRiskTier = '' | 'direct_gxp_high' | 'indirect_medium' | 'support_low'

export interface AcceptanceCriterion {
  ac_id: string
  statement: string
  verification: string
  owner: string
  csa_risk_tier?: CsaRiskTier | string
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

/** TASK-114：证据可见性（internal 仅 FDE 内部；client 进入白名单候选，需显式发布才对客户可见） */
export type EvidenceVisibility = 'client' | 'internal'

export interface Evidence {
  evidence_id: string
  engagement_id: string
  ac_ids: string[]
  kind: string
  ref: string
  sha256: string
  invalidated_by: string
  created_at: string
  /** TASK-114：旧数据可能缺省（后端派生默认 internal）；只作展示与切换，不改语义 */
  visibility?: EvidenceVisibility
  /** v0.7 P0-5：证据锚定的 ARD 版本与过时标示 */
  ard_version?: number
  ac_digests?: Record<string, string>
  stale_after_ard_revision?: boolean
  stale_ac_ids?: string[]
  unanchored_legacy_evidence?: boolean
}

export interface GoLivePacket {
  engagement_id: string
  status: 'draft' | 'ready' | 'signed'
  evidence_ids: string[]
  signoffs: Array<Record<string, string>>
}

export interface EngagementIntake {
  nda_ref: string
  sow_ref: string
  client_dri: string
  compliance_path: string
  activated_at: string
  activated_by: string
}

export interface LinkedTask {
  task_id: string
  title: string
  status: string
  task_type: string
  agent: string
  ac_ids: string[]
  artifact_hash: string
  verdict: string
  verified_by: string
  signed_by: string
  updated_at: string
}

export interface AcTraceItem {
  ac_id: string
  covered: boolean
  evidence_ids: string[]
  task_ids: string[]
  completed_task_ids: string[]
  unpromoted_task_ids: string[]
}

export type CustomizationTier = 'L0' | 'L1' | 'L2' | 'L3'
export type DeliverableKind = 'agent_app' | 'workflow' | 'integration' | 'mini_system'

export interface SolutionManifestExtension {
  name: string
  version: string
  repo_ref: string
  test_ref: string
}

export interface SolutionManifest {
  present?: boolean
  status?: 'valid' | 'corrupt'
  engagement_id: string
  version?: string
  core_version?: string
  customization_tier?: CustomizationTier
  deliverable_kind?: DeliverableKind
  extensions?: SolutionManifestExtension[]
  rollback_ref?: string
  runbook_ref?: string
  upgrade_supported: boolean
  notes?: string
  updated_at?: string
  updated_by?: string
  error?: string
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
  intake?: EngagementIntake
  ard: Ard | null
  acceptance: AcceptanceCriterion[]
  evidence: Evidence[]
  /** FDE 内部准备材料（raw），不是客户签认依据 */
  packet: GoLivePacket | null
  readiness: Readiness
  /** v0.7 P0-6：三段交付门禁真相与 ARD 修订领先标识 */
  delivery_gates?: DeliveryGates
  ard_revision_ahead_of_published?: boolean
  /** TASK-089：顶层 D-043 生命周期投影 */
  lifecycle: LifecycleProjection
  /** TASK-118 / v1.6.0：双投影对账影子字段（与 fde-api-v1.0.schema.json 对齐） */
  lifecycle_shadow?: Record<string, unknown> | null
  /** TASK-103：顶层派生门禁摘要（只读；无文件时三块 null） */
  gates: Gates
  /** v0.2：绑定到该 Engagement 的班底任务与 AC 追溯（只读派生） */
  linked_tasks?: LinkedTask[]
  ac_trace?: AcTraceItem[]
  /** v0.2-b：D-014/D-015/D-038 SolutionManifest 只读投影 */
  solution_manifest?: SolutionManifest | null
  /** v0.3：POC Contract（D-043/D-044）与 ShadowRun 门禁摘要（D-006/D-046） */
  poc_contract?: PocContract | null
  shadow_summary?: ShadowSummary
  /** v0.4：Data Opportunity Map（D-029）与七维记分卡 / Operate 复盘（D-035/D-033/D-037） */
  data_opportunity?: DataOpportunityMap | null
  value_operate?: ValueOperateSummary | null
  /** v0.4-b：D-004 10% 变更配额与 D-019 真实度阶梯（L0→L6） */
  change_quota?: ChangeQuotaSummary
  realism_ladder?: RealismLadderSummary
  /** v0.8：版本化确定性 EvalRun 台账摘要（D-022 / D-028） */
  eval_summary?: EvalSummary
  /** v0.9：Operate 自动回归巡检与漂移状态摘要（D-028 / D-037） */
  patrol_summary?: PatrolSummary
  /** v1.8.0：独立双视角配置、外部只读回执汇总与轻量供应商治理（可选追加） */
  operating_profile?: OperatingProfile
  external_receipts_summary?: ExternalReceiptsSummary
  vendor_governance?: VendorGovernanceSummary
  /** v2.0.0：结构化业务上下文四层台账与 AC 级 AI 员工执行复核汇总（可选追加，严禁泄露至 Portal） */
  context_ledger?: ContextLedgerSummary
  ac_runs_summary?: AcRunsSummary
  /** v2.2：受控 Agent Plugin 挂载摘要（只读，未挂载时 status="none"） */
  plugin_mount?: PluginMountSummary
}

export interface PluginMountItem {
  plugin_id: string
  version: string
  plugin_kind: 'horizontal' | 'vertical' | string
  content_sha256: string
  package_sha256: string
  requires_local_only: boolean
  allowed_data_levels: string[]
  rubrics_count: number
}

export interface PluginMountSummary {
  status: 'none' | 'active' | 'corrupt'
  error?: string
  active_bundle_sha256: string
  trust_tier: string
  mounted_at?: string
  mounted_by?: string
  requires_local_only: boolean
  allowed_data_levels: string[]
  allowed_local_tools: string[]
  forbidden_actions?: string[]
  redlines_count: number
  rubrics_count: number
  total_rubric_bytes?: number
  plugins: PluginMountItem[]
}

export type OperatingMode = 'delivery' | 'buyer_governance' | 'hybrid'
export type ComplianceProfile = 'standard' | 'alcoa_plus' | 'finance_strict'

export interface OperatingProfile {
  schema_version?: string
  status: 'default' | 'valid' | 'corrupt'
  configured: boolean
  engagement_id: string
  operating_mode: OperatingMode
  compliance_profile: ComplianceProfile
  vendor_gate_required: boolean
  updated_at?: string
  updated_by?: string
  note?: string
  error?: string
}

export interface ExternalReceiptItem {
  receipt_kind: 'data_quality' | 'vendor_eval' | 'tool_run'
  receipt_sha256: string
  producer: string
  verdict: string
  verification_status: 'verified' | 'unverified' | 'rejected'
  source_id?: string
  candidate_id?: string
  matched_benchmark_id?: string
  tool_id?: string
  tool_version?: string
  plugin_id?: string
  plugin_version?: string
  plugin_content_sha256?: string
  current_plugin_binding?: string
  run_scope?: string
  imported_at: string
  imported_by: string
  unverified_reasons?: string[]
  reject_reasons?: string[]
}

export interface ExternalReceiptsSummary {
  status: 'ok' | 'corrupt'
  error?: string
  trusted_benchmarks_count: number
  total_count: number
  data_quality_count: number
  vendor_eval_count: number
  tool_run_count?: number
  data_quality_blocking_count: number
  verified_vendor_eval_count: number
  verified_tool_run_count?: number
  tool_run_blocking_count?: number
  rejected_count: number
  items: ExternalReceiptItem[]
  l3_acceptance: boolean
  dba_reviewed: boolean
}

export interface TrustedBenchmarkRecord {
  benchmark_id: string
  benchmark_name: string
  scenario: string
  split: 'dev' | 'blind'
  dataset_sha256: string
  manifest_sha256: string
  task_count: number
  registered_by: string
  registered_at: string
  note?: string
}

export interface VendorAdjudicationRecord {
  decision: 'admitted' | 'conditional' | 'returned'
  reason: string
  adjudicator: string
  adjudicator_role: string
  reviewed_by?: string
  conditions?: string[]
  return_reasons?: string[]
  receipt_sha256?: string
  decided_at: string
  event_id?: string
}

export interface VendorSubmissionRecord {
  submission_id: string
  engagement_id: string
  vendor_id: string
  vendor_name: string
  candidate_id: string
  artifact_sha256: string
  artifact_label?: string
  benchmark_id: string
  bound_dataset_sha256: string
  bound_manifest_sha256: string
  submitted_by: string
  submitted_at: string
  status: 'submitted' | 'admitted' | 'conditional' | 'returned'
  linked_receipt_sha256?: string
  receipt_bound_at?: string
  adjudications: VendorAdjudicationRecord[]
}

export interface VendorGateSummary {
  status: 'not_required' | 'admitted' | 'pending' | 'blocked' | 'corrupt'
  operating_mode: OperatingMode
  compliance_profile: ComplianceProfile
  vendor_gate_required: boolean
  vendor_admitted: boolean
  blockers: string[]
  trusted_benchmarks_count: number
  submissions_count: number
  admitted_count: number
  conditional_count: number
  returned_count: number
  l3_acceptance: boolean
  dba_reviewed: boolean
}

export interface VendorGovernanceSummary {
  operating_profile: OperatingProfile
  vendor_gate: VendorGateSummary
  trusted_benchmarks: TrustedBenchmarkRecord[]
  submissions: VendorSubmissionRecord[]
  l3_acceptance: boolean
  dba_reviewed: boolean
}

// ---------------------------------------------------------------- TASK-114：FDE 重型管理台 API 类型

/** 当前已发布版本摘要（来自发布指针 + 已校验快照） */
export interface PublishedRelease {
  snapshot_sha256: string
  captured_at: string
  published_at: string
  published_by: string
}

/** GET .../portal/preview 响应（只读；与 v2.portal.admin.release_preview 同形） */
export interface ReleasePreview {
  published: PublishedRelease | null
  candidate_sha256: string
  changed: boolean
  /** 白名单候选 payload（candidate 的完整内容；UI 只读展示摘要） */
  candidate: Record<string, unknown>
  /** 发布阻塞项，如 emergency_post_review_overdue:<cr_id>；非空时后端 publish 会 409 拒绝 */
  publish_blockers: string[]
}

/** POST .../portal/publish 响应（既有路由返回形状） */
export interface PublishResponse {
  ok: boolean
  snapshot_sha256: string
  captured_at: string
}

/** 邀请元数据白名单（绝无 raw token / token_hash / invite_url） */
export interface InviteMeta {
  invite_id: string
  engagement_id: string
  email: string
  name: string
  role: 'client_reviewer' | 'client_approver' | string
  approval_role: '' | 'business' | 'risk' | string
  created_at: string
  expires_at: string
  used_at: string
  revoked_at: string
  created_by: string
}

/** GET .../invites 响应 */
export interface InvitesResponse {
  engagement_id: string
  invites: InviteMeta[]
}

/** POST .../invites 请求体（ttl_hours 缺省 24；approval_role 对 reviewer 必须为空） */
export interface InviteIssueInput {
  email: string
  name: string
  role: 'client_reviewer' | 'client_approver'
  approval_role?: '' | 'business' | 'risk'
  ttl_hours?: number
  created_by?: string
  portal_base_url?: string
}

/** POST .../invites 响应：metadata + 一次性 invite_url（含 raw token；只许放组件内存） */
export interface InviteIssueResponse extends InviteMeta {
  invite_url: string
}

/** POST .../evidence/{evidence_id}/visibility 响应 */
export interface UpdateEvidenceResponse {
  evidence: Evidence
}

// ---------------------------------------------------------------- TASK-115：Change Request（FDE 管理台）

/** CR 状态（v2.portal.change_requests.STATUSES） */
export type ChangeRequestStatus = 'requested' | 'pending_approval' | 'approved' | 'rejected'
/** CR 风险档；未评估时后端为 "" */
export type ChangeRequestRiskTier = '' | 'standard' | 'normal' | 'high' | 'emergency'
/** 内核批准的 risk_tier select 取值 */
export type AssessRiskTier = 'standard' | 'normal' | 'high' | 'emergency'

export interface ChangeRequestApproval {
  step: string
  email: string
  role: string
  approval_role: string
  decision: string
  comment: string
  at: string
  catalog_ref?: string
  catalog_version?: string
}

/** 紧急 CR 24h 复盘记录（内核 post_review；登记前为 {}） */
export interface ChangeRequestPostReview {
  summary?: string
  evidence_refs?: string[]
  reviewed_by?: string
  reviewed_at?: string
}

/** 与 v2.portal.change_requests.ChangeRequest.as_dict() 同形（GET .../change-requests 行） */
export interface ChangeRequest {
  cr_id: string
  engagement_id: string
  title: string
  description: string
  rationale: string
  expected_date: string
  affected_ac_ids: string[]
  submitted_by_email: string
  status: ChangeRequestStatus | string
  risk_tier: ChangeRequestRiskTier | string
  impact_analysis: string
  assessed_by: string
  created_at: string
  updated_at: string
  approvals: ChangeRequestApproval[]
  catalog_ref: string
  catalog_version: string
  post_review_due_at: string
  post_review: ChangeRequestPostReview
}

/** GET .../change-requests 响应 */
export interface ChangeRequestsResponse {
  engagement_id: string
  change_requests: ChangeRequest[]
}

/** POST .../assess 请求体（不传 actor_role；后端固定 fde） */
export interface AssessChangeRequestInput {
  risk_tier: AssessRiskTier
  impact_analysis: string
  catalog_ref?: string
  catalog_version?: string
}

/** POST .../emergency-lead 请求体（不传 actor_role；后端固定 fde_lead） */
export interface EmergencyLeadInput {
  decision: 'approved' | 'rejected'
  comment?: string
}

/** POST .../post-review 请求体（不传 actor_role；后端固定 fde） */
export interface PostReviewInput {
  summary: string
  evidence_refs: string[]
}

/** 三个 CR action 路由的共同响应形状 */
export interface ChangeRequestResponse {
  change_request: ChangeRequest
}

// ---------------------------------------------------------------- TASK-117：Template Catalog 只读类型

/** 模板等级（v2.fde.template_catalog.TEMPLATE_LEVELS） */
export type TemplateLevel = 'pattern' | 'accelerator' | 'certified_solution'

/** GET /api/fde/templates 行（与 template_store.list_templates 条目一致；只读） */
export interface TemplateCatalogItem {
  template_id: string
  name: string
  level: TemplateLevel | string
  owner: string
  version: string
  measured_at: string
  /** 契约级评估结果（evaluate_template）；不等于人工认证 / 对外承诺 */
  eligible: boolean
  blocked_reasons: string[]
  successful_reuses: number
  /** 成功复用记录的 customer_ref 去重排序列表 */
  distinct_customers: string[]
  required_successful_reuses: number
  required_distinct_customers: number
  feedback_ref_count: number
  path: string
}

/** GET /api/fde/templates 响应 */
export interface TemplatesResponse {
  items: TemplateCatalogItem[]
  count: number
}

/** 模板过滤条件（GET /api/fde/templates 白名单 query 参数） */
export interface TemplateFilters {
  level?: string
  owner?: string
  customer?: string
  eligible_only?: boolean
}

/** 模板详情里的契约评估报告（与 evaluate_template 同形） */
export interface TemplateReport {
  eligible: boolean
  level: TemplateLevel | string
  blocked_reasons: string[]
  successful_reuses: number
  distinct_customers: string[]
  required_successful_reuses: number
  required_distinct_customers: number
  feedback_ref_count: number
}

export interface CreateEngagementInput {
  tenant_id: string
  engagement_id: string
  customer: string
  title: string
  data_level?: DataLevel
  nda_ref?: string
  sow_ref?: string
  client_dri?: string
  compliance_path?: string
}

export interface CreateEvidenceInput {
  evidence_id: string
  ac_ids: string[]
  kind: string
  ref: string
  sha256?: string
}

export interface ActivateEngagementInput {
  nda_ref: string
  sow_ref: string
  client_dri: string
  compliance_path: string
  actor?: string
}

export interface CreateArdInput {
  problem: string
  scope: string
  non_goals: string[]
  acceptance: Array<{
    ac_id: string
    statement: string
    verification: string
    owner?: string
    csa_risk_tier?: CsaRiskTier
  }>
  assumptions?: Array<{
    text: string
    owner: string
    validate_by: string
  }>
}

export interface SaveSolutionManifestInput {
  version: string
  core_version: string
  customization_tier: CustomizationTier
  deliverable_kind: DeliverableKind
  extensions?: SolutionManifestExtension[]
  rollback_ref: string
  runbook_ref?: string
  notes?: string
  updated_by?: string
}

export interface HandoverBundleMeta {
  schema_version: string
  engagement_id: string
  exported_at: string
  include_internal: boolean
  file_count: number
  events_count: number
  bundle_sha256: string
  filename: string
  bytes: number
}

export type PocDecision = 'pending' | 'go' | 'conditional_go' | 'no_go'
export type ShadowStage = 'sandbox_replay' | 'shadow' | 'canary' | 'full_cutover'
export type ShadowVerdict = 'pass' | 'fail' | 'aborted'
export type OperatorRole = 'fde' | 'fde_lead' | 'reviewer' | 'tenant_admin' | 'auditor'

export interface PocContract {
  present?: boolean
  status?: 'valid' | 'corrupt'
  engagement_id: string
  goal?: string
  falsification_criteria?: string[]
  client_dri?: string
  fde_lead?: string
  start_date?: string
  duration_days?: number
  target_end_date?: string
  extension_approved_by?: string
  extension_reason?: string
  decision: PocDecision
  client_dri_signoff?: string
  client_signoff_source?: string
  fde_lead_signoff?: string
  decision_note?: string
  decided_at?: string
  error?: string
}

export interface ShadowRunRecord {
  run_id: string
  engagement_id: string
  stage: ShadowStage
  sample_count: number
  divergence_count: number
  divergence_rate: number
  critical_errors: number
  rollback_tested: boolean
  stop_triggered: boolean
  verdict: ShadowVerdict
  evidence_ref: string
  operator: string
  recorded_at: string
}

export interface RolloutProgression {
  stages_passed: ShadowStage[]
  current_max_stage: string
  next_stage: string
  shadow_ready: boolean
  canary_ready: boolean
  full_cutover_passed: boolean
  high_risk_irreversible: boolean
  full_cutover_allowed: boolean
  full_cutover_blocked_reason: string
}

export interface ShadowSummary {
  present: boolean
  status: 'none' | 'blocked' | 'ready' | 'corrupt'
  run_count: number
  shadow_gate_ready: boolean
  latest_run: ShadowRunRecord | null
  rollout?: RolloutProgression
  error?: string
}

export interface SavePocContractInput {
  goal: string
  falsification_criteria: string[]
  client_dri: string
  fde_lead: string
  start_date: string
  duration_days?: number
  extension_approved_by?: string
  extension_reason?: string
}

export interface DecidePocContractInput {
  decision: 'go' | 'conditional_go' | 'no_go'
  client_dri_signoff: string
  fde_lead_signoff: string
  decision_note?: string
}

export interface RecordShadowRunInput {
  run_id: string
  stage: ShadowStage
  sample_count: number
  divergence_count: number
  critical_errors: number
  rollback_tested: boolean
  stop_triggered: boolean
  verdict: ShadowVerdict
  evidence_ref: string
  canary_pct?: number
  high_risk_irreversible?: boolean
  stop_conditions?: string[]
}

export interface TeamOperatorMeta {
  operator_id: string
  email: string
  name: string
  role: OperatorRole | string
  engagement_scopes?: string[]
  created_at: string
  revoked_at: string
}

export interface TeamOperatorCreateInput {
  operator_id: string
  email: string
  name: string
  role: OperatorRole
  engagement_scopes?: string[]
}

export type OpportunitySystemType = 'database' | 'warehouse' | 'api' | 'logs' | 'documents' | 'spreadsheet' | 'other'
export type OpportunityAccessMode = 'readonly_replica' | 'desensitized_export' | 'api_readonly' | 'blocked'

export interface DataOpportunitySource {
  source_id: string
  name: string
  system_type: OpportunitySystemType
  data_level?: DataLevel
  access_mode: OpportunityAccessMode
  quality_score: number
  opportunity_score: number
  priority_score?: number
  pain_point: string
  proposed_use_case: string
  owner?: string
  blockers?: string[]
}

export interface DataOpportunityMap {
  present?: boolean
  status: 'ready' | 'blocked' | 'corrupt'
  ready_for_ard: boolean
  engagement_id: string
  version?: number
  summary?: string
  assessed_by?: string
  assessed_at?: string
  source_count: number
  accessible_count: number
  blocked_sources: string[]
  highest_data_level: DataLevel
  sources?: DataOpportunitySource[]
  top_opportunities: Array<{
    source_id: string
    name: string
    data_level: DataLevel
    priority_score: number
    proposed_use_case: string
  }>
  blocked_reasons: string[]
  error?: string
}

export type ScorecardDimensionKey =
  | 'ac'
  | 'dod'
  | 'adoption'
  | 'value'
  | 'risk_compliance'
  | 'operability'
  | 'economics'

export interface ScorecardDimensionEntry {
  score: number
  evidence_level: 'E0' | 'E1' | 'E2' | 'E3' | 'E4'
  gate_type: 'hard_gate' | 'scorecard' | 'post_launch_review'
  note?: string
}

export interface AdoptionPlan {
  stage: 'assisted' | 'supervised' | 'autonomous'
  embedded_workflow: string
  target_rate: number
  current_rate?: number
}

export interface OperateConfig {
  monitoring_enabled: boolean
  regression_suite_ref: string
  drift_check_enabled: boolean
  sla_target: string
  rollback_runbook_ref: string
  incident_policy?: string
}

export interface PostLaunchReview {
  review_id: string
  engagement_id?: string
  window: '30d' | '60d' | '90d'
  actual_adoption_rate: number
  value_summary: string
  regression_passed: boolean
  drift_detected: boolean
  incidents?: { p0: number; p1: number; p2: number; p3: number }
  decision: 'continue' | 'tune' | 'rollback'
  reviewer?: string
  recorded_at?: string
}

export interface ScorecardRecord {
  present?: boolean
  status: 'valid' | 'corrupt'
  engagement_id: string
  dimensions?: Record<ScorecardDimensionKey, ScorecardDimensionEntry>
  average_score?: number
  goodhart_guardrails?: string[]
  adoption_plan?: AdoptionPlan
  operate_config?: OperateConfig
  operate_readiness: boolean
  operate_missing: string[]
  updated_by?: string
  updated_at?: string
  error?: string
}

export interface ValueOperateSummary {
  status: 'valid' | 'corrupt'
  scorecard: ScorecardRecord | null
  operate_readiness: boolean
  post_launch_status: string
  post_launch_count: number
  windows_completed: string[]
  latest_review: PostLaunchReview | null
  reviews: PostLaunchReview[]
}

export interface ChangeQuotaSummary {
  status: 'ok' | 'exhausted' | 'exceeded' | 'corrupt' | 'invalid'
  baseline_points: number
  max_change_ratio: number
  quota_limit: number
  used_count: number
  usage_ratio: number
  exhausted?: boolean
  exceeded: boolean
  renegotiation_required: boolean
  counted_cr_ids: string[]
  renegotiated_at?: string
  approved_by?: string
  error?: string
}

export interface RealismStep {
  level: string
  title: string
  achieved: boolean
  condition_met: boolean
  note: string
}

export interface RealismLadderSummary {
  current_level: string
  next_level: string
  next_blocker: string
  l3_acceptance: boolean
  shadow_ready_independent: boolean
  steps: RealismStep[]
}

export interface SystemSecurityStatus {
  sso: {
    mode: 'disabled' | 'oidc_hs256' | 'trusted_proxy' | string
    configured: boolean
    issuer: string
    audience: string
  }
  secret_provider: {
    provider: string
    vault_configured: boolean
    vault_addr_host: string
  }
  token_source: 'env' | 'secret_file' | 'local_file' | string
  contract_schema: {
    version: string
    present: boolean
    sha256_prefix: string
  }
  actor: {
    operator_id: string
    role: string
    auth_kind: string
    engagement_scopes: string[]
  }
}

export interface SystemBackupDrillResponse {
  backup: {
    filename: string
    file_count: number
    bundle_sha256: string
    bytes: number
    format_version?: number
    storage_backend?: string
    table_counts?: Record<string, number>
  }
  drill: {
    drill_passed: boolean
    restored_engagements: string[]
    corrupt_items: Array<{ engagement_id: string; item: string; error: string }>
    format_version?: number
    storage_backend?: string
    table_counts?: Record<string, number>
  }
}

export type FdeAgentRole = 'fde_lead' | 'discovery_ard' | 'builder' | 'independent_reviewer' | 'ops_handover'
export type AgentLifecycleStatus = 'candidate' | 'verified' | 'active' | 'degraded' | 'retired'

export interface AgentCardMeta {
  agent_id: string
  display_name: string
  model_family: string
  deployment: 'local' | 'cloud'
  max_data_level: DataLevel
  status: AgentLifecycleStatus
  origin?: string
  capabilities: FdeAgentRole[]
  readonly_only: boolean
  cost_tier: 'low' | 'medium' | 'high'
  executor_ref?: string
  eval_records: Array<{
    eval_suite_ref: string
    eval_artifact_sha256?: string
    pass_rate: number
    reviewed_by: string
    recorded_by?: string
    recorded_at: string
  }>
  updated_at: string
}

export interface AgentListResponse {
  status: 'valid' | 'corrupt'
  source: string
  roles: FdeAgentRole[]
  agents: AgentCardMeta[]
}

export interface AgentRouteResult {
  role: FdeAgentRole
  data_level: DataLevel
  selection_mode: 'auto' | 'pinned'
  selected: AgentCardMeta
  eval_backed?: boolean
  origin?: string
  eligible_ids: string[]
  excluded: Array<{ agent_id: string; reason: string }>
  forbidden_families: string[]
}

export interface CapabilityPackKnowledgePointer {
  id: string
  title: string
  category: string
  path: string
  hash: string
  version: string
}

export interface CapabilityPackMeta {
  schema_version: string
  role: FdeAgentRole
  title: string
  summary: string
  human_led: boolean
  readonly_only: boolean
  requires_cross_family_review: boolean
  allowed_tools: string[]
  forbidden_actions: string[]
  default_eval_suite: string
  required_pass_rate: number
  knowledge_queries: string[]
  knowledge_categories: string[]
  pack_sha256: string
  knowledge_status: 'connected' | 'unavailable' | 'skipped' | string
  knowledge_pointers: CapabilityPackKnowledgePointer[]
}

export interface CapabilityPacksResponse {
  schema_version: string
  count: number
  packs: CapabilityPackMeta[]
}

export interface DispatchPlanResult {
  engagement_id: string
  engagement_stage: Stage | string
  effective_data_level: DataLevel
  fde_role: FdeAgentRole
  selection_mode: 'auto' | 'pinned'
  selected_agent: AgentCardMeta
  executor: string
  deployment: 'local' | 'cloud'
  model_family: string
  eval_backed: boolean
  origin: string
  capability_pack: {
    role: FdeAgentRole
    title: string
    pack_sha256: string
    readonly_only: boolean
    requires_cross_family_review: boolean
    allowed_tools: string[]
    forbidden_actions: string[]
  }
  eligible_ids: string[]
  excluded: Array<{ agent_id: string; reason: string }>
  forbidden_families: string[]
}

export interface EvalFailureCluster {
  reason_type: string
  target: string
  count: number
  case_ids: string[]
}

export interface EvalRegressionDiff {
  baseline_run_id: string
  baseline_pass_rate: number
  pass_rate_delta: number
  newly_failed_cases: string[]
  newly_passed_cases: string[]
  regression_detected: boolean
}

export interface EvalRunIndexEntry {
  run_id: string
  engagement_id?: string
  suite_name: string
  suite_version?: string
  target_agent_id?: string
  verdict: string
  total_cases?: number
  passed_cases?: number
  failed_cases?: number
  unknown_cases?: number
  pass_rate: number
  regression_detected: boolean
  artifact_relpath?: string
  artifact_sha256: string
  actor?: string
  recorded_at?: string
  failure_clusters?: EvalFailureCluster[]
  regression_diff?: EvalRegressionDiff | null
}

export interface EvalSummary {
  status: 'none' | 'valid' | 'corrupt'
  run_count: number
  latest_run: EvalRunIndexEntry | null
  regression_detected: boolean
  runs: EvalRunIndexEntry[]
  error?: string
}

export interface PatrolRunRecord {
  schema_version?: string
  patrol_id: string
  engagement_id?: string
  suite_name?: string
  eval_run_id: string
  artifact_sha256: string
  verdict?: string
  pass_rate: number
  min_pass_rate?: number
  regression_detected?: boolean
  drift_reasons: string[]
  status: 'healthy' | 'alert'
  alert_sent?: boolean
  actor?: string
  recorded_at?: string
}

export interface PatrolSummary {
  configured: boolean
  enabled: boolean
  status: 'none' | 'ready' | 'healthy' | 'alert' | 'corrupt'
  schedule: string
  suite_name: string
  min_pass_rate?: number
  run_count: number
  alert_active: boolean
  latest_run: PatrolRunRecord | null
  runs: PatrolRunRecord[]
  error?: string
}

export interface PortfolioAttentionItem {
  severity: 'P0' | 'P1' | 'P2' | string
  engagement_id: string
  customer: string
  code: string
  reason: string
  recommended_action: string
}

export interface PortfolioSummary {
  schema_version: string
  generated_at: string
  scoped: boolean
  total_engagements: number
  healthy_engagements: number
  corrupt_count: number
  corrupt_engagements: Array<{ engagement_id: string; error: string }>
  ac_coverage_ratio: number
  ac_covered_total: number
  ac_total: number
  by_phase: Record<string, number>
  by_data_level: Record<string, number>
  by_realism_level: Record<string, number>
  gates_health: {
    client_approved_count: number
    release_ready_count: number
    operate_ready_count: number
  }
  risk_counters: {
    eval_regression_count: number
    patrol_alert_count: number
    quota_renegotiation_count: number
    emergency_overdue_count: number
    stale_evidence_engagements: number
    ard_ahead_of_published_count: number
    drift_review_count: number
  }
  l3_real_acceptance_count: number
  attention_count: number
  attention_queue: PortfolioAttentionItem[]
}

export interface PortfolioPatrolResult {
  executed_count: number
  healthy_count: number
  alert_count: number
  skipped_count: number
  error_count: number
  runs: PatrolRunRecord[]
}

export interface TemplateLifecycleResponse {
  template: Record<string, unknown>
  saved: {
    template_id: string
    version: string
    path: string
    idempotent: boolean
  }
  report: TemplateReport
}

export interface PreflightCheckItem {
  name: string
  status: 'pass' | 'warn' | 'fail' | string
  detail: string
  remediation: string
}

export interface SystemPreflightReport {
  schema_version: string
  contract_version: string
  checked_at: string
  strict_privatization: boolean
  engagement_id: string
  ready: boolean
  summary: {
    total: number
    pass: number
    warn: number
    fail: number
  }
  l3_real_acceptance_count: number
  checks: PreflightCheckItem[]
}

export interface TeamOperatorCreateResponse {
  operator: TeamOperatorMeta
  token: string
}

/** GET /api/fde/templates/{template_id}/{version} 响应（template 为保存的原始 JSON） */
export interface TemplateDetailResponse {
  template: Record<string, unknown>
  report: TemplateReport
}

// ---------------------------------------------------------------- v2.0.0：上下文四层台账、只读摄取与 AC AI 执行闭环

export interface ContextRawSource {
  source_id: string
  kind: string
  title: string
  ref: string
  sha256: string
  bytes_size: number
  excerpt: string
  recorded_at: string
  recorded_by: string
}

export interface ContextBusinessFact {
  fact_id: string
  category: string
  statement: string
  source_refs: string[]
  linked_ac_ids: string[]
  status: 'active' | 'superseded'
  revision: number
  supersedes?: string
  superseded_by?: string
  revision_reason?: string
  updated_at: string
  updated_by: string
}

export interface ContextAssumption {
  assumption_id: string
  statement: string
  verification_plan: string
  linked_ac_ids: string[]
  status: 'open' | 'promoted' | 'refuted'
  promoted_fact_id?: string
  resolution_note?: string
  recorded_at: string
  recorded_by: string
}

export interface ContextOpenQuestion {
  question_id: string
  question: string
  owner: string
  severity: 'normal' | 'high'
  linked_ac_ids: string[]
  status: 'open' | 'resolved'
  resolution?: string
  resolved_fact_id?: string
  recorded_at: string
  recorded_by: string
  resolved_at?: string
}

export interface ContextConfirmedRecord {
  record_id: string
  title: string
  decision: string
  scope_impact: string
  confirmed_by: string
  confirmed_at: string
  source_refs: string[]
  linked_ac_ids: string[]
}

export interface ContextSystemInterface {
  interface_id: string
  system_name: string
  interface_ref: string
  protocol: string
  access_mode: 'read_only' | 'write_action'
  data_level: DataLevel
  approval_policy: string
  notes: string
  recorded_at: string
}

export interface ContextPrototypeFeedback {
  note_id: string
  reviewer: string
  summary: string
  decision_impact: string
  recorded_at: string
}

export interface ContextPrototype {
  prototype_id: string
  title: string
  artifact_ref: string
  artifact_sha256: string
  notes: string
  status: 'draft' | 'reviewed' | 'archived'
  feedback_notes: ContextPrototypeFeedback[]
  promoted_record_id?: string
  recorded_at: string
  recorded_by: string
}

export interface ContextImpactAlert {
  alert_id: string
  trigger_kind: string
  trigger_id: string
  summary: string
  impacted_ac_ids: string[]
  status: 'open' | 'cleared'
  created_at: string
  cleared_by?: string
  cleared_at?: string
  clear_note?: string
}

export interface ContextLedgerSummary {
  status: 'none' | 'valid' | 'corrupt'
  schema_version?: string
  updated_at?: string
  raw_sources_count: number
  active_facts_count: number
  open_assumptions_count: number
  open_questions_count: number
  high_severity_open_questions: number
  confirmed_records_count: number
  system_interfaces_count: number
  write_interfaces_count: number
  prototypes_count: number
  open_impact_alerts_count: number
  impacted_ac_ids: string[]
  pre_lock_warnings: string[]
  error?: string
  raw_sources: ContextRawSource[]
  business_facts: ContextBusinessFact[]
  assumptions: ContextAssumption[]
  open_questions: ContextOpenQuestion[]
  confirmed_records: ContextConfirmedRecord[]
  system_interfaces: ContextSystemInterface[]
  prototypes: ContextPrototype[]
  impact_alerts: ContextImpactAlert[]
}

export interface RepoIntakeResult {
  engagement_id: string
  repo_name: string
  read_only: boolean
  scanned_files_count: number
  skipped_sensitive_count: number
  skipped_symlink_count: number
  raw_sources_draft: Array<{ kind: string; title: string; ref: string; sha256: string; bytes_size: number; excerpt: string }>
  ard_ac_drafts: Array<{ ac_id: string; statement: string; verification: string; source_ref: string }>
  evidence_drafts: Array<{ kind: string; ref: string; sha256: string; summary: string }>
  external_receipt_candidates: Array<{ receipt_kind: string; ref: string; sha256: string; summary: string }>
  system_interface_candidates: Array<{ system_name: string; interface_ref: string; protocol: string; access_mode: string; notes: string }>
  open_questions_draft: string[]
  applied: boolean
  applied_summary: {
    raw_sources_added: number
    assumptions_added: number
    open_questions_added: number
    system_interfaces_added: number
  }
}

export interface AcAiReviewRubricBinding {
  schema_version?: string
  execution_bundle_sha256: string
  review_bundle_sha256: string
  plugin_drift_between_exec_and_review: boolean
  applied_rubric_ids: string[]
  applied_redline_codes: string[]
}

export interface AcAiReview {
  verdict: 'pass' | 'warn' | 'fail' | string
  summary: string
  verifier_agent_id: string
  verifier_model_family: string
  verifier_mode: string
  builder_model_family: string
  cross_family_verified: boolean
  review_artifact_ref: string
  review_artifact_sha256: string
  ai_review_sha256: string
  event_id: string
  reviewed_at: string
  findings: string[]
  risks: string[]
  binding_schema_version?: string
  rubric_binding?: AcAiReviewRubricBinding
}

export interface AcWorkerReview {
  decision: 'approved' | 'rejected'
  review_note: string
  reviewer_actor: string
  reviewer_agent_id: string
  reviewer_model_family: string
  review_mode?: string
  cross_family_verified: boolean
  review_artifact_ref?: string
  review_artifact_sha256?: string
  event_id: string
  reviewed_at: string
  new_open_questions: string[]
}

export interface AcWorkerRun {
  schema_version?: string
  run_id: string
  engagement_id: string
  ac_id: string
  mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'external_cli_receipt'
  effective_data_level: DataLevel
  fde_role: string
  builder_agent_id: string
  builder_model_family: string
  executor: string
  dispatched_by: string
  dispatched_at: string
  instruction: string
  context_sha256: string
  status: 'completed' | 'failed'
  summary: string
  artifact_ref: string
  artifact_sha256: string
  execution_sha256: string
  findings: {
    facts_cited: string[]
    assumptions: string[]
    open_questions: string[]
  }
  ai_review?: AcAiReview | null
  review: AcWorkerReview | null
  promoted_evidence_id: string
}

export interface AcWorkerJob {
  run_id: string
  engagement_id: string
  ac_id: string
  mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'external_cli_receipt'
  adapter_id: string
  effective_data_level: DataLevel
  fde_role: string
  builder_agent_id: string
  builder_model_family: string
  executor: string
  dispatched_by: string
  instruction: string
  context_sha256: string
  auto_ai_review: boolean
  status: 'queued' | 'running' | 'awaiting_review' | 'completed' | 'failed' | 'cancelled' | 'interrupted'
  phase: string
  step_index: number
  step_total: number
  cancel_requested: boolean
  created_at: string
  started_at: string
  finished_at: string
  updated_at: string
  summary: string
  error_code: string
  error_message: string
  ai_review_verdict: string
  ai_review_summary: string
  review_artifact_sha256: string
}

export interface AcWorkerJobEvent {
  seq: number
  ts: string
  run_id: string
  engagement_id: string
  type: string
  phase: string
  step_index: number
  step_total: number
  title: string
  detail: string
  tool?: string
  output_slice?: string
}

export interface AcWorkerJobEventsResponse {
  job: AcWorkerJob
  events: AcWorkerJobEvent[]
  after_seq: number
  next_seq: number
  terminal: boolean
  draining: boolean
}

export interface ArchaeologyResult {
  engagement_id: string
  repo_name: string
  read_only: boolean
  structure_state: 'ready' | 'partial' | 'empty'
  evidence_state: 'confirmed' | 'inferred' | 'unverified'
  scanned_files_count: number
  skipped_sensitive_count: number
  skipped_symlink_count: number
  confirmed_facts_added: number
  applied: boolean
  applied_summary: {
    raw_sources_added: number
    assumptions_added: number
    open_questions_added: number
    system_interfaces_added: number
    confirmed_facts_added: number
  }
  ard_draft: {
    problem: string
    scope: string
    acceptance: Array<{ ac_id: string; statement: string; verification: string; source_ref: string }>
    requires_human_lock: boolean
  }
  created_ard: Record<string, unknown> | null
  intake_result: RepoIntakeResult
}

export interface PrototypeSafePreview {
  prototype_id: string
  title: string
  artifact_ref: string
  sha256: string
  bytes_size: number
  sandbox_policy: 'allow-scripts'
  csp_injected: boolean
  csp: string
  html: string
}

export interface AcRunsSummary {
  status: 'none' | 'valid' | 'corrupt'
  total_count: number
  completed_count: number
  approved_count: number
  promoted_count: number
  pending_review_count: number
  runs: AcWorkerRun[]
  error?: string
}

export interface AllowedWorkspaceOption {
  workspace_id: string
  name: string
  label: string
  scope: 'engagement_relative' | 'allowed_root' | string
  readonly: boolean
}

export interface AllowedWorkspacesResponse {
  env_var: string
  configured: boolean
  allowed_roots_count: number
  allow_engagement_relative: boolean
  workspaces: AllowedWorkspaceOption[]
}

export type GovernanceTierMode = 'solo_fast' | 'enterprise_strict'

export interface GovernanceIronGuardrail {
  id: string
  label: string
  enforced: boolean
  immutable: boolean
}

export interface GovernanceTierView {
  schema_version: string
  engagement_id: string
  mode: GovernanceTierMode
  label: string
  tagline: string
  persisted: boolean
  updated_at: string
  updated_by: string
  note: string
  iron_guardrails: GovernanceIronGuardrail[]
  recommended_workflow_steps: string[]
  relaxable_ceremonies: Record<string, boolean>
}

export interface EdgeSystemStatus {
  edge: {
    available: boolean
    engine: 'rust_bandi_edge' | 'python_fallback' | string
    version: string
    binary_present: boolean
    binary_name?: string
    zero_external_crates: boolean
    capabilities: string[]
  }
  wasm_sandbox?: {
    available: boolean
    engine: string
    bandi_edge_version: string
    guarantees: {
      zero_imports: boolean
      zero_fs: boolean
      zero_network: boolean
      fuel_metered: boolean
      max_memory_mib: number
      max_fuel_instructions: number
    }
  }
  docling: {
    sidecar_configured: boolean
    sidecar_private_network: boolean
    fallback_available: boolean
    supported_extensions: string[]
    license_target: string
  }
}

export interface HaSystemStatus {
  storage: {
    active_backend: 'file' | 'postgres' | string
    ha_mode: string
    schema_version?: string
    supports_multi_replica_console: boolean
    supports_multi_replica_portal: boolean
    postgres: {
      configured: boolean
      host: string
      port: number
      database: string
      sslmode: string
    }
    pg_pool?: {
      pooled: boolean
      dialect: string
      min_size: number
      max_size: number
      pool_size: number
      pool_available: number
      requests_waiting: number
      requests_num: number
      pool_timeouts: number
      statement_timeout_ms: number
    } | null
  }
  wasm_sandbox: NonNullable<EdgeSystemStatus['wasm_sandbox']>
  edge_doctor?: {
    ok: boolean
    engine: string
    summary: {
      passed: number
      warned: number
      failed: number
      total: number
    }
    checks: Array<{
      id: string
      status: string
      message: string
    }>
  }
}

export interface ReadonlyToolMeta {
  tool_id: string
  title: string
  description: string
  readonly: boolean
  supports_l3_airgap: boolean
  enabled: boolean
  blocked_reason: string
  input_schema: Record<string, string>
}

export interface ReadonlyToolsCatalogResponse {
  schema_version: string
  engagement_id: string
  data_level: DataLevel
  edge_engine: EdgeSystemStatus['edge']
  docling_bridge: EdgeSystemStatus['docling']
  tools: ReadonlyToolMeta[]
}

export interface ReadonlyToolRunResponse {
  ok: boolean
  engagement_id: string
  data_level: DataLevel
  tool_id: string
  actor: string
  verdict: 'PASS' | 'WARN' | 'BLOCK' | string
  result: Record<string, unknown>
  tool_receipt_preview: {
    schema_version: string
    tool_id: string
    command_digest: string
    input_sha256: string
    artifact_sha256: string
    verdict: string
    pii_scrubbed: boolean
    generated_at: string
  }
}

export interface DocumentIntakeResponse {
  document: {
    ok: boolean
    parser_backend: 'docling_mit' | 'stdlib_fallback' | string
    filename: string
    extension: string
    bytes: number
    source_sha256: string
    output_sha256: string
    sections_count: number
    chunks_count: number
    chunks: Array<{
      chunk_id: string
      heading: string
      chars: number
      sha256: string
      excerpt: string
    }>
    markdown_preview: string
    pii_scrubbed: boolean
    pii_detected_kinds: string[]
  }
  applied_to_ledger: boolean
  raw_source: Record<string, unknown> | null
}

export interface McpInvocationRecord {
  ts: string
  transport: string
  operator_id: string
  role: string
  auth_kind: string
  session_prefix: string
  engagement_id: string
  tool_name: string
  status: string
  error_code: string
  duration_ms: number
  capture_content_policy: string
}

export interface McpProposalRecord {
  proposal_id: string
  engagement_id: string
  action_type: string
  summary: string
  status: string
  mutated_delivery_state: boolean
  requested_by: string
  operator_id: string
  role: string
  created_at: string
  review_route: string
  version?: number
  decided_by?: string
  decided_role?: string
  decided_at?: string
  decision_note?: string
  decision_event_id?: string
}

export interface McpProposalDecideResponse {
  proposal: McpProposalRecord
}

export interface TrailReviewRecord {
  schema_version: string
  review_id: string
  engagement_id: string
  signature_meaning: 'review' | 'qa_release' | string
  signature_meaning_label?: string
  event_seq_from: number
  event_seq_to: number
  events_total_at_review: number
  event_head_hash: string
  chain_verified: boolean
  mcp_invocations_count?: number
  mcp_proposals_decided_count?: number
  reviewer_actor?: string
  reviewer_role: string
  reviewer_display_name: string
  note: string
  reviewed_at: string
  event_id: string
  regulatory_certification: boolean
}

export interface TrailReviewsResponse {
  engagement_id: string
  reviews: TrailReviewRecord[]
  count: number
  regulatory_certification: boolean
}

export interface TrailReviewCreateResponse {
  review: TrailReviewRecord
}

export interface A2aAgentCard {
  schemaVersion: string
  protocolVersion: string
  name: string
  description: string
  url?: string
  version: string
  capabilities: {
    streaming?: boolean
    pushNotifications?: boolean
    stateTransitionHistory?: boolean
    readOnlyTaskProjection?: boolean
  }
  skills: Array<{
    id: string
    name: string
    description: string
    tags?: string[]
  }>
  honestBoundaries?: {
    mutatesCoreDeliveryState: boolean
    regulatoryCertification: boolean
    secondStateMachine: boolean
  }
}

export interface A2aTaskProjection {
  schemaVersion: string
  id: string
  contextId: string
  runId: string
  acId?: string
  status: {
    state: string
    sourceWorkerStatus: string
    timestamp: string
    requiresHumanReview: boolean
  }
  readOnlyProjection: boolean
}

export interface McpProtectedResourceMeta {
  resource: string
  authorization_servers: string[]
  bearer_methods_supported: string[]
  scopes_supported: string[]
  resource_name: string
  bandi_readonly_only: boolean
  stateless_core?: boolean
  elicitation_supported?: boolean
  mcp_protocol_version: string
  supported_protocol_versions?: string[]
}

export interface McpInvocationsResponse {
  schema_version: string
  capture_content: string
  invocations: McpInvocationRecord[]
  count: number
  proposals?: McpProposalRecord[]
  proposals_count?: number
  protected_resource?: McpProtectedResourceMeta
}

export interface SupportBundleResponse {
  filename: string
  support_bundle: {
    ok: boolean
    schema_version: string
    engine: string
    doctor_ok: boolean
    file_count: number
    logs_collected: number
    redacted_lines: number
    bundle_sha256: string
    signed?: boolean
    hmac_alg?: string
    bundle_hmac_sha256?: string
    zip_bytes: number
  }
  content_base64: string
}

export interface ArchiveVerifyResponse {
  filename: string
  kind: 'backup' | 'airgap' | 'compliance_pack' | 'invalid_zip' | string
  verification: {
    ok: boolean
    valid?: boolean
    engine?: string
    code?: string
    error?: string
    format_version?: number
    schema_version?: string
    storage_backend?: string
    file_count?: number
    bundle_sha256?: string
    kv_rows_verified?: number
    events_verified?: number
    engagements_verified?: number
    corrupt_items?: Array<{ engagement_id: string; item: string; error: string }>
  }
}

export interface SystemIndexStatusResponse {
  index: {
    backend?: string
    present?: boolean
    fresh?: boolean
    engagement_count?: number
    db_path?: string
    rebuilt_at?: string
    [key: string]: unknown
  }
}
