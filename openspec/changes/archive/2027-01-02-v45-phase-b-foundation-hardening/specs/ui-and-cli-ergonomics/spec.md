## ADDED Requirements

### Requirement: Unified Version Constant, One-Step Create-Activate, Auto-Hash Evidence, and Responsive Header
系统 SHALL 从单一版本常量读取 CLI 帮助文本（`bandi --help`）、ASGI 启动横幅（`bandi up`）与 OpenAPI 版本号以消除跨版本文案漂移；`bandi fde eng create` SHALL 支持 `--activate` 开关在传齐 4 项准入材料时一步创建并激活项目；`bandi fde evidence-add --ref <本地文件>` 在未显式传入 `--sha256` 且 `--ref` 指向存在的普通本地文件时 SHALL 自动计算 64 位 SHA-256；内部工作台（`fde-ui`）顶栏与侧栏 MUST 通过省略号截断与响应式断点保证 1440×900 长标题与窄屏下不裁切状态灯、不遮挡顶栏操作按钮。

#### Scenario: Create with --activate transitions engagement directly to active
- **WHEN** 操作员执行 `bandi fde eng create ... --nda ... --sow ... --dri ... --compliance ... --activate`
- **THEN** 系统 MUST 创建并立即完成 D-003 准入校验，使项目进入 `active` 状态；若缺任一项准入材料 MUST 失败提示

#### Scenario: Evidence-add auto-computes SHA-256 for existing local file ref
- **WHEN** 操作员执行 `bandi fde evidence-add <eid> --id ev-1 --ac AC-1 --kind report --ref <existing_file>` 且未传 `--sha256`
- **THEN** 落盘的 `Evidence.sha256` MUST 自动等于该文件的 64 位小写 SHA-256
