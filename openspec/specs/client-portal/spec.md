# client-portal Specification

## Purpose

定义 Client Review Portal 的安全暴露面、身份会话、显式发布白名单快照、AC/Go-Live 审批、结构化变更单（CR）、隔离上传与审计轨迹规范（D-050～D-066）。

## Requirements

### Requirement: Isolated Portal-Only Listener and Auth Boundary
客户反向代理 MUST 只指向 `--portal-only` 监听（默认 18087）；该监听 MUST 只放行 `/portal/*` 与 `/api/portal/*`，其余任何路径（即使带内部 `X-Console-Token`）一律返回 404。

#### Scenario: Internal route probed on portal-only port
- **WHEN** 请求访问 portal-only 端口上的 `/api/fde/engagements`
- **THEN** 服务端 MUST 返回 404 且不读取请求体、不写内部流水。

### Requirement: Explicit Release and Whitelisted Immutable Snapshot
客户看到的唯一版本 MUST 为 FDE 显式发布的不可变快照（`current-release.json` 指向的 `<sha256>.json`），字段严格遵循白名单，排除 draft ARD、内部 assumptions、内部证据与内部 signoff 备注。

#### Scenario: Client submits approval against stale snapshot
- **WHEN** 客户提交 AC 或 Go-Live 批准时携带的 `snapshot_sha256` 与当前已发布版本不一致
- **THEN** 服务端 MUST 返回 409 `snapshot_stale`，禁止自动代换最新快照。

### Requirement: Dual-Signoff Go-Live with Bound OTP
Go-Live 批准 MUST 由两个不同邮箱按 `business → risk` 串行完成，且批准前 MUST 通过绑定 `(engagement_id, snapshot_sha256, step, email)` 的邮箱 OTP 或离线核验码（客户绑定的离线 TOTP 或 FDE 签发的一次性预共享双人核验码）；当 SMTP 与离线核验码均未就绪时 MUST fail-closed 返回 503 `smtp_not_configured`。

#### Scenario: Same email attempts both Go-Live steps
- **WHEN** 已完成 `business` 步骤的邮箱尝试审批 `risk` 步骤
- **THEN** 服务端 MUST 拒绝并返回 409 `same_email`。

#### Scenario: Offline verification code completes Go-Live without public SMTP
- **WHEN** 私有化环境未配置公网 SMTP，但客户使用绑定当前 `snapshot_sha256`、`step` 与本人邮箱的一次性离线核验码或有效 TOTP 验证码提交 Go-Live 批准
- **THEN** 服务端 MUST 校验绑定关系与一次性消费状态后放行签认，并将该码立即标记已消费以阻断重放；若跨快照或错步骤复用 MUST 拒绝返回 409/401。

#### Scenario: Neither SMTP nor offline verification configured fails closed
- **WHEN** SMTP 未配置且客户既未提供有效离线核验码也未绑定离线 TOTP 时请求在线批准 Go-Live
- **THEN** 服务端 MUST fail-closed 拒绝并返回 503 `smtp_not_configured`。

### Requirement: Risk-Tiered Change Request and Emergency 24h Post-Review Gate
Change Request MUST 按 `standard / normal / high / emergency` 分档流转；`standard` 必须命中预授权目录；`emergency` 批准后超过 24 小时未登记复盘 MUST 阻塞 `readiness.ready` 与下一次 `release publish`（409 `emergency_post_review_overdue`），且不撤销已放行客户签认；同时系统 SHALL 允许 FDE 代客起草 CR（记录 `drafted_by_fde` 与 `on_behalf_of_email` 双审计字段）交由客户批准人独立审批，以化解单老板小微客户自提 CR 的四眼死锁，但严禁同一自然人既起草又批准。

#### Scenario: Emergency post-review overdue blocks release publish
- **WHEN** Engagement 存在超过 24 小时未登记复盘的已批准紧急 CR
- **THEN** `release publish` MUST 返回 409 `emergency_post_review_overdue`。

#### Scenario: FDE drafts CR on behalf of client so single-boss client can approve without self-approval deadlock
- **WHEN** FDE 通过内部受鉴权接口代客户起草并评估一条 `normal` 档 CR，随后由被代表的客户老板在门户执行批准
- **THEN** 系统 MUST 记录 `drafted_by_fde`（FDE 身份）与 `on_behalf_of_email`（客户邮箱），允许非起草人的客户老板正常批准该 CR；若该 FDE 以同邮箱或同一认证操作员尝试自行批准则 MUST 拒绝返回 403 `self_approval_forbidden`。

### Requirement: Quarantined Uploads and Fail-Closed Scanner
客户上传 MUST 校验白名单扩展名、大小上限（25MiB）与 OOXML 加固，存放在 webroot 外随机路径；仅 `status == "clean"` 允许下载；扫描器未配置或故障时 MUST fail-closed 标记 `failed`。

