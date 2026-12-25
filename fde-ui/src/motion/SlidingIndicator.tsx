import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type React from 'react'
import { m } from 'motion/react'
import { MOTION_TRANSITIONS } from './tokens'

interface IndicatorGeom {
  x: number
  y: number
  width: number
  height: number
  ready: boolean
}

const EMPTY_GEOM: IndicatorGeom = { x: 0, y: 0, width: 0, height: 0, ready: false }

/**
 * 共享选中态滑块指示器（纯合成层 transform，100% 兼容 LazyMotion domAnimation + strict）：
 * - 测量容器内 `.is-active` 项相对容器偏移，仅通过 `x`/`y`/`scaleX` 弹簧平滑滑移；
 * - 首次落位不播放入场位移动画，零首屏 CLS，静置零重渲染；
 * - reduced-motion 下由根 <MotionConfig reducedMotion="user"> 自动瞬时落位。
 */
export function SlidingIndicator({
  containerRef,
  activeKey,
  orientation = 'vertical',
  className = '',
}: {
  containerRef: React.RefObject<HTMLElement | null>
  activeKey: string
  orientation?: 'vertical' | 'horizontal'
  className?: string
}) {
  const [geom, setGeom] = useState<IndicatorGeom>(EMPTY_GEOM)
  const hasPositionedRef = useRef(false)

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
    if (aRect.width <= 0 || aRect.height <= 0) return
    const next: IndicatorGeom = {
      x: Math.round(aRect.left - cRect.left),
      y: Math.round(aRect.top - cRect.top),
      width: Math.round(aRect.width),
      height: Math.round(aRect.height),
      ready: true,
    }
    setGeom((prev) =>
      prev.ready &&
      prev.x === next.x &&
      prev.y === next.y &&
      prev.width === next.width &&
      prev.height === next.height
        ? prev
        : next,
    )
  }

  useLayoutEffect(() => {
    measure()
    if (!hasPositionedRef.current) {
      hasPositionedRef.current = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeKey])

  useEffect(() => {
    // 首次挂载时子组件 useLayoutEffect 早于父元素 ref 挂载，需在 commit 后立即补测一次
    measure()
    const onResize = () => measure()
    window.addEventListener('resize', onResize, { passive: true })
    return () => window.removeEventListener('resize', onResize)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeKey])

  if (!geom.ready) return null

  if (orientation === 'horizontal') {
    const baseWidth = 100
    const pad = 8
    const spanWidth = Math.max(12, geom.width - pad * 2)
    return (
      <m.span
        aria-hidden="true"
        className={`sliding-indicator sliding-indicator--h ${className}`.trim()}
        initial={false}
        animate={{
          x: geom.x + pad,
          scaleX: spanWidth / baseWidth,
          opacity: 1,
        }}
        transition={MOTION_TRANSITIONS.snappy}
      />
    )
  }

  const barHeight = Math.min(28, Math.max(16, Math.round(geom.height * 0.56)))
  const topOffset = geom.y + Math.round((geom.height - barHeight) / 2)
  return (
    <m.span
      aria-hidden="true"
      className={`sliding-indicator sliding-indicator--v ${className}`.trim()}
      initial={false}
      animate={{
        y: topOffset,
        opacity: 1,
      }}
      transition={MOTION_TRANSITIONS.snappy}
      style={{ height: `${barHeight}px` }}
    />
  )
}
