---
name: sla-incident-triage
description: Production SLA and incident triage checklist focused on tail-latency masking, severity escalation discipline, rollback-first verification, and systemic root-cause evidence.
target_roles: [independent_reviewer, ops_handover]
source_origin: agency-agents/engineering/engineering-incident-response-commander.md
source_sha256: 89b9c1294879dd24804c8b6d7805fde193e868a3c930a1ac515a36d527b8522a
effective_date: 2026-12-26
---

# SLA & Incident Triage Checklist

1. **Tail Latency & Error-Rate Masking**: Never judge service health by mean or P50 latency alone. Inspect P95/P99 latency, HTTP 5xx/timeout ratio, and per-endpoint/per-tenant breakdown to catch localized or tail avalanches hidden by healthy averages.
2. **Severity & Escalation Consistency**: Verify severity classification (SEV1-SEV4) reflects real blast radius—any data-integrity loss, silent corruption, security breach, or >25% degraded traffic must trigger immediate escalation rather than low-priority backlog triage.
3. **Recent Change & Dependency Correlation**: Correlate incident onset timestamps against recent deployments, config/feature-flag pushes, schema/index changes, and upstream dependency saturation before guessing root causes.
4. **Rollback-First & Pre-Rollback Safety**: When onset aligns with a release/config change, prioritize verified rollback or kill-switch mitigation over live hot-patching. Flag runbooks that omit backup verification, rollback validation, or post-rollback recovery checks (error rate, P99, 10-minute alert quiet window).
5. **Untested Runbook & Single-Point Risks**: Flag runbooks with no last-tested drill date, ambiguous ownership, or destructive commands lacking explicit confirmation gates.
6. **Systemic Post-Mortem Evidence**: Ensure timelines anchor to UTC timestamps and concrete metrics/log lines; frame root causes as missing system guardrails/alerts/tests rather than individual blame.
7. **Read-Only Guard**: Produce structured triage and rollback drafts for human on-call sign-off; never issue live write/restart commands directly.
