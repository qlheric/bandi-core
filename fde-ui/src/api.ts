import type { EngagementDetail, EngagementSummary } from './types'

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' } })
  if (!response.ok) {
    throw new Error(`${response.status} ${response.statusText}`)
  }
  return (await response.json()) as T
}

export async function listEngagements(): Promise<EngagementSummary[]> {
  const payload = await getJson<{ items: EngagementSummary[] }>('/api/fde/engagements')
  return payload.items ?? []
}

export async function getEngagement(id: string): Promise<EngagementDetail> {
  return getJson<EngagementDetail>(`/api/fde/engagements/${encodeURIComponent(id)}`)
}
