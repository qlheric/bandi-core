---
name: sre-sla-triage
description: Read-only SRE SLA triage checklist covering P95/P99 tail-latency masking, change correlation, rollback-first verification, and post-mortem evidence.
target_roles: [independent_reviewer, ops_handover]
source_origin: bandi-core/v2/fde/sla_triage_accelerator.py
source_sha256: 89b9c1294879dd24804c8b6d7805fde193e868a3c930a1ac515a36d527b8522a
effective_date: 2026-12-26
---

# SRE SLA & Incident Triage Checklist

1. **Tail Latency Over Averages**: Inspect P95, P99, HTTP 5xx ratio, and per-tenant error slices before declaring any endpoint healthy.
2. **Change & Dependency Correlation**: Correlate onset UTC timestamps with recent deploys, config pushes, database migrations, and downstream saturation before forming hypotheses.
3. **Rollback-First Discipline**: Prioritize verified rollback or kill-switch mitigation over live hot-patching whenever onset aligns with a release change.
4. **Post-Rollback Verification**: Require explicit recovery checks across error rate, P99 latency, and a 10-minute alert quiet window before closing an incident.
5. **Read-Only Drafts Only**: Produce structured triage findings and rollback command drafts for human on-call execution; never issue live restarts or mutations.
