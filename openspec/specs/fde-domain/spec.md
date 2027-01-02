# fde-domain Specification

## Purpose

定义班底 FDE（Forward Deployed Engineer）交付内核的领域对象、文件优先存储、门禁派生、模板目录与跨进程并发安全边界。

## Requirements

### Requirement: File-First Domain Storage and Cross-Process Safety
系统 MUST 以 `<data_dir>/fde/` 下的 JSON/JSONL 文件为唯一真相源（D-031），且 MUST 保证多线程与双进程（内部 Console 18086 与客户 Portal-only 18087）共享同一 `data_dir` 时的写入原子性与互斥性。

#### Scenario: Concurrent writes under shared data_dir
- **WHEN** 多个线程或独立进程并发写入同一 Engagement 或 Portal 业务状态
- **THEN** 系统 MUST 通过 `v2/fde/fs_lock.py` 的跨进程文件锁串行化读写，并通过 UUID 唯一临时文件 + `fsync` + `os.replace` 原子落盘，不残留 `.tmp` 文件且不丢失更新。

### Requirement: Engagement Lifecycle and Derived Gates
系统 MUST 按 D-043 将内部五段（`phase0`～`phase4`）与客户四步（`requirements`/`poc`/`privatization`/`handover`）作为唯一生命周期投影，并只读派生 Discovery / Capability Matrix / Handover Drill 三块门禁摘要。

#### Scenario: Gate file corrupt or missing
- **WHEN** 任一门禁文件缺失
- **THEN** 对应门禁摘要为 `null`，不阻断旧行为。
- **WHEN** 最新版本门禁文件损坏或形状非法
- **THEN** 系统 MUST 返回 `status="corrupt", ready=false, blocked_reasons=["gate_file_corrupt"]`（fail-closed），且不拖垮其它门禁块或列表接口。

### Requirement: Engagement Data Level Authority
系统 MUST 将 Engagement 的 `data_level`（L1/L2/L3，未定级按 L3）作为云端模型派单的唯一权威；L2/L3 禁止派云端模型（D-007）。

#### Scenario: Cloud dispatch guard with engagement binding
- **WHEN** 任务绑定了 `engagement_id` 且所属 Engagement 为 L2/L3 或无法读取
- **THEN** 派单闸门 MUST 拒绝路由至云端模型。

### Requirement: Template Catalog Governance
系统 MUST 按 D-048 / D-049 提供三级模板契约（`pattern` / `accelerator` / `certified_solution`）与版本化不可变文件存储（`v2/fde/template_store.py`）；`eligible` 仅为契约评估，不自动认证或修改 `level`。

#### Scenario: Immutable template version conflict
- **WHEN** 重复保存相同 `(template_id, version)` 且规范化内容不同
- **THEN** 存储层 MUST 拒绝覆盖并返回 `version_conflict`。

### Requirement: Production Write Loop and D-003 Intake Gate
系统 MUST 通过 `v2/fde/writer.py`、`scripts/fde.py` 与内部 Console token 保护 API 提供 Engagement 新建/激活、ARD 建版/锁版、Evidence 登记/作废与 GoLivePacket 组装；Engagement 从 `draft` 激活进入 `discovery` 前 MUST 校验 D-003 四项准入（`nda_ref` / `sow_ref` / `client_dri` / `compliance_path`），缺失时拒绝激活并保持 `draft`。

#### Scenario: Missing D-003 intake fields block activation
- **WHEN** 调用 `activate_engagement` 或 `POST /api/fde/engagements/{eid}/activate` 时缺少任一必填准入项
- **THEN** 系统 MUST 返回 `intake_incomplete`（HTTP 409）且不改变 `Engagement.stage`。

### Requirement: Task-to-AC-to-Evidence Traceability
系统 MUST 支持班底任务（`v2/console/tasks.py`）绑定 `engagement_id` 与 `ac_ids`，在 `engagement_detail` 中只读派生 `linked_tasks` 与 `ac_trace`，并仅允许 `done` 或 `verified` 状态的绑定任务经 `promote_task_to_evidence` 转为 `visibility="internal"` 的 Evidence（不自动公开/不自动发布）。

#### Scenario: Incomplete task cannot be promoted to evidence
- **WHEN** 尝试将 `todo` / `running` / `failed` 状态的任务转为 Evidence
- **THEN** 系统 MUST 拒绝并返回 `invalid_state`（HTTP 409）。

### Requirement: SolutionManifest Governance (D-014 / D-015 / D-038)
系统 MUST 为每个 Engagement 提供文件优先的 `SolutionManifest`（`<engagement_dir>/solution-manifest.json`，`v2/fde/solution_manifest.py`），校验交付版本与 `core_version` 的 SemVer、定制层级（`L0`/`L1`/`L2`/`L3`）、扩展清单与回滚引用；`upgrade_supported` MUST 由 `customization_tier != "L3"` 严格派生（L3 Fork 不承诺跟随核心升级）；文件损坏时 MUST fail-closed 返回 `status="corrupt"` 而不拖垮详情接口。

#### Scenario: L3 fork disables core upgrade support regardless of input
- **WHEN** 保存或校验 `customization_tier="L3"` 的 `SolutionManifest`（即使输入显式传入 `upgrade_supported=true`）
- **THEN** 系统 MUST 将 `upgrade_supported` 固定派生为 `false`。

### Requirement: Offline Verifiable Handover Bundle (D-036 / D-038)
系统 MUST 通过 `v2/fde/handover_bundle.py`、`scripts/fde.py` 与内部 token 保护路由提供离线交接 ZIP 归档导出与独立离线验真；默认导出 MUST 脱敏并排除内部证据、邀请/会话/OTP/凭据；损坏的 `SolutionManifest` 或 `events.jsonl` MUST 拒绝导出；离线验真 MUST 防 Zip Slip/Zip Bomb 并逐文件与整包校验 SHA-256 及事件哈希链。

#### Scenario: Tampered handover bundle fails offline verification
- **WHEN** 交接包内任一成员被改动字节、被夹带未声明文件或含 `../` 路径穿越成员
- **THEN** `verify_handover_bundle` MUST 拒绝并抛出 `BundleError`（`integrity_error` 或 `unsafe_archive`）。

### Requirement: Data Lifecycle, Legal Hold, and Desensitized Pattern Extraction (D-047 / D-048 / D-049)
系统 MUST 通过 `v2/fde/data_lifecycle.py` 提供 Engagement 级 Legal Hold（损坏时 fail-closed 视作启用）与受控彻底删除（强制二次确认、Legal Hold 硬阻塞、脱敏删除存证 `deletion-ledger.jsonl`）；并通过 `v2/fde/template_extract.py` 支持从 Engagement 一键脱敏沉淀 `level="pattern"` 模板（匿名化 `customer_ref`，绝不自动认证或升级）。

#### Scenario: Legal hold blocks engagement purge
- **WHEN** Engagement 启用了 Legal Hold 或 `legal-hold.json` 已损坏，调用 `purge_engagement`
- **THEN** 系统 MUST 拒绝删除并抛出 `LifecycleError`（`legal_hold_active` / `legal_hold_corrupt`），目录保持完好。

### Requirement: Multi-FDE Named Identity and Role-Based Access Control (D-012 / D-013)
系统 MUST 通过 `v2/fde/team_auth.py` 在兼容既有主 `X-Console-Token` 的前提下支持命名操作员令牌（仅落盘 SHA-256 哈希，撤销即失效）；`auditor` / `reviewer` 角色 MUST 被禁止执行内部写操作（403 `forbidden`），普通 `fde` 角色 MUST 被禁止执行紧急变更 `/emergency-lead` 首签（403 `forbidden`，仅 `fde_lead` / `tenant_admin` 或兼容主令牌可签）。

#### Scenario: Regular FDE denied emergency lead signoff
- **WHEN** 角色为 `fde` 的命名操作员令牌尝试调用 `POST /api/fde/engagements/{eid}/change-requests/{cr_id}/emergency-lead`
- **THEN** 服务端 MUST 返回 403 `forbidden` 且不改变 CR 状态。

### Requirement: POC Contract 14-Day Gate and ShadowRun Readiness Ledger (D-006 / D-043 / D-044 / D-046)
系统 MUST 通过 `v2/fde/poc_shadow.py` 强制 `POC Contract` 默认 14 天上限（超期须显式延期审批人与理由）且至少含 1 条预先证伪条件、由客户 DRI 与 FDE Lead 联合落定决策；`ShadowRun` append-only 账本 MUST 仅在存在 `stage="shadow"`、`verdict="pass"`、`critical_errors==0`、`stop_triggered=false` 且 `rollback_tested=true` 记录时派生 `shadow_gate_ready=true`，损坏时 fail-closed。

