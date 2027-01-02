export interface SubtabItem<K extends string> {
  key: K
  label: string
  badge?: string | number
}

export function SubtabBar<K extends string>({
  items,
  active,
  onChange,
  ariaLabel,
  testId = 'subtab-bar',
}: {
  items: ReadonlyArray<SubtabItem<K>>
  active: K
  onChange: (key: K) => void
  ariaLabel: string
  testId?: string
}) {
  return (
    <div className="subtab-bar" role="tablist" aria-label={ariaLabel} data-testid={testId}>
      {items.map((item) => {
        const isActive = item.key === active
        return (
          <button
            key={item.key}
            type="button"
            role="tab"
            aria-selected={isActive}
            className={`subtab-bar__btn ${isActive ? 'is-active' : ''}`}
            onClick={() => onChange(item.key)}
            data-testid={`${testId}-${item.key}`}
          >
            <span>{item.label}</span>
            {item.badge !== undefined && item.badge !== '' && (
              <em className="subtab-bar__badge">{item.badge}</em>
            )}
          </button>
        )
      })}
    </div>
  )
}
