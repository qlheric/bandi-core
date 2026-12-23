## ADDED Requirements

### Requirement: Fail-Closed RBAC, Scope Subset Delegation, and Non-Spoofable Identity (v0.7 Security Hardening)
系统 MUST 在 `v2/fde/team_auth.py`、`v2/console/fde_routes_common.py` 与 `v2/console/fde_routes_governance.py` 强制执行最小权限与 fail-closed 身份校验：`fde_lead` 仅可管理 `{fde, reviewer, auditor}` 且禁止创建或撤销 `tenant_admin` / `fde_lead`；带 `engagement_scopes` 的操作员仅可管理非空子集范围；缺失 `_console_actor` 时写路由 MUST 拒绝并返回 401/PermissionError，读路由在 `require_read_auth=True` 时拒绝且仅在 `require_read_auth=False` 时返回最低权限 `reviewer`；非 `master_token` 身份（命名操作员与 SSO）MUST 强制绑定已鉴权令牌邮箱且禁止请求体冒名覆盖；敏感路由（`include_internal=true` 交接导出、`standard` CR 定级、`operators` 列表、`security-status` 拓扑）MUST 实施分级角色保护。

#### Scenario: Scoped lead cannot escalate role or escape engagement scope
- **WHEN** 绑定 `engagement_scopes=["eng-a"]` 的 `fde_lead` 尝试创建 `tenant_admin`、空 scope 操作员或包含 `eng-b` 的操作员
- **THEN** 系统 MUST 拒绝并返回 403（`forbidden` / `engagement_scope_forbidden`）。

### Requirement: Windows-Safe Identifier Validation and Strict OIDC Enforcement
系统 MUST 通过 `v2/fde/store.py` 的 `validate_safe_id` 统一拒绝包含 `/`、`\`、`..`、`:`（含 Windows 盘符相对路径如 `C:foo`）与 Windows 保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`）的标识，并配合 `resolve().is_relative_to` 兜底路径归属；`v2/fde/sso_oidc.py` 在 `oidc_hs256` 模式下 MUST 同时要求非空 `BANDI_SSO_ISSUER` 与 `BANDI_SSO_AUDIENCE`，且默认角色映射 MUST 不包含 `tenant_admin`。

#### Scenario: Drive-relative ID or unconfigured OIDC issuer rejected fail-closed
- **WHEN** 传入 `C:foo` 或 `CON` 作为 `engagement_id`/`evidence_id`，或 `oidc_hs256` 模式缺失 `BANDI_SSO_ISSUER` / `BANDI_SSO_AUDIENCE`
- **THEN** 标识校验 MUST 抛出 `ValueError`（HTTP 400），OIDC 校验 MUST 返回 `None`（HTTP 401）。

### Requirement: Independent Verifiable Agent Evaluation and ARD-Anchored Evidence Freshness
系统 MUST 在 `v2/fde/agent_routing.py` 的 `candidate → verified` 晋级路径中禁止操作人自审（`reviewed_by == actor` 返回 `self_review_forbidden` / HTTP 409）并强制提供 64 位 `eval_artifact_sha256`（HTTP 入口禁止传任意宿主路径 `eval_artifact_path`），默认基线卡 MUST 标注 `origin="baseline_seeded"` 与 `eval_backed=false`；所有 Evidence 写入路径（`writer.record_evidence`、`index_review.save_review` 及 `portal/admin.set_evidence_visibility`）MUST 保留 `ard_version` 与 `ac_digests` 锚点，当 ARD 修订改动某条 AC 内容后，旧证据 MUST 标记 `stale_after_ard_revision=true` 且不再计入 AC 覆盖率、L1 阶梯与 `ready` 态 GoLivePacket；`v2/fde/api.py` MUST 输出三段交付门禁 `delivery_gates`（`client_approved` / `release_ready` / `operate_ready` 及阻塞原因）与 `ard_revision_ahead_of_published`。

#### Scenario: Revising AC invalidates prior evidence even after visibility toggle
- **WHEN** 证据完成登记并经 `set_evidence_visibility` 切换为 `client` 后，ARD 新版本修改该 AC 的 `statement` 或 `verification`
- **THEN** 该证据 MUST 保持 `ac_digests` 锚点、被标记 `stale_after_ard_revision=true`、不再计入覆盖率且被 `upsert_packet(..., status="ready")` 拒绝。

### Requirement: Transactional Event-Log Rollback, Deadlock-Free Backup Drill, Latest-Run Rollout, and v0.7 Schema Contract
系统 MUST 在同一把跨进程锁内同步业务 JSON 与 `events.jsonl` 并在事件追加失败时回滚业务文件；`v2/fde/airgap_ops.py` 备份 MUST 按与 Portal 写路径一致的锁序（`portal.lock → .fde.lock`）运行，恢复演练 MUST 实测校验 Portal 发布指针与已封存快照 SHA-256；`v2/fde/poc_shadow.py` MUST 强制 `stage="canary"` 提供 `1..25` 的 `canary_pct` 且每阶段以最新批次记录为准（最新失败/停机撤销该阶段与下游就绪状态）；`v2/fde/change_quota_realism.py` MUST 区分 `exhausted`（`>=`）与 `exceeded`（`>`）并在用尽即要求重谈，L6 MUST 仅看最新复盘结论；系统 MUST 通过 `openspec/contracts/fde-api-v0.7.schema.json` 对主数组（`acceptance`/`evidence`/`ard.acceptance`/`linked_tasks`/`ac_trace`）与 `delivery_gates` 实施元素级契约校验。

#### Scenario: Tampered Portal snapshot fails restore drill and newer shadow failure revokes rollout readiness
- **WHEN** 备份包内某 Engagement 的已发布 Portal 快照内容与文件名 SHA-256 不一致，或 `shadow` 阶段出现更新的 `fail`/`stop_triggered` 批次
- **THEN** `verify_and_restore_drill` MUST 返回 `drill_passed=false` 并报告 `corrupt_items`，`summarize_shadow_readiness` MUST 将 `shadow_gate_ready` 置 `false` 并阻断进入 `canary`。
