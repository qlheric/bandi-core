import type { DataLevel, Stage, TemplateReport } from '../types'
import type { EdgeSystemStatus } from './ops'

export type FdeAgentRole =
  | 'fde_lead'
  | 'discovery_ard'
  | 'builder'
  | 'independent_reviewer'
  | 'ops_handover'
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
