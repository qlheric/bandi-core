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
