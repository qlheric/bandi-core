import type {
  A2aAgentCard,
  A2aTaskProjection,
  AcAiReview,
  AcWorkerJob,
  AcWorkerJobEventsResponse,
  AcWorkerRun,
  ActivateEngagementInput,
  AllowedWorkspacesResponse,
  ArchaeologyResult,
  ArchiveVerifyResponse,
  Ard,
  AssessChangeRequestInput,
  ChangeRequest,
  ChangeRequestResponse,
  ChangeRequestsResponse,
  ContextLedgerSummary,
  CreateArdInput,
  CreateEngagementInput,
  CreateEvidenceInput,
  DataLevel,
  DataOpportunityMap,
  DataOpportunitySource,
  DecidePocContractInput,
  DocumentIntakeResponse,
  EdgeSystemStatus,
  EmergencyLeadInput,
  EngagementDetail,
  EngagementIntake,
  EngagementSummary,
  Evidence,
  GovernanceTierMode,
  GovernanceTierView,
  GoLivePacket,
  HaSystemStatus,
  HandoverBundleMeta,
  McpInvocationsResponse,
  McpProposalDecideResponse,
  ReadonlyToolRunResponse,
  ReadonlyToolsCatalogResponse,
  SupportBundleResponse,
  SystemIndexStatusResponse,
  TrailReviewCreateResponse,
  TrailReviewsResponse,
  InviteIssueInput,
  InviteIssueResponse,
  InvitesResponse,
  InviteMeta,
  PocContract,
  PostLaunchReview,
  PostReviewInput,
  PrototypeSafePreview,
  PublishResponse,
  RecordShadowRunInput,
  ReleasePreview,
  RepoIntakeResult,
  SavePocContractInput,
  SaveSolutionManifestInput,
  ScorecardDimensionEntry,
  ScorecardDimensionKey,
  ScorecardRecord,
  ShadowRunRecord,
  SolutionManifest,
  SystemBackupDrillResponse,
  SystemPreflightReport,
  SystemSecurityStatus,
  AdoptionPlan,
  AgentCardMeta,
  AgentListResponse,
  AgentRouteResult,
  CapabilityPacksResponse,
  DispatchPlanResult,
  EvalSummary,
  FdeAgentRole,
  PatrolRunRecord,
  PortfolioPatrolResult,
  PortfolioSummary,
  TemplateLifecycleResponse,
  OperateConfig,
  TeamOperatorCreateInput,
  TeamOperatorCreateResponse,
  TeamOperatorMeta,
  UpdateEvidenceResponse,
  EvidenceVisibility,
  TemplateCatalogItem,
  TemplateDetailResponse,
  TemplateFilters,
  TemplatesResponse,
} from './types'

/** 与 Console 共用的内部 token 存储键（TASK-083：不新建 key、不打印 token）。 */
const CONSOLE_TOKEN_KEY = 'bandi.console.token'

export type TokenPromptReason = 'unauthorized' | 'retry_failed'
type TokenPromptHandler = (reason: TokenPromptReason) => Promise<string | null>

let tokenPromptHandler: TokenPromptHandler | null = null
let tokenPromptPromise: Promise<string | null> | null = null
/** v2.4.0：浏览器 HttpOnly Cookie 会话对应的内存态容器（绝不落 localStorage）。 */
const browserAuthState: {
  csrfToken: string
  actor: { role: string; email: string; auth_kind: string; can_write: boolean } | null
} = {
  csrfToken: '',
  actor: null,
}

export interface BrowserAuthConfig {
  cookie_auth: boolean
  csrf_header: string
  oidc_pkce: {
    enabled: boolean
    client_id: string
    scope: string
    pkce_method: string
  }
}

export function getBrowserAuthActor() {
  return browserAuthState.actor
}

export function hasActiveBrowserAuth(): boolean {
  return Boolean(browserAuthState.actor || storedConsoleToken())
}

function storedConsoleToken(): string {
  try {
    return window.localStorage.getItem(CONSOLE_TOKEN_KEY) || ''
  } catch {
    /* localStorage 不可用 ⇒ 退回未存令牌状态 */
    return ''
  }
}

function storeConsoleToken(value: string): void {
  try {
    if (value) {
      window.localStorage.setItem(CONSOLE_TOKEN_KEY, value)
    } else {
      window.localStorage.removeItem(CONSOLE_TOKEN_KEY)
    }
  } catch {
    /* localStorage 不可用 ⇒ 只是这次重试带得上 */
  }
}

