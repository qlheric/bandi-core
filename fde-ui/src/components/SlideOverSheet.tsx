import { useEffect, useRef, useState } from 'react'
import type React from 'react'
import { AnimatePresence, m } from 'motion/react'
import { MOTION_TRANSITIONS, MOTION_VARIANTS } from '../motion/tokens'

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

const DRAG_CLOSE_PX = 96
const DRAG_CLOSE_VELOCITY = 0.55

export function SlideOverSheet({
  open,
  busy = false,
  title,
  kicker,
  subtitle,
  testId,
  width = 'md',
  onClose,
  children,
}: {
  open: boolean
  busy?: boolean
  title: string
  kicker?: string
  subtitle?: string
  testId?: string
  width?: 'sm' | 'md' | 'lg'
  onClose: () => void
  children: React.ReactNode
}) {
  const panelRef = useRef<HTMLDivElement>(null)
  const previousFocusRef = useRef<HTMLElement | null>(null)
  const dragStateRef = useRef<{
    active: boolean
    pointerId: number
    startX: number
    lastX: number
    lastTime: number
    velocity: number
  }>({
    active: false,
    pointerId: -1,
    startX: 0,
    lastX: 0,
    lastTime: 0,
    velocity: 0,
  })
  const [dragX, setDragX] = useState(0)
  const [dragging, setDragging] = useState(false)
  const [springBack, setSpringBack] = useState(false)

  useEffect(() => {
    if (!open) {
      dragStateRef.current.active = false
      setDragging(false)
      setSpringBack(false)
      setDragX(0)
      return
    }
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null

    const frame = window.requestAnimationFrame(() => {
      const firstTarget = panelRef.current?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR)
      firstTarget?.focus()
    })

    return () => {
      window.cancelAnimationFrame(frame)
      const prev = previousFocusRef.current
      previousFocusRef.current = null
      if (prev && prev.isConnected) {
        prev.focus()
      }
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        ev.preventDefault()
        if (!busy) onClose()
        return
      }
      if (ev.key === 'Tab' && panelRef.current) {
        const focusables = [...panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)].filter(
          (el) => el.offsetParent !== null,
        )
        if (focusables.length === 0) return
        const first = focusables[0]
        const last = focusables[focusables.length - 1]
        const active = document.activeElement as HTMLElement | null
        if (ev.shiftKey) {
          if (!active || active === first || !panelRef.current.contains(active)) {
            ev.preventDefault()
            last.focus()
          }
        } else if (!active || active === last || !panelRef.current.contains(active)) {
          ev.preventDefault()
          first.focus()
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, busy, onClose])

  const beginDrag = (ev: React.PointerEvent<HTMLElement>) => {
    if (busy || ev.button !== 0) return
    const target = ev.target as HTMLElement | null
    if (target?.closest('button, a, input, select, textarea')) return
    ev.currentTarget.setPointerCapture(ev.pointerId)
    const now = performance.now()
    dragStateRef.current = {
      active: true,
      pointerId: ev.pointerId,
      startX: ev.clientX - dragX,
      lastX: ev.clientX,
      lastTime: now,
      velocity: 0,
    }
    setDragging(true)
    setSpringBack(false)
  }

  const moveDrag = (ev: React.PointerEvent<HTMLElement>) => {
    const st = dragStateRef.current
    if (!st.active || st.pointerId !== ev.pointerId) return
    const now = performance.now()
    const dt = Math.max(1, now - st.lastTime)
    st.velocity = (ev.clientX - st.lastX) / dt
    st.lastX = ev.clientX
    st.lastTime = now
    const raw = ev.clientX - st.startX
    // 向右拖拽 1:1 跟手关闭；向左拖拽施加橡皮筋阻尼（最多 -16px）
    const nextX = raw >= 0 ? raw : Math.max(-16, raw * 0.16)
    setDragX(nextX)
  }

  const endDrag = (ev: React.PointerEvent<HTMLElement>) => {
    const st = dragStateRef.current
    if (!st.active || st.pointerId !== ev.pointerId) return
    st.active = false
    if (ev.currentTarget.hasPointerCapture(ev.pointerId)) {
      ev.currentTarget.releasePointerCapture(ev.pointerId)
    }
    setDragging(false)
    const shouldClose = !busy && (dragX > DRAG_CLOSE_PX || (dragX > 24 && st.velocity > DRAG_CLOSE_VELOCITY))
    if (shouldClose) {
      onClose()
      return
    }
    setSpringBack(true)
    setDragX(0)
  }

  const backdropOpacity = dragging ? Math.max(0.28, 1 - Math.max(0, dragX) / 480) : 1

  return (
    <AnimatePresence>
      {open && (
        <m.div
          key="sheet-backdrop"
          id={testId}
          className="sheet-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={title}
          aria-busy={busy || undefined}
          data-testid={testId}
          initial={MOTION_VARIANTS.backdrop.initial}
          animate={{ opacity: backdropOpacity, transition: dragging ? { duration: 0 } : MOTION_VARIANTS.backdrop.animate.transition }}
          exit={MOTION_VARIANTS.backdrop.exit}
          onClick={(ev) => {
            if (ev.target === ev.currentTarget && !busy) onClose()
          }}
        >
          <m.div
            ref={panelRef}
            className={`sheet sheet--${width} ${dragging ? 'is-dragging' : ''}`}
            initial={MOTION_VARIANTS.sheetPanel.initial}
            animate={{
              x: dragX,
              transition: dragging
                ? { duration: 0 }
                : springBack
                  ? MOTION_TRANSITIONS.interactive
                  : MOTION_TRANSITIONS.smooth,
            }}
            exit={MOTION_VARIANTS.sheetPanel.exit}
          >
            <div
              className="sheet__drag-rail"
              aria-hidden="true"
              title="向右拖动可顺滑关闭抽屉"
              data-testid={testId ? `${testId}-drag-rail` : undefined}
              onPointerDown={beginDrag}
              onPointerMove={moveDrag}
              onPointerUp={endDrag}
              onPointerCancel={endDrag}
            />
            <header
              className="sheet__head"
              onPointerDown={beginDrag}
              onPointerMove={moveDrag}
              onPointerUp={endDrag}
              onPointerCancel={endDrag}
            >
              <div>
                {kicker && <span className="panel__kicker">{kicker}</span>}
                <h2 className="sheet__title">{title}</h2>
                {subtitle && <p className="sheet__sub">{subtitle}</p>}
              </div>
              <button
                type="button"
                className="ghost-btn sheet__close"
                disabled={busy}
                onClick={() => {
                  if (!busy) onClose()
                }}
                aria-label="关闭抽屉"
                data-testid={testId ? `${testId}-close` : undefined}
              >
                关闭
              </button>
            </header>
            <div className="sheet__body">{children}</div>
          </m.div>
        </m.div>
      )}
    </AnimatePresence>
  )
}
