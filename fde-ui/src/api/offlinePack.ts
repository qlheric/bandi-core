import { errorFromResponse, fetchAuthedResponse, postJson } from './core'

export interface OfflineReceiptImportResponse {
  ok: boolean
  import_result: {
    schema_version: string
    engagement_id: string
    snapshot_sha256: string
    receipt_sha256: string
    signer_email: string
    signer_name: string
    ac_imported_count: number
    final_signoff_recorded: boolean
    readiness: {
      ready: boolean
      client_approved: boolean
      go_live_state: string
      ac_approved: number
      ac_rejected: number
      ac_total: number
    }
  }
}

export async function downloadOfflineReviewPack(
  engagementId: string,
): Promise<{ filename: string; bytes: number; packSha256: string }> {
  const res = await fetchAuthedResponse(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/portal/review-pack`,
    { method: 'GET' },
    90_000,
  )
  if (!res.ok) {
    throw await errorFromResponse(res)
  }
  const blob = await res.blob()
  const packSha256 = res.headers.get('X-Bandi-Pack-Sha256') || ''
  const cd = res.headers.get('Content-Disposition') || ''
  const match = cd.match(/filename="?([^";\s]+)"?/i)
  const filename = match?.[1] || `${engagementId}.bandi-review.zip`
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
  return { filename, bytes: blob.size, packSha256 }
}

export async function importOfflineReviewReceipt(
  engagementId: string,
  receipt: Record<string, unknown>,
): Promise<OfflineReceiptImportResponse> {
  return postJson<OfflineReceiptImportResponse>(
    `/api/fde/engagements/${encodeURIComponent(engagementId)}/portal/import-receipt`,
    { receipt },
  )
}