export function hasStoredConsoleToken(): boolean {
  return Boolean(storedConsoleToken())
}

export function setConsoleToken(value: string): void {
  storeConsoleToken(value.trim())
}

export function clearConsoleToken(): void {
  storeConsoleToken('')
}

/** 注册自定义模态认证弹窗处理器（替代浏览器原生 prompt，并按并发请求单例合并）。 */
export function registerTokenPrompt(handler: TokenPromptHandler | null): void {
  tokenPromptHandler = handler
}

export function isAuthError(cause: unknown): boolean {
  return cause instanceof Error && cause.message === '401 Unauthorized'
}

async function promptForConsoleToken(reason: TokenPromptReason): Promise<string | null> {
  if (!tokenPromptHandler) {
    return null
  }
  if (!tokenPromptPromise) {
    const active = tokenPromptHandler(reason).finally(() => {
      tokenPromptPromise = null
    })
    tokenPromptPromise = active
  }
  return tokenPromptPromise
}

/** TASK-114：安全错误码（后端 `{"error":{"code","message"}}` 形状），供 UI 显示，不带 raw body。 */
export class ApiError extends Error {
  code: string
  status: number

  constructor(status: number, code: string, message: string) {
    super(message || code || `HTTP ${status}`)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

/** 从错误响应里提取安全 code/message；解析失败退回 HTTP 状态文本。 */
async function errorFromResponse(response: Response): Promise<ApiError> {
  const fallback = `${response.status} ${response.statusText}`.trim()
  try {
    const payload = (await response.json()) as {
      error?: { code?: string; message?: string } | string
    }
    const err = payload?.error
    if (err && typeof err === 'object') {
      return new ApiError(response.status, err.code || 'error', err.message || fallback)
    }
    if (typeof err === 'string' && err) {
      return new ApiError(response.status, 'error', err)
    }
  } catch {
    /* 非 JSON 错误体 ⇒ 只报状态 */
  }
  return new ApiError(response.status, 'http_error', fallback)
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  return requestJson<T>(path, false, 'GET', undefined, signal)
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  return requestJson<T>(path, false, 'POST', body)
}

async function requestJson<T>(
  path: string,
  retried: boolean,
  method: 'GET' | 'POST' = 'GET',
  body?: unknown,
  externalSignal?: AbortSignal,
): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = storedConsoleToken()
  if (token) {
    headers['X-Console-Token'] = token
  }
  if (method !== 'GET' && browserAuthState.csrfToken) {
    headers['X-FDE-CSRF'] = browserAuthState.csrfToken
  }
  let payload: string | undefined
  if (method === 'POST') {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body ?? {})
  }
  const controller = new AbortController()
  const onExternalAbort = () => controller.abort()
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort()
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true })
    }
  }
  const timeoutId = window.setTimeout(() => controller.abort(), 60000)
  let response: Response
  try {
    response = await fetch(path, {
      method,
      headers,
      credentials: 'same-origin',
      body: payload,
      signal: controller.signal,
    })
  } finally {
    window.clearTimeout(timeoutId)
    externalSignal?.removeEventListener('abort', onExternalAbort)
  }
  if (response.status === 401) {
    if (!retried) {
      const hadToken = Boolean(token || browserAuthState.actor)
      const entered = await promptForConsoleToken(hadToken ? 'retry_failed' : 'unauthorized')
      const value = entered === null ? '' : entered.trim()
      if (value) {
        // 优先兑换为 HttpOnly Cookie 会话，旧后端 404 时无缝回退 header 令牌
        const cookieOk = await loginWithConsoleTokenCookie(value)
        if (!cookieOk) {
          storeConsoleToken(value)
        }
        if (method === 'GET') {
          return externalSignal
            ? requestJson<T>(path, true, 'GET', undefined, externalSignal)
            : requestJson<T>(path, true)
        }
        return externalSignal
          ? requestJson<T>(path, true, method, body, externalSignal)
          : requestJson<T>(path, true, method, body)
      }
    }
    throw new Error('401 Unauthorized')
  }
  if (!response.ok) {
    throw await errorFromResponse(response)
  }
  if (response.status === 204) {
    return {} as T
  }
  return (await response.json()) as T
}

