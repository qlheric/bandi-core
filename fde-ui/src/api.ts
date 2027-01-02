import type {
  Ard,
  AssessChangeRequestInput,
  ChangeRequest,
  ChangeRequestResponse,
  ChangeRequestsResponse,
  CreateArdInput,
  CreateEvidenceInput,
  EmergencyLeadInput,
  Evidence,
  EvidenceVisibility,
  GoLivePacket,
  HandoverBundleMeta,
  InviteIssueInput,
  InviteIssueResponse,
  InviteMeta,
  InvitesResponse,
  PostReviewInput,
  PublishResponse,
  ReleasePreview,
  SaveSolutionManifestInput,
  SolutionManifest,
  TemplateCatalogItem,
  TemplateDetailResponse,
  TemplateFilters,
  TemplatesResponse,
  UpdateEvidenceResponse,
} from './types'
import { getJson, postJson } from './api/core'

export {
  activateEngagement,
  ApiError,
  buildJsonAuthHeaders,
  checkBrowserSession,
  clearConsoleToken,
  createEngagement,
  errorFromResponse,
  fetchAuthedResponse,
  fetchBootstrap,
  getAuthConfig,
  getBrowserAuthActor,
  getEngagement,
  getJson,
  hasActiveBrowserAuth,
  hasStoredConsoleToken,
  isAuthError,
  listEngagements,
  loginWithConsoleTokenCookie,
  logoutBrowserSession,
  postJson,
  redeemLoopbackBootstrap,
  registerTokenPrompt,
  setConsoleToken,
} from './api/core'
export type { BootstrapPayload, BrowserAuthConfig, TokenPromptReason } from './api/core'

// ---------------------------------------------------------------- TASK-114：管理台 API

/** 只读预览：当前已发布版本 vs 白名单候选（不写任何文件/指针/快照）。 */
export async function previewRelease(id: string): Promise<ReleasePreview> {
  return getJson<ReleasePreview>(
    `/api/fde/engagements/${encodeURIComponent(id)}/portal/preview`,
  )
}

/** FDE 显式发布客户 Portal 版本（必须用户显式点击；支持 expectedCandidateSha256 防预览到发布 TOCTOU）。 */
export async function publishRelease(
  id: string,
  publishedBy?: string,
  expectedCandidateSha256?: string,
): Promise<PublishResponse> {
  const body: Record<string, string> = {}
  if (publishedBy && publishedBy.trim()) {
    body.published_by = publishedBy.trim()
  }
  if (expectedCandidateSha256 && expectedCandidateSha256.trim()) {
    body.expected_candidate_sha256 = expectedCandidateSha256.trim().toLowerCase()
  }
  return postJson<PublishResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/portal/publish`,
    body,
  )
}

/** 邀请列表（仅 metadata；绝无 token / token_hash / invite_url）。 */
export async function listInvites(id: string): Promise<InviteMeta[]> {
  const payload = await getJson<InvitesResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/invites`,
  )
  return payload.invites ?? []
}

/** 签发客户邀请：响应里的 invite_url 含一次性 raw token，只许放组件内存。 */
export async function issueInvite(id: string, input: InviteIssueInput): Promise<InviteIssueResponse> {
  const body: Record<string, unknown> = {
    email: input.email,
    name: input.name,
    role: input.role,
    approval_role: input.approval_role ?? '',
  }
  if (typeof input.ttl_hours === 'number' && Number.isFinite(input.ttl_hours)) {
    body.ttl_hours = input.ttl_hours
  }
  if (input.created_by && input.created_by.trim()) {
    body.created_by = input.created_by.trim()
  }
  if (input.portal_base_url && input.portal_base_url.trim()) {
    body.portal_base_url = input.portal_base_url.trim()
  }
  return postJson<InviteIssueResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/invites`,
    body,
  )
}

/** 撤销邀请（连带撤销其会话；返回 metadata）。 */
export async function revokeInvite(
  id: string,
  inviteId: string,
  input?: { actor_email?: string; reason?: string },
): Promise<InviteMeta> {
  const body: Record<string, string> = {}
  if (input?.actor_email && input.actor_email.trim()) body.actor_email = input.actor_email.trim()
  if (input?.reason && input.reason.trim()) body.reason = input.reason.trim()
  return postJson<InviteMeta>(
    `/api/fde/engagements/${encodeURIComponent(id)}/invites/${encodeURIComponent(inviteId)}/revoke`,
    body,
  )
}

/** 切换证据可见性（只改候选；不自动发布，需到 Release 显式发布才进客户 Portal）。 */
export async function setEvidenceVisibility(
  id: string,
  evidenceId: string,
  visibility: EvidenceVisibility,
  actorEmail?: string,
): Promise<UpdateEvidenceResponse> {
  const body: Record<string, string> = { visibility }
  if (actorEmail && actorEmail.trim()) body.actor_email = actorEmail.trim()
  return postJson<UpdateEvidenceResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/evidence/${encodeURIComponent(evidenceId)}/visibility`,
    body,
  )
}

