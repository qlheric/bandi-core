# Changelog

All notable changes to **bandi-core** (班底 · 双视角 FDE 交付 OS 与执行内核) are documented in this file.
Detailed milestone notes prior to `v1.10.0` are preserved under [`docs/release-v*.md`](docs/).

## [v3.2.0] - 2026-12-27

### Guided/Expert Dual UX, Deterministic Offline FDE Copilot, Portal Live SSE & Parallel Legacy Test Partition
- **Deterministic zero-hallucination offline FDE Copilot (`v2/fde/copilot_engine.py`, `v2/console/fde_routes_v25.py`, `fde-ui/src/components/FdeCopilotDrawer.tsx`)**:
  - Added `POST /api/fde/engagements/{eid}/copilot/ask` (protected by operator auth, `engagement_scopes`, and `portal_only=True` 404 isolation) delivering 100% air-gapped deterministic diagnostics (blockers, AC coverage gaps, executive progress summaries, offline `bandi-edge` handover guidance, and policy-allowed read-only tool discovery) with structured citations (`citations`) and zero cloud LLM dependencies.
  - Enforced R3 write-intent guard (`write_action_blocked=True`, returning explicit `requires_human_confirm=True` navigation actions without mutating engagement state), pre-scrubbed PII inputs, and recorded low-cardinality OTel GenAI operation counters (`gen_ai_system="bandi_copilot"`).
- **Non-developer Guided / Expert dual view mode (`fde-ui/src/App.tsx`, `fde-ui/src/views/OverviewView.tsx`, `fde-ui/src/styles.css`)**:
  - Added topbar `引导 / 专家` toggle (zero-`localStorage` in-memory session state) and lazy-loaded `FdeCopilotDrawer` (accessible explicit `<label htmlFor>`, `aria-live="polite"`, `:focus-visible` rings); Guided mode folds secondary engineering panels into `calm` state while keeping all existing DOM hooks intact for E2E & zero CLS.
- **Client Portal live SSE status stream & offline auditor verification guide (`v2/fde/asgi_app.py`, `fde-portal/src/usePortalStream.ts`, `fde-portal/src/portalPages.tsx`, `fde-portal/src/App.tsx`)**:
  - Added `GET /api/portal/stream` pushing `event: ready` / `event: update` on sanitized client-visible fingerprint changes (snapshot, Go-Live, AC approvals, CR statuses, upload scan statuses) across both `file` and Active-Active HA backends, with periodic session revocation verification (`event: session_expired`) and graceful exponential-backoff + 30s fallback polling.
  - Added native `<details>` offline auditor verification command guide (`bandi-edge verify-bundle`) in Portal `EvidencePage` while keeping `fde-portal/src/App.tsx` under the `< 600` line gate (`585` lines).
- **Parallel legacy test isolation & AST migration ledger (`pyproject.toml`, `.github/workflows/ci.yml`, `scripts/audit_legacy_retirement.py`)**:
  - Partitioned 100% of `tests/unit/` with zero dropped tests into parallel CI jobs (`-m "not legacy"` core FDE/Portal vs `-m legacy` M1/Feishu compatibility) via `pytest_collection_modifyitems` without modifying historical test files.
  - Extended `scripts/audit_legacy_retirement.py` with `--migration-ledger` AST import analysis classifying FDE/Portal harness-migration files vs pure-legacy retirable files.
