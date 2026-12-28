import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type React from 'react'

interface IndicatorGeom {
  y: number
  height: number
  ready: boolean
}

const EMPTY_GEOM: IndicatorGeom = { y: 0, height: 0, ready: false }

/**
 * 客户门户导航选中态滑块（纯 CSS 合成层 translateY，零第三方动效库依赖）：
 * - 首次落位不触发位移动画，切换页面时平滑滑移；
 * - 静置零重渲染，零 CLS。
 */
export function SlidingIndicator({
  containerRef,
  activeKey,
}: {
  containerRef: React.RefObject<HTMLElement | null>
  activeKey: string
}) {
  const [geom, setGeom] = useState<IndicatorGeom>(EMPTY_GEOM)
  const hasMountedRef = useRef(false)

  const measure = () => {
    const container = containerRef.current
    if (!container) return
    const active = container.querySelector<HTMLElement>('.is-active')
    if (!active) {
      setGeom((prev) => (prev.ready ? EMPTY_GEOM : prev))
      return
    }
    const cRect = container.getBoundingClientRect()
    const aRect = active.getBoundingClientRect()
    if (aRect.height <= 0) return
    const next: IndicatorGeom = {
      y: Math.round(aRect.top - cRect.top),
      height: Math.round(aRect.height),
      ready: true,
    }
    setGeom((prev) =>
      prev.ready && prev.y === next.y && prev.height === next.height ? prev : next,
    )
  }

  useLayoutEffect(() => {
    measure()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeKey])

  useEffect(() => {
    measure()
    hasMountedRef.current = true
    const onResize = () => measure()
    window.addEventListener('resize', onResize, { passive: true })
    return () => window.removeEventListener('resize', onResize)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeKey])

  if (!geom.ready) return null
  const barHeight = Math.min(28, Math.max(16, Math.round(geom.height * 0.56)))
  const topOffset = geom.y + Math.round((geom.height - barHeight) / 2)

  return (
    <span
      aria-hidden="true"
      className={`sliding-indicator ${hasMountedRef.current ? 'is-animated' : ''}`.trim()}
      style={{
        height: `${barHeight}px`,
        transform: `translateY(${topOffset}px)`,
      }}
    />
  )
}
