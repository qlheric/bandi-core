import type { EngagementDetail, EngagementSummary } from './types'

/** 与 Console 共用的内部 token 存储键（TASK-083：不新建 key、不打印 token）。 */
const CONSOLE_TOKEN_KEY = 'bandi.console.token'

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
    /* localStorage 不可用 ⇒ 只是这次重试带得上 */
  }
}

async function getJson<T>(path: string): Promise<T> {
  return requestJson<T>(path, false)
}

async function requestJson<T>(path: string, retried: boolean): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = storedConsoleToken()
  if (token) {
    headers['X-Console-Token'] = token
  }
  const response = await fetch(path, { headers })
  if (response.status === 401) {
    if (!retried) {
      const entered = window.prompt('请输入内部操作 token（与本地控制台共用）')
      const value = entered === null ? '' : entered.trim()
      if (value) {
        storeConsoleToken(value)
        return requestJson<T>(path, true)
      }
    }
    throw new Error('401 Unauthorized')
  }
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