- **Dual cross-model adversarial review closures (Claude + DeepSeek Harness)**:
  - **HA Deployment & Multi-Replica Fixes**: Added `[project.optional-dependencies] postgres = ["psycopg[binary]>=3.2"]` + runtime installation in `deploy/Dockerfile`, added `deploy/k8s/overlays/ha-postgres/deployment-portal-ha-patch.yaml`, updated `scripts/fde_server.py` to bypass single-instance file lock automatically in `postgres` HA / `--portal-only` / `--allow-multi-replica` modes, fixed `deploy/docker-compose.ha.yml` (`!reset` + 2-replica Portal), and configured Bearer `credentials_file` authentication in `deploy/prometheus.yml`.
  - **PostgreSQL Concurrency, Atomic CAS & Full HA Parity**: Added PostgreSQL transaction-scoped advisory locks (`pg_advisory_xact_lock`) in `v2/fde/pg_repository.py` eliminating empty-table / `READ COMMITTED` sequence races; added atomic `pop_document` + `expected_version` CAS across `browser_auth.py`, `worker_runtime.py`, `team_auth.py`, `portal/auth.py`, and `portal/otp.py`; wired `team_auth`, `mcp_streamable_http` sessions, `portal/snapshots`, `portal/approvals`, `portal/change_requests`, `portal/otp`, and `portal/uploads` + `BlobStore` (with `_NoRedirectHandler` SSRF protection) into Active-Active HA; fixed `worker_runtime.poll_job_events` HA overwrite bug & added HA `recover_orphaned_jobs`; skipped local directory guard in `portal/auth.py` under HA mode.
  - **Copilot, Portal SSE, MCP & Frontend Hardening**: Fixed `copilot_engine.py` `enabled` tool check & broadened R3 write-intent keywords; allowed `reviewer`/`auditor` read-only roles on `POST .../copilot/ask` & `tools/run`; fixed Portal SSE fingerprint (`status`, CR approvals/post-review, `lifecycle`), enforced `touch=False` on 15s session checks, bounded concurrent SSE connections (`<= 64`) + 1s fingerprint coalescing; whitelisted Prometheus MCP tool labels, fixed double metric counting, enforced streaming 1 MiB cap on `/mcp`; hardened `usePortalStream.ts` (`?since=` resume, visibility refresh, periodic SSE recovery) and `FdeCopilotDrawer.tsx` (request sequence/timeout guard, `SlideOverSheet` `id` anchor).

## [v3.1.0] - 2026-12-27

### True Active-Active PG Wiring, Zero-Dependency BlobStore, Containerized Rust Edge, Standard MCP Streamable HTTP & OTel GenAI
- **Full 6-domain Active-Active storage wiring & cross-pod SSE (`v2/fde/pg_repository.py`, `v2/fde/repository.py`, `v2/fde/store.py`, `v2/fde/api.py`, `v2/fde/events.py`, `v2/fde/portal_events.py`, `v2/fde/browser_auth.py`, `v2/fde/governance_tier.py`, `v2/fde/worker_runtime.py`, `v2/fde/asgi_app.py`, `v2/portal/store.py`)**:
  - Wired all 6 hot-state domains into `active_ha_repository(data_dir)` so multi-replica `BANDI_STORAGE_BACKEND=postgres` runs with zero split-brain and bypasses per-pod local `index_cache.sqlite` on `list_engagements`.
  - Added `bandi_run_events` DDL table and atomic `append_validated_event` / `append_run_event` / `read_run_events_after` methods so Pod A worker steps stream live over Pod B ASGI SSE (`GET .../ac-runs/jobs/{run_id}/stream`).
  - Fixed tuple/dataclass deserialization parity in `PostgresStateRepository.load_ard`/`load_evidence`/`load_packet` and verified File vs HA parity + live Docker PostgreSQL 16 DDL/SKIP LOCKED execution.
- **Zero-dependency large-file `BlobStore` (`v2/fde/blob_store.py`)**:
  - Added `LocalBlobStore` (jailed atomic writes) and pure-stdlib AWS Signature Version 4 `S3CompatBlobStore` (zero `boto3`, fail-closed against unauthorized public endpoints and plaintext public HTTP, zero credential echo in status).
- **Containerized Rust `bandi-edge`, one-command HA Compose & Node 24 CI actions (`deploy/Dockerfile`, `deploy/docker-compose.yml`, `deploy/docker-compose.ha.yml`, `deploy/prometheus.yml`, `scripts/check_supply_chain.py`, `.github/workflows/ci.yml`)**:
  - Added offline 0-crate `rust:1.85-slim AS rust-builder` stage to `deploy/Dockerfile`, bundling `/app/bin/bandi-edge` and setting `BANDI_EDGE_BIN=/app/bin/bandi-edge` with automatic discovery in `v2/fde/edge_bridge.py`.
  - Added `deploy/docker-compose.ha.yml` overlay (PostgreSQL 16 + 2-replica Console + Portal + optional `docling` & `observability` profiles) and upgraded CI workflow actions to Node 24 majors (`checkout@v5`, `setup-node@v5`, `setup-uv@v6`).
