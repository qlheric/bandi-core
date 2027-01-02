## ADDED Requirements

### Requirement: Safe Batch Launch and Preview-Locked Release Publishing
内部工作台（`fde-ui`）的批量派发与发布面板 SHALL 消除静默代决与未核验发布风险：`AcBatchLauncher` MUST 严格区分默认全选与用户主动清空（0 选中时硬禁派发按钮），拒绝非法依赖语法并仅展示当前批量支持的执行模式，严禁静默降级或全量扇出；`ReleasePanel` 在预览未完成或失败（`preview === null`）时 MUST 硬禁发布按钮，并在发布请求中锁定 `expected_candidate_sha256`。

#### Scenario: Clearing all ACs in AcBatchLauncher disables dispatch instead of fanning out all ACs
- **WHEN** 用户在 `AcBatchLauncher` 点击清空所有已选 AC
- **THEN** 派发按钮 MUST 处于禁用态且计数显示 `0`，绝不静默回退派发全部 AC

#### Scenario: ReleasePanel disables publish when preview fails or is loading
- **WHEN** `ReleasePanel` 的发布预览请求尚未完成或返回错误（`preview === null`）
- **THEN** 发布按钮 MUST 禁用，阻止在未核验预览内容时盲目发布快照

### Requirement: Live Pre-Cutover Wiring, Unified Next-Action Truth Lights, and Complete Theme Tokens
`AdminView` 切服前 5 项检查 SHALL 直接对接后端现有受控 CAS 写接口（无权角色展示只读责任人）；`NextActionBar` SHALL 消费同源 `getHarnessNext` 并将进度拆分为独立事实灯（覆盖率 / 客户签收 / 生产环境验证 / 上线双签），支持带对象后缀阻塞码前缀查表；`fde-ui/src/styles.css` MUST 在浅/深主题完整定义 `--accent`/`--surface`/`--surface-2`/`--border`/`--warn`/`--bad` 令牌。

#### Scenario: Parameterized blocker codes map cleanly without raw code leakage
- **WHEN** 项目存在 `emergency_post_review_overdue:CR-001` 等带对象后缀阻塞码
- **THEN** 前端分类与文案映射 MUST 按前缀准确归类为待办/红线并展示中文提示而非原文直出

### Requirement: Frontend Bundle Budget Headroom and Grouped Clean CLI Help
通过拆分 `fde-ui/src/api.ts` Barrel 与 `fde-portal/src/portalPages.tsx` 按路由懒加载（配等高骨架守住 `postNavCls < 0.05`），基于 React 19.2 运行时（`react-vendor` 实测 `68,805 B` gzip）物理基线，首包 gzip 体积 MUST 降至 `fde-ui <= 105,000 B`（距 CI 上限 `117,760 B` 留足 `>= 12 KB` 余量）与 `fde-portal <= 82,000 B`（距 `test_v40` `85,000 B` 与 CI 上限 `87,040 B` 留足余量）；顶层 `bandi --help` MUST 按职责分组展示并清除研发内部工单号（`D-xxx` / `B-xxx`）。

#### Scenario: Split bundles satisfy strict gzip ceilings without breaking layout stability
- **WHEN** 构建 `fde-ui` 与 `fde-portal` 并运行预算检查与无头浏览器 CDP 校验
- **THEN** `fde-ui` 首包 gzip MUST `<= 105,000 B`、`fde-portal` 首包 gzip MUST `<= 82,000 B`，浅/深主题 `.ops-tab.is-active` 具备正常对比度，且 `postNavCls < 0.05`
