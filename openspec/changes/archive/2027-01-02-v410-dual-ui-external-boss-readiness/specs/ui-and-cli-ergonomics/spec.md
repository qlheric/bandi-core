# Spec Delta

## ADDED Requirements

### Requirement: Full Four-View UiMode Propagation and Single-Focus Subtab Architecture in FDE UI
内部工作台（`fde-ui`）SHALL 将顶层 `uiMode`（交付视图 / 专业视图）完整透传至 `OverviewView`、`ArdView`、`EvidenceView` 与 `AdminView` 四个主工位，并通过统一分段切换条（`.subtab-bar`）将默认首屏聚焦至单一主角（`01` 进度与 AC 速览、`02` 需求与验收、`03` 三栏 `HarnessStudioPanel`、`04` 发布快照与邀请/离线验收包导出回导及微信话术），次级运维与企业治理重卡收至二级/三级 Tab；同时 MUST 保持 `fde-ui` 首包 gzip `<= 105,000 B` 且既有 `data-testid` 可测。

#### Scenario: Four main FDE views converge default screen height with clean subtab switching
- **WHEN** FDE 在交付视图下依次打开 `01/02/03/04` 四个主工位默认 Tab
- **THEN** 每个工位默认首屏 MUST 聚焦单一核心任务而不再堆砌 6–10 层垂直长卷，`03` 页默认以 `HarnessStudioPanel` 为主角而不与旧版 `AcWorkerPanel` 上下打架，且 `fde-ui` 首包 gzip 保持 `<= 105,000 B`

#### Scenario: Admin view exports offline review pack, imports receipt, and copies WeChat instructions
- **WHEN** FDE 在 `04 发给客户` 点击导出离线验收包、导入客户 `.bandi-receipt.json` 或复制发给老板的微信操作指引
- **THEN** 系统 MUST 触发受控后端导出/回导入账并在本地生成清晰白话微信转发话术，不暴露内部工作台 URL 或操作令牌

### Requirement: Four Practical Visual Ergonomics Fixes in FDE Workbench
内部工作台（`fde-ui`）SHALL 修复四项实景巡检缺陷：
1. 左侧栏底部旋转徽章改为横向中文短签「内部工作台 · 本地鉴权」，在 `1440×900` 下零裁切；
2. 窄屏（`< 768px`）下 `ToastHost` 定位避让左上角 Logo 与导航栏；
3. `HarnessStudioPanel` 中 AC 选择下拉框对长中文条目截断展示（保留 `title` 与下方单行提示）并锁定下拉框高度 `<= 40px`；
4. 清理 `ArdView` 原始资料卡片底部多余留白并消除 ARD 关键假设区与台账推测区的空白割裂。

#### Scenario: Long Chinese AC text keeps Harness Studio select height within 40px and rail badge unclipped
- **WHEN** 加载含长中文验收标准的漫剧项目并在 `1440×900` 及 `< 768px` 视口检查内部工作台
- **THEN** `HarnessStudioPanel` 的 AC 下拉框高度 MUST `<= 40px`，侧栏底部徽章无文字裁切，且窄屏通知 Toast 不遮挡左上角品牌区
