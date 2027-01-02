// Client Portal API 客户端：只走 /api/portal/* 客户命名空间，绝不触碰内部 X-Console-Token。
//
// 安全约定：
// - 会话 Cookie（HttpOnly, Path=/api/portal）由浏览器自动携带：credentials: 'same-origin'。
// - CSRF 令牌只存 sessionStorage['portal_csrf']（关闭标签页即失效）；写请求带 X-Portal-CSRF。
// - 邀请 raw token / OTP 不写 localStorage、不写 console，仅作为一次性请求体发送。
// - TASK-069：所有批准 / OTP 请求必须带客户正在审阅的版本 snapshot_sha256（取 EngagementView 顶层），
//   服务端只验不代换；内容已变化时返回 409 snapshot_stale，由界面刷新后重新审阅。
// - TASK-080：模块内存保存本页面绑定的会话身份 activeSession（不写 localStorage / console）；
//   写请求自动附带页面预期归属 engagement_id（服务端 _check_engagement 校验）；
//   CSRF 恢复前先核对 GET /session 返回的会话身份，不一致立即停止重放并报 session_changed。
// - TASK-113：Go-Live OTP 前端入口启用（由 view.smtp_ready 驱动）；challenge_id / OTP code
//   只存在 App 组件内存，绝不写 storage / URL / console / 日志。

import type {
  ChangeRequest,
  CrDraft,
  Decision,
  EngagementView,
  PortalAttestation,
  PortalUpload,
  RedeemResponse,
  SessionResponse,
  SessionView,
} from './types'

const API_BASE = '/api/portal'
const CSRF_KEY = 'portal_csrf'
const CSRF_HEADER = 'X-Portal-CSRF'

/** 前端侧上传上限（与后端 MAX_UPLOAD_BYTES=25MB 同口径），超限直接拦截不发请求 */
export const MAX_UPLOAD_BYTES = 25 * 1024 * 1024
/** 后端允许的扩展名（v2/portal/uploads.py ALLOWED_EXTENSIONS） */
export const ALLOWED_EXTENSIONS = ['.pdf', '.png', '.jpg', '.jpeg', '.docx', '.xlsx', '.csv', '.txt', '.pptx']

/** 统一错误：读后端 {"error":{"code","message"}}；网络失败 status=0 */
export class PortalApiError extends Error {
  status: number
  code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = 'PortalApiError'
    this.status = status
    this.code = code
  }
}

// ---------------------------------------------------------------- 页面会话身份（TASK-080）

/** 本页面启动 / 兑换时绑定的会话身份；仅模块内存，刷新即重建。 */
let activeSession: SessionView | null = null
const STREAM_CAP_KEY = 'portal_stream_upload'
const REQUEST_TIMEOUT_MS = 60_000

function isStreamUploadEnabled(): boolean {
  try {
    return window.sessionStorage.getItem(STREAM_CAP_KEY) === '1'
  } catch {
    /* sessionStorage 不可用时安全回退默认 JSON 上传路径 */
    return false
  }
}

function markStreamUploadSupported(): void {
  try {
    window.sessionStorage.setItem(STREAM_CAP_KEY, '1')
  } catch {
    /* 隐私模式无法写入标记时跳过缓存，不阻断主请求 */
  }
}

// ---------------------------------------------------------------- CSRF 存取

export function getCsrf(): string {
  try {
    return window.sessionStorage.getItem(CSRF_KEY) || ''
  } catch {
    /* sessionStorage 不可用时返回空串，由写请求 403 提示重新打开邀请链接 */
    return ''
  }
}

function setCsrf(token: string): void {
  try {
    if (token) window.sessionStorage.setItem(CSRF_KEY, token)
  } catch {
    /* sessionStorage 不可用（隐私模式）：写操作会 403，界面会提示重新打开链接 */
  }
}

export function clearCsrf(): void {
  try {
    window.sessionStorage.removeItem(CSRF_KEY)
  } catch {
    /* 忽略 */
  }
}

// ---------------------------------------------------------------- 底层请求

interface RequestOptions {
  /** 是否附带 X-Portal-CSRF；redeem 不需要 */
  csrf?: boolean
  /** 内部标记（TASK-079）：本次已做过一次 CSRF 恢复重试，再失败不再重试（防无限循环） */
  csrfRetried?: boolean
}

