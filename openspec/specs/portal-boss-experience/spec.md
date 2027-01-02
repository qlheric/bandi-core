# portal-boss-experience Specification

## Purpose

定义面向非技术客户老板的极简门户验收体验与透明披露能力，涵盖脱敏环境真伪诚实披露卡、合同业务条款与验收标准映射注册表、受鉴权沙箱原型浏览、分期里程碑签收、懒加载白话双视角与单文件零外链高管一页纸简报。

## Requirements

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
客户门户前端（`fde-portal`）SHALL 在守住既有首包 Gzip 预算上限（`<= 87,040 B`）的前提下，通过按需懒加载分包提供「老板白话」与「技术审阅」双视角切换、诚实环境披露卡、条款对照与分期里程碑面板；`CLS` 条款号列 MUST 设置 `white-space: nowrap`；`EVD` 证据表 `SHA-256` 列 MUST 在 `title` 属性展示完整 64 位哈希；全程保持零 `localStorage`、零 `console.*`、零外链。

#### Scenario: Portal initial bundle stays within strict gzip budget
- **WHEN** 构建 `fde-portal` 并运行前端体积预算守卫脚本
- **THEN** 首包 Gzip 体积 MUST 保持不超过 `87,040 B`，且新增高管/账号面板均位于独立懒加载分包中

#### Scenario: Clause ID column stays single-line and EVD table exposes full 64-char SHA-256 tooltip
- **WHEN** 客户浏览门户 `CLS` 条款表与 `EVD` 证据表
- **THEN** `CLS` 条款号（如 `P2-A1`）MUST 不折行显示，`EVD` 表格的 `SHA-256` 单元格 `title` 属性 MUST 包含完整 64 位哈希供核对

### Requirement: Single-File Zero-External-URL Offline Executive Brief
系统 SHALL 提供单文件离线高管决策一页纸简报（`exec_brief`）生成与离线验真能力，纯内联样式、零 `<script>`、零外网 URL、零硬编码虚构 ROI 与零数据库明细抽样，强制嵌入脱敏后的诚实环境披露摘要、条款↔AC 进度与 64 位正文 SHA-256 防篡改摘要。

#### Scenario: Offline exec brief enforces zero external links and detects tampering
- **WHEN** 为任意项目导出高管一页纸 HTML 简报并执行离线验真
- **THEN** 导出 HTML MUST 包含零外链 CSP 头、零 `<script>` 标签、不含任何硬编码虚假省时数字与宿主机绝对路径，且修改正文任意 1 字节后离线验真 MUST 失败

### Requirement: Three-State Honesty Disclosure Resilience and Non-Destructive Snapshot Refresh
客户门户前端（`fde-portal`）SHALL 严守诚实披露不可静默消失与不打断审阅原则：
1. 获取 `/api/portal/attestation` 的状态 MUST 严格区分为 `loaded`、`not_supported`（仅 404）与 `fetch_error`（网络错误或 5xx），绝不将异常静默吞成 `null`；处于 `fetch_error` 时 MUST 常驻醒目警示卡提供重试按钮并禁用最终签收操作；
2. 收到 SSE 快照更新事件时 MUST 不静默调用整页重载清空未提交批注或 OTP 输入，而是展示顶部非阻断刷新横幅；同时所有签认弹窗 MUST 冻结打开弹窗时的 `snapshot_sha256` 传给后端校验。

#### Scenario: Network or 5xx error on attestation endpoint renders persistent warning and blocks signoff
- **WHEN** 客户门户加载期间 `/api/portal/attestation` 返回 HTTP 502 或网络异常
- **THEN** 页面 MUST 渲染“暂无法核实环境真伪披露”常驻警示卡（含一键重试），且 MUST 禁用最终签认提交按钮，绝不隐藏披露区制造无缺口假象

#### Scenario: Concurrent snapshot publish shows non-blocking refresh banner without wiping open form
- **WHEN** 客户正在门户填写驳回理由或查看签认弹窗时，SSE 推送了新的快照发布事件
- **THEN** 页面 MUST 在顶部展示非阻断新版提示横幅而非静默重载清空表单；若客户提交基于旧版本的弹窗，请求携带的冻结 `snapshot_sha256` MUST 被后端以 `409 snapshot_stale` 拦截并清晰提示刷新核对

### Requirement: Top-Level Boss Plain vs Audit Perspective Switch
客户门户（`fde-portal`）SHALL 将「老板白话 / 审计视图」双视角提升至顶层全局状态：在「老板白话」视角下 MUST 隐藏所有 3 字母内部卡片码（如 `STG`/`NXT`/`GOL`/`EVD`）、内部英文枚举（如 `full_prod_mirror`）与原始内部错误码，优先回答“交付了什么 / 哪些已验哪些未验 / 要我确认什么 / 确认后怎样”；在「审计视图」下完整保留 64 位 SHA-256、Part 11 三要素与离线验真指引。

#### Scenario: Boss plain view hides internal 3-letter codes while audit view preserves full hashes
- **WHEN** 客户在门户顶栏切换「老板白话」与「审计视图」
- **THEN** 「老板白话」视角 MUST 不渲染 `STG`/`GOL`/`EVD` 等内部编码与裸英文枚举；切换至「审计视图」后 MUST 展示完整 64 位 SHA-256 与技术校验详情

