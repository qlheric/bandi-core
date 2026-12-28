import { useEffect, useRef, useState } from 'react'

export type PortalStreamState = 'connecting' | 'live' | 'fallback'

/**
 * 客户门户实时 SSE 订阅 Hook（v3.2.0）：
 * - 连接 `/api/portal/stream`（携带 HttpOnly 会话 Cookie，无需 CSRF）；
 * - 持久化最后事件指纹 `lastEventIdRef`，手动重连时通过 `?since=` 续传，杜绝断线窗口漏刷；
 * - 监听 `session_expired` / `error` / `visibilitychange`，弱网自动指数退避并降级 30s 静默轮询，
 *   并在 120s 后定时尝试恢复 SSE 长连接，绝不永久陷在轮询模式。
 */
export function usePortalStream(
  enabled: boolean,
  onUpdate: () => void,
): PortalStreamState {
  const [state, setState] = useState<PortalStreamState>('connecting')
  const cbRef = useRef(onUpdate)
  const lastEventIdRef = useRef('')
  cbRef.current = onUpdate

  useEffect(() => {
    if (!enabled) return
    if (typeof window === 'undefined') {
      setState('fallback')
      return
    }
    if (typeof window.EventSource !== 'function') {
      setState('fallback')
      const id = window.setInterval(() => {
        if (!document.hidden) cbRef.current()
      }, 30_000)
      return () => window.clearInterval(id)
    }

    let closed = false
    let failures = 0
    let es: EventSource | null = null
    let reconnectTimer: number | undefined
    let fallbackTimer: number | undefined
    let recoverSseTimer: number | undefined

    const clearFallbackTimers = () => {
      if (fallbackTimer !== undefined) {
        window.clearInterval(fallbackTimer)
        fallbackTimer = undefined
      }
      if (recoverSseTimer !== undefined) {
        window.clearTimeout(recoverSseTimer)
        recoverSseTimer = undefined
      }
    }

    const enterFallback = () => {
      if (closed) return
      setState('fallback')
      if (fallbackTimer === undefined) {
        fallbackTimer = window.setInterval(() => {
          if (!document.hidden) cbRef.current()
        }, 30_000)
      }
      if (recoverSseTimer === undefined) {
        recoverSseTimer = window.setTimeout(() => {
          recoverSseTimer = undefined
          if (!closed && !document.hidden) {
            failures = 0
            connect()
          }
        }, 120_000)
      }
    }

    const connect = () => {
      if (closed) return
      setState('connecting')
      const url = lastEventIdRef.current
        ? `/api/portal/stream?since=${encodeURIComponent(lastEventIdRef.current)}`
        : '/api/portal/stream'
      try {
        es = new EventSource(url, { withCredentials: true })
      } catch {
        /* 构造 EventSource 异常时平滑降级到有界轮询 */
        enterFallback()
        return
      }
      es.addEventListener('ready', (ev) => {
        if (closed) return
        const mid = (ev as MessageEvent).lastEventId
        if (mid) lastEventIdRef.current = mid
        failures = 0
        clearFallbackTimers()
        setState('live')
      })
      es.addEventListener('update', (ev) => {
        if (closed) return
        const mid = (ev as MessageEvent).lastEventId
        if (mid) lastEventIdRef.current = mid
        failures = 0
        clearFallbackTimers()
        setState('live')
        cbRef.current()
      })
      es.addEventListener('session_expired', () => {
        if (closed) return
        closed = true
        es?.close()
        es = null
        clearFallbackTimers()
        setState('fallback')
        cbRef.current()
      })
      es.addEventListener('error', () => {
        /* 服务端自定义 error 事件交由 onerror 退避重连路径统一接管 */
      })
      es.onerror = () => {
        if (closed) return
        es?.close()
        es = null
        failures += 1
        if (failures >= 4) {
          enterFallback()
          return
        }
        if (failures === 1 && typeof window.fetch === 'function') {
          const probeController = new AbortController()
          const probeTimeoutId = window.setTimeout(() => probeController.abort(), 3_000)
          window
            .fetch('/api/portal/stream', {
              method: 'GET',
              credentials: 'same-origin',
              headers: { Accept: 'text/event-stream' },
              signal: probeController.signal,
            })
            .then((res) => {
              const status = res.status
              probeController.abort()
              if (closed) return
              if (status === 404 || status === 405 || status === 501) {
                enterFallback()
                return
              }
              reconnectTimer = window.setTimeout(connect, 1500)
            })
            .catch(() => {
              /* 探测超时或网络抖动时按标准退避继续重连 */
              if (!closed) {
                reconnectTimer = window.setTimeout(connect, 1500)
              }
            })
            .finally(() => {
              window.clearTimeout(probeTimeoutId)
            })
          return
        }
        const delayMs = Math.min(16_000, 1500 * 2 ** (failures - 1))
        reconnectTimer = window.setTimeout(connect, delayMs)
      }
    }

    const onVisibility = () => {
      if (closed || document.hidden) return
      cbRef.current()
      if (!es) {
        failures = 0
        window.clearTimeout(reconnectTimer)
        connect()
      }
    }
    document.addEventListener('visibilitychange', onVisibility)

    connect()

    return () => {
      closed = true
      document.removeEventListener('visibilitychange', onVisibility)
      es?.close()
      window.clearTimeout(reconnectTimer)
      clearFallbackTimers()
    }
  }, [enabled])

  return state
}