export async function getAuthConfig(): Promise<BrowserAuthConfig | null> {
  try {
    const res = await fetch('/api/fde/auth/config', {
      method: 'GET',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    if (!res.ok) return null
    return (await res.json()) as BrowserAuthConfig
  } catch {
    /* 认证配置探测失败时降级为标准控制台令牌弹窗 */
    return null
  }
}

export async function checkBrowserSession(): Promise<boolean> {
  try {
    const res = await fetch('/api/fde/auth/session', {
      method: 'GET',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    if (!res.ok) {
      browserAuthState.csrfToken = ''
      browserAuthState.actor = null
      return false
    }
    const data = (await res.json()) as {
      authenticated?: boolean
      role?: string
      email?: string
      auth_kind?: string
      can_write?: boolean
      csrf_token?: string
    }
    if (data.authenticated) {
      browserAuthState.csrfToken = String(data.csrf_token || '')
      browserAuthState.actor = {
        role: String(data.role || 'fde_lead'),
        email: String(data.email || ''),
        auth_kind: String(data.auth_kind || 'browser_cookie'),
        can_write: Boolean(data.can_write),
      }
      return true
    }
    return false
  } catch {
    /* 会话探活失败时按未登录处理，由主请求触发认证流程 */
    return false
  }
}

export async function loginWithConsoleTokenCookie(token: string): Promise<boolean> {
  try {
    const res = await fetch('/api/fde/auth/session-login', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-Console-Token': token,
      },
      body: '{}',
    })
    if (!res.ok) return false
    const data = (await res.json()) as {
      ok?: boolean
      role?: string
      email?: string
      auth_kind?: string
      can_write?: boolean
      csrf_token?: string
    }
    if (data.ok) {
      browserAuthState.csrfToken = String(data.csrf_token || '')
      browserAuthState.actor = {
        role: String(data.role || 'fde_lead'),
        email: String(data.email || ''),
        auth_kind: String(data.auth_kind || 'browser_cookie'),
        can_write: Boolean(data.can_write),
      }
      // 成功换取 HttpOnly Cookie 后清掉浏览器明文 localStorage 令牌
      storeConsoleToken('')
      return true
    }
    return false
  } catch {
    /* 旧后端无 Cookie 兑换端点时返回 false，由调用方安全回退 header 令牌 */
    return false
  }
}

export async function redeemLoopbackBootstrap(rawToken: string): Promise<boolean> {
  try {
    const res = await fetch('/api/fde/auth/bootstrap-redeem', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: rawToken }),
    })
    if (!res.ok) return false
    const data = (await res.json()) as {
      ok?: boolean
      role?: string
      email?: string
      auth_kind?: string
      can_write?: boolean
      csrf_token?: string
    }
    if (data.ok) {
      browserAuthState.csrfToken = String(data.csrf_token || '')
      browserAuthState.actor = {
        role: String(data.role || 'fde_lead'),
        email: String(data.email || ''),
        auth_kind: String(data.auth_kind || 'loopback_bootstrap'),
        can_write: Boolean(data.can_write),
      }
      storeConsoleToken('')
      return true
    }
    return false
  } catch {
    /* 回环引导核销失败时回退常规令牌登录 */
    return false
  }
}

export async function logoutBrowserSession(): Promise<void> {
  try {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (browserAuthState.csrfToken) headers['X-FDE-CSRF'] = browserAuthState.csrfToken
    await fetch('/api/fde/auth/logout', {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: '{}',
    })
  } catch {
    /* 静默清理本地状态 */
  } finally {
    browserAuthState.csrfToken = ''
    browserAuthState.actor = null
    storeConsoleToken('')
  }
}

export async function listEngagements(filters?: {
  q?: string
  stage?: string
  data_level?: string
}): Promise<EngagementSummary[]> {
  const params = new URLSearchParams()
  if (filters?.q?.trim()) params.set('q', filters.q.trim())
  if (filters?.stage?.trim()) params.set('stage', filters.stage.trim())
  if (filters?.data_level?.trim()) params.set('data_level', filters.data_level.trim())
  const qs = params.toString()
  const payload = await getJson<{ items: EngagementSummary[] }>(
    `/api/fde/engagements${qs ? `?${qs}` : ''}`,
  )
  return payload.items ?? []
}

export async function getEngagement(id: string): Promise<EngagementDetail> {
  return getJson<EngagementDetail>(`/api/fde/engagements/${encodeURIComponent(id)}`)
}

// ---------------------------------------------------------------- TASK-114：管理台 API

/** 只读预览：当前已发布版本 vs 白名单候选（不写任何文件/指针/快照）。 */
export async function previewRelease(id: string): Promise<ReleasePreview> {
  return getJson<ReleasePreview>(
    `/api/fde/engagements/${encodeURIComponent(id)}/portal/preview`,
  )
}

