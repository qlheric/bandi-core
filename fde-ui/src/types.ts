export type DataLevel = 'L1' | 'L2' | 'L3'
export type Stage = 'draft' | 'discovery' | 'design' | 'build' | 'prove' | 'go_live' | 'operate'

export interface EngagementSummary {
  tenant_id: string
  engagement_id: string
  customer: string
  title: string
  stage: Stage
  data_level: DataLevel
  latest_ard_version: number
  ac_total: number
  ac_covered: number
  packet_status: 'missing' | 'draft' | 'ready' | 'signed'
  next_action: string
}

export interface AcceptanceCriterion {
  ac_id: string
  statement: string
  verification: string
  owner: string
  covered: boolean
  evidence_ids: string[]
}

export interface Ard {
  engagement_id: string
  version: number
  problem: string
  scope: string
  non_goals: string[]
  assumptions: Array<Record<string, string>>
  acceptance: Array<Omit<AcceptanceCriterion, 'covered' | 'evidence_ids'>>
  status: 'draft' | 'locked' | 'superseded'
}

export interface Evidence {
  evidence_id: string
  engagement_id: string
  ac_ids: string[]
  kind: string
  ref: string
  sha256: string
  invalidated_by: string
  created_at: string
}

export interface GoLivePacket {
  engagement_id: string
  status: 'draft' | 'ready' | 'signed'
  evidence_ids: string[]
  signoffs: Array<Record<string, string>>
}

export interface EngagementDetail {
  engagement: {
    tenant_id: string
    engagement_id: string
    customer: string
    title: string
    stage: Stage
    data_level: DataLevel
  }
  ard: Ard | null
  acceptance: AcceptanceCriterion[]
  evidence: Evidence[]
  packet: GoLivePacket | null
}
