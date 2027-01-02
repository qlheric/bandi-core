// 离线验收包独立运行壳层（仅在桌面端打开 .bandi-review.zip 时按需加载，零首包体积占用）。
// 严守静态契约：零外部 URL、零本地持久化存储、零控制台输出。

import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { exportOfflineReceipt, hydrateOfflineView, type LoadedOfflinePack } from './portalOfflineMode'
import { approvalRoleLabel, roleLabel } from './portalHelpers'
import { LoadingPanel, PortalFlashToast, PortalPageFrame, PortalRail, PortalTopbar } from './portalPages'
import type { PortalAct } from './portalPages'
import type { Decision, EngagementView, PageKey, PortalAttestation, PortalViewMode, SessionView } from './types'

const OverviewSummarySection = lazy(() => import('./portalRoutePages').then((m) => ({ default: m.OverviewSummarySection })))
const PortalBossExtras = lazy(() => import('./PortalBossExtras'))
const RequirementsPage = lazy(() => import('./portalRoutePages').then((m) => ({ default: m.RequirementsPage })))
const EvidencePage = lazy(() => import('./portalRoutePages').then((m) => ({ default: m.EvidencePage })))
const GoLiveZone = lazy(() => import('./portalRoutePages').then((m) => ({ default: m.GoLiveZone })))
const RequestsSecondaryPanels = lazy(() => import('./portalRequestsPanels').then((m) => ({ default: m.RequestsSecondaryPanels })))