#### Scenario: POC extension over 14 days without approval rejected
- **WHEN** 创建 `duration_days > 14` 且未提供 `extension_approved_by` 或 `extension_reason` 的 `POC Contract`
- **THEN** 系统 MUST 拒绝并返回 `extension_approval_required`（HTTP 409）。

### Requirement: Data Opportunity Map before ARD (D-029)
系统 MUST 通过 `v2/fde/data_opportunity.py` 提供文件优先的 Data Opportunity Map（`<engagement_dir>/data-opportunity-map.json`），结构化记录客户数据源的 `system_type`、`data_level`（缺省按 `L3` fail-closed）、`access_mode`、`quality_score`（1..5）、`opportunity_score`（1..5）、业务痛点与阻塞项，并只读派生 `ready_for_ard`、`highest_data_level` 与优先级排序；文件损坏时 MUST fail-closed 返回 `status="corrupt"`。

#### Scenario: Missing data_level defaults to L3 fail-closed
- **WHEN** 保存数据源未显式指定 `data_level`
- **THEN** 系统 MUST 将其规范化为 `L3`，并使 `highest_data_level` 为 `L3`。

### Requirement: Seven-Dimension Scorecard, Adoption, and Operate 30/60/90d Reviews (D-035 / D-033 / D-037)
系统 MUST 通过 `v2/fde/value_operate.py` 提供七维验收记分卡（`ac`/`dod`/`adoption`/`value`/`risk_compliance`/`operability`/`economics`，逐维校验 `score`、证据等级 `E0`–`E4` 与三类门 `hard_gate`/`scorecard`/`post_launch_review`）、至少 1 条 Goodhart 护栏、Adoption 成熟度（`assisted`/`supervised`/`autonomous`）及 Operate 监控/回归/漂移/SLA/回滚配置；`operate_readiness` MUST 仅在监控、回归集、漂移检测、SLA 与回滚手册全部就位时为 `true`；上线后价值与采用复盘 MUST 追加写入 append-only `post-launch-reviews.jsonl`（`30d`/`60d`/`90d`）。

#### Scenario: Missing monitoring or regression blocks operate readiness
- **WHEN** 保存记分卡时 `monitoring_enabled=false` 或 `regression_suite_ref` 为空
- **THEN** `operate_readiness` MUST 派生为 `false`，且列出具体缺失项。

### Requirement: Four-Stage Progressive Rollout Guard (D-046)
系统 MUST 在 `v2/fde/poc_shadow.py` 中支持四段渐进灰度（`sandbox_replay` → `shadow` → `canary` → `full_cutover`）：`canary` 必须先有 `shadow` 达标且 `canary_pct` 在 1..25 之间；`full_cutover` 必须先有 `canary` 达标；当动作标记为 `high_risk_irreversible=true` 时，系统 MUST 拒绝自动 `full_cutover` 并返回 `irreversible_full_cutover_forbidden`（HTTP 409）。

#### Scenario: High-risk irreversible action blocked from full cutover
- **WHEN** 尝试记录 `stage="full_cutover"` 且 `high_risk_irreversible=true`（或既有影子/金丝雀批次已标记高风险不可逆）
- **THEN** 系统 MUST 拒绝并返回 `irreversible_full_cutover_forbidden`（HTTP 409）。

### Requirement: Operator Engagement-Level Scope Isolation (D-012)
系统 MUST 支持在 `v2/fde/team_auth.py` 中为命名操作员绑定 `engagement_scopes` 白名单（空列表保持全范围向后兼容）；当操作员绑定了非空 `engagement_scopes` 时，访问白名单外的 Engagement（无论 GET 还是 POST）MUST fail-closed 返回 403 `engagement_scope_forbidden`，且 `GET /api/fde/engagements` 仅返回其授权范围内的项目。

#### Scenario: Scoped operator denied cross-engagement access
- **WHEN** 仅授权 `engagement_scopes=["eng-a"]` 的命名操作员请求 `GET /api/fde/engagements/eng-b` 或对 `eng-b` 发起任意 POST 写操作
- **THEN** 服务端 MUST 返回 403 `engagement_scope_forbidden`，且 `GET /api/fde/engagements` 响应不包含 `eng-b`。

### Requirement: 10% Change Quota Renegotiation and Realism Ladder Honesty (D-004 / D-019)
系统 MUST 通过 `v2/fde/change_quota_realism.py` 只读派生 D-004 10% 变更配额消耗（超限时 `renegotiation_required=true`，仅 `fde_lead`/`tenant_admin` 或主令牌可签认范围重谈刷新基线；配置损坏时 fail-closed），并按 D-019 严格逐级派生 L0–L6 真实度阶梯；在无独立 DBA 签认的真实 L3 脱敏回放前，`l3_acceptance` MUST 为 `false` 且真实度阶梯绝不可越过 L3 假绿跳级。

#### Scenario: Realism ladder never skips unverified L3 even when shadow passes
- **WHEN** Engagement 的 `ARD` 已锁定且 `ShadowRun` 硬门已通过，但尚无独立 DBA 签认的真实 L3 回放
- **THEN** `derive_realism_ladder` MUST 停留在 `L2`（`next_level="L3"`, `l3_acceptance=false`），同时独立暴露 `shadow_ready_independent=true`。

### Requirement: Enterprise OIDC/SSO Identity Mapping Adapter (D-045)
系统 MUST 通过 `v2/fde/sso_oidc.py` 提供默认关闭（fail-closed）的私有化 SSO 身份映射适配器；启用 `oidc_hs256` 模式时 MUST 常量时间校验 HS256 JWT 签名、`iss`、`aud`、`exp`、`nbf` 并硬拒绝 `alg=none` 及未在白名单内的角色声明，解析成功后产出标准 `ActorContext`（自动继承角色 SoD 与 `engagement_scopes` 项目级隔离）。

#### Scenario: JWT alg=none or expired token rejected fail-closed
- **WHEN** 请求携带 `alg=none`、篡改签名、已过期或角色不在内部白名单的 `Authorization: Bearer` 令牌
- **THEN** `resolve_sso_actor` MUST 返回 `None`，服务端返回 401 `unauthorized`。

### Requirement: Controlled Secret Provider (Env / File / Vault KV2) (D-045)
系统 MUST 通过 `v2/fde/secret_provider.py` 为私有化部署提供统一秘密解析接口，支持 `env`、Docker/K8s Secret 挂载 `file` 与 HashiCorp `vault_kv2` 后端；缺失配置、路径非法或 Vault 请求失败时 MUST fail-closed 抛出 `SecretProviderError`，且异常与日志中绝不回显明文秘密或 Vault Token。

#### Scenario: Vault failure fails closed without leaking token
- **WHEN** `vault_kv2` 后端返回 403/404 或网络不可达
- **THEN** 系统 MUST 抛出 `SecretProviderError` 且异常文本不包含 `VAULT_TOKEN` 或明文密钥。

### Requirement: Air-Gapped Installer Bundle and Backup Restore Drill (D-045 / D-047)
系统 MUST 通过 `v2/fde/airgap_ops.py` 提供离线气隙部署包构建与独立验真（逐文件与整包 SHA-256、防 Zip Slip/Zip Bomb、严禁夹带 `.env`/私钥/`var/` 客户数据），以及一致性数据备份与沙箱恢复演练（验证 `events.jsonl` 哈希链、Portal 快照与 `SolutionManifest`，绝不覆盖源生产目录）。

#### Scenario: Tampered backup or airgap bundle fails verification
- **WHEN** 离线气隙包或数据备份包内任一成员被篡改字节或夹带路径穿越条目
- **THEN** `verify_airgap_bundle` / `verify_and_restore_drill` MUST 拒绝并返回明确失败状态。

### Requirement: Machine-Executable JSON Schema Contract Compliance (SDD)
系统 MUST 在 `openspec/contracts/fde-api-v0.5.schema.json` 维护核心 FDE API 投影的 JSON Schema 契约，并通过自动化契约测试校验真实 `engagement_detail` 输出符合契约且畸形载荷必被拒绝。

#### Scenario: Missing required field fails JSON Schema contract check
- **WHEN** 契约校验输入缺少 `engagement`、`realism_ladder` 或 `change_quota` 必填字段，或包含非法枚举值
- **THEN** JSON Schema 校验器 MUST 抛出 `ValidationError`。

### Requirement: Five-Role AI Agent Capability Routing and Lifecycle Promotion (D-022 / D-024)
系统 MUST 通过 `v2/fde/agent_routing.py` 维护 D-024 五大固定岗位（`fde_lead`/`discovery_ard`/`builder`/`independent_reviewer`/`ops_handover`）与 D-022 `AgentCard` 状态机（`candidate → verified → active → degraded → retired`）；`candidate` 严禁直接跃迁为 `active` 且必须提供有效评测记录（`pass_rate >= 0.85`、`eval_suite_ref`、`reviewed_by`）方能晋级为 `verified`；自动路由与人工 pin MUST 仅选 `active` 员工、强制 `L2`/`L3` 数据仅路由至 `deployment="local"` 本地员工，并在 `independent_reviewer` 岗位强制回避 `builder` 所属模型家族（`same_family_review_forbidden`）。

