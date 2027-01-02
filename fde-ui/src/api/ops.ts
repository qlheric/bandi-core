import { buildJsonAuthHeaders, errorFromResponse, getJson, postJson } from '../api'
import type {
  A2aAgentCard,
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
  PreCutoverChecklistView,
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

export async function getPreCutoverChecklist(id: string): Promise<{ pre_cutover: PreCutoverChecklistView }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/pre-cutover`)
}

export async function savePreCutoverChecklist(
  id: string,
  items: Array<{
    item_id: string
    checked?: boolean
    waived?: boolean
    evidence_ref?: string
    waiver_reason?: string
  }>,
  expectedVersion?: number,
): Promise<{ pre_cutover: PreCutoverChecklistView }> {
  const payload: Record<string, unknown> = { items }
  if (typeof expectedVersion === 'number' && Number.isInteger(expectedVersion) && expectedVersion >= 0) {
    payload.expected_version = expectedVersion
  }
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/pre-cutover`, payload)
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

export interface BinarySupportBundleResult {
  filename: string
  bytes: number
  transport: 'binary_stream' | 'json_base64'
  engine: string
  signed: boolean
  sha256: string
  file_count?: number
  redacted_lines?: number
  hmac_alg?: string
}

const BINARY_TRANSFER_TIMEOUT_MS = 60_000

async function fetchWithTimeout(
  url: string,
  init: RequestInit,
  timeoutMs: number = BINARY_TRANSFER_TIMEOUT_MS,
): Promise<Response> {
  const controller = new AbortController()
  const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await fetch(url, { ...init, signal: controller.signal })
  } finally {
    window.clearTimeout(timeoutId)
  }
}

/** 优先以 `?format=binary` 流式直出 ZIP（零 33% Base64 膨胀）；兼容旧 stdlib 后端 JSON 回退。 */
export async function downloadSupportBundleBinary(input?: {
  sign?: boolean
  airgap?: boolean
}): Promise<{ blob: Blob; meta: BinarySupportBundleResult }> {
  const headers: Record<string, string> = {
    ...buildJsonAuthHeaders(),
    Accept: 'application/zip, application/json',
  }
  const res = await fetchWithTimeout('/api/fde/system/support-bundle?format=binary', {
    method: 'POST',
    credentials: 'same-origin',
    headers,
    body: JSON.stringify(input ?? { sign: true }),
  })
  if (!res.ok) {
    throw await errorFromResponse(res)
  }
  const ctype = (res.headers.get('content-type') || '').toLowerCase()
  if (ctype.includes('application/zip') || ctype.includes('application/octet-stream')) {
    const blob = await res.blob()
    let parsedMeta: Record<string, unknown> = {}
    const rawMeta = res.headers.get('x-support-bundle-meta') || ''
    if (rawMeta) {
      try {
        parsedMeta = JSON.parse(rawMeta) as Record<string, unknown>
      } catch (parseErr) {
        // 响应头元数据 JSON 非预期格式时降级默认文件名，记录告警便于排查
        console.warn('[bandi-ops] invalid X-Support-Bundle-Meta header:', parseErr)
        parsedMeta = {}
      }
    }
    const filename = String(parsedMeta.filename || 'bandi-support-bundle.zip')
    return {
      blob,
      meta: {
        filename,
        bytes: Number(parsedMeta.bytes || blob.size),
        transport: 'binary_stream',
        engine: String(parsedMeta.engine || 'bandi-edge'),
        signed: Boolean(parsedMeta.signed),
        sha256: String(parsedMeta.sha256 || ''),
      },
    }
  }
  const jsonPayload = (await res.json()) as SupportBundleResponse
  const binary = window.atob(jsonPayload.content_base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  const blob = new Blob([bytes], { type: 'application/zip' })
  return {
    blob,
    meta: {
      filename: jsonPayload.filename,
      bytes: jsonPayload.support_bundle.zip_bytes || blob.size,
      transport: 'json_base64',
      engine: jsonPayload.support_bundle.engine,
      signed: Boolean(jsonPayload.support_bundle.signed),
      sha256: jsonPayload.support_bundle.bundle_sha256,
      file_count: jsonPayload.support_bundle.file_count,
      redacted_lines: jsonPayload.support_bundle.redacted_lines,
      hmac_alg: jsonPayload.support_bundle.hmac_alg,
    },
  }
}

/** 优先以原始二进制流直传 ZIP 归档验真（64 KiB 服务端分块落盘，消除 33% Base64 膨胀）。 */
export async function verifySystemArchiveBinary(file: File): Promise<ArchiveVerifyResponse> {
  const authHeaders = buildJsonAuthHeaders()
  delete authHeaders['Content-Type']
  const headers: Record<string, string> = {
    ...authHeaders,
    'Content-Type': 'application/zip',
    Accept: 'application/json',
    'X-Archive-Filename': encodeURIComponent(file.name),
  }
  const res = await fetchWithTimeout(
    `/api/fde/system/verify-archive?filename=${encodeURIComponent(file.name)}`,
    {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: file,
    },
  )
  if (!res.ok) {
    throw await errorFromResponse(res)
  }
  return (await res.json()) as ArchiveVerifyResponse
}

export async function getSystemIndexStatus(): Promise<SystemIndexStatusResponse> {
  return getJson('/api/fde/system/index')
}

export async function rebuildSystemIndex(): Promise<SystemIndexStatusResponse> {
  return postJson('/api/fde/system/index/rebuild', {})
}
