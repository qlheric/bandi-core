import type {
  ActivateEngagementInput,
  Ard,
  AssessChangeRequestInput,
  ChangeRequest,
  ChangeRequestResponse,
  ChangeRequestsResponse,
  CreateArdInput,
  CreateEngagementInput,
  CreateEvidenceInput,
  EmergencyLeadInput,
  EngagementDetail,
  EngagementIntake,
  EngagementSummary,
  Evidence,
  EvidenceVisibility,
  GoLivePacket,
  HandoverBundleMeta,
  InviteIssueInput,
  InviteIssueResponse,
  InviteMeta,
  InvitesResponse,
  PostReviewInput,
  PublishResponse,
  ReleasePreview,
  SaveSolutionManifestInput,
  SolutionManifest,
  TemplateCatalogItem,
  TemplateDetailResponse,
  TemplateFilters,
  TemplatesResponse,
  UpdateEvidenceResponse,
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
export async function errorFromResponse(response: Response): Promise<ApiError> {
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

export function buildJsonAuthHeaders(): Record<string, string> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = storedConsoleToken()
  if (token) headers['X-Console-Token'] = token
  if (browserAuthState.csrfToken) headers['X-FDE-CSRF'] = browserAuthState.csrfToken
  return headers
}

export async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  return requestJson<T>(path, false, 'GET', undefined, signal)
}

export async function postJson<T>(path: string, body: unknown): Promise<T> {
  return requestJson<T>(path, false, 'POST', body)
}

/** 带 60s 超时与 401 统一重认证重试一次的二进制/自定义响应请求 helper（供补丁交接包等下载复用）。 */
export async function fetchAuthedResponse(
  path: string,
  init: { method?: 'GET' | 'POST'; headers?: Record<string, string>; body?: BodyInit | null },
  timeoutMs = 60_000,
): Promise<Response> {
  const exec = async (retried: boolean): Promise<Response> => {
    const method = init.method || 'GET'
    const headers: Record<string, string> = { ...(init.headers || {}) }
    const token = storedConsoleToken()
    if (token) headers['X-Console-Token'] = token
    if (method !== 'GET' && browserAuthState.csrfToken) {
      headers['X-FDE-CSRF'] = browserAuthState.csrfToken
    }
    const controller = new AbortController()
    const tid = window.setTimeout(() => controller.abort(), timeoutMs)
    let res: Response
    try {
      res = await fetch(path, {
        method,
        headers,
        credentials: 'same-origin',
        body: init.body,
        signal: controller.signal,
      })
    } finally {
      window.clearTimeout(tid)
    }
    if (res.status === 401 && !retried) {
      const hadToken = Boolean(token || browserAuthState.actor)
      const entered = await promptForConsoleToken(hadToken ? 'retry_failed' : 'unauthorized')
      const value = entered === null ? '' : entered.trim()
      if (value) {
        const cookieOk = await loginWithConsoleTokenCookie(value)
        if (!cookieOk) storeConsoleToken(value)
        return exec(true)
      }
      throw new Error('401 Unauthorized')
    }
    if (!res.ok) {
      throw await errorFromResponse(res)
    }
    return res
  }
  return exec(false)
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

export interface BootstrapPayload {
  schema_version: string
  items: EngagementSummary[]
  count: number
  selected_detail?: EngagementDetail | null
}

/** v4.0 Wave 3：单次往返合并首屏列表与可选当前项目详情（老后端 404 时无缝回退 listEngagements + getEngagement）。 */
export async function fetchBootstrap(engagementId = ''): Promise<BootstrapPayload> {
  const qs = engagementId.trim() ? `?engagement_id=${encodeURIComponent(engagementId.trim())}` : ''
  try {
    return await getJson<BootstrapPayload>(`/api/fde/bootstrap${qs}`)
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      const [items, selectedDetail] = await Promise.all([
        listEngagements(),
        engagementId.trim() ? getEngagement(engagementId.trim()) : Promise.resolve(null),
      ])
      return {
        schema_version: 'bandi-bootstrap/fallback',
        items,
        count: items.length,
        selected_detail: selectedDetail,
      }
    }
    throw err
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

/** 签发无公网 SMTP 时的绑定式一次性离线 Go-Live 双签核验码（明文码仅本次内存返回）。 */
export async function issueOfflineGoLiveCode(
  id: string,
  input: { email: string; step: 'business' | 'risk'; ttl_minutes?: number },
): Promise<{
  offline_code: {
    code_id: string
    code: string
    email: string
    step: string
    snapshot_sha256: string
    expires_at: string
  }
}> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/portal/offline-codes`, input)
}

/** FDE 代客起草并评估变更单（D-048 破单老板 SoD 死锁；审批权仍归客户门户，起草人严禁自批）。 */
export async function draftChangeRequestForClient(
  id: string,
  input: {
    on_behalf_of_email: string
    title: string
    description: string
    risk_tier: 'standard' | 'normal' | 'high' | 'emergency'
    impact_analysis: string
    rationale?: string
    expected_date?: string
    affected_ac_ids?: string[]
    catalog_ref?: string
    catalog_version?: string
  },
): Promise<ChangeRequestResponse> {
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/draft-for-client`,
    input,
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

export interface PrepareAcReworkResponse {
  rework: {
    engagement_id: string
    ac_id: string
    invalidated_evidence_ids: string[]
    client_comment: string
    client_approver: string
    client_decided_at: string
    suggested_instruction: string
  }
}

export async function prepareAcRework(
  id: string,
  acId: string,
  reason?: string,
): Promise<PrepareAcReworkResponse> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac/${encodeURIComponent(acId)}/prepare-rework`,
    reason ? { reason } : {},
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

// v3.6.0：领域 API 子模块 Facade 零破坏重导出（认证、Core CRUD、Admin 6 接口、CR 与只读模板目录保留在本文件）
export * from './api/workflows'
export * from './api/plugins'
export * from './api/receipts'
export * from './api/ops'