#### Scenario: Candidate agent cannot skip verification or bypass cross-family review guard
- **WHEN** 尝试将 `candidate` 直接跃迁为 `active`，或将 `independent_reviewer` 路由/pin 至与 `builder_model_family` 相同的模型家族
- **THEN** 系统 MUST 拒绝并返回明确错误码（`invalid_transition` / `same_family_review_forbidden`）。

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

### Requirement: Five-Role Capability Packs and Read-Only SuperBrain Mounting (D-023 / D-024)
系统 MUST 通过 `v2/fde/capability_packs.py` 定义 D-024 五大固定岗位（`fde_lead`/`discovery_ard`/`builder`/`independent_reviewer`/`ops_handover`）的显式能力包（工具白名单、禁止动作、`readonly_only`、`requires_cross_family_review` 与确定性 `pack_sha256`）；`independent_reviewer` 岗位 MUST 拒绝写类任务（`role_readonly_violation`）；知识挂载 MUST 只读复用 `v2/knowledge/superbrain.py`（仅写指针与哈希，绝不复制知识正文、绝不写回 vault），在离线或缺失目录时优雅降级为 `knowledge_status="unavailable"`。

#### Scenario: Independent reviewer blocked from write tasks and knowledge mounted read-only
- **WHEN** 向 `independent_reviewer` 校验 `requested_write=true` 或 `task_type="code"`，或调用 `mount_role_pack` 挂载 SuperBrain 知识指针
- **THEN** 写任务 MUST 被拒绝并抛出 `role_readonly_violation`；挂载产物 MUST 仅包含只读指针且不含知识库原文，离线时降级为 `unavailable`。

### Requirement: Capability-Routed Real Console Dispatch Enforcement (D-001 / D-003 / D-022 / D-023)
系统 MUST 通过 `v2/fde/dispatch_bridge.py` 将岗位能力包与 `agent_routing.select_agent_for_role` 真实接入 `POST /api/dispatch` 与 `POST /api/fde/engagements/{eid}/dispatch-plan`：处于 `draft` 态的 Engagement MUST 被拒绝派单（403 `draft_engagement_dispatch_forbidden`）；操作员越权向 `engagement_scopes` 外的项目派单 MUST 返回 403 `engagement_scope_forbidden`；`L2`/`L3` 权威密级下仅允许路由至 `deployment="local"` 且执行器为严格本地隔离通道（`worker:local-*`，遵循 TASK-059 绝不恢复 `ollama:*`）的员工，无 `fde_role` 或云端执行器 MUST 继续被 403 `data_level_blocked` 拦截，且后台执行前 `_execution_data_level_blocker` MUST 复核同一口径。

#### Scenario: Active L3 engagement dispatches to local isolated worker while draft and same-family review stay blocked
- **WHEN** 对激活态 L3 项目通过 `POST /api/dispatch` 指定 `fde_role="builder"` 与 `fde_role="independent_reviewer"`（附 `builder_model_family="local_qwen"`）
- **THEN** `builder` MUST 解析至 `worker:local-qwen-airgap` 并入队，`independent_reviewer` MUST 自动跨家族解析至 `worker:local-deepseek-reviewer`；对 `draft` 项目或同家族 pin MUST 返回 403/409。

### Requirement: Versioned Deterministic EvalRun Ledger and Cryptographic Evidence/Promotion Loop (D-022 / D-028 / D-038)
系统 MUST 加固 `v2/eval/runner.py` 路径边界（拒绝 `:` 并以 `is_relative_to` 防兄弟目录逃逸），并通过 `v2/fde/eval_evidence.py` 提供基于 `v2.eval.runner.run_case` 的不可变版本化 `EvalRun` 账本（`eval-runs/<run_id>.json` + `eval-runs/index.jsonl`）、确定性 `failure_clusters`、基线回归 `regression_diff` 与真实磁盘字节 `artifact_sha256` 验真；自动转内部 `Evidence`（锚定 `ard_version`/`ac_digests`）与凭 `EvalRun` 晋级 `AgentCard` 至 `verified` MUST 验真磁盘 SHA-256、拒绝未全通/含 `UNKNOWN`/相对基线回归/篡改产物/错配员工与自审；HTTP `POST /api/fde/engagements/{eid}/eval-runs` MUST 将工作区严格囚禁在项目目录内，且 `promote-agent` 仅允许 `fde_lead`/`tenant_admin`；系统 MUST 通过 `openspec/contracts/fde-api-v0.8.schema.json` 校验 `eval_summary` 契约。

#### Scenario: Regressed or tampered EvalRun blocked from evidence auto-recording and agent promotion
- **WHEN** EvalRun 相对同套件基线出现新增失败用例或磁盘 JSON 被篡改 1 字节
- **THEN** 系统 MUST 标出 `regression_detected=true` 与 `failure_clusters`，拒绝 `auto_record_evidence` 与 `promote_agent_with_eval_run`（返回 `eval_not_passed` / `eval_regression_detected` / `integrity_error`）。

### Requirement: Scope-Isolated Multi-Engagement Portfolio Operating View (D-011 / D-012 / D-035)
系统 MUST 通过 `v2/fde/portfolio.py` 与 `GET /api/fde/portfolio` 提供跨项目经营驾驶舱聚合视图，汇总阶段分布、密级分布、三段交付门禁（`client_approved`/`release_ready`/`operate_ready`）、真实度阶梯分布（诚实暴露 `l3_real_acceptance_count`）、风险计数与按 `P0 > P1 > P2` 排序的 `attention_queue`；聚合过程 MUST 严格按操作员 `engagement_scopes` 白名单过滤（绝不泄露越权项目的存在、ID、客户名或计数），且单项目数据损坏 MUST fail-isolated 记入 `corrupt_engagements` 而不拖垮全盘驾驶舱。

#### Scenario: Scoped operator portfolio excludes unauthorized engagements and isolates corrupt projects
- **WHEN** 仅授权 `engagement_scopes=["eng-a"]` 的操作员访问 `GET /api/fde/portfolio`，或全盘视图中存在单个 `engagement.json` 损坏的项目
- **THEN** scoped 操作员响应 MUST 仅包含 `eng-a` 且不含其他项目标识；全盘视图 MUST 正常返回 200 并把损坏项目归入 `corrupt_engagements` 与 `P0` 行动队列。

### Requirement: Operate Automated Regression Patrol and Sanitized Alerting (D-028 / D-037 / D-041)
系统 MUST 通过 `v2/fde/operate_patrol.py`、`POST/GET /api/fde/engagements/{eid}/patrol*` 与 `POST /api/fde/portfolio/patrol`（仅 `fde_lead`/`tenant_admin`）支持项目级与全授权组合级自动回归巡检；巡检工作区 MUST 严格囚禁在 `engagement_dir` 内（拒绝 `..`、盘符与绝对路径）；每次巡检 MUST 复用 `v2/fde/eval_evidence.py` 生成不可变 `EvalRun` 与 64 位磁盘字节 `artifact_sha256` 并追加至 `patrol-runs.jsonl`；检出阈值未达、基线回归、Operate 复盘漂移或紧急变更复盘逾期时 MUST 标为 `alert` 且仅经 `v2/portal/notifier.py` 发送纯脱敏元数据（绝不外发客户名或文件内容）；配置文件损坏时 MUST fail-closed 报 `status="corrupt"` 与 `alert_active=true`；系统 MUST 通过 `openspec/contracts/fde-api-v0.9.schema.json` 校验 `patrol_summary`。

#### Scenario: Regression during patrol triggers sanitized alert without leaking customer secrets
- **WHEN** 巡检工作区产物退化导致通过率下降并相对基线回归，调用 `run_engagement_patrol`
- **THEN** 巡检记录 MUST 标为 `status="alert"`、`regression_detected=true`，发出的通知载荷 MUST 仅含脱敏元数据（`engagement_id`/`action`/`object_id`/`result`）且不包含客户名称或产物正文。

### Requirement: Immutable Template Reuse Ledger, Product Feedback, and Human-Gated Stepwise Promotion (D-048 / D-049)
系统 MUST 通过 `v2/fde/template_lifecycle.py` 与 `/api/fde/catalog-lifecycle/{reuse,feedback,promote}`（与只读 `/api/fde/templates` 严格解耦）提供模板演进闭环：所有变更 MUST 校验递增 SemVer 并落盘为新的不可变版本（绝不覆写既有版本）；复用记账 MUST 校验 `customer_ref` 为脱敏匿名代号（拒绝邮箱、手机号与空白）且操作员具备目标 `engagement_id` 权限，且复用与产品回流操作 MUST 保持原 `level` 不变；模板升格 MUST 仅允许 `fde_lead`/`tenant_admin` 执行单步升格（`pattern → accelerator`、`accelerator → certified_solution`），强制目标等级满足 `template_catalog.evaluate_template` 硬门（`eligible=true`）并强制独立复核人（`reviewed_by != actor`，禁自审）。