#### Scenario: Scanner unconfigured
- **WHEN** `PORTAL_SCANNER_*` 未配置且无注入扫描器
- **THEN** 上传记录 MUST 落为 `failed` 且不可下载。

### Requirement: Fail-Open Sanitized Feishu Notifications
客户在 Portal 完成 AC 签认、Go-Live 签认、里程碑签收、提交/决策 CR 或 FDE 发布新快照后，系统 SHOULD 通过 `v2/portal/notifier.py` 向已配置的企业通知渠道（飞书、企业微信、钉钉或通用 Webhook）推送仅含脱敏元数据（`engagement_id`/`action`/`object_id`/`result`/`actor_role`）的提醒，绝不接入个人微信自动化；通知未配置或发送失败 MUST fail-open，绝不阻断 Portal 主写入且绝不泄露正文/邮箱/token/OTP。

#### Scenario: Notification outage does not break approval
- **WHEN** 任意已配置的企业通知通道抛出网络或运行时异常
- **THEN** `notify_portal_action` MUST 返回 `False`，Portal 审批/CR/里程碑响应保持成功。

#### Scenario: Multi-channel webhook dispatch preserves strict metadata sanitization
- **WHEN** 同时配置企业微信、飞书或钉钉 Webhook 并在门户完成里程碑签收或新快照发布
- **THEN** 各通道发出的载荷 MUST 仅包含白名单脱敏元数据，绝不包含客户邮箱、审批评论正文、OTP 或令牌原文。

### Requirement: O(1) File-First Token Lookup Index Without Stale Reads
`v2/portal/store.py` SHOULD 维护进程内 `token_hash -> filename` 快速定位索引以消除每次请求的目录全扫；索引命中后 MUST 仍直接从磁盘读取最新 JSON 文件并校验 `token_hash`，保证跨进程修改立即可见且不改变磁盘文件格式。

#### Scenario: Cross-process invite revocation visible immediately
- **WHEN** 另一进程直接修改磁盘上的邀请文件写入 `revoked_at`
- **THEN** 命中内存索引的 `find_invite_by_hash` MUST 返回磁盘上最新的 `revoked_at` 状态。

### Requirement: Invite Activation, Self-Service Re-Login, and Configurable Workday Idle Timeout
系统 SHALL 支持可配置的邀请有效期（支持 `72h` 预设及环境变量配置，未设环境变量时保持 24h 基线兼容）与可配置的工作日会话空闲/绝对超时（支持 `30m`/`4h`/`8h` 空闲窗口与最长 `24h` 绝对窗口），并将一次性邀请升级为首次激活票据：客户首次兑换后可自主设置高强度个人口令（≥12 字符、加盐强哈希存储、带失败限频）并可选绑定离线 TOTP，以便在同一项目多轮复验时自助续登；FDE 撤销邀请或账号 MUST 立即级联失效其所有活跃会话并禁止续登。

#### Scenario: Activated client re-logs in after session idle timeout without re-issuing invite
- **WHEN** 客户使用一次性邀请完成首次激活并设置强口令，会话过期后使用该项目的邮箱与口令发起自助续登
- **THEN** 服务端 MUST 签发绑定原 `(engagement_id, email, role, approval_role)` 的全新会话与 CSRF 令牌，无需 FDE 手工重发邀请；口令连续错误超过阈值时 MUST 触发限频拦截。

#### Scenario: FDE revoking invite or account immediately blocks re-login and active sessions
- **WHEN** FDE 撤销某已激活客户的邀请或门户账号
- **THEN** 该客户所有既有会话 MUST 立即失效（401），且使用原口令或 TOTP 发起自助续登 MUST 被拒绝（401）。

#### Scenario: Configurable workday idle window preserves legacy defaults when unset
- **WHEN** 配置 `PORTAL_SESSION_IDLE_MINUTES=240` 与 `PORTAL_INVITE_DEFAULT_TTL_HOURS=72` 签发并兑换邀请
- **THEN** 邀请有效期 MUST 为 72 小时且会话空闲超时 MUST 为 240 分钟；未设置环境变量时 MUST 维持 24 小时与 30 分钟既有默认口径以保证历史单测零破坏。

### Requirement: Three-Way Separation Between Immutable Snapshot, Signoff Events, and Sandboxed Prototypes
系统 MUST 严守不可变客户审批快照的 5 键白名单结构（`engagement`/`ard`/`acceptance`/`evidence`/`packet`），绝不将动态诚实披露摘要、高管一页纸简报、交互原型 HTML 正文或分期里程碑记录混入审批快照；相关扩展均 MUST 通过独立受鉴权端点提供，确保现有 `EngagementView` 契约与 `snapshot_sha256` 审批锚定机制零破坏。

