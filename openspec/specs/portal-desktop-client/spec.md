# portal-desktop-client Specification

## Purpose

定义班底验收端 Windows 双击桌面客户端（`portal-desktop`）的独立物理隔离、零公网离线验收包（`.bandi-review.zip`）验真预览、防篡改签收回执（`.bandi-receipt.json`）导出与回导入账，以及在线直连顾问服务双模式行为契约。

## Requirements

### Requirement: Physically Isolated Tauri Desktop Portal Client Reusing Frontend Dist
系统 SHALL 提供独立目录 `portal-desktop/` 下的 Windows 双击桌面验收客户端，直接复用 `fde-portal/dist` 构建产物而不复制第二套前端代码；该客户端的构建产物与源代码 MUST 物理不包含任何内部工作台（`/fde/`）路由、管理组件或内部操作令牌逻辑，且不得新增 `pyproject.toml` 核心依赖或使 `fde-portal` 首包 gzip 超出预算。

#### Scenario: Desktop client bundle contains zero internal FDE console routes
- **WHEN** 构建 `portal-desktop/` Windows 桌面客户端并检查其前端资源与 Rust 源码
- **THEN** 客户端 MUST 直接复用 `fde-portal/dist` 验收界面，且源码与打包产物中绝不含 `/api/fde/` 或内部工作台组件代码

### Requirement: Dual-Mode Desktop Launch for Offline Review Pack and Online Portal Connection
班底验收端桌面客户端 SHALL 在启动欢迎页同时支持「离线验收包模式」与「在线直连顾问服务模式」：离线模式下用户可选择或拖入 `.bandi-review.zip` 在完全断网环境查看验收标准与高清成品图并保存签收回执；在线模式下用户可输入顾问提供的在线验收地址或读取同目录 `portal-target.json`，仅记住服务端基址而不落盘明文登录口令。

#### Scenario: Desktop client opens offline review pack without network connectivity
- **WHEN** 外部老板在无网环境双击启动桌面验收客户端并打开合法的 `.bandi-review.zip` 离线验收包
- **THEN** 客户端 MUST 完成清单与全文件 SHA-256 验真，并以与在线门户一致的界面展示验收标准与成品图片预览

#### Scenario: Desktop client remembers online server URL without storing plaintext passwords
- **WHEN** 外部老板在桌面客户端选择在线直连模式并输入顾问提供的验收服务地址
- **THEN** 客户端 MUST 校验地址合法性后跳转或加载该验收门户，并仅持久化服务端基址而不将明文密码或一次性邀请令牌写入本地配置

### Requirement: Tamper-Evident Offline Review Pack Export and Receipt Re-Import
系统 SHALL 提供离线验收包导出（`.bandi-review.zip`）与签收回执回导（`.bandi-receipt.json`）闭环：验收包 MUST 仅包含当前已发布不可变快照、快照白名单内的客户可见成品文件及 `manifest.json`（含全文件 SHA-256 与快照哈希）；桌面端或离线模式校验发现任意文件哈希不匹配时 MUST fail-closed 拒绝打开；顾问侧导入回执时 MUST 核验 `engagement_id`、`snapshot_sha256`、受邀审批人身份与整包防篡改摘要，篡改或快照漂移一律返回 409 拒绝且零条入账，合法回执 MUST 原子写入等价的审批记录与事件链。

#### Scenario: Tampered review pack is rejected fail-closed before rendering
- **WHEN** 攻击者或传输错误修改 `.bandi-review.zip` 内任意成品文件或快照 JSON 的 1 个字节后在客户端打开
- **THEN** 校验器 MUST 检测到 SHA-256 不匹配并立即拒绝打开，绝不渲染被篡改的交付内容

#### Scenario: Valid offline receipt imports atomically while tampered or stale receipt returns 409
- **WHEN** 外部老板离线审阅漫剧项目并导出 `.bandi-receipt.json`，顾问导入合法回执；另构造修改 1 字节或指向旧快照的回执尝试导入
- **THEN** 合法回执 MUST 原子写入与在线审批等价的 AC 与终验记录及事件链；被篡改或快照已漂移的回执 MUST fail-closed 拒绝（HTTP 409）且零条审批落盘
