import { buildJsonAuthHeaders, errorFromResponse, fetchAuthedResponse, getJson, postJson } from '../api'
import type {
  AcAiReview,
  AcPatchDetail,
  AcWorkerJob,
  AcWorkerJobEventsResponse,
  AcWorkerRun,
  AdoptionPlan,
  AllowedWorkspacesResponse,
  ArchaeologyResult,
  DataLevel,
  DataOpportunityMap,
  DataOpportunitySource,
  DecidePocContractInput,
  DockerRunnerKind,
  DocumentIntakeResponse,
  Evidence,
  FieldDiscoveryReport,
  GoldenEvalCase,
  GoldenSourceType,
  OperateConfig,
  PatchHandoffDownloadResult,
  PocContract,
  PostLaunchReview,
  PrototypeSafePreview,
  RecordShadowRunInput,
  RepoIntakeResult,
  SavePocContractInput,
  ScorecardDimensionEntry,
  ScorecardDimensionKey,
  ScorecardRecord,
  ShadowDiffReport,
  ShadowRunRecord,
} from '../types'

export async function savePocContract(
  id: string,
  input: SavePocContractInput,
): Promise<{ poc_contract: PocContract }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/poc-contract`, input)
}

export async function decidePocContract(
  id: string,
  input: DecidePocContractInput,
): Promise<{ poc_contract: PocContract }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/poc-contract/decide`, input)
}

export async function recordShadowRun(
  id: string,
  input: RecordShadowRunInput,
): Promise<{ shadow_run: ShadowRunRecord }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/shadow-runs`, input)
}

export async function setLegalHold(
  id: string,
  input: { enabled: boolean; reason: string; actor?: string },
): Promise<{
  legal_hold: { engagement_id: string; enabled: boolean; reason: string; updated_at: string }
}> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/legal-hold`, input)
}

export async function extractPatternTemplate(
  id: string,
  input: { template_id: string; name: string; owner: string; version?: string },
): Promise<{ template: Record<string, unknown>; saved: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/extract-template`, input)
}

export async function saveDataOpportunityMap(
  id: string,
  input: { sources: DataOpportunitySource[]; summary?: string },
): Promise<{ data_opportunity: DataOpportunityMap }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/data-opportunity`, input)
}

export async function saveScorecard(
  id: string,
  input: {
    dimensions: Record<ScorecardDimensionKey, ScorecardDimensionEntry>
    goodhart_guardrails: string[]
    adoption_plan: AdoptionPlan
    operate_config: OperateConfig
  },
): Promise<{ scorecard: ScorecardRecord }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/scorecard`, input)
}

export async function recordPostLaunchReview(
  id: string,
  input: {
    review_id: string
    window: '30d' | '60d' | '90d'
    actual_adoption_rate: number
    value_summary: string
    regression_passed: boolean
    drift_detected: boolean
    incidents?: { p0: number; p1: number; p2: number; p3: number }
    decision: 'continue' | 'tune' | 'rollback'
  },
): Promise<{ review: PostLaunchReview }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/post-launch-review`, input)
}

export async function promoteTaskToEvidence(
  id: string,
  taskId: string,
  acIds?: string[],
): Promise<{ evidence: Evidence }> {
  const body: Record<string, unknown> = {}
  if (acIds && acIds.length > 0) body.ac_ids = acIds
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/tasks/${encodeURIComponent(taskId)}/promote`,
    body,
  )
}

export async function listAllowedWorkspaces(
  engagementId?: string,
): Promise<AllowedWorkspacesResponse> {
  const params = new URLSearchParams()
  if (engagementId && engagementId.trim()) {
    params.set('engagement_id', engagementId.trim())
  }
  const qs = params.toString()
  return getJson<AllowedWorkspacesResponse>(`/api/fde/allowed-workspaces${qs ? `?${qs}` : ''}`)
}

export async function intakeRepo(
  id: string,
  input: { repo_path: string; apply?: boolean; max_files?: number },
): Promise<{ intake_result: RepoIntakeResult }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/intake-repo`, input)
}

export async function addContextFact(
  id: string,
  input: { category: string; statement: string; source_refs?: string[]; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/facts`, input)
}

export async function reviseContextFact(
  id: string,
  factId: string,
  input: { new_statement: string; reason: string; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/facts/${encodeURIComponent(factId)}/revise`,
    input,
  )
}