/** TASK-080：给写请求 body 附带本页面预期归属 engagement_id（浅拷贝，不改调用方对象）。
 *  - csrf:false（auth/redeem）不附加；
 *  - 只处理普通 JSON 对象（含 {}），数组 / 原始值 / null 原样返回；
 *  - body 已显式带 engagement_id 时原样交给服务端校验（不一致由服务端 403，前端不覆盖）。 */
function withExpectedEngagement(body: unknown, opts: RequestOptions): unknown {
  if (opts.csrf === false) return body
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return body
  if (Object.prototype.hasOwnProperty.call(body, 'engagement_id')) return body
  if (!activeSession || !activeSession.engagement_id) return body
  return { ...(body as Record<string, unknown>), engagement_id: activeSession.engagement_id }
}

/** TASK-079 多标签页衔接 + TASK-080 身份绑定：
 *  另一标签页调 GET /session 轮换了 CSRF，本页旧值失效（403 csrf_failed），这里调一次 GET /session
 *  取新 csrf_token。但标签页可能已被另一个项目的邀请兑换接管（Cookie 换成别的项目），
 *  因此在 setCsrf / 返回 token 之前必须核对响应里的会话身份与本页面 activeSession 一致：
 *  不一致 ⇒ 不 setCsrf、不返回 token，clearCsrf() 并抛 session_changed，调用方停止重放。
 *  身份一致且 token 非空才 setCsrf(token) 并返回；GET 失败 / 无 token 返回空串。 */
async function recoverCsrf(): Promise<string> {
  let res: { csrf_token?: string; session?: SessionView } | null = null
  try {
    res = await request<{ csrf_token?: string; session?: SessionView }>('GET', '/session')
  } catch {
    /* 会话查询失败时停止自动重放，由调用方按未认证处理 */
    return ''
  }
  const current = res && res.session ? res.session : null
  const token = res && typeof res.csrf_token === 'string' ? res.csrf_token : ''
  const sameIdentity = !!activeSession && !!current
    && current.session_id === activeSession.session_id
    && current.engagement_id === activeSession.engagement_id
    && current.email === activeSession.email
    && current.role === activeSession.role
  if (!sameIdentity) {
    clearCsrf()
    throw new PortalApiError(401, 'session_changed', '当前登录会话已切换，请重新打开本项目邀请链接')
  }
  activeSession = current
  if (!token) return ''
  setCsrf(token)
  return token
}

async function request<T>(method: 'GET' | 'POST', path: string, body?: unknown,
  opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (method !== 'GET' && opts.csrf !== false) {
    const token = getCsrf()
    if (token) headers[CSRF_HEADER] = token
  }
  // TASK-080：非 GET 写请求统一注入页面预期归属；重试沿用同一已附加的 outgoing
  const outgoing = method !== 'GET' ? withExpectedEngagement(body, opts) : body
  let res: Response
  const controller = new AbortController()
  const timeoutId = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: controller.signal,
      body: outgoing === undefined ? undefined : JSON.stringify(outgoing),
    })
  } catch {
    throw new PortalApiError(0, 'network_error', '无法连接 Portal 服务，请检查网络后重试')
  } finally {
    window.clearTimeout(timeoutId)
  }
  if (res.headers.get('X-Bandi-Stream-Upload') === '1') {
    markStreamUploadSupported()
  }
  const text = await res.text()
  let data: unknown = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      /* 非 JSON 响应体回退为空对象，后续按 HTTP 状态码处理 */
      data = null
    }
  }
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string } } | null)?.error
    const code = (err && err.code) || `http_${res.status}`
    // TASK-079：仅 403 csrf_failed 的非 GET 写请求、且本次未重试过 ⇒ 恢复 CSRF 后只重试一次。
    // 服务端在业务逻辑前就因 CSRF 拒绝，故重试不会重复创建业务对象；其它 401/403/5xx/网络错误不重试。
    // TASK-080：recoverCsrf 身份不一致时抛 session_changed，直接向上抛给调用方、不重试原请求。
    if (res.status === 403 && code === 'csrf_failed' && method !== 'GET' && opts.csrf !== false
      && !opts.csrfRetried) {
      const fresh = await recoverCsrf()
      if (fresh) return request<T>(method, path, outgoing, { ...opts, csrfRetried: true })
    }
    throw new PortalApiError(
      res.status,
      code,
      (err && err.message) || `请求失败（HTTP ${res.status}）`,
    )
  }
  return data as T
}

// ---------------------------------------------------------------- 认证

