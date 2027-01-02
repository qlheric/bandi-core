import { useEffect, useState } from 'react'
import type React from 'react'
import {
  getBrowserAuthActor,
  getGovernanceTier,
  getPreCutoverChecklist,
  listChangeRequests,
  listInvites,
  previewRelease,
  savePreCutoverChecklist,
} from '../api'
import { downloadOfflineReviewPack, importOfflineReviewReceipt } from '../api/offlinePack'
import {
  crStatusLabel,
  inviteState,
  parseEvidenceRefs,
  postReviewOverdue,
  shouldCollapseEnterprisePanels,
  templateLevelLabel,
  templateLimitations,
} from '../components/adminHelpers'
import { ChangeRequestPanel } from '../components/ChangeRequestPanel'
import { EvidenceVisibilityPanel } from '../components/EvidenceVisibilityPanel'
import { InvitationsPanel } from '../components/InvitationsPanel'
import { ReleasePanel } from '../components/ReleasePanel'
import { errorText } from '../components/shared'
import { SubtabBar } from '../components/SubtabBar'
import { TeamGovernancePanel } from '../components/TeamGovernancePanel'
import { TemplateCatalogPanel } from '../components/TemplateCatalogPanel'
import type {
  ChangeRequest,
  EngagementDetail,
  GovernanceTierView,
  InviteIssueResponse,
  InviteMeta,
  PreCutoverChecklistView,
  ReleasePreview,
} from '../types'

export {
  crStatusLabel,
  inviteState,
  parseEvidenceRefs,
  postReviewOverdue,
  shouldCollapseEnterprisePanels,
  templateLevelLabel,
  templateLimitations,
}

