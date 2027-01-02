## ADDED Requirements

### Requirement: Decoupled Reading-Density Toggle and Cross-Page Harness Job Store
`fde-ui` 顶栏 SHALL 收口为唯一「交付视图 / 专业视图」阅读密度切换开关，严格与后端 `governance_tier`/密级/门禁解耦（切换视图绝不修改后端权限或审批流程）；前端 SHALL 通过零依赖 `useSyncExternalStore` 状态模块（`fde-ui/src/state/harnessJobStore.ts`）管理活跃 Harness 执行流与通知，切页不断流且无活跃任务时零定时器、零心跳与零静态重渲染。

#### Scenario: Switching reading density never alters backend governance tier or triggers idle rerenders
- **WHEN** FDE 在顶栏切换「交付视图 / 专业视图」并在工作台静置 5 秒
- **THEN** 前端 MUST 仅调整界面信息密度与引导文案而不发任何后端写请求修改 `governance_tier`，且无活跃任务时 5 秒静置非时钟重渲染为 0

### Requirement: Lazy Three-Column Harness Studio Workbench and Native Harness CLI
`fde-ui` SHALL 以按需懒加载方式提供三栏 Harness Studio 舞台（左栏会话与 Append-Only Checkpoint 树、中栏折叠只读步骤时间轴 + PEP 审批卡 + 单栏自然语言目标输入框、右栏代码 Diff / 非代码校验双态检查器与同屏四眼复核操作，严禁作者一键自批晋升）；顶层 `bandi` CLI SHALL 提供 `bandi harness` 子命令支持纯 wheel 空白机探测（`sense`）、运行（`run`）与查看会话（`status`）。

#### Scenario: Harness Studio loads lazily within frontend gzip budget and enforces four-eyes review separation
- **WHEN** 构建 `fde-ui` 并在工作台打开 Harness Studio 审阅待复核产物
- **THEN** `fde-ui` 首包 gzip 体积 MUST 保持在 CI 预算上限（`<= 117,760 B`）内，且 Harness Studio 位于独立懒加载分包；产物检查器明确展示 4 问摘要并禁止同人自批或跳过四眼直推晋升

### Requirement: Static Visible Copy Hygiene Gate
仓库 SHALL 提供 `scripts/check_visible_copy.py` 并纳入 `scripts/verify.py` 架构边界门禁，自动扫描双前端可见文案、`bandi --help` 与 `harness_driver` 输出，硬阻断内部研发工单号（`D-xxx` / `B-xxx`）、`（按需懒加载）`、裸内部错误码、预填未证实成功模板及高风险绝对化措辞（`零幻觉`/`零误报`）。

#### Scenario: Visible copy gate catches internal ticket ID or overclaiming copy injected into UI
- **WHEN** 在测试副本的前端可见文本中注入 `B-999` 或 `零幻觉` 并运行 `scripts/check_visible_copy.py`
- **THEN** 门禁脚本 MUST 返回非零退出码并精确报告违规文件路径与行号