/** 兑换邀请：成功后保存 csrf_token 到 sessionStorage（不回传 token 给调用方以外的任何地方） */
export async function redeem(token: string): Promise<RedeemResponse> {
  const res = await request<RedeemResponse>('POST', '/auth/redeem', { token }, { csrf: false })
  setCsrf(res.csrf_token)
  activeSession = res.session
  return res
}

/** 查当前会话。TASK-075：后端每次 GET /session 都会轮换 CSRF 并返回新 csrf_token（旧的立即失效），
 *  这里以其为准写回 sessionStorage —— CSRF 丢失（如新标签页）时刷新页面即可恢复写能力。
 *  TASK-080：同时把返回的会话身份保存为页面预期归属 activeSession。 */
export async function getSession(): Promise<SessionResponse> {
  const res = await request<SessionResponse & { csrf_token?: string }>('GET', '/session')
  if (res && typeof res.csrf_token === 'string' && res.csrf_token) setCsrf(res.csrf_token)
  if (res && res.session) activeSession = res.session
  return res
}

/** 退出：只有服务端 200 确认撤销会话后才清 CSRF；失败时把错误抛给调用方且保留 CSRF，便于重试。 */
export async function logout(): Promise<void> {
  await request<{ ok: boolean }>('POST', '/auth/logout', {})
  clearCsrf()
}

// ---------------------------------------------------------------- 读

export function getEngagement(): Promise<EngagementView> {
  return request<EngagementView>('GET', '/engagement')
}

/** GET /api/portal/attestation：读取客户侧脱敏能力与治理证明（旧后端 404 时静默降级为 null） */
export async function getAttestation(): Promise<PortalAttestation | null> {
  try {
    return await request<PortalAttestation>('GET', '/attestation')
  } catch (err) {
    if (err instanceof PortalApiError && err.status === 404) return null
    throw err
  }
}

// ---------------------------------------------------------------- 写

/** AC 批准 / 驳回（仅 client_approver；后端校验；支持 21 CFR Part 11 §11.50 签名含义与签署人显示名）。
 *  snapshotSha 必须是当前 EngagementView 顶层 snapshot_sha256（客户审阅的版本）。 */
export function decideAc(
  acId: string,
  snapshotSha: string,
  decision: Decision,
  comment: string,
  signatureMeaning = '',
  signerDisplayName = '',
): Promise<unknown> {
  const payload: Record<string, unknown> = {
    ac_id: acId,
    decision,
    comment,
    snapshot_sha256: snapshotSha,
  }
  if (signatureMeaning) payload.signature_meaning = signatureMeaning
  if (signerDisplayName) payload.signer_display_name = signerDisplayName
  return request('POST', '/approvals/ac', payload)
}

/** 单事务原子批签多条 AC（锁定打开弹窗时的 expected_snapshot_sha256 + 诚实边界确认）。 */
export function decideAcBatch(
  expectedSnapshotSha: string,
  decisions: Array<{ ac_id: string; decision: Decision; comment: string; signature_meaning?: string }>,
  honestyGapsAcknowledged: boolean,
): Promise<unknown> {
  return request('POST', '/ac-approvals/batch', {
    expected_snapshot_sha256: expectedSnapshotSha,
    decisions,
    honesty_gaps_acknowledged: honestyGapsAcknowledged,
  })
}

/** TASK-113：OTP 验证码形状（6 位纯数字，与后端签发口径一致）；用于输入过滤与按钮禁用判断。 */
export function isOtpCode(value: string): boolean {
  return /^\d{6}$/.test(value)
}

/** 申请 Go-Live 邮箱验证码（绑定快照 + 会话审批步骤）；只回 challenge_id，验证码走邮件。
 *  TASK-113：由 App 的 GoLiveZone 按 view.smtp_ready 驱动；challenge_id 只存在组件内存。 */
export function requestGoLiveOtp(snapshotSha: string): Promise<{ challenge_id: string }> {
  return request('POST', '/otp/go-live', { snapshot_sha256: snapshotSha })
}

/** Go-Live 一票：批准需 otpChallengeId + otpCode；驳回需 comment。snapshotSha 取顶层，不要用 go_live.snapshot_sha256。 */
export function decideGoLive(
  snapshotSha: string,
  decision: Decision,
  comment: string,
  otpChallengeId = '',
  otpCode = '',
  signatureMeaning = '',
  signerDisplayName = '',
): Promise<unknown> {
  const payload: Record<string, unknown> = {
    snapshot_sha256: snapshotSha,
    decision,
    comment,
    otp_challenge_id: otpChallengeId,
    otp_code: otpCode,
  }
  if (signatureMeaning) payload.signature_meaning = signatureMeaning
  if (signerDisplayName) payload.signer_display_name = signerDisplayName
  return request('POST', '/approvals/go-live', payload)
}

