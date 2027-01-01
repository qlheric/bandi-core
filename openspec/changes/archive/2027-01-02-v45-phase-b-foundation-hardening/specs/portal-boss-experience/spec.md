## MODIFIED Requirements

### Requirement: Client-Safe Honesty Disclosure Card on Separate Endpoint
系统 SHALL 通过独立只读门户端点提供客户脱敏版环境真伪诚实披露摘要，醒目标示缺失的生产真实度维度与归一化去重后的显式未验证说明，明确区分“运行器/探针实证”与“团队自报（暂不计入已验）”，并分列客户可见与内部留痕证据计数；`release_preview` 发现客户可见有效证据含过期“待执行/待复跑/TODO”表述时 MUST 返回 `publish_warnings` 提醒，且绝不泄露内部 ID 或写入不可变审批快照。

#### Scenario: Demo-only evidence triggers visible honesty warning without leaking internal IDs
- **WHEN** 某项目所有客户可见证据均停留在 `synthetic_demo` 或 `unit` 层级且客户请求门户证明端点
- **THEN** 响应 MUST 返回 `honesty_disclosure.honesty_banner_required=true` 与清晰的未验证维度清单，且响应中绝不包含内部 `evidence_id` 或宿主机绝对路径

#### Scenario: Full verified production evidence clears honesty warning
- **WHEN** 某项目有效证据覆盖运行器实证的 `full_prod_mirror`、`cold_browser`、`dep_lock_verified=true` 且无显式未验证缺口
- **THEN** 响应 MUST 返回 `honesty_disclosure.honesty_banner_required=false` 且缺失维度列表为空

#### Scenario: Honesty card separates client-visible counts and explains self-declared dimensions clearly
- **WHEN** 项目同时存在人工自报的 `full_prod_mirror` 证据与多条 `internal` 单元证据
- **THEN** `build_client_honesty_disclosure` MUST 返回 `client_valid_evidence_count`、`internal_valid_evidence_count` 与 `self_declared_dimensions`，前端 `HON` 卡片 MUST 以白话说明“团队自报未经运行器/探针验真，暂不计入已验”且分列客户可见与内部留痕条数

#### Scenario: Release preview warns when client-visible evidence contains stale pending markers
- **WHEN** 项目存在 `visibility="client"` 且缺口说明或引用包含“待执行”“待复跑”或 `TODO` 的未作废证据并请求 `release_preview`
- **THEN** 预览响应 MUST 在 `publish_warnings` 中返回对应收敛提醒，供 FDE 发布快照前清理

### Requirement: Lazy Dual-Perspective Boss UI and Three-Step Onboarding
客户门户前端（`fde-portal`）SHALL 在守住既有首包 Gzip 预算上限（`<= 87,040 B`）的前提下，通过按需懒加载分包提供「老板白话」与「技术审阅」双视角切换、诚实环境披露卡、条款对照与分期里程碑面板；`CLS` 条款号列 MUST 设置 `white-space: nowrap`；`EVD` 证据表 `SHA-256` 列 MUST 在 `title` 属性展示完整 64 位哈希；全程保持零 `localStorage`、零 `console.*`、零外链。

#### Scenario: Portal initial bundle stays within strict gzip budget
- **WHEN** 构建 `fde-portal` 并运行前端体积预算守卫脚本
- **THEN** 首包 Gzip 体积 MUST 保持不超过 `87,040 B`，且新增高管/账号面板均位于独立懒加载分包中

#### Scenario: Clause ID column stays single-line and EVD table exposes full 64-char SHA-256 tooltip
- **WHEN** 客户浏览门户 `CLS` 条款表与 `EVD` 证据表
- **THEN** `CLS` 条款号（如 `P2-A1`）MUST 不折行显示，`EVD` 表格的 `SHA-256` 单元格 `title` 属性 MUST 包含完整 64 位哈希供核对
