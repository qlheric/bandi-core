## ADDED Requirements

### Requirement: Zero-Legacy Standalone FDE Server Runtime
The system SHALL provide a standalone HTTP runtime (`v2/fde/http_app.py` and `scripts/fde_server.py`) serving `/fde/`, `/api/fde/*`, `/portal/`, `/api/portal/*`, `/api/auth/check`, `/healthz`, `/readyz`, and `/metrics` without importing pre-FDE legacy orchestration or chat modules.

#### Scenario: Clean subprocess import isolation
- **WHEN** `v2.fde.http_app` is imported in a fresh Python interpreter subprocess
- **THEN** none of `v2.console.server`, `v2.console.orca`, `v2.touch`, `v2.bridge`, `v2.chain`, `v2.console.schedules`, or `v2.console.executors_adapters` appear in `sys.modules`

#### Scenario: Portal-only isolation and FDE auth gates parity
- **WHEN** `make_fde_server` runs with `portal_only=True`
- **THEN** only `/portal/*` and `/api/portal/*` are exposed and all internal `/api/fde/*` and `/fde/*` routes return `404`
- **AND** when `portal_only=False`, internal `/api/fde/*` routes enforce `X-Console-Token` / operator RBAC / OIDC SSO and the 3 MiB `413` guard on external receipt uploads

### Requirement: Compliance Pack Honest L3 Signoff Verification
`export_compliance_pack` and `verify_compliance_pack` SHALL reflect verified L3 signoffs from `verify_l3_acceptance_file` while keeping `regulatory_certification=false` and rejecting forged `l3_acceptance=true` payloads.

#### Scenario: Verified domain_replay L3 signoff reflected honestly
- **WHEN** an engagement has a verified `domain_replay` `l3-acceptance.json` bound to valid evidence and `events.jsonl`
- **THEN** `export_compliance_pack` records `l3_acceptance=true`, `dba_reviewed=false`, `regulatory_certification=false`, and a sanitized `l3_signoff` block
- **AND** `verify_compliance_pack` returns `valid=true`, `l3_acceptance=true`, and `dba_reviewed=false`

#### Scenario: Forged l3_acceptance without valid signoff proof rejected
- **WHEN** `compliance-evidence.json` sets `l3_acceptance=true` without valid `l3_signoff` hashes or matching `events.jsonl` record
- **THEN** `verify_compliance_pack` fails closed with `integrity_error`