export async function addContextAssumption(
  id: string,
  input: { statement: string; verification_plan?: string; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/assumptions`, input)
}

export async function resolveContextAssumption(
  id: string,
  assumptionId: string,
  input: { action: 'promote' | 'refute'; note?: string },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/assumptions/${encodeURIComponent(assumptionId)}/resolve`,
    input,
  )
}

export async function addContextQuestion(
  id: string,
  input: { question: string; owner?: string; severity?: 'normal' | 'high'; linked_ac_ids?: string[] },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/questions`, input)
}

export async function resolveContextQuestion(
  id: string,
  questionId: string,
  input: { resolution: string; promote_to_fact?: boolean; record_confirmed?: boolean },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/questions/${encodeURIComponent(questionId)}/resolve`,
    input,
  )
}

export async function addContextConfirmed(
  id: string,
  input: {
    title: string
    decision: string
    scope_impact?: string
    confirmed_by?: string
    linked_ac_ids?: string[]
  },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/confirmed`, input)
}

export async function addContextInterface(
  id: string,
  input: {
    system_name: string
    interface_ref: string
    protocol: string
    access_mode: 'read_only' | 'write_action'
    data_level: DataLevel
    approval_policy?: string
    notes?: string
  },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/interfaces`, input)
}

export async function addContextPrototype(
  id: string,
  input: { title: string; artifact_ref: string; artifact_sha256?: string; notes?: string },
): Promise<Record<string, unknown>> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/prototypes`, input)
}

export async function addContextPrototypeFeedback(
  id: string,
  prototypeId: string,
  input: {
    reviewer: string
    summary: string
    decision_impact?: string
    promote_to_confirmed?: boolean
  },
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/prototypes/${encodeURIComponent(prototypeId)}/feedback`,
    input,
  )
}

export async function clearContextImpactAlert(
  id: string,
  alertId: string,
  note: string,
): Promise<Record<string, unknown>> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/impacts/${encodeURIComponent(alertId)}/clear`,
    { note },
  )
}

export async function getAcContextPreview(
  id: string,
  acId: string,
): Promise<{
  context_preview: { context_sha256: string; prompt: string; bundle: Record<string, unknown> }
}> {
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/context-preview?ac_id=${encodeURIComponent(acId)}`,
  )
}

export async function reviewAcRun(
  id: string,
  runId: string,
  input: {
    decision: 'approved' | 'rejected'
    review_note: string
    reviewer_actor?: string
    reviewer_agent_id?: string
    new_open_questions?: string[]
  },
): Promise<{ ac_run: AcWorkerRun; synced_questions: number }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/review`,
    input,
  )
}

export async function promoteAcRunToEvidence(
  id: string,
  runId: string,
  input?: { evidence_id?: string; kind?: string },
): Promise<{ ac_run: AcWorkerRun; evidence: Evidence }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/promote`,
    input ?? {},
  )
}

/** v4.4：通过内部受控 API 直接导入外部强 Agent 生成的补丁文本进入沙箱验真（不直接改写原工作区）。 */
export async function dispatchAcPatchImport(
  id: string,
  input: {
    ac_id: string
    workspace: string
    raw_patch_text: string
    instruction?: string
    run_docker_tests?: boolean
    docker_runner?: DockerRunnerKind
    docker_test_targets?: string[]
  },
): Promise<{ ac_run: AcWorkerRun }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/dispatch`, {
    ...input,
    mode: 'local_patch_proposal',
  })
}

/** v4.4：查询主动式交付状态机只读下一步计划（与 `bandi next --json` 同构）。 */
export async function getHarnessNext(
  id: string,
  workspace = '',
): Promise<{ next: Record<string, unknown> }> {
  const qs = workspace.trim() ? `?workspace=${encodeURIComponent(workspace.trim())}` : ''
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/next${qs}`)
}