### Requirement: In-Memory Review Draft Bag With Concurrent Snapshot Reconciliation and Atomic Batch Signoff
客户门户验收页 SHALL 提供纯内存审阅草稿袋（严禁写入 `localStorage`），允许客户批准人逐条标记「认可」或「驳回（必填原因）」暂存待签清单，绝不提供“一键全选同意”；当 SSE 通知存在新快照并由用户触发刷新时，`reconcileDraftOnRefresh` MUST 逐条比对 AC 内容及关联证据指纹，保留未变动 AC 的暂存批注并仅将变动项标为需重核；客户在草稿袋点击统一确认提交时 MUST 经单次确认弹窗调用 `POST /api/portal/ac-approvals/batch`（带 `expected_snapshot_sha256` 与必要的 `honesty_gaps_acknowledged`）完成单事务原子批签。

#### Scenario: Concurrent snapshot refresh preserves unchanged AC draft decisions and flags modified ACs
- **WHEN** 客户批准人在草稿袋暂存 `AC-1` 认可与 `AC-2` 驳回理由后，新快照仅修改了 `AC-2` 的关联证据而未改 `AC-1`，客户点击刷新核对最新版
- **THEN** `reconcileDraftOnRefresh` MUST 保留 `AC-1` 的暂存批注、将 `AC-2` 移出已核草稿并醒目标注“内容已更新，请重新审阅”，且全程 `localStorage` 零写入

#### Scenario: Draft bag submits atomic batch signoff with explicit honesty acknowledgment when gaps exist
- **WHEN** 客户批准人在存在未覆盖环境维度的项目中，通过草稿袋提交多条显式 AC 决定
- **THEN** 统一确认弹窗 MUST 要求勾选诚实缺口确认后方可提交，并一次性发送 `POST /api/portal/ac-approvals/batch` 锁定当前 `snapshot_sha256`

### Requirement: Plain-Language Boss Signoff Dialogs and Single Top-Bar Perspective Toggle
客户门户（`fde-portal`）SHALL 全站仅在顶栏保留唯一「老板白话 / 审计视图」切换按钮，消除正文内重复视角开关；在 `boss_plain` 视角下，批准/驳回确认框、导航标签、角色与密级徽章及首屏进度卡 MUST 全部使用非技术老板易懂的白话文案（彻底隐藏 `21 CFR Part 11`、`RFC 6238`、`TOTP`、`SHA-256`、`STG/ARD/EVD/GOL` 及英文角色缩写），提交时自动携带合法 `approval`/`rejection` 签名含义落盘；切换至 `tech_audit` 时 MUST 完整展示 Part 11 签名含义下拉、64 位哈希、内部短码与离线验签指引。

#### Scenario: Boss plain mode hides regulatory and cryptographic jargon while preserving backend audit fields
- **WHEN** 外部老板以默认 `boss_plain` 视角浏览 `01 项目进度`、`02 验收清单`、`03 交付成果` 与 `04 提意见与终验` 并打开确认弹窗
- **THEN** 界面可见文本 MUST 不出现 `21 CFR Part 11`、`RFC 6238`、`TOTP`、`SHA-256` 或重复视角开关，点击认可后后端审批记录 MUST 仍完整写入合法 `signature_meaning` 与快照指纹

#### Scenario: Switching to audit view restores full compliance and hash controls
- **WHEN** 客户或审计师点击顶栏唯一视角按钮切换至 `tech_audit`
- **THEN** 确认弹窗与证据页面 MUST 完整显示 `21 CFR Part 11` 签名含义选择、64 位 SHA-256 哈希与离线验签指引

### Requirement: Inline Visual Deliverable Preview on Acceptance List and Clean Gallery View
`02 验收清单` SHALL 在每条 AC 卡片下方直接内嵌关联的客户可见交付成果预览（图片缩略图支持原生 `<dialog>` 高清大图灯箱放大与多图快捷切换，文本/报告支持一键展开摘要，沙箱原型支持一键预览），使设计师老板无需跨页核对编号即可同屏看要求、看成品并拍板；`03 交付成果` 在 `boss_plain` 视角下 SHALL 默认以清爽图文画廊展示成果卡片，仅在 `tech_audit` 视角展示原始 SHA-256 明细表与命令行验签指引。

#### Scenario: Boss previews deliverable image in lightbox directly inside AC row
- **WHEN** 某条已发布 AC 关联了客户可见图片证据，老板打开 `02 验收清单` 并点击该 AC 卡片下的缩略图
- **THEN** 界面 MUST 在原生 `<dialog>` 灯箱中清晰展示高清交付成果图，且 `03 交付成果` 在白话模式下以图文画廊呈现而非冷冰冰的 SHA-256 纯文本表

### Requirement: Anti-Lockout Password Setup Banner, Equal Dual-Entry Gate, and Mobile Responsiveness
当客户通过一次性专属链接进入门户且尚未激活长期口令时，门户顶部 SHALL 展示一条温和可关闭的快捷设密提示条，弹窗仅需输入两次密码即可完成激活（不暴露 `RFC 6238 TOTP` 术语）；门户入场门禁页 SHALL 平等并列展示「用邮箱与密码直接登录」与「粘贴顾问新发专属链接」双入口；在 `390×844` 移动窄屏下，侧栏 MUST 自动折叠为顶部紧凑导航条，草稿袋浮条不遮挡底部按钮且主容器无横向溢出。

#### Scenario: First-time invite user activates password from top banner and re-logs in cleanly
- **WHEN** 外部老板凭一次性链接首次进入门户，通过顶部设密条设置密码后退出，并在新窗口用邮箱与密码重新登录
- **THEN** 门户 MUST 成功激活账号并在新窗口完成免邀请链接登录，且登录门禁页平等呈现密码登录与链接进入两个入口

#### Scenario: Mobile viewport 390x844 renders single-column portal without horizontal overflow
- **WHEN** 在 `390×844` 视口打开客户门户并浏览验收清单与草稿袋
- **THEN** 导航栏 MUST 转为顶部紧凑条，卡片单列排布且 `document.documentElement.scrollWidth <= window.innerWidth`
