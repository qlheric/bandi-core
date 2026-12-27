import { getJson, postJson } from '../api'
import type {
  A2aAgentCard,
  A2aTaskProjection,
  ArchiveVerifyResponse,
  EdgeSystemStatus,
  GovernanceTierMode,
  GovernanceTierView,
  HaSystemStatus,
  McpInvocationsResponse,
  McpProposalDecideResponse,
  PatrolRunRecord,
  PortfolioPatrolResult,
  PortfolioSummary,
  SupportBundleResponse,
  SystemBackupDrillResponse,
  SystemIndexStatusResponse,
  SystemPreflightReport,
  SystemSecurityStatus,
  TeamOperatorCreateInput,
  TeamOperatorCreateResponse,
  TeamOperatorMeta,
  TrailReviewCreateResponse,
  TrailReviewsResponse,
} from '../types'

export async function listOperators(): Promise<TeamOperatorMeta[]> {
  const payload = await getJson<{ operators: TeamOperatorMeta[] }>('/api/fde/operators')
  return payload.operators ?? []
}

export async function createOperator(
  input: TeamOperatorCreateInput,
): Promise<TeamOperatorCreateResponse> {
  return postJson('/api/fde/operators', input)
}

export async function revokeOperator(
  operatorId: string,
): Promise<{ operator: TeamOperatorMeta }> {
  return postJson(`/api/fde/operators/${encodeURIComponent(operatorId)}/revoke`, {})
}

export async function getSystemSecurityStatus(): Promise<SystemSecurityStatus> {
  return getJson<SystemSecurityStatus>('/api/fde/system/security-status')
}

export async function runSystemPreflight(options?: {
  engagementId?: string
  strict?: boolean
  probeLocal?: boolean
}): Promise<{ preflight: SystemPreflightReport }> {
  const params = new URLSearchParams()
  if (options?.engagementId && options.engagementId.trim()) {
    params.set('engagement_id', options.engagementId.trim())
  }
  if (options?.strict) {
    params.set('strict', '1')
  }
  if (options?.probeLocal) {
    params.set('probe_local', '1')
  }
  const qs = params.toString()
  return getJson<{ preflight: SystemPreflightReport }>(
    `/api/fde/system/preflight${qs ? `?${qs}` : ''}`,
  )
}

export async function runSystemBackupDrill(): Promise<SystemBackupDrillResponse> {
  return postJson<SystemBackupDrillResponse>('/api/fde/system/backup', {})
}

export async function getPortfolioSummary(): Promise<{ portfolio: PortfolioSummary }> {
  return getJson<{ portfolio: PortfolioSummary }>('/api/fde/portfolio')
}

export async function runPortfolioPatrol(
  notify?: boolean,
): Promise<{ portfolio_patrol: PortfolioPatrolResult }> {
  const body: Record<string, unknown> = {}
  if (typeof notify === 'boolean') body.notify = notify
  return postJson('/api/fde/portfolio/patrol', body)
}

export async function runEngagementPatrol(
  id: string,
  input?: { patrol_id?: string; notify?: boolean },
): Promise<{ patrol_run: PatrolRunRecord }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/patrol/run`, input ?? {})
}

export async function savePatrolConfig(
  id: string,
  input: {
    suite_name: string
    schedule: string
    min_pass_rate: number
    alert_webhook_ref?: string
  },
): Promise<{ patrol_config: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/patrol/config`, input)
}

export async function getSystemEdgeStatus(): Promise<EdgeSystemStatus> {
  return getJson('/api/fde/system/edge-status')
}

export async function getSystemHaStatus(): Promise<HaSystemStatus> {
  return getJson('/api/fde/system/ha-status')
}

export async function getGovernanceTier(id: string): Promise<{ governance_tier: GovernanceTierView }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/governance-tier`)
}

export async function setGovernanceTier(
  id: string,
  input: { mode: GovernanceTierMode; note?: string },
): Promise<{ governance_tier: GovernanceTierView }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/governance-tier`, input)
}

export async function getMcpInvocations(params?: {
  engagement_id?: string
  limit?: number
}): Promise<McpInvocationsResponse> {
  const qs = new URLSearchParams()
  if (params?.engagement_id) qs.set('engagement_id', params.engagement_id)
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit))
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  return getJson(`/api/fde/system/mcp-invocations${suffix}`)
}

export async function decideMcpProposal(
  proposalId: string,
  input: { decision: 'approved' | 'rejected'; note?: string },
): Promise<McpProposalDecideResponse> {
  return postJson(`/api/fde/system/mcp-proposals/${encodeURIComponent(proposalId)}/decide`, input)
}

export async function listTrailReviews(
  engagementId: string,
  limit = 50,
): Promise<TrailReviewsResponse> {
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/trail-reviews?limit=${encodeURIComponent(String(limit))}`,
  )
}

export async function recordTrailReview(
  engagementId: string,
  input: {
    signature_meaning: 'review' | 'qa_release'
    reviewer_display_name?: string
    note: string
  },
): Promise<TrailReviewCreateResponse> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(engagementId)}/trail-reviews`, input)
}

export async function getA2aAgentCard(): Promise<A2aAgentCard> {
  return getJson('/.well-known/agent-card.json')
}

export async function getA2aTask(
  engagementId: string,
  runId: string,
): Promise<{ task: A2aTaskProjection }> {
  return getJson(
    `/api/fde/a2a/tasks/${encodeURIComponent(engagementId)}/${encodeURIComponent(runId)}`,
  )
}

export async function createSystemSupportBundle(input?: {
  sign?: boolean
  airgap?: boolean
}): Promise<SupportBundleResponse> {
  return postJson('/api/fde/system/support-bundle', input ?? { sign: true })
}

export async function verifySystemArchive(input: {
  filename: string
  content_base64: string
}): Promise<ArchiveVerifyResponse> {
  return postJson('/api/fde/system/verify-archive', input)
}

export async function getSystemIndexStatus(): Promise<SystemIndexStatusResponse> {
  return getJson('/api/fde/system/index')
}

export async function rebuildSystemIndex(): Promise<SystemIndexStatusResponse> {
  return postJson('/api/fde/system/index/rebuild', {})
}
