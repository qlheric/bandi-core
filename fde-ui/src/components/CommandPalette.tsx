import { useEffect, useMemo, useRef, useState } from 'react'
import type { EngagementSummary } from '../types'

type ViewKey = 'list' | 'overview' | 'ard' | 'evidence' | 'admin'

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

  useEffect(() => {
    if (!open) return
    setQuery('')
    setActiveIdx(0)
    const t = window.setTimeout(() => inputRef.current?.focus(), 20)
    return () => window.clearTimeout(t)
  }, [open])

  const allOptions = useMemo<PaletteItem[]>(() => {
    const out: PaletteItem[] = [
      {
        id: 'nav-list',
        group: '导航',
        title: '返回交付项目列表',
        meta: '01 · DELIVERY BOARD',
        run: () => onNavigate('', 'list'),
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
              meta: 'X-Console-Token · 打开认证弹窗',
              run: onOpenAuth,
            },
          ]
        : []),
    ]
    if (selectedId) {
      out.push(
        {
          id: 'cur-overview',
          group: '当前项目视图',
          title: '打开交付作战台（Overview）',
          meta: selectedId,
          run: () => onNavigate(selectedId, 'overview'),
        },
        {
          id: 'cur-ard',
          group: '当前项目视图',
          title: '打开需求契约与 AC（ARD）',
          meta: selectedId,
          run: () => onNavigate(selectedId, 'ard'),
        },
        {
          id: 'cur-evidence',
          group: '当前项目视图',
          title: '打开证据链与 EvalRun（Evidence）',
          meta: selectedId,
          run: () => onNavigate(selectedId, 'evidence'),
        },
        {
          id: 'cur-admin',
          group: '当前项目视图',
          title: '打开管理与 Portal 发布台（Admin）',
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
  }, [items, selectedId, theme, onNavigate, onToggleTheme])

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

  if (!open) return null

  const runItem = (opt: PaletteItem | undefined) => {
    if (!opt) return
    opt.run()
    onClose()
  }

  return (
    <div
      className="palette-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="快捷命令与项目检索"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose()
      }}
    >
      <div className="palette">
        <div className="palette__head">
          <input
            ref={inputRef}
            type="text"
            className="palette__input"
            placeholder="搜索项目、客户、视图或切换外观…（↑↓ 选择，Enter 跳转，Esc 关闭）"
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
      </div>
    </div>
  )
}
