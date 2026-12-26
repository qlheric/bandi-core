import { useEffect, useMemo, useRef, useState } from 'react'
import { AnimatePresence, m } from 'motion/react'
import { MOTION_VARIANTS } from '../motion/tokens'
import type { EngagementSummary } from '../types'

export type ViewKey = 'inbox' | 'list' | 'governance' | 'overview' | 'ard' | 'evidence' | 'admin'

interface PaletteItem {
  id: string
  group: string
  title: string
  meta: string
  run: () => void
}

export function CommandPalette({
  open,
  items,
  selectedId,
  theme,
  onClose,
  onNavigate,
  onToggleTheme,
  onOpenAuth,
}: {
  open: boolean
  items: EngagementSummary[]
  selectedId: string
  theme: 'metallic' | 'dark'
  onClose: () => void
  onNavigate: (id: string, view: ViewKey) => void
  onToggleTheme: () => void
  onOpenAuth?: () => void
}) {
  const [query, setQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const prevFocusRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    if (!open) return
    prevFocusRef.current = document.activeElement as HTMLElement | null
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    setQuery('')
    setActiveIdx(0)
    const t = window.setTimeout(() => inputRef.current?.focus(), 20)
    const onTrapKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        ev.preventDefault()
        onClose()
        return
      }
      if (ev.key !== 'Tab' || !panelRef.current) return
      const focusables = panelRef.current.querySelectorAll<HTMLElement>(
        'input, button:not([disabled]), [tabindex]:not([tabindex="-1"])',
      )
      if (focusables.length === 0) return
      const first = focusables[0]
      const last = focusables[focusables.length - 1]
      if (ev.shiftKey && document.activeElement === first) {
        ev.preventDefault()
        last.focus()
      } else if (!ev.shiftKey && document.activeElement === last) {
        ev.preventDefault()
        first.focus()
      }
    }
    window.addEventListener('keydown', onTrapKey)
    return () => {
      window.clearTimeout(t)
      window.removeEventListener('keydown', onTrapKey)
      document.body.style.overflow = prevOverflow
      prevFocusRef.current?.focus?.()
    }
  }, [open, onClose])

  const allOptions = useMemo<PaletteItem[]>(() => {
    const out: PaletteItem[] = [
      {
        id: 'nav-inbox',
        group: '全局域',
        title: '打开「待我处理」注意力收件箱',
        meta: '跨项目阻塞、待复核与逾期复盘聚合',
        run: () => onNavigate('', 'inbox'),
      },
      {
        id: 'nav-list',
        group: '全局域',
        title: '打开「全部项目」交付看板',
        meta: '客户项目列表、组合态势与新建项目',
        run: () => onNavigate('', 'list'),
      },
      {
        id: 'nav-governance',
        group: '全局域',
        title: '打开「全局治理」中心',
        meta: '模板目录、团队操作员、AI 员工卡与灾备演练',
        run: () => onNavigate('', 'governance'),
      },
      {
        id: 'act-theme',
        group: '外观',
        title: theme === 'metallic' ? '切换至深枪铁暗色主题' : '切换至沉稳浅金属钛灰主题',
        meta: '双金属视觉切换（纯内存，不落盘）',
        run: onToggleTheme,
      },
      ...(onOpenAuth
        ? [
            {
              id: 'act-auth',
              group: '鉴权',
              title: '输入或切换内部操作令牌',
              meta: '打开内部控制台认证弹窗',
              run: onOpenAuth,
            },
          ]
        : []),
    ]
    if (selectedId) {
      out.push(
        {
          id: 'cur-overview',
          group: '当前项目工位',
          title: '01 态势总览',
          meta: selectedId,
          run: () => onNavigate(selectedId, 'overview'),
        },
        {
          id: 'cur-ard',
          group: '当前项目工位',
          title: '02 资料与需求',
          meta: selectedId,
          run: () => onNavigate(selectedId, 'ard'),
        },
        {
          id: 'cur-evidence',
          group: '当前项目工位',
          title: '03 AI 工位与证据',
          meta: selectedId,
          run: () => onNavigate(selectedId, 'evidence'),
        },
        {
          id: 'cur-admin',
          group: '当前项目工位',
          title: '04 发布与签收',
          meta: selectedId,
          run: () => onNavigate(selectedId, 'admin'),
        },
      )
    }
    for (const eng of items) {
      out.push({
        id: `eng-${eng.engagement_id}`,
        group: '切换项目',
        title: `${eng.customer} · ${eng.title}`,
        meta: `${eng.engagement_id} · ${eng.data_level} · ${eng.stage}`,
        run: () => onNavigate(eng.engagement_id, 'overview'),
      })
    }
    return out
  }, [items, selectedId, theme, onNavigate, onToggleTheme, onOpenAuth])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return allOptions
    return allOptions.filter(
      (opt) =>
        opt.title.toLowerCase().includes(q) ||
        opt.meta.toLowerCase().includes(q) ||
        opt.group.toLowerCase().includes(q),
    )
  }, [allOptions, query])

  useEffect(() => {
    setActiveIdx(0)
  }, [query])

  const runItem = (opt: PaletteItem | undefined) => {
    if (!opt) return
    opt.run()
    onClose()
  }

  return (
    <AnimatePresence>
      {open && (
        <m.div
          key="palette-backdrop"
          className="palette-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="快捷命令与项目检索"
          data-testid="command-palette"
          initial={MOTION_VARIANTS.backdrop.initial}
          animate={MOTION_VARIANTS.backdrop.animate}
          exit={MOTION_VARIANTS.backdrop.exit}
          onClick={(ev) => {
            if (ev.target === ev.currentTarget) onClose()
          }}
        >
          <m.div
            ref={panelRef}
            className="palette"
            initial={MOTION_VARIANTS.palettePanel.initial}
            animate={MOTION_VARIANTS.palettePanel.animate}
            exit={MOTION_VARIANTS.palettePanel.exit}
          >
            <div className="palette__head">
              <input
                ref={inputRef}
                type="text"
                className="palette__input"
                placeholder="搜索项目、客户、工位或全局治理…（↑↓ 选择，Enter 跳转，Esc 关闭）"
                value={query}
                onChange={(ev) => setQuery(ev.target.value)}
                onKeyDown={(ev) => {
                  if (ev.key === 'Escape') {
                    ev.preventDefault()
                    onClose()
                  } else if (ev.key === 'ArrowDown') {
                    ev.preventDefault()
                    setActiveIdx((i) => (filtered.length ? (i + 1) % filtered.length : 0))
                  } else if (ev.key === 'ArrowUp') {
                    ev.preventDefault()
                    setActiveIdx((i) => (filtered.length ? (i - 1 + filtered.length) % filtered.length : 0))
                  } else if (ev.key === 'Enter') {
                    ev.preventDefault()
                    runItem(filtered[activeIdx])
                  }
                }}
              />
              <button type="button" className="ghost-btn" onClick={onClose}>
                ESC
              </button>
            </div>
            <div className="palette__list">
              {filtered.length === 0 ? (
                <div className="palette__empty">没有匹配的项目或命令</div>
              ) : (
                filtered.slice(0, 14).map((opt, idx) => (
                  <button
                    key={opt.id}
                    type="button"
                    className={`palette__item ${idx === activeIdx ? 'is-active' : ''}`}
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => runItem(opt)}
                  >
                    <span className="palette__group">{opt.group}</span>
                    <span className="palette__title">{opt.title}</span>
                    <span className="palette__meta">{opt.meta}</span>
                  </button>
                ))
              )}
            </div>
          </m.div>
        </m.div>
      )}
    </AnimatePresence>
  )
}