#### Scenario: Adding prototypes, milestones, or clause mappings never mutates snapshot_sha256
- **WHEN** 项目已发布客户快照后，FDE 新增条款映射、托管沙箱原型或客户签认分期里程碑
- **THEN** 当前已发布快照的 `snapshot_sha256` 与 `EngagementView` 既有核心字段 MUST 逐字节保持不变，已签 AC 审批状态绝不因外围元数据更新而失效。

### Requirement: Inline Offline Go-Live Dual-Sign and Pre-Issuable Step Codes
当客户门户未配置公网 SMTP 通道时，`04 变更与审批` 顶部 `GOL` 审批卡片 SHALL 直接内联展示可用的 `OFF` 离线 Go-Live 双签表单（支持 FDE 一次性离线核验码与客户已绑定离线 RFC 6238 TOTP 动态码切换），移除误导性的“暂不能在线完成 Go-Live 批准”禁用阻塞提示。后端签发离线核验码（`issue_offline_go_live_code`）SHALL 允许 FDE 为同一当前已发布快照同时预先签发 `business` 与 `risk` 两步核验码（减少异步沟通往返），但核验提交时 MUST 继续严格执行先 `business` 后 `risk` 的串行双签顺序与防自审/双托管红线。

#### Scenario: Pre-issuing risk offline code before business approval succeeds while submission enforces order
- **WHEN** 当前快照尚未完成 `business` 批准，FDE 为 `risk` 审批人预签离线 Go-Live 核验码
- **THEN** 签发接口 MUST 成功返回绑定当前快照的 `risk` 离线核验码；若 `risk` 审批人在 `business` 批准前提前提交该码，核验提交接口 MUST 依然拒绝并返回顺序错误，待 `business` 批准完成后该预签 `risk` 码即可一次核验通过

#### Scenario: Portal GOL panel renders inline offline approval form when SMTP is disabled
- **WHEN** 已登录的 `business` 或 `risk` 审批人在未配置 SMTP 的门户打开 `04 变更与审批` 且轮到自己步骤
- **THEN** 顶部 `GOL` 卡片 MUST 直接渲染离线核验码 / 离线 TOTP 提交表单，且不再显示“暂不能在线完成 Go-Live 批准”的误导红字

### Requirement: Normalized Portal Invite Base URL Assembly
签发客户邀请链接工具（`scripts/fde_portal_admin.py`）拼接邀请 URL 时 SHALL 先规范化并剥离 `--portal-base-url` 末尾多余的 `/portal` 路径段，再统一拼接 `/portal/?token=...`，避免生成双路径 `/portal/portal/?token=...`。

#### Scenario: Base URL ending with /portal produces clean single /portal invite link
- **WHEN** 操作员传入 `--portal-base-url http://127.0.0.1:18086/portal` 或 `http://127.0.0.1:18086/portal/` 签发邀请
- **THEN** 生成的邀请链接 MUST 为 `http://127.0.0.1:18086/portal/?token=...`，绝不出现 `/portal/portal/`

### Requirement: Snapshot-Fingerprint Locked Publish and Single-Transaction Atomic Batch AC Signoff
内部门户快照发布与客户批签链路 SHALL 彻底消除 TOCTOU 版本漂移与半提交撕裂：
1. 内部 `POST /api/fde/engagements/{eid}/release/publish` 在调用方传入 `expected_candidate_sha256` 时 MUST 核对其与当次即将发布候选快照哈希完全一致，不一致时 fail-closed 返回 HTTP `409 snapshot_stale`；
2. 客户门户新增单事务原子批签端点 `POST /api/portal/ac-approvals/batch`，要求携带 `expected_snapshot_sha256`、逐条显式 `decision`（拒绝空决定列表或缺少单条决策）及存在未覆盖环境维度时的显式 `honesty_gaps_acknowledged=true` 确认，并在单一锁/事务边界内全成功落账或全回滚，绝不产出半签认状态。

#### Scenario: Publish rejects stale preview candidate hash
- **WHEN** FDE 在预览候选快照后项目证据或 ARD 发生变化，再携带旧 `expected_candidate_sha256` 调用发布接口
- **THEN** 服务端 MUST 拒绝发布并返回 `409 snapshot_stale`，且不覆盖 `current-release.json`

#### Scenario: Atomic batch AC signoff rolls back completely on validation or snapshot mismatch
- **WHEN** 客户批准人向 `POST /api/portal/ac-approvals/batch` 提交多条 AC 审批，但其中一条 AC 编号非法、缺失显式决定或 `expected_snapshot_sha256` 已过期，或存在未覆盖环境维度而未传 `honesty_gaps_acknowledged=true`
- **THEN** 服务端 MUST 拒绝整批请求（返回 400/409）且零条审批落盘，绝不出现前 N 条归档而后 M 条失败的半成品状态

