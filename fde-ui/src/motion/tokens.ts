import type { Transition } from 'motion/react'

/**
 * 班底 FDE 统一物理动效 Token（与客户门户 fde-portal 保持同源参数）：
 * - 仅驱动 GPU 合成层属性（transform / opacity），严禁驱动布局几何属性；
 * - 离场时长硬上限 ≤ 140ms，保持响应轻快不拖泥带水；
 * - 全站由根组件 <MotionConfig reducedMotion="user"> 与 CSS reduced-motion 双重兜底。
 */
export const MOTION_TRANSITIONS = {
  /** 按压与微交互瞬时回弹 */
  instant: { type: 'spring', stiffness: 560, damping: 38, mass: 0.6 },
  /** 状态芯片、标签滑块、勾号微弹簧切换 */
  snappy: { type: 'spring', stiffness: 460, damping: 36, mass: 0.75 },
  /** 右抽屉、命令面板、工位切换平滑落位 */
  smooth: { type: 'spring', stiffness: 320, damping: 32, mass: 0.9 },
  /** 轻快离场（硬上限 ≤ 140ms） */
  exit: { duration: 0.13, ease: [0.4, 0, 1, 1] as const },
  /** 1:1 拖拽跟手松手后的回弹或收尾 */
  interactive: { type: 'spring', stiffness: 420, damping: 34, mass: 0.7 },
} satisfies Record<string, Transition>

export const VIEW_SWAP_TRANSITION: Transition = {
  duration: 0.16,
  ease: [0.22, 1, 0.36, 1],
}

export const BACKDROP_ENTER_TRANSITION: Transition = {
  duration: 0.18,
  ease: [0.22, 1, 0.36, 1],
}

export const MOTION_VARIANTS = {
  toast: {
    initial: { opacity: 0, y: 12, scale: 0.97 },
    animate: { opacity: 1, y: 0, scale: 1, transition: MOTION_TRANSITIONS.snappy },
    exit: { opacity: 0, y: 8, scale: 0.98, transition: MOTION_TRANSITIONS.exit },
  },
  backdrop: {
    initial: { opacity: 0 },
    animate: { opacity: 1, transition: BACKDROP_ENTER_TRANSITION },
    exit: { opacity: 0, transition: MOTION_TRANSITIONS.exit },
  },
  sheetPanel: {
    initial: { x: '100%' },
    animate: { x: 0, transition: MOTION_TRANSITIONS.smooth },
    exit: { x: '100%', transition: MOTION_TRANSITIONS.exit },
  },
  palettePanel: {
    initial: { opacity: 0, y: -10, scale: 0.98 },
    animate: { opacity: 1, y: 0, scale: 1, transition: MOTION_TRANSITIONS.snappy },
    exit: { opacity: 0, y: -6, scale: 0.985, transition: MOTION_TRANSITIONS.exit },
  },
  moduleBody: {
    initial: { opacity: 0, y: -4 },
    animate: { opacity: 1, y: 0, transition: VIEW_SWAP_TRANSITION },
    exit: { opacity: 0, y: -3, transition: { duration: 0.11, ease: [0.4, 0, 1, 1] as const } },
  },
  viewSwap: {
    initial: { opacity: 0, y: 4 },
    animate: { opacity: 1, y: 0, transition: VIEW_SWAP_TRANSITION },
  },
} as const
