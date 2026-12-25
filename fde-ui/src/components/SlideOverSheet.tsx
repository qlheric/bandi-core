import { useEffect, useRef } from 'react'
import type React from 'react'

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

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

  useEffect(() => {
    if (!open) return
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null

    const firstTarget = panelRef.current?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR)
    firstTarget?.focus()

    return () => {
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

  if (!open) return null

  return (
    <div
      className="sheet-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      aria-busy={busy || undefined}
      data-testid={testId}
      onClick={(ev) => {
        if (ev.target === ev.currentTarget && !busy) onClose()
      }}
    >
      <div ref={panelRef} className={`sheet sheet--${width}`}>
        <header className="sheet__head">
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
      </div>
    </div>
  )
}