#### Scenario: Valid atomic batch AC signoff persists all decisions in one commit with Part 11 metadata
- **WHEN** 客户批准人携带匹配的 `expected_snapshot_sha256`、全部显式逐条决定与必要的诚实缺口确认提交 `POST /api/portal/ac-approvals/batch`
- **THEN** 服务端 MUST 在单一原子事务内落盘全部 AC 审批与 Part 11 审计轨迹并返回完整回执列表

### Requirement: Top-Level Portal Engagement Projections Without Mutating Snapshot Hash
`GET /api/portal/engagement` SHALL 在顶层响应中增量透出 `governance_tier_mode`、`solo_signoff_allowed` 与 `evidence_previews` 投影字段，严格保持 `v2/portal/snapshots.py` 的 5 键客户快照白名单与 `canonical_json` 哈希算法零变更，确保既有已发布快照的 `snapshot_sha256` 逐字节稳定。

#### Scenario: Adding engagement top-level projections keeps snapshot_sha256 byte-identical
- **WHEN** 项目发布客户快照后客户端请求 `GET /api/portal/engagement`
- **THEN** 响应顶层 MUST 包含 `governance_tier_mode`、`solo_signoff_allowed` 与 `evidence_previews`，且已封存快照的 `snapshot_sha256` 与历史版本完全一致

### Requirement: Authenticated Path-Jailed Client Evidence Preview Endpoint
系统 SHALL 提供 `GET /api/portal/evidence/{evidence_id}/preview` 端点向已登录客户安全展示当前已发布快照内的客户可见成品：服务端 MUST 校验会话归属与目标证据在当前已发布快照 `evidence` 白名单中、强制文件路径囚禁（禁止 `..` 与符号链接逃逸出受控根目录）、仅放行安全静态 MIME（`image/png`、`image/jpeg`、`image/webp`、`text/plain`、`text/markdown`，严禁返回 `text/html` 与 `image/svg+xml` 防 XSS），并强制附带 `X-Content-Type-Options: nosniff`、`Content-Security-Policy: default-src 'none'` 与 `Cache-Control: no-store`。

#### Scenario: Client previews whitelisted PNG evidence with strict security headers
- **WHEN** 已登录客户请求当前已发布快照内一条 `visibility="client"` 的 PNG 成品证据预览端点
- **THEN** 服务端 MUST 返回 HTTP 200、正确 `image/png` 内容及 `X-Content-Type-Options: nosniff`、`Content-Security-Policy: default-src 'none'`、`Cache-Control: no-store` 响应头

#### Scenario: Internal evidence, path traversal, or SVG/HTML files are rejected fail-closed
- **WHEN** 客户请求未公开的 `internal` 证据、跨项目证据、含路径穿越/符号链接逃逸的引用或 `.svg`/`.html` 文件预览
- **THEN** 服务端 MUST fail-closed 返回 HTTP 403/404/415，绝不泄露文件内容或允许内联脚本执行

### Requirement: Solo-Fast Single-Owner Final Signoff Without Weakening Enterprise Dual-Signoff
当项目治理档位为 `solo_fast` 且全部已发布 AC 均已获批准时，系统 SHALL 允许该项目已认证的 `client_approver`（无需额外分配 `business`/`risk` 双签角色且无需公网 SMTP）通过显式提交完成单人终验确认（`solo_owner_signoff`，锚定当前 `snapshot_sha256` 并同步不可篡改审批记录与事件账）；当项目治理档位为 `enterprise_strict`（默认）时，系统 MUST 继续严格强制 `business -> risk` 双人不同邮箱串行双签与邮箱 OTP / 离线核验码 / TOTP 校验，零松动。

#### Scenario: Solo fast approver completes final signoff once all ACs are approved
- **WHEN** `governance_tier` 为 `solo_fast` 的项目所有已发布 AC 均已批准，且未分配双签角色的 `client_approver` 提交单人终验确认
- **THEN** 服务端 MUST 校验当前快照哈希与 AC 全批准状态后记录 `solo_owner_signoff` 并使 `go_live.state` 与 `client_readiness.ready` 变为就绪，无需配置 SMTP

#### Scenario: Enterprise strict project blocks solo signoff and enforces dual signoff
- **WHEN** `governance_tier` 为 `enterprise_strict` 的项目尝试调用单人终验模式或缺少 `business`/`risk` 双签与 OTP/离线核验码
- **THEN** 服务端 MUST fail-closed 拒绝并返回 403/503 错误，完整保持既有双人双签安全门禁
