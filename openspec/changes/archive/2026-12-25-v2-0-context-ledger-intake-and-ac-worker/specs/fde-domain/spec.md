## ADDED Requirements

### Requirement: Structured Business Context Ledger and Impact Back-Check
The system SHALL maintain an independent per-engagement `context-ledger.json` sidecar storing raw sources, three-state knowledge items (`business_facts`, `assumptions`, `open_questions`), `confirmed_records`, existing `system_interfaces`, rapid interactive `prototypes` with client feedback, and automatic `impact_alerts` when revised facts affect ARD acceptance criteria.

#### Scenario: Write-action interface requires explicit approval policy
- **WHEN** an operator registers a `system_interface` with `access_mode="write_action"` and an empty `approval_policy`
- **THEN** the system fails closed with `approval_policy_required`
- **AND** when `approval_policy` is provided, the interface is persisted atomically in `context-ledger.json`

#### Scenario: Revising a business fact raises AC impact review alerts
- **WHEN** an active `business_fact` linked to `AC-1` is revised with a new statement
- **THEN** the previous revision is marked `superseded` and the new revision is persisted as `active`
- **AND** an open `impact_alert` listing `AC-1` is recorded and surfaced in `context_ledger.pre_lock_warnings` until explicitly cleared

#### Scenario: Prototype feedback promotes cleanly to confirmed record
- **WHEN** an operator registers an interactive prototype artifact with SHA-256 and records client feedback with `promote_to_confirmed=True`
- **THEN** a corresponding `confirmed_record` is appended to `context-ledger.json` and linked back to the prototype

### Requirement: Read-Only Jailed Repository Intake
The system SHALL provide a strictly read-only repository intake engine (`v2/fde/repo_intake.py`, `POST /api/fde/engagements/{eid}/intake-repo`, `scripts/fde.py intake-repo`) that scans a target local directory using `local_readonly_tools` path-jail and secret-file exclusions to generate previewable context, ARD, and SHA-256 evidence drafts without mutating the target repository or auto-locking ARD.

#### Scenario: Secret files and symlink escapes excluded during intake
- **WHEN** `intake_repo` scans a directory containing `README.md`, `PRD.md`, `.env`, `private.key`, `.git/`, and a symlink pointing outside the repo root
- **THEN** `README.md` and `PRD.md` are hashed into `raw_sources` and draft candidates while `.env`, `private.key`, `.git/`, and the escaping symlink are excluded
- **AND** when `apply=True`, drafts are written only into `context-ledger.json` without creating or locking an ARD or modifying any file in the target repository

### Requirement: Context-Constrained AC Worker Dispatch, Cross-Family Review, and Evidence Promotion
The system SHALL provide a zero-legacy AC worker lifecycle (`v2/fde/ac_worker.py`) mounted directly on standalone `fde_server` that builds a deterministic `context_sha256` bundle per AC, dispatches bounded worker runs under `dispatch_bridge` data-level policies, enforces cross-family and independent-actor SoD review, and promotes only approved runs with verified artifact hashes into internal AC-bound `Evidence`.

#### Scenario: L2/L3 fail-closed data level and cross-family SoD enforcement
- **WHEN** an `L2` or `L3` engagement attempts `external_cli_receipt` dispatch
- **THEN** `dispatch_ac_run` fails closed with `data_level_blocked`
- **AND** when reviewing a completed run built by model family `F`, choosing a reviewer from family `F` or the same `dispatched_by` actor is rejected with `same_family_review_forbidden` or `self_review_forbidden`

#### Scenario: Approved AC run promotes to internal AC-bound Evidence
- **WHEN** a completed AC run passes cross-family independent review (`decision="approved"`) with intact `artifact_sha256`
- **THEN** `review_ac_run` appends a hash-chained `signoff.recorded` (`scope="deliverable"`) event to `events.jsonl`
- **AND** `promote_ac_run_to_evidence` records an `internal` AC-bound `Evidence` entry via `writer.record_evidence`, whereas unapproved or tampered runs are rejected fail-closed

### Requirement: Stage-Focused Workbench UI and Optional Subdomain Contract Isolation
`fde-ui` SHALL expose stage-focused panel disclosure in `OverviewView`, context ledger + repo intake + pre-lock warnings in `ArdView`, and AC worker dispatch/review/promotion in `EvidenceView`, while `context_ledger` and `ac_runs_summary` remain optional non-required subdomains strictly excluded from `fde-portal`.

#### Scenario: Three-way schema sync and portal isolation preserved
- **WHEN** `scripts/check_fde_schema_sync.py` runs
- **THEN** `context_ledger` and `ac_runs_summary` align across `fde-api-v1.0.schema.json` properties, `fde-ui/src/types.ts`, and `v2/fde/api.py`, remain absent from `required`, and remain absent from `fde-portal/src/types.ts`
