# ui-and-cli-ergonomics Specification

## Purpose

定义 FDE 管理视图依据项目治理档位（`governance_tier`）按需折叠企业重卡的渐进披露契约、`bandi fde` 99 条扁平子命令收敛为 5 大名词族（同时保留全量向后兼容别名）的 CLI 组织契约，以及 `bandi up` 一站式快捷启动参数与 `--lan` 非回环安全门禁契约。

## Requirements

### Requirement: Governance-Tier Progressive Disclosure in FDE AdminView
FDE 管理视图（`AdminView`）SHALL 在加载项目上下文时读取该项目的权威 `governance_tier` 配置，并在 `relaxable_ceremonies.collapsed_enterprise_panels=true`（`solo_fast`）时默认仅折叠企业治理重卡（`TemplateCatalogPanel`、全局治理跳转入口与 `TeamGovernancePanel`），同时提供一键展开切换；无论处于何种档位，小微核心操作面板（发布快照、客户邀请、证据可见性与变更单）MUST 保持常显且不可被折叠遮蔽。

#### Scenario: Solo fast tier folds only enterprise heavy panels while keeping core panels visible
- **WHEN** 项目的 `governance_tier` 为 `solo_fast`（`collapsed_enterprise_panels=true`）且打开 `AdminView`
- **THEN** 页面 MUST 正常渲染发布、邀请、证据可见性与变更单 4 个核心面板，同时默认折叠企业治理重卡并展示一键展开按钮

#### Scenario: Enterprise strict tier or user expansion reveals all governance panels
- **WHEN** 项目处于 `enterprise_strict` 档位（默认）或在 `solo_fast` 模式下用户点击“展开企业治理面板”
- **THEN** 页面 MUST 完整展示模板目录、全局治理入口与团队治理面板

### Requirement: Five-Family CLI Convergence for Bandi FDE Subcommands
`bandi fde`（`scripts/fde.py`）SHALL 将现有 99 条扁平交付子命令收敛为 5 大顶层名词族（`eng`、`ac`、`portal`、`ops`、`admin`），默认 `--help` 仅清晰展示 5 大族入口；每条既有的扁平子命令 MUST 作为隐藏的向后兼容别名继续可用且行为等价，不得破坏既有脚本与自动化测试。

#### Scenario: Top-level help displays five families instead of ninety-nine flat commands
- **WHEN** 操作员运行 `bandi fde --help` 或 `python scripts/fde.py --help`
- **THEN** 帮助输出 MUST 以 `eng`、`ac`、`portal`、`ops`、`admin` 5 大族为主导航，不以 99 条扁平子命令刷屏

#### Scenario: Family syntax and legacy flat alias execute identically
- **WHEN** 操作员分别运行新家族语法（如 `bandi fde ops preflight --json`、`bandi fde eng portfolio --json`）与对应旧扁平别名（`bandi fde preflight --json`、`bandi fde portfolio --json`）
- **THEN** 两者 MUST 路由至同一处理逻辑并返回一致退出码与 JSON 结果

### Requirement: One-Stop Bandi Up Shortcut Flags With Fail-Closed LAN Guard
顶层 `bandi up` SHALL 支持 `--workspace <dir>`、`--llm-url <url>`、`--enable-docker` 与 `--lan` 快捷启动参数，在启动前完成路径存在性、复用 D-007 规则校验本地/私网 LLM URL（拒绝含凭据、query/fragment、非 `http/https` 或公有云/元数据 SSRF 地址）与安全边界校验，并注入真实下游消费环境变量（`BANDI_ALLOWED_WORKSPACES`/`BANDI_ALLOWED_INTAKE_ROOTS`/`BANDI_LOCAL_LLM_BASE_URL`/`BANDI_PATCH_DOCKER_VERIFIER=1`）；`--lan` MUST 仅在同时显式指定 `--portal-only` 且通过 `exposure_guard` 四项非回环安全前提校验时方可放行，严禁放宽内部 FDE 工作台的回环绑定边界。

#### Scenario: Valid workspace, local LLM URL, and Docker flag populate launch plan
- **WHEN** 操作员运行 `bandi up --workspace <existing_dir> --llm-url http://127.0.0.1:11434 --enable-docker --dry-run --json`
- **THEN** 命令 MUST 返回退出码 0，并在启动计划与子进程环境中注入 `BANDI_ALLOWED_WORKSPACES`、`BANDI_ALLOWED_INTAKE_ROOTS`、`BANDI_LOCAL_LLM_BASE_URL` 与 `BANDI_PATCH_DOCKER_VERIFIER=1`

#### Scenario: LAN flag without portal-only or missing TLS prerequisites fails closed
- **WHEN** 操作员运行 `bandi up --lan --dry-run`（未带 `--portal-only`）或运行 `bandi up --portal-only --lan --dry-run` 但未配齐 TLS / `PORTAL_COOKIE_SECURE=1` / Host / Origin 白名单
- **THEN** 命令 MUST fail-closed 拒绝启动并返回非零退出码 2，且绝不暴露内部工作台至非回环地址

