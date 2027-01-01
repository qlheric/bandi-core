# portal-boss-experience Specification

## Purpose

定义面向非技术客户老板的极简门户验收体验与透明披露能力，涵盖脱敏环境真伪诚实披露卡、合同业务条款与验收标准映射注册表、受鉴权沙箱原型浏览、分期里程碑签收、懒加载白话双视角与单文件零外链高管一页纸简报。

## Requirements

### Requirement: Client-Safe Honesty Disclosure Card on Separate Endpoint
系统 SHALL 通过独立只读门户端点提供客户脱敏版环境真伪诚实披露摘要（复用项目有效证据的 `fidelity` 统计），醒目标示缺失的生产真实度维度（未跑全量镜像、未跑冷开首屏、未核依赖锁、仅人工自述）与显式未验证说明，且 MUST 绝不泄露内部证据 ID、内部文件路径或写入不可变审批快照。

#### Scenario: Demo-only evidence triggers visible honesty warning without leaking internal IDs
- **WHEN** 某项目所有客户可见证据均停留在 `synthetic_demo` 或 `unit` 层级且客户请求门户证明端点
- **THEN** 响应 MUST 返回 `honesty_disclosure.honesty_banner_required=true` 与清晰的未验证维度清单，且响应中绝不包含内部 `evidence_id` 或宿主机绝对路径

#### Scenario: Full verified production evidence clears honesty warning
- **WHEN** 某项目有效证据覆盖运行器实证的 `full_prod_mirror`、`cold_browser`、`dep_lock_verified=true` 且无显式未验证缺口
- **THEN** 响应 MUST 返回 `honesty_disclosure.honesty_banner_required=false` 且缺失维度列表为空

### Requirement: Single-Source Contract Clause to AC Registry
系统 SHALL 提供项目级合同业务条款与验收标准映射注册表（例如 `A1–D5 ↔ AC-1..8`），作为门户展示与交付报告生成的唯一口径来源；写入或校验注册表时 MUST 拒绝引用当前已锁 ARD 中不存在的孤儿 AC 编号或重复条款号，消除文档与门户串号。

#### Scenario: Orphan AC or duplicate clause code rejected fail-closed
- **WHEN** 操作员提交的条款映射包含重复条款号（如两条 `D2`）或引用了当前 ARD 中不存在的 `AC-99`
- **THEN** 系统 MUST 拒绝落盘并返回参数非法错误，绝不写入矛盾映射

#### Scenario: Valid clause registry projected read-only to client portal
- **WHEN** 项目已登记合法条款映射且客户查看门户需求或证明视图
- **THEN** 客户视图 MUST 返回按条款号稳定排序的业务条款与对应 AC 列表，不含内部备注或审批人隐私字段

### Requirement: Authenticated Sandboxed Interactive Prototype Endpoint
系统 SHALL 提供独立的受鉴权客户门户原型托管与预览端点，登记原型时 MUST 执行大小上限检查、PII/密钥/外链扫描与 64 位 SHA-256 哈希计算，并在客户浏览原型时强制附加 `Content-Security-Policy: sandbox` 与 `X-Content-Type-Options: nosniff` 响应头，同时将原型哈希锚定至对应 AC 以避免静默替换。

#### Scenario: Prototype served strictly sandboxed and outside approval snapshot
- **WHEN** 已登录客户请求当前项目已登记的原型预览端点
- **THEN** 服务端 MUST 返回 `Content-Security-Policy: sandbox` 与 `X-Content-Type-Options: nosniff` 头，且原不可变审批快照的 `snapshot_sha256` 保持不变

#### Scenario: Prototype containing secrets or PII rejected before publishing
- **WHEN** 操作员尝试登记包含明文密钥、邮箱、手机号或外链脚本的原型 HTML
- **THEN** 系统 MUST 拒绝登记并返回安全校验错误，不向磁盘写入不安全原型文件

### Requirement: Stage-Separated Milestone Signoff
系统 SHALL 提供独立于 Go-Live 终验的分期里程碑签收对象（`MilestoneSignoff`），支持 FDE 定义阶段性交付节点并由客户批准人签认，但 MUST 在数据模型与客户界面中显式标记“阶段确认（非合同终验）”且绝不替代或绕过 Go-Live 串行双签门禁。

#### Scenario: Client approves milestone without unlocking Go-Live readiness
- **WHEN** 客户批准人完成某一分期里程碑（如“演示验收 40%”）的确认签认
- **THEN** 系统 MUST 追加不可变里程碑签认记录并同步审计，同时标记 `contract_final_acceptance=false`，且项目的 Go-Live 双签就绪态保持未签状态

#### Scenario: Non-approver blocked from signing milestone
- **WHEN** 仅具备 `client_reviewer` 角色的客户尝试提交里程碑签认
- **THEN** 服务端 MUST 拒绝并返回 403 `forbidden`

### Requirement: Lazy Dual-Perspective Boss UI and Three-Step Onboarding
客户门户前端（`fde-portal`）SHALL 在严格守住既有首包 Gzip 预算上限的前提下，通过按需懒加载分包提供「老板白话（`boss_plain`）」与「技术审阅（`tech_audit`）」双视角切换、首屏 3 步上手引导条、诚实环境披露卡、条款对照与分期里程碑面板，且全程保持零 `localStorage`、零 `console.*`、零外链。

#### Scenario: Portal initial bundle stays within strict gzip budget
- **WHEN** 构建 `fde-portal` 并运行前端体积预算守卫脚本
- **THEN** 首包 Gzip 体积 MUST 保持不超过 `87,040 B`，且新增高管/账号面板均位于独立懒加载分包中

### Requirement: Single-File Zero-External-URL Offline Executive Brief
系统 SHALL 提供单文件离线高管决策一页纸简报（`exec_brief`）生成与离线验真能力，纯内联样式、零 `<script>`、零外网 URL、零硬编码虚构 ROI 与零数据库明细抽样，强制嵌入脱敏后的诚实环境披露摘要、条款↔AC 进度与 64 位正文 SHA-256 防篡改摘要。

#### Scenario: Offline exec brief enforces zero external links and detects tampering
- **WHEN** 为任意项目导出高管一页纸 HTML 简报并执行离线验真
- **THEN** 导出 HTML MUST 包含零外链 CSP 头、零 `<script>` 标签、不含任何硬编码虚假省时数字与宿主机绝对路径，且修改正文任意 1 字节后离线验真 MUST 失败
