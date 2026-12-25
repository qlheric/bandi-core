# Design: v2.0.0 Context Ledger, Repo Intake & AC Worker Loop

## Architecture Decisions

1. **Independent Sidecars, Zero Invasion of `engagement.json` or `events.jsonl` Schema**:
   - `context-ledger.json` and `ac-runs/{run_id}.json` + `ac-runs/index.jsonl` live under `<data_dir>/fde/engagements/<eid>/`.
   - `events.jsonl` reuses existing `signoff.recorded` (`scope="deliverable"`, `target="ac_run:<run_id>"`) for AC run cross-family review signoffs and `evidence.recorded` (via `writer.record_evidence`) upon promotion. Zero new event types needed.
   - `fde-portal` snapshots (`v2/portal/snapshots.py`) never include `context_ledger` or `ac_runs_summary`; `check_fde_schema_sync.py` explicitly asserts neither leaks into `fde-portal/src/types.ts`.

2. **Strict Fail-Closed Read-Only Boundaries for Repo Intake**:
   - `v2/fde/repo_intake.py` validates `repo_path` as an existing directory and reuses `local_readonly_tools`'s blocked directories (`.git`, `node_modules`, `.venv`, `.ssh`, `.aws`, etc.) and sensitive file patterns (`.env*`, `*.key`, `*.pem`, `*secret*`, `*password*`, `credentials*`, `console.token`).
   - Symlinks resolving outside the repo root are skipped; files exceeding bounded byte caps are skipped.
   - `apply=False` is purely side-effect-free; `apply=True` only appends deduplicated `raw_sources`, `assumptions`, `open_questions`, and `read_only` `system_interfaces` drafts into `context-ledger.json`. It never mutates the target repo, locks ARD, or writes Evidence.

3. **Write-Action Governance & Impact Back-Check**:
   - Declaring a `system_interface` with `access_mode="write_action"` requires a non-empty `approval_policy` (fail-closed `approval_policy_required`), aligning with Palantir Staged Writes and Bandi's no-auto-production-DDL/DML redline.
   - Revising an active `business_fact` atomically supersedes the prior revision and scans the latest ARD ACs (direct `linked_ac_ids` or AC-ID references) to raise an open `impact_alert` until explicitly reviewed and cleared.

4. **Context-Constrained AC Worker Execution & SoD**:
   - `build_ac_context_bundle` deterministically serializes working conventions + `raw_sources` index + active `business_facts` + `confirmed_records` + `system_interfaces` + target ARD AC + latest `EvalRun` status and computes `context_sha256`.
   - `dispatch_ac_run` routes via `dispatch_bridge.resolve_fde_dispatch`, ensuring:
     - `draft` engagements are blocked (`draft_engagement_dispatch_forbidden`);
     - `L2` / `L3` engagements only allow `worker:local-*` and reject `external_cli_receipt` (`data_level_blocked`);
     - `deterministic_workspace_check` runs jailed read-only checks via `local_readonly_tools` without external network dependencies;
     - `local_readonly_loop` invokes `local_executor.run_local_readonly_tool_loop` on jailed workspace;
     - `external_cli_receipt` (`L1` only) binds a structured cross-family external worker receipt + artifact SHA-256 to the `context_sha256`.
   - `review_ac_run` enforces both cross-family model SoD (`dispatch_bridge.resolve_fde_dispatch(fde_role="independent_reviewer", builder_model_family=...)`) and distinct reviewer actor (`reviewer_actor != dispatched_by`).
   - `promote_ac_run_to_evidence` verifies run disk integrity, `status == "completed"`, approved cross-family review, and valid 64-hex `artifact_sha256` before calling `writer.record_evidence(..., visibility="internal")`.

5. **Zero-Legacy Standalone Runtime Guarantee**:
   - All new modules stay inside `v2/fde/` and `v2/console/fde_routes_operations.py`; importing `v2.fde.http_app` in a clean subprocess remains 100% free of legacy pre-FDE modules.
