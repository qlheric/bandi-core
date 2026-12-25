import { useEffect, useState } from 'react'
import type React from 'react'
import {
  assessChangeRequest,
  emergencyLeadChangeRequest,
  getTemplate,
  issueInvite,
  listChangeRequests,
  listInvites,
  listTemplates,
  previewRelease,
  publishRelease,
  recordChangeRequestPostReview,
  revokeInvite,
  setEvidenceVisibility,
} from '../api'
import { errorText, Panel } from '../components/shared'
import { ActionConfirmModal, useConfirmDialog } from '../components/ActionConfirmModal'
import {
  crStatusLabel,
  inviteState,
  parseEvidenceRefs,
  postReviewOverdue,
  templateLevelLabel,
  templateLimitations,
} from '../components/adminHelpers'
import { TeamGovernancePanel } from '../components/TeamGovernancePanel'
import type {
  AssessRiskTier,
  ChangeRequest,
  EngagementDetail,
  InviteIssueResponse,
  InviteMeta,
  ReleasePreview,
  TemplateCatalogItem,
  TemplateDetailResponse,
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
}: {
  engagementId: string
  detail: EngagementDetail
  onChanged: () => void
}) {
  const [preview, setPreview] = useState<ReleasePreview | null>(null)
  const [previewErr, setPreviewErr] = useState('')
  const [previewBusy, setPreviewBusy] = useState(false)
  const [publishBusy, setPublishBusy] = useState(false)
  const [publishMsg, setPublishMsg] = useState('')
  const [publishErr, setPublishErr] = useState('')

  const [invites, setInvites] = useState<InviteMeta[]>([])
  const [invitesBusy, setInvitesBusy] = useState(false)
  const [invitesErr, setInvitesErr] = useState('')
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [role, setRole] = useState<'client_reviewer' | 'client_approver'>('client_reviewer')
  const [approvalRole, setApprovalRole] = useState<'' | 'business' | 'risk'>('')
  const [ttlHours, setTtlHours] = useState('24')
  const [issueBusy, setIssueBusy] = useState(false)
  const [issueErr, setIssueErr] = useState('')
  // 一次性邀请链接：只放组件内存，不持久化
  const [issued, setIssued] = useState<InviteIssueResponse | null>(null)
  const [revokeBusy, setRevokeBusy] = useState('')
  const [revokeErr, setRevokeErr] = useState('')

  const [evidenceBusy, setEvidenceBusy] = useState('')
  const [evidenceErr, setEvidenceErr] = useState('')
  const [evidenceMsg, setEvidenceMsg] = useState('')

  // TASK-117：Template Catalog（全局只读目录；不提供保存/认证/升级）
  const [templates, setTemplates] = useState<TemplateCatalogItem[]>([])
  const [templatesBusy, setTemplatesBusy] = useState(false)
  const [templatesErr, setTemplatesErr] = useState('')
  const [tplLevel, setTplLevel] = useState('')
  const [tplOwner, setTplOwner] = useState('')
  const [tplCustomer, setTplCustomer] = useState('')
  const [tplEligibleOnly, setTplEligibleOnly] = useState(false)
  const [tplSelectedKey, setTplSelectedKey] = useState('')
  const [tplDetail, setTplDetail] = useState<TemplateDetailResponse | null>(null)
  const [tplDetailBusy, setTplDetailBusy] = useState(false)
  const [tplDetailErr, setTplDetailErr] = useState('')

  // TASK-115：Change Request
  const [crs, setCrs] = useState<ChangeRequest[]>([])
  const [crsBusy, setCrsBusy] = useState(false)
  const [crsErr, setCrsErr] = useState('')
  const [selectedCrId, setSelectedCrId] = useState('')
  const [assessTier, setAssessTier] = useState<AssessRiskTier>('normal')
  const [assessImpact, setAssessImpact] = useState('')
  const [assessCatalogRef, setAssessCatalogRef] = useState('')
  const [assessCatalogVersion, setAssessCatalogVersion] = useState('')
  const [assessBusy, setAssessBusy] = useState(false)
  const [assessErr, setAssessErr] = useState('')
  const [assessMsg, setAssessMsg] = useState('')
  const [leadDecision, setLeadDecision] = useState<'approved' | 'rejected'>('approved')
  const [leadComment, setLeadComment] = useState('')
  const [leadBusy, setLeadBusy] = useState(false)
  const [leadErr, setLeadErr] = useState('')
  const [leadMsg, setLeadMsg] = useState('')
  const [reviewSummary, setReviewSummary] = useState('')
  const [reviewRefsText, setReviewRefsText] = useState('')
  const [reviewBusy, setReviewBusy] = useState(false)
  const [reviewErr, setReviewErr] = useState('')
  const [reviewMsg, setReviewMsg] = useState('')
  const { confirmAction, modalProps } = useConfirmDialog()

  const loadCrs = () => {
    setCrsBusy(true)
    setCrsErr('')
    listChangeRequests(engagementId)
      .then((rows) => {
        setCrs(rows)
        setSelectedCrId((prev) => (prev && rows.some((row) => row.cr_id === prev) ? prev : (rows[0]?.cr_id ?? '')))
      })
      .catch((cause: unknown) => setCrsErr(errorText(cause)))
      .finally(() => setCrsBusy(false))
  }

  const loadTemplates = () => {
    setTemplatesBusy(true)
    setTemplatesErr('')
    listTemplates({
      level: tplLevel,
      owner: tplOwner,
      customer: tplCustomer,
      eligible_only: tplEligibleOnly,
    })
      .then((rows) => {
        setTemplates(rows)
        const keys = rows.map((row) => `${row.template_id}@${row.version}`)
        setTplSelectedKey((prev) => {
          if (prev && keys.includes(prev)) return prev
          setTplDetail(null)
          return ''
        })
      })
      .catch((cause: unknown) => setTemplatesErr(errorText(cause)))
      .finally(() => setTemplatesBusy(false))
  }

  const onViewTemplate = (item: TemplateCatalogItem) => {
    const key = `${item.template_id}@${item.version}`
    setTplSelectedKey(key)
    setTplDetail(null)
    setTplDetailErr('')
    setTplDetailBusy(true)
    getTemplate(item.template_id, item.version)
      .then(setTplDetail)
      .catch((cause: unknown) => setTplDetailErr(errorText(cause)))
      .finally(() => setTplDetailBusy(false))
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

  useEffect(() => {
    loadPreview()
    loadInvites()
    loadCrs()
    loadTemplates()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engagementId])

  useEffect(() => {
    setAssessErr('')
    setAssessMsg('')
    setLeadErr('')
    setLeadMsg('')
    setReviewErr('')
    setReviewMsg('')
  }, [selectedCrId])

  const blockers = preview?.publish_blockers ?? []
  const clientVisibleValidCount = detail.evidence.filter(
    (e) => e.visibility === 'client' && !e.invalidated_by && !e.stale_after_ard_revision,
  ).length

  const onPublish = () => {
    if (publishBusy) return
    void confirmAction({
      kicker: 'PORTAL RELEASE GATE',
      title: '确认发布到客户 Portal',
      description: '确认将当前白名单候选发布到客户 Portal？发布后将生成不可变快照并更新客户当前版本。',
      confirmLabel: '确认发布快照',
    }).then((ok) => {
      if (!ok) return
      setPublishBusy(true)
      setPublishErr('')
      setPublishMsg('')
      publishRelease(engagementId)
        .then((res) => {
          setPublishMsg(`已发布：sha=${res.snapshot_sha256.slice(0, 12)}… captured_at=${res.captured_at}`)
          onChanged()
          loadPreview()
        })
        .catch((cause: unknown) => setPublishErr(errorText(cause)))
        .finally(() => setPublishBusy(false))
    })
  }

  const onIssue = (event: React.FormEvent) => {
    event.preventDefault()
    if (issueBusy) return
    const ttl = Number(ttlHours)
    if (!Number.isFinite(ttl) || ttl <= 0) {
      setIssueErr('ttl_hours 必须大于 0')
      return
    }
    setIssueBusy(true)
    setIssueErr('')
    setIssued(null)
    issueInvite(engagementId, {
      email: email.trim(),
      name: name.trim(),
      role,
      approval_role: role === 'client_reviewer' ? '' : approvalRole,
      ttl_hours: ttl,
    })
      .then((res) => {
        setIssued(res)
        setEmail('')
        setName('')
        loadInvites(false)
      })
      .catch((cause: unknown) => setIssueErr(errorText(cause)))
      .finally(() => setIssueBusy(false))
  }

  const onRevoke = (inviteId: string) => {
    if (revokeBusy) return
    void confirmAction({
      kicker: 'INVITE REVOCATION',
      title: '确认撤销该客户邀请',
      description: '确认撤销该邀请？其关联的未撤销客户会话也会一并立即失效。',
      confirmLabel: '确认撤销',
      tone: 'danger',
    }).then((ok) => {
      if (!ok) return
      setRevokeBusy(inviteId)
      setRevokeErr('')
      revokeInvite(engagementId, inviteId)
        .then(() => loadInvites())
        .catch((cause: unknown) => setRevokeErr(errorText(cause)))
        .finally(() => setRevokeBusy(''))
    })
  }

  const onSetVisibility = (evidenceId: string, visibility: 'client' | 'internal') => {
    if (evidenceBusy) return
    const applyVisibility = () => {
      setEvidenceBusy(evidenceId)
      setEvidenceErr('')
      setEvidenceMsg('')
      setEvidenceVisibility(engagementId, evidenceId, visibility)
        .then((res) => {
          setEvidenceMsg(
            `证据 ${res.evidence.evidence_id} 可见性已改为 ${res.evidence.visibility}（仅候选；需到 Release 显式发布才进入客户 Portal 当前版本）`,
          )
          onChanged()
          loadPreview()
        })
        .catch((cause: unknown) => setEvidenceErr(errorText(cause)))
        .finally(() => setEvidenceBusy(''))
    }
    if (visibility === 'client') {
      void confirmAction({
        kicker: 'CLIENT VISIBILITY GUARD',
        title: `确认将证据 ${evidenceId} 设为客户可见候选`,
        description:
          '切换为 client 后该证据将纳入客户 Portal 发布候选清单（仍需在 Release 显式发布才会对客户生效）。请先确认该证据不包含内部敏感信息。',
        confirmLabel: '确认设为 client',
        tone: 'danger',
      }).then((ok) => {
        if (ok) applyVisibility()
      })
      return
    }
    applyVisibility()
  }

  const selectedCr = crs.find((row) => row.cr_id === selectedCrId) ?? null
  const leadDone = selectedCr ? selectedCr.approvals.some((a) => a.step === 'fde_lead') : false
  const leadCanSubmit = Boolean(selectedCr && selectedCr.status === 'pending_approval' && !leadDone)
  const hasPostReview = Boolean(selectedCr && selectedCr.post_review && selectedCr.post_review.reviewed_at)
  const reviewCanSubmit = Boolean(
    selectedCr && selectedCr.status === 'approved' && selectedCr.post_review_due_at && !hasPostReview,
  )

  const onAssess = (event: React.FormEvent) => {
    event.preventDefault()
    if (!selectedCr || assessBusy) return
    if (!assessImpact.trim()) {
      setAssessErr('impact_analysis 必填')
      return
    }
    setAssessBusy(true)
    setAssessErr('')
    setAssessMsg('')
    assessChangeRequest(engagementId, selectedCr.cr_id, {
      risk_tier: assessTier,
      impact_analysis: assessImpact,
      catalog_ref: assessTier === 'standard' ? assessCatalogRef : '',
      catalog_version: assessTier === 'standard' ? assessCatalogVersion : '',
    })
      .then((res) => {
        setAssessMsg(
          `CR ${res.change_request.cr_id} 评估已记录：status=${res.change_request.status} risk_tier=${res.change_request.risk_tier}（FDE 评估不自动批准客户 CR）`,
        )
        loadCrs()
        onChanged()
        loadPreview()
      })
      .catch((cause: unknown) => setAssessErr(errorText(cause)))
      .finally(() => setAssessBusy(false))
  }

  const onEmergencyLead = (event: React.FormEvent) => {
    event.preventDefault()
    if (!selectedCr || leadBusy) return
    void confirmAction({
      kicker: 'EMERGENCY CR · FDE LEAD SIGNOFF',
      title: '确认 FDE Lead 紧急首签',
      description: '确认以 FDE Lead 身份记录该紧急 CR 的首次签批？该操作由后端固定 actor_role=fde_lead，不代表客户决定。',
      confirmLabel: '确认记录首签',
    }).then((ok) => {
      if (!ok) return
      setLeadBusy(true)
      setLeadErr('')
      setLeadMsg('')
      emergencyLeadChangeRequest(engagementId, selectedCr.cr_id, {
        decision: leadDecision,
        comment: leadComment,
      })
        .then((res) => {
          setLeadMsg(
            `FDE Lead 首签已记录（decision=${leadDecision}）：status=${res.change_request.status}，后续步骤由客户在 Portal 自行决定`,
          )
          loadCrs()
          onChanged()
          loadPreview()
        })
        .catch((cause: unknown) => setLeadErr(errorText(cause)))
        .finally(() => setLeadBusy(false))
    })
  }

  const onPostReview = (event: React.FormEvent) => {
    event.preventDefault()
    if (!selectedCr || reviewBusy) return
    const refs = parseEvidenceRefs(reviewRefsText)
    setReviewBusy(true)
    setReviewErr('')
    setReviewMsg('')
    recordChangeRequestPostReview(engagementId, selectedCr.cr_id, {
      summary: reviewSummary,
      evidence_refs: refs,
    })
      .then((res) => {
        setReviewMsg(
          `紧急 CR ${res.change_request.cr_id} 的复盘已登记（不可重复覆盖；仅内部记录，不替代客户审批）`,
        )
        setReviewSummary('')
        setReviewRefsText('')
        loadCrs()
        onChanged()
        loadPreview()
      })
      .catch((cause: unknown) => setReviewErr(errorText(cause)))
      .finally(() => setReviewBusy(false))
  }

  return (
    <div className="admin-grid">
      <ActionConfirmModal {...modalProps} />
      <Panel
        title="RELEASE"
        kicker="PUBLISH TO CLIENT PORTAL"
        action={
          <button className="ghost-btn" type="button" onClick={loadPreview} disabled={previewBusy}>
            {previewBusy ? '读取中…' : '刷新预览'}
          </button>
        }
      >
        <p className="admin-hint">
          预览只读：比较当前已发布版本与白名单候选；发布必须显式点击并确认。操作仅内部 Console 有权限。
        </p>
        {previewErr && <p className="admin-error">预览失败：{previewErr}</p>}
        {preview && (
          <>
            <ul className="packet-list">
              <li>
                <span>当前已发布 sha</span>
                <b>{preview.published ? preview.published.snapshot_sha256.slice(0, 12) + '…' : '（尚未发布）'}</b>
              </li>
              {preview.published && (
                <>
                  <li><span>发布时间</span><b>{preview.published.published_at || '—'}</b></li>
                  <li><span>发布人</span><b>{preview.published.published_by || '—'}</b></li>
                </>
              )}
              <li><span>候选 sha</span><b>{preview.candidate_sha256.slice(0, 12)}…</b></li>
              <li>
                <span>候选内容摘要</span>
                <b>
                  {detail.ard ? `ARD v${detail.ard.version} (${detail.ard.status})` : '无 ARD'}
                  {' · '}
                  客户可见有效证据 {clientVisibleValidCount} 条
                  {' · '}
                  GoLivePacket {detail.packet?.status ?? '未生成'}
                </b>
              </li>
              <li><span>是否有变化</span><b>{preview.changed ? '是（可发布新版本）' : '否（与当前发布一致）'}</b></li>
            </ul>
            {blockers.length > 0 && (
              <div className="warning">
                发布阻塞项（需先补齐，发布将被后端拒绝）：
                <ul className="admin-blockers">
                  {blockers.map((item) => <li key={item}>{item}</li>)}
                </ul>
              </div>
            )}
          </>
        )}
        <div className="admin-actions">
          <button
            className="admin-btn admin-btn--primary"
            type="button"
            onClick={onPublish}
            disabled={publishBusy || (preview !== null && blockers.length > 0)}
          >
            {publishBusy ? '发布中…' : '发布到客户 Portal'}
          </button>
        </div>
        {publishMsg && <p className="admin-ok">{publishMsg}</p>}
        {publishErr && <p className="admin-error">发布失败：{publishErr}</p>}
      </Panel>

      <Panel
        title="INVITATIONS"
        kicker="ONE-TIME CLIENT INVITE"
        action={
          <button className="ghost-btn" type="button" onClick={() => loadInvites()} disabled={invitesBusy}>
            {invitesBusy ? '读取中…' : '刷新列表'}
          </button>
        }
      >
        <form className="admin-form" onSubmit={onIssue}>
          <label>
            <span>EMAIL</span>
            <input
              type="text"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="client@example.com"
              autoComplete="off"
            />
          </label>
          <label>
            <span>NAME</span>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="客户联系人"
              autoComplete="off"
            />
          </label>
          <label>
            <span>ROLE</span>
            <select
              value={role}
              onChange={(e) => {
                const next = e.target.value as 'client_reviewer' | 'client_approver'
                setRole(next)
                if (next === 'client_reviewer') setApprovalRole('')
              }}
            >
              <option value="client_reviewer">client_reviewer（只评论）</option>
              <option value="client_approver">client_approver（可批准）</option>
            </select>
          </label>
          <label>
            <span>APPROVAL_ROLE</span>
            <select
              value={approvalRole}
              onChange={(e) => setApprovalRole(e.target.value as '' | 'business' | 'risk')}
              disabled={role === 'client_reviewer'}
            >
              <option value="">（无）</option>
              <option value="business">business</option>
              <option value="risk">risk</option>
            </select>
          </label>
          <label>
            <span>TTL_HOURS</span>
            <input
              type="number"
              min="1"
              value={ttlHours}
              onChange={(e) => setTtlHours(e.target.value)}
            />
          </label>
          <button className="admin-btn admin-btn--primary" type="submit" disabled={issueBusy}>
            {issueBusy ? '签发中…' : '签发邀请'}
          </button>
        </form>
        {issueErr && <p className="admin-error">签发失败：{issueErr}</p>}
        {issued && (
          <div className="admin-once" role="status">
            <strong>一次性邀请链接（仅本次显示）</strong>
            <p className="admin-hint">
              只显示一次，刷新/切走后不再显示，请立即发送；不要写入仓库/日志/聊天。
              链接只在当前页面内存中，未写入 localStorage / cookie / URL。
            </p>
            <textarea readOnly rows={3} value={issued.invite_url} aria-label="一次性邀请链接" />
            <small>
              {issued.email} · {issued.role}
              {issued.approval_role ? ` / ${issued.approval_role}` : ''} · 过期 {issued.expires_at}
            </small>
          </div>
        )}
        {revokeErr && <p className="admin-error">撤销失败：{revokeErr}</p>}
        {invitesErr && <p className="admin-error">读取邀请失败：{invitesErr}</p>}
        {invites.length > 0 ? (
          <div className="admin-table">
            {invites.map((row) => {
              const state = inviteState(row)
              const canRevoke = !row.revoked_at && !row.used_at
              return (
                <div className="admin-row" key={row.invite_id}>
                  <div className="admin-row__main">
                    <b>{row.email}</b>
                    <small>
                      {row.name} · {row.role}
                      {row.approval_role ? ` / ${row.approval_role}` : ''} · {state} · 过期 {row.expires_at || '—'}
                    </small>
                    <code>{row.invite_id}</code>
                  </div>
                  <button
                    className="admin-btn"
                    type="button"
                    disabled={!canRevoke || revokeBusy === row.invite_id}
                    onClick={() => onRevoke(row.invite_id)}
                  >
                    {revokeBusy === row.invite_id ? '撤销中…' : '撤销'}
                  </button>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="note">还没有邀请记录。</p>
        )}
      </Panel>

      <Panel title="EVIDENCE VISIBILITY" kicker="CANDIDATE ONLY · NOT PUBLISHED">
        <p className="admin-hint">
          仅修改候选，需到 Release 显式发布才会进入客户 Portal 当前版本；本操作不会自动发布。
          失效证据不可切换（按钮禁用）。
        </p>
        {evidenceErr && <p className="admin-error">切换失败：{evidenceErr}</p>}
        {evidenceMsg && <p className="admin-ok">{evidenceMsg}</p>}
        {detail.evidence.length > 0 ? (
          <div className="admin-table">
            {detail.evidence.map((item) => {
              const vis = item.visibility ?? 'internal'
              const invalid = Boolean(item.invalidated_by)
              const busy = evidenceBusy === item.evidence_id
              return (
                <div className="admin-row" key={item.evidence_id}>
                  <div className="admin-row__main">
                    <b>{item.kind.toUpperCase()} · {item.evidence_id}</b>
                    <small>
                      可见性：{vis} {invalid ? '· 已失效' : ''} · AC {item.ac_ids.join(' / ')}
                    </small>
                  </div>
                  <div className="admin-row__actions">
                    <button
                      className={`admin-btn ${vis === 'internal' ? 'is-active' : ''}`}
                      type="button"
                      disabled={invalid || busy || vis === 'internal'}
                      onClick={() => onSetVisibility(item.evidence_id, 'internal')}
                    >
                      设为 internal
                    </button>
                    <button
                      className={`admin-btn ${vis === 'client' ? 'is-active' : ''}`}
                      type="button"
                      disabled={invalid || busy || vis === 'client'}
                      onClick={() => onSetVisibility(item.evidence_id, 'client')}
                    >
                      设为 client
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="note">还没有证据。</p>
        )}
      </Panel>

      <div className="panel admin-tpl">
        <header className="panel__head">
          <div>
            <span className="panel__kicker">TEMPLATE CATALOG · READ-ONLY</span>
            <h2>TEMPLATES</h2>
          </div>
          <button className="ghost-btn" type="button" onClick={loadTemplates} disabled={templatesBusy}>
            {templatesBusy ? '读取中…' : '刷新模板'}
          </button>
        </header>
        <p className="admin-hint">
          仅内部 Console · 只读展示全局 Template Catalog（不依赖当前项目）；eligible 是契约级评估（evaluate_template），不等于人工认证 / 对外承诺。模板文件只经 CLI（scripts/fde_templates.py save）写入；本面板为纯只读展示，不提供任何写入或状态变更入口，也不改动 level。
        </p>
        <div className="admin-form admin-tpl__filters">
          <label>
            <span>LEVEL</span>
            <select value={tplLevel} onChange={(e) => setTplLevel(e.target.value)}>
              <option value="">全部</option>
              <option value="pattern">pattern（模式）</option>
              <option value="accelerator">accelerator（加速器）</option>
              <option value="certified_solution">certified_solution（认证方案）</option>
            </select>
          </label>
          <label>
            <span>OWNER</span>
            <input type="text" value={tplOwner} onChange={(e) => setTplOwner(e.target.value)} placeholder="owner 精确匹配" autoComplete="off" />
          </label>
          <label>
            <span>CUSTOMER</span>
            <input type="text" value={tplCustomer} onChange={(e) => setTplCustomer(e.target.value)} placeholder="成功复用客户 customer_ref" autoComplete="off" />
          </label>
          <label>
            <span>ELIGIBLE_ONLY</span>
            <select value={tplEligibleOnly ? '1' : '0'} onChange={(e) => setTplEligibleOnly(e.target.value === '1')}>
              <option value="0">全部（含 blocked）</option>
              <option value="1">仅 eligible=true</option>
            </select>
          </label>
          <button className="admin-btn" type="button" onClick={loadTemplates} disabled={templatesBusy}>
            {templatesBusy ? '读取中…' : '应用过滤'}
          </button>
        </div>
        {templatesErr && <p className="admin-error">读取模板目录失败：{templatesErr}</p>}
        {templates.length > 0 ? (
          <div className="admin-table">
            {templates.map((row) => {
              const key = `${row.template_id}@${row.version}`
              const selected = key === tplSelectedKey
              return (
                <div className={`admin-row admin-tpl__row ${selected ? 'is-selected' : ''}`} key={key}>
                  <div className="admin-row__main">
                    <b>{row.name || row.template_id}</b>
                    <small>
                      等级 {row.level}（{templateLevelLabel(row.level)}） · 版本 {row.version} · owner {row.owner} · measured_at {row.measured_at}
                    </small>
                    <small>
                      <span className={`admin-tpl__badge ${row.eligible ? 'is-eligible' : 'is-blocked'}`}>
                        {row.eligible ? 'eligible=true（契约评估合格）' : 'eligible=false（未满足契约门禁）'}
                      </span>
                      {' '}· 成功复用 {row.successful_reuses}/{row.required_successful_reuses} · 不同客户 {row.distinct_customers.length}/{row.required_distinct_customers} · 回流引用 {row.feedback_ref_count}
                    </small>
                    {row.blocked_reasons.length > 0 && (
                      <small>blocked_reasons：{row.blocked_reasons.join('；')}</small>
                    )}
                    {row.distinct_customers.length > 0 && (
                      <small>成功复用客户：{row.distinct_customers.join(', ')}</small>
                    )}
                    <code>{row.template_id}@{row.version}</code>
                  </div>
                  <div className="admin-row__actions">
                    <button
                      className={`admin-btn ${selected ? 'is-active' : ''}`}
                      type="button"
                      onClick={() => onViewTemplate(row)}
                      disabled={tplDetailBusy && selected}
                    >
                      {selected ? '查看中/已选' : '查看详情'}
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="note">{templatesBusy ? '正在读取模板目录…' : '尚无模板（用 scripts/fde_templates.py save 导入）'}</p>
        )}
        {tplDetailErr && <p className="admin-error">读取模板详情失败：{tplDetailErr}</p>}
        {tplDetailBusy && <p className="note">正在读取模板详情…</p>}
        {tplDetail && (
          <div className="admin-tpl__detail">
            <strong>模板详情（只读）· {tplSelectedKey}</strong>
            <p className="admin-hint">
              report.eligible={String(tplDetail.report.eligible)} · 成功复用 {tplDetail.report.successful_reuses}/{tplDetail.report.required_successful_reuses} · 不同客户 {tplDetail.report.distinct_customers.length}/{tplDetail.report.required_distinct_customers} · 回流引用 {tplDetail.report.feedback_ref_count}
            </p>
            {tplDetail.report.blocked_reasons.length > 0 ? (
              <>
                <p className="admin-hint">blocked_reasons：</p>
                <ul className="admin-blockers">
                  {tplDetail.report.blocked_reasons.map((reason) => (
                    <li key={reason}>{reason}</li>
                  ))}
                </ul>
              </>
            ) : (
              <p className="admin-hint">blocked_reasons：无（契约级评估通过；不等于人工认证 / 对外承诺）</p>
            )}
            <p className="admin-hint">
              limitations：{templateLimitations(tplDetail.template).join('；') || '—'}
            </p>
            <pre className="admin-tpl__json">{JSON.stringify(tplDetail.template, null, 2)}</pre>
          </div>
        )}
      </div>

      <div className="panel admin-cr">
        <header className="panel__head">
          <div>
            <span className="panel__kicker">FDE ASSESS · EMERGENCY LEAD · POST-REVIEW</span>
            <h2>CHANGE REQUESTS</h2>
          </div>
          <button className="ghost-btn" type="button" onClick={loadCrs} disabled={crsBusy}>
            {crsBusy ? '读取中…' : '刷新 CR 列表'}
          </button>
        </header>
        <p className="admin-hint">
          仅内部 Console：CR 列表只读显示。FDE 评估不自动批准客户 CR（standard 档需命中预授权目录的 catalog_ref + catalog_version，由后端最终校验）；FDE Lead 首签仅对 emergency 档，由后端固定 actor_role=fde_lead；紧急复盘为紧急变更批准后的内部记录，不替代客户审批。客户决定仍在客户 Portal 完成。
        </p>
        {crsErr && <p className="admin-error">读取 CR 失败：{crsErr}</p>}
        {crs.length > 0 ? (
          <div className="admin-table">
            {crs.map((row) => {
              const tier = row.risk_tier || '未评估'
              const due = row.post_review_due_at || ''
              const overdue = postReviewOverdue(due)
              const reviewed = Boolean(row.post_review && row.post_review.reviewed_at)
              const selected = row.cr_id === selectedCrId
              return (
                <div className={`admin-row admin-cr__row ${selected ? 'is-selected' : ''}`} key={row.cr_id}>
                  <div className="admin-row__main">
                    <b>{row.title || row.cr_id}</b>
                    <small>
                      状态：{crStatusLabel(row.status)} · 风险档：{tier}
                      {row.assessed_by ? ` · 评估人 ${row.assessed_by}` : ''}
                      {row.impact_analysis ? ` · 影响：${row.impact_analysis}` : ''}
                    </small>
                    <small>
                      {due ? `复盘期限：${due}${reviewed ? ' · 已复盘' : overdue ? ' · 复盘逾期' : ' · 未复盘'}` : '无复盘期限'}
                      {row.catalog_ref ? ` · 目录 ${row.catalog_ref}@${row.catalog_version}` : ''}
                      {row.approvals && row.approvals.length > 0
                        ? ` · 签批步骤：${row.approvals.map((a) => `${a.step}:${a.decision}`).join(' → ')}`
                        : ''}
                    </small>
                    {reviewed && row.post_review.summary && (
                      <small>
                        复盘：{row.post_review.summary} · 引用 {(row.post_review.evidence_refs ?? []).join(', ') || '—'}
                        {row.post_review.reviewed_by ? ` · 登记人 ${row.post_review.reviewed_by}` : ''}
                        {row.post_review.reviewed_at ? ` @ ${row.post_review.reviewed_at}` : ''}
                      </small>
                    )}
                    <code>{row.cr_id}</code>
                  </div>
                  <div className="admin-row__actions">
                    <button
                      className={`admin-btn ${selected ? 'is-active' : ''}`}
                      type="button"
                      onClick={() => setSelectedCrId(row.cr_id)}
                    >
                      {selected ? '当前选中' : '选择操作'}
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="note">{crsBusy ? '正在读取 CR 列表…' : '还没有 Change Request。'}</p>
        )}

        {selectedCr && (
          <div className="admin-cr__ops">
            <p className="admin-hint">
              当前操作 CR：<code>{selectedCr.cr_id}</code> · {selectedCr.title} · 状态 {selectedCr.status} · 风险档{' '}
              {selectedCr.risk_tier || '未评估'}
            </p>

            <div className="admin-cr__op">
              <strong>FDE 评估</strong>
              <p className="admin-hint">
                仅 status=requested 可评估；standard 档必须命中预授权目录（catalog_ref + catalog_version），否则后端拒绝；normal / high / emergency 进入待客户批准。FDE 评估不自动批准客户 CR。
              </p>
              <form className="admin-form" onSubmit={onAssess}>
                <label>
                  <span>RISK_TIER</span>
                  <select value={assessTier} onChange={(e) => setAssessTier(e.target.value as AssessRiskTier)}>
                    <option value="standard">standard（需预授权目录）</option>
                    <option value="normal">normal</option>
                    <option value="high">high</option>
                    <option value="emergency">emergency</option>
                  </select>
                </label>
                <label>
                  <span>IMPACT_ANALYSIS</span>
                  <textarea
                    rows={2}
                    value={assessImpact}
                    onChange={(e) => setAssessImpact(e.target.value)}
                    placeholder="影响分析（必填）"
                  />
                </label>
                {assessTier === 'standard' && (
                  <>
                    <label>
                      <span>CATALOG_REF</span>
                      <input type="text" value={assessCatalogRef} onChange={(e) => setAssessCatalogRef(e.target.value)} placeholder="预授权目录条目 id" autoComplete="off" />
                    </label>
                    <label>
                      <span>CATALOG_VERSION</span>
                      <input type="text" value={assessCatalogVersion} onChange={(e) => setAssessCatalogVersion(e.target.value)} placeholder="预授权目录版本" autoComplete="off" />
                    </label>
                  </>
                )}
                <button className="admin-btn admin-btn--primary" type="submit" disabled={assessBusy || selectedCr.status !== 'requested'}>
                  {assessBusy ? '提交中…' : '提交 FDE 评估'}
                </button>
              </form>
              {assessErr && <p className="admin-error">评估失败：{assessErr}</p>}
              {assessMsg && <p className="admin-ok">{assessMsg}</p>}
            </div>

            {selectedCr.risk_tier === 'emergency' && (
              <div className="admin-cr__op">
                <strong>紧急 Lead 首签（FDE Lead 身份，仅 emergency CR）</strong>
                <p className="admin-hint">
                  仅在 emergency CR 处于 pending_approval 且尚无 fde_lead 步骤时可用；提交前会再次确认。该步骤由后端固定 actor_role=fde_lead，不代表客户批准，也不允许选择客户身份。
                </p>
                <form className="admin-form" onSubmit={onEmergencyLead}>
                  <label>
                    <span>DECISION</span>
                    <select value={leadDecision} onChange={(e) => setLeadDecision(e.target.value as 'approved' | 'rejected')}>
                      <option value="approved">approved</option>
                      <option value="rejected">rejected</option>
                    </select>
                  </label>
                  <label>
                    <span>COMMENT</span>
                    <textarea rows={2} value={leadComment} onChange={(e) => setLeadComment(e.target.value)} placeholder="签批备注（可选）" />
                  </label>
                  <button className="admin-btn admin-btn--primary" type="submit" disabled={leadBusy || !leadCanSubmit}>
                    {leadBusy ? '提交中…' : '记录 FDE Lead 首签'}
                  </button>
                </form>
                {leadErr && <p className="admin-error">首签失败：{leadErr}</p>}
                {leadMsg && <p className="admin-ok">{leadMsg}</p>}
              </div>
            )}

            {selectedCr.risk_tier === 'emergency' && (
              <div className="admin-cr__op">
                <strong>紧急复盘登记（仅 emergency CR 批准后）</strong>
                <p className="admin-hint">
                  仅已批准且带 24h 复盘期限的 emergency CR 可登记；已登记过复盘不可重复覆盖（后端拒绝）。复盘为内部记录，不替代客户审批。
                </p>
                <form className="admin-form" onSubmit={onPostReview}>
                  <label>
                    <span>SUMMARY</span>
                    <textarea rows={2} value={reviewSummary} onChange={(e) => setReviewSummary(e.target.value)} placeholder="复盘结论（必填）" />
                  </label>
                  <label>
                    <span>EVIDENCE_REFS</span>
                    <textarea rows={2} value={reviewRefsText} onChange={(e) => setReviewRefsText(e.target.value)} placeholder="每行或逗号分隔一条引用标识" />
                  </label>
                  <button className="admin-btn admin-btn--primary" type="submit" disabled={reviewBusy || !reviewCanSubmit}>
                    {reviewBusy ? '提交中…' : '登记紧急复盘'}
                  </button>
                </form>
                {reviewErr && <p className="admin-error">复盘登记失败：{reviewErr}</p>}
                {reviewMsg && <p className="admin-ok">{reviewMsg}</p>}
              </div>
            )}
          </div>
        )}
      </div>
      <TeamGovernancePanel engagementId={engagementId} onChanged={onChanged} />
    </div>
  )
}
