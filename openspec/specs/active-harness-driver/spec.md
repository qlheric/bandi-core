# active-harness-driver Specification

## Purpose

定义班底主动式交付状态机驱动器、原生交付动作 CLI/UI 收编以及面向外部强 Agent 的只读反向驱动协议，使“班底 + 任意本机强 Agent”能够脱离临时胶水脚本、按权威阶段门禁可复跑地完成全流程交付。

## Requirements

### Requirement: Deterministic Active Delivery State Driver
系统 SHALL 提供纯只读派生的交付状态驱动能力（零第二状态机、不新增持久化状态表），基于项目既有真实账本与门禁状态，确定性推导当前所处交付阶段（覆盖准入、客户驳回重修、口径回查、摸底与需求锁版、AC 施工交付、独立四眼复核、打包落地、环境真伪核验与上线包组装、门户发布与双签、切服移交十类状态）、阻塞清单、下一条必做动作、所需产物契约、缺失的环境真伪维度及可直接执行的 CLI 指令。

#### Scenario: Client rejection takes precedence over normal progression
- **WHEN** 某项目存在已驳回的客户验收标准（AC）且调用方通过 CLI `bandi next --engagement <eid> --json` 或 `GET /api/fde/engagements/{eid}/next` 查询下一步动作
- **THEN** 系统 MUST 将 `phase` 判定为 `client_rework`、优先输出该被驳回 AC 的客户驳回原文，并给出可直接执行的 `bandi rework` 命令与产物契约，不得将项目误报为发布就绪

#### Scenario: Missing evidence fidelity blocks blind green readiness
- **WHEN** 项目所有 AC 均已关联有效证据，但尚缺少全量数据规模验证或冷开浏览器首屏验证或依赖锁校验
- **THEN** 系统 MUST 在下一步响应中显式列出 `fidelity_gaps`（未验证环境维度清单）并将 `honesty_banner_required` 置为 `true`，不得省略缺口直接宣称生产全量已验

#### Scenario: Portal-only isolation and scope enforcement on HTTP endpoint
- **WHEN** 服务以 `portal_only` 模式运行或操作员令牌的 `engagement_scopes` 不包含目标项目并请求 `GET /api/fde/engagements/{eid}/next`
- **THEN** `portal_only` 模式 MUST 返回 HTTP `404`，越权操作员 MUST 返回 HTTP `403`

### Requirement: Native CLI Consolidation for Core Delivery Actions
顶层 `bandi` CLI SHALL 原生提供五类核心交付动作子命令：`deliver`、`takeover`、`pack-export`、`apply-pack --dry-run` 与 `rework`，统一支持 `--json` 机器可读输出与明确非零失败退出码，且 MUST 严格继承数据密级、路径囚禁、测试防作弊锁与四眼独立复核红线。显式传入 `--docker` 执行 `deliver`/`takeover` 时 MUST 自动启用 Tier-1 容器验真并在不可用或 0 测试执行时 fail-closed 返回 `failed` 与非零退出码。

#### Scenario: Native patch delivery via bandi deliver
- **WHEN** 操作员或外部 Agent 执行 `bandi deliver --engagement <eid> --ac <ac_id> --mode local_patch_proposal --patch-file <file> --workspace <dir> --docker --docker-runner pytest --test-target <target> --json`
- **THEN** 系统 MUST 在隔离沙箱中应用补丁并运行 Tier-0/Tier-1 验真，输出包含 `run_id`、`status`、`artifact_sha256` 与补丁审阅摘要的 JSON，且不对原始目标工作区执行直接写入

#### Scenario: Native HITL takeover and pack export preserve four-eyes SoD
- **WHEN** 操作员对失败的 AC 执行运行 `bandi takeover` 生成派生子运行，或对未通过四眼独立复核的运行执行 `bandi pack-export`
- **THEN** `bandi takeover` MUST 派生新 `run_id` 并强制重走完整沙箱验真（零信用继承），而 `bandi pack-export` 对未通过独立四眼签认的运行 MUST 拒绝导出并返回非零退出码

#### Scenario: Read-only dry-run precheck for apply-pack
- **WHEN** 操作员执行 `bandi apply-pack <pack.zip> --target-repo <repo> --git-branch <branch> --dry-run --json`
- **THEN** 系统 MUST 完成补丁包离线验签、补丁头安全校验、目标仓 `.git/config` 高危项扫描及分支/工作树状态预检，且对目标仓库保持零字节修改与零分支创建

#### Scenario: Native rework invalidates stale AC evidence with client reason
- **WHEN** 操作员对被客户驳回的 AC 执行 `bandi rework --engagement <eid> --ac <ac_id> --json`
- **THEN** 系统 MUST 作废该 AC 下尚未作废的关联证据并同步追加事件账，输出作废列表与包含客户驳回原文的整改指令

#### Scenario: Explicit docker flag enforces fail-closed verification without env var
- **WHEN** 操作员在未设置环境变量 `BANDI_PATCH_DOCKER_VERIFIER` 的 Shell 中执行 `bandi deliver --docker` 或 `bandi takeover --docker`，且本机 Docker daemon 不可用或镜像缺失
- **THEN** 系统 MUST 自动尝试启用容器验真并因容器不可用而 fail-closed 失败，返回 `ac_run.status="failed"`、`ok=false` 与非零退出码，绝不静默返回 `status="disabled"` 与 `completed`

