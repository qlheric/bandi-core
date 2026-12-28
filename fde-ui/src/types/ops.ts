import type { InjectionGuardStatus, InjectionGuardVerdict } from './receipts'

export interface SystemSecurityStatus {
  sso: {
    mode: 'disabled' | 'oidc_hs256' | 'trusted_proxy' | string
    configured: boolean
    issuer: string
    audience: string
  }
  secret_provider: {
    provider: string
    vault_configured: boolean
    vault_addr_host: string
  }
  token_source: 'env' | 'secret_file' | 'local_file' | string
  contract_schema: {
    version: string
    present: boolean
    sha256_prefix: string
  }
  actor: {
    operator_id: string
    role: string
    auth_kind: string
    engagement_scopes: string[]
  }
}

export interface SystemBackupDrillResponse {
  backup: {
    filename: string
    file_count: number
    bundle_sha256: string
    bytes: number
    format_version?: number
    storage_backend?: string
    table_counts?: Record<string, number>
  }
  drill: {
    drill_passed: boolean
    restored_engagements: string[]
    corrupt_items: Array<{ engagement_id: string; item: string; error: string }>
    format_version?: number
    storage_backend?: string
    table_counts?: Record<string, number>
  }
}

export interface PatrolRunRecord {
  schema_version?: string
  patrol_id: string
  engagement_id?: string
  suite_name?: string
  eval_run_id: string
  artifact_sha256: string
  verdict?: string
  pass_rate: number
  min_pass_rate?: number
  regression_detected?: boolean
  drift_reasons: string[]
  status: 'healthy' | 'alert'
  alert_sent?: boolean
  actor?: string
  recorded_at?: string
}

export interface PatrolSummary {
  configured: boolean
  enabled: boolean
  status: 'none' | 'ready' | 'healthy' | 'alert' | 'corrupt'
  schedule: string
  suite_name: string
  min_pass_rate?: number
  run_count: number
  alert_active: boolean
  latest_run: PatrolRunRecord | null
  runs: PatrolRunRecord[]
  error?: string
}

export interface PortfolioAttentionItem {
  severity: 'P0' | 'P1' | 'P2' | string
  engagement_id: string
  customer: string
  code: string
  reason: string
  recommended_action: string
}

export interface PortfolioSummary {
  schema_version: string
  generated_at: string
  scoped: boolean
  total_engagements: number
  healthy_engagements: number
  corrupt_count: number
  corrupt_engagements: Array<{ engagement_id: string; error: string }>
  ac_coverage_ratio: number
  ac_covered_total: number
  ac_total: number
  by_phase: Record<string, number>
  by_data_level: Record<string, number>
  by_realism_level: Record<string, number>
  gates_health: {
    client_approved_count: number
    release_ready_count: number
    operate_ready_count: number
  }
  risk_counters: {
    eval_regression_count: number
    patrol_alert_count: number
    quota_renegotiation_count: number
    emergency_overdue_count: number
    stale_evidence_engagements: number
    ard_ahead_of_published_count: number
    drift_review_count: number
  }
  l3_real_acceptance_count: number
  attention_count: number
  attention_queue: PortfolioAttentionItem[]
}

export interface PortfolioPatrolResult {
  executed_count: number
  healthy_count: number
  alert_count: number
  skipped_count: number
  error_count: number
  runs: PatrolRunRecord[]
}

export interface PreflightCheckItem {
  name: string
  status: 'pass' | 'warn' | 'fail' | string
  detail: string
  remediation: string
}

export interface SystemPreflightReport {
  schema_version: string
  contract_version: string
  checked_at: string
  strict_privatization: boolean
  engagement_id: string
  ready: boolean
  summary: {
    total: number
    pass: number
    warn: number
    fail: number
  }
  l3_real_acceptance_count: number
  checks: PreflightCheckItem[]
}

export type GovernanceTierMode = 'solo_fast' | 'enterprise_strict'

export interface GovernanceIronGuardrail {
  id: string
  label: string
  enforced: boolean
  immutable: boolean
}

export interface GovernanceTierView {
  schema_version: string
  engagement_id: string
  mode: GovernanceTierMode
  label: string
  tagline: string
  persisted: boolean
  updated_at: string
  updated_by: string
  note: string
  iron_guardrails: GovernanceIronGuardrail[]
  recommended_workflow_steps: string[]
  relaxable_ceremonies: Record<string, boolean>
}