export function submitChangeRequest(draft: CrDraft): Promise<{ change_request: ChangeRequest }> {
  return request('POST', '/change-requests', {
    title: draft.title,
    description: draft.description,
    rationale: draft.rationale,
    expected_date: draft.expected_date,
    affected_ac_ids: draft.affected_ac_ids,
  })
}

/** CR 决定：approval_role 必须等于会话的 approval_role（调用方传 session.approval_role） */
export function decideChangeRequest(crId: string, decision: Decision, approvalRole: string,
  comment: string): Promise<{ change_request: ChangeRequest }> {
  return request('POST', `/change-requests/${encodeURIComponent(crId)}/decide`, {
    decision,
    approval_role: approvalRole,
    comment,
  })
}

/** 读文件为 base64（去掉 data:...;base64, 前缀） */
function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new PortalApiError(0, 'read_failed', '读取本地文件失败'))
    reader.onload = () => {
      const result = String(reader.result || '')
      const comma = result.indexOf(',')
      resolve(comma >= 0 ? result.slice(comma + 1) : '')
    }
    reader.readAsDataURL(file)
  })
}

export async function uploadFile(file: File): Promise<{ upload: PortalUpload }> {
  if (file.size > MAX_UPLOAD_BYTES) {
    throw new PortalApiError(413, 'too_large', `文件超过 ${MAX_UPLOAD_BYTES / 1024 / 1024}MB 上限`)
  }
  // v2.4.0：当 ASGI 运行时宣告支持流式 multipart（X-Bandi-Stream-Upload: 1）时直走流式上传（峰值内存 < 2 MiB），
  // 旧版标准库运行时直走 base64 JSON，零冗余 404 与零 TCP 复位风险。
  if (isStreamUploadEnabled()) {
    const form = new FormData()
    form.append('file', file, file.name)
    form.append('filename', file.name)
    form.append('content_type', file.type || 'application/octet-stream')
    if (activeSession?.engagement_id) {
      form.append('engagement_id', activeSession.engagement_id)
    }
    const headers: Record<string, string> = { Accept: 'application/json' }
    const csrf = getCsrf()
    if (csrf) headers[CSRF_HEADER] = csrf
    const streamController = new AbortController()
    const streamTimeout = window.setTimeout(() => streamController.abort(), REQUEST_TIMEOUT_MS)
    let streamRes: Response
    try {
      streamRes = await fetch(API_BASE + '/uploads/stream', {
        method: 'POST',
        headers,
        credentials: 'same-origin',
        cache: 'no-store',
        signal: streamController.signal,
        body: form,
      })
    } finally {
      window.clearTimeout(streamTimeout)
    }
    const rawText = await streamRes.text()
    let parsed: unknown = null
    try {
      parsed = rawText ? JSON.parse(rawText) : null
    } catch {
      /* 响应非 JSON 文本时回退使用 HTTP 状态码构造 PortalApiError */
      parsed = null
    }
    if (streamRes.ok) {
      return parsed as { upload: PortalUpload }
    }
    const errObj = (parsed as { error?: { code?: string; message?: string } } | null)?.error
    throw new PortalApiError(
      streamRes.status,
      errObj?.code || 'upload_error',
      errObj?.message || `上传失败（HTTP ${streamRes.status}）`,
    )
  }
  const content_base64 = await fileToBase64(file)
  return request('POST', '/uploads', {
    filename: file.name,
    content_type: file.type || 'application/octet-stream',
    content_base64,
  })
}

/** 已扫描通过（clean）的上传可下载；直接用同源链接，浏览器自动带会话 Cookie */
export function uploadDownloadUrl(uploadId: string): string {
  return `${API_BASE}/uploads/${encodeURIComponent(uploadId)}/download`
}

export function portalPost<T>(path: string, body?: unknown, csrf = true): Promise<T> {
  return request<T>('POST', path, body, { csrf })
}

export function adoptSession(res: RedeemResponse): RedeemResponse {
  setCsrf(res.csrf_token)
  activeSession = res.session
  return res
}