#### Scenario: Template promotion enforces contract gate, single step, and independent reviewer
- **WHEN** 尝试向 `customer_ref` 写入邮箱、尝试从 `pattern` 跳级至 `certified_solution`、在未满足契约门禁时升格、或由操作人自审升格
- **THEN** 系统 MUST 拒绝并返回对应错误码（`pii_in_customer_ref` / `invalid_promotion_step` / `promotion_blocked` / `self_review_forbidden`），既有模板版本字节保持不变。

### Requirement: Unified Delivery and Strict Privatization Preflight Gate (v1.0.0-rc · D-038 / D-045 / D-047)
系统 MUST 通过 `v2/fde/preflight.py`、`GET /api/fde/system/preflight`（仅 `fde_lead`/`tenant_admin`）与 `scripts/fde.py preflight` 提供只读、确定性、fail-closed 的一键上线预检报告，覆盖 8 项核心核查（`v1.0` JSON Schema 契约、`sso_and_secrets`、AI 员工卡完整与零 `ollama:*` 残留、D-023 五岗位能力包、模板库完整性、私有化部署制品与运维总册、组合健康及可选单项目发布就绪度与 `events.jsonl` 哈希链）；在 `strict_privatization=true` 模式下，主令牌来自本地默认文件或 SSO 未配置完整 MUST 判 `fail`（`ready=false`，CLI 退出码 `2`）；预检报告 MUST 绝不回显明文令牌/密钥，严格遵守操作员 `engagement_scopes` 边界，并诚实暴露 `l3_acceptance` 状态。

#### Scenario: Strict privatization preflight fails closed without secrets/SSO and blocks out-of-scope access
- **WHEN** 在缺失环境变量/Secret 文件主令牌或未启用 OIDC/SSO 时执行 `fde.py preflight --strict-privatization`，或 `scoped` 操作员请求越界项目的 `/api/fde/system/preflight?engagement_id=...`
- **THEN** 预检 MUST 返回 `ready=false` 与 CLI 退出码 `2`（且报告绝不包含明文密钥），越界 HTTP 请求 MUST 返回 403 `engagement_scope_forbidden`。

### Requirement: Pre-GA Execution Dispatch Hardening Invariants (v1.0.0 GA)
系统 MUST 在 `POST /api/dispatch` 传入 `fde_role` 时强制绑定 `engagement_id` 并拒绝与安全路由计划冲突的显式 `executor`（409 `executor_conflict`）；`independent_reviewer` MUST 硬筛选 `readonly_only=true`、启用只读任务白名单并要求 `builder_model_family` 或 `exclude_families`；`agent_routing` 注册入口 MUST 拒绝 `ollama:*` 与非 `worker:local-*` 本地执行器，执行前复核 MUST 再次核验目标本地卡仍处于 `active` 且满足生效密级。

#### Scenario: Explicit executor conflict or degraded local agent fails closed
- **WHEN** 派单显式传入与 `fde_role` 计划冲突的 `executor`，或本地隔离员工卡在排队期间降级为 `degraded`
- **THEN** 系统 MUST 返回 `409 executor_conflict` 并在执行前拦截该任务，绝不绕过跨家族或密级硬门。

### Requirement: Pre-GA EvalRun Promotion Binding and Baseline Verification (v1.0.0 GA)
`promote_agent_with_eval_run` MUST 同时校验 `verdict == "PASS"`、零失败/未知用例、无基线回归与非空匹配的 `target_agent_id`；截断套件缺失基线 PASS 用例 MUST 记入 `missing_baseline_cases` 并判 `regression_detected=true`；指定与自动基线均 MUST 经单次读盘 SHA-256 验真且损坏即 fail-closed，`index.jsonl` MUST 原子写盘，静态参数校验 MUST 发生于落盘之前。

#### Scenario: Failing, unbound, or truncated EvalRun blocked from promotion
- **WHEN** 凭非 PASS、未绑定 `target_agent_id` 或删减基线 PASS 用例的 EvalRun 晋级员工，或篡改历史基线文件
- **THEN** 系统 MUST 拒绝并返回 `eval_evidence_required` / `agent_mismatch` / `eval_regression_detected` / `integrity_error`。

### Requirement: Pre-GA Operations Scope Isolation, Template Attestation, and Preflight Honesty (v1.0.0 GA)
`portfolio`、`operate_patrol` 与 `preflight` 单项目核查对空名单 `allowed_engagements=[]` MUST 按零授权项目 fail-closed；`patrol-runs.jsonl` MUST 逐条校验结构与状态一致性，先原子落盘再 fail-open 通知并显式告警子系统异常；模板演进 MUST 强制无前导零 SemVer、最新基线 CAS 防分叉、NFKC 白名单脱敏、复用去重、规范化防自审及两阶段复核（`POST /api/fde/catalog-lifecycle/review`）；`preflight` MUST 实测 `BANDI_CONSOLE_TOKEN_FILE` 可读非空与 Schema 结构，缺失 `events.jsonl` 时绝不宣称哈希链完好。

#### Scenario: Empty allowlist, unreadable token file, and missing events.jsonl fail closed without false green
- **WHEN** 传入 `allowed_engagements=[]`，或 `BANDI_CONSOLE_TOKEN_FILE` 不可读，或在缺失 `events.jsonl` 时运行预检
- **THEN** 组合与巡检 MUST 仅作用于 0 个项目，不可读令牌文件 MUST 判 `fail`，缺失事件链在严格模式 MUST 判 `fail`、常规模式 MUST 判 `warn`。

### Requirement: Private Isolated Local OpenAI-Compatible Worker Bridge (v1.1.0 · D-007 / TASK-059)
系统 MUST 通过 `v2/fde/local_executor.py` 为 `worker:local-*` 执行器提供私有化本地 OpenAI-compatible 推理执行桥与只读 `/v1/models` 健康探针，并接入 `ConsoleApp._make_job_worker`；端点校验 MUST fail-closed 拦截公网主机、已知云端模型域名、云元数据地址（`169.254.0.0/16`）、内嵌凭据 URL 与已退役 `ollama:*`，默认仅允许回环地址（仅在显式配置白名单时允许 RFC1918 私网地址），且绝不执行模型返回文本中的任意命令或泄露 API 密钥。

#### Scenario: Local L3 worker executes against private loopback OpenAI-compatible endpoint while cloud endpoints fail closed
- **WHEN** L3 任务经 `worker:local-qwen-airgap` 指向回环 `http://127.0.0.1:<port>/v1` 执行，或尝试将本地执行器配置指向 `https://api.openai.com/v1` / `http://169.254.169.254/v1`
- **THEN** 回环私有端点 MUST 正常完成推理并返回结构化结果（及隔离工作区内只读输出产物），任何公网/云端/元数据端点 MUST 被 fail-closed 拒绝并返回 `unsafe_endpoint`。

### Requirement: Enterprise OIDC RS256 JWKS Verification and Startup Secret Bridge (v1.1.0 · D-045)
系统 MUST 在 `v2/fde/sso_oidc.py` 中提供纯标准库 `BANDI_SSO_MODE=oidc_rs256` 非对称验签（支持离线静态 JWKS 文件 `BANDI_SSO_JWKS_FILE` 与受控 HTTPS/回环 JWKS URL `BANDI_SSO_JWKS_URL`、`kid` 精确匹配、>=2048 位 RSA 模长硬门与严格抗 `alg=none`/HS256 算法混淆）；同时 MUST 通过 `v2/fde/secret_provider.py` 与 `v2/console/auth.py` 打通 `env` / `secret_file` / `vault_kv2` 启动期主令牌与 SSO 密钥加载（失败即 fail-closed，绝不静默降级为本机明文文件）。

#### Scenario: RS256 token verified by offline JWKS while alg confusion and weak keys are rejected
- **WHEN** 使用 2048 位 RSA 私钥签发带 `kid` 的 RS256 JWT 并通过 `BANDI_SSO_JWKS_FILE` 鉴权，或尝试用 `HS256`/`alg=none`/弱密钥/篡改载荷绕过
- **THEN** 合法 RS256 令牌 MUST 解析出对应角色与 `engagement_scopes` 的 `ActorContext`，全部伪造或混淆令牌 MUST 被 fail-closed 拒绝返回 `None`。

### Requirement: Full HTTP, CLI, Preflight, and UI Parity for Two-Party Review and EvalRun Evidence (v1.1.0)
系统 MUST 提供 `POST /api/fde/engagements/{eid}/eval-runs/{run_id}/record-evidence`、CLI 子命令（`eval-record-evidence`、`template-review`、`local-probe`、`preflight --probe-local-llm`）及 `fde-ui` 对应操作面板（`TemplateLifecyclePanel` 两阶段复核签认与严格模式勾选、`EvidenceView` EvalRun 一键补登记内部证据），确保全部终审加固能力在 HTTP、CLI 与前端工作台口径完全一致。