export async function startAcJob(
  id: string,
  input: {
    ac_id: string
    mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'local_patch_proposal' | 'external_cli_receipt'
    fde_role?: string
    instruction?: string
    workspace?: string
    search_query?: string
    pinned_agent_id?: string
    external_receipt?: Record<string, unknown>
    auto_ai_review?: boolean
    enable_mcp_readonly_tools?: boolean
    stream_tokens?: boolean
    run_docker_tests?: boolean
    docker_runner?: DockerRunnerKind
    docker_test_targets?: string[]
    max_repair_rounds?: number
  },
): Promise<{ job: AcWorkerJob; run_id: string }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs`, input)
}

export async function getAcRunPatch(
  id: string,
  runId: string,
): Promise<{ patch: AcPatchDetail }> {
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/patch`,
  )
}

function parseSafeFilenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback
  const match = header.match(/filename\*?=(?:UTF-8''|"([^"]+)"|([^;\s]+))/i)
  const raw = (match?.[1] || match?.[2] || '').trim()
  if (!raw) return fallback
  const base = raw.split(/[\\/]/).pop() || ''
  const cleaned = base.replace(/[^\w.-]/g, '')
  return cleaned && cleaned.endsWith('.zip') ? cleaned : fallback
}

/** v4.2.0：SoD 门控流式下载离线可回滚补丁交接包 ZIP（带 60s 超时、401 统一重试、Content-Disposition 对齐与 JSON Base64 兼容）。 */
export async function downloadPatchHandoffPackZip(
  id: string,
  runId: string,
): Promise<PatchHandoffDownloadResult> {
  const res = await fetchAuthedResponse(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/patch/handoff-pack?format=binary`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/zip, application/json',
      },
      body: '{}',
    },
    60_000,
  )
  const ctype = (res.headers.get('content-type') || '').toLowerCase()
  const fallbackName = `bandi-patch-handoff-${id}-${runId}.zip`
  let blob: Blob
  let filename = parseSafeFilenameFromDisposition(res.headers.get('content-disposition'), fallbackName)
  let zipSha = ''
  let patchSha = ''
  let transport: 'binary_stream' | 'json_base64' = 'binary_stream'

  if (ctype.includes('application/zip') || ctype.includes('application/octet-stream')) {
    blob = await res.blob()
    zipSha = res.headers.get('x-bandi-zip-sha256') || ''
    patchSha = res.headers.get('x-bandi-patch-sha256') || ''
  } else {
    transport = 'json_base64'
    const payload = (await res.json()) as {
      handoff_pack?: {
        filename?: string
        zip_sha256?: string
        patch_sha256?: string
        zip_base64?: string
      }
    }
    const pack = payload.handoff_pack
    if (!pack || !pack.zip_base64) {
      throw new Error('服务端未返回有效的补丁交接包载荷')
    }
    filename = parseSafeFilenameFromDisposition(`filename="${pack.filename || ''}"`, fallbackName)
    zipSha = pack.zip_sha256 || ''
    patchSha = pack.patch_sha256 || ''
    const binary = window.atob(pack.zip_base64)
    const bytes = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i)
    }
    blob = new Blob([bytes], { type: 'application/zip' })
  }

  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  return { filename, bytes: blob.size, zip_sha256: zipSha, patch_sha256: patchSha, transport }
}

export interface AcBatchDispatchResponse {
  batch_id: string
  engagement_id: string
  count: number
  layers: string[][]
  jobs: AcWorkerJob[]
  run_ids: string[]
  pending_ac_ids: string[]
}

export async function startAcBatchJobs(
  id: string,
  input: {
    ac_ids?: string[]
    depends_on?: Record<string, string[]>
    mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'local_patch_proposal'
    fde_role?: string
    instruction?: string
    workspace?: string
    search_query?: string
    pinned_agent_id?: string
    auto_ai_review?: boolean
    max_steps?: number
    max_concurrency?: number
    enable_mcp_readonly_tools?: boolean
    stream_tokens?: boolean
    run_docker_tests?: boolean
    docker_runner?: DockerRunnerKind
    docker_test_targets?: string[]
    max_repair_rounds?: number
  },
): Promise<AcBatchDispatchResponse> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/batch`, input)
}