export default function OfflinePortalShell({
  pack,
  session,
  pages,
  page,
  theme,
  onToggleTheme,
  onExit,
}: {
  pack: LoadedOfflinePack
  session: SessionView
  pages: Array<{ key: PageKey; titleZh: string; bossTitleZh: string; label: string; code: string }>
  page: PageKey
  theme: 'metallic' | 'dark'
  onToggleTheme: () => void
  onExit: () => void
}) {
  const [view, setView] = useState<EngagementView | null>(null)
  const [perspective, setPerspective] = useState<PortalViewMode>('boss_plain')
  const [requestsTab, setRequestsTab] = useState<'final' | 'changes'>('final')
  const [offlineDecisions, setOfflineDecisions] = useState<
    Record<string, { ac_id: string; decision: Decision; comment: string; signature_meaning: string }>
  >({})
  const [offlineFinal, setOfflineFinal] = useState<{ decision: Decision; comment: string; signature_meaning: string } | null>(null)
  const [offlineHonestyAck, setOfflineHonestyAck] = useState(true)
  const [signerEmail, setSignerEmail] = useState(session.email)
  const [signerName, setSignerName] = useState(session.name || session.email)
  const [exportBusy, setExportBusy] = useState(false)
  const [flash, setFlash] = useState<{ kind: 'ok' | 'bad'; text: string } | null>(null)
  const flashTimer = useRef<number | undefined>(undefined)

  useEffect(() => {
    setView(hydrateOfflineView(pack))
  }, [pack])

  const notify = useCallback((kind: 'ok' | 'bad', text: string) => {
    setFlash({ kind, text })
    window.clearTimeout(flashTimer.current)
    flashTimer.current = window.setTimeout(() => setFlash(null), 6000)
  }, [])

  const attestation: PortalAttestation | null = pack.attestation
  const effectiveView = useMemo<EngagementView | null>(() => {
    if (!view) return null
    const mergedStatuses = { ...(view.approvals?.ac_statuses || {}) }
    const nowIso = new Date().toISOString()
    for (const [acId, item] of Object.entries(offlineDecisions)) {
      mergedStatuses[acId] = {
        state: item.decision,
        current: true,
        latest: {
          approval_id: `offline_${acId}`,
          kind: 'ac',
          subject_id: acId,
          step: 'ac',
          decision: item.decision,
          approver: signerName || signerEmail,
          signer_display_name: signerName || signerEmail,
          at: nowIso,
          comment: item.comment,
          signature_meaning: item.signature_meaning,
        },
      }
    }
    const baseGl = view.approvals?.go_live
    const mergedGl =
      offlineFinal && baseGl
        ? {
            ...baseGl,
            state: offlineFinal.decision === 'approved' ? 'approved' : 'rejected',
            solo_owner: {
              approval_id: 'offline_final',
              kind: 'go_live',
              subject_id: 'go_live',
              step: 'solo_owner',
              decision: offlineFinal.decision,
              approver: signerName || signerEmail,
              signer_display_name: signerName || signerEmail,
              at: nowIso,
              comment: offlineFinal.comment,
              signature_meaning: offlineFinal.signature_meaning,
            },
          }
        : baseGl
    return { ...view, approvals: { ac_statuses: mergedStatuses, go_live: mergedGl } }
  }, [view, offlineDecisions, offlineFinal, signerName, signerEmail])

  const act = useCallback<PortalAct>(
    async (fn, okText) => {
      await fn()
      notify('ok', okText)
      return true
    },
    [notify],
  )

  const handleExportReceipt = async () => {
    if (!effectiveView || exportBusy) return
    const acList = Object.values(offlineDecisions)
    if (acList.length === 0 && !offlineFinal) {
      notify('bad', '请先在「02 验收清单」至少确认 1 项验收标准后再保存回执')
      return
    }
    setExportBusy(true)
    try {
      const res = await exportOfflineReceipt({
        engagement_id: effectiveView.engagement?.engagement_id || session.engagement_id,
        snapshot_sha256: effectiveView.snapshot_sha256,
        signer_email: signerEmail,
        signer_name: signerName,
        governance_tier_mode: effectiveView.governance_tier_mode || 'solo_fast',
        ac_decisions: acList,
        final_signoff: offlineFinal,
        honesty_gaps_acknowledged: offlineHonestyAck,
      })
      notify('ok', `已保存防篡改签收回执（${res.filename}），请将该文件发回给顾问入账`)
    } catch (cause) {
      notify('bad', cause instanceof Error ? cause.message : '保存回执失败')
    } finally {
      setExportBusy(false)
    }
  }

  const isBoss = perspective === 'boss_plain'
  const activePage = pages.find((p) => p.key === page) ?? pages[0]
  const curSession: SessionView = { ...session, email: signerEmail, name: signerName }

  return (
    <div className="shell" data-perspective={perspective}>
      <PortalRail
        pages={pages}
        page={page}
        eng={effectiveView?.engagement}
        session={curSession}
        isApprover={true}
        perspective={perspective}
        offlineMode={true}
        logoutBusy={false}
        logoutError=""
        roleText={roleLabel(curSession.role, isBoss)}
        approvalRoleText={curSession.approval_role ? approvalRoleLabel(curSession.approval_role) : ''}
        onLogout={onExit}
      />
      <main className="main">
        <PortalTopbar
          engagementId={effectiveView?.engagement?.engagement_id || session.engagement_id}
          snapshotSha={effectiveView?.snapshot_sha256}
          titleZh={isBoss ? activePage.bossTitleZh : activePage.titleZh}
          titleEn={activePage.label}
          loading={!effectiveView}
          streamState="fallback"
          theme={theme}
          perspective={perspective}
          onTogglePerspective={() => setPerspective((prev) => (prev === 'boss_plain' ? 'tech_audit' : 'boss_plain'))}
          onToggleTheme={onToggleTheme}
          onReload={() => undefined}
        />
        <PortalFlashToast flash={flash} onClose={() => setFlash(null)} />
        {effectiveView && (
          <div className="offline-mode-banner" data-testid="portal-offline-mode-banner">
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <strong>离线验收模式（已通过防篡改校验 · 无需联网）</strong>
              <div className="small">
                已确认 {Object.keys(offlineDecisions).length} / {effectiveView.acceptance.length} 项
                {offlineFinal ? ' · 已含最终验收确认' : ''} · 签署人：{signerName}（{signerEmail}）
              </div>
            </div>
            <div className="btn-row" style={{ alignItems: 'center' }}>
              {(effectiveView.offline_approvers?.length || 0) > 1 && (
                <select
                  className="input"
                  style={{ width: 'auto' }}
                  value={signerEmail}
                  onChange={(e) => {
                    const hit = effectiveView.offline_approvers?.find((a) => a.email === e.target.value)
                    setSignerEmail(e.target.value)
                    if (hit?.name) setSignerName(hit.name)
                  }}
                >
                  {effectiveView.offline_approvers?.map((a) => (
                    <option key={a.email} value={a.email}>{a.name} ({a.email})</option>
                  ))}
                </select>
              )}
              <button
                type="button"
                className="btn btn-ok"
                disabled={exportBusy || (Object.keys(offlineDecisions).length === 0 && !offlineFinal)}
                onClick={() => void handleExportReceipt()}
                data-testid="offline-export-receipt-btn"
              >
                {exportBusy ? '正在生成回执…' : '保存验收确认回执（.bandi-receipt.json）'}
              </button>
            </div>
          </div>
        )}
        {!effectiveView ? (
          <LoadingPanel />
        ) : (
          <PortalPageFrame pageKey={page}>
            {page === 'overview' && (
              <div className="grid">
                <Suspense fallback={<LoadingPanel />}>
                  <OverviewSummarySection view={effectiveView} session={curSession} perspective={perspective} />
                </Suspense>
                <Suspense fallback={null}>
                  <PortalBossExtras
                    view={effectiveView}
                    session={curSession}
                    attestation={attestation}
                    viewMode={perspective}
                    offlineMode={true}
                    act={act}
                  />
                </Suspense>
              </div>
            )}
            {page === 'requirements' && (
              <Suspense fallback={<LoadingPanel />}>
                <RequirementsPage
                  view={effectiveView}
                  session={curSession}
                  attestation={attestation}
                  perspective={perspective}
                  offlineMode={true}
                  onOfflineApplyDecisions={(items, ack) => {
                    setOfflineDecisions((prev) => {
                      const next = { ...prev }
                      for (const item of items) next[item.ac_id] = item
                      return next
                    })
                    if (ack) setOfflineHonestyAck(true)
                    notify('ok', `已记录 ${items.length} 条离线验收决定，完成后点击顶部按钮保存回执`)
                  }}
                  act={act}
                  signoffBlocked={false}
                />
              </Suspense>
            )}
            {page === 'evidence' && (
              <Suspense fallback={<LoadingPanel />}>
                <EvidencePage view={effectiveView} perspective={perspective} />
              </Suspense>
            )}
            {page === 'requests' && (
              <div className="grid">
                <div className="subtab-bar" role="tablist" data-testid="portal-requests-subtabs">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={requestsTab === 'final'}
                    className={`subtab-btn ${requestsTab === 'final' ? 'is-active' : ''}`}
                    onClick={() => setRequestsTab('final')}
                    data-testid="portal-tab-final"
                  >
                    最终验收确认
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={requestsTab === 'changes'}
                    className={`subtab-btn ${requestsTab === 'changes' ? 'is-active' : ''}`}
                    onClick={() => setRequestsTab('changes')}
                    data-testid="portal-tab-changes"
                  >
                    提修改 / 新增需求
                  </button>
                </div>
                {requestsTab === 'final' && (
                  <Suspense fallback={<LoadingPanel />}>
                    <GoLiveZone
                      view={effectiveView}
                      session={curSession}
                      attestation={attestation}
                      perspective={perspective}
                      offlineMode={true}
                      onOfflineFinalSignoff={(decision, comment) => {
                        setOfflineFinal({
                          decision,
                          comment,
                          signature_meaning: decision === 'rejected' ? 'rejection' : 'approval',
                        })
                        notify('ok', '已记录最终验收确认，请点击顶部绿色按钮保存签收回执发回顾问')
                      }}
                      signoffBlocked={false}
                      reload={async () => undefined}
                      act={act}
                      errorText={() => '离线操作失败'}
                    />
                  </Suspense>
                )}
                <Suspense fallback={<LoadingPanel />}>
                  <RequestsSecondaryPanels
                    view={effectiveView}
                    session={curSession}
                    attestation={attestation}
                    perspective={perspective}
                    activeTab={requestsTab}
                    offlineMode={true}
                    act={act}
                    notify={notify}
                    reload={async () => undefined}
                  />
                </Suspense>
              </div>
            )}
          </PortalPageFrame>
        )}
      </main>
    </div>
  )
}
