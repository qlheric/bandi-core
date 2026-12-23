# Proposal: v1.0.0 GA Pre-Release Dual Cross-Family Audit Closures

## Why
Before cutting `v1.0.0` GA from `v1.0.0-rc`, a full dual cross-family read-only security and architecture review was conducted by Codex (`0.179.0`, `gpt-6.3-astra`, high) and Claude Code (`cc 10`, `claude-opus-5-5`, high). Both reviewers identified concrete P0/P1/P2 gaps across dispatch executor consistency, EvalRun promotion binding & truncated-suite regression detection, Operate patrol ledger & empty-scope fail-open, template lifecycle versioning/PII/independent review attestation, and preflight false-green edge cases.

## What Changes
- **Execution Loop & Routing (`v2/fde/capability_packs.py`, `v2/fde/agent_routing.py`, `v2/fde/dispatch_bridge.py`, `v2/console/server.py`)**:
  - Reject explicit `executor` conflicting with `fde_role` plan (`409 executor_conflict`); require `engagement_id` when `fde_role` is set; auto-derive `builder_model_family` from bound task.
  - Switch readonly role guard to fail-closed allowlist `_READONLY_TASK_TYPES`; require `readonly_only=True` as a hard filter for `independent_reviewer` and require `builder_model_family` or `exclude_families`; remove unguarded `allow_draft` bypass; fail-closed on `effective_level != "L1"`.
  - Reject `ollama:*` and non-`worker:local-*` local executors directly in `agent_routing._normalize_card`; filter `_worker_profiles()` to `status == "active"`; re-verify active local agent card and non-draft stage in `_execution_data_level_blocker`.
  - Guard `.bandi` symlink escape, enforce category allowlist & dedupe/cap (`<= 20`) on caller `entry_ids`, and emit full 64-hex `pack_sha256`.
- **EvalRun Integrity (`v2/eval/runner.py`, `v2/fde/eval_evidence.py`)**:
  - Validate `Mapping` assertion items in `EvalCase.from_dict`.
  - Require `verdict == "PASS"`, zero failures/unknowns, non-empty matching `target_agent_id`, and recomputed `pass_rate` in `promote_agent_with_eval_run`.
  - Detect truncated-suite regression (`missing_baseline_cases`) and recompute baseline pass rate from `results`; verify both explicit and auto baselines with single-read bytes SHA-256 (fail-closed on tamper); write `index.jsonl` atomically; pre-validate `auto_record_evidence` static args before disk write; lock & verify latest artifact SHA in `summarize_eval_runs`.
- **Operate Patrol & Portfolio (`v2/fde/operate_patrol.py`, `v2/fde/portfolio.py`)**:
  - Fix `allowed_engagements=[]` fail-open (`is not None` distinguishes unrestricted vs empty allowlist).
  - Validate full patrol ledger schema, unique `patrol_id`, and status consistency; persist atomically under lock BEFORE fail-open `try/except` notification; report `readiness_unavailable` and `value_operate_unavailable` instead of swallowing exceptions; isolate full per-engagement projection in `portfolio.py`.
- **Template Lifecycle & Operations Routes (`v2/fde/template_lifecycle.py`, `v2/console/fde_routes_operations.py`, `v2/console/fde_routes_common.py`)**:
  - Strict SemVer (no leading zeros) + monotonic latest-version CAS check (`version_fork_forbidden`); NFKC allowlist for `customer_ref` + PII guard on `notes`/`reason`; dedupe `(engagement_id, evidence_ref)`; reject bare string ref lists; NFKC/whitespace/local-part self-review guard; add two-party verified review attestation (`record_promotion_review` / `POST /api/fde/catalog-lifecycle/review`).
  - Defense-in-depth scope checks, required `engagement_id` on reuse, string `"false"` parsing for `notify`.
- **Preflight, Schema & Handbook (`v2/fde/preflight.py`, `openspec/contracts/fde-api-v1.0.schema.json`, `docs/fde-privatization-operations-handbook.md`)**:
  - Never report verified hash chain when `events.jsonl` is absent (`fail` in strict mode, `warn` in normal mode); verify `BANDI_CONSOLE_TOKEN_FILE` readability via `secret_provider.load_secret_from_file`; enforce `allowed_engagements` in `_check_single_engagement`; validate schema structure, 5-role set, non-empty deploy artifacts, and isolate check exceptions.
  - Add `data_opportunity.properties.engagement_id` in `fde-api-v1.0.schema.json` and align handbook wording to v1.0.0 GA.
