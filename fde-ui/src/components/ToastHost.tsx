import { AnimatePresence, m } from 'motion/react'
import { MOTION_TRANSITIONS, MOTION_VARIANTS } from '../motion/tokens'

export interface ToastItem {
  id: number
  tone: 'ok' | 'error' | 'info'
  text: string
  actionLabel?: string
  onAction?: () => void
}

const TONE_GLYPH: Record<ToastItem['tone'], string> = {
  ok: '✓',
  error: '!',
  info: 'i',
}

export function ToastHost({
  items,
  onDismiss,
}: {
  items: ToastItem[]
  onDismiss: (id: number) => void
}) {
  return (
    <div className="toast-host" aria-live="polite" data-testid="toast-host">
      <AnimatePresence initial={false}>
        {items.map((item) => (
          <m.div
            key={item.id}
            role="status"
            className={`toast toast--${item.tone}`}
            data-testid={`toast-${item.tone}`}
            initial={MOTION_VARIANTS.toast.initial}
            animate={MOTION_VARIANTS.toast.animate}
            exit={MOTION_VARIANTS.toast.exit}
          >
            <m.span
              className={`toast__glyph toast__glyph--${item.tone}`}
              aria-hidden="true"
              initial={{ scale: 0.65, opacity: 0 }}
              animate={{ scale: 1, opacity: 1 }}
              transition={MOTION_TRANSITIONS.snappy}
            >
              {TONE_GLYPH[item.tone]}
            </m.span>
            <span className="toast__text">{item.text}</span>
            <div className="toast__actions">
              {item.actionLabel && item.onAction && (
                <button
                  type="button"
                  className="toast__action"
                  onClick={() => {
                    item.onAction?.()
                    onDismiss(item.id)
                  }}
                >
                  {item.actionLabel}
                </button>
              )}
              <button
                type="button"
                className="toast__close"
                aria-label="关闭提示"
                onClick={() => onDismiss(item.id)}
              >
                ×
              </button>
            </div>
          </m.div>
        ))}
      </AnimatePresence>
    </div>
  )
}
