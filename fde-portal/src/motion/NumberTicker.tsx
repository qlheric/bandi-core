import { useEffect, useRef, useState } from 'react'
import { useReducedMotion } from 'motion/react'

/**
 * 客户门户等宽滚数原语（tabular-nums + 轻量 rAF 缓出）：
 * - 首次挂载直接落定终值，零 CLS 与静置零重渲染；
 * - reduced-motion 开启时瞬时切值。
 */
export function NumberTicker({
  value,
  prefix = '',
  suffix = '',
  className = '',
}: {
  value: number
  prefix?: string
  suffix?: string
  className?: string
}) {
  const reduced = useReducedMotion()
  const [display, setDisplay] = useState(value)
  const currentRef = useRef(value)

  useEffect(() => {
    const target = Number.isFinite(value) ? value : 0
    const start = currentRef.current
    if (reduced || start === target) {
      currentRef.current = target
      setDisplay(target)
      return
    }

    const durationMs = 260
    const startedAt = performance.now()
    let rafId = 0

    const tick = (now: number) => {
      const progress = Math.min(1, (now - startedAt) / durationMs)
      const eased = 1 - Math.pow(1 - progress, 3)
      const next = start + (target - start) * eased
      currentRef.current = next
      setDisplay(next)
      if (progress < 1) {
        rafId = window.requestAnimationFrame(tick)
      } else {
        currentRef.current = target
        setDisplay(target)
      }
    }

    rafId = window.requestAnimationFrame(tick)
    return () => window.cancelAnimationFrame(rafId)
  }, [value, reduced])

  return (
    <span className={`num-ticker ${className}`.trim()}>
      {prefix}
      {Math.round(display)}
      {suffix}
    </span>
  )
}
