# Spec Delta

## MODIFIED Requirements

### Requirement: 内部工作台阶段驱动下一动作牵引条与快捷命令面板（v1.5.0）
`fde-ui` MUST 在项目详情顶部基于后端 `delivery_gates.release_blockers`、`engagement.stage` 与主动式驱动器给出的环境真伪缺口（`fidelity_gaps`）提供确定性的下一步推进牵引条（`NextActionBar`），并提供 `Ctrl+K` 快捷检索面板（`CommandPalette`）支持跨项目、视图与主题切换。

#### Scenario: 基于阻塞项给出下一步直达动作
- **WHEN** 操作员打开任一未放行项目（如 `draft` 或存在 `ard_not_locked` / `ac_uncovered` / `release_unpublished` 阻塞）
- **THEN** `NextActionBar` MUST 如实映射当前首要阻塞项与直达按钮（绝不将未通过门禁误判为就绪），点击即可跳转至对应处理视图。

#### Scenario: 环境真伪缺口在牵引条中显性提示
- **WHEN** 某项目所有 AC 已覆盖但后端环境真伪缺口汇总存在未验证维度（如缺少全量数据或冷开首屏验证）
- **THEN** `NextActionBar` MUST 显示醒目的未验证环境提醒提示，避免操作员将仅在演示小库下通过的局部状态误判为生产全量已验。

### Requirement: Context-Constrained AC Worker Dispatch, Cross-Family Review, and Evidence Promotion
The system SHALL provide a zero-legacy AC worker lifecycle (`v2/fde/ac_worker.py`) exposed consistently across HTTP and CLI (`bandi deliver` / `ac-dispatch`) supporting `local_patch_proposal` with bounded Docker options under `dispatch_bridge` data-level policies, enforcing cross-family independent-actor SoD review and domain-level rework preparation, and promoting only approved runs with verified artifact hashes and `fidelity` metadata into internal AC-bound `Evidence`.

#### Scenario: L2/L3 fail-closed data level and cross-family SoD enforcement
- **WHEN** an `L2` or `L3` engagement attempts `external_cli_receipt` dispatch
- **THEN** `dispatch_ac_run` fails closed with `data_level_blocked`
- **AND** when reviewing a completed run built by model family `F`, choosing a reviewer from family `F` or the same `dispatched_by` actor is rejected with `same_family_review_forbidden` or `self_review_forbidden`

#### Scenario: Approved AC run promotes to internal AC-bound Evidence
- **WHEN** a completed AC run passes cross-family independent review (`decision="approved"`) with intact `artifact_sha256`
- **THEN** `review_ac_run` appends a hash-chained `signoff.recorded` (`scope="deliverable"`) event to `events.jsonl`
- **AND** `promote_ac_run_to_evidence` records an `internal` AC-bound `Evidence` entry via `writer.record_evidence` carrying validated `fidelity` metadata with server-derived `verified_by_runner`, whereas unapproved or tampered runs are rejected fail-closed

#### Scenario: CLI ac-dispatch supports local_patch_proposal and Docker options
- **WHEN** an operator invokes `scripts/fde.py ac-dispatch` or `bandi deliver` with `--mode local_patch_proposal` and Docker runner/targets flags
- **THEN** the CLI MUST forward the patch edits and Tier-1 Docker options into the sandboxed AC worker without requiring ad-hoc Python wrapper scripts

### Requirement: Stage-Focused Workbench UI and Optional Subdomain Contract Isolation
`fde-ui` SHALL expose stage-focused panel disclosure in `OverviewView`, context ledger + repo intake + pre-lock warnings in `ArdView`, and AC worker dispatch/direct patch import (lazy-loaded)/review/promotion/pack-apply guidance in `EvidenceView`, while `context_ledger`, `ac_runs_summary`, `fidelity_summary`, and `harness_next` remain optional non-required subdomains strictly excluded from `fde-portal`.

#### Scenario: Three-way schema sync and portal isolation preserved
- **WHEN** `scripts/check_fde_schema_sync.py` and `node scripts/check_frontend_budgets.mjs` run
- **THEN** `context_ledger`, `ac_runs_summary`, `fidelity_summary`, and `Evidence.fidelity` align across `fde-api-v1.0.schema.json` properties, `fde-ui/src/types.ts`, and `v2/fde/api.py`, remain absent from `required`, remain absent from `fde-portal/src/types.ts`, and keep both frontend gzip budgets within limits
