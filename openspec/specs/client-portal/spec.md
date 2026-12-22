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
Go-Live 批准 MUST 由两个不同邮箱按 `business → risk` 串行完成，且批准前 MUST 通过绑定 `(engagement_id, snapshot_sha256, step, email)` 的邮箱 OTP；SMTP 未配置时 MUST fail-closed 返回 503 `smtp_not_configured`。

#### Scenario: Same email attempts both Go-Live steps
- **WHEN** 已完成 `business` 步骤的邮箱尝试审批 `risk` 步骤
- **THEN** 服务端 MUST 拒绝并返回 409 `same_email`。

### Requirement: Risk-Tiered Change Request and Emergency 24h Post-Review Gate
Change Request MUST 按 `standard / normal / high / emergency` 分档流转；`standard` 必须命中预授权目录；`emergency` 批准后超过 24 小时未登记复盘 MUST 阻塞 `readiness.ready` 与下一次 `release publish`（409 `emergency_post_review_overdue`），且不撤销已放行客户签认。

#### Scenario: Emergency post-review overdue blocks release publish
- **WHEN** Engagement 存在超过 24 小时未登记复盘的已批准紧急 CR
- **THEN** `release publish` MUST 返回 409 `emergency_post_review_overdue`。

### Requirement: Quarantined Uploads and Fail-Closed Scanner
客户上传 MUST 校验白名单扩展名、大小上限（25MiB）与 OOXML 加固，存放在 webroot 外随机路径；仅 `status == "clean"` 允许下载；扫描器未配置或故障时 MUST fail-closed 标记 `failed`。

#### Scenario: Scanner unconfigured
- **WHEN** `PORTAL_SCANNER_*` 未配置且无注入扫描器
- **THEN** 上传记录 MUST 落为 `failed` 且不可下载。

### Requirement: Fail-Open Sanitized Feishu Notifications
客户在 Portal 完成 AC 签认、Go-Live 签认或提交/决策 CR 后，系统 SHOULD 通过 `v2/portal/notifier.py` 向配置的飞书 Webhook 推送仅含脱敏元数据（`engagement_id`/`action`/`object_id`/`result`/`actor_role`）的提醒；通知未配置或发送失败 MUST fail-open，绝不阻断 Portal 主写入且绝不泄露正文/邮箱/token/OTP。

#### Scenario: Notification outage does not break approval
- **WHEN** 飞书通知发送抛出网络或运行时异常
- **THEN** `notify_portal_action` MUST 返回 `False`，Portal 审批/CR 响应保持成功。

### Requirement: O(1) File-First Token Lookup Index Without Stale Reads
`v2/portal/store.py` SHOULD 维护进程内 `token_hash -> filename` 快速定位索引以消除每次请求的目录全扫；索引命中后 MUST 仍直接从磁盘读取最新 JSON 文件并校验 `token_hash`，保证跨进程修改立即可见且不改变磁盘文件格式。

#### Scenario: Cross-process invite revocation visible immediately
- **WHEN** 另一进程直接修改磁盘上的邀请文件写入 `revoked_at`
- **THEN** 命中内存索引的 `find_invite_by_hash` MUST 返回磁盘上最新的 `revoked_at` 状态。
