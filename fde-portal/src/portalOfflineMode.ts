// 离线验收包（.bandi-review.zip）与防篡改签收回执（.bandi-receipt.json）桌面/离线适配层（独立懒加载模块）。
// 严守静态契约：零外部 URL、零本地持久化存储、零控制台输出、零依赖外部 npm 包。

import type { Decision, EngagementView, PortalAttestation } from './types'

export interface LoadedOfflinePack {
  pack_path: string
  engagement_id: string
  snapshot_sha256: string
  governance_tier_mode: string
  portal_view: EngagementView
  attestation: PortalAttestation | null
  assets_data_urls: Record<string, string>
}

export interface OfflineAcDecisionInput {
  ac_id: string
  decision: Decision
  comment: string
  signature_meaning: string
}

export interface OfflineReceiptDraft {
  engagement_id: string
  snapshot_sha256: string
  signer_email: string
  signer_name: string
  governance_tier_mode: string
  ac_decisions: OfflineAcDecisionInput[]
  final_signoff: { decision: Decision; comment: string; signature_meaning: string } | null
  honesty_gaps_acknowledged: boolean
}

export interface SavedOfflineReceiptResult {
  saved_path: string
  receipt_sha256: string
  filename: string
}

interface TauriInternals {
  invoke?: <T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>
}

function getTauriInvoke(): (<T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>) | null {
  const win = window as unknown as { __TAURI_INTERNALS__?: TauriInternals }
  if (win && win.__TAURI_INTERNALS__ && typeof win.__TAURI_INTERNALS__.invoke === 'function') {
    return win.__TAURI_INTERNALS__.invoke.bind(win.__TAURI_INTERNALS__)
  }
  return null
}

export function isDesktopRuntime(): boolean {
  return getTauriInvoke() !== null
}

export async function getDesktopBootConfig(): Promise<{ server_url: string; auto_pack_path: string }> {
  const invoke = getTauriInvoke()
  if (!invoke) return { server_url: '', auto_pack_path: '' }
  try {
    return await invoke<{ server_url: string; auto_pack_path: string }>('get_desktop_config', {})
  } catch {
    return { server_url: '', auto_pack_path: '' }
  }
}

export async function saveDesktopServerUrl(serverUrl: string): Promise<string> {
  const invoke = getTauriInvoke()
  if (!invoke) throw new Error('当前非桌面客户端运行环境')
  return invoke<string>('save_server_url', { serverUrl })
}

export async function openOnlinePortalInDesktop(serverUrl: string): Promise<void> {
  const invoke = getTauriInvoke()
  if (!invoke) throw new Error('当前非桌面客户端运行环境')
  await invoke<void>('navigate_to_online_portal', { serverUrl })
}

export async function openOfflinePackFromDialog(): Promise<LoadedOfflinePack | null> {
  const invoke = getTauriInvoke()
  if (!invoke) throw new Error('请在班底验收端桌面客户端中打开离线验收包')
  return invoke<LoadedOfflinePack | null>('pick_and_open_review_pack', {})
}

export async function openOfflinePackByPath(packPath: string): Promise<LoadedOfflinePack> {
  const invoke = getTauriInvoke()
  if (!invoke) throw new Error('请在班底验收端桌面客户端中打开离线验收包')
  return invoke<LoadedOfflinePack>('open_review_pack_path', { packPath })
}

function canonicalizeValue(val: unknown): unknown {
  if (Array.isArray(val)) return val.map(canonicalizeValue)
  if (val !== null && typeof val === 'object') {
    const obj = val as Record<string, unknown>
    const out: Record<string, unknown> = {}
    for (const key of Object.keys(obj).sort()) {
      out[key] = canonicalizeValue(obj[key])
    }
    return out
  }
  return val
}

async function sha256HexBrowser(text: string): Promise<string> {
  const bytes = new TextEncoder().encode(text)
  const digest = await window.crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
}

/** 将离线验收包内的资产路径改写为已校验的 Data URL，供内嵌图片预览与灯箱直接使用。 */
export function hydrateOfflineView(pack: LoadedOfflinePack): EngagementView {
  const rawView = pack.portal_view
  const hydratedPreviews: NonNullable<EngagementView['evidence_previews']> = {}
  const srcPreviews = rawView.evidence_previews || {}
  for (const [evId, item] of Object.entries(srcPreviews)) {
    const assetKey = item.offline_asset_path || item.preview_url || ''
    const dataUrl = assetKey && pack.assets_data_urls ? pack.assets_data_urls[assetKey] || '' : ''
    hydratedPreviews[evId] = {
      ...item,
      preview_url: dataUrl || (item.preview_kind === 'image' ? '' : item.preview_url),
    }
  }
  return {
    ...rawView,
    evidence_previews: hydratedPreviews,
  }
}

export async function exportOfflineReceipt(draft: OfflineReceiptDraft): Promise<SavedOfflineReceiptResult> {
  const invoke = getTauriInvoke()
  const signedAt = new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00')
  const baseBody = {
    schema_version: 'bandi-review-receipt/1.0',
    engagement_id: draft.engagement_id,
    snapshot_sha256: draft.snapshot_sha256,
    signer_email: draft.signer_email.trim().toLowerCase(),
    signer_name: draft.signer_name.trim(),
    governance_tier_mode: draft.governance_tier_mode || 'solo_fast',
    ac_decisions: draft.ac_decisions,
    final_signoff: draft.final_signoff,
    honesty_gaps_acknowledged: draft.honesty_gaps_acknowledged,
    signed_at: signedAt,
  }
  if (invoke) {
    return invoke<SavedOfflineReceiptResult>('save_offline_receipt', { receiptBody: baseBody })
  }
  // 浏览器降级：使用 WebCrypto 计算规范 JSON SHA-256 并触发本地下载
  const canonical = JSON.stringify(canonicalizeValue(baseBody))
  const receiptSha = await sha256HexBrowser(canonical)
  const fullObj = { ...baseBody, receipt_sha256: receiptSha }
  const filename = `${draft.engagement_id}-${draft.snapshot_sha256.slice(0, 8)}.bandi-receipt.json`
  const blob = new Blob([JSON.stringify(fullObj, null, 2)], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
  return { saved_path: filename, receipt_sha256: receiptSha, filename }
}
