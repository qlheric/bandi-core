---
name: codebase-archaeology
description: Multi-session codebase drift detection checklist for silent logic mismatches, unguaranteed state-existence assumptions, unit mismatches, and doc-vs-code divergence.
target_roles: [discovery_ard, independent_reviewer]
source_origin: agency-agents/specialized/specialized-codebase-archaeologist.md
source_sha256: c1b2c22711cb6e74dd834f831d6a8b3f10c93cd462722073b01acae9d0a40700
effective_date: 2026-12-26
---

# Codebase Archaeology Drift Checklist

1. **Reversed Fallback Order**: Inspect every default/fallback chain (`or`, `??`, `.get(k, default)`, ternary) on money, status, or identity fields. Flag when default precedes real value or silently masks `0`/`null`/empty values.
2. **Double Transformation / Normalization**: Trace values across layers written in different sessions; flag double-encoding, double-escaping, or repeated unit conversion.
3. **State-Existence Assumptions Across Handlers**: For every async job, event handler, or webhook, list every external state/record it reads without creating. Require an explicit code-level guarantee (existence check, idempotent upsert, lock, or transaction); flag any implicit ordering assumption.
4. **Unit & Semantic Representation Mismatch**: Trace money, duration, percentage, and timestamp values from creation to every downstream read (e.g. cents vs yuan/dollars, ms vs s, UTC vs local, 0-1 vs 0-100). Flag arithmetic assuming a different unit even if types match.
5. **Parallel Implementations & Near-Identical Identifiers**: Locate duplicate validation, retry, auth, or formatting helpers; confirm whether they share purpose before flagging behavioral divergence. Check singular/plural or old/renamed keys (`user_id` vs `uid`, `status` vs `state`).
6. **Doc-vs-Code & Orphaned Config**: Flag config/env keys unreferenced by live code, dead code paths still documented as active, and docs contradicting actual implementation.
7. **Evidence Discipline**: Cite exact relative file path, line range, and verbatim code quote for every finding. Classify severity strictly (`critical` data/money corruption, `moderate` edge-case divergence, `cosmetic` style only); state uncertainty explicitly instead of guessing.