/** FDE 显式发布客户 Portal 版本（必须用户显式点击；blocker 由后端 409 拒绝）。 */
export async function publishRelease(id: string, publishedBy?: string): Promise<PublishResponse> {
  const body: Record<string, string> = {}
  if (publishedBy && publishedBy.trim()) {
    body.published_by = publishedBy.trim()
  }
  return postJson<PublishResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/portal/publish`,
    body,
  )
}

/** 邀请列表（仅 metadata；绝无 token / token_hash / invite_url）。 */
export async function listInvites(id: string): Promise<InviteMeta[]> {
  const payload = await getJson<InvitesResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/invites`,
  )
  return payload.invites ?? []
}

/** 签发客户邀请：响应里的 invite_url 含一次性 raw token，只许放组件内存。 */
export async function issueInvite(id: string, input: InviteIssueInput): Promise<InviteIssueResponse> {
  const body: Record<string, unknown> = {
    email: input.email,
    name: input.name,
    role: input.role,
    approval_role: input.approval_role ?? '',
  }
  if (typeof input.ttl_hours === 'number' && Number.isFinite(input.ttl_hours)) {
    body.ttl_hours = input.ttl_hours
  }
  if (input.created_by && input.created_by.trim()) {
    body.created_by = input.created_by.trim()
  }
  if (input.portal_base_url && input.portal_base_url.trim()) {
    body.portal_base_url = input.portal_base_url.trim()
  }
  return postJson<InviteIssueResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/invites`,
    body,
  )
}

/** 撤销邀请（连带撤销其会话；返回 metadata）。 */
export async function revokeInvite(
  id: string,
  inviteId: string,
  input?: { actor_email?: string; reason?: string },
): Promise<InviteMeta> {
  const body: Record<string, string> = {}
  if (input?.actor_email && input.actor_email.trim()) body.actor_email = input.actor_email.trim()
  if (input?.reason && input.reason.trim()) body.reason = input.reason.trim()
  return postJson<InviteMeta>(
    `/api/fde/engagements/${encodeURIComponent(id)}/invites/${encodeURIComponent(inviteId)}/revoke`,
    body,
  )
}

/** 切换证据可见性（只改候选；不自动发布，需到 Release 显式发布才进客户 Portal）。 */
export async function setEvidenceVisibility(
  id: string,
  evidenceId: string,
  visibility: EvidenceVisibility,
  actorEmail?: string,
): Promise<UpdateEvidenceResponse> {
  const body: Record<string, string> = { visibility }
  if (actorEmail && actorEmail.trim()) body.actor_email = actorEmail.trim()
  return postJson<UpdateEvidenceResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/evidence/${encodeURIComponent(evidenceId)}/visibility`,
    body,
  )
}

// ---------------------------------------------------------------- TASK-115：Change Request（FDE 管理台）

// ---------------------------------------------------------------- v0.2：FDE 生产交付主干写入

export async function createEngagement(
  input: CreateEngagementInput,
): Promise<{ engagement: EngagementDetail['engagement']; intake: EngagementIntake }> {
  return postJson('/api/fde/engagements', input)
}

export async function activateEngagement(
  id: string,
  input: ActivateEngagementInput,
): Promise<{ engagement: EngagementDetail['engagement']; intake: EngagementIntake }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/activate`, input)
}

export async function createArd(
  id: string,
  input: CreateArdInput,
): Promise<{ ard: Ard }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/ards`, input)
}

export async function lockArd(id: string, version: number | 'latest' = 'latest'): Promise<{ ard: Ard }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ards/${encodeURIComponent(String(version))}/lock`,
    {},
  )
}

export async function recordEvidence(
  id: string,
  input: CreateEvidenceInput,
): Promise<{ evidence: Evidence }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/evidence`, input)
}

export async function invalidateEvidence(
  id: string,
  evidenceId: string,
  input: { invalidated_by?: string; reason?: string },
): Promise<{ evidence: Evidence }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/evidence/${encodeURIComponent(evidenceId)}/invalidate`,
    input,
  )
}

export async function upsertPacket(
  id: string,
  evidenceIds: string[],
  status: 'draft' | 'ready' = 'ready',
): Promise<{ packet: GoLivePacket }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/packet`, {
    evidence_ids: evidenceIds,
    status,
  })
}