export function AdminView({
  engagementId,
  detail,
  uiMode = 'guided',
  highlightedAnchor = '',
  onChanged,
  onNotify,
  onOpenGlobalGovernance,
}: {
  engagementId: string
  detail: EngagementDetail
  uiMode?: 'guided' | 'expert'
  highlightedAnchor?: string
  onChanged: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
  onOpenGlobalGovernance?: () => void
}) {
  const [adminTab, setAdminTab] = useState<'publish' | 'visibility' | 'governance'>(() => {
    if (highlightedAnchor === 'section-change-requests') return 'visibility'
    if (highlightedAnchor === 'section-pre-cutover') return 'governance'
    return 'publish'
  })

  useEffect(() => {
    if (highlightedAnchor === 'section-change-requests') setAdminTab('visibility')
    else if (highlightedAnchor === 'section-pre-cutover') setAdminTab('governance')
    else if (highlightedAnchor === 'section-release') setAdminTab('publish')
  }, [highlightedAnchor])

  const [packBusy, setPackBusy] = useState(false)
  const [packMsg, setPackMsg] = useState('')
  const [packErr, setPackErr] = useState('')
  const [receiptBusy, setReceiptBusy] = useState(false)
  const [receiptMsg, setReceiptMsg] = useState('')
  const [receiptErr, setReceiptErr] = useState('')

  const [preview, setPreview] = useState<ReleasePreview | null>(null)
  const [previewErr, setPreviewErr] = useState('')
  const [previewBusy, setPreviewBusy] = useState(false)

  const [invites, setInvites] = useState<InviteMeta[]>([])
  const [invitesBusy, setInvitesBusy] = useState(false)
  const [invitesErr, setInvitesErr] = useState('')
  // 一次性邀请链接：只放组件内存，绝不写入浏览器存储、Cookie 或地址栏
  const [issued, setIssued] = useState<InviteIssueResponse | null>(null)

  const [crs, setCrs] = useState<ChangeRequest[]>([])
  const [crsBusy, setCrsBusy] = useState(false)
  const [crsErr, setCrsErr] = useState('')

  const [tier, setTier] = useState<GovernanceTierView | null>(null)
  const [tierLoading, setTierLoading] = useState(true)
  const [enterpriseOverride, setEnterpriseOverride] = useState<boolean | null>(null)
  const [preCutover, setPreCutover] = useState<PreCutoverChecklistView | null>(null)
  const [preCutoverBusy, setPreCutoverBusy] = useState(false)
  const [preCutoverErr, setPreCutoverErr] = useState('')
  const [preCutoverSaving, setPreCutoverSaving] = useState(false)
  const [preCutoverDraft, setPreCutoverDraft] = useState<
    Record<string, { checked: boolean; waived: boolean; evidence_ref: string; waiver_reason: string }>
  >({})

  const syncPreCutoverDraft = (pc: PreCutoverChecklistView) => {
    const next: Record<string, { checked: boolean; waived: boolean; evidence_ref: string; waiver_reason: string }> = {}
    for (const item of pc.items || []) {
      next[item.item_id] = {
        checked: Boolean(item.checked),
        waived: Boolean(item.waived),
        evidence_ref: String(item.evidence_ref || ''),
        waiver_reason: String(item.waiver_reason || ''),
      }
    }
    setPreCutoverDraft(next)
  }

  const loadPreCutover = () => {
    setPreCutoverBusy(true)
    setPreCutoverErr('')
    getPreCutoverChecklist(engagementId)
      .then((res) => {
        setPreCutover(res.pre_cutover)
        syncPreCutoverDraft(res.pre_cutover)
      })
      .catch((cause: unknown) => setPreCutoverErr(errorText(cause)))
      .finally(() => setPreCutoverBusy(false))
  }

  const actorInfo = getBrowserAuthActor()
  const canEditPreCutover = !actorInfo || (actorInfo.can_write && (actorInfo.role === 'fde_lead' || actorInfo.role === 'tenant_admin' || actorInfo.role === 'owner' || actorInfo.auth_kind === 'console_token'))

  const handleSavePreCutover = () => {
    if (!preCutover || preCutoverSaving) return
    setPreCutoverSaving(true)
    setPreCutoverErr('')
    const payloadItems = (preCutover.items || []).map((item) => {
      const row = preCutoverDraft[item.item_id] || {
        checked: Boolean(item.checked),
        waived: Boolean(item.waived),
        evidence_ref: String(item.evidence_ref || ''),
        waiver_reason: String(item.waiver_reason || ''),
      }
      return {
        item_id: item.item_id,
        checked: row.checked,
        waived: row.waived,
        evidence_ref: row.evidence_ref.trim(),
        waiver_reason: row.waiver_reason.trim(),
      }
    })
    savePreCutoverChecklist(engagementId, payloadItems, preCutover.version)
      .then((res) => {
        setPreCutover(res.pre_cutover)
        syncPreCutoverDraft(res.pre_cutover)
        onNotify?.('ok', '切服前 5 项门禁卡已保存（CAS 版本校验通过）')
        onChanged()
      })
      .catch((cause: unknown) => {
        const msg = errorText(cause)
        setPreCutoverErr(msg)
        onNotify?.('error', `保存切服前门禁失败：${msg}`)
      })
      .finally(() => setPreCutoverSaving(false))
  }

  const loadPreview = () => {
    setPreviewBusy(true)
    setPreviewErr('')
    previewRelease(engagementId)
      .then(setPreview)
      .catch((cause: unknown) => setPreviewErr(errorText(cause)))
      .finally(() => setPreviewBusy(false))
  }

  const loadInvites = (clearIssued = true) => {
    setInvitesBusy(true)
    setInvitesErr('')
    listInvites(engagementId)
      .then((rows) => {
        setInvites(rows)
        if (clearIssued) setIssued(null)
      })
      .catch((cause: unknown) => setInvitesErr(errorText(cause)))
      .finally(() => setInvitesBusy(false))
  }

  const loadCrs = () => {
    setCrsBusy(true)
    setCrsErr('')
    listChangeRequests(engagementId)
      .then(setCrs)
      .catch((cause: unknown) => setCrsErr(errorText(cause)))
      .finally(() => setCrsBusy(false))
  }

  // 挂载只读加载，绝不自动发布、绝不自动签发或变更可见性
  useEffect(() => {
    loadPreview()
    loadInvites()
    loadCrs()
    loadPreCutover()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engagementId])

  // 独立只读加载项目权威治理档位：加载完成前暂不挂载企业重卡（防首屏闪现与多余 GET），异常时 fail-open 展开
  useEffect(() => {
    let cancelled = false
    setTierLoading(true)
    setTier(null)
    setEnterpriseOverride(null)
    getGovernanceTier(engagementId)
      .then((res) => {
        if (!cancelled) {
          setTier(res.governance_tier)
          setTierLoading(false)
        }
      })
      .catch(() => {
        if (!cancelled) {
          setTier(null)
          setTierLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [engagementId])

  const onDownloadReviewPack = () => {
    if (packBusy) return
    setPackBusy(true)
    setPackErr('')
    setPackMsg('')
    downloadOfflineReviewPack(engagementId)
      .then((res) => {
        const kb = Math.max(1, Math.round(res.bytes / 1024))
        const text = `已导出离线验收包 ${res.filename}（${kb} KB${res.packSha256 ? ` · SHA ${res.packSha256.slice(0, 12)}…` : ''}），可直接发微信或 U 盘给老板用 Windows 客户端打开。`
        setPackMsg(text)
        onNotify?.('ok', text)
      })
      .catch((cause: unknown) => {
        const msg = errorText(cause)
        setPackErr(msg)
        onNotify?.('error', `导出离线验收包失败：${msg}`)
      })
      .finally(() => setPackBusy(false))
  }

  const onImportReceiptFile = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file || receiptBusy) return
    setReceiptBusy(true)
    setReceiptErr('')
    setReceiptMsg('')
    file
      .text()
      .then((raw) => {
        const parsed = JSON.parse(raw) as Record<string, unknown>
        return importOfflineReviewReceipt(engagementId, parsed)
      })
      .then((res) => {
        const imp = res.import_result
        const text = `防篡改签收回执已验真入账：${imp.signer_name || imp.signer_email} 确认 ${imp.ac_imported_count} 条验收项${imp.final_signoff_recorded ? '并完成终验签收' : ''}（总状态：${imp.readiness.ready ? '可上线放行' : '待补齐'}）。`
        setReceiptMsg(text)
        onNotify?.('ok', text)
        onChanged()
        loadPreview()
      })
      .catch((cause: unknown) => {
        const msg = errorText(cause)
        setReceiptErr(msg)
        onNotify?.('error', `回导签收回执失败：${msg}`)
      })
      .finally(() => setReceiptBusy(false))
  }

  const defaultCollapsed = shouldCollapseEnterprisePanels(tier)
  const showEnterprisePanels = !tierLoading && (enterpriseOverride ?? !defaultCollapsed)
  const clientVisibleCount = detail.evidence.filter(
    (e) => e.visibility === 'client' && !e.invalidated_by && !e.stale_after_ard_revision,
  ).length

  return (
    <div className="admin-grid" data-testid="view-release-admin" data-ui-mode={uiMode}>
      <div className="panel-span-full">
        <SubtabBar
          ariaLabel="发布与签收分段导航"
          testId="admin-subtabs"
          active={adminTab}
          onChange={setAdminTab}
          items={[
            {
              key: 'publish',
              label: uiMode === 'guided' ? '发给老板看' : '发布与邀请',
              badge: preview?.published ? '已发布' : '待发布',
            },
            {
              key: 'visibility',
              label: '对外可见与变更单',
              badge: `${clientVisibleCount} 可见 · ${crs.length} 变更`,
            },
            {
              key: 'governance',
              label: '上线前检查与企业治理',
              badge: preCutover?.ready_for_cutover ? '已就绪' : '待核对',
            },
          ]}
        />
      </div>

      {adminTab === 'publish' && (
        <>
          <ReleasePanel
            engagementId={engagementId}
            detail={detail}
            preview={preview}
            previewBusy={previewBusy}
            previewErr={previewErr}
            onReloadPreview={loadPreview}
            onChanged={onChanged}
            onNotify={onNotify}
          />

          <InvitationsPanel
            engagementId={engagementId}
            invites={invites}
            invitesBusy={invitesBusy}
            invitesErr={invitesErr}
            issued={issued}
            onSetIssued={setIssued}
            onReloadInvites={loadInvites}
            onNotify={onNotify}
          />

          <section className="panel panel-span-full" data-testid="panel-offline-review-pack">
            <header className="panel__head">
              <div>
                <span className="panel__kicker">零公网离线闭环 · 搭配 Windows 双击客户端 bandi-portal.exe</span>
                <h3>发离线验收包与回导老板签收回执</h3>
              </div>
            </header>
            <div className="panel__body offline-pack-box">
              <p className="admin-hint">
                无需公网域名或云主机：点击导出 <code>.bandi-review.zip</code> 经微信/U盘发给外部老板，老板双击桌面端逐项看图勾选后导出防篡改 <code>.bandi-receipt.json</code> 发回，在此一键验真入账。
              </p>
              <div className="offline-pack-box__row">
                <button
                  type="button"
                  className="admin-btn admin-btn--primary"
                  disabled={packBusy || !preview?.published}
                  onClick={onDownloadReviewPack}
                  data-testid="export-offline-review-pack-btn"
                >
                  {packBusy ? '打包中…' : '导出离线验收包 (.bandi-review.zip)'}
                </button>
                <label className="admin-btn" data-testid="import-offline-receipt-label">
                  <span>{receiptBusy ? '验真入账中…' : '回导老板签收回执 (.bandi-receipt.json)'}</span>
                  <input
                    type="file"
                    accept=".json,application/json"
                    disabled={receiptBusy}
                    onChange={onImportReceiptFile}
                    style={{ display: 'none' }}
                    data-testid="import-offline-receipt-input"
                  />
                </label>
                {!preview?.published && (
                  <small className="muted">提示：请先在上方点击「发布到客户门户」生成不可变快照后再导出离线包。</small>
                )}
              </div>
              {packMsg && <p className="admin-ok" data-testid="offline-pack-ok-msg">{packMsg}</p>}
              {packErr && <p className="admin-error">{packErr}</p>}
              {receiptMsg && <p className="admin-ok" data-testid="offline-receipt-ok-msg">{receiptMsg}</p>}
              {receiptErr && <p className="admin-error" data-testid="offline-receipt-err-msg">{receiptErr}</p>}
            </div>
          </section>
        </>
      )}

      {adminTab === 'visibility' && (
        <>
          <EvidenceVisibilityPanel
            engagementId={engagementId}
            detail={detail}
            onChanged={onChanged}
            onReloadPreview={loadPreview}
            onNotify={onNotify}
          />

          <ChangeRequestPanel
            engagementId={engagementId}
            crs={crs}
            crsBusy={crsBusy}
            crsErr={crsErr}
            onReloadCrs={loadCrs}
            onChanged={onChanged}
            onReloadPreview={loadPreview}
            onNotify={onNotify}
          />
        </>
      )}

      {adminTab === 'governance' && (
        <>
          <div
            id="section-pre-cutover"
            className="panel panel-span-full"
            data-testid="panel-pre-cutover"
          >
            <header className="panel__head">
              <div>
                <span className="panel__kicker">与 bandi pre-cutover 同源 · 受控 CAS 版本锁签认</span>
                <h3>切服前 5 项必答门禁卡</h3>
              </div>
              <button
                className="ghost-btn"
                type="button"
                onClick={loadPreCutover}
                disabled={preCutoverBusy || preCutoverSaving}
                data-testid="pre-cutover-refresh-btn"
              >
                {preCutoverBusy ? '读取中…' : '刷新门禁'}
              </button>
            </header>
            <div className="panel__body">
            {preCutoverErr && <p className="admin-error">切服前门禁操作失败：{preCutoverErr}</p>}
            {preCutover && (
              <>
                <div className="ops-chips" style={{ marginBottom: 8 }}>
                  <span className={`pill ${preCutover.ready_for_cutover ? 'pill--ok' : 'pill--warn'}`} data-testid="pre-cutover-ready-pill">
                    {preCutover.status === 'corrupt'
                      ? '配置损坏（阻断）'
                      : preCutover.ready_for_cutover
                        ? `切服前门禁已就绪（${preCutover.completed_count}/${preCutover.required_count}）`
                        : `尚有 ${preCutover.missing_items.length} 项未完成（${preCutover.completed_count}/${preCutover.required_count}）`}
                  </span>
                </div>
                <ul className="ops-list" data-testid="pre-cutover-items-list">
                  {(preCutover.items || []).map((item) => {
                    const draft = preCutoverDraft[item.item_id] || {
                      checked: Boolean(item.checked),
                      waived: Boolean(item.waived),
                      evidence_ref: String(item.evidence_ref || ''),
                      waiver_reason: String(item.waiver_reason || ''),
                    }
                    const stText = draft.checked ? '已确认' : draft.waived ? '已豁免' : '待确认'
                    const stClass = draft.checked ? 'pill--ok' : draft.waived ? 'pill--info' : 'pill--warn'
                    return (
                      <li key={item.item_id} className="ops-list__row" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 6 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                          <label className="inline-check">
                            <input
                              type="checkbox"
                              checked={draft.checked}
                              disabled={!canEditPreCutover || preCutoverSaving}
                              onChange={(e) =>
                                setPreCutoverDraft((prev) => ({
                                  ...prev,
                                  [item.item_id]: { ...draft, checked: e.target.checked, waived: e.target.checked ? false : draft.waived },
                                }))
                              }
                            />
                            <span>{item.title}</span>
                          </label>
                          <span className={`pill ${stClass}`}>{stText}</span>
                        </div>
                        {canEditPreCutover && (
                          <div className="form-grid-2">
                            <input
                              type="text"
                              placeholder="证据引用（例如 smoke-2026.log）"
                              value={draft.evidence_ref}
                              disabled={preCutoverSaving}
                              onChange={(e) =>
                                setPreCutoverDraft((prev) => ({
                                  ...prev,
                                  [item.item_id]: { ...draft, evidence_ref: e.target.value },
                                }))
                              }
                            />
                            <input
                              type="text"
                              placeholder="豁免理由（如适用）"
                              value={draft.waiver_reason}
                              disabled={preCutoverSaving || draft.checked}
                              onChange={(e) =>
                                setPreCutoverDraft((prev) => ({
                                  ...prev,
                                  [item.item_id]: {
                                    ...draft,
                                    waiver_reason: e.target.value,
                                    waived: Boolean(e.target.value.trim()),
                                  },
                                }))
                              }
                            />
                          </div>
                        )}
                      </li>
                    )
                  })}
                </ul>
                {canEditPreCutover ? (
                  <div className="admin-actions" style={{ marginTop: 8 }}>
                    <button
                      className="admin-btn admin-btn--primary"
                      type="button"
                      onClick={handleSavePreCutover}
                      disabled={preCutoverSaving || preCutover.status === 'corrupt'}
                      data-testid="pre-cutover-save-btn"
                    >
                      {preCutoverSaving ? '保存中…' : '保存切服前门禁签认'}
                    </button>
                  </div>
                ) : (
                  <p className="admin-hint" style={{ marginTop: 8 }} data-testid="pre-cutover-readonly-hint">
                    当前角色仅可只读查看；需由项目负责人（fde_lead）或租户管理员（tenant_admin）签认此切服前门禁卡。
                  </p>
                )}
              </>
            )}
            </div>
          </div>

          {!tierLoading && defaultCollapsed && (
            <div
              className="panel panel-span-full governance-link-strip"
              data-testid="enterprise-panels-toggle-strip"
            >
              <span>
                当前为「{tier?.label || '小团队极速交付'}」档位：
                {showEnterprisePanels
                  ? '已临时展开模板资产、团队与全局治理重卡（四条安全铁箍始终生效）。'
                  : '已折叠模板资产、团队与全局治理重卡（四条安全铁箍始终生效）。'}
              </span>
              <button
                type="button"
                className="ghost-btn"
                onClick={() => setEnterpriseOverride(!showEnterprisePanels)}
                data-testid="toggle-enterprise-panels-btn"
                aria-expanded={showEnterprisePanels}
              >
                {showEnterprisePanels ? '收起企业治理重卡' : '展开企业治理重卡 →'}
              </button>
            </div>
          )}

          {showEnterprisePanels && (
            <>
              <TemplateCatalogPanel refreshKey={engagementId} />

              {onOpenGlobalGovernance && (
                <div className="panel panel-span-full governance-link-strip">
                  <span>需要管理跨项目操作员权限、AI 员工卡或全局模板资产？</span>
                  <button
                    type="button"
                    className="ghost-btn"
                    onClick={onOpenGlobalGovernance}
                    data-testid="jump-global-governance-btn"
                  >
                    打开独立「全局治理」视图 →
                  </button>
                </div>
              )}

              <TeamGovernancePanel engagementId={engagementId} onChanged={onChanged} />
            </>
          )}
        </>
      )}
    </div>
  )
}
