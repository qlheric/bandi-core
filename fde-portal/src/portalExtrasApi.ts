// Client Portal 扩展能力 API（仅供按需懒加载组件 PortalAuthGate / PortalBossExtras / PortalAccountPanel 调用，不占首包体积）。
// 严守静态契约：全部走同源 /api/portal/*，零外部 URL、零本地持久化存储、零控制台输出。

import { adoptSession, portalPost } from './api'
import type { Decision, RedeemResponse } from './types'

const API_BASE = '/api/portal'

export async function loginWithPassword(
  engagementId: string,
  email: string,
  password: string,
  totpCode = '',
): Promise<RedeemResponse> {
  const res = await portalPost<RedeemResponse>(
    '/auth/login',
    { engagement_id: engagementId, email, password, totp_code: totpCode },
    false,
  )
  return adoptSession(res)
}

export function activateAccount(
  password: string,
  enableTotp = false,
  currentPassword = '',
  currentTotpCode = '',
): Promise<{
  ok: boolean
  account_id: string
  engagement_id: string
  totp_enabled: boolean
  totp_secret?: string
  otpauth_uri?: string
}> {
  const payload: Record<string, unknown> = { password, enable_totp: enableTotp }
  if (currentPassword) payload.current_password = currentPassword
  if (currentTotpCode) payload.current_totp_code = currentTotpCode
  return portalPost('/auth/activate-account', payload)
}

export function decideMilestone(
  milestoneId: string,
  decision: Decision,
  comment = '',
): Promise<unknown> {
  return portalPost(`/milestones/${encodeURIComponent(milestoneId)}/decide`, { decision, comment })
}

export function decideGoLiveOffline(
  snapshotSha: string,
  authMode: 'offline_code' | 'totp',
  opts: {
    offlineCodeId?: string
    offlineCode?: string
    totpCode?: string
    comment?: string
    signatureMeaning?: string
    signerDisplayName?: string
  },
): Promise<unknown> {
  const payload: Record<string, unknown> = {
    snapshot_sha256: snapshotSha,
    decision: 'approved',
    auth_mode: authMode,
    comment: opts.comment || '',
  }
  if (opts.offlineCodeId) payload.offline_code_id = opts.offlineCodeId
  if (opts.offlineCode) payload.offline_code = opts.offlineCode
  if (opts.totpCode) payload.totp_code = opts.totpCode
  if (opts.signatureMeaning) payload.signature_meaning = opts.signatureMeaning
  if (opts.signerDisplayName) payload.signer_display_name = opts.signerDisplayName
  return portalPost('/approvals/go-live', payload)
}

export function submitSoloFinalSignoff(
  snapshotSha: string,
  decision: Decision,
  comment = '',
  signatureMeaning = '',
  signerDisplayName = '',
): Promise<unknown> {
  const payload: Record<string, unknown> = {
    snapshot_sha256: snapshotSha,
    decision,
    auth_mode: 'solo_owner_signoff',
    comment,
  }
  if (signatureMeaning) payload.signature_meaning = signatureMeaning
  if (signerDisplayName) payload.signer_display_name = signerDisplayName
  return portalPost('/approvals/go-live', payload)
}

export function prototypePreviewUrl(prototypeId: string): string {
  return `${API_BASE}/prototypes/${encodeURIComponent(prototypeId)}`
}

export function execBriefDownloadUrl(): string {
  return `${API_BASE}/exec-brief`
}
