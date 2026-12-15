// Client Portal API 客户端：只走 /api/portal/* 客户命名空间，绝不触碰内部 X-Console-Token。
//
// 安全约定：
// - 会话 Cookie（HttpOnly, Path=/api/portal）由浏览器自动携带：credentials: 'same-origin'。
// - CSRF 令牌只存 sessionStorage['portal_csrf']（关闭标签页即失效）；写请求带 X-Portal-CSRF。
// - 邀请 raw token / OTP 不写 localStorage、不写 console，仅作为一次性请求体发送。
// - TASK-069：所有批准 / OTP 请求必须带客户正在审阅的版本 snapshot_sha256（取 EngagementView 顶层），
//   服务端只验不代换；内容已变化时返回 409 snapshot_stale，由界面刷新后重新审阅。

import type {
  ChangeRequest,
  CrDraft,
  Decision,
  EngagementView,
  PortalUpload,
  RedeemResponse,
  SessionResponse,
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

// ---------------------------------------------------------------- CSRF 存取

export function getCsrf(): string {
  try {
    return window.sessionStorage.getItem(CSRF_KEY) || ''
  } catch {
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

/** TASK-079 多标签页衔接：另一标签页调 GET /session 轮换了 CSRF，本页旧值失效（403 csrf_failed）。
 *  这里调一次 GET /session（同源 Cookie，不要求 CSRF）取新 csrf_token 写回；无 token / 失败返回空串。 */
async function recoverCsrf(): Promise<string> {
  try {
    const res = await request<{ csrf_token?: string }>('GET', '/session')
    const token = res && typeof res.csrf_token === 'string' ? res.csrf_token : ''
    if (token) setCsrf(token)
    return token
  } catch {
    return ''
  }
}

async function request<T>(method: 'GET' | 'POST', path: string, body?: unknown,
  opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (method !== 'GET' && opts.csrf !== false) {
    const token = getCsrf()
    if (token) headers[CSRF_HEADER] = token
  }
  let res: Response
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers,
      credentials: 'same-origin',
      cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new PortalApiError(0, 'network_error', '无法连接 Portal 服务，请检查网络后重试')
  }
  const text = await res.text()
  let data: unknown = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
  }
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string } } | null)?.error
    const code = (err && err.code) || `http_${res.status}`
    // TASK-079：仅 403 csrf_failed 的非 GET 写请求、且本次未重试过 ⇒ 恢复 CSRF 后只重试一次。
    // 服务端在业务逻辑前就因 CSRF 拒绝，故重试不会重复创建业务对象；其它 401/403/5xx/网络错误不重试。
    if (res.status === 403 && code === 'csrf_failed' && method !== 'GET' && opts.csrf !== false
      && !opts.csrfRetried) {
      const fresh = await recoverCsrf()
      if (fresh) return request<T>(method, path, body, { ...opts, csrfRetried: true })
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
  return res
}

/** 查当前会话。TASK-075：后端每次 GET /session 都会轮换 CSRF 并返回新 csrf_token（旧的立即失效），
 *  这里以其为准写回 sessionStorage —— CSRF 丢失（如新标签页）时刷新页面即可恢复写能力。 */
export async function getSession(): Promise<SessionResponse> {
  const res = await request<SessionResponse & { csrf_token?: string }>('GET', '/session')
  if (res && typeof res.csrf_token === 'string' && res.csrf_token) setCsrf(res.csrf_token)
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

// ---------------------------------------------------------------- 写

/** AC 批准 / 驳回（仅 client_approver；后端校验）。
 *  snapshotSha 必须是当前 EngagementView 顶层 snapshot_sha256（客户审阅的版本）。 */
export function decideAc(acId: string, snapshotSha: string, decision: Decision,
  comment: string): Promise<unknown> {
  return request('POST', '/approvals/ac', { ac_id: acId, decision, comment, snapshot_sha256: snapshotSha })
}

/** 申请 Go-Live 邮箱验证码（绑定快照 + 会话审批步骤）；只回 challenge_id，验证码走邮件。
 *  本单界面不启用（OTP_CHANNEL_READY=false），仅提供客户端接口。 */
export function requestGoLiveOtp(snapshotSha: string): Promise<{ challenge_id: string }> {
  return request('POST', '/otp/go-live', { snapshot_sha256: snapshotSha })
}

/** Go-Live 一票：批准需 otpChallengeId + otpCode；驳回需 comment。snapshotSha 取顶层，不要用 go_live.snapshot_sha256。 */
export function decideGoLive(snapshotSha: string, decision: Decision, comment: string,
  otpChallengeId = '', otpCode = ''): Promise<unknown> {
  return request('POST', '/approvals/go-live', {
    snapshot_sha256: snapshotSha,
    decision,
    comment,
    otp_challenge_id: otpChallengeId,
    otp_code: otpCode,
  })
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
