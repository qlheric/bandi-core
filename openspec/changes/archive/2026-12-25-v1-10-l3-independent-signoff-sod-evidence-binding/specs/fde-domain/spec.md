## ADDED Requirements

### Requirement: SoD and Evidence-Hash-Bound L3 Independent Acceptance Signoff
The system MUST provide an explicit, fail-closed L3 independent review signoff mechanism (`record_l3_acceptance`, HTTP `POST /api/fde/engagements/{eid}/l3-acceptance`, and CLI `fde l3-accept`) that enforces separation of duties, evidence SHA-256 binding, honest `dba_reviewed` tracking, and event-ledger cross-verification without ever auto-approving L3.

#### Scenario: Track differentiation and honest DBA disclosure
- **WHEN** an independent reviewer signs off a `db_replay` engagement
- **THEN** `reviewer_role` MUST be `independent_dba` and `dba_reviewed` is recorded as `true`
- **WHEN** an independent reviewer signs off a `domain_replay` (non-database) engagement
- **THEN** `reviewer_role` MUST be in `independent_qa`, `independent_architect`, or `independent_domain_reviewer`, `l3_acceptance` becomes `true`, and `dba_reviewed` MUST remain honestly `false`

#### Scenario: Separation of duties, evidence hash binding, and anti-tamper read verification
- **WHEN** `reviewer` matches `submitted_by` or `approved_by` (after NFKC and local-part normalization), or `approved_by` lacks `fde_lead`/`tenant_admin` role, or the engagement is `draft`, or ARD is unlocked, or `sanitization_verified` is not `true`, or `replay_evidence_id` is missing/invalidated/mismatched with `replay_evidence_sha256`
- **THEN** signoff MUST be rejected fail-closed with zero state mutation
- **WHEN** a recorded `l3-acceptance.json` is later tampered on disk without a matching `events.jsonl` `signoff.recorded` (`scope="deliverable"`) entry, or its bound Evidence is invalidated
- **THEN** `derive_realism_ladder` MUST revoke `l3_acceptance` back to `false` fail-closed
