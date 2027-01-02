import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { m } from 'motion/react'
import {
  checkBrowserSession,
  clearConsoleToken,
  fetchBootstrap,
  getEngagement,
  hasActiveBrowserAuth,
  hasStoredConsoleToken,
  isAuthError,
  listEngagements,
  loginWithConsoleTokenCookie,
  logoutBrowserSession,
  redeemLoopbackBootstrap,
  registerTokenPrompt,
  setConsoleToken,
} from './api/core'
import type { TokenPromptReason } from './api/core'
import { BackgroundJobPill } from './components/BackgroundJobPill'
import { ClockBadge } from './components/ClockBadge'
import { resolveViewMeta, type UiMode, type ViewMetaCopy } from './copy/plainLanguage'
import type { ViewKey } from './components/CommandPalette'
import type { TargetView } from './components/NextActionBar'
import { ToastHost } from './components/ToastHost'
import type { ToastItem } from './components/ToastHost'

const NextActionBar = lazy(() =>
  import('./components/NextActionBar').then((mod) => ({ default: mod.NextActionBar })),
)
const CommandPalette = lazy(() =>
  import('./components/CommandPalette').then((mod) => ({ default: mod.CommandPalette })),
)
const TokenAuthModal = lazy(() =>
  import('./components/TokenAuthModal').then((mod) => ({ default: mod.TokenAuthModal })),
)
import { SlidingIndicator } from './motion/SlidingIndicator'
import { MOTION_VARIANTS } from './motion/tokens'
import {
  DataBadge,
  EmptyState,
  internalLabel,
  internalShort,
  pendingGateLabels,
  StageTrack,
} from './components/shared'
import type { EngagementDetail, EngagementSummary } from './types'
import { ListView } from './views/ListView'

// v2.4.0：路由级代码拆分（保留 ListView 首屏同步渲染确保 CLS ≈ 0，其余工位按需加载，主 chunk 降幅 > 35%）
const OverviewView = lazy(() => import('./views/OverviewView').then((mod) => ({ default: mod.OverviewView })))
const ArdView = lazy(() => import('./views/ArdView').then((mod) => ({ default: mod.ArdView })))
const EvidenceView = lazy(() => import('./views/EvidenceView').then((mod) => ({ default: mod.EvidenceView })))
const AdminView = lazy(() => import('./views/AdminView').then((mod) => ({ default: mod.AdminView })))
const GlobalGovernanceView = lazy(() =>
  import('./views/GlobalGovernanceView').then((mod) => ({ default: mod.GlobalGovernanceView })),
)
const AttentionInboxView = lazy(() =>
  import('./views/AttentionInboxView').then((mod) => ({ default: mod.AttentionInboxView })),
)
const FdeCopilotDrawer = lazy(() =>
  import('./components/FdeCopilotDrawer').then((mod) => ({ default: mod.FdeCopilotDrawer })),
)

type View = ViewKey

const VIEW_META: Record<View, ViewMetaCopy> = {
  inbox: { index: '全局', title: '待我处理', sub: '跨项目阻塞、待复核与逾期复盘聚合收件箱' },
  list: { index: '全局', title: '全部项目', sub: '客户交付看板、组合态势与新建项目' },
  governance: { index: '全局', title: '全局治理', sub: '模板资产库、团队操作员、AI 员工卡、MCP 2026 审计台与 HA 灾备中心' },
  overview: { index: '01', title: '态势总览', sub: '阶段聚焦、验收就绪、门禁放行与交接准备' },
  ard: { index: '02', title: '资料与需求', sub: '仓库只读摄取、业务上下文台账、需求契约（ARD/CSA）与验收标准' },
  evidence: { index: '03', title: 'AI 工位与证据', sub: '按验收标准派发 AI 员工（实时 SSE 推流）、独立复核、证据账本与上线包' },
  admin: { index: '04', title: '发布与签收', sub: '不可变门户快照、Part 11 签署追踪、一次性邀请、证据白名单与变更单' },
}

function isGlobalView(v: View): boolean {
  return v === 'inbox' || v === 'list' || v === 'governance'
}