export interface EdgeSystemStatus {
  edge: {
    available: boolean
    engine: 'rust_bandi_edge' | 'python_fallback' | string
    version: string
    binary_present: boolean
    binary_name?: string
    zero_external_crates: boolean
    capabilities: string[]
  }
  wasm_sandbox?: {
    available: boolean
    engine: string
    bandi_edge_version: string
    guarantees: {
      zero_imports: boolean
      zero_fs: boolean
      zero_network: boolean
      fuel_metered: boolean
      max_memory_mib: number
      max_fuel_instructions: number
    }
  }
  docling: {
    sidecar_configured: boolean
    sidecar_private_network: boolean
    fallback_available: boolean
    supported_extensions: string[]
    license_target: string
  }
}

export interface HaDomainEntry {
  domain_id: string
  module: string
  namespace: string
  kind: 'json_doc' | 'jsonl_stream' | 'raw_bytes' | 'blob_offload' | string
  scope: 'engagement' | 'global' | string
  blob_offload: boolean
}

export interface HaDomainCoverageReport {
  schema_version: string
  total_persistent_domains: number
  ha_wired_domains: number
  coverage_percent: number
  remaining_local_only_domains: string[]
  blob_offloaded_domains: string[]
  storage_backend: string
  blob_backend: string
  zero_shared_disk_ready: boolean
  zero_shared_disk_note: string
  domains?: HaDomainEntry[]
}

export interface EventBrokerStatus {
  mode: 'local_memory' | 'pg_listen' | 'adaptive_poller_fallback' | string
  channel: string
  pg_enabled: boolean
  active_subscribers: number
  local_publishes: number
  pg_notifications_received: number
  fallback_activations: number
  reconnects: number
  last_error: string
}

export interface DistributedWorkerStatus {
  enabled: boolean
  env_flag_enabled: boolean
  ha_backend_active: boolean
  mode: 'skip_locked_distributed' | 'ha_local_pool' | 'local_thread_pool' | string
  max_workers: number
  worker_id: string
  poller_running: boolean
  poller_inflight: number
  local_inflight: number
  queued_jobs: number
  running_jobs: number
  token_stream?: {
    active_runs: number
    buffered_chunks: number
  }
}

export interface HaSystemStatus {
  storage: {
    active_backend: 'file' | 'postgres' | string
    ha_mode: string
    schema_version?: string
    active_active_wiring?: string
    supports_multi_replica_console: boolean
    supports_multi_replica_portal: boolean
    postgres: {
      configured: boolean
      host: string
      port: number
      database: string
      sslmode: string
    }
    pg_pool?: {
      pooled: boolean
      dialect: string
      min_size: number
      max_size: number
      pool_size: number
      pool_available: number
      requests_waiting: number
      requests_num: number
      pool_timeouts: number
      statement_timeout_ms: number
    } | null
    ha_domain_coverage?: HaDomainCoverageReport | null
  }
  ha_domain_coverage?: HaDomainCoverageReport | null
  event_broker?: EventBrokerStatus | null
  distributed_worker?: DistributedWorkerStatus | null
  injection_guard?: InjectionGuardStatus | null
  wasm_sandbox: NonNullable<EdgeSystemStatus['wasm_sandbox']>
  edge_doctor?: {
    ok: boolean
    engine: string
    summary: {
      passed: number
      warned: number
      failed: number
      total: number
    }
    checks: Array<{
      id: string
      status: string
      message: string
    }>
  }
}

export interface DocumentIntakeResponse {
  document: {
    ok: boolean
    parser_backend: 'docling_mit' | 'stdlib_fallback' | string
    filename: string
    extension: string
    bytes: number
    source_sha256: string
    output_sha256: string
    sections_count: number
    chunks_count: number
    chunks: Array<{
      chunk_id: string
      heading: string
      chars: number
      sha256: string
      excerpt: string
    }>
    markdown_preview: string
    pii_scrubbed: boolean
    pii_detected_kinds: string[]
    injection_guard?: {
      verdict: InjectionGuardVerdict | string
      high_count: number
      medium_count: number
      sanitized_elements: number
      engine: string
    }
  }
  applied_to_ledger: boolean
  raw_source: Record<string, unknown> | null
}