/** 签发无公网 SMTP 时的绑定式一次性离线 Go-Live 双签核验码（明文码仅本次内存返回）。 */
export async function issueOfflineGoLiveCode(
  id: string,
  input: { email: string; step: 'business' | 'risk'; ttl_minutes?: number },
): Promise<{
  offline_code: {
    code_id: string
    code: string
    email: string
    step: string
    snapshot_sha256: string
    expires_at: string
  }
}> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/portal/offline-codes`, input)
}

/** FDE 代客起草并评估变更单（D-048 破单老板 SoD 死锁；审批权仍归客户门户，起草人严禁自批）。 */
export async function draftChangeRequestForClient(
  id: string,
  input: {
    on_behalf_of_email: string
    title: string
    description: string
    risk_tier: 'standard' | 'normal' | 'high' | 'emergency'
    impact_analysis: string
    rationale?: string
    expected_date?: string
    affected_ac_ids?: string[]
    catalog_ref?: string
    catalog_version?: string
  },
): Promise<ChangeRequestResponse> {
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/draft-for-client`,
    input,
  )
}

// ---------------------------------------------------------------- TASK-115：Change Request（FDE 管理台）

// ---------------------------------------------------------------- v0.2：FDE 生产交付主干写入

export async function createArd(
  id: string,
  input: CreateArdInput,
): Promise<{ ard: Ard }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/ards`, input)
}

export async function lockArd(id: string, version: number | 'latest' = 'latest'): Promise<{ ard: Ard }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ards/${encodeURIComponent(String(version))}/lock`,
    {},
  )
}

export async function recordEvidence(
  id: string,
  input: CreateEvidenceInput,
): Promise<{ evidence: Evidence }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/evidence`, input)
}

export async function invalidateEvidence(
  id: string,
  evidenceId: string,
  input: { invalidated_by?: string; reason?: string },
): Promise<{ evidence: Evidence }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/evidence/${encodeURIComponent(evidenceId)}/invalidate`,
    input,
  )
}

export interface PrepareAcReworkResponse {
  rework: {
    engagement_id: string
    ac_id: string
    invalidated_evidence_ids: string[]
    client_comment: string
    client_approver: string
    client_decided_at: string
    suggested_instruction: string
  }
}

export async function prepareAcRework(
  id: string,
  acId: string,
  reason?: string,
): Promise<PrepareAcReworkResponse> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac/${encodeURIComponent(acId)}/prepare-rework`,
    reason ? { reason } : {},
  )
}

export async function upsertPacket(
  id: string,
  evidenceIds: string[],
  status: 'draft' | 'ready' = 'ready',
): Promise<{ packet: GoLivePacket }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/packet`, {
    evidence_ids: evidenceIds,
    status,
  })
}

export async function saveSolutionManifest(
  id: string,
  input: SaveSolutionManifestInput,
): Promise<{ solution_manifest: SolutionManifest }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/manifest`, input)
}

export async function exportHandoverBundle(
  id: string,
  includeInternal = false,
): Promise<{ bundle: HandoverBundleMeta }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/handover-bundle`, {
    include_internal: includeInternal,
  })
}

