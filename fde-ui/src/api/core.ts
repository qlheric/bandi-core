import type {
  ActivateEngagementInput,
  CreateEngagementInput,
  EngagementDetail,
  EngagementIntake,
  EngagementSummary,
  PortfolioPatrolResult,
  PortfolioSummary,
} from '../types'

/** 与 Console 共用的内部 token 存储键（TASK-083：不新建 key、不打印 token）。 */
const CONSOLE_TOKEN_KEY = 'bandi.console.token'

export type TokenPromptReason = 'unauthorized' | 'retry_failed'
type TokenPromptHandler = (reason: TokenPromptReason) => Promise<string | null>

let tokenPromptHandler: TokenPromptHandler | null = null
let tokenPromptPromise: Promise<string | null> | null = null
/** 浏览器 HttpOnly Cookie 会话对应的内存态容器（绝不落 localStorage）。 */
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
    /* localStorage 不可用时仅跳过持久化 */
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
    /* 非 JSON 错误体只报状态 */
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
      storeConsoleToken('')
      return true
    }
    return false
  } catch {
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

export async function getHarnessNextCore(
  id: string,
  workspace = '',
): Promise<{ next: Record<string, unknown> }> {
  const qs = workspace.trim() ? `?workspace=${encodeURIComponent(workspace.trim())}` : ''
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/next${qs}`)
}

export async function getPortfolioSummaryCore(): Promise<{ portfolio: PortfolioSummary }> {
  return getJson<{ portfolio: PortfolioSummary }>('/api/fde/portfolio')
}

export async function runPortfolioPatrolCore(
  notify?: boolean,
): Promise<{ portfolio_patrol: PortfolioPatrolResult }> {
  const body: Record<string, unknown> = {}
  if (typeof notify === 'boolean') body.notify = notify
  return postJson<{ portfolio_patrol: PortfolioPatrolResult }>('/api/fde/portfolio/patrol', body)
}
