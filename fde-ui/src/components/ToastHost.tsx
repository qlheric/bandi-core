export interface ToastItem {
  id: number
  tone: 'ok' | 'error' | 'info'
  text: string
  actionLabel?: string
  onAction?: () => void
}

export function ToastHost({
  items,
  onDismiss,
}: {
  items: ToastItem[]
  onDismiss: (id: number) => void
}) {
  if (!items.length) return null
  return (
    <div className="toast-host" aria-live="polite" data-testid="toast-host">
      {items.map((item) => (
        <div
          key={item.id}
          role="status"
          className={`toast toast--${item.tone}`}
          data-testid={`toast-${item.tone}`}
        >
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
        </div>
      ))}
    </div>
  )
}
