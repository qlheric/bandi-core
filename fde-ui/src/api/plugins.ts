import { getJson, postJson } from '../api'
import type {
  AgentCardMeta,
  AgentListResponse,
  AgentRouteResult,
  CapabilityPacksResponse,
  DispatchPlanResult,
  EvalSummary,
  Evidence,
  FdeAgentRole,
  ReadonlyToolRunResponse,
  ReadonlyToolsCatalogResponse,
  TemplateLifecycleResponse,
} from '../types'

export async function listAgentCards(): Promise<AgentListResponse> {
  return getJson<AgentListResponse>('/api/fde/agents')
}

export async function transitionAgentCard(
  agentId: string,
  input: {
    target_status: 'verified' | 'active' | 'degraded' | 'retired'
    reason?: string
    eval_suite_ref?: string
    eval_artifact_sha256?: string
    pass_rate?: number
    reviewed_by?: string
  },
): Promise<{ agent: AgentCardMeta }> {
  return postJson(`/api/fde/agents/${encodeURIComponent(agentId)}/transition`, input)
}

export async function simulateAgentRoute(input: {
  role: FdeAgentRole
  data_level: 'L1' | 'L2' | 'L3'
  builder_model_family?: string
  pinned_agent_id?: string
  prefer_low_cost?: boolean
}): Promise<{ routing: AgentRouteResult }> {
  return postJson('/api/fde/agents/route', input)
}

export async function listCapabilityPacks(
  includeKnowledge = false,
): Promise<CapabilityPacksResponse> {
  const qs = includeKnowledge ? '?include_knowledge=1' : ''
  return getJson<CapabilityPacksResponse>(`/api/fde/capability-packs${qs}`)
}

export async function simulateDispatchPlan(
  id: string,
  input: {
    fde_role: FdeAgentRole
    task_type?: string
    requested_write?: boolean
    builder_model_family?: string
    pinned_agent_id?: string
    prefer_low_cost?: boolean
  },
): Promise<{ dispatch_plan: DispatchPlanResult }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/dispatch-plan`, input)
}

export async function listEvalRuns(
  id: string,
): Promise<{ engagement_id: string; eval_summary: EvalSummary }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/eval-runs`)
}

export async function executeEvalRun(
  id: string,
  input: {
    suite_name: string
    target_agent?: string
    cases: Array<{
      case_id: string
      prompt?: string
      output_text?: string
      expected_substrings?: string[]
      forbidden_substrings?: string[]
    }>
    record_evidence_ac_ids?: string[]
  },
): Promise<{ eval_run: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/eval-runs`, input)
}

export async function promoteAgentWithEvalRun(
  id: string,
  runId: string,
  input: {
    agent_id: string
    reviewed_by: string
    reason?: string
  },
): Promise<{ agent: AgentCardMeta; eval_run_id: string; artifact_sha256: string; pass_rate: number }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/eval-runs/${encodeURIComponent(runId)}/promote-agent`,
    input,
  )
}

export async function recordEvidenceFromEvalRun(
  id: string,
  runId: string,
  acIds: string[],
): Promise<{ evidence: Evidence }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/eval-runs/${encodeURIComponent(runId)}/record-evidence`,
    { ac_ids: acIds },
  )
}

export async function recordCatalogReuse(input: {
  template_id: string
  base_version: string
  new_version: string
  engagement_id: string
  customer_ref: string
  success: boolean
  evidence_ref: string
  notes?: string
}): Promise<TemplateLifecycleResponse> {
  return postJson('/api/fde/catalog-lifecycle/reuse', input)
}

export async function recordCatalogFeedback(input: {
  template_id: string
  base_version: string
  new_version: string
  knowledge_refs?: string[]
  component_refs?: string[]
  lesson_refs?: string[]
}): Promise<TemplateLifecycleResponse> {
  return postJson('/api/fde/catalog-lifecycle/feedback', input)
}

export async function reviewCatalogTemplate(input: {
  template_id: string
  base_version: string
  target_level: 'accelerator' | 'certified_solution'
  decision?: 'approved' | 'rejected'
  note?: string
}): Promise<{
  review: {
    template_id: string
    base_version: string
    target_level: string
    reviewer: string
    decision: string
    attestation_sha256: string
  }
}> {
  return postJson('/api/fde/catalog-lifecycle/review', input)
}

export async function promoteCatalogTemplate(input: {
  template_id: string
  base_version: string
  new_version: string
  target_level: 'accelerator' | 'certified_solution'
  reviewed_by: string
  reason?: string
  require_verified_review?: boolean
}): Promise<TemplateLifecycleResponse> {
  return postJson('/api/fde/catalog-lifecycle/promote', input)
}

export async function getReadonlyToolsCatalog(id: string): Promise<ReadonlyToolsCatalogResponse> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/tools/catalog`)
}

export async function runReadonlyTool(
  id: string,
  input: { tool_id: string; workspace_dir?: string; args?: Record<string, unknown> },
): Promise<ReadonlyToolRunResponse> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/tools/run`, input)
}
