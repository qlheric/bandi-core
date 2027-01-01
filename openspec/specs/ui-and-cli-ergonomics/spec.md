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
