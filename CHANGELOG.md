# Changelog

All notable changes to **bandi-core** (班底 · 双视角 FDE 交付 OS 与执行内核) are documented in this file.
Detailed milestone notes prior to `v1.10.0` are preserved under [`docs/release-v*.md`](docs/).

## [v1.11.0] - 2026-12-25

### Architecture Slimming & Standalone FDE Runtime (`D-041`)
- **Zero-legacy standalone FDE runtime (`v2/fde/http_app.py`, `scripts/fde_server.py`)**: Extracted a pure HTTP runtime serving `/fde/`, `/api/fde/*`, `/portal/`, `/api/portal/*`, `/api/auth/check`, `/healthz`, `/readyz`, and `/metrics` with **zero imports** of pre-FDE legacy orchestration/chat modules (`v2.console.server`, `orca`, `v2.touch`, `v2.bridge`, `v2.chain`, `console-theater`, `schedules`, `executors_adapters`). Verified via clean subprocess `sys.modules` isolation guard.
- **Privatization container & desktop launchers**: Switched `deploy/Dockerfile` entrypoint to `scripts/fde_server.py` (removing non-essential `lark-oapi` from the FDE container image) and switched desktop dual-frontend launchers (`scripts/bandi_fde_open.vbs`, `scripts/bandi_portal_open.vbs`) to `scripts/fde_server.py`. Legacy `scripts/console.py` remains 100% compatible for classic Feishu/M1 console usage.
- **Honest L3 compliance pack linkage**: `export_compliance_pack` and `verify_compliance_pack` now link with `verify_l3_acceptance_file` to reflect verified L3 signoffs (`l3_acceptance` / `dba_reviewed` / sanitized `l3_signoff`) while preserving `regulatory_certification=false` and rejecting forged `l3_acceptance=true` payloads.
- **L0/L1 legacy cleanup & documentation consolidation**: Removed zero-reference `console/tauri/` (16.5 MB) and `scripts/repair_duplicate_run_tasks.py`; archived 24 dated `docs/2026-11-*` historical logs into `docs/archive/`; introduced this single `CHANGELOG.md` and synchronized `README.md` / `docs/README.md`.

## [v1.10.0] - 2026-12-25
- Added SoD + evidence-hash-bound L3 independent review signoff (`POST /api/fde/engagements/{eid}/l3-acceptance` and `scripts/fde.py l3-accept`, supporting `db_replay` and `domain_replay` tracks).
- Completed Stage 0 real read-only project pilot (`quant-lens` v2.1) with real `zhclean` and `zh-agent-bench` receipts, native `<dialog>` auth/confirm/invite modals across `fde-ui` & `fde-portal`, full buyer governance UI forms + `.json` file upload, and dual desktop shortcuts.

## [v1.9.0] - 2026-12-25
- Added offline single-file zero-external-link ALCOA+ compliance pack (`export-compliance-pack` / `compliance-pack-verify`) with audience isolation, framework-agnostic portable template pack (`template-export` / `template-import`), external receipt integrity verification in backup drills, and post-dual-review P0/P1 hardening. See [`docs/release-v1.9.0.md`](docs/release-v1.9.0.md).

## [v1.8.0] - 2026-12-25
- Added independent sidecar dual-mode operating profile (`operating-profile.json`), buyer frozen benchmark registration, verified external read-only receipts (`DataQualityReceipt v1.0` & `VendorEvalReceipt v1.0`), and lightweight vendor governance with SoD adjudication. See [`docs/release-v1.8.0.md`](docs/release-v1.8.0.md).

## [v1.7.0] - 2026-12-25
- Added jailed readonly local multi-step tool loop (`local_readonly_tools.py`), `pg_stat_statements` write-amplification ranking, Nginx/Envoy/JSONL PII-scrubbed log triage, and SSRF-hardened multi-channel alert dispatch. See [`docs/release-v1.7.0.md`](docs/release-v1.7.0.md).

## [v1.6.0] - 2026-12-25
- Added bounded threadpool HTTP runtime (`http_runtime.py`) with `SIGTERM` graceful drain, `v2/portal/http_api.py` slimming, 3-way schema sync guard (`check_fde_schema_sync.py`), and 100-engagement concurrency/R4 stress verification. See [`docs/release-v1.6.0.md`](docs/release-v1.6.0.md).

## [v1.5.0] - 2026-12-25
- Refreshed both frontends to brushed anodized metallic theme (light titanium × dark gunmetal), added `NextActionBar` and `Ctrl+K` `CommandPalette`, and modularized `fde-portal/src/App.tsx`. See [`docs/release-v1.5.0.md`](docs/release-v1.5.0.md).

## [v1.4.0] - 2026-12-25
- Added offline interactive showcase (`docs/showcase/index.html`), explorable SVG architecture blueprint, 5-min zero-customer demo sandbox (`fde demo-prepare`), and OSS governance (`SECURITY.md`, `CONTRIBUTING.md`). See [`docs/release-v1.4.0.md`](docs/release-v1.4.0.md).

## [v1.3.0] - 2026-12-24
- Added 15-step internal shadow dogfooding, single-file offline HTML handover report, readonly SLA triage accelerator, and ClamAV `clamdscan`/`zINSTREAM` acceleration. See [`docs/release-v1.3.0.md`](docs/release-v1.3.0.md).

## [v1.2.0] - 2026-12-24
- Added K8s/Helm PSS Restricted baseline, `/healthz` `/readyz` `/metrics`, offline supply-chain audit, structural slimming, D-031 disposable SQLite read-only index, and strict cloud data-level policy. See [`docs/release-v1.2.0.md`](docs/release-v1.2.0.md).

## [v1.1.0] - 2026-12-24
- Added local OpenAI-compatible isolated executor bridge (`local_executor.py`), pure-stdlib OIDC `RS256`/JWKS, Vault KV2 startup secret bridge, and full CLI/UI parity. See [`docs/release-v1.1.0.md`](docs/release-v1.1.0.md).

## [v1.0.0] - 2026-12-23
- GA release after dual cross-family final audit closure (`v0.1.0`–`v1.0.0-rc` milestone series). See [`docs/release-v1.0.0.md`](docs/release-v1.0.0.md).
