---
name: dirty-data-remediation
description: Deterministic data-remediation audit checklist enforcing row reconciliation, quarantine over silent corruption, primary-key identity safety, and zero PII egress.
target_roles: [discovery_ard, builder, independent_reviewer]
source_origin: agency-agents/engineering/engineering-ai-data-remediation-engineer.md
source_sha256: 5aa193052f15283493eeb9749bc346d09c02407f26760fe0d08f8bd9242ede79
effective_date: 2026-12-26
---

# Dirty Data Remediation Checklist

1. **Row Reconciliation Invariant**: Every cleaning or ETL batch must preserve `Source_Rows == Success_Rows + Quarantine_Rows`. Flag any silent row drop, filter without quarantine logging, or uncounted fallback.
2. **Null & Coercion Safety**: Never silently coerce `NULL`/missing/malformed numeric or date fields into `0`, empty string, or today's date in regulated tables. Flag implicit coercion that masks missing business data.
3. **Cross-Column & Temporal Consistency**: Verify logical invariants across columns (e.g. `end_time >= start_time`, `net_amount <= gross_amount`, valid status transitions). Flag pipelines that validate columns only in isolation.
4. **Identity & Deduplication Guard**: Never merge or deduplicate records solely by fuzzy text similarity; require primary-key or deterministic composite-key verification to prevent false-positive merges of distinct entities.
5. **Logic-Not-Manual-Edits & Unsafe Eval Ban**: Remediation rules must be deterministic, versioned, and reviewable functions tested in staging before production write. Strictly reject `eval()`, `exec()`, dynamic `import`, or unsandboxed shell execution on model-generated strings.
6. **Confidence Quarantine & Audit Trail**: Low-confidence or ambiguous anomalies must route to human quarantine rather than auto-fix. Every automated fix requires an audit record (`row_key`, `old_value`, `new_value`, `rule_id`, `timestamp`).
7. **Evidence Discipline**: Report exact file path, line number, column/field name, and verbatim offending snippet.