export async function listAcJobs(id: string): Promise<{ jobs: AcWorkerJob[] }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs`)
}

export async function pollAcJobEvents(
  id: string,
  runId: string,
  opts?: { after_seq?: number; wait_ms?: number; signal?: AbortSignal },
): Promise<AcWorkerJobEventsResponse> {
  const params = new URLSearchParams()
  if (opts?.after_seq !== undefined) params.set('after_seq', String(opts.after_seq))
  if (opts?.wait_ms !== undefined) params.set('wait_ms', String(opts.wait_ms))
  const qs = params.toString()
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs/${encodeURIComponent(runId)}/events${qs ? `?${qs}` : ''}`,
    opts?.signal,
  )
}

export async function cancelAcJob(
  id: string,
  runId: string,
): Promise<{ job: AcWorkerJob; idempotent: boolean }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/jobs/${encodeURIComponent(runId)}/cancel`,
    {},
  )
}

export async function runAcAiReview(
  id: string,
  runId: string,
  input?: { reviewer_agent_id?: string },
): Promise<{ ac_run: AcWorkerRun; ai_review: AcAiReview }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/ai-review`,
    input ?? {},
  )
}

export async function runRepoArchaeology(
  id: string,
  input: { repo_path: string; apply?: boolean; generate_ard_draft?: boolean; max_files?: number },
): Promise<{ archaeology: ArchaeologyResult }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/archaeology`, input)
}

export async function getPrototypeSafePreview(
  id: string,
  prototypeId: string,
): Promise<{ preview: PrototypeSafePreview }> {
  return getJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/context-ledger/prototypes/${encodeURIComponent(prototypeId)}/preview`,
  )
}

export async function downloadHandoverBundleZip(
  id: string,
  includeInternal = false,
): Promise<{ filename: string; bytes: number }> {
  const headers = buildJsonAuthHeaders()
  const res = await fetch(
    `/api/fde/engagements/${encodeURIComponent(id)}/handover-bundle/download`,
    {
      method: 'POST',
      credentials: 'same-origin',
      headers,
      body: JSON.stringify({ include_internal: includeInternal }),
    },
  )
  if (!res.ok) {
    throw await errorFromResponse(res)
  }
  const blob = await res.blob()
  const filename = `bandi-handover-${id}.zip`
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
  return { filename, bytes: blob.size }
}

export async function recordL3Acceptance(
  id: string,
  input: {
    review_track: 'domain_replay' | 'dba_readiness'
    replay_evidence_id: string
    replay_evidence_sha256: string
    replay_dataset_sha256: string
    submitted_by: string
    reviewer: string
    reviewer_role: string
    notes?: string
  },
): Promise<{ l3_acceptance: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/l3-acceptance`, input)
}

export async function renegotiateChangeQuota(
  id: string,
  input: {
    new_max_free_changes: number
    approved_by_client: string
    sow_amendment_ref: string
    reason: string
  },
): Promise<{ change_quota: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/change-quota/renegotiate`, input)
}

export interface CopilotCitation {
  kind: string
  ref: string
  detail: string
}

export interface CopilotSuggestedAction {
  action_id: string
  label: string
  target_view: 'overview' | 'ard' | 'evidence' | 'admin'
  reason: string
  requires_human_confirm: boolean
  drawer?: 'readonly_tools' | 'quick_wizard' | ''
}

export interface CopilotQuickPrompt {
  id: string
  label: string
  question: string
}

export interface CopilotAnswer {
  schema_version: string
  engagement_id: string
  engine: string
  llm_required: boolean
  data_level: string
  intent: string
  write_action_blocked: boolean
  question_scrubbed: string
  answer: string
  citations: CopilotCitation[]
  suggested_actions: CopilotSuggestedAction[]
  quick_prompts: CopilotQuickPrompt[]
  actor: string
  answered_at: string
}

export interface PortfolioCopilotAnswer {
  schema_version: string
  scope: string
  engine: string
  llm_required: boolean
  intent: string
  write_action_blocked: boolean
  projects_count: number
  question_scrubbed: string
  answer: string
  citations: CopilotCitation[]
  suggested_actions: Array<{
    action_id: string
    label: string
    engagement_id?: string
    target_view?: 'overview' | 'ard' | 'evidence' | 'admin'
    reason: string
    requires_human_confirm: boolean
  }>
  actor: string
  answered_at: string
}