### Requirement: Unified Version Constant, One-Step Create-Activate, Auto-Hash Evidence, and Responsive Header
系统 SHALL 从单一版本常量读取 CLI 帮助文本（`bandi --help`）、ASGI 启动横幅（`bandi up`）与 OpenAPI 版本号以消除跨版本文案漂移；`bandi fde eng create` SHALL 支持 `--activate` 开关在传齐 4 项准入材料时一步创建并激活项目；`bandi fde evidence-add --ref <本地文件>` 在未显式传入 `--sha256` 且 `--ref` 指向存在的普通本地文件时 SHALL 自动计算 64 位 SHA-256；内部工作台（`fde-ui`）顶栏与侧栏 MUST 通过省略号截断与响应式断点保证 1440×900 长标题与窄屏下不裁切状态灯、不遮挡顶栏操作按钮。

#### Scenario: Create with --activate transitions engagement directly to active
- **WHEN** 操作员执行 `bandi fde eng create ... --nda ... --sow ... --dri ... --compliance ... --activate`
- **THEN** 系统 MUST 创建并立即完成 D-003 准入校验，使项目进入 `active` 状态；若缺任一项准入材料 MUST 失败提示

#### Scenario: Evidence-add auto-computes SHA-256 for existing local file ref
- **WHEN** 操作员执行 `bandi fde evidence-add <eid> --id ev-1 --ac AC-1 --kind report --ref <existing_file>` 且未传 `--sha256`
- **THEN** 落盘的 `Evidence.sha256` MUST 自动等于该文件的 64 位小写 SHA-256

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

### Requirement: Automatic Track-2 Engine Discovery API, CLI Subcommands, and Zero-Bloat Studio Selector
后端 SHALL 提供只读探针 `GET /api/fde/engagements/{eid}/harness/engines` 自动探测本机已安装的轨道 2 引擎（`agy`/`claude`/`codex`/`dsh`）并结合项目密级与出口策略返回逐项可用性与中文阻断原因；顶层 `bandi harness` SHALL 支持 `engines`、`run --engine <builtin|agy|claude|codex|dsh>` 与 `review`（跨家族盲审）子命令；`fde-ui` 懒加载 `HarnessStudioPanel` SHALL 仅增加单一极简引擎选择胶囊（禁用项置灰并展示人话原因），复用既有轨迹、Diff 预览与四眼复核界面且保持首包 gzip 零增量。

#### Scenario: Engine probe surfaces availability and L2 policy lock in plain Chinese without adding initial bundle bloat
- **WHEN** FDE 打开 `HarnessStudioPanel` 或运行 `bandi harness engines --engagement <eid> --json`
- **THEN** 系统 MUST 自动列出内置核与本机 4 个轨道 2 引擎的可用状态及密级阻断人话原因，且 `fde-ui` 首包 gzip 体积 MUST 继续满足既有预算上限

### Requirement: Delivery-Closure CLI Commands, Docker Tier-1 Flag, Non-Code Scaffold, and Studio Actions
顶层 `bandi harness` SHALL 扩展支持 `run --docker --docker-runner`、`promote`（独立四眼晋升正式证据）与 `export-pack`（导出并可选验签离线补丁交接包），顶层 `bandi` SHALL 新增 `init-noncode-suite` 脚手架生成五大行业 24 条确定性试点套件；懒加载 `HarnessStudioPanel` SHALL 在右栏提供同屏独立四眼晋升按钮、离线补丁包下载按钮、自动发现的非代码套件选择器与三层红线明细，同时保持 `fde-ui` 首包 gzip 零增量。

#### Scenario: CLI supports non-code scaffolding, Docker Tier-1 verification, promotion, and pack export
- **WHEN** 操作员依次执行 `bandi init-noncode-suite --domain sop_qa --workspace <dir>`、`bandi harness run --docker ...`、`bandi harness promote ...` 与 `bandi harness export-pack ... --verify`
- **THEN** 各子命令 MUST 按契约产出合法试点套件、显式执行 Tier-1 断网容器或 fail-closed 报错、完成四眼证据晋升并导出离线验签通过的补丁交接包

#### Scenario: HarnessStudioPanel surfaces promotion and patch-pack controls without initial gzip bloat
- **WHEN** 构建 `fde-ui` 并在工作台打开 `HarnessStudioPanel` 检视 `awaiting_review` / `promoted` 会话
- **THEN** `fde-ui` 首包 gzip MUST 继续保持 `<= 105,000 B`，且面板右栏清晰提供独立复核晋升、已晋升证据编号与补丁包下载入口

### Requirement: ACP Transport CLI Flags, Follow-Up Command, and Studio Multi-Turn Controls
顶层 `bandi harness` SHALL 扩展支持 `run --transport <stream_cli|acp_stdio>` 与 `followup` 子命令（对活跃 `agy` ACP 会话发起同沙箱多轮追问），并在 `POST .../harness/sessions/{sid}/permission` 中透明唤醒等待中的 ACP 权限桥接请求；懒加载 `HarnessStudioPanel` SHALL 在选中 `agy` 时提供「ACP 交互多轮」切换，并在活跃 ACP 会话展示同沙箱追问输入框，保持 `fde-ui` 首包 gzip 零增量。

#### Scenario: CLI and Studio support agy acp_stdio launch, live PEP resolution, and multi-turn followup
- **WHEN** 操作员在 CLI 执行 `bandi harness run --engine agy --transport acp_stdio ...` 与 `bandi harness followup ...`，或在 `HarnessStudioPanel` 选中 `agy` 并勾选 ACP 交互模式
- **THEN** 系统 MUST 透传 `transport="acp_stdio"`、复用同一 PEP 审批卡完成实时授权，且 `fde-ui` 首包 gzip MUST 继续满足 `<= 105,000 B`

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
