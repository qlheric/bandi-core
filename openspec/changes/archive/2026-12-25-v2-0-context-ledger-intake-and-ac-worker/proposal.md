# Proposal: v2.0.0 — Context-Engineered Repo Intake, Constrained AC AI Worker Loop & Stage-Focused Workbench

## Why
After `v1.11.0` decoupled FDE + Portal into a zero-legacy standalone runtime (`v2/fde/http_app.py`), real-project pilot (`quant-lens`) and 2026 FDE industry benchmarking exposed the single biggest remaining gap in `bandi-core`:
1. **Manual form-filling friction in P0 Discovery**: Operators still manually transcribe repo docs, assumptions, open questions, and test receipts instead of ingesting them read-only with real SHA-256 fingerprints.
2. **Missing structured business context & 3-state knowledge discipline**: Jumping straight from raw customer inputs to locked ARD lacks an explicit layer for `raw_sources`, `business_facts`, `assumptions`, `open_questions`, `confirmed_records`, existing system read/write interfaces, early interactive prototype feedback, and automatic impact back-check when facts are revised.
3. **Under-utilized AI execution kernel**: `agent_routing`, `capability_packs`, `dispatch_bridge`, `local_executor`, and `local_readonly_tools` are built and tested, but lacked a direct, standalone-runtime AC-level execution → cross-family SoD review → Evidence promotion loop constrained by the engagement's structured context bundle.
4. **Overview vertical overload**: `02 作战台` displays all phase panels expanded simultaneously regardless of the engagement's current lifecycle stage.

## What Changes
- **Module A — Structured 4-Layer Business Context Ledger & Read-Only Repo Intake**:
  - Add independent sidecar `v2/fde/context_ledger.py` (`context-ledger.json`, zero-invasive to `engagement.json` and strictly excluded from `fde-portal`) supporting raw sources, 3-state knowledge items (`business_facts` / `assumptions` / `open_questions`), `confirmed_records`, existing `system_interfaces` (requiring explicit `approval_policy` for `write_action`), rapid interactive `prototypes` + client feedback, and automatic `impact_alerts` when a fact is revised or a question resolves against linked ACs.
  - Add strictly read-only `v2/fde/repo_intake.py` reusing `local_readonly_tools` path-jail and secret-file exclusions to scan a target repo directory (docs, specs, test reports, `zhclean` / `zh-agent-bench` receipts) into previewable drafts or `context-ledger.json` entries (human-in-the-loop only; never auto-locks ARD or auto-records Evidence).
- **Module B — Context-Constrained AC Worker Dispatch → Cross-Family Review → Evidence Promotion**:
  - Add `v2/fde/ac_worker.py` mounted directly in standalone `fde_server` (`v2/fde/http_app.py` via `fde_routes_operations.py`), zero legacy `v2.console.server`/`jobs` imports.
  - Assemble deterministic `context_sha256`-bound task context bundles from `context-ledger.json` + ARD AC + Eval constraints; enforce `dispatch_bridge` (D-003 Draft block, D-007 L2/L3 `worker:local-*` fail-closed, D-022 active agent routing), cross-family + independent-reviewer SoD, hash-chained `events.jsonl` signoff logging, and fail-closed promotion into AC-bound internal `Evidence`.
- **Module C — CLI, 3-Way Schema Sync & Stage-Focused `fde-ui`**:
  - Add `scripts/fde.py` subcommands (`intake-repo`, `context-*`, `ac-dispatch`, `ac-review`, `ac-promote`).
  - Register `context_ledger` and `ac_runs_summary` as optional (non-required) subdomains in `openspec/contracts/fde-api-v1.0.schema.json`, `fde-ui/src/types.ts`, and `scripts/check_fde_schema_sync.py` (with explicit Portal isolation guard).
  - Upgrade `fde-ui`: stage-focused progressive disclosure in `OverviewView.tsx`, new `ContextLedgerPanel.tsx` + Repo Intake + pre-lock warnings + per-AC dispatch trigger in `ArdView.tsx`, and new `AcWorkerPanel.tsx` in `EvidenceView.tsx`.

## Impact
- **Zero breaking changes**: Existing `engagement.json`, 23 required API schema fields, `events.jsonl` event types, and `fde-portal` isolation remain 100% intact.
- **Zero legacy coupling**: All `v2.0` backend modules live cleanly inside `v2/fde/` and run on standalone `scripts/fde_server.py`.
