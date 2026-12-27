import { postJson } from '../api'

// ---------------------------------------------------------------- v1.8.0：双视角配置、外部只读回执与供应商准入治理

export async function saveOperatingProfile(
  id: string,
  input: {
    operating_mode: 'delivery' | 'buyer_governance' | 'hybrid'
    compliance_profile: 'standard' | 'alcoa_plus' | 'finance_strict'
    vendor_gate_required: boolean
    note?: string
  },
): Promise<{ operating_profile: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/operating-profile`, input)
}

export async function registerVendorBenchmark(
  id: string,
  input: {
    benchmark_id: string
    scenario: string
    split: 'dev' | 'blind'
    dataset_sha256: string
    manifest_sha256: string
    task_count: number
    note?: string
  },
): Promise<{ benchmark: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/vendor-benchmarks`, input)
}

export async function importExternalReceipt(
  id: string,
  input: {
    receipt_kind: 'data_quality' | 'vendor_eval' | 'tool_run'
    receipt_json: string
    source_id?: string
    candidate_id?: string
    benchmark_id?: string
    run_scope?: string
    producer?: string
  },
): Promise<{ receipt: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/external-receipts`, input)
}

export async function createVendorSubmission(
  id: string,
  input: {
    submission_id: string
    vendor_id: string
    vendor_name: string
    candidate_id: string
    artifact_sha256: string
    benchmark_id: string
    artifact_label?: string
  },
): Promise<{ submission: Record<string, unknown> }> {
  return postJson(`/api/fde/engagements/${encodeURIComponent(id)}/vendor-submissions`, input)
}

export async function bindVendorSubmissionReceipt(
  id: string,
  submissionId: string,
  receiptSha256: string,
): Promise<{ submission: Record<string, unknown> }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/vendor-submissions/${encodeURIComponent(submissionId)}/bind-receipt`,
    { receipt_sha256: receiptSha256 },
  )
}

export async function adjudicateVendorSubmission(
  id: string,
  submissionId: string,
  input: {
    decision: 'admitted' | 'conditional' | 'returned'
    reason: string
    adjudicator?: string
    reviewed_by?: string
    conditions?: string[]
    return_reasons?: string[]
  },
): Promise<{ submission: Record<string, unknown> }> {
  return postJson(
    `/api/fde/engagements/${encodeURIComponent(id)}/vendor-submissions/${encodeURIComponent(submissionId)}/adjudicate`,
    input,
  )
}
