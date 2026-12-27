export type ReceiptKind = 'data_quality' | 'vendor_eval' | 'tool_run'

export type InjectionGuardVerdict = 'clean' | 'warn' | 'blocked_sanitized'

export interface InjectionGuardStatus {
  scans_total: number
  clean_total: number
  warn_total: number
  blocked_sanitized_total: number
  by_source: Record<string, number>
  by_engine: Record<string, number>
  edge_engine: 'rust_bandi_edge' | 'python_fallback' | string
  scan_injection_available: boolean
}

export interface RepoIntakeInjectionSummary {
  scanned_docs: number
  blocked_sanitized_docs: number
  warn_docs: number
  sanitized_elements: number
  flagged_refs: Array<{ ref: string; verdict: InjectionGuardVerdict | string }>
}