#### Scenario: Operator completes two-party review and standalone EvalRun evidence promotion via HTTP and CLI
- **WHEN** 独立复核人通过 `template-review` 或 `/api/fde/catalog-lifecycle/review` 签认后由发起人启用 `require_verified_review` 升格，或通过 `eval-record-evidence` / `/eval-runs/{run_id}/record-evidence` 为已验真全通批次补登记 AC 证据
- **THEN** 模板升格 MUST 记录 `verified_two_party` 与 64 位凭证摘要，补登记证据 MUST 锚定 `ard_version`/`ac_digests` 且对未全通/篡改批次返回 409。

### Requirement: Cloud-Native Health Probes and Desensitized Prometheus Metrics (v1.2.0 · D-045)
系统 MUST 通过 `v2/console/observability.py` 在内部 Console 监听提供免鉴权脱敏 `GET /healthz` 与 `GET /readyz` 探针，并在内部读鉴权保护下提供符合 Prometheus Text Exposition 0.0.4 格式的 `GET /metrics`（仅输出聚合计数与状态指标，严禁包含 PII、客户名、`engagement_id`、路径或凭据）；Portal-only 监听 MUST 维持 TASK-070 隔离边界，仅暴露 `/portal/healthz` 与 `/portal/readyz`。

#### Scenario: Probes and metrics enforce auth boundaries without leaking sensitive fields
- **WHEN** 客户端无令牌访问 Console `GET /healthz`、`GET /readyz` 与 `GET /metrics`，或在 `portal_only` 模式下访问 `/portal/healthz` 与 `/metrics`
- **THEN** Console `/healthz` 与 `/readyz` MUST 返回极简脱敏 JSON 且不含密钥或绝对路径，Console `/metrics` 无令牌时 MUST 返回 401、带合法令牌时 MUST 返回 Prometheus 纯文本且不含客户名或 `engagement_id`，`portal_only` 下 `/portal/healthz` MUST 返回 200 而 `/metrics` MUST 返回 404。

### Requirement: Restricted Kubernetes/Helm Deployment Baseline and Offline Supply-Chain CI (v1.2.0 · D-045)
系统 MUST 提供符合 Pod Security Standards Restricted 基线（`runAsNonRoot`、`readOnlyRootFilesystem`、`allowPrivilegeEscalation: false`、`drop: [ALL]`、Default-Deny `NetworkPolicy` 及 `patrol-portfolio`/`backup-create` `CronJob`）的 `deploy/k8s/` 与 `deploy/helm/bandi-fde/` 清单，并提供纯标准库离线核查脚本 `scripts/check_supply_chain.py`（校验 `uv.lock`、`package-lock.json` 与部署安全基线）及 `.github/workflows/ci.yml`。

#### Scenario: Supply-chain and K8s baseline verifier passes offline and catches unsafe config
- **WHEN** 在离线环境下运行 `scripts/check_supply_chain.py`，或向临时副本注入 `readOnlyRootFilesystem: false` / 明文凭据
- **THEN** 仓库基线 MUST 退出 0 通过全部核查，被破坏基线的副本 MUST 返回非零退出码并定位违规项。

### Requirement: Disposable SQLite Read-Only Index Projection Cache (v1.2.0 · D-031)
系统 MUST 通过 `v2/fde/index_cache.py` 在 `<data_dir>/fde/.index/fde_index.sqlite3` 提供严格服从 D-031 的可丢弃 SQLite 只读索引投影缓存：`<data_dir>/fde/` 文件永远为唯一真相源；指纹失配或索引缺失/损坏时，只读查询 MUST 无副作用回退文件直读（绝不在 GET 中写盘）；提供 CLI（`index-status`/`index-rebuild`/`index-verify`/`index-drop`）与受鉴权 HTTP 接口，且备份归档 MUST 排除 `.index/`。

#### Scenario: Stale, corrupt, or deleted SQLite index falls back transparently to file truth without side effects
- **WHEN** 删除或篡改 `<data_dir>/fde/.index/fde_index.sqlite3`，或直接修改 `engagement.json` 使文件指纹漂移后调用 `list_engagements` 或 `GET /api/fde/engagements`
- **THEN** 查询结果 MUST 与文件真源直读完全一致且不向磁盘写入任何文件；执行 `rebuild_index` 后 SQLite 索引 MUST 重新命中并通过 `verify_index_parity` 零差异校验。

### Requirement: Strict Cloud Data-Level Policy Closure for Unbound Tasks (v1.2.0 · D-007)
`v2/console/policy.py` 的 `cloud_dispatch_blocker` MUST 对携带 `engagement_id`、`tenant_id` 或 `customer` 任一客户归属标识但未定级的任务按 L3 fail-closed 拒绝派云模型；当启用 `BANDI_STRICT_CLOUD_DATA_LEVEL=1`（私有化部署基线默认启用）或显式 `strict_unclassified=True` 时，MUST 同时拒绝无归属未定级遗留任务派云；`preflight` MUST 新增 `cloud_data_level_policy` 检查项，未配置时显式 `warn`、严格私有化模式下显式禁用（`=0`）时判 `fail`。

#### Scenario: Strict cloud policy and customer-scoped task metadata block unclassified cloud dispatch
- **WHEN** 启用 `BANDI_STRICT_CLOUD_DATA_LEVEL=1` 时调用 `cloud_dispatch_blocker({})`，或在常规模式下调用 `cloud_dispatch_blocker({"tenant_id": "t1"})` / `cloud_dispatch_blocker({"customer": "ACME"})`
- **THEN** 闸门 MUST 全部返回非空拒绝原因；开启严格策略且显式标注 `data_level="L1"` 时 MUST 放行。

### Requirement: ClamAV Daemon Acceleration via clamdscan and clamd INSTREAM (v1.3.0 · D-045)
Portal 上传扫描器 MUST 在保持 `v2/portal/scanner.py` 原有 `clamscan` 行为与静态卫生约束不变的前提下支持 `clamdscan --fdpass` 守护进程模式（通过 `PORTAL_SCANNER_MODE=clamdscan` 或识别 `clamdscan` 可执行名），并 MUST 通过独立纯标准库模块 `v2/portal/clamd_scanner.py` 支持 TCP `clamd` `zINSTREAM` 协议直连与 `zPING` 探活；`clamd` 地址校验 MUST 默认仅放行回环（仅显式允许私网时放行 RFC1918）且硬拦截公网与 `169.254.0.0/16` 元数据地址，所有连接、超时或协议异常均 MUST fail-closed。

#### Scenario: clamdscan fdpass and loopback clamd INSTREAM scan clean, infected, and reject unsafe targets
- **WHEN** 配置 `PORTAL_SCANNER_MODE=clamdscan` 构造命令，或配置回环 `PORTAL_SCANNER_CLAMD_ADDR` 扫描干净/染毒文件，或配置公网/云元数据 `clamd` 地址
- **THEN** `clamdscan` 命令 MUST 包含 `--fdpass`，回环 `zINSTREAM` MUST 准确返回 `"clean"` / `"rejected"` 且无子进程冷启动开销，公网或元数据地址 MUST fail-closed 拒绝并返回 `invalid_config`。

### Requirement: Offline Single-File Desensitized HTML Handover Report (v1.3.0 · D-036 / D-038)
系统 MUST 通过 `v2/fde/handover_report.py`、受鉴权只读端点 `GET /api/fde/engagements/{eid}/handover-report` 与 CLI `handover-report` 导出纯内联零外链单文件 HTML 客户交付与验收报告；报告 MUST 仅包含白名单客户可见信息（排除 `visibility="internal"` 证据、邮箱、密钥、OTP 与服务器绝对路径），全量执行 HTML 转义防 XSS、附带报告内容 SHA-256 指纹与诚实 `l3_acceptance`/`dba_reviewed` 声明，在 `SolutionManifest` 或 `events.jsonl` 损坏时 MUST fail-closed 拒绝生成。

#### Scenario: HTML handover report strips internal evidence, escapes XSS, and blocks corrupt state
- **WHEN** 对包含内部证据、潜在 HTML/Script 注入字符与客户可见证据的 Engagement 导出离线 HTML 报告，或在 `events.jsonl` 被篡改后尝试导出
- **THEN** 正常导出的单文件 HTML MUST 不含任何外部 URL/内部证据/未转义 `<script>` 标签并带有效 64 位 SHA-256 指纹；损坏状态 MUST 被 fail-closed 拒绝。