export async function saveSolutionManifest(
  id: string,
  input: SaveSolutionManifestInput,
): Promise<{ solution_manifest: SolutionManifest }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/manifest`, input)
}

export async function exportHandoverBundle(
  id: string,
  includeInternal = false,
): Promise<{ bundle: HandoverBundleMeta }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/handover-bundle`, {
    include_internal: includeInternal,
  })
}

export async function getHandoverReportHtml(
  id: string,
): Promise<{
  handover_report: {
    schema_version: string
    engagement_id: string
    generated_at: string
    report_sha256: string
    bytes: number
    client_evidence_count: number
    ac_total: number
    ac_covered: number
    l3_acceptance: boolean
    dba_reviewed: boolean
    html: string
  }
}> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/handover-report`)
}

export async function savePocContract(
  id: string,
  input: SavePocContractInput,
): Promise<{ poc_contract: PocContract }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/poc-contract`, input)
}

export async function decidePocContract(
  id: string,
  input: DecidePocContractInput,
): Promise<{ poc_contract: PocContract }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/poc-contract/decide`, input)
}

export async function recordShadowRun(
  id: string,
  input: RecordShadowRunInput,
): Promise<{ shadow_run: ShadowRunRecord }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/shadow-runs`, input)
}

export async function setLegalHold(
  id: string,
  input: { enabled: boolean; reason: string; actor?: string },
): Promise<{ legal_hold: { engagement_id: string; enabled: boolean; reason: string; updated_at: string } }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/legal-hold`, input)
}

export async function extractPatternTemplate(
  id: string,
  input: { template_id: string; name: string; owner: string; version?: string },
): Promise<{ template: Record<string, unknown>; saved: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/extract-template`, input)
}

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

export async function saveDataOpportunityMap(
  id: string,
  input: { sources: DataOpportunitySource[]; summary?: string },
): Promise<{ data_opportunity: DataOpportunityMap }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/data-opportunity`, input)
}

export async function saveScorecard(
  id: string,
  input: {
    dimensions: Record<ScorecardDimensionKey, ScorecardDimensionEntry>
    goodhart_guardrails: string[]
    adoption_plan: AdoptionPlan
    operate_config: OperateConfig
  },
): Promise<{ scorecard: ScorecardRecord }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/scorecard`, input)
}

export async function recordPostLaunchReview(
  id: string,
  input: {
    review_id: string
    window: '30d' | '60d' | '90d'
    actual_adoption_rate: number
    value_summary: string
    regression_passed: boolean
    drift_detected: boolean
    incidents?: { p0: number; p1: number; p2: number; p3: number }
    decision: 'continue' | 'tune' | 'rollback'
  },
): Promise<{ review: PostLaunchReview }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/post-launch-review`, input)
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

export async function promoteTaskToEvidence(
  id: string,
  taskId: string,
  acIds?: string[],
): Promise<{ evidence: Evidence }> {
  const body: Record<string, unknown> = {}
  if (acIds && acIds.length > 0) body.ac_ids = acIds
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/tasks/${encodeURIComponent(taskId)}/promote`,
    body,
  )
}

/** CR 列表（只读；与 CLI `cr list --json` 同 shape）。 */
export async function listChangeRequests(id: string): Promise<ChangeRequest[]> {
  const payload = await getJson<ChangeRequestsResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests`,
  )
  return payload.change_requests ?? []
}

/** FDE 影响评估（既有 POST .../assess；actor_role 由后端固定 fde，body 不传）。 */
export async function assessChangeRequest(
  id: string,
  crId: string,
  input: AssessChangeRequestInput,
): Promise<ChangeRequestResponse> {
  const body: Record<string, string> = {
    risk_tier: input.risk_tier,
    impact_analysis: input.impact_analysis,
  }
  if (input.catalog_ref && input.catalog_ref.trim()) body.catalog_ref = input.catalog_ref.trim()
  if (input.catalog_version && input.catalog_version.trim()) {
    body.catalog_version = input.catalog_version.trim()
  }
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/${encodeURIComponent(crId)}/assess`,
    body,
  )
}

/** 紧急 CR 的 FDE Lead 首签（既有 POST .../emergency-lead；actor_role 由后端固定 fde_lead，不传）。 */
export async function emergencyLeadChangeRequest(
  id: string,
  crId: string,
  input: EmergencyLeadInput,
): Promise<ChangeRequestResponse> {
  const body: Record<string, string> = { decision: input.decision }
  if (input.comment && input.comment.trim()) body.comment = input.comment.trim()
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/${encodeURIComponent(crId)}/emergency-lead`,
    body,
  )
}

/** 紧急 CR 24h 复盘登记（既有 POST .../post-review；actor_role 由后端固定 fde，不传；evidence_refs 为 string[]）。 */
export async function recordChangeRequestPostReview(
  id: string,
  crId: string,
  input: PostReviewInput,
): Promise<ChangeRequestResponse> {
  const body: Record<string, unknown> = {
    summary: input.summary,
    evidence_refs: input.evidence_refs,
  }
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/${encodeURIComponent(crId)}/post-review`,
    body,
  )
}

