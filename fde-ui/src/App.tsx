import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  clearConsoleToken,
  getEngagement,
  hasStoredConsoleToken,
  isAuthError,
  listEngagements,
  registerTokenPrompt,
  setConsoleToken,
} from './api'
import type { TokenPromptReason } from './api'
import { ClockBadge } from './components/ClockBadge'
import { CommandPalette } from './components/CommandPalette'
import { NextActionBar } from './components/NextActionBar'
import { TokenAuthModal } from './components/TokenAuthModal'
import {
  DataBadge,
  EmptyState,
  internalLabel,
  internalShort,
  StageTrack,
} from './components/shared'
import type { EngagementDetail, EngagementSummary } from './types'
import { AdminView } from './views/AdminView'
import { ArdView } from './views/ArdView'
import { EvidenceView } from './views/EvidenceView'
import { ListView } from './views/ListView'
import { OverviewView } from './views/OverviewView'

type View = 'list' | 'overview' | 'ard' | 'evidence' | 'admin'

const VIEW_META: Record<View, { index: string; title: string; sub: string }> = {
  list: { index: '01', title: 'DELIVERY BOARD', sub: '客户交付项目 / 态势与建项' },
  overview: { index: '02', title: 'ENGAGEMENT', sub: '阶段 / 阻塞 / 下一决策' },
  ard: { index: '03', title: 'REQUIREMENT CONTRACT', sub: 'ARD / AC / 假设 / 变更' },
  evidence: { index: '04', title: 'EVIDENCE CHAIN', sub: '门禁 / eval / shadow / 签字' },
  admin: { index: '05', title: 'ADMIN', sub: '发布 / 邀请 / 证据可见性 / 变更单 / 模板目录（仅内部 Console）' },
}