### Requirement: Second Built-In Read-Only Accelerator Template and SLA Triage Engine (v1.3.0 · D-048 / D-049)
系统 MUST 通过 `v2/fde/sla_triage_accelerator.py` 提供第二类内置只读诊断能力（日志与 SLA 漂移只读诊断引擎 `analyze_sla_logs`，脱敏采样输入并输出延迟漂移、错误聚类与只读回滚/止血检查清单，严禁执行生产写操作）及内置模板目录种子（`pg-readonly-index-advisor` 与 `readonly-log-sla-triage`）；种子入库 MUST 严格遵守 D-048/D-049 诚实原则，以 `level="pattern"` 草案保存且绝不伪造客户复用证据。

#### Scenario: Read-only SLA triage detects latency drift and seeds honest pattern templates
- **WHEN** 向 `analyze_sla_logs` 输入含基线与漂移期延迟/错误的脱敏日志样本，并执行 `seed_builtin_templates`
- **THEN** 引擎 MUST 确定性检出 SLA 漂移与根因聚类且返回 `readonly_only=true`，种子模板 MUST 以 `level="pattern"` 与空 `reuse_evidence` 通过 `template_catalog.validate_template`。

### Requirement: Zero-External-Data Internal Shadow Dogfooding Harness (v1.3.0 · D-019)
系统 MUST 通过 `v2/fde/shadow_dogfood.py`、CLI `dogfood-run` 与脚本 `scripts/smoke_v13_internal_dogfood.py` 提供基于 `bandi-core` 自身、零外部客户数据的隔离全链路 Shadow Dogfooding 自举演练；单次演练 MUST 在独立沙箱目录完整验证立项激活、Data Opportunity、ARD 锁定、三门禁、SolutionManifest、POC、EvalRun、Shadow/Canary 灰度、七维记分卡、Portal 快照发布、离线 HTML 报告、交接包验真、D-031 索引对账、备份恢复演练、Operate 巡检与 Preflight，且 MUST 诚实维持 `l3_acceptance=false` 与 `dba_reviewed=false`。

#### Scenario: Internal shadow dogfood completes all lifecycle stages cleanly without touching production data
- **WHEN** 在独立沙箱目录运行 `run_internal_shadow_dogfood` 或 `fde dogfood-run --sandbox <dir> --json`
- **THEN** 全部演练步骤 MUST 返回 `passed=true`，离线报告/交接包/备份沙箱演练/SQLite 索引对账全通过，且报告显式确认 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`。

### Requirement: 零外部数据一键 Demo 沙箱与离线展示契约（v1.4.0）
系统 MUST 提供独立的一键沙箱 Demo 准备脚本（`scripts/demo_v14_sandbox.py` 与 CLI `fde demo-prepare`），以及零外部网络依赖的静态交互展示页（`docs/showcase/index.html`）与可探索架构图（`docs/showcase/architecture.html`），确保对外展示与现场演示全程不依赖公网资源、不接触真实客户数据且诚实披露系统边界。

#### Scenario: 一键生成隔离沙箱 Demo 与脱敏摘要
- **WHEN** 运维或 FDE 执行 `fde demo-prepare --sandbox <EMPTY_DIR> --json` 或 `scripts/demo_v14_sandbox.py`
- **THEN** 系统 MUST 在独立空沙箱内运行 15 步零外部数据内部 Shadow Dogfooding，生成并通过独立验真的离线 HTML 报告与离线 ZIP 交接包，输出脱敏摘要（不含宿主机私有凭证，强制 `zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`）；若目标沙箱非空 MUST fail-closed 报错拒绝覆盖。

#### Scenario: 离线展示页与架构图零外链及安全卫生
- **WHEN** 客户、评审员或社区开发者在断网/气隙环境打开 `docs/showcase/index.html` 或 `docs/showcase/architecture.html`
- **THEN** 页面 MUST 零外部脚本/样式/字体外链（无 `http://`/`https://` 资产加载）、零真实密钥与宿主机本地路径泄露、明确标注 `l3_acceptance=false` 与 `dba_reviewed=false` 诚实边界，并在桌面（1440px）与移动视口（320–768px）下保持无横向滚动溢出与完整交互可用。

#### Scenario: 开源安全与协作治理件完整在位
- **WHEN** 外部贡献者或安全评审员检查仓库根级治理文件
- **THEN** `SECURITY.md`、`CONTRIBUTING.md` 与 `docs/showcase/demo-playbook.md` MUST 在位且明确披露凭据零落仓纪律、数据密级 fail-closed 边界、OpenSpec SDD 变更流程与八步质量门禁命令。

### Requirement: 双前端沉稳浅金属质感体系与零持久化双主题切换（v1.5.0）
内部工作台（`fde-ui`）与客户验收门户（`fde-portal`）MUST 默认采用低眩光沉稳浅金属视觉主题（移除全屏 CRT 扫描线与荧光网格），支持用户一键切换至深枪铁暗色主题，且 MUST 不引入任何 `localStorage` / `sessionStorage` / 外部字体或 CDN 依赖。

#### Scenario: 默认沉稳浅金属渲染与纯内存主题切换
- **WHEN** FDE 或客户打开 `fde-ui` 或 `fde-portal`
- **THEN** 界面默认呈现低眩光浅钛金属工作区与高可读字阶（无 CRT 扫描线），点击主题切换按钮后即时切换 `[data-theme="dark"]` 深枪铁模式，且全源码零 `localStorage`、零 `console.*`（Portal）、零外部 URL。

### Requirement: 内部工作台阶段驱动下一动作牵引条与快捷命令面板（v1.5.0）
`fde-ui` MUST 在项目详情顶部基于后端 `delivery_gates.release_blockers`、`engagement.stage` 与主动式驱动器给出的环境真伪缺口（`fidelity_gaps`）提供确定性的下一步推进牵引条（`NextActionBar`），并提供 `Ctrl+K` 快捷检索面板（`CommandPalette`）支持跨项目、视图与主题切换。

#### Scenario: 基于阻塞项给出下一步直达动作
- **WHEN** 操作员打开任一未放行项目（如 `draft` 或存在 `ard_not_locked` / `ac_uncovered` / `release_unpublished` 阻塞）
- **THEN** `NextActionBar` MUST 如实映射当前首要阻塞项与直达按钮（绝不将未通过门禁误判为就绪），点击即可跳转至对应处理视图。

#### Scenario: 环境真伪缺口在牵引条中显性提示
- **WHEN** 某项目所有 AC 已覆盖但后端环境真伪缺口汇总存在未验证维度（如缺少全量数据或冷开首屏验证）
- **THEN** `NextActionBar` MUST 显示醒目的未验证环境提醒提示，避免操作员将仅在演示小库下通过的局部状态误判为生产全量已验。

### Requirement: Client Portal 前端模块化拆解与安全契约零退化（v1.5.0）
`fde-portal` MUST 将非核心页面渲染与工具函数拆出 `App.tsx`（保持 `App.tsx < 600` 行），同时完整保留客户四步阶段条、AC 快照 SHA 绑定、Go-Live 邮箱 OTP 内存清零及登出后清 CSRF 全部安全契约。

#### Scenario: Portal 模块化后全部安全守护与浏览器 E2E 通过
- **WHEN** 执行 `test_portal_static.py`、`test_portal_otp_ui.py` 与 `tests/e2e/` 浏览器 E2E
- **THEN** 全部静态源码安全守护、OTP 流程与 7/7 Chrome 端到端测试 MUST 100% 通过。

### Requirement: 有界并发 HTTP 运行时与优雅排空关停（v1.6.0）
Console 与 Portal HTTP 服务 MUST 运行于有界工作线程池并配置 socket 请求超时，支持优雅排空（draining）关停，避免无界线程耗尽与滚动发布中断在途写操作。

#### Scenario: 排空态摘流与在途请求平滑完成
- **WHEN** 服务调用 `begin_drain()` 或收到 `SIGTERM` 信号
- **THEN** `/readyz` 与 `/portal/readyz` MUST 立即返回 HTTP `503`（`status="draining"`、`ready=false`），`/metrics` 暴露脱敏低基数 `bandi_http_draining 1` 与 `bandi_http_inflight_requests`，且 `wait_for_drain()` MUST 等待在途请求结束或超时后再安全关闭。

### Requirement: 三方 Schema 契约一致性守卫与 100 项目并发/R4 压测基线（v1.6.0）
仓库 MUST 提供离线零依赖脚本确定性校验 `fde-api-v1.0.schema.json`、双前端 `types.ts` 与后端真实返回结构的一致性，并提供 100 项目规模、跨线程并发锁序与 R4 执行中断恢复的自动化压测脚本。

#### Scenario: Schema 三方漂移自动拦截与 100 项目并发零损坏
- **WHEN** 运行 `scripts/check_fde_schema_sync.py` 与 `scripts/stress_v16_concurrency_recovery.py`
- **THEN** Schema 守卫在一致时退出码为 `0`、漂移时返回 `2`；压测套件在 100 项目规模下 D-031 SQLite 索引与文件真源对账一致、多线程并发事件写入与 Portal 发布零死锁且哈希链验真通过、执行中断记录严格遵循 R4 标 `outcome_unknown` 不重复执行。

