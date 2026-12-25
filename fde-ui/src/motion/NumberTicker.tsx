import { useEffect, useRef, useState } from 'react'
import { useReducedMotion } from 'motion/react'

function formatNumber(n: number, pad: number): string {
  const rounded = Math.round(n)
  const raw = String(rounded)
  return pad > 0 && rounded >= 0 ? raw.padStart(pad, '0') : raw
}

/**
 * 等宽滚数原语（tabular-nums + 合成级轻量 rAF 插值）：
 * - 首次挂载立即落地终值，零首屏延迟与零布局抖动；
 * - 仅在数值变化时触发约 260ms 缓出过渡，静置态零 rAF 占用；
 * - 尊重系统 prefers-reduced-motion，开启降级时瞬时切值。
 */
export function NumberTicker({
  value,
  prefix = '',
  suffix = '',
  pad = 0,
  className = '',
}: {
  value: number
  prefix?: string
  suffix?: string
  pad?: number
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
      // 苹果风 cubic ease-out：起步利落、落位柔和无回弹噪声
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
      {formatNumber(display, pad)}
      {suffix}
    </span>
  )
}