function readRoute(): { view: View; id: string } {
  const raw = window.location.hash.replace(/^#\/?/, '')
  if (!raw) return { view: 'list', id: '' }
  if (raw === 'inbox') return { view: 'inbox', id: '' }
  if (raw === 'governance') return { view: 'governance', id: '' }
  const [id, view] = raw.split('/')
  if (!id) return { view: 'list', id: '' }
  if (view === 'ard' || view === 'evidence' || view === 'admin') return { view, id }
  return { view: 'overview', id }
}

function setRoute(id: string, view: View) {
  if (view === 'inbox') {
    window.location.hash = '#/inbox'
    return
  }
  if (view === 'governance') {
    window.location.hash = '#/governance'
    return
  }
  if (view === 'list' || !id) {
    window.location.hash = '#/'
    return
  }
  window.location.hash = `#/${encodeURIComponent(id)}/${view}`
}

function countAttentionProjects(items: EngagementSummary[]): number {
  let count = 0
  for (const item of items) {
    const blockers = item.delivery_gates?.release_blockers ?? []
    if (
      item.stage === 'draft' ||
      item.readiness?.emergency_overdue ||
      item.ard_revision_ahead_of_published ||
      blockers.length > 0 ||
      pendingGateLabels(item.gates).length > 0
    ) {
      count += 1
    }
  }
  return count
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
  const [uiMode, setUiMode] = useState<UiMode>('guided')
  const [copilotOpen, setCopilotOpen] = useState(false)
  const [externalOverviewDrawer, setExternalOverviewDrawer] = useState<'readonly_tools' | 'quick_wizard' | ''>('')
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [authModalOpen, setAuthModalOpen] = useState(false)
  const [authNotice, setAuthNotice] = useState('')
  const [authRequired, setAuthRequired] = useState(false)
  const [hasToken, setHasToken] = useState(() => hasActiveBrowserAuth())
  const [bootChecked, setBootChecked] = useState(false)
  const [dispatchAcId, setDispatchAcId] = useState('')
  const [dispatchInstruction, setDispatchInstruction] = useState('')
  const [highlightedAnchor, setHighlightedAnchor] = useState('')
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const toastSeqRef = useRef(0)
  const itemsLoadedRef = useRef(false)
  const detailRef = useRef<EngagementDetail | null>(null)
  const lastReloadSeqRef = useRef(0)
  const tokenResolverRef = useRef<((value: string | null) => void) | null>(null)
  const lastPromptSubmittedRef = useRef(false)
  const railNavRef = useRef<HTMLElement>(null)
  const hasPaintedRef = useRef(false)

  useEffect(() => {
    hasPaintedRef.current = true
  }, [])

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((item) => item.id !== id))
  }, [])

  const notify = useCallback((tone: 'ok' | 'error' | 'info', text: string) => {
    const id = ++toastSeqRef.current
    setToasts((prev) => [...prev.slice(-2), { id, tone, text }])
    if (tone !== 'error') {
      window.setTimeout(() => {
        setToasts((prev) => prev.filter((item) => item.id !== id))
      }, 6500)
    }
  }, [])

  const openAuthModal = useCallback((notice = '') => {
    setAuthNotice(notice)
    setHasToken(hasActiveBrowserAuth())
    setAuthModalOpen(true)
  }, [])

  // v2.4.0：启动时自动核销 ?bootstrap=<token> 一次性回环引导码（核销后立即擦除 URL 参数）或恢复 HttpOnly Cookie 会话
  useEffect(() => {
    let alive = true
    const url = new URL(window.location.href)
    const bootTok = url.searchParams.get('bootstrap') || ''
    if (url.searchParams.has('bootstrap')) {
      url.searchParams.delete('bootstrap')
      const qs = url.searchParams.toString()
      window.history.replaceState(null, '', url.pathname + (qs ? `?${qs}` : '') + url.hash)
    }
    const init = async () => {
      if (bootTok) {
        const ok = await redeemLoopbackBootstrap(bootTok)
        if (alive && ok) {
          setHasToken(true)
          notify('ok', '已通过本机一次性引导链建立 HttpOnly 安全会话')
        }
      } else if (!hasStoredConsoleToken()) {
        const hasSession = await checkBrowserSession()
        if (alive && hasSession) {
          setHasToken(true)
        }
      }
      if (alive) setBootChecked(true)
    }
    void init()
    return () => {
      alive = false
    }
  }, [notify])

  useEffect(() => {
    registerTokenPrompt((reason: TokenPromptReason) => {
      return new Promise<string | null>((resolve) => {
        tokenResolverRef.current = resolve
        lastPromptSubmittedRef.current = false
        setHasToken(hasActiveBrowserAuth())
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
      if (!isGlobalView(route.view)) {
        setSelected(route.id)
      } else if (route.view === 'list') {
        setSelected('')
      }
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const detailId = detail?.engagement.engagement_id ?? ''

  // 跨项目带锚点跳转时等目标项目详情实际挂载后再滚动高亮，避免详情未返回就清空锚点
  useEffect(() => {
    if (!highlightedAnchor) return
    if (!isGlobalView(view) && (!selected || detailId !== selected)) return
    let clearTimer: number | undefined
    const frame = window.requestAnimationFrame(() => {
      const target = document.getElementById(highlightedAnchor)
      if (target) {
        target.scrollIntoView({ behavior: 'smooth', block: 'start' })
        clearTimer = window.setTimeout(() => setHighlightedAnchor(''), 2600)
      }
    })
    return () => {
      window.cancelAnimationFrame(frame)
      if (clearTimer !== undefined) window.clearTimeout(clearTimer)
    }
  }, [highlightedAnchor, view, selected, detailId])

  useEffect(() => {
    if (!bootChecked) return
    let alive = true
    const forceReload = reloadSeq !== lastReloadSeqRef.current
    lastReloadSeqRef.current = reloadSeq
    const needList =
      forceReload || !itemsLoadedRef.current || view === 'list' || view === 'inbox' || view === 'governance'
    const needDetail =
      !isGlobalView(view) &&
      Boolean(selected) &&
      (forceReload || detailRef.current?.engagement.engagement_id !== selected)

    if (!needList && !needDetail) {
      return
    }

    // Stale-While-Revalidate：保留旧画面，仅点亮顶栏细进度条，零整屏闪白
    // v4.0 Wave 3：首次加载优先走单次往返 /api/fde/bootstrap 消除首屏串行瀑布
    const useBootstrap = !itemsLoadedRef.current && needList
    setRefreshing(true)
    setError('')
    const loadPromise: Promise<[EngagementSummary[] | null, EngagementDetail | null]> = useBootstrap
      ? fetchBootstrap(needDetail ? selected : '').then((boot) => [
          boot.items ?? [],
          needDetail ? (boot.selected_detail ?? null) : null,
        ])
      : Promise.all([
          needList ? listEngagements() : Promise.resolve(null),
          needDetail ? getEngagement(selected) : Promise.resolve(null),
        ])
    loadPromise
      .then(([nextItems, nextDetail]) => {
        if (!alive) return
        lastPromptSubmittedRef.current = false
        setAuthRequired(false)
        setAuthNotice('')
        setHasToken(hasActiveBrowserAuth())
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
            openAuthModal('令牌无效或已过期，请核对本机操作令牌后重试。')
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
  }, [bootChecked, selected, view, reloadSeq, openAuthModal])

  const railTargetId = selected || detail?.engagement.engagement_id || items[0]?.engagement_id || ''

  const selectedSummary = useMemo(
    () => items.find((item) => item.engagement_id === selected) ?? null,
    [items, selected],
  )

  const attentionCount = useMemo(() => countAttentionProjects(items), [items])

  const go = useCallback(
    (id: string, next: View, anchorId = '') => {
      if (id !== selected || next !== 'evidence') {
        setDispatchAcId('')
        setDispatchInstruction('')
      }
      if (id !== selected || isGlobalView(next)) {
        setCopilotOpen(false)
      }
      if (!isGlobalView(next)) {
        setSelected(id)
      } else if (next === 'list') {
        setSelected('')
      }
      setViewState(next)
      setRoute(id, next)
      if (anchorId) {
        setHighlightedAnchor(anchorId)
      }
    },
    [selected],
  )

  const reload = useCallback(() => setReloadSeq((n) => n + 1), [])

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
    void loginWithConsoleTokenCookie(nextToken).then((ok) => {
      if (!ok) setConsoleToken(nextToken)
      setHasToken(true)
      setAuthRequired(false)
      reload()
    })
  }

  const handleAuthClear = () => {
    void logoutBrowserSession()
    clearConsoleToken()
    setHasToken(false)
    setAuthNotice('已注销浏览器会话并清除令牌，请重新认证。')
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

  const current = !isGlobalView(view) ? detail?.engagement : undefined
  const acTotal = detail?.acceptance.length ?? 0
  const acCovered = detail?.acceptance.filter((item) => item.covered).length ?? 0
  const validEvidence =
    detail?.evidence.filter((item) => !item.invalidated_by && !item.stale_after_ard_revision) ?? []
  const coverage = acTotal ? Math.round((acCovered / acTotal) * 100) : 0

  return (
    <div className="shell">
      <aside className="rail">
        <div className="rail__brand">
          <span className="rail__glyph">班</span>
          <span className="rail__line" />
          <span className="rail__word">班底 FDE</span>
        </div>
        <nav ref={railNavRef} className="rail__nav" aria-label="FDE 工作台导航">
          <SlidingIndicator containerRef={railNavRef} activeKey={`${view}:${current?.engagement_id ?? ''}`} orientation="vertical" />
          <div className="rail__group" data-testid="rail-group-global">
            <span className="rail__group-label">全局域</span>
            <button
              className={`rail__item ${view === 'inbox' ? 'is-active' : ''}`}
              onClick={() => go('', 'inbox')}
              type="button"
              data-testid="nav-inbox"
            >
              <span>待办</span>
              <b>待我处理</b>
              {attentionCount > 0 && (
                <em className="rail__badge" data-testid="nav-inbox-badge">
                  {attentionCount}
                </em>
              )}
            </button>
            <button
              className={`rail__item ${view === 'list' ? 'is-active' : ''}`}
              onClick={() => go('', 'list')}
              type="button"
              data-testid="nav-list"
            >
              <span>看板</span>
              <b>全部项目</b>
            </button>
            <button
              className={`rail__item ${view === 'governance' ? 'is-active' : ''}`}
              onClick={() => go('', 'governance')}
              type="button"
              data-testid="nav-governance"
            >
              <span>治理</span>
              <b>全局治理</b>
            </button>
          </div>

          <div className="rail__divider" />

          <div className="rail__group" data-testid="rail-group-project">
            <span className="rail__group-label">
              {current ? `项目 · ${current.customer}` : '项目工位'}
            </span>
            <button
              className={`rail__item ${view === 'overview' ? 'is-active' : ''}`}
              disabled={!railTargetId}
              onClick={() => railTargetId && go(railTargetId, 'overview')}
              type="button"
              data-testid="nav-overview"
            >
              <span>01</span>
              <b>态势总览</b>
            </button>
            <button
              className={`rail__item ${view === 'ard' ? 'is-active' : ''}`}
              disabled={!railTargetId}
              onClick={() => railTargetId && go(railTargetId, 'ard')}
              type="button"
              data-testid="nav-ard"
            >
              <span>02</span>
              <b>资料与需求</b>
            </button>
            <button
              className={`rail__item ${view === 'evidence' ? 'is-active' : ''}`}
              disabled={!railTargetId}
              onClick={() => railTargetId && go(railTargetId, 'evidence')}
              type="button"
              data-testid="nav-evidence"
            >
              <span>03</span>
              <b>AI 工位与证据</b>
            </button>
            <button
              className={`rail__item ${view === 'admin' ? 'is-active' : ''}`}
              disabled={!railTargetId}
              onClick={() => railTargetId && go(railTargetId, 'admin')}
              type="button"
              data-testid="nav-admin"
            >
              <span>04</span>
              <b>发布与签收</b>
            </button>
          </div>
        </nav>
        <div
          className="rail__foot"
          data-testid="rail-foot"
          data-auth-mode="TOKEN-GATED"
          title="内部工作台 · 本地令牌鉴权"
        >
          <span className="pulse" />
          <span>内部工作台</span>
          <small>本地鉴权</small>
        </div>
      </aside>

      <div className="frame">
        <header className="topbar">
          <div className="topbar__id">
            <span className="topbar__mark">班底 FDE · 交付工作台</span>
            <span className="topbar__sep" />
            <span>{current ? `${current.customer} · ${current.title}` : '全局工作域'}</span>
          </div>
          <div className="topbar__right">
            <BackgroundJobPill onJump={(targetEid) => go(targetEid, 'evidence')} />
            <button
              type="button"
              className={`topbar__mode ${uiMode === 'guided' ? 'is-guided' : 'is-expert'}`}
              aria-pressed={uiMode === 'guided'}
              onClick={() => setUiMode((prev) => (prev === 'guided' ? 'expert' : 'guided'))}
              title="在交付视图（低噪直达）与专业视图（全量明细）之间切换，仅改变阅读密度，不改动项目治理级别"
              data-testid="topbar-uimode-btn"
            >
              {uiMode === 'guided' ? '交付视图' : '专业视图'}
            </button>
            {current && (
              <button
                type="button"
                className="topbar__cmd"
                aria-expanded={copilotOpen}
                aria-controls="sheet-fde-copilot"
                onClick={() => setCopilotOpen(true)}
                title="打开离线确定性 FDE 副驾"
                data-testid="topbar-copilot-btn"
              >
                <span>FDE 副驾</span>
              </button>
            )}
            <button
              type="button"
              className="topbar__cmd"
              onClick={() => setPaletteOpen(true)}
              title="打开快捷项目与工位检索（Ctrl+K）"
              data-testid="topbar-cmd-btn"
            >
              <span>检索</span>
              <kbd>Ctrl K</kbd>
            </button>
            <button
              type="button"
              className="topbar__theme"
              onClick={() => setTheme((prev) => (prev === 'metallic' ? 'dark' : 'metallic'))}
              title="在沉稳浅金属钛灰与深枪铁暗色之间切换"
              data-testid="topbar-theme-btn"
            >
              {theme === 'metallic' ? '深枪铁' : '浅钛灰'}
            </button>
            <button
              type="button"
              className={`topbar__auth ${authRequired ? 'is-alert' : ''}`}
              onClick={() => openAuthModal()}
              title="输入或切换内部控制台操作令牌"
              data-testid="topbar-auth-btn"
            >
              {authRequired ? '输入操作令牌' : hasToken ? '切换令牌' : '操作令牌'}
            </button>
            <ClockBadge />
            <span
              className={`topbar__status ${error ? 'is-fault' : authRequired ? 'is-auth' : ''}`}
              data-testid="topbar-status"
            >
              <i />
              {error ? '连接失败' : authRequired ? '需要输入令牌' : '运行正常'}
            </span>
          </div>
          {refreshing && <span className="topbar-progress" aria-label="同步数据中" role="progressbar" />}
        </header>

        <main className="main">
          {(() => {
            const activeMeta = resolveViewMeta(view, uiMode, VIEW_META)
            return (
              <div className="page-head">
                <div>
                  <span className="page-head__index">{activeMeta.index}</span>
                  <h1 data-testid="page-title">{activeMeta.title}</h1>
                  <p>{activeMeta.sub}</p>
                </div>
                {!isGlobalView(view) && current && (
                  <button className="ghost-btn" onClick={() => go('', 'list')} type="button">
                    ← 返回全部项目
                  </button>
                )}
              </div>
            )
          })()}

          {error && (
            <div className="fault" data-testid="fault-banner">
              <strong>数据连接失败</strong>
              <span>{error}</span>
              <button type="button" onClick={reload}>
                重试
              </button>
            </div>
          )}

          <m.div
            key={`${view}:${isGlobalView(view) ? 'global' : current?.engagement_id ?? 'empty'}`}
            className="view-stage"
            initial={hasPaintedRef.current ? MOTION_VARIANTS.viewSwap.initial : false}
            animate={MOTION_VARIANTS.viewSwap.animate}
          >
            <Suspense fallback={<div className="view-skeleton">正在加载工位模块…</div>}>
            {view === 'inbox' && (
              <AttentionInboxView
                items={items}
                authReady={!authRequired && initialLoaded}
                onJump={(id, target, anchorId) => go(id, target, anchorId)}
                onOpenProject={(id) => go(id, 'overview')}
                onOpenGovernance={() => go('', 'governance')}
              />
            )}

            {view === 'list' && (
              <ListView
                items={items}
                selected={selected}
                authReady={!authRequired && initialLoaded}
                onOpen={(id) => go(id, 'overview')}
                onCreated={(id, anchorId) => {
                  reload()
                  go(id, 'overview', anchorId || '')
                }}
                onNotify={notify}
              />
            )}

            {view === 'governance' && (
              <GlobalGovernanceView
                engagements={items}
                uiMode={uiMode}
                onChanged={reload}
                onOpenProject={(id) => go(id, 'overview')}
              />
            )}

            {!isGlobalView(view) && !current && !refreshing && initialLoaded && (
              <EmptyState title="未选择交付项目" body="请从「全部项目」或「待我处理」进入一个项目，或先新建草稿。" />
            )}

            {!isGlobalView(view) && current && detail && (
              <>
                <section className="eng-head" data-testid="engagement-header">
                  <div>
                    <span className="eng-head__customer">{current.customer}</span>
                    <h2>{current.title}</h2>
                    <div className="eng-head__meta">
                      <span>{current.engagement_id}</span>
                      <span>{internalShort(detail.lifecycle)} · {internalLabel(detail.lifecycle)}</span>
                      <span>
                        客户步骤 {detail.lifecycle.customer_step?.short ?? '—'} ·{' '}
                        {detail.lifecycle.customer_step?.label ?? '未知'}
                      </span>
                      <DataBadge level={current.data_level} />
                    </div>
                  </div>
                </section>

                <StageTrack lifecycle={detail.lifecycle} />

                <NextActionBar
                  detail={detail}
                  coverage={coverage}
                  currentView={view as TargetView}
                  uiMode={uiMode}
                  onNavigate={(nextView, anchorId) => go(current.engagement_id, nextView, anchorId || '')}
                />

                {view === 'overview' && (
                  <OverviewView
                    key={current.engagement_id}
                    detail={detail}
                    summary={selectedSummary}
                    coverage={coverage}
                    validEvidence={validEvidence}
                    highlightedAnchor={highlightedAnchor}
                    uiMode={uiMode}
                    externalDrawer={externalOverviewDrawer}
                    onClearExternalDrawer={() => setExternalOverviewDrawer('')}
                    onToggleUiMode={() => setUiMode((prev) => (prev === 'guided' ? 'expert' : 'guided'))}
                    onOpenCopilot={() => setCopilotOpen(true)}
                    onArd={() => go(current.engagement_id, 'ard')}
                    onEvidence={() => go(current.engagement_id, 'evidence')}
                    onStartRework={(acId, suggestedInstruction) => {
                      setDispatchAcId(acId)
                      setDispatchInstruction(suggestedInstruction)
                      go(current.engagement_id, 'evidence', 'module-ac-worker')
                    }}
                    onChanged={reload}
                    onNotify={notify}
                  />
                )}
                {view === 'ard' && (
                  <ArdView
                    key={current.engagement_id}
                    detail={detail}
                    uiMode={uiMode}
                    highlightedAnchor={highlightedAnchor}
                    onChanged={reload}
                    onNotify={notify}
                    onDispatchAc={(acId) => {
                      setDispatchAcId(acId)
                      go(current.engagement_id, 'evidence', 'module-ac-worker')
                    }}
                  />
                )}
                {view === 'evidence' && (
                  <EvidenceView
                    key={current.engagement_id}
                    detail={detail}
                    uiMode={uiMode}
                    initialAcId={dispatchAcId}
                    initialInstruction={dispatchInstruction}
                    highlightedAnchor={highlightedAnchor}
                    onChanged={reload}
                    onNotify={notify}
                  />
                )}
                {view === 'admin' && (
                  <AdminView
                    key={current.engagement_id}
                    engagementId={current.engagement_id}
                    detail={detail}
                    uiMode={uiMode}
                    highlightedAnchor={highlightedAnchor}
                    onChanged={reload}
                    onNotify={notify}
                    onOpenGlobalGovernance={() => go('', 'governance')}
                  />
                )}
              </>
            )}
            </Suspense>
          </m.div>
        </main>
      </div>

      <ToastHost items={toasts} onDismiss={dismissToast} />

      {copilotOpen && current && (
        <Suspense fallback={null}>
          <FdeCopilotDrawer
            open={copilotOpen}
            engagementId={current.engagement_id}
            customer={current.customer}
            onClose={() => setCopilotOpen(false)}
            onNavigate={(nextView) => go(current.engagement_id, nextView)}
            onOpenDrawer={(drawerKind) => {
              go(current.engagement_id, 'overview')
              setExternalOverviewDrawer(drawerKind)
            }}
            onNotify={notify}
          />
        </Suspense>
      )}

      {paletteOpen && (
        <Suspense fallback={null}>
          <CommandPalette
            open={paletteOpen}
            items={items}
            selectedId={railTargetId}
            theme={theme}
            onClose={() => setPaletteOpen(false)}
            onNavigate={(id, next) => go(id, next)}
            onToggleTheme={() => setTheme((prev) => (prev === 'metallic' ? 'dark' : 'metallic'))}
            onOpenAuth={() => openAuthModal()}
          />
        </Suspense>
      )}

      {authModalOpen && (
        <Suspense fallback={null}>
          <TokenAuthModal
            open={authModalOpen}
            hasStoredToken={hasToken}
            notice={authNotice}
            onSubmit={handleAuthSubmit}
            onClear={handleAuthClear}
            onDismiss={handleAuthDismiss}
          />
        </Suspense>
      )}
    </div>
  )
}

export default App