### Requirement: 私有化本地模型受控只读工具循环（v1.7.0）
本地隔离执行器（`v2/fde/local_executor.py`）MUST 在保留既有单轮对话兼容的基础上，提供囚禁于指定只读工作区的 OpenAI-compatible 多轮 `tool_calls` 执行能力，硬防路径逃逸、敏感文件读取、越权写工具与无限循环。

#### Scenario: 多轮只读工具调用产结构化回执并拦截越界与写工具
- **WHEN** 通过 `run_local_readonly_tool_loop` 在只读工作区内执行多轮 `list_files` / `read_file` / `search_text` / `check_json_file` 调用
- **THEN** 仅允许访问工作区内部非敏感文件，产出带 `readonly_only=true`、相对路径工具调用轨迹与 64 位 `output_sha256` 的结果；遇到路径穿越（`../` 或符号链接逃逸）、`.env`/密钥文件读取、未在白名单内的写/shell 工具或超过 `max_steps` 时 MUST fail-closed 拦截且不产生副作用。

### Requirement: 深度双只读诊断加速器与自动去 PII 导入（v1.7.0）
`v2/fde/index_advisor.py` 与 `v2/fde/sla_triage_accelerator.py` MUST 支持现场常见的脱敏导出格式（`pg_stat_statements` CSV/JSON 与 Nginx/Envoy/KV/JSONL 访问日志流），在自动去 PII 与只读守卫下给出写放大/存储上限权衡与 SLA 漂移诊断，且始终保持诚实 L3 边界。

#### Scenario: pg_stat_statements 排序与访问日志流去 PII 诊断
- **WHEN** 导入脱敏 `pg_stat_statements` CSV/JSON 或 Nginx/Envoy/JSONL 访问日志流
- **THEN** 索引顾问 MUST 拒绝写/DDL 语句、对高频慢查询按 I/O 收益与写放大惩罚排序并标注是否满足存储上限；SLA 排障器 MUST 自动剥离 IP、邮箱与 query 敏感参数并泛化路径 ID 后输出 P50/P95/P99 漂移与故障聚类；两者输出均 MUST 保持 `readonly_only=true`、`l3_acceptance=false`、`dba_reviewed=false`。

### Requirement: 多渠道脱敏通知与 SSRF 防护（v1.7.0）
`v2/portal/notifier.py` MUST 在保持既有飞书通知 100% 兼容的前提下，扩展支持企业微信、钉钉与通用脱敏 JSON Webhook，并对目标地址执行 HTTPS 与元数据 IP 拦截，保持严格 fail-open。

#### Scenario: 多渠道并行脱敏发送与 SSRF/异常隔离
- **WHEN** 配置飞书/企微/钉钉/通用 Webhook 环境变量并触发通知
- **THEN** 适配器 MUST 仅发送脱敏白名单元数据、拒绝 `169.254.0.0/16` 与非安全公网 HTTP 地址，且任一通道失败或超时均 MUST fail-open 不影响主业务流程。

### Requirement: 独立双视角配置与外部标准化只读回执验真存证（v1.8.0）
系统 MUST 通过独立侧挂文件 `operating-profile.json` 管理 `operating_mode`、`compliance_profile` 与 `vendor_gate_required`（缺省 `false` 且不修改 `engagement.json`），并提供 `v2/fde/external_receipts.py` 不可变接入 `DataQualityReceipt v1.0` 与 `VendorEvalReceipt v1.0`，杜绝自报伪造、PII 泄露与盲测题面泄露。

#### Scenario: 外部只读回执三态验真与原始 PII/盲测题面剥离
- **WHEN** 导入真实 `zhclean` `DataQualityReceipt v1.0` 或 `zh-agent-bench` `VendorEvalReceipt v1.0` 原始字节
- **THEN** 系统 MUST 先按原始字节计算不可变 64 位 SHA-256 落盘并在每次读取时重算验真；`DataQualityReceipt` MUST 按 `PASS/WARN/BLOCK` 与真实 `counts` 复算一致性、剥离 `cross_column_findings` 明文 PII 且对 `dry_run=true` 标记未完成清洗；`VendorEvalReceipt` MUST 强制唯一 `candidate_id`、剥离 `task_catalog` 与答案明文、逐条重算 `records` 指标/红线并比对买方冻结基准哈希与 `split=="blind"`；未命中冻结基准、使用 `dev`/`reference`/`synthetic`、存在 `infra_error` 或被截断的回执 MUST 判为 `unverified` 或 `rejected`，绝不自动放行，且绝不写入 `eval-runs/` 或改写 `l3_acceptance=false`。

### Requirement: 轻量候选/供应商准入治理与零回归独立门禁（v1.8.0）
系统 MUST 在 `v2/fde/vendor_governance.py` 提供挂于 `/api/fde/engagements/{eid}/...` 的供应商提交、回执绑定与独立复核裁决闭环（API + CLI + `fde-ui`），并通过独立门禁守卫保证旧项目零回归与三方 Schema 同步。

#### Scenario: 强主键防串台、SoD 独立裁决与旧项目零回归
- **WHEN** 在某 Engagement 下登记冻结基准与供应商提交、绑定回执并由 `fde_lead`/`tenant_admin` 搭配独立复核人执行 `admitted`/`conditional`/`returned` 裁决
- **THEN** 同一 `(receipt_sha256, candidate_id)` MUST 不可改绑至其他 `vendor_id`；提交者自批或未达 `verified` 状态的回执 MUST 被拒绝 `admitted`；裁决摘要 MUST 复用 `events.jsonl` 既有合法事件类型入链而不破坏旧离线验真器；当 `vendor_gate_required=false`（全部既有项目默认值）时，`delivery_gates.release_ready` 与 `release_blockers` MUST 与升级前完全一致；`scripts/check_fde_schema_sync.py` MUST 同时校验 23 项必填字段与 v1.8 新增可选子域的三方一致性。

### Requirement: ALCOA+ 离线合规审计证据包导出与独立验真（v1.9.0）
系统 MUST 复用 `v2/fde/handover_bundle.py` 与 `v2/fde/handover_report.py` 既有安全原语，提供 `export_compliance_pack` 与 `verify_compliance_pack`（CLI `compliance-pack-export` / `export-compliance-pack` 与 `compliance-pack-verify`），输出零外链离线 HTML + 结构化 JSON + 逐文件 SHA-256 清单的 ALCOA+ 维度映射证据包。

#### Scenario: 离线导出、受众隔离与篡改必红验真
- **WHEN** 为任意 Engagement 导出 `alcoa_plus` 合规证据包并执行独立离线验真
- **THEN** 导出包 MUST 显式区分 `client`/`internal_review` 受众（默认 `client` 不含内部证据、明文邮箱、宿主机路径或 `task_catalog`），内含 ALCOA+ 九维映射矩阵且诚实标注 `regulatory_certification=false`、`l3_acceptance=false`、`dba_reviewed=false`；任意篡改 `compliance-report.html`、`compliance-evidence.json` 或 `events.jsonl` 字节、增删成员或 Zip Slip 路径时 `verify_compliance_pack` MUST fail-closed 判红。

### Requirement: 框架无关便携知识资产包导出与防伪造导入（v1.9.0）
`v2/fde/template_store.py` MUST 在零新增第三方依赖前提下提供 `export_template_pack` 与 `import_template_pack`（CLI `template-export` / `template-import`），实现跨气隙环境模板资产迁移并严格阻断 PII 注入、伪造 `certified_solution` 升格与版本覆盖。

#### Scenario: 资产包离线迁移强制降级与 PII/冲突拦截
- **WHEN** 导出模板库资产包（JSON + JSONL 机器真相 + Markdown 审阅视图 + SHA-256 清单）并在目标目录执行导入
- **THEN** 导入 MUST 先在内存完成整包 SHA-256、契约与 PII 全量校验再落盘；外部声明的任意高等级 MUST 强制降级为 `level="pattern"` 且外部复用证据 MUST NOT 计入本地晋升资格；遇同版本不同内容 MUST 按 `version_conflict` fail-closed 拒绝覆盖；同时 `airgap_ops.verify_and_restore_drill` MUST 校验备份恢复沙箱中 `external-receipts/raw/<sha>.json` 的磁盘字节哈希。

### Requirement: SoD and Evidence-Hash-Bound L3 Independent Acceptance Signoff
The system MUST provide an explicit, fail-closed L3 independent review signoff mechanism (`record_l3_acceptance`, HTTP `POST /api/fde/engagements/{eid}/l3-acceptance`, and CLI `fde l3-accept`) that enforces separation of duties, evidence SHA-256 binding, honest `dba_reviewed` tracking, and event-ledger cross-verification without ever auto-approving L3.

