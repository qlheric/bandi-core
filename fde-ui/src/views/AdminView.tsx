import { useEffect, useState } from 'react'
import { getGovernanceTier, getPreCutoverChecklist, listChangeRequests, listInvites, previewRelease } from '../api'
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
import { errorText, Panel } from '../components/shared'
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
  onChanged,
  onNotify,
  onOpenGlobalGovernance,
}: {
  engagementId: string
  detail: EngagementDetail
  onChanged: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
  onOpenGlobalGovernance?: () => void
}) {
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

  const loadPreCutover = () => {
    setPreCutoverBusy(true)
    setPreCutoverErr('')
    getPreCutoverChecklist(engagementId)
      .then((res) => setPreCutover(res.pre_cutover))
      .catch((cause: unknown) => setPreCutoverErr(errorText(cause)))
      .finally(() => setPreCutoverBusy(false))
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

  const defaultCollapsed = shouldCollapseEnterprisePanels(tier)
  const showEnterprisePanels = !tierLoading && (enterpriseOverride ?? !defaultCollapsed)

  return (
    <div className="admin-grid" data-testid="view-release-admin">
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

      <Panel
        id="section-pre-cutover"
        testId="panel-pre-cutover"
        title="Pre-Cutover 切服前 5 项必答门禁卡"
        kicker="与 bandi pre-cutover 同源 · 只读状态灯（B-011）"
        action={
          <button
            className="ghost-btn"
            type="button"
            onClick={loadPreCutover}
            disabled={preCutoverBusy}
            data-testid="pre-cutover-refresh-btn"
          >
            {preCutoverBusy ? '读取中…' : '刷新门禁'}
          </button>
        }
      >
        {preCutoverErr && <p className="admin-error">读取切服前门禁失败：{preCutoverErr}</p>}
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
                const stText = item.checked ? '已确认' : item.waived ? '已豁免' : '待确认'
                const stClass = item.checked ? 'pill--ok' : item.waived ? 'pill--info' : 'pill--warn'
                return (
                  <li key={item.item_id} className="ops-list__row">
                    <span>
                      <b>{item.defect_ref}</b> · {item.title}
                      {item.evidence_ref ? `（证据：${item.evidence_ref}）` : ''}
                      {item.waived && item.waiver_reason ? `（豁免：${item.waiver_reason}）` : ''}
                    </span>
                    <span className={`pill ${stClass}`}>{stText}</span>
                  </li>
                )
              })}
            </ul>
            <p className="admin-hint" style={{ marginTop: 8 }}>
              签认命令：<code>bandi pre-cutover set --engagement {engagementId} --items-file pre_cutover_items.json</code>
            </p>
          </>
        )}
      </Panel>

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
    </div>
  )
}
