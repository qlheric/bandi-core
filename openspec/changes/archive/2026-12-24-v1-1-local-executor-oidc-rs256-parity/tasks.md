# Tasks: v1.1.0 Production-Executable Local LLM Bridge, OIDC RS256/JWKS & GA Parity

- [x] Author OpenSpec change `v1-1-local-executor-oidc-rs256-parity`.
- [x] Implement `v2/fde/local_executor.py` (SSRF/D-007 guard, OpenAI-compatible runner, read-only `/v1/models` probe) and wire into `v2/console/server.py:_make_job_worker`.
- [x] Implement pure-stdlib OIDC `RS256` + offline/private JWKS (`v2/fde/sso_oidc.py`) and startup Vault KV2/File secret bridge (`v2/fde/secret_provider.py`, `v2/console/auth.py`, `v2/console/fde_routes_governance.py`, `v2/fde/preflight.py`).
- [x] Add `POST /api/fde/engagements/{eid}/eval-runs/{run_id}/record-evidence`, CLI commands (`eval-record-evidence`, `template-review`, `local-probe`, `preflight --probe-local-llm`), and `fde-ui` parity (`TemplateLifecyclePanel.tsx`, `EvidenceView.tsx`, `TeamGovernancePanel.tsx`).
- [x] Add comprehensive unit & red-team test suite (`tests/unit/test_fde_v11_local_executor_oidc_rs256_parity.py`), verify full unit + Chrome E2E + frontend builds + policy/contract/requirements gates, archive OpenSpec, and cut `v1.1.0`.