export async function askFdeCopilot(
  id: string,
  question: string,
): Promise<{ copilot: CopilotAnswer }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/copilot/ask`, { question })
}

export async function askPortfolioCopilot(
  question: string,
  options?: { use_local_llm?: boolean },
): Promise<{ copilot: PortfolioCopilotAnswer }> {
  return postJson('/api/fde/portfolio/copilot/ask', {
    question,
    use_local_llm: Boolean(options?.use_local_llm),
  })
}

export async function intakeDocument(
  id: string,
  input: {
    filename?: string
    content_base64?: string
    workspace_dir?: string
    rel_path?: string
    apply_to_ledger?: boolean
    title?: string
  },
): Promise<DocumentIntakeResponse> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/intake/document`, input)
}

export async function runFieldDiscovery(
  id: string,
  input: {
    workspace?: string
    apply?: boolean
    include_sqlite_schema?: boolean
    max_files?: number
  },
): Promise<{ discovery: FieldDiscoveryReport }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/field-discovery`, input)
}

export async function listGoldenCases(
  id: string,
): Promise<{ golden_cases: GoldenEvalCase[]; count: number }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/golden-cases`)
}

export async function compileGoldenCase(
  id: string,
  input: {
    source_type: Exclude<GoldenSourceType, 'manual'>
    source_id?: string
    target_path?: string
    forbidden_text?: string
    forbidden_pattern?: string
    metric_path?: string
    max_threshold?: number
    min_threshold?: number
    title?: string
    description?: string
  },
): Promise<{ golden_case: GoldenEvalCase; idempotent: boolean }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/golden-cases/compile`, input)
}

export async function listShadowDiffs(
  id: string,
): Promise<{ shadow_diffs: ShadowDiffReport[]; count: number }> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/shadow-diffs`)
}

export async function runShadowDiff(
  id: string,
  input: {
    baseline_run_id: string
    candidate_run_id?: string
    candidate_workspace?: string
    suite_name?: string
    diff_id?: string
  },
): Promise<{ shadow_diff: ShadowDiffReport }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/shadow-diffs`, input)
}

export async function takeoverAcRunPatch(
  id: string,
  runId: string,
  input: {
    workspace: string
    raw_patch_text?: string
    patch_edits?: Array<{ path: string; search: string; replace: string; rationale?: string }>
    instruction?: string
    run_docker_tests?: boolean
    docker_runner?: string
    docker_test_targets?: string[]
  },
): Promise<{ ac_run: AcWorkerRun; parent_run_id: string; takeover_kind: string }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/patch/takeover`,
    input,
  )
}

export async function escalateAcRunPatch(
  id: string,
  runId: string,
  input: {
    workspace: string
    target_executor?: string
    pinned_agent_id?: string
    instruction?: string
    patch_strategy?: 'auto' | 'fast' | 'planned_multifile'
    run_docker_tests?: boolean
    docker_runner?: string
    docker_test_targets?: string[]
    max_repair_rounds?: number
    max_steps?: number
  },
): Promise<{ ac_run: AcWorkerRun; parent_run_id: string; takeover_kind: string }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/ac-runs/${encodeURIComponent(runId)}/patch/escalate`,
    input,
  )
}

export interface DiscoveryBriefResponse {
  discovery_brief: Record<string, unknown> | null
  version: number
  versions: number[]
  gate: { ready_for_ard: boolean; blocked_reasons: string[] } | null
}

export async function getDiscoveryBrief(id: string): Promise<DiscoveryBriefResponse> {
  return getJson(`/api/fde/engagements/${encodeURIComponent(id)}/discovery-brief`)
}

export async function saveDiscoveryBrief(
  id: string,
  input: {
    statement: string
    target_user: string
    task: string
    frequency?: string
    consequence?: string
    business_owner?: string
    real_user?: string
    data_owner?: string
    decision_maker?: string
    allowed_scope?: string
    prohibited?: string[]
    human_review?: string
    rollback?: string
    value_summary?: string
    ai_fit?: 'suitable' | 'not_suitable'
    ai_fit_reason?: string
    metric_name?: string
    metric_baseline?: string
    metric_target?: string
  },
): Promise<DiscoveryBriefResponse> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/discovery-brief`, input)
}
