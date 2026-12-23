# Tasks: v1.0.0 GA Dual Cross-Family Audit Closures

- [x] Harden execution loop: explicit `executor` conflict 409, readonly allowlist, `independent_reviewer` hard readonly & cross-family requirement, `ollama:*` registration block, execution-time active card re-verification, and 64-hex `pack_sha256`.
- [x] Harden EvalRun ledger & promotion: require `verdict == "PASS"` + non-empty `target_agent_id`, detect missing baseline PASS cases, fail-closed baseline SHA verification, atomic `index.jsonl`, and `EvalCase` assertion type checks.
- [x] Harden Operate Patrol & Portfolio: fail-closed `allowed_engagements=[]`, full patrol ledger schema/consistency validation, persist-before-notify resilience, explicit readiness/value_operate failure alerting, and full per-engagement fault isolation.
- [x] Harden Template Lifecycle & Operations Routes: strict SemVer + CAS latest-version lock, NFKC PII allowlist & free-text scan, reuse evidence dedupe, normalized anti-self-review, two-party review attestation endpoint, and defense-in-depth route checks.
- [x] Harden Preflight, v1.0 Schema & Handbook: honest `events.jsonl` verification, real `BANDI_CONSOLE_TOKEN_FILE` readability check, direct `allowed_engagements` enforcement, schema/role-set/isolation checks, `data_opportunity.engagement_id`, and handbook v1.0.0 alignment.
- [x] Add comprehensive red-team regression suite (`tests/unit/test_fde_v10_ga_audit_closures.py`) and run full verification matrix.