#### Scenario: Explicit docker flag runs container verification without pre-exporting env var
- **WHEN** 操作员在未手设 `BANDI_PATCH_DOCKER_VERIFIER` 的环境下执行 `bandi deliver --docker --docker-runner pytest` 且有效验证器运行通过
- **THEN** 系统 MUST 实际执行 Tier-1 隔离测试并在 `tier1_report` 中记录 `executed=true` 与 `passed=true`

### Requirement: Read-Only MCP Reverse-Driver Tool
标准受控 MCP Streamable HTTP 服务端 SHALL 暴露只读工具 `bandi_next_action`，供外部强 Agent 按统一协议拉取与 `bandi next --json` 同构的下一动作计划、产物契约与环境真伪缺口，并严格保持只读零写入与会话/项目作用域隔离。

#### Scenario: Authorized agent queries bandi_next_action via MCP
- **WHEN** 已鉴权且拥有目标项目作用域的外部 Agent 通过 `POST /mcp` 调用 `tools/call` 执行 `bandi_next_action`
- **THEN** 服务端 MUST 返回与 `bandi next --json` 同口径的结构化下一步计划且 `readOnlyHint` 为 `true`，不修改任何交付状态文件

#### Scenario: Out-of-scope or unauthenticated MCP call rejected
- **WHEN** 缺少有效鉴权或 `engagement_scopes` 未授权目标项目的客户端调用 `bandi_next_action`
- **THEN** 服务端 MUST 拒绝请求并返回相应鉴权或越权错误，绝不泄露他项目数据

### Requirement: Workbench Direct Patch Import and Guided Pack Application
内部工作台（`fde-ui`）SHALL 在 AC 员工面板提供按需懒加载的「直接导入补丁入沙箱」交互入口，并在补丁审阅器中提供四眼通过后的 `bandi pack-export` / `bandi apply-pack` 引导与只读预检指令，同时确保前端首包 gzip 体积不超过既有预算红线。

#### Scenario: FDE imports external agent patch through UI into sandbox
- **WHEN** FDE 在工作台 AC 面板打开懒加载的补丁导入弹窗、粘贴或载入 SEARCH/REPLACE 补丁并选择允许工作区提交
- **THEN** 系统 MUST 通过受鉴权内部 API 将补丁送入隔离沙箱执行 Tier-0/可选 Tier-1 验真并落盘为可复核的 `ac_run`，绝不绕过沙箱直接改写工作区文件

### Requirement: Portable External-Agent Reverse-Driver Skill Protocol
仓库 SHALL 提供框架无关的标准外部 Agent Skill 文档（`skills/bandi-harness-driver/SKILL.md`），明确规定外部强 Agent 驱动班底交付的四步闭环（查询 `bandi next` / `bandi_next_action` → 本地受限施工 → 仅经原生 `bandi` CLI 提交产物 → 诚实声明环境真伪标签），并明示禁止编写临时脚本直调内部模块与禁止伪造全量验证标签。

#### Scenario: Skill protocol documents complete loop and hard redlines
- **WHEN** 任意外部 Agent（Claude Code / Codex / Antigravity / DSH）读取 `skills/bandi-harness-driver/SKILL.md`
- **THEN** 文档 MUST 明确包含 `bandi next`、`deliver`、`takeover`、`pack-export`、`apply-pack`、`rework` 命令用法、MCP `bandi_next_action` 协议及数据密级/四眼复核/环境真伪诚实声明红线

### Requirement: No Pre-Filled Unverified Green Verdicts or Source-Repo Script Dependencies in Harness Guidance
主动式交付状态驱动器（`v2/fde/harness_driver.py`）生成的所有人类或外部 Agent 推荐命令 SHALL 严守事实与授权边界：严禁在推荐命令中预填未经实测的成功数据或人类审批结论（如 `--verdict pass`、`--samples 100 --divergences 0 --rollback-tested`、`--decision approved`），必须改为显式占位符；同时所有推荐命令 MUST 仅引用可随纯 `pip/uv` wheel 安装即用的 `bandi` 正式子命令，彻底消除对源码仓 `python scripts/fde_portal_admin.py` 的硬依赖。

#### Scenario: Review and shadow recommendations never prefill pass or approved
- **WHEN** 项目处于 `independent_review` 或 `shadow_gate_unmet` 阶段并调用 `bandi next --json`
- **THEN** 返回的 `recommended_commands` MUST 使用 `<approved|rejected>`、`<pass|fail>`、`<实测样本数>` 等显式占位符，绝不包含预填的 `--decision approved` 或 `--verdict pass`

#### Scenario: Pure wheel installed CLI executes all harness-recommended portal admin commands without scripts directory
- **WHEN** 在不含源码仓 `scripts/` 目录的独立虚拟环境中通过 wheel 安装 `bandi`，并执行 `bandi next` 推荐的发布、邀请、证据可见性与紧急变更复盘子命令
- **THEN** 所有推荐命令 MUST 以 `bandi ...` 正式子命令形式存在并可正常解析执行，不报 `scripts/fde_portal_admin.py` 文件不存在错误
