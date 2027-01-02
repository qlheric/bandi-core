import { getJson, postJson } from './core'

export interface HarnessSenseResult {
  exists: boolean
  languages: string[]
  noncode_kinds: string[]
  detected_noncode_suites?: string[]
  suggested_track: 'code_patch' | 'noncode_eval'
  detected_runners: string[]
  has_unified_verifier: boolean
  confidence: string
  needs_scope_confirmation: boolean
  scope_chip: string
}

export interface HarnessLimits {
  max_steps: number
  max_session_tokens: number
  warn_token_ratio: number
  max_wall_seconds: number
  repeat_tool_call_stop: number
  compaction_char_threshold: number
}

export interface HarnessSenseResponse {
  engagement_id: string
  workspace_ref: string
  sense: HarnessSenseResult
  default_limits: HarnessLimits
  tool_primitives: string[]
}

export interface HarnessPendingPermission {
  permission_id: string
  tool: string
  command: string
  reason: string
  status: string
}

export interface HarnessTurnEndReason {
  kind: string
  detail: string
  retryable: boolean
}

export interface HarnessVerificationSummary {
  track?: string
  passed?: boolean
  verdict?: string
  reason?: string
  changed_files?: string[]
  patch_sha256?: string
  tier0_passed?: boolean
  tier0_blockers?: number
  tier1_executed?: boolean
  tier1_passed?: boolean
  tier1_status?: string
  suite_id?: string
  domain?: string
  total_cases?: number
  pass_rate?: number
  redline_violations?: number
  failed_redline_cases?: string[]
  failed_abstention_cases?: string[]
  failed_core_cases?: string[]
  eval_run_id?: string
  zero_trust_reverified?: boolean
  auto_promoted?: boolean
  auto_approved?: boolean
  truncated?: boolean
}

export interface HarnessPromotionRecord {
  evidence_id: string
  reviewed_by: string
  reviewed_at: string
  signoff_event_id: string
  verified_by_runner: boolean
  cross_family_verified: boolean
  comment: string
}

export interface HarnessSessionHeader {
  schema_version: string
  session_id: string
  engagement_id: string
  ac_id: string
  goal: string
  actor: string
  artifact_track: 'code_patch' | 'noncode_eval'
  provider_kind: 'openai_compat' | 'anthropic'
  model: string
  phase: string
  workspace_mode: string
  sandbox_dir: string
  source_workspace: string
  parent_session_id: string
  parent_checkpoint_seq: number
  step_count: number
  total_tokens: number
  token_warned: boolean
  cancel_requested: boolean
  event_count: number
  limits: HarnessLimits
  pending_permission: HarnessPendingPermission | null
  turn_end_reason: HarnessTurnEndReason | null
  verification_summary: HarnessVerificationSummary | null
  promotion?: HarnessPromotionRecord | null
  blob_key: string
  blob_sha256: string
  created_at: string
  updated_at: string
}

export interface HarnessEventItem {
  seq: number
  ts: string
  kind: string
  turn_id: string
  data: Record<string, unknown>
}

export interface HarnessEngineOption {
  engine_id: string
  display_name: string
  track: 'track1' | 'track2'
  model_family: string
  transport: string
  installed: boolean
  allowed: boolean
  available: boolean
  blocked_reason: string
  supports_acp_future: boolean
}

export interface HarnessBlindReviewRecord {
  review_verification_tier: string
  cross_family_verified: boolean
  reviewer_engine: string
  reviewer_family: string
  builder_family_excluded: boolean
  verdict: 'approved' | 'changes_requested' | 'needs_human'
  summary: string
  findings: string[]
  requested_by: string
  auto_promoted: boolean
}

export interface StartHarnessSessionInput {
  ac_id: string
  goal: string
  engine?: string
  transport?: 'stream_cli' | 'acp_stdio'
  artifact_track?: 'code_patch' | 'noncode_eval'
  provider_kind?: 'openai_compat' | 'anthropic'
  base_url?: string
  model?: string
  api_key_env?: string
  workspace?: string
  noncode_suite_rel?: string
  run_docker_tests?: boolean
  docker_runner?: string
  run_sync?: boolean
  limits?: Partial<HarnessLimits>
}

