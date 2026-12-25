import { useEffect, useState } from 'react'
import { listChangeRequests, listInvites, previewRelease } from '../api'
import {
  crStatusLabel,
  inviteState,
  parseEvidenceRefs,
  postReviewOverdue,
  templateLevelLabel,
  templateLimitations,
} from '../components/adminHelpers'
import { ChangeRequestPanel } from '../components/ChangeRequestPanel'
import { EvidenceVisibilityPanel } from '../components/EvidenceVisibilityPanel'
import { InvitationsPanel } from '../components/InvitationsPanel'
import { ReleasePanel } from '../components/ReleasePanel'
import { errorText } from '../components/shared'
import { TeamGovernancePanel } from '../components/TeamGovernancePanel'
import { TemplateCatalogPanel } from '../components/TemplateCatalogPanel'
import type {
  ChangeRequest,
  EngagementDetail,
  InviteIssueResponse,
  InviteMeta,
  ReleasePreview,
} from '../types'

export {
  crStatusLabel,
  inviteState,
  parseEvidenceRefs,
  postReviewOverdue,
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
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engagementId])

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
    </div>
  )
}
