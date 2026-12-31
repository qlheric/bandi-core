import type { DataLevel } from '../types'
import type { RepoIntakeInjectionSummary } from './receipts'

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

export interface TeamOperatorCreateResponse {
  operator: TeamOperatorMeta
  token: string
}

export type OpportunitySystemType =
  | 'database'
  | 'warehouse'
  | 'api'
  | 'logs'
  | 'documents'
  | 'spreadsheet'
  | 'other'
export type OpportunityAccessMode =
  | 'readonly_replica'
  | 'desensitized_export'
  | 'api_readonly'
  | 'blocked'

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

export interface RepoIntakeResult {
  engagement_id: string
  repo_name: string
  read_only: boolean
  scanned_files_count: number
  skipped_sensitive_count: number
  skipped_symlink_count: number
  raw_sources_draft: Array<{
    kind: string
    title: string
    ref: string
    sha256: string
    bytes_size: number
    excerpt: string
  }>
  ard_ac_drafts: Array<{ ac_id: string; statement: string; verification: string; source_ref: string }>
  evidence_drafts: Array<{ kind: string; ref: string; sha256: string; summary: string }>
  external_receipt_candidates: Array<{
    receipt_kind: string
    ref: string
    sha256: string
    summary: string
  }>
  system_interface_candidates: Array<{
    system_name: string
    interface_ref: string
    protocol: string
    access_mode: string
    notes: string
  }>
  open_questions_draft: string[]
  injection_guard?: RepoIntakeInjectionSummary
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

export interface PatchFinding {
  rule: string
  severity: 'error' | 'warn' | string
  path: string
  line: number
  message: string
}

export interface PatchTier0Report {
  schema_version: string
  verification_tier: string
  runtime_tests_executed: boolean
  passed: boolean
  blocker_count: number
  warning_count: number
  blockers: PatchFinding[]
  warnings: PatchFinding[]
  honest_note?: string
}

export type DockerRunnerKind =
  | 'unittest'
  | 'pytest'
  | 'node_test'
  | 'npm_test'
  | 'go_test'
  | 'cargo_test'

export interface PatchAttemptHistoryItem {
  attempt: number
  phase: string
  patch_sha256?: string
  tier0_passed?: boolean
  tier1_status?: string
  tests_executed?: number
  duration_ms?: number
  failure_summary?: string
}

export interface PatchTier1Report {
  schema_version: string
  verification_tier: string
  status: 'disabled' | 'docker_unavailable' | 'passed' | 'failed' | 'timeout' | 'no_tests' | 'skipped_tier0_failed' | string
  executed: boolean
  passed: boolean
  exit_code?: number
  duration_ms?: number
  tests_executed?: number
  image?: string
  runner?: string
  test_targets?: string[]
  reason?: string
  output_excerpt?: string
}

export interface PatchProposalSummary {
  schema_version?: string
  patch_ref: string
  patch_sha256: string
  changed_files: string[]
  diff_stats: {
    files_changed: number
    lines_added: number
    lines_removed: number
    diff_bytes: number
  }
  readonly_original_workspace: boolean
  auto_applied: boolean
  allow_test_file_edits?: boolean
  passed: boolean
  tier0_report?: PatchTier0Report | null
  tier1_report?: PatchTier1Report | null
  attempt_history?: PatchAttemptHistoryItem[]
  tdrl_attempts?: number
  tdrl_stopped_reason?: string
  repo_map_sha256?: string
  apply_command_hint?: string
  multifile_focus?: {
    triggered: boolean
    reason: string
    focus_files: string[]
  }
}

export interface AcPatchDetail extends PatchProposalSummary {
  engagement_id: string
  run_id: string
  ac_id: string
  unified_diff: string
}

export interface AcWorkerRun {
  schema_version?: string
  run_id: string
  engagement_id: string
  ac_id: string
  mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'local_patch_proposal' | 'external_cli_receipt'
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
  patch_proposal?: PatchProposalSummary | null
  ai_review?: AcAiReview | null
  review: AcWorkerReview | null
  promoted_evidence_id: string
  parent_run_id?: string
  takeover_kind?: 'human_patch_edit' | 'model_escalation' | string
  patch_author_actor?: string
  escalated_from_executor?: string
}

export interface AcWorkerJob {
  run_id: string
  engagement_id: string
  ac_id: string
  mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'local_patch_proposal' | 'external_cli_receipt'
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

export interface FieldDiscoveryConflictSignal {
  topic: string
  topic_label: string
  unit: string
  severity: string
  values: string[]
  refs: string[]
  summary: string
  recommended_action: string
}

export interface FieldDiscoveryDataFinding {
  kind: 'csv' | 'jsonl' | 'sqlite_schema' | string
  rel_path: string
  sha256: string
  engine?: string
  rows_scanned?: number
  total_rows?: number
  table_count?: number
  columns_count?: number
  empty_cell_count?: number
  duplicate_first_col_count?: number
  malformed_lines?: number
  pii_counts_by_kind?: Record<string, number>
  pii_column_hints?: string[]
  has_pii: boolean
  quality_score: number
  issues: string[]
}

export interface FieldDiscoveryInjectionAlert {
  ref: string
  source_type: string
  verdict: string
  severity: string
  action: string
}

export interface FieldDiscoveryReport {
  schema_version: string
  engagement_id: string
  repo_name: string
  read_only: boolean
  ard_auto_locked: boolean
  discovery_sha256: string
  scanned_files_count: number
  code_symbols_summary: {
    engine?: string
    files_scanned?: number
    symbol_count?: number
    truncated?: boolean
    by_kind?: Record<string, number>
  }
  risk_heatmap: {
    overall_level: 'high' | 'medium' | 'low' | string
    high_count: number
    medium_count: number
    categories: {
      sop_conflicts: number
      pii_exposures: number
      injection_alerts: number
      dirty_datasets: number
      sensitive_files_skipped: number
      symlinks_skipped: number
    }
  }
  sop_conflicts: FieldDiscoveryConflictSignal[]
  data_quality_findings: FieldDiscoveryDataFinding[]
  injection_alerts: FieldDiscoveryInjectionAlert[]
  ard_draft_candidates: Array<{ ac_id: string; statement: string; verification: string; source_ref: string }>
  next_actions: string[]
  applied: boolean
  applied_summary: {
    raw_sources_added: number
    assumptions_added: number
    open_questions_added: number
    system_interfaces_added: number
    data_sources_merged: number
  }
}

export type GoldenSourceType =
  | 'ac_run_failure'
  | 'portal_cr_rejection'
  | 'field_discovery_conflict'
  | 'sla_log_anomaly'
  | 'manual'

export interface GoldenEvalCase {
  schema_version: string
  case_id: string
  engagement_id: string
  title: string
  description: string
  source_type: GoldenSourceType | string
  source_ref: string
  ac_ids: string[]
  fingerprint_sha256: string
  eval_case: {
    case_id: string
    prompt?: string
    expected_artifacts?: Record<string, unknown>
    assertions: Array<Record<string, unknown>>
    seed?: number
  }
  compiled_sha256: string
  created_at: string
  created_by: string
  active: boolean
}

export interface ShadowDiffTrajectoryDrift {
  case_id: string
  kind: 'tool_set_drift' | 'step_inflation' | 'new_tool_not_allowed_attempt' | string
  added_tools?: string[]
  removed_tools?: string[]
  steps_before?: number
  steps_after?: number
}

export interface ShadowDiffReport {
  schema_version: string
  diff_id: string
  engagement_id: string
  sequence?: number
  verdict: 'IMPROVED' | 'UNCHANGED' | 'REGRESSION_BLOCKED' | string
  regression_blocked: boolean
  baseline_run_id: string
  candidate_run_id: string
  golden_case_count: number
  evaluated_case_count: number
  pass_rate_before: number
  pass_rate_after: number
  pass_rate_delta: number
  newly_failed_cases: string[]
  newly_fixed_cases: string[]
  latency_delta_ms: number | null
  token_cost_delta: number | null
  trajectory_drift_findings: ShadowDiffTrajectoryDrift[]
  report_sha256: string
  created_at: string
  created_by: string
}

export interface PatchHandoffDownloadResult {
  filename: string
  bytes: number
  zip_sha256: string
  patch_sha256: string
  transport: 'binary_stream' | 'json_base64'
}