- **Standard read-only MCP Streamable HTTP (`POST /mcp`, `DELETE /mcp`) & OpenTelemetry GenAI `/metrics` (`v2/fde/mcp_streamable_http.py`, `v2/fde/otel_genai_metrics.py`, `v2/fde/observability_lite.py`)**:
  - Exposed JSON-RPC 2.0 MCP Streamable HTTP (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`) protected by 4 hard gates (`portal_only` 404 isolation, `Origin` DNS-rebinding allowlist, operator auth + scope + `Mcp-Session-Id` actor binding, and strict read-only policy clamping).
  - Appended low-cardinality OpenTelemetry GenAI (`otel-genai/1.28`, `capture_content=NO_CONTENT`) Prometheus metrics (`gen_ai_client_*`, `bandi_mcp_tool_*`, `bandi_wasm_sandbox_*`, `bandi_storage_operations_total`) to `/metrics`.

## [v3.0.0] - 2026-12-26

### PostgreSQL Active-Active HA Repository, Zero-Crate Rust WASM Sandbox & Legacy Retirement Audit
- **Zero-crate fuel-metered WebAssembly sandbox (`rust/bandi-edge/` v2.0.0, `v2/fde/wasm_sandbox.py`, `v2/fde/mcp_readonly_host.py`)**:
  - Upgraded `bandi-edge` (`475 KB`, `#![forbid(unsafe_code)]`, 0 external crates, air-gapped `--offline` build) with a native WebAssembly 1.0 MVP binary decoder & deterministic fuel-metered interpreter (`wasm-inspect`, `wasm-exec`): rejects any host import fail-closed (`forbidden_import`), enforces `<= 4 MiB` bounded linear memory (`memory_out_of_bounds`), caps instruction fuel (`fuel_exhausted` against infinite loops) & call stack depth (`<= 64`), and supports both numeric and linear-memory payload ABIs.
  - Wired `wasm_sandbox_exec` as the 5th policy-clamped read-only tool in `mcp_readonly_host.py` and `fde-ui/src/components/ReadonlyToolsDrawer.tsx`, failing closed (`sandbox_binary_missing`) if the native binary is absent (never degrading to host Python `exec()`).
- **Optional PostgreSQL Active-Active `StateRepository` & `SKIP LOCKED` distributed job queue (`v2/fde/pg_repository.py`, `v2/fde/repository.py`, `deploy/k8s/overlays/ha-postgres/`)**:
  - Implemented `PostgresStateRepository` (enabled via `BANDI_STORAGE_BACKEND=postgres` + `BANDI_POSTGRES_DSN`, keeping zero-DB `FileStateRepository` as default) with optimistic-lock KV documents (`bandi_kv_documents`), `SELECT ... FOR UPDATE` fork-proof hash-chained event ledger (`bandi_event_chain` + `bandi_event_heads`), `FOR UPDATE SKIP LOCKED` multi-pod distributed job queue (`bandi_distributed_jobs` with cross-pod cancellation & R4-safe expired-lease `interrupted` reclamation), and lossless export to File-First format for offline ALCOA+ verification.
  - Added `GET /api/fde/system/ha-status` (`portal_only=True` 404 isolated), Kustomize Active-Active PostgreSQL overlay (`replicas: 2`, `RollingUpdate`, PSS Restricted preserved), and HA topology badges in `fde-ui`.
- **POSIX process-group kill safety fix (`v2/fde/worker_runtime.py`)**:
  - Fixed P0 Linux/POSIX bug in `terminate_process_tree(pid)` where calling `os.killpg(os.getpgid(pid), SIGKILL)` on a child sharing the caller's process group killed the entire console server / GitHub Actions runner process group; now checks `target_pgid > 1 and target_pgid != os.getpgrp()` before calling `os.killpg`, falling back safely to `os.kill(pid, SIGKILL)`.
- **Read-only legacy retirement audit (`scripts/audit_legacy_retirement.py`)**:
  - Added non-destructive inventory script quantifying legacy M1/Feishu surface and anchored conformance tests ahead of explicit owner sign-off.

## [v2.5.0] - 2026-12-26

### Zero-Crate Rust `bandi-edge` Binary, Policy-Clamped Read-Only MCP Host, Docling MIT Bridge & Dual-Scale UX
- **Zero-dependency native Rust edge binary (`rust/bandi-edge/`, `v2/fde/edge_bridge.py`)**:
  - Built `#![forbid(unsafe_code)]`, zero-external-crate (`404 KB` LTO-stripped native executable, zero PyO3/FFI) CLI providing air-gapped offline verification of `fde-handover-bundle-v1` & ALCOA+ `fde-compliance-pack-v1` ZIPs (`verify-bundle` with pure-Rust FIPS 180-4 SHA-256, RFC 1951 DEFLATE, CRC-32, Zip Slip/Bomb caps, `events.jsonl` hash-chain & zero-external-link HTML validation), streaming SHA-256 (`sha256`), streaming CJK-safe PII/secret/path scanning (`scan-pii`, zero raw PII echoed), and streaming CSV preflight (`scan-csv` with honest `sampled_only`).
  - Added `v2/fde/edge_bridge.py` with 100% schema-identical pure-Python stdlib fallback whenever the native binary is absent, plus `GET /api/fde/system/edge-status`.
- **Policy-clamped read-only MCP tool host & optional MIT Docling bridge (`v2/fde/mcp_readonly_host.py`, `v2/fde/docling_bridge.py`, `v2/console/fde_routes_v25.py`)**:
  - Added 4 strictly jailed, plugin-policy-clamped read-only tools (`edge_pii_csv_scan`, `readonly_sqlite_inspect` with `?mode=ro` + `PRAGMA query_only=ON` + write/DDL blocking, `readonly_git_inspect`, `readonly_docling_parse`) exposed via `GET .../tools/catalog` & `POST .../tools/run`, automatically emitting canonical `ToolReceipt v1.0` previews (`command_digest` + `artifact_sha256`).
  - Added optional local MIT Docling sidecar bridge (`BANDI_DOCLING_URL`, fail-closed on public URLs for L2/L3 engagements) with zero-ML pure-stdlib fallback for `.docx`/`.xlsx`/`.pptx`/`.pdf`/`.md`/`.csv`/`.json` (anti-XXE & Zip Bomb guarded, pre-write PII scrubbed, optional `apply_to_ledger=True` via `POST .../intake/document`).
- **Dual-scale governance tier & non-dev 3-step delivery wizard (`v2/fde/governance_tier.py`, `fde-ui/src/components/QuickDeliveryWizard.tsx`, `fde-ui/src/components/ReadonlyToolsDrawer.tsx`)**:
  - Added `solo_fast` ↔ `enterprise_strict` per-engagement switching (`GET/POST .../governance-tier`) with 4 hard-coded immutable `IRON_GUARDRAILS` (attempting to disable any raises `403 iron_guardrail_immutable`).
  - Added lazy-loaded 3-step delivery wizard (`4.77 kB` gzip) and read-only tools sandbox drawer (`2.72 kB` gzip) in `fde-ui`, keeping the main bundle at **`108.91 kB` gzip** (`<= 163.02 kB` budget) with zero CLS impact.

## [v2.4.0] - 2026-12-26

### Enterprise Security Base, Modern Python ASGI Runtime & Dual-Frontend UX Overhaul
- **Unified security primitives & P0 bug elimination (`v2/fde/security_primitives.py`, `v2/fde/observability_lite.py`, `v2/fde/http_app.py`)**:
  - Unified CJK-safe phone/ID/secret/unanchored-path scrubbing across `plugin_mount`, `worker_spi`, `ac_worker`, and `external_receipts`; added `BANDI_CA_BUNDLE` enterprise custom CA support (fail-closed on missing/invalid bundle) and automatic loopback/private-net `ProxyHandler({})` isolation.
  - Fixed `GET /api/fde/engagements/{eid}/plugins` HTTP 500 `NameError`, preserved real authenticated `actor.actor_label` in write-log completions, enforced universal `413 payload_too_large` + `Connection: close` on oversize POST bodies, decoupled `BoundedConsoleHTTPServer.wait_for_drain()` from idle Keep-Alive sockets, added mtime-based token file hot-reload, converted `local_readonly_tools._tool_search_text` to line-by-line streaming, removed shadowed duplicate `record-evidence` route, and decoupled `v2/fde/http_app.py` from legacy `v2.console.tasks`/`policy` via `observability_lite.py`.
- **Enterprise HA, rate-limiting, SIEM, incremental index & storage seam**:
  - Added `v2/fde/rate_limit.py` (per-IP sliding-window 429 + `Retry-After` on auth & Portal invite brute-force), `v2/fde/siem_sink.py` (optional fail-open scrubbed JSONL/Webhook SIEM emitter), Windows lock backoff/timeout in `fs_lock.py`, narrowed `index_cache.compute_source_fingerprint` (ignoring high-churn `ac-runs`/`context-ledger`/`eval-runs`) + O(1) `upsert_engagement_index`, thin `v2/fde/repository.py` (`StateRepository` / `FileStateRepository`), K8s/Helm `portal replicas: 2` + `preStop` hooks, and moved `lark-oapi` to optional `[legacy-feishu]` extra.
- **Modern Python ASGI runtime, streaming upload, real SSE & OIDC PKCE + ES256 (`v2/fde/asgi_app.py`, `v2/fde/browser_auth.py`, `v2/fde/sso_oidc.py`)**:
  - Added FastAPI/Starlette + Uvicorn ASGI runtime (`scripts/fde_server.py` default, `--legacy-http` fallback) with selective GZip, zero-OOM 64 KiB streaming multipart Portal upload (`POST /api/portal/uploads/stream` + `receive_upload_from_path`), native real SSE worker event stream (`GET .../jobs/{run_id}/stream`), browser handover ZIP download (`POST .../handover-bundle/download`), OpenAPI 3.1 (`GET /api/fde/openapi.json`), `ES256` ECDSA JWKS verification, `HttpOnly` cookie sessions + `X-FDE-CSRF`, Enterprise OIDC Auth Code + PKCE (`S256`), and SMB single-use loopback bootstrap URLs.
- **Dual-frontend polish, route code-splitting & missing UI closure (`fde-ui/`, `fde-portal/`)**:
  - `fde-ui`: Fixed missing `--ink-dim`/`.error-banner`/`.kv`/`.muted`/`.mono`/`.toast__action` CSS tokens & `@media (max-width: 820px)` breakpoints, removed duplicate `<Panel>` wrapper on `PluginMountPanel`, added `CommandPalette` focus trap + scroll lock, role-gated `TeamGovernancePanel` operator fetch, added `portal_base_url` in `InvitationsPanel`, split routes via `React.lazy` reducing main bundle from `158.38 kB` to **`108.61 kB` gzip**, upgraded `AcWorkerPanel` to native SSE + polling backoff, added search/filter bar, pure-SVG telemetry charts, browser ZIP download, and lazy `GovernanceExtrasPanel` (`EvalRun`, `Patrol Config`, `L3 Acceptance`, `Change Quota`).
  - `fde-portal`: Switched uploads to streaming multipart with automatic fallback, added 3-guardrail `GoLiveRejectBox` (approver turn + ≥10-char reason + irreversible confirm modal), fixed 401 session-expired loop, added CR approve/reject confirm modal, replaced raw `l3_acceptance=false` strings with executive Chinese status labels, and kept `App.tsx` at `595` lines (`< 600`) and `101.77 kB` gzip (`<= 107.17 kB`).

## [v2.3.0] - 2026-12-26

### Local L3 Reasoning Adapter, Dual-Frontend Plugin/Governance Visibility & Client Portal Sanitized Attestation
- **Local OpenAI-compatible reasoning model hardening (`v2/fde/local_executor.py`, `v2/fde/ac_worker.py`)**: Added stdlib `<think>...</think>` reasoning-block stripping (`strip_reasoning_blocks`) and `BANDI_LOCAL_LLM_REASONING_EFFORT` (`none | low | medium | high`) passthrough with zero `ollama` Python dependency, plus raised `ac-ai-review` read-only tool loop `max_steps` from 2 to 4 for real multi-step local models (verified live on single-GPU RTX 5070 8 GB `qwen3:8b` with 8 mounted Rubrics via `ac-ai-review --require-llm`, and paired with external ToolForge deterministic pharma micro-tools reducing sealed 32-task blind redlines from `5 -> 0` and raising pass rate `37.50% -> 84.38%`).
- **Dual-frontend lightweight governance visibility (`fde-ui/`, `fde-portal/`)**:
  - `fde-ui`: Added `PluginMountPanel.tsx` inside `OverviewView.tsx` (mounted pack hashes, `requires_local_only` lock, `ToolReceipt v1.0` verified/blocking counts, corrupt/untrusted alerts), enhanced `AcWorkerPanel.tsx` (`verifier_mode`, `applied_rubric_ids`, and `plugin_drift_between_exec_and_review` badges), and extended `VendorGovernancePanel.tsx` for `tool_run` receipt import & display; lazy-loaded `VendorGovernancePanel` to keep main chunk at `158.38 kB` gzip (`<= 163.02 kB` budget).
  - `fde-portal`: Added separate read-only sanitized endpoint `GET /api/portal/attestation` (`v2/portal/http_api.py`) + calm `GovernanceAttestationCard` (`fde-portal/src/portalPages.tsx`), exposing strictly whitelisted pack IDs/versions/hashes, `LOCAL ONLY` lock, compliance profile, and aggregate receipt counts while leaving `GET /api/portal/engagement` and client approval `snapshot_sha256` 100% untouched (zero internal Rubric body or vendor governance leaks; main chunk `100.78 kB` gzip `<= 107.17 kB`).
- **3-way schema sync & traceability**: Extended `openspec/contracts/fde-api-v1.0.schema.json` and `scripts/check_fde_schema_sync.py` with optional `plugin_mount` subdomain and Portal `EngagementView` isolation guard; added `R-FDE-V23-LOCAL-ATTESTATION` to `docs/requirements-map.json` (`72/72` 100% tracked coverage).

## [v2.2.0] - 2026-12-26

### Minimal Core Plugin Mount Slots, ToolReceipt v1.0 & System-Prompt Rubric Review
- **Kernel plugin mount & four-eyes trust registry (`v2/fde/plugin_mount.py`)**: Added kernel-side `trusted-plugins.json` (`reviewed_by != actor` SoD), single-lock immutable `plugins/snapshots/<sha>.json` + atomic `plugins/active-mount.json` pointer (immune to UI `SolutionManifest` overwrites), fail-closed raw-byte SHA-256 verification, monotonic `requires_local_only` enforcement across `dispatch_bridge`/`worker_spi`/`worker_runtime`, physical `local_executor` tool schema & execution clamping, 3-tier Rubric byte caps (`3 KB / 12 KB / 16 KB`), four-eyes `plugins-unmount`, and `GET /api/fde/engagements/<eid>/plugins`.
- **Anti-fake-green `ToolReceipt v1.0` (`v2/fde/external_receipts.py`)**: Added `tool_run` receipt ingestion (`receipt-import --kind tool_run --run-scope ...`) with pre-write strict JSON (no duplicate keys) and recursive key+value PII/secret/host-path rejection before writing `raw/`, canonical `command_digest` recomputation, structured `negative_control` verification against trusted plugins, `WARN`→`unverified` & `BLOCK`/redline→`rejected` release gate blocking, and frozen import-time binding snapshots for historical stability after unmounts/upgrades.
- **System-prompt Rubric injection & explicit `ac-ai-review` (`v2/fde/ac_worker.py`)**: Injects mounted Rubrics strictly via dedicated `system_prompt` (never mixed into `<untrusted_artifact>` user payloads), adds `scripts/fde.py ac-ai-review [--require-llm]`, detects execution-vs-review `active_bundle_sha256` drift, and preserves 100% golden v2.1.0 backward compatibility for unmounted engagements.
- **Compliance, backup & CI hardening**: Wired plugin snapshots and `tool_run` receipts into `handover_bundle.py` ALCOA+ packs and `airgap_ops.py` backup drills; pinned `qlheric/dsh-eight-step-gate` in `.github/workflows/ci.yml` and achieved `71/71` (100%) requirements traceability coverage; verified with **3,654 unit tests passed (4 skipped, 0 failed)** and zero new third-party dependencies.

## [v2.1.0] - 2026-12-26

### Dynamic Module Workbench, Unified Motion Language, Bounded Async WorkerRuntime & Pluggable Worker SPI
- **Phase 0 stabilization & allowed-workspaces whitelist**: Eliminated 1Hz root re-renders (`ClockBadge`), fixed list navigation double-flash and cross-project draft bleed (`key={engagement_id}`), added `GET /api/fde/allowed-workspaces` opaque read-only workspace selector, replaced `window.confirm` with native `<dialog>` modals across `fde-ui` & `fde-portal`, and added true drag-and-drop upload in `fde-portal`.
- **Phase 1 Dynamic Module Workbench IA & Chinese copy overhaul**: Re-architected `fde-ui` into Global Domain (`待我处理` Attention Inbox / `全部项目` / `全局治理`) + 4 Project Workstations (`01 态势总览` / `02 资料与需求` / `03 AI 工位与证据` / `04 发布与签收`), introduced Dark Cockpit `<WorkspaceModule>`, MEL gate split, WHO checklists, `SlideOverSheet` drawers, and `ToastHost`; verified via 1st Claude Code high-effort read-only UX review.
- **Phase 2 Unified dual-frontend motion language & Node CDP perf gates**: Pinned `motion@12.43.0` offline with async `LazyMotion` (`domAnimation` + `strict`) and `<MotionConfig reducedMotion="user">`, shipped 9 state-change motion patterns (`NumberTicker`, `SlidingIndicator`, compositor progress, drag-to-dismiss sheets), and added automated contract + real-Chrome Node CDP perf gates (`fde-ui` CLS `0.000018`, P95 `2.8ms`, gzip `155.69 KiB`; `fde-portal` CLS `0.000299`, P95 `4.2ms`, gzip `97.05 KiB`).
- **Phase 3 Bounded async `WorkerRuntime`, pluggable `Worker SPI`, cross-family AI review & sandboxed prototype preview**:
  - Added `v2/fde/worker_runtime.py` (isolated `ThreadPoolExecutor`, disk state machine `.job.json` + monotonic `events.jsonl`, atomic cancel-before-commit & child process tree cleanup, restart orphan `interrupted` recovery, Windows NTFS locked reads, bounded short-long poll `wait_ms <= 4000` with `< 50ms` `drain_event` fast-exit) and `v2/fde/worker_spi.py` (`LocalDeterministicAdapter`, `LocalModelReadonlyAdapter`, L1-only fail-closed `ExternalL1Adapter`).
  - Shipped read-only archaeology + draft ARD (`POST .../archaeology`), true cross-family read-only AI review (`POST .../ai-review`, `review-artifact.md` + SHA-256 + `events.jsonl` independent target + split AI/human four-eyes badges), offline safe HTML prototype preview (`HTMLParser`-based zero-external-link CSP injection + `<iframe srcDoc sandbox="allow-scripts">` with no `allow-same-origin` + quick feedback promotion), CLI `ac-job-{start,tail,cancel}`, and Alma collapsible Transcript UI.
  - Verified with **3,646 unit tests passed (4 skipped, 0 failed)**, **9/9 real-Chrome Node CDP E2E suites passed**, 2nd Claude Code high-effort read-only audit (10/10 findings resolved), and all schema/supply-chain/policy/eight-step gates exit 0.

## [v2.0.0] - 2026-12-25

### Context-Engineered Repo Intake, Constrained AC AI Worker Loop & Stage-Focused Workbench
- **Structured 4-layer business context ledger & impact back-check (`v2/fde/context_ledger.py`)**: Independent `context-ledger.json` sidecar (zero-invasive to `engagement.json`, strictly excluded from `fde-portal`) tracking `raw_sources`, three-state knowledge (`business_facts` / `assumptions` / `open_questions`), `confirmed_records`, existing `system_interfaces` (fail-closed `approval_policy_required` for `write_action`), rapid interactive `prototypes` + client feedback promotion, and automatic AC `impact_alerts` when facts are revised or questions resolved.
- **Strictly read-only jailed repository intake (`v2/fde/repo_intake.py`, `fde intake-repo`)**: Reuses `local_readonly_tools` secret/directory blocklists and symlink-escape prevention to scan target local repos (`README`, `PRD`, `docs/specs/**`, `openspec/specs/**`, `evals/*.json`, JUnit XML, `zhclean` / `zh-agent-bench` receipts, OpenAPI/MCP contracts) into SHA-256 preview drafts or deduplicated `context-ledger.json` entries (human-in-the-loop only; never mutates target repo or auto-locks ARD).
- **Context-constrained AC AI worker loop (`v2/fde/ac_worker.py`, mounted directly on zero-legacy `v2/fde/http_app.py`)**: Assembles deterministic `context_sha256` task bundles per AC, routes via `dispatch_bridge` (`deterministic_workspace_check` / `local_readonly_loop` / L1-only `external_cli_receipt`, fail-closed on Draft and L2/L3 cloud dispatch), enforces dual SoD (`self_review_forbidden` + `same_family_review_forbidden`) with hash-chained `events.jsonl` signoffs, verifies `execution_sha256` against tampering, and promotes only approved runs to AC-bound internal `Evidence`.
- **Stage-focused `fde-ui` & 3-way schema sync**: Added `ContextLedgerPanel.tsx` (in `03 需求` with Repo Intake, pre-lock soft warnings & per-AC dispatch trigger), `AcWorkerPanel.tsx` (in `04 证据`), stage-focused progressive disclosure in `OverviewView.tsx` (`02 作战台`), `scripts/fde_cli/v20_cmds.py`, and 3-way schema/Portal-isolation guards in `scripts/check_fde_schema_sync.py`.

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
