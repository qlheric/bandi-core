## ADDED Requirements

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
