## ADDED Requirements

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

