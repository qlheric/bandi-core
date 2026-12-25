# Tasks: v2.0.0 Context Ledger, Repo Intake & AC Worker Loop

## 1. Backend Domain Kernels (Zero-Legacy `v2/fde/`)
- [x] 1.1 Implement `v2/fde/context_ledger.py` (4-layer ledger, 3-state transitions, write-action approval guard, prototype feedback, fact revision impact back-check, `summarize_context_ledger`).
- [x] 1.2 Implement `v2/fde/repo_intake.py` (read-only jailed scanner reusing `local_readonly_tools` secret/dir blocklists, SHA-256 source/evidence/receipt/AC drafts, human-in-the-loop preview & apply).
- [x] 1.3 Implement `v2/fde/ac_worker.py` (`build_ac_context_bundle`, `dispatch_ac_run` across deterministic/local-loop/L1-external-receipt modes, cross-family + independent-actor `review_ac_run` with `events.jsonl` signoff, fail-closed `promote_ac_run_to_evidence`, `summarize_ac_runs`).
- [x] 1.4 Wire optional subdomains `context_ledger` and `ac_runs_summary` into `v2/fde/api.py:engagement_detail` (zero breaking changes, fail-closed on corrupt files).

## 2. Standalone HTTP Routes, CLI & Schema Sync
- [x] 2.1 Add `/api/fde/engagements/{eid}/context-ledger*`, `/intake-repo`, and `/ac-runs*` routes in `v2/console/fde_routes_v20.py` + `fde_routes_operations.py` (served by standalone `v2/fde/http_app.py`, strictly blocked on `--portal-only`).
- [x] 2.2 Add CLI subcommands (`intake-repo`, `context-*`, `ac-dispatch`, `ac-review`, `ac-promote`) in `scripts/fde_cli/v20_cmds.py` and register errors in `scripts/fde.py`.
- [x] 2.3 Sync `openspec/contracts/fde-api-v1.0.schema.json`, `fde-ui/src/types.ts`, `fde-ui/src/api.ts`, and `scripts/check_fde_schema_sync.py` (optional subdomains + Portal isolation guard).

## 3. Frontend (`fde-ui`) Upgrade
- [x] 3.1 Add `fde-ui/src/components/ContextLedgerPanel.tsx` (Repo Intake form, 4-layer context tabs, fact revision + impact alerts, system interfaces, prototype feedback) and integrate into `ArdView.tsx` with pre-lock soft warnings and per-AC dispatch trigger.
- [x] 3.2 Add `fde-ui/src/components/AcWorkerPanel.tsx` (AC dispatch form, context SHA-256 + 3-state findings display, SoD review form, promote-to-Evidence button) and integrate into `EvidenceView.tsx`.
- [x] 3.3 Upgrade `OverviewView.tsx` (`02 作战台`) with stage-focused progressive disclosure (`P0–P4`) and one-click focus/expand-all toggle + Context/AC-Worker status chips.
- [x] 3.4 Build `fde-ui` and `fde-portal` with zero TypeScript/Vite errors.

## 4. Verification & Release Readiness
- [x] 4.1 Add comprehensive unit + HTTP + standalone-isolation + CLI regression test suite `tests/unit/test_fde_v20_context_intake_ac_worker.py` (positive + fail-closed negative cases).
- [x] 4.2 Run targeted & full regression tests, `check_fde_schema_sync.py`, `verify.py --level policy`, `check_contract_drift.py`, `touchstone.py`, `check_supply_chain.py`, `fde.py preflight`, `fde.py dogfood-run`, and real read-only `intake-repo` verification against `G:\workagent1\quant-lens`.
- [x] 4.3 Validate & archive OpenSpec `v2-0-context-ledger-intake-and-ac-worker`, update `CHANGELOG.md` / `README.md` / `docs/README.md`, and run final checks.