// ---------------------------------------------------------------- v1.8.0：双视角配置、外部只读回执与供应商准入治理

export async function saveOperatingProfile(
  id: string,
  input: {
    operating_mode: 'delivery' | 'buyer_governance' | 'hybrid'
    compliance_profile: 'standard' | 'alcoa_plus' | 'finance_strict'
    vendor_gate_required: boolean
    note?: string
  },
): Promise<{ operating_profile: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/operating-profile`, input)
}

export async function registerVendorBenchmark(
  id: string,
  input: {
    benchmark_id: string
    scenario: string
    split: 'dev' | 'blind'
    dataset_sha256: string
    manifest_sha256: string
    task_count: number
    note?: string
  },
): Promise<{ benchmark: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/vendor-benchmarks`, input)
}

export async function importExternalReceipt(
  id: string,
  input: {
    receipt_kind: 'data_quality' | 'vendor_eval' | 'tool_run'
    receipt_json: string
    source_id?: string
    candidate_id?: string
    benchmark_id?: string
    run_scope?: string
    producer?: string
  },
): Promise<{ receipt: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/external-receipts`, input)
}

export async function createVendorSubmission(
  id: string,
  input: {
    submission_id: string
    vendor_id: string
    vendor_name: string
    candidate_id: string
    artifact_sha256: string
    benchmark_id: string
    artifact_label?: string
  },
): Promise<{ submission: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/vendor-submissions`, input)
}

export async function bindVendorSubmissionReceipt(
  id: string,
  submissionId: string,
  receiptSha256: string,
): Promise<{ submission: Record<string, unknown> }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/vendor-submissions/${encodeURIComponent(submissionId)}/bind-receipt`,
    { receipt_sha256: receiptSha256 },
  )
}

export async function adjudicateVendorSubmission(
  id: string,
  submissionId: string,
  input: {
    decision: 'admitted' | 'conditional' | 'returned'
    reason: string
    adjudicator?: string
    reviewed_by?: string
    conditions?: string[]
    return_reasons?: string[]
  },
): Promise<{ submission: Record<string, unknown> }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/vendor-submissions/${encodeURIComponent(submissionId)}/adjudicate`,
    input,
  )
}

// ---------------------------------------------------------------- TASK-117：Template Catalog（只读）

/** 模板目录列表（只读；过滤只用白名单 query：level/owner/customer/eligible_only）。 */
export async function listTemplates(filters?: TemplateFilters): Promise<TemplateCatalogItem[]> {
  const params = new URLSearchParams()
  if (filters?.level && filters.level.trim()) params.set('level', filters.level.trim())
  if (filters?.owner && filters.owner.trim()) params.set('owner', filters.owner.trim())
  if (filters?.customer && filters.customer.trim()) params.set('customer', filters.customer.trim())
  if (filters?.eligible_only) params.set('eligible_only', '1')
  const qs = params.toString()
  const payload = await getJson<TemplatesResponse>(`/api/fde/templates${qs ? `?${qs}` : ''}`)
  return payload.items ?? []
}

/** 单模板版本详情（只读；template_id / version 均 encodeURIComponent，不拼文件路径）。 */
export async function getTemplate(
  templateId: string,
  version: string,
): Promise<TemplateDetailResponse> {
  return getJson<TemplateDetailResponse>(
    `/api/fde/templates/${encodeURIComponent(templateId)}/${encodeURIComponent(version)}`,
  )
}

// ---------------------------------------------------------------- v2.0.0：上下文四层台账、只读仓库摄取与 AC AI 执行闭环

export async function listAllowedWorkspaces(
  engagementId?: string,
): Promise<AllowedWorkspacesResponse> {
  const params = new URLSearchParams()
  if (engagementId && engagementId.trim()) {
    params.set('engagement_id', engagementId.trim())
  }
  const qs = params.toString()
  return getJson<AllowedWorkspacesResponse>(`/api/fde/allowed-workspaces${qs ? `?${qs}` : ''}`)
}

