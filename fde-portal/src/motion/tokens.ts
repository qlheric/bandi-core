/**
 * 客户验收门户零依赖 CSS 动效 Token（v4.0 Wave 3 移除 motion/react 瘦身）：
 * - 严守零外链、零 storage、仅驱动合成层 transform/opacity；
 * - reduced-motion 下由 styles.css 统一瞬时降级。
 */
export const MOTION_TIMINGS = {
  snappyMs: 180,
  swapMs: 160,
  exitMs: 130,
  easing: 'cubic-bezier(0.22, 1, 0.36, 1)',
} as const
