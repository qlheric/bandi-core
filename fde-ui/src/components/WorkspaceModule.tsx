import { useEffect, useState } from 'react'
import type React from 'react'
import { AnimatePresence, m } from 'motion/react'
import { MOTION_VARIANTS } from '../motion/tokens'

export type ModulePresentation = 'focus' | 'calm' | 'historical'

export function WorkspaceModule({
  id,
  testId,
  title,
  kicker,
  state,
  summary,
  badge,
  badgeTone = 'neutral',
  forceExpanded = false,
  highlighted = false,
  className = '',
  action,
  children,
}: {
  id?: string
  testId?: string
  title: string
  kicker?: string
  state: ModulePresentation
  summary?: string
  badge?: string
  badgeTone?: 'neutral' | 'ok' | 'warn' | 'danger'
  forceExpanded?: boolean
  highlighted?: boolean
  className?: string
  action?: React.ReactNode
  children: React.ReactNode
}) {
  const defaultOpen = state === 'focus'
  const [userExpanded, setUserExpanded] = useState<boolean | null>(null)

  useEffect(() => {
    setUserExpanded(forceExpanded ? true : null)
  }, [state, forceExpanded])

  useEffect(() => {
    if (highlighted) setUserExpanded(true)
  }, [highlighted])

  // 尊重用户随时点击收起/展开，不在展开全部或锚点高亮期间把按钮变成假控件
  const expanded = userExpanded ?? defaultOpen

  return (
    <section
      id={id}
      data-testid={testId}
      data-module-state={state}
      className={`panel ws-module ws-module--${state} ${expanded ? 'is-expanded' : 'is-collapsed'} ${
        highlighted ? 'is-highlighted' : ''
      } ${className}`}
    >
      <header className="panel__head ws-module__head">
        <div className="ws-module__title-group">
          {kicker && <span className="panel__kicker">{kicker}</span>}
          <div className="ws-module__title-row">
            <h2>{title}</h2>
            {state === 'historical' && (
              <span className="pill ws-module__hist-tag">历史阶段只读复盘</span>
            )}
            {badge && (
              <span
                className={`pill ${
                  badgeTone === 'ok'
                    ? 'pill--ok'
                    : badgeTone === 'warn'
                      ? 'pill--warn'
                      : badgeTone === 'danger'
                        ? 'pill--bad'
                        : ''
                }`}
              >
                {badge}
              </span>
            )}
          </div>
          {!expanded && summary && <p className="ws-module__summary">{summary}</p>}
        </div>
        <div className="ws-module__controls">
          {expanded && action}
          <button
            type="button"
            className="ghost-btn ws-module__toggle"
            aria-expanded={expanded}
            data-testid={testId ? `${testId}-toggle` : undefined}
            onClick={() => setUserExpanded(!expanded)}
          >
            <span className={`ws-module__chevron ${expanded ? 'is-open' : ''}`} aria-hidden="true">
              ▸
            </span>
            {expanded ? '收起' : '展开'}
          </button>
        </div>
      </header>
      <AnimatePresence initial={false}>
        {expanded && (
          <m.div
            key="ws-module-body"
            className="ws-module__body"
            initial={MOTION_VARIANTS.moduleBody.initial}
            animate={MOTION_VARIANTS.moduleBody.animate}
            exit={MOTION_VARIANTS.moduleBody.exit}
          >
            {children}
          </m.div>
        )}
      </AnimatePresence>
    </section>
  )
}