#### Scenario: Track differentiation and honest DBA disclosure
- **WHEN** an independent reviewer signs off a `db_replay` engagement
- **THEN** `reviewer_role` MUST be `independent_dba` and `dba_reviewed` is recorded as `true`
- **WHEN** an independent reviewer signs off a `domain_replay` (non-database) engagement
- **THEN** `reviewer_role` MUST be in `independent_qa`, `independent_architect`, or `independent_domain_reviewer`, `l3_acceptance` becomes `true`, and `dba_reviewed` MUST remain honestly `false`

#### Scenario: Separation of duties, evidence hash binding, and anti-tamper read verification
- **WHEN** `reviewer` matches `submitted_by` or `approved_by` (after NFKC and local-part normalization), or `approved_by` lacks `fde_lead`/`tenant_admin` role, or the engagement is `draft`, or ARD is unlocked, or `sanitization_verified` is not `true`, or `replay_evidence_id` is missing/invalidated/mismatched with `replay_evidence_sha256`
- **THEN** signoff MUST be rejected fail-closed with zero state mutation
- **WHEN** a recorded `l3-acceptance.json` is later tampered on disk without a matching `events.jsonl` `signoff.recorded` (`scope="deliverable"`) entry, or its bound Evidence is invalidated
- **THEN** `derive_realism_ladder` MUST revoke `l3_acceptance` back to `false` fail-closed

### Requirement: Zero-Legacy Standalone FDE Server Runtime
The system SHALL provide a standalone HTTP runtime (`v2/fde/http_app.py` and `scripts/fde_server.py`) serving `/fde/`, `/api/fde/*`, `/portal/`, `/api/portal/*`, `/api/auth/check`, `/healthz`, `/readyz`, and `/metrics` without importing pre-FDE legacy orchestration or chat modules.

#### Scenario: Clean subprocess import isolation
- **WHEN** `v2.fde.http_app` is imported in a fresh Python interpreter subprocess
- **THEN** none of `v2.console.server`, `v2.console.orca`, `v2.touch`, `v2.bridge`, `v2.chain`, `v2.console.schedules`, or `v2.console.executors_adapters` appear in `sys.modules`

#### Scenario: Portal-only isolation and FDE auth gates parity
- **WHEN** `make_fde_server` runs with `portal_only=True`
- **THEN** only `/portal/*` and `/api/portal/*` are exposed and all internal `/api/fde/*` and `/fde/*` routes return `404`
- **AND** when `portal_only=False`, internal `/api/fde/*` routes enforce `X-Console-Token` / operator RBAC / OIDC SSO and the 3 MiB `413` guard on external receipt uploads

### Requirement: Compliance Pack Honest L3 Signoff Verification
`export_compliance_pack` and `verify_compliance_pack` SHALL reflect verified L3 signoffs from `verify_l3_acceptance_file` while keeping `regulatory_certification=false` and rejecting forged `l3_acceptance=true` payloads.

#### Scenario: Verified domain_replay L3 signoff reflected honestly
- **WHEN** an engagement has a verified `domain_replay` `l3-acceptance.json` bound to valid evidence and `events.jsonl`
- **THEN** `export_compliance_pack` records `l3_acceptance=true`, `dba_reviewed=false`, `regulatory_certification=false`, and a sanitized `l3_signoff` block
- **AND** `verify_compliance_pack` returns `valid=true`, `l3_acceptance=true`, and `dba_reviewed=false`

#### Scenario: Forged l3_acceptance without valid signoff proof rejected
- **WHEN** `compliance-evidence.json` sets `l3_acceptance=true` without valid `l3_signoff` hashes or matching `events.jsonl` record
- **THEN** `verify_compliance_pack` fails closed with `integrity_error`

### Requirement: Structured Business Context Ledger and Impact Back-Check
The system SHALL maintain an independent per-engagement `context-ledger.json` sidecar storing raw sources, three-state knowledge items (`business_facts`, `assumptions`, `open_questions`), `confirmed_records`, existing `system_interfaces`, rapid interactive `prototypes` with client feedback, and automatic `impact_alerts` when revised facts affect ARD acceptance criteria.

#### Scenario: Write-action interface requires explicit approval policy
- **WHEN** an operator registers a `system_interface` with `access_mode="write_action"` and an empty `approval_policy`
- **THEN** the system fails closed with `approval_policy_required`
- **AND** when `approval_policy` is provided, the interface is persisted atomically in `context-ledger.json`

#### Scenario: Revising a business fact raises AC impact review alerts
- **WHEN** an active `business_fact` linked to `AC-1` is revised with a new statement
- **THEN** the previous revision is marked `superseded` and the new revision is persisted as `active`
- **AND** an open `impact_alert` listing `AC-1` is recorded and surfaced in `context_ledger.pre_lock_warnings` until explicitly cleared

#### Scenario: Prototype feedback promotes cleanly to confirmed record
- **WHEN** an operator registers an interactive prototype artifact with SHA-256 and records client feedback with `promote_to_confirmed=True`
- **THEN** a corresponding `confirmed_record` is appended to `context-ledger.json` and linked back to the prototype

### Requirement: Read-Only Jailed Repository Intake
The system SHALL provide a strictly read-only repository intake engine (`v2/fde/repo_intake.py`, `POST /api/fde/engagements/{eid}/intake-repo`, `scripts/fde.py intake-repo`) that scans a target local directory using `local_readonly_tools` path-jail and secret-file exclusions to generate previewable context, ARD, and SHA-256 evidence drafts without mutating the target repository or auto-locking ARD.

#### Scenario: Secret files and symlink escapes excluded during intake
- **WHEN** `intake_repo` scans a directory containing `README.md`, `PRD.md`, `.env`, `private.key`, `.git/`, and a symlink pointing outside the repo root
- **THEN** `README.md` and `PRD.md` are hashed into `raw_sources` and draft candidates while `.env`, `private.key`, `.git/`, and the escaping symlink are excluded
- **AND** when `apply=True`, drafts are written only into `context-ledger.json` without creating or locking an ARD or modifying any file in the target repository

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

### Requirement: Single Persistent Worker Dispatch Queue and Deduplicated AC Execution
`bandi-core` 内核 SHALL 移除 `v2/fde/http_app.py` 中未纳入 64 域 `PERSISTENT_STATE_REGISTRY` 的内存 `_dispatch_jobs` / `_dispatch_pool`，所有异步派发收口至已登记持久化 `worker_job` 队列；同时统一 `v2/fde/ac_worker.py` 与 `v2/fde/worker_spi.py` 执行入口并抽离 `v2/fde/patch_tdrl_adapter.py`，释放核心文件行数预算。

#### Scenario: Async FDE dispatch uses persistent registered queue rather than in-memory ghost pool
- **WHEN** 客户端触发内部异步 AC 派发并轮询任务状态
- **THEN** 任务状态 MUST 经由已登记持久化 `worker_job` 队列读写，不依赖进程内未登记 `_dispatch_jobs` 字典

### Requirement: Readonly Host and Local Completion Parameter Correctness
`v2/fde/mcp_readonly_host.py` 的 `readonly_docling_parse` 工具与 `v2/fde/local_executor.py` 的 `run_local_chat_completion` SHALL 正确传递绑定参数，不得出现未定义变量运行时崩溃或静默丢弃 `max_tokens` 与 `force_final_synthesis` 参数。

#### Scenario: MCP readonly docling parse and local chat max_tokens execute without runtime defect
- **WHEN** 调用 `run_readonly_tool(..., "readonly_docling_parse", ...)` 或携带 `max_tokens=512, force_final_synthesis=True` 调用 `run_local_chat_completion`
- **THEN** `readonly_docling_parse` MUST 正确传入 `eng.engagement_id` 而不抛 `NameError`，且 `run_local_chat_completion` 发出的请求载荷 MUST 正确包含 `max_tokens=512` 与最终收口指令

### Requirement: Frozen Conformance Package Import Boundary and Harness Constitutional Gate
`scripts/verify.py` 与 `scripts/audit_legacy_retirement.py` SHALL 保留 `tests/conformance/` 12/12 依赖的历史契约参考包（`v2/{approval,domain,gate,governance,memory,scheduler,worker}`），同时硬性禁止 `v2/fde`、`v2/harness` 与 `v2/portal` 新增任何对其导入，并预置 `v2/harness/` 宪法限高门禁（`<= 1,500` 行、`<= 6` 原语、零凭据透传）。

#### Scenario: Frozen conformance packages stay intact for conformance suite while blocked from new runtime imports
- **WHEN** 运行 `pytest tests/conformance -q` 与 `scripts/verify.py`
- **THEN** `tests/conformance/` 12/12 契约一致性测试 MUST 全部通过；若在 `v2/fde/` 或 `v2/harness/` 新增导入 `v2.approval` 等冻结参考包，`scripts/verify.py` MUST fail-closed 报错
