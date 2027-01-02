# Spec Delta

## ADDED Requirements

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
