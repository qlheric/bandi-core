# Proposal: v1.1.0 Production-Executable Local LLM Bridge, Enterprise OIDC RS256/JWKS, and Full GA Parity

## Why
`v1.0.0` GA sealed the complete FDE Delivery OS governance, security, and preflight plane, but three concrete production-readiness gaps remain before private enterprise rollouts:
1. L2/L3 tasks route strictly to `worker:local-*` (with `ollama:*` permanently retired under TASK-059), yet `ConsoleApp._make_job_worker` still delegated to `dsh --profile` instead of a private isolated OpenAI-compatible local inference runtime bridge (vLLM / SGLang / llama.cpp).
2. `v2/fde/sso_oidc.py` only supported symmetric `oidc_hs256` and `trusted_proxy`, whereas enterprise IdPs (Keycloak, Entra ID, Okta, Feishu Enterprise) predominantly issue asymmetric `RS256` tokens verified via offline or private JWKS with `kid` rotation; furthermore, Vault KV2 (`secret_provider`) was not bridged directly into Console startup master-token / SSO-secret loading.
3. Two GA-hardening backend capabilities (`POST /api/fde/catalog-lifecycle/review` two-party review attestation and `eval_evidence.record_evidence_from_eval_run` standalone evidence promotion) were not yet wired through HTTP/CLI/`fde-ui`, and `preflight` lacked an opt-in read-only local LLM runtime probe.

## What Changes
- **Private Isolated Local Executor Bridge (`v2/fde/local_executor.py`, `v2/console/server.py`)**:
  - Pure-stdlib OpenAI-compatible (`/v1/chat/completions` & read-only `/v1/models` probe) execution adapter exclusively for `worker:local-*`.
  - Fail-closed SSRF & D-007 cloud-exfiltration guard: rejects public internet hosts, known cloud LLM domains, cloud metadata IPs (`169.254.0.0/16`), embedded credentials, and `ollama:*`; defaults strictly to loopback (`127.0.0.1` / `localhost` / `::1`) with explicit opt-in for RFC1918 private LAN allowlists.
  - Wired directly into `ConsoleApp._make_job_worker` for `worker:local-*`, writing sanitized output artifact `.bandi/local-worker-output.md` strictly inside the isolated workspace when `cwd` is provided.
- **Enterprise OIDC RS256/JWKS & Startup Secret Bridge (`v2/fde/sso_oidc.py`, `v2/fde/secret_provider.py`, `v2/console/auth.py`, `v2/console/fde_routes_governance.py`, `v2/fde/preflight.py`)**:
  - Pure-stdlib RFC 8017 EMSA-PKCS1-v1_5 `RS256` JWT verification (`BANDI_SSO_MODE=oidc_rs256`) supporting air-gapped static JWKS files (`BANDI_SSO_JWKS_FILE`) and controlled private/HTTPS JWKS URLs (`BANDI_SSO_JWKS_URL`) with `kid` selection, TTL cache, rate-limited refresh, and >=2048-bit RSA modulus enforcement; strictly immune to `alg=none` and HS256 key-confusion attacks.
  - File & Vault KV2 startup secret resolution bridged into `v2/console/auth.py` (`BANDI_CONSOLE_TOKEN_VAULT_PATH`) and `sso_oidc.py` (`BANDI_SSO_HS256_SECRET_FILE`, `BANDI_SSO_PROXY_SECRET_FILE`, Vault KV2).
  - Optional read-only local LLM runtime probe integrated into `preflight.py` (`probe_local_llm=True`), `GET /api/fde/system/preflight?probe_local=1`, and `scripts/fde.py preflight --probe-local-llm` / `local-probe`.
- **Full CLI / HTTP / UI Parity (`v2/console/fde_routes_delivery.py`, `v2/console/fde_routes_operations.py`, `scripts/fde.py`, `fde-ui/src/`)**:
  - Add `POST /api/fde/engagements/{eid}/eval-runs/{run_id}/record-evidence` (keeping `fde_routes.py` untouched under 1,000 lines).
  - Add CLI subcommands `eval-record-evidence`, `template-review`, `local-probe`, plus `--require-verified-review` on `template-promote` and `--probe-local-llm` on `preflight`.
  - Wire two-party template review tab & strict checkbox in `TemplateLifecyclePanel.tsx` and standalone `补登记内部证据` action in `EvidenceView.tsx`.