export function promoteHarnessSession(
  engagementId: string,
  sessionId: string,
  input: { comment?: string; evidence_id?: string; visibility?: 'internal' | 'client' },
): Promise<{ session: HarnessSessionHeader; promotion: HarnessPromotionRecord; evidence: Record<string, unknown>; signoff_event_id: string; events: HarnessEventItem[] }> {
  return postJson<{ session: HarnessSessionHeader; promotion: HarnessPromotionRecord; evidence: Record<string, unknown>; signoff_event_id: string; events: HarnessEventItem[] }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}/promote`,
    input,
  )
}

export function harnessPatchPackPath(engagementId: string, sessionId: string): string {
  return `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}/patch-pack`
}

export function fetchHarnessEngines(engagementId: string): Promise<{ engagement_id: string; engines: HarnessEngineOption[] }> {
  return getJson<{ engagement_id: string; engines: HarnessEngineOption[] }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/engines`,
  )
}

export function runHarnessBlindReview(
  engagementId: string,
  sessionId: string,
  input: { reviewer_engine: string; model?: string; timeout_s?: number },
): Promise<{ session: HarnessSessionHeader; blind_review: HarnessBlindReviewRecord; events: HarnessEventItem[] }> {
  return postJson<{ session: HarnessSessionHeader; blind_review: HarnessBlindReviewRecord; events: HarnessEventItem[] }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}/blind-review`,
    input,
  )
}

export function fetchHarnessSense(engagementId: string, workspace = ''): Promise<HarnessSenseResponse> {
  const qs = workspace ? `?workspace=${encodeURIComponent(workspace)}` : ''
  return getJson<HarnessSenseResponse>(`/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sense${qs}`)
}

export function listHarnessSessions(engagementId: string): Promise<{ sessions: HarnessSessionHeader[]; count: number }> {
  return getJson<{ sessions: HarnessSessionHeader[]; count: number }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions`,
  )
}

export function getHarnessSession(
  engagementId: string,
  sessionId: string,
): Promise<{ session: HarnessSessionHeader; events: HarnessEventItem[]; acp_active?: boolean }> {
  return getJson<{ session: HarnessSessionHeader; events: HarnessEventItem[]; acp_active?: boolean }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}`,
  )
}

export function followupHarnessSession(
  engagementId: string,
  sessionId: string,
  input: { goal: string; run_docker_tests?: boolean; run_sync?: boolean },
): Promise<{ session: HarnessSessionHeader; events?: HarnessEventItem[]; accepted?: boolean }> {
  return postJson<{ session: HarnessSessionHeader; events?: HarnessEventItem[]; accepted?: boolean }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}/followup`,
    input,
  )
}

export function startHarnessSession(
  engagementId: string,
  input: StartHarnessSessionInput,
): Promise<{ session: HarnessSessionHeader; events: HarnessEventItem[] }> {
  return postJson<{ session: HarnessSessionHeader; events: HarnessEventItem[] }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions`,
    input,
  )
}

export function resolveHarnessPermission(
  engagementId: string,
  sessionId: string,
  input: {
    permission_id: string
    decision: 'approved' | 'denied'
    note?: string
    base_url?: string
    api_key_env?: string
  },
): Promise<{ session: HarnessSessionHeader; events: HarnessEventItem[] }> {
  return postJson<{ session: HarnessSessionHeader; events: HarnessEventItem[] }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}/permission`,
    input,
  )
}

export function forkHarnessCheckpoint(
  engagementId: string,
  sessionId: string,
  input: { checkpoint_seq: number; note?: string },
): Promise<{ session: HarnessSessionHeader; events: HarnessEventItem[] }> {
  return postJson<{ session: HarnessSessionHeader; events: HarnessEventItem[] }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}/checkpoint-fork`,
    input,
  )
}

export function cancelHarnessSession(
  engagementId: string,
  sessionId: string,
): Promise<{ session: HarnessSessionHeader; status_text: string }> {
  return postJson<{ session: HarnessSessionHeader; status_text: string }>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/harness/sessions/${encodeURIComponent(sessionId)}/cancel`,
    {},
  )
}