function readRoute(): { view: View; id: string } {
  const raw = window.location.hash.replace(/^#\/?/, '')
  const [id, view] = raw.split('/')
  if (!id) return { view: 'list', id: '' }
  if (view === 'ard' || view === 'evidence' || view === 'admin') return { view, id }
  return { view: 'overview', id }
}

function setRoute(id: string, view: View) {
  window.location.hash = id ? `#/${encodeURIComponent(id)}/${view}` : '#/'
}

function App() {
  const [items, setItems] = useState<EngagementSummary[]>([])
  const [detail, setDetail] = useState<EngagementDetail | null>(null)
  const [view, setViewState] = useState<View>(() => readRoute().view)
  const [selected, setSelected] = useState(() => readRoute().id)
  const [refreshing, setRefreshing] = useState(true)
  const [initialLoaded, setInitialLoaded] = useState(false)
  const [error, setError] = useState('')
  const [reloadSeq, setReloadSeq] = useState(0)
  const [theme, setTheme] = useState<'metallic' | 'dark'>('metallic')
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [authModalOpen, setAuthModalOpen] = useState(false)
  const [authNotice, setAuthNotice] = useState('')
  const [authRequired, setAuthRequired] = useState(false)
  const [hasToken, setHasToken] = useState(() => hasStoredConsoleToken())
  const [dispatchAcId, setDispatchAcId] = useState('')
  const itemsLoadedRef = useRef(false)
  const detailRef = useRef<EngagementDetail | null>(null)
  const lastReloadSeqRef = useRef(0)
  const tokenResolverRef = useRef<((value: string | null) => void) | null>(null)
  const lastPromptSubmittedRef = useRef(false)

  const openAuthModal = useCallback((notice = '') => {
    setAuthNotice(notice)
    setHasToken(hasStoredConsoleToken())
    setAuthModalOpen(true)
  }, [])

  useEffect(() => {
    registerTokenPrompt((reason: TokenPromptReason) => {
      return new Promise<string | null>((resolve) => {
        tokenResolverRef.current = resolve
        lastPromptSubmittedRef.current = false
        setHasToken(hasStoredConsoleToken())
        setAuthNotice(
          reason === 'retry_failed'
            ? '当前已保存的令牌无效或已过期，请重新输入内部操作令牌。'
            : '',
        )
        setAuthModalOpen(true)
      })
    })
    return () => {
      registerTokenPrompt(null)
      if (tokenResolverRef.current) {
        tokenResolverRef.current(null)
        tokenResolverRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (theme === 'dark') {
      document.documentElement.setAttribute('data-theme', 'dark')
    } else {
      document.documentElement.removeAttribute('data-theme')
    }
  }, [theme])

  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
        ev.preventDefault()
        setPaletteOpen((prev) => !prev)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  useEffect(() => {
    const onHash = () => {
      const route = readRoute()
      setViewState(route.view)
      setSelected(route.id)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    let alive = true
    const forceReload = reloadSeq !== lastReloadSeqRef.current
    lastReloadSeqRef.current = reloadSeq
    const needList = forceReload || !itemsLoadedRef.current || view === 'list'
    const needDetail =
      view !== 'list' &&
      Boolean(selected) &&
      (forceReload || detailRef.current?.engagement.engagement_id !== selected)

    if (!needList && !needDetail) {
      return
    }

    // Stale-While-Revalidate：切项目或回列表保留旧画面，仅点亮顶栏细进度条，消除整屏闪白与双请求
    setRefreshing(true)
    setError('')
    Promise.all([
      needList ? listEngagements() : Promise.resolve(null),
      needDetail ? getEngagement(selected) : Promise.resolve(null),
    ])
      .then(([nextItems, nextDetail]) => {
        if (!alive) return
        lastPromptSubmittedRef.current = false
        setAuthRequired(false)
        setAuthNotice('')
        setHasToken(hasStoredConsoleToken())
        if (nextItems !== null) {
          itemsLoadedRef.current = true
          setItems(nextItems)
        }
        if (needDetail) {
          detailRef.current = nextDetail
          setDetail(nextDetail)
        }
        setInitialLoaded(true)
      })
      .catch((cause: unknown) => {
        if (!alive) return
        if (needDetail && detailRef.current?.engagement.engagement_id !== selected) {
          detailRef.current = null
          setDetail(null)
        }
        setInitialLoaded(true)
        if (isAuthError(cause)) {
          setAuthRequired(true)
          setError('')
          if (lastPromptSubmittedRef.current) {
            lastPromptSubmittedRef.current = false
            openAuthModal('令牌无效或已过期，请核对本机 var/console/token 或操作员令牌后重试。')
          }
          return
        }
        setError(cause instanceof Error ? cause.message : '读取失败')
      })
      .finally(() => {
        if (alive) setRefreshing(false)
      })
    return () => {
      alive = false
    }
  }, [selected, view, reloadSeq, openAuthModal])

  const railTargetId = selected || items[0]?.engagement_id || ''

  const selectedSummary = useMemo(
    () => items.find((item) => item.engagement_id === selected) ?? null,
    [items, selected],
  )

  const go = (id: string, next: View) => {
    if (id !== selected || next !== 'evidence') {
      setDispatchAcId('')
    }
    setSelected(id)
    setViewState(next)
    setRoute(id, next)
  }

  const reload = () => setReloadSeq((n) => n + 1)

  const handleAuthSubmit = (nextToken: string) => {
    setAuthModalOpen(false)
    setAuthNotice('')
    lastPromptSubmittedRef.current = true
    if (tokenResolverRef.current) {
      const resolve = tokenResolverRef.current
      tokenResolverRef.current = null
      resolve(nextToken)
      setHasToken(true)
      return
    }
    setConsoleToken(nextToken)
    setHasToken(true)
    setAuthRequired(false)
    reload()
  }

  const handleAuthClear = () => {
    clearConsoleToken()
    setHasToken(false)
    setAuthNotice('已清除本地保存的令牌，请输入新的内部操作令牌。')
  }

  const handleAuthDismiss = () => {
    setAuthModalOpen(false)
    lastPromptSubmittedRef.current = false
    if (tokenResolverRef.current) {
      const resolve = tokenResolverRef.current
      tokenResolverRef.current = null
      resolve(null)
    }
  }

  const current = detail?.engagement
  const acTotal = detail?.acceptance.length ?? 0
  const acCovered = detail?.acceptance.filter((item) => item.covered).length ?? 0
  const validEvidence = detail?.evidence.filter((item) => !item.invalidated_by && !item.stale_after_ard_revision) ?? []
  const coverage = acTotal ? Math.round((acCovered / acTotal) * 100) : 0

  return (
    <div className="shell">
      <aside className="rail">
        <div className="rail__brand">
          <span className="rail__glyph">B</span>
          <span className="rail__line" />
          <span className="rail__word">BANDI</span>
        </div>
        <nav className="rail__nav" aria-label="FDE 工作台导航">
          <button
            className={`rail__item ${view === 'list' ? 'is-active' : ''}`}
            onClick={() => go('', 'list')}
            type="button"
          >
            <span>01</span>
            <b>项目</b>
          </button>
          <button
            className={`rail__item ${view === 'overview' ? 'is-active' : ''}`}
            disabled={!railTargetId}
            onClick={() => railTargetId && go(railTargetId, 'overview')}
            type="button"
          >
            <span>02</span>
            <b>作战台</b>
          </button>
          <button
            className={`rail__item ${view === 'ard' ? 'is-active' : ''}`}
            disabled={!railTargetId}
            onClick={() => railTargetId && go(railTargetId, 'ard')}
            type="button"
          >
            <span>03</span>
            <b>需求</b>
          </button>
          <button
            className={`rail__item ${view === 'evidence' ? 'is-active' : ''}`}
            disabled={!railTargetId}
            onClick={() => railTargetId && go(railTargetId, 'evidence')}
            type="button"
          >
            <span>04</span>
            <b>证据</b>
          </button>
          <button
            className={`rail__item ${view === 'admin' ? 'is-active' : ''}`}
            disabled={!railTargetId}
            onClick={() => railTargetId && go(railTargetId, 'admin')}
            type="button"
          >
            <span>05</span>
            <b>管理</b>
          </button>
        </nav>
        <div className="rail__foot">
          <span className="pulse" />
          <span>LOCAL / INTERNAL · TOKEN-GATED</span>
        </div>
      </aside>

      <div className="frame">
        <header className="topbar">
          <div className="topbar__id">
            <span className="topbar__mark">FDE // OPERATIONS</span>
            <span className="topbar__sep" />
            <span>{current?.customer ?? 'NO ENGAGEMENT SELECTED'}</span>
          </div>
          <div className="topbar__right">
            <button
              type="button"
              className="topbar__cmd"
              onClick={() => setPaletteOpen(true)}
              title="打开快捷项目与视图检索（Ctrl+K）"
            >
              <span>检索</span>
              <kbd>Ctrl K</kbd>
            </button>
            <button
              type="button"
              className="topbar__theme"
              onClick={() => setTheme((prev) => (prev === 'metallic' ? 'dark' : 'metallic'))}
              title="在沉稳浅金属钛灰与深枪铁暗色之间切换"
            >
              {theme === 'metallic' ? '深枪铁' : '浅钛灰'}
            </button>
            <button
              type="button"
              className={`topbar__auth ${authRequired ? 'is-alert' : ''}`}
              onClick={() => openAuthModal()}
              title="输入或切换内部控制台操作令牌（X-Console-Token）"
            >
              {authRequired ? '输入操作令牌' : hasToken ? '切换令牌' : '操作令牌'}
            </button>
            <ClockBadge />
            <span className={`topbar__status ${error ? 'is-fault' : authRequired ? 'is-auth' : ''}`}>
              <i />
              {error ? 'LINK FAULT' : authRequired ? 'AUTH REQUIRED' : 'SYSTEM NOMINAL'}
            </span>
          </div>
          {refreshing && <span className="topbar-progress" aria-label="同步数据中" role="progressbar" />}
        </header>

        <main className="main">
          <div className="page-head">
            <div>
              <span className="page-head__index">{VIEW_META[view].index}</span>
              <h1>{VIEW_META[view].title}</h1>
              <p>{VIEW_META[view].sub}</p>
            </div>
            {view !== 'list' && current && (
              <button className="ghost-btn" onClick={() => go('', 'list')} type="button">
                ← 返回项目列表
              </button>
            )}
          </div>

          {error && (
            <div className="fault">
              <strong>DATA LINK FAULT</strong>
              <span>{error}</span>
              <button type="button" onClick={reload}>
                重试
              </button>
            </div>
          )}

          {view === 'list' && (
            <ListView
              items={items}
              selected={selected}
              authReady={!authRequired && initialLoaded}
              onOpen={(id) => go(id, 'overview')}
              onCreated={(id) => {
                reload()
                go(id, 'overview')
              }}
            />
          )}

          {view !== 'list' && !current && !refreshing && initialLoaded && (
            <EmptyState title="未选择项目" body="从项目列表进入一个 Engagement，或先创建草稿。" />
          )}

          {view !== 'list' && current && (
            <>
              <section className="eng-head">
                <div>
                  <span className="eng-head__customer">{current.customer}</span>
                  <h2>{current.title}</h2>
                  <div className="eng-head__meta">
                    <span>{current.engagement_id}</span>
                    <span>{internalShort(detail.lifecycle)} · {internalLabel(detail.lifecycle)}</span>
                    <span>客户步骤 {detail.lifecycle.customer_step?.short ?? '—'} · {detail.lifecycle.customer_step?.label ?? '未知'}</span>
                    <DataBadge level={current.data_level} />
                  </div>
                </div>
                <div className="eng-head__tabs">
                  {(['overview', 'ard', 'evidence', 'admin'] as View[]).map((tab) => (
                    <button
                      key={tab}
                      type="button"
                      className={view === tab ? 'is-active' : ''}
                      onClick={() => go(current.engagement_id, tab)}
                    >
                      {tab === 'overview'
                        ? '作战台'
                        : tab === 'ard'
                          ? '需求契约'
                          : tab === 'evidence'
                            ? '证据链'
                            : '管理'}
                    </button>
                  ))}
                </div>
              </section>

              <StageTrack lifecycle={detail.lifecycle} />

              <NextActionBar
                detail={detail}
                coverage={coverage}
                currentView={view}
                onNavigate={(nextView) => go(current.engagement_id, nextView)}
              />

              {view === 'overview' && (
                <OverviewView
                  key={current.engagement_id}
                  detail={detail}
                  summary={selectedSummary}
                  coverage={coverage}
                  validEvidence={validEvidence}
                  onArd={() => go(current.engagement_id, 'ard')}
                  onEvidence={() => go(current.engagement_id, 'evidence')}
                  onChanged={reload}
                />
              )}
              {view === 'ard' && (
                <ArdView
                  key={current.engagement_id}
                  detail={detail}
                  onChanged={reload}
                  onDispatchAc={(acId) => {
                    setDispatchAcId(acId)
                    go(current.engagement_id, 'evidence')
                  }}
                />
              )}
              {view === 'evidence' && (
                <EvidenceView
                  key={current.engagement_id}
                  detail={detail}
                  initialAcId={dispatchAcId}
                  onChanged={reload}
                />
              )}
              {view === 'admin' && (
                <AdminView
                  key={current.engagement_id}
                  engagementId={current.engagement_id}
                  detail={detail}
                  onChanged={reload}
                />
              )}
            </>
          )}
        </main>
      </div>

      <CommandPalette
        open={paletteOpen}
        items={items}
        selectedId={selected}
        theme={theme}
        onClose={() => setPaletteOpen(false)}
        onNavigate={(id, nextView) => go(id, nextView)}
        onToggleTheme={() => setTheme((prev) => (prev === 'metallic' ? 'dark' : 'metallic'))}
        onOpenAuth={() => openAuthModal()}
      />

      <TokenAuthModal
        open={authModalOpen}
        hasStoredToken={hasToken}
        notice={authNotice}
        onSubmit={handleAuthSubmit}
        onClear={handleAuthClear}
        onDismiss={handleAuthDismiss}
      />
    </div>
  )
}

export default App