export async function getContextLedger(id: string): Promise<{ context_ledger: ContextLedgerSummary }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger`)
}

export async function intakeRepo(
  id: string,
  input: { repo_path: string; apply?: boolean; max_files?: number },
): Promise<{ intake_result: RepoIntakeResult }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/intake-repo`, input)
}

export async function addContextFact(
  id: string,
  input: { category: string; statement: string; source_refs?: string[]; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/facts`, input)
}

export async function reviseContextFact(
  id: string,
  factId: string,
  input: { new_statement: string; reason: string; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/facts/${encodeURIComponent(factId)}/revise`,
    input,
  )
}

export async function addContextAssumption(
  id: string,
  input: { statement: string; verification_plan?: string; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/assumptions`, input)
}

export async function resolveContextAssumption(
  id: string,
  assumptionId: string,
  input: { action: 'promote' | 'refute'; note?: string },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/assumptions/${encodeURIComponent(assumptionId)}/resolve`,
    input,
  )
}

export async function addContextQuestion(
  id: string,
  input: { question: string; owner?: string; severity?: 'normal' | 'high'; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/questions`, input)
}

export async function resolveContextQuestion(
  id: string,
  questionId: string,
  input: { resolution: string; promote_to_fact?: boolean; record_confirmed?: boolean },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/questions/${encodeURIComponent(questionId)}/resolve`,
    input,
  )
}

export async function addContextConfirmed(
  id: string,
  input: { title: string; decision: string; scope_impact?: string; confirmed_by?: string; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/confirmed`, input)
}

export async function addContextInterface(
  id: string,
  input: {
    system_name: string
    interface_ref: string
    protocol: string
    access_mode: 'read_only' | 'write_action'
    data_level: DataLevel
    approval_policy?: string
    notes?: string
  },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/interfaces`, input)
}

export async function addContextPrototype(
  id: string,
  input: { title: string; artifact_ref: string; artifact_sha256?: string; notes?: string },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/prototypes`, input)
}

export async function addContextPrototypeFeedback(
  id: string,
  prototypeId: string,
  input: { reviewer: string; summary: string; decision_impact?: string; promote_to_confirmed?: boolean },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/prototypes/${encodeURIComponent(prototypeId)}/feedback`,
    input,
  )
}

export async function clearContextImpactAlert(
  id: string,
  alertId: string,
  note: string,
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/impacts/${encodeURIComponent(alertId)}/clear`,
    { note },
  )
}

export async function getAcContextPreview(
  id: string,
  acId: string,
): Promise<{ context_preview: { context_sha256: string; prompt: string; bundle: Record<string, unknown> } }> {
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/context-preview?ac_id=${encodeURIComponent(acId)}`,
  )
}

export async function dispatchAcRun(
  id: string,
  input: {
    ac_id: string
    mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'external_cli_receipt'
    fde_role?: string
    instruction?: string
    workspace?: string
    search_query?: string
    pinned_agent_id?: string
    external_receipt?: Record<string, unknown>
  },
): Promise<{ ac_run: AcWorkerRun }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/dispatch`, input)
}

export async function reviewAcRun(
  id: string,
  runId: string,
  input: {
    decision: 'approved' | 'rejected'
    review_note: string
    reviewer_actor?: string
    reviewer_agent_id?: string
    new_open_questions?: string[]
  },
): Promise<{ ac_run: AcWorkerRun; synced_questions: number }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/review`,
    input,
  )
}

export async function promoteAcRunToEvidence(
  id: string,
  runId: string,
  input?: { evidence_id?: string; kind?: string },
): Promise<{ ac_run: AcWorkerRun; evidence: Evidence }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/promote`,
    input ?? {},
  )
}

// ---------------------------------------------------------------- Phase 3：有界异步 Worker、跨家族实审、自动考古与安全原型试看

export async function startAcJob(
  id: string,
  input: {
    ac_id: string
    mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'external_cli_receipt'
    fde_role?: string
    instruction?: string
    workspace?: string
    search_query?: string
    pinned_agent_id?: string
    external_receipt?: Record<string, unknown>
    auto_ai_review?: boolean
  },
): Promise<{ job: AcWorkerJob; run_id: string }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs`, input)
}

export async function listAcJobs(id: string): Promise<{ jobs: AcWorkerJob[] }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs`)
}

export async function pollAcJobEvents(
  id: string,
  runId: string,
  opts?: { after_seq?: number; wait_ms?: number; signal?: AbortSignal },
): Promise<AcWorkerJobEventsResponse> {
  const params = new URLSearchParams()
  if (opts?.after_seq !== undefined) params.set('after_seq', String(opts.after_seq))
  if (opts?.wait_ms !== undefined) params.set('wait_ms', String(opts.wait_ms))
  const qs = params.toString()
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs/${encodeURIComponent(runId)}/events${qs ? `?${qs}` : ''}`,
    opts?.signal,
  )
}