export async function getHandoverReportHtml(
  id: string,
): Promise<{
  handover_report: {
    schema_version: string
    engagement_id: string
    generated_at: string
    report_sha256: string
    bytes: number
    client_evidence_count: number
    ac_total: number
    ac_covered: number
    l3_acceptance: boolean
    dba_reviewed: boolean
    html: string
  }
}> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/handover-report`)
}

/** CR 列表（只读；与 CLI `cr list --json` 同 shape）。 */
export async function listChangeRequests(id: string): Promise<ChangeRequest[]> {
  const payload = await getJson<ChangeRequestsResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests`,
  )
  return payload.change_requests ?? []
}

/** FDE 影响评估（既有 POST .../assess；actor_role 由后端固定 fde，body 不传）。 */
export async function assessChangeRequest(
  id: string,
  crId: string,
  input: AssessChangeRequestInput,
): Promise<ChangeRequestResponse> {
  const body: Record<string, string> = {
    risk_tier: input.risk_tier,
    impact_analysis: input.impact_analysis,
  }
  if (input.catalog_ref && input.catalog_ref.trim()) body.catalog_ref = input.catalog_ref.trim()
  if (input.catalog_version && input.catalog_version.trim()) {
    body.catalog_version = input.catalog_version.trim()
  }
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/${encodeURIComponent(crId)}/assess`,
    body,
  )
}

/** 紧急 CR 的 FDE Lead 首签（既有 POST .../emergency-lead；actor_role 由后端固定 fde_lead，不传）。 */
export async function emergencyLeadChangeRequest(
  id: string,
  crId: string,
  input: EmergencyLeadInput,
): Promise<ChangeRequestResponse> {
  const body: Record<string, string> = { decision: input.decision }
  if (input.comment && input.comment.trim()) body.comment = input.comment.trim()
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/${encodeURIComponent(crId)}/emergency-lead`,
    body,
  )
}

/** 紧急 CR 24h 复盘登记（既有 POST .../post-review；actor_role 由后端固定 fde，不传；evidence_refs 为 string[]）。 */
export async function recordChangeRequestPostReview(
  id: string,
  crId: string,
  input: PostReviewInput,
): Promise<ChangeRequestResponse> {
  const body: Record<string, unknown> = {
    summary: input.summary,
    evidence_refs: input.evidence_refs,
  }
  return postJson<ChangeRequestResponse>(
    `/api/fde/engagements/${encodeURIComponent(id)}/change-requests/${encodeURIComponent(crId)}/post-review`,
    body,
  )
}

// ---------------------------------------------------------------- TASK-117：Template Catalog（只读）

/** 模板目录列表（只读；过滤只用白名单 query：level/owner/customer/eligible_only）。 */
export async function listTemplates(filters?: TemplateFilters): Promise<TemplateCatalogItem[]> {
  const params = new URLSearchParams()
  if (filters?.level && filters.level.trim()) params.set('level', filters.level.trim())
  if (filters?.owner && filters.owner.trim()) params.set('owner', filters.owner.trim())
  if (filters?.customer && filters.customer.trim()) params.set('customer', filters.customer.trim())
  if (filters?.eligible_only) params.set('eligible_only', '1')
  const qs = params.toString()
  const payload = await getJson<TemplatesResponse>(`/api/fde/templates${qs ? `?${qs}` : ''}`)
  return payload.items ?? []
}

/** 单模板版本详情（只读；template_id / version 均 encodeURIComponent，不拼文件路径）。 */
export async function getTemplate(
  templateId: string,
  version: string,
): Promise<TemplateDetailResponse> {
  return getJson<TemplateDetailResponse>(
    `/api/fde/templates/${encodeURIComponent(templateId)}/${encodeURIComponent(version)}`,
  )
}

// v3.6.0：领域 API 子模块 Facade 零破坏重导出（认证、Core CRUD、Admin 6 接口、CR 与只读模板目录保留在本文件）
export * from './api/workflows'
export * from './api/plugins'
export * from './api/receipts'
export * from './api/ops'