export interface McpInvocationRecord {
  ts: string
  transport: string
  operator_id: string
  role: string
  auth_kind: string
  session_prefix: string
  engagement_id: string
  tool_name: string
  status: string
  error_code: string
  duration_ms: number
  capture_content_policy: string
}

export interface McpProposalRecord {
  proposal_id: string
  engagement_id: string
  action_type: string
  summary: string
  status: string
  mutated_delivery_state: boolean
  requested_by: string
  operator_id: string
  role: string
  created_at: string
  review_route: string
  version?: number
  decided_by?: string
  decided_role?: string
  decided_at?: string
  decision_note?: string
  decision_event_id?: string
}

export interface McpProposalDecideResponse {
  proposal: McpProposalRecord
}

export interface TrailReviewRecord {
  schema_version: string
  review_id: string
  engagement_id: string
  signature_meaning: 'review' | 'qa_release' | string
  signature_meaning_label?: string
  event_seq_from: number
  event_seq_to: number
  events_total_at_review: number
  event_head_hash: string
  chain_verified: boolean
  mcp_invocations_count?: number
  mcp_proposals_decided_count?: number
  reviewer_actor?: string
  reviewer_role: string
  reviewer_display_name: string
  note: string
  reviewed_at: string
  event_id: string
  regulatory_certification: boolean
}

export interface TrailReviewsResponse {
  engagement_id: string
  reviews: TrailReviewRecord[]
  count: number
  regulatory_certification: boolean
}

export interface TrailReviewCreateResponse {
  review: TrailReviewRecord
}

export interface A2aAgentCard {
  schemaVersion: string
  protocolVersion: string
  name: string
  description: string
  url?: string
  version: string
  capabilities: {
    streaming?: boolean
    pushNotifications?: boolean
    stateTransitionHistory?: boolean
    readOnlyTaskProjection?: boolean
  }
  skills: Array<{
    id: string
    name: string
    description: string
    tags?: string[]
  }>
  honestBoundaries?: {
    mutatesCoreDeliveryState: boolean
    regulatoryCertification: boolean
    secondStateMachine: boolean
  }
}

export interface A2aTaskProjection {
  schemaVersion: string
  id: string
  contextId: string
  runId: string
  acId?: string
  status: {
    state: string
    sourceWorkerStatus: string
    timestamp: string
    requiresHumanReview: boolean
  }
  readOnlyProjection: boolean
}

export interface McpProtectedResourceMeta {
  resource: string
  authorization_servers: string[]
  bearer_methods_supported: string[]
  scopes_supported: string[]
  resource_name: string
  bandi_readonly_only: boolean
  stateless_core?: boolean
  elicitation_supported?: boolean
  mcp_protocol_version: string
  supported_protocol_versions?: string[]
}

export interface McpInvocationsResponse {
  schema_version: string
  capture_content: string
  invocations: McpInvocationRecord[]
  count: number
  proposals?: McpProposalRecord[]
  proposals_count?: number
  protected_resource?: McpProtectedResourceMeta
}

export interface SupportBundleResponse {
  filename: string
  support_bundle: {
    ok: boolean
    schema_version: string
    engine: string
    doctor_ok: boolean
    file_count: number
    logs_collected: number
    redacted_lines: number
    bundle_sha256: string
    signed?: boolean
    hmac_alg?: string
    bundle_hmac_sha256?: string
    zip_bytes: number
  }
  content_base64: string
}

export interface ArchiveVerifyResponse {
  filename: string
  kind: 'backup' | 'airgap' | 'compliance_pack' | 'invalid_zip' | string
  verification: {
    ok: boolean
    valid?: boolean
    engine?: string
    code?: string
    error?: string
    format_version?: number
    schema_version?: string
    storage_backend?: string
    file_count?: number
    bundle_sha256?: string
    kv_rows_verified?: number
    events_verified?: number
    engagements_verified?: number
    corrupt_items?: Array<{ engagement_id: string; item: string; error: string }>
  }
}

export interface SystemIndexStatusResponse {
  index: {
    backend?: string
    present?: boolean
    fresh?: boolean
    engagement_count?: number
    db_path?: string
    rebuilt_at?: string
    [key: string]: unknown
  }
}