export async function cancelAcJob(
  id: string,
  runId: string,
): Promise<{ job: AcWorkerJob; idempotent: boolean }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs/${encodeURIComponent(runId)}/cancel`,
    {},
  )
}

export async function runAcAiReview(
  id: string,
  runId: string,
  input?: { reviewer_agent_id?: string },
): Promise<{ ac_run: AcWorkerRun; ai_review: AcAiReview }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/ai-review`,
    input ?? {},
  )
}

export async function runRepoArchaeology(
  id: string,
  input: { repo_path: string; apply?: boolean; generate_ard_draft?: boolean; max_files?: number },
): Promise<{ archaeology: ArchaeologyResult }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/archaeology`, input)
}

export async function getPrototypeSafePreview(
  id: string,
  prototypeId: string,
): Promise<{ preview: PrototypeSafePreview }> {
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/prototypes/${encodeURIComponent(prototypeId)}/preview`,
  )
}

// ---------------------------------------------------------------- v2.4.0：补齐核心治理 UI 与浏览器 ZIP 下载

export async function downloadHandoverBundleZip(
  id: string,
  includeInternal = false,
): Promise<{ filename: string; bytes: number }> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = storedConsoleToken()
  if (token) headers['X-Console-Token'] = token
  if (browserAuthState.csrfToken) headers['X-FDE-CSRF'] = browserAuthState.csrfToken
  const res = await fetch(
    `/api/fde/engagements/${encodeURIComponent(id)}/handover-bundle/download`,
    {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ include_internal: includeInternal }),
    },
  )
  if (!res.ok) {
    throw await errorFromResponse(res)
  }
  const blob = await res.blob()
  const filename = `bandi-handover-${id}.zip`
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
  return { filename, bytes: blob.size }
}

export async function recordL3Acceptance(
  id: string,
  input: {
    review_track: 'domain_replay' | 'dba_readiness'
    replay_evidence_id: string
    replay_evidence_sha256: string
    replay_dataset_sha256: string
    submitted_by: string
    reviewer: string
    reviewer_role: string
    notes?: string
  },
): Promise<{ l3_acceptance: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/l3-acceptance`, input)
}

export async function renegotiateChangeQuota(
  id: string,
  input: {
    new_max_free_changes: number
    approved_by_client: string
    sow_amendment_ref: string
    reason: string
  },
): Promise<{ change_quota: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/change-quota/renegotiate`, input)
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

export async function getReadonlyToolsCatalog(id: string): Promise<ReadonlyToolsCatalogResponse> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/tools/catalog`)
}

export async function runReadonlyTool(
  id: string,
  input: { tool_id: string; workspace_dir?: string; args?: Record<string, unknown> },
): Promise<ReadonlyToolRunResponse> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/tools/run`, input)
}

export interface CopilotCitation {
  kind: string
  ref: string
  detail: string
}

export interface CopilotSuggestedAction {
  action_id: string
  label: string
  target_view: 'overview' | 'ard' | 'evidence' | 'admin'
  reason: string
  requires_human_confirm: boolean
  drawer?: 'readonly_tools' | 'quick_wizard' | ''
}

export interface CopilotQuickPrompt {
  id: string
  label: string
  question: string
}

export interface CopilotAnswer {
  schema_version: string
  engagement_id: string
  engine: string
  llm_required: boolean
  data_level: string
  intent: string
  write_action_blocked: boolean
  question_scrubbed: string
  answer: string
  citations: CopilotCitation[]
  suggested_actions: CopilotSuggestedAction[]
  quick_prompts: CopilotQuickPrompt[]
  actor: string
  answered_at: string
}

export async function askFdeCopilot(
  id: string,
  question: string,
): Promise<{ copilot: CopilotAnswer }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/copilot/ask`, { question })
}

export async function intakeDocument(
  id: string,
  input: {
    filename?: string
    content_base64?: string
    workspace_dir?: string
    rel_path?: string
    apply_to_ledger?: boolean
    title?: string
  },
): Promise<DocumentIntakeResponse> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/intake/document`, input)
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
  input: { decision: 'approve' | 'reject'; note?: string; expected_version?: number },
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
): Promise<A2aTaskProjection> {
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
