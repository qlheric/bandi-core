import type { Transition } from 'motion/react'

/**
 * 客户验收门户统一物理动效 Token（与内部工作台 fde-ui 同源）：
 * - 严守零外链、零 storage、仅驱动合成层 transform/opacity；
 * - 离场硬上限 ≤ 140ms，reduced-motion 下由根 <MotionConfig reducedMotion="user"> 统一瞬时降级。
 */
export const MOTION_TRANSITIONS = {
  instant: { type: 'spring', stiffness: 560, damping: 38, mass: 0.6 },
  snappy: { type: 'spring', stiffness: 460, damping: 36, mass: 0.75 },
  smooth: { type: 'spring', stiffness: 320, damping: 32, mass: 0.9 },
  exit: { duration: 0.13, ease: [0.4, 0, 1, 1] as const },
  interactive: { type: 'spring', stiffness: 420, damping: 34, mass: 0.7 },
} satisfies Record<string, Transition>

export const VIEW_SWAP_TRANSITION: Transition = {
  duration: 0.16,
  ease: [0.22, 1, 0.36, 1],
}

export const MOTION_VARIANTS = {
  flash: {
    initial: { opacity: 0, y: -10, scale: 0.97 },
    animate: { opacity: 1, y: 0, scale: 1, transition: MOTION_TRANSITIONS.snappy },
    exit: { opacity: 0, y: -8, scale: 0.98, transition: MOTION_TRANSITIONS.exit },
  },
  pageSwap: {
    initial: { opacity: 0, y: 4 },
    animate: { opacity: 1, y: 0, transition: VIEW_SWAP_TRANSITION },
  },
} as const
