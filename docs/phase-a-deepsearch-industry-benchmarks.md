# 多路公网 DeepSearch 跨行业对标调研与可迁移机制报告（Doc 2）

> **目标工作区**：[bandi_kernel_freeze_handover](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover)  
> **关联文档**：
> - Doc 1：[phase-a-retrospective-and-live-audit.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-retrospective-and-live-audit.md)（全流程复盘与非破坏性实测）  
> - Doc 3：[phase-a-remediation-dispatch-plan.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-remediation-dispatch-plan.md)（`v4.4+` 可派单整改方案与门禁）  
> - 试炼原账：[phase-a-stock-tool-trial-ledger.md](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-stock-tool-trial-ledger.md)  
> **调研性质**：纯只读跨行业对标（零业务源码改动、零凭据接触、所有外部 URL 均经实时检索与可达性核验）

---

## 1. 结论先行（行业对标核心判断）

老大，经过 6 路并发公网 DeepSearch（Track A～F）与 `bandi_kernel_freeze_handover` 现行架构（`v4.3.2`）逐行对照，核心工程判断如下：

1. **班底（Bandi）绝不应从零造“重型即时聊天引擎”或“原生大模型编码内核”，而应定位为“受控交付治理底座 + 轻量化双向协作外壳”**。`stock-tool` 一期试炼中暴露的 64 条缺陷（`D-001`～`D-064`）与 4 条环境坑（`P-001`～`P-004`），本质上都是 B2B 软件交付工程领域已被行业跑通的标准问题；用 25%/25%/50% 中的“外脑人工代工”硬扛，不如把成熟机制按班底红线（`vendor/**` 只读、R1～R6、`check_frontend_budgets.mjs`、7 核心文件行数预算、`audit_legacy_retirement.py` 禁复活退役模块）做轻量化移植。
2. **Track A（异步双端协作与 SoD 解锁）**：借鉴 **Rocketlane / Moxo / Dock / Linear Customer Requests / Arrows / Zendesk AI Summaries / SoD On-Behalf-Of Proposal**，不要在已退役 `v2/touch`（飞书）上死灰复燃，也不做 IM 群聊；而是在既有 `v2/portal/` 内建**绑定对象（AC / CR / Milestone）的轻量异步信件线程**（`portal_messages.py`）+ **AI 人审草拟（`letter_drafter.py`，Human-Reviewed Auto-Draft，L2 气隙项目强制仅用本地模型或零出站模板，fail-closed 拦截云端外发）**（`REM-02`），叠加 **FDE 代提 CR / 独立老板审批的 Proposal-Exception 模式**与**一等公民 `MilestoneSignoff`（`milestone_signoff.py`）**（`REM-03`）以及**分受众白话交付包（`REM-12`）**，直接根治 `D-047`、`D-048`（实测死锁件 `cr_478b66db62d6d89476088617.json`）与 `D-045`。
3. **Track B（双视角信任门户 UX）**：借鉴 **Vanta（Trust Center vs Auditor Views）/ Drata Audit Portal / Jira Service Management（JSM）**，将同一套不可变证据底座拆成**“老板白话视角（`boss_plain`）”与“技术验收视角（`tech_audit`）”**，并引入首屏 3 步动态引导条、19 条合同条款 ↔ 8 条 AC 映射与直达被测系统（如 `18765`）的 Deep Link（`REM-04`），同时推动 FDE 工作台信息架构梳理与窄屏/Toast 收口（`REM-14`）。受制于 `fde-portal` 当前首包 gzip 已达 `84,602 B / 87,040 B`（仅余 `2,438 B` 空间），新增向导/信件/双视角必须走 `React.lazy` 懒加载分包，且必须先在 Wave 0 解决 `v2/portal/http_api.py` `961 > 950` 行回归（拆分为 `http_read.py` / `http_write.py` 降至 **≤840 行**，`REM-01`）。
4. **Track C（桌面/服务封装、零安装门户与内网穿透）**：借鉴 **Tauri v2 System Tray + Sidecar / WinSW / Tailscale Serve & Funnel / Cloudflare Tunnel / `fatedier/frp` / Replicated `troubleshoot.sh`**，解决 Windows Session 0 服务隔离与“脱离本机就瘫痪”（`D-062/063/064`）：FDE 端采用 **WinSW 托管后台服务 + 轻量 Tauri v2 托盘灯语**（非管理员权限自动降级 Per-User 模式）；Portal 端提供**中心托管零安装 HTTPS 与本地 `0.0.0.0` 一体双模**；远程暴露默认走 `0.0.0.0` + LAN 扫码 / Tailscale Serve，面向国内网络 DERP 延迟与无公网域名场景优先支持 **`frp` + TLS 反代 / Cloudflare Tunnel**（显式配合 `PORTAL_TRUST_PROXY` 与 CSRF/限流）；交付客户机前强制跑声明式 `Preflight` 与脱敏 `SupportBundle`（`REM-05`），并在 Wave 3 将 **94** 条扁平 CLI 收敛至 **5** 大顶层动词族（`REM-13`）及升级 `doctor.rs` 为默认零写入只读并正式退役旧 `install_autostart.ps1`（`REM-15`）。
5. **Track D（受管强模型接入与可交接轨迹）**：借鉴 **GitHub Agent HQ / OpenHands / Langfuse Session Replay / Devin Playbooks / Palantir FDE Playbook**，承认本地 8B 模型难以独立完成多文件全栈补丁（`D-014/033/053`），通过**受管 Builder SPI（`builder_spi.py`，L2 气隙项目硬拦截外网出站）**对接外部强编码 CLI/Agent 产出标准 Patch，强制回流班底四眼 SoD 与 `AcDeliveryPlaybook` 轨迹沉淀（`REM-07`）；补齐 **UI 补丁导入弹窗 + 一键 `Pack→Verify→Apply→Merge` + 跨文件盲审 & 浏览器 E2E 挂载**（`REM-08`）；提供 **`bandi env-build` 项目 Docker 镜像 + `tsc/vite` 前端 Tier-1 + Red-First 测试基线工位 + TDRL 轮次修复 + `>512 KiB`/`>800 行` 透明诊断**（`REM-09`）；并用语言分桶配额补全大型 Monorepo `discover`（`REM-11`），彻底消灭同事接盘时的“黑盒代工 50%”。
6. **Track E（口语立项与主动式 Pre-Mortem）**：借鉴 **GitHub Spec Kit / AWS Kiro（EARS 句式）/ Google SRE PRR / AWS ORR + Custom Lens / Gary Klein Pre-Mortem / Amazon PR/FAQ**，把售前阶段 0 从“纯人扛”升级为**口语→EARS/ARD/AC 向导 + 开工前置四件套骨架 + 生命周期 Pre-Mortem 风险反问卡**（`REM-10`），配合大仓多语言与 `AGENTS.md`/`briefs/`/`@router` 摸底（`REM-11`）及分受众交付包导出（`REM-12`）。
7. **Track F（并发隔离与切换门禁）**：借鉴 **12-Factor Config / Signadot 多环境隔离 / Temporal Event-History Replay / Outbound Sink Intercept / Cutover Runbook**，把阶段 2 人工揪出的 6 颗并跑雷（硬编码路径、双推、`quant-lens` `21:20` 快照撞车等）产品化为**Tier-0 并发副作用静态扫描 + 窗口化切生产门禁 + `bandi-data`（`eng-2026-01`）向后兼容迁移与 `--rollback`**（`REM-06`）。

---

## 2. 6 路并发公网 DeepSearch 总览表

| 赛道 | 对应班底核心痛点（`D-*` / `P-*`） | 顶级行业对标标杆 | 核心可迁移机制（Transferable Pattern） | 目标整改 ID |
|---|---|---|---|---|
| **Track A**<br>双端异步信件 + AI 总结 + CR 解锁 | `D-047`（无双向消息/AI 信件）、`D-048`（单老板 CR 四眼死锁）、`D-045`（无里程碑签收）、`D-057`（交接包缺人话说明书）、`D-038/042/049` | Rocketlane、Moxo、Dock、Linear Customer Requests、Arrows、Zendesk AI Summaries、SoD Proposal-Exception | 对象绑定异步信件线程（`portal_messages.py`）、AI 阶段信件草稿人审发送（`letter_drafter.py`）、FDE 代提 CR + 老板独立审批解锁、一等公民 `MilestoneSignoff`、分受众交付包 | `REM-02`<br>`REM-03`<br>`REM-12` |
| **Track B**<br>双视角 UX + 首屏向导 + 合同↔系统直达 | `D-060`（老板黑话困惑）、`D-061`（门户缺向导与被测入口）、`D-027`（术语残留）、`D-011/013/017/021/026/046` | Vanta（Trust Center vs Auditor Views）、Drata Audit Portal、Jira Service Management（JSM） | 同一证据底座的双视角切换（`boss_plain` vs `tech_audit`）、首屏 3 步向导、19↔8 映射与目标系统直达、FDE UI 信息架构瘦身与窄屏/Toast 收口 | `REM-04`<br>`REM-12`<br>`REM-14` |
| **Track C**<br>桌面/服务封装 + 零安装门户 + 远程访问 + 异机体检 | `D-062`（未封装/无自启自愈）、`D-063`（锁死 `127.0.0.1`）、`D-064`（缺异机预检交付包）、`D-004/005/010/012`、`P-001~003` | Tauri v2 Tray + Sidecar、WinSW / NSSM、Tailscale Serve & Funnel、Cloudflare Tunnel & `frp`、Replicated `troubleshoot.sh` | WinSW（Per-User 自动降级）+ Tauri v2 托盘、Portal 托管/`0.0.0.0` 双模与隧道暴露、声明式 `Preflight` + 脱敏 `SupportBundle`、CLI **94→5** 收敛、`doctor.rs` 只读零写入与退役旧脚本 | `REM-05`<br>`REM-13`<br>`REM-15` |
| **Track D**<br>受管强模型 + 红灯基线 + 前端验证 + 交接回放 | `D-053`（本地 8B 写不动多文件）、`D-029`（无前端 `tsc/vite`）、`D-032~035`、`D-052/054/055/056`、`D-007/008/014/018`、`P-001~004` | GitHub Agent HQ & Coding Agent PR Loop、OpenHands、Langfuse Session Replay、Devin Playbooks、Palantir AI FDE | 受管 Builder SPI（L2 fail-closed）+ 四眼 SoD + `AcDeliveryPlaybook`、UI 导入与一键 `Pack→Verify→Apply→Merge` + 跨文件盲审、`bandi env-build` + `tsc/vite` + Red-First + `>512 KiB` 诊断、多语言 `discover` | `REM-07`<br>`REM-08`<br>`REM-09`<br>`REM-11`<br>`REM-13` |
| **Track E**<br>口语立项 + 开工四件套 + 主动 Pre-Mortem | `D-001`（无口语→ARD 向导）、`D-002`（无开工前置四件套）、`D-050`（隐性真实场景漏探）、`D-059`（无场景化反问）、`D-006/007` | GitHub Spec Kit、AWS Kiro（EARS）、Google SRE PRR、AWS ORR + Custom Lens、Gary Klein Pre-Mortem、Amazon PR/FAQ | 口语→EARS/ARD/AC 向导 + 开工四件套骨架、动态 Pre-Mortem 风险反问卡（只收实证不收口头承诺）、大仓多语言配额 + `AGENTS.md`/`briefs/` + FastAPI `@router` 提取 | `REM-10`<br>`REM-11` |
| **Track F**<br>多环境并发隔离 + 窗口切换门禁 + 存量迁移 | `D-058`（缺并跑副作用扫描与切换门禁）、`D-064`、阶段 2 6 颗并跑雷与 `eng-2026-01` 存量兼容 | 12-Factor Config、Signadot Staging Isolation、Temporal Event-History Replay、Outbound Sink Intercept | Tier-0 并发副作用静态扫描 + 窗口切生产门禁（如避开 `quant-lens` `21:10-21:35`）+ `bandi-data`（`eng-2026-01`）向后兼容迁移与 `--rollback` | `REM-06` |

---

## 3. Track A～F 逐路标杆深拆

> 约束基线核对（下文所有取舍均严格对齐现状实证）：  
> - **R2 命名禁区**（[scripts/verify.py:143-185](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/verify.py#L143-L185)）：除 `v2/bridge/**` 与 `R2_ALLOWED` 显式白名单外，新增 `v2/**` 代码标识符**禁止**出现 `idempot`、`budget`、`audit`；  
> - **7 核心文件行数上限**与 **Wave 0 回归**：当前 [v2/portal/http_api.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/http_api.py) 已涨至 **961 行**（超 `< 950` 上限，`test_portal_http_api_modular_slimming_targets` 失败），[v2/console/fde_routes.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/console/fde_routes.py) 达 `917/920`、[AcWorkerPanel.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/AcWorkerPanel.tsx) 达 `550/550`——**所有新增后端能力必须拆进独立子模块，严禁继续往这 7 个文件塞代码**；  
> - **前端体积上限**（[scripts/check_frontend_budgets.mjs:25-39](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/check_frontend_budgets.mjs#L25-L39)）：`fde-portal` 首包 gzip 已达 `84,602 B / 87,040 B`（仅剩 `2,438 B`），`fde-ui` 为 `110,634 B / 117,760 B`（剩 `7,126 B`）——**所有新增前端向导/抽屉/视图必须走懒加载独立 chunk**；  
> - **退役红线**：[scripts/audit_legacy_retirement.py](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/audit_legacy_retirement.py) 严禁复活 `v2/touch`（飞书）、M1、旧 `v2/console/server.py`。

---

### 3.1 Track A：双端异步收发信 + AI 自动信件总结 + CR 单人解锁（`REM-02`、`REM-03`、`REM-12`）

#### A1. Rocketlane Client Portal & AI Updates / Billing Gates
- **来源名称**：Rocketlane Client Onboarding Portal / AI Updates (Nitro) / Billing Gates
- **完整真实 URL**：
  - `https://www.rocketlane.com/blogs/customer-onboarding-portal`
  - `https://www.rocketlane.com/blog-categories/product-updates`
  - `https://www.rocketlane.com/people-finance/invoicing`
  - `https://www.rocketlane.com/compare/rocketlane-vs-kantata`
- **核心工程/产品机制**：
  1. 将项目计划、阶段里程碑签收（Task/Milestone Approvals）、客户门户双向消息及财务开票门禁（Billing Gates）统一挂载在同一项目对象图上，避免“聊天在微信、证据在邮件、签字在 PDF”；
  2. **AI 自动阶段更新草稿（AI Updates）**：基于已完成的任务、会议纪要与阻塞状态，自动为客户生成大白话进度摘要与邮件简报草稿，再交由交付顾问确认发出；
  3. 里程碑签收（Milestone Signoff）是一等公民对象，直接驱动分期付款放行（对应一期 40%/60% 里程碑）。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：全仓扫描 `v2/portal/`、`v2/console/`、`fde-ui/src/`、`fde-portal/src/` 查无 `portal_messages` / `two_way` / `letter_draft` 与 `MilestoneSignoff`（`D-047`、`D-045`）；[v2/portal/mailer.py:425-491](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/mailer.py#L425-L491) 仅有单向 `send_go_live_otp` SMTP 发信；[go-live-packet.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/go-live-packet.json) 只有最终 `Go-Live` 双签，`40%` 演示签字只能线下手写备忘录；[v2/fde/handover_report.py:1-407](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/handover_report.py#L1-L407) 仅导出技术 HTML 报告，无法自动生成如 `deliverables/09`（给老板一页纸）与 `deliverables/10`（给技术同事速查）那样的双受众信件。
  - **取舍建议**：**不做** Rocketlane 那种重型实时聊天室与多租户 SaaS 计费网关，而是先经 Wave 0 将 `v2/portal/http_api.py` 拆分为 `v2/portal/http_read.py` / `v2/portal/http_write.py`（降至 **≤840 行**，`REM-01`），再新增轻量级 `v2/portal/portal_messages.py`（纯 JSONL 线程存储 + 对象绑定 `object_type: engagement|ac|cr|milestone|stage_letter`，`REM-02`）、`v2/fde/letter_drafter.py`（`REM-02`）、`v2/portal/milestone_signoff.py`（一等公民 `MilestoneSignoff` 模型，支持 `demo_40`/预检阶段门禁，`REM-03`）与 `v2/fde/handover_templates.py`（分受众白话交付包，`REM-12`）。**L2 气隙约束**：AI 信件草拟对 `data_level == "L2"` 项目默认强制仅调用本地模型或结构化确定性白话模板，严禁向公网 LLM API 出站任何代码/持仓/交易正文。

#### A2. Moxo Client Interaction Workflows
- **来源名称**：Moxo Client Onboarding & Interaction Workflows
- **完整真实 URL**：`https://www.moxo.com/workflow/customer-onboarding`
- **核心工程/产品机制**：面向金融、律所等强合规场景，用“结构化交互工作区（Actionable Workspaces）”替代散落的微信和邮件——每条消息线程内部可直接内嵌待办动作（审批卡、表单填写、文件签收）以及超时自动催办（Automated Nudges）。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：老板日常靠“UU 远程看页面 + 微信传话”获取 FDE 进展，FDE 与 Portal 间没有任何动作卡片流转；`fde-portal` 的 `PortalActionBanner` 仅聚合了 AC/CR/GoLive 的只读提醒，无法直接在一条信件下发起“回复确认 / 提交补充约束 / 签收阶段”。
  - **取舍建议**：在 `fde-portal` 与 `fde-ui` 中增加极简“项目信箱（Inbox）”抽屉（Portal 侧必须懒加载 chunk 以保 `<= 85 KiB` 预算），每封 FDE 发出的阶段信可附带 1 个结构化动作按钮（如“确认今日可停更演练”“查看 AC-7 证据”“去签收阶段一”），点击直接深链跳转对应卡片并留存 `responded_at` 状态；不引入外部移动 App 推送依赖，保持与零外部依赖原则一致（`REM-02`、`REM-03`）。

#### A3. Dock Mutual Action Plan (MAP) & Lightweight Client Rooms
- **来源名称**：Dock Mutual Action Plan (MAP)
- **完整真实 URL**：`https://www.dock.us/features/mutual-action-plan`
- **核心工程/产品机制**：针对非技术采购方/老板，用“双方共担行动计划（Mutual Action Plan）”包装内部工程任务——清晰标明“乙方已做完什么”“下一步需要甲方点哪一个按钮”“演示入口在哪”，把登录与阅读摩擦压到最低。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：[fde-portal/src/App.tsx:250-506](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx#L250-L506) 与 [fde-portal/src/portalPages.tsx:380-882](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalPages.tsx#L380-L882) 直接平铺 5 卡片 + 8 条 AC + 10 个 GoLive 术语框，老板看完根本不知道“今天 09:15/15:05 我到底要干嘛”（只能靠人工手写 `deliverables/09` 补救）。
  - **取舍建议**：将 Dock MAP 思想融入 `REM-02` + `REM-04`：在 Portal 顶部只突出“今日双方待办（乙方已交付 / 待老板确认）”，支持 FDE 从交付进度一键生成“一页纸阶段信”，按时间线/动作点折叠呈现。

#### A4. Linear Customer Requests & Arrows Onboarding
- **来源名称**：Linear Customer Requests & Arrows Customer Onboarding Plans
- **完整真实 URL**：
  - `https://linear.app/docs/customer-requests`
  - `https://linear.app/customer-requests`
  - `https://help.arrows.to/en/articles/9814657`
- **核心工程/产品机制**：客户原话反馈/需求对象（Customer Request）与工程侧 Issue/任务一对一强绑定；工程侧完成开发、关闭或状态流转时，自动把面向客户的话术状态回写到客户侧任务卡片与进度条，彻底消除研发与客户间的“信息同步税”。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：`v4.3.2` 已补齐 AC 驳回回流（[v2/console/fde_routes_delivery.py:161-243](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/console/fde_routes_delivery.py#L161-L243) `prepare-rework` 与 [v2/portal/readiness.py:121-170](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/readiness.py#L121-L170) `client_ac_feedback`），但缺少“当 FDE 重做完成并重新发布新快照后，自动在客户消息流里生成一条绑定该 AC 的回复通知与改动白话解释”。
  - **取舍建议**：复用 `resolve_ac_decision`（[v2/portal/snapshots.py:544-595](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/snapshots.py#L544-L595)）的内容指纹对比能力，每次 `publish_snapshot` 检测出“某 AC 从 rejected 转为有新有效证据”或“某 CR 状态变更”时，自动生成一条关联该 `ac_id`/`cr_id` 的信件草稿推送到 FDE 待审发箱（`REM-02`、`REM-03`）。

#### A5. Zendesk AI Ticket Summaries (Human-Reviewed Auto-Draft)
- **来源名称**：Zendesk Custom Summaries for Tickets and Calls
- **完整真实 URL**：`https://support.zendesk.com/hc/en-us/articles/11401036085914-Creating-custom-summaries-for-tickets-and-calls`
- **核心工程/产品机制**：AI 根据原始工单、调用日志与工程评论自动提炼面向不同受众的结构化摘要草稿，**强制设定为 Draft-only（仅草稿态），必须经过人工审阅/微调后才正式发出（Human-in-the-Loop Auto-Draft）**，兼顾效率与零 AI 幻觉承诺风险。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：`D-047`、`D-057` 表明，班底每次跑完构建或演练后，FDE 都要人工把冰冷的 `acrun` JSON 和 `handover_report.html` 翻成白话发给老板；而如果让 AI 全自动直接发信给老板，一旦模型瞎编“已切换生产”将造成严重商务/生产事故。
  - **取舍建议**：严格采取 **Human-Reviewed Auto-Draft** 范式——在 `v2/fde/letter_drafter.py`（`REM-02`）中根据 `ac-runs`、`evidence`、`snapshots`、`change-requests` 的事实字段生成两套草稿（`boss_plain` 大白话版 + `tech_audit` 技术版），默认 `status="draft"` 落在 FDE 面板，必须由 FDE 人工点击「确认发出」后才写入 Portal 客户可见收件箱；且 L2 项目生成草稿严禁外发云端 LLM。并结合 `REM-12` 在归档交付时一键导出分受众交付包。

#### A6. Separation of Duties (SoD) 单人审批死锁与「代提提案-独立批准」模式
- **来源名称**：Atlassian Jira Service Management Approvals & Enterprise SoD Proposal-Exception Pattern
- **完整真实 URL**：`https://confluence.atlassian.com/spaces/ADMINJIRASERVER112/pages/1688897276/Configuring+Jira+Service+Management+approvals`
- **核心工程/产品机制**：传统四眼原则要求“提交人 ≠ 审批人”。但在中小客户只有**唯一决策老板（Single Approver）**的场景下，如果业务方只能自己提变更单（CR），必然触发自审死锁；企业级治理的标准解法是保留 `submitter != approver` 硬底线不退让，同时开放**“受控代表代提（On-Behalf-Of / FDE Proposal）”**：由交付方（FDE）在系统内起草并提交正式变更提案（写明范围、人天/工期影响、回滚方案），再由客户方唯一老板行使独立批准/驳回权，完整留痕双方身份。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：实测发现 [cr_478b66db62d6d89476088617.json](file:///G:/tmp/bandi-phase-a/bandi-data/fde/engagements/eng-2026-01/portal/change-requests/cr_478b66db62d6d89476088617.json) 卡死在 `pending_approval`（`submitted_by_email="boss@stocktool.local"`），根因在于 [v2/portal/change_requests.py:511-512](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/portal/change_requests.py#L511-L512) 无条件校验 `if email == cr.submitted_by_email: raise ChangeRequestError("self_approval_forbidden", ...)`，而 FDE 侧 [fde-ui/src/components/ChangeRequestPanel.tsx:1-402](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/components/ChangeRequestPanel.tsx#L1-L402) **根本没有“FDE 代客户起草并提交 CR”的接口与表单**（`D-048`），导致老板永远无法通过网页批准自己的需求变更。此外，[fde-portal/src/portalHelpers.ts:146](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalHelpers.ts#L146) 顶部待办条未过滤 `ownCr`，导致一边催老板“CR 待决定”、一边下面写“本人提交的 CR 不能由本人批准”（`D-049`）。
  - **取舍建议**：**绝不放松** `change_requests.py:511-512` 的防自批 SoD 校验（R2/治理底线），而是① 在 `v2/portal/change_requests.py` 增加 `submit_fde_proposal(...)` 与 FDE 发起表单，使 `submitted_by_email = fde_actor`、`proposal_source = "fde_on_behalf"`（记录代提来源字段 `requested_by_client_email`），从而合法交由唯一老板 `boss@stocktool.local` 独立审批；② 同步落地 `v2/portal/milestone_signoff.py` 支撑 `40%` 演示/阶段签认与 `D-038` 无 SMTP 引导；③ 修复 `portalHelpers.ts:146` 过滤本人不可审批的 `ownCr`，并移除 [portalRequestsPanels.tsx:132](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalRequestsPanels.tsx#L132) 的 `.slice(0, 80)` 截断（`REM-03`）。

---

### 3.2 Track B：非技术老板 vs 技术团队双视角 UX + 首屏上手 + 深链直达（`REM-04`、`REM-12`、`REM-14`）

#### B1. Vanta Trust Center vs Auditor Portal (`Full View` vs `Controlled View`)
- **来源名称**：Vanta Trust Center & Auditor Views
- **完整真实 URL**：
  - `https://www.vanta.com/products/trust-center`
  - `https://help.vanta.com/en/articles/11565398-auditor-views`
- **核心工程/产品机制**：Vanta 用**同一套底层不可变证据与控制项数据**，拆出截然不同的两套视图体验：面向商务买家/老板的 **Trust Center** 只展示红绿灯健康态、大白话承诺徽章、一键下载白皮书/一页纸及 AI 通俗问答；面向合规审计员的 **Auditor Portal** 才展开控制项编号、逐条取样证据、时间戳与原始日志。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：当前 `fde-portal`（[App.tsx:250-506](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx#L250-L506)、[portalPages.tsx:380-882](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalPages.tsx#L380-L882)）强行让“只看懂白话的股票团队老板”与“负责核对脚本的技术同事”看同一个充满 `AC-7`、`SHA-256`、`21 CFR Part 11 §11.50`、`QMS SOP`、`OTP`、`Reviewer` 的页面（`D-060`），逼得现场团队手工补写 `deliverables/09`（老板纯人话一页纸）与 `deliverables/10`（技术同事 5 分钟速查）。实机未登录探针（见 Doc 1 §6）确认登录门禁 `PortalAuthGate` 已按 `D-027` 清洗了 `?token=` 黑话，但登录后主视图依然黑话密集。
  - **取舍建议**：**不必维护两套独立门户代码**，而是在 `fde-portal` 增加顶部显式模式切换开关：**「大白话老板视图 (`boss_plain`，默认对非技术老板开启)」vs「技术审计视图 (`tech_audit`，默认对验收技术员开启)」**，数据全部来自同一份 Snapshot API，通过前端文案映射词典（含合同大白话标题 + “怎么试/看到什么算过”）与懒加载组件完成视图切换，守住 `85 KiB` gzip 上限（`REM-04`）；交付物导出侧同步对应两套视角生成分受众交付包（`REM-12`）。

#### B2. Drata Audit Portal ("New Experience")
- **来源名称**：Drata Audit Portal (New Experience)
- **完整真实 URL**：`https://help.drata.com/en/articles/13773092-using-the-drata-audit-portal-new-experience`
- **核心工程/产品机制**：强调“证据与条目的零跳失对齐”——每条审查项自带状态过滤、按需在线预览、外链直达对应验证系统、一键导出打包，且每个空状态与阻断态都显式告诉用户“为什么停在这里 + 下一步点哪里”。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：客户进入 `18086/portal/` 后，既不知道 `18765` 被测系统的入口地址与不同角色测试账号（`D-061`），也不知道自己手里“19 条合同验收清单”对应门户里的哪条 `AC-1`～`AC-8`；当 `!smtpReady`（如 `solo` 演练态）时，[fde-portal/src/App.tsx:450-457](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/App.tsx#L450-L457) 仅禁用 Go-Live 按钮提示“请联系 FDE”，缺乏临时阶段签收或演练引导（`D-038`）。此外 [fde-portal/src/portalRequestsPanels.tsx:132](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-portal/src/portalRequestsPanels.tsx#L132) 仍残留 `.slice(0, 80)` 截断确认文本。
  - **取舍建议**：在 `engagement` / `snapshot` 元数据中新增可配置字段 `target_system_links`（含被测系统 URL、各角色演示说明，**严禁存入真实明文密码**，只存提示词/账号名或环境引导）与 `contract_clause_map`（如 `19 条合同清单 ↔ AC-1..AC-8` 映射），在 Portal 顶部懒加载渲染**首屏 3 步引导条（① 看摘要 → ② 打开被测系统试一试 → ③ 回来点批准/留言或签收）**（`REM-04`）；同时在 `REM-03` 中补充 `MilestoneSignoff` 入口并去掉 `portalRequestsPanels.tsx:132` 的 `.slice(0, 80)` 截断。

#### B3. Jira Service Management (JSM) Client Onboarding & Non-Technical UAT Approvals
- **来源名称**：Atlassian Jira Service Management (JSM) Approvals & Portal UX
- **完整真实 URL**：`https://confluence.atlassian.com/spaces/ADMINJIRASERVER112/pages/1688897276/Configuring+Jira+Service+Management+approvals`
- **核心工程/产品机制**：向外部客户彻底隐藏工程内部状态机字段（如 `ac_run`、`shadow_copy`、`TDRL`、`evidence_promotion`），客户门户只暴露“待我试用的功能”、“怎么试的 3 句话说明”以及大号的“符合预期（Approve）/ 需要修改（Decline + 必填原因）”双按钮。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：老板通过 UU 远程操控本机看网页时，小窗口/高 DPI 下信息密度过高，且 [fde-ui/src/views/OverviewView.tsx](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/fde-ui/src/views/OverviewView.tsx) 与 `fde-portal` 在窄视口（`<1000px`）存在长英文 ID 换行撑破布局与重复按钮问题（`D-006/021/046`）。
  - **取舍建议**：Portal 的每个 AC 卡片通过 `contract_clause_map` 补充 `plain_title`、`how_to_test`（怎么试）、`expected_result`（看到什么算过）三个结构化白话字段（向后兼容旧快照：缺省时自动回退现有 `title/acceptance_criteria`）（`REM-04`），并在 Wave 3 梳理 FDE 工作台 UI 信息架构、拆分 `ContextLedgerPanel`、修复窄屏换行与 Toast 避让（`REM-14`）。

---

### 3.3 Track C：桌面与服务封装 + 零安装门户 + 局域网/远程暴露 + 异机体检（`REM-05`、`REM-13`、`REM-15`）

#### C1. Tauri v2 System Tray + Sidecar (`tauri-fastapi-full-stack-template`)
- **来源名称**：Tauri v2 System Tray + FastAPI Sidecar Full-Stack Pattern
- **完整真实 URL**：
  - `https://v2.tauri.app/learn/system-tray/`
  - `https://github.com/fudanglp/tauri-fastapi-full-stack-template`
- **核心工程/产品机制**：使用极轻量原生 WebView2 外壳（安装包仅数 MB，远小于 Electron）搭配系统托盘菜单与 Sidecar 进程管理，实现“双击桌面图标启动 / 托盘红绿灯实时展示 `/healthz` 与工作区状态 / 右键一键打开工作台或导出日志”，彻底屏蔽命令行、虚拟环境路径与 `PYTHONUNBUFFERED`（`D-005`、`D-012`）。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：班底仓库内已经存在 Rust 目录 `rust/bandi-edge/`（具备原生编译基础），但目前 FDE 启动仍需手工在 PowerShell 拼 6 组环境变量（`D-012`），且 [scripts/install_autostart.ps1:1-45,292-524](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_autostart.ps1#L1-L45) 仍残存已退役的飞书网关与 M1 `.vbs`，[scripts/install_console_autostart.ps1:9-25](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/install_console_autostart.ps1#L9-L25) 硬编码 `'G:\Agentwork_v2'`，均**绝对不能直接复活使用**（违背 `audit_legacy_retirement.py`）。
  - **取舍建议**：在 `v2/bandi_cli.py`（`bandi up` 增加 `--workspace`、`--llm-url`、`--enable-docker`、`--lan` 快捷参数，`REM-13`）完成零手写 env 底座之上，为 FDE 端构建轻量化 Tauri v2 托盘外壳（`rust/bandi-desktop/`，仅负责启动管理、托盘灯语、一键打开 `/fde/` 与配置向导，`REM-05`），**不把业务逻辑塞进 Rust**，核心 FastAPI 仍留在受控 Python 运行时中；并在 Wave 3 正式退役旧 `install_autostart.ps1` / `install_console_autostart.ps1` 纳入 `audit_legacy_retirement.py`（`REM-15`）。

#### C2. WinSW (Windows Service Wrapper) & NSSM
- **来源名称**：WinSW v3 (Windows Service Wrapper) / NSSM
- **完整真实 URL**：
  - `https://github.com/winsw/winsw/blob/v3/docs/xml-config-file.md`
  - `https://nssm.cc/`
- **核心工程/产品机制**：Windows 桌面环境存在严格的 **Session 0（后台系统服务）与用户桌面会话（Session 1+ 托盘 UI）隔离**。成熟方案将后端（Bandi FDE Server / Portal Server / 被测业务服务）通过 WinSW XML 声明式包装为标准 Windows Service，配置 `<onfailure action="restart" delay="10sec"/>` 与按天/大小滚动日志；桌面托盘程序（或开机任务）只做健康轮询与打开浏览器，崩溃自愈不依赖人工开黑框。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：当前 `18086`（PID `9220`）与 `18765`（PID `71132`）均靠人工或 `watchdog.py` 拉起，缺少标准化开机自愈与日志轮转封装；且在客户公司员工机上，操作员未必拥有管理员 UAC 权限注册系统服务。
  - **取舍建议**：采用**分级自启策略**——安装向导优先尝试 WinSW（MIT 协议、XML 可审计，**无管理员权限时自动降级为当前用户登录启动 Scheduled Task / Startup + 本地 Watchdog**），同时彻底隔离服务端口、日志目录与工作区根目录（严禁硬编码路径）。Portal 侧则推荐**“中心托管 HTTPS 零安装（首选） + 客户本地一体包（气隙备选）”双模**，尽量不让甲方老板在自己电脑装任何服务端组件（`REM-05`）。

#### C3. Tailscale Serve & Tailscale Funnel
- **来源名称**：Tailscale Serve & Funnel CLI
- **完整真实 URL**：
  - `https://tailscale.com/docs/reference/tailscale-cli/serve`
  - `https://tailscale.com/docs/reference/examples/funnel`
- **核心工程/产品机制**：无需路由器端口映射与手写 TLS 证书，一条 `tailscale serve` 命令即可把本机 `127.0.0.1:18086` 映射为 Tailnet 私有加密 HTTPS 域名供团队成员访问；`tailscale funnel` 则可将特定端口（如 `/portal/`）暴露到公网 HTTPS 供外部客户访问，且自动注入 `Tailscale-User-*` / `X-Forwarded-*` 代理头。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：实测 `18086` 与 `18765` 均硬绑定 `127.0.0.1`（[v2/bandi_cli.py:54,525](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/bandi_cli.py#L54)、[v2/fde/http_app.py:49,1421-1423](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/http_app.py#L49)），老板目前靠“UU 远程操控本机 + Tailscale+SSH 看定时任务”才能看页面与日志，极度脆弱（`D-063`）。
  - **取舍建议**：**国内网络现实权衡**：Tailscale 组网对研发/老板自用（Tailnet 内 `Serve`）体验极佳，但**直连打洞失败走海外公共 DERP 中继时延迟极高、吞吐受限**，且 `Funnel` 无法覆盖无 Tailscale 环境的中国大陆客户手机微信打开场景。因此班底应做**协议无关的安全绑定层**（`REM-05`）：① 支持 `--lan` / `--bind 0.0.0.0`（绑定 `0.0.0.0` + 启动展示局域网二维码，供明日 12/31 客户员工同 Wi-Fi 扫码即测，强制开启读取鉴权 `require_read_auth=True` 与 `PORTAL_TRUST_PROXY` 开关）；② 内置 `tailscale serve` 探测与反向代理头信任校验，同时用 Cloudflare Tunnel / `frp` 解决公网接入。

#### C4. Cloudflare Tunnel (`cloudflared` Windows Service) & `fatedier/frp`
- **来源名称**：Cloudflare Tunnel (`cloudflared`) & `fatedier/frp`
- **完整真实 URL**：
  - `https://developers.cloudflare.com/cloudflare-one/connections/connect-apps/configure-tunnels/local-management/as-a-service/windows/`
  - `https://github.com/cloudflare/cloudflared/blob/master/cmd/cloudflared/windows_service.go`
  - `https://github.com/fatedier/frp`
- **核心工程/产品机制**：`cloudflared service install <TOKEN>` 将出站长连接隧道注册为 Windows 系统服务，零公网 IP 即可对外发布带 CDN 与 Zero Trust 保护的 HTTPS 端点；在无 Cloudflare 托管域名或国内纯自建公网节点场景，`fatedier/frp`（`frps` + `frpc.toml`）配合 WinSW + TLS 反代可提供低延迟、稳定可控的内网穿透通道。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：班底当前既无反代/隧道引导命令，若直接暴露 `18086` 到公网或穿透通道，`/fde/` 与 `/portal/` 同端口混跑会放大攻击面（FDE 管理端不应暴露到公网 Portal 隧道！）。
  - **取舍建议**：① **强制路径/端口分离原则**：公网隧道（`frp` / `cloudflared` / `Funnel`）默认**只允许挂载 `--portal-only` 模式**，严禁把 `/fde/` 内部工程台暴露到公网；② 反代暴露场景下必须强制开启 `PORTAL_TRUST_PROXY` 白名单（仅信本地反代 `127.0.0.1` 传入的 `X-Forwarded-For`/`Proto`）、Cookie `SameSite=Lax; HttpOnly`、CSRF 校验与滑动窗口登录限流（`REM-05`）。

#### C5. Replicated Troubleshoot (`troubleshoot.sh` Preflight & Support Bundle)
- **来源名称**：Replicated Troubleshoot (`Preflight` & `Support Bundle`)
- **完整真实 URL**：
  - `https://github.com/replicatedhq/troubleshoot`
  - `https://troubleshoot.sh/docs/preflight/cli-usage/`
  - `https://docs.replicated.com/reference/custom-resource-preflight`
- **核心工程/产品机制**：私有化/异机交付标准双件套——① **安装前声明式预检（Preflight）**：安装前一键核对 OS 版本、端口占用、磁盘空间、Python/Docker/Ollama 运行时、读写权限，未达标直接 Fail-fast 阻断并给出一句修复命令；② **脱敏排障包（Support Bundle）**：现场报错后一键采集系统拓扑、脱敏环境变量键名（绝不采集值）、最近日志尾部与健康检查结果打包，**完美适配完全气隙离线环境**。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：[rust/bandi-edge/src/doctor.rs:187-305](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/rust/bandi-edge/src/doctor.rs#L187-L305) 只检查 Bandi 自身基础环境，不检查被交付项目（如 `stock-tool` 的端口、依赖、Windows Defender/ACL、Docker、`PATH` 等）；`P-001`～`P-003`（git worktree `.git` 异常、`docker.exe` 不在 PATH、`Access is denied`）全靠人肉踩坑排查（`D-064`）。
  - **取舍建议**：① 在 `bandi preflight` / `bandi pack-deploy`（`v2/fde/client_preflight.py`，`REM-05`）中落地 Replicated 范式：支持项目级 `preflight` 校验目标端口冲突、依赖完整性、非管理员权限路径与外部只读快照窗口，并内置严格脱敏规则（仅保留 `.env` 键名、屏蔽 `console/token` 与密钥正则）一键生成离线 `SupportBundle` ZIP 排障包；② 在 Wave 3 将 `doctor.rs` 升级为默认只读零写入模式（显式 `--probe-write` 才写探针，`REM-15`）。

---

### 3.4 Track D：受管强模型接入、编译验证与同事可复跑轨迹（`REM-07`、`REM-08`、`REM-09`、`REM-11`、`REM-13`）

#### D1. GitHub Agent HQ & Copilot Coding Agent PR/Sandbox Loop
- **来源名称**：GitHub Agent HQ & Copilot Coding Agent PR Loop
- **完整真实 URL**：
  - `https://blog.github.com/news-insights/company-news/welcome-home-agents/`
  - `https://blog.github.com/changelog/2025-08-05-copilot-coding-agent-improved-pull-request-review-experience/`
- **核心工程/产品机制**：不绑定单一模型厂商，通过统一控制台（Mission Control）调度不同强编码 Agent（Claude / Codex / Copilot 等）；**无论哪个强模型生成代码，均运行在受隔离的工作区/沙箱中，输出必须经标准化 Diff/PR + 自动化编译单测 + 人类四眼审阅批准**，禁止绕过门禁直接提交主干。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：`qwen3:8b` 在 `AC-1` 耗时 8m57s 失败（`D-014`），只能靠外部 Claude/DSH 手写代码再靠 `run_hitl_takeover.py`、`export_pack.py` 等临时脚本往班底回灌（`D-033`、`D-053`、`D-032`）；[v2/fde/worker_runtime.py:278,476,512,1276](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/worker_runtime.py#L278) 默认 `max_steps=4` 且未提供受管外部强编码 CLI 的 SPI 槽位；同时 [v2/fde/patch_sandbox.py:55,58,263-265](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_sandbox.py#L55) 遇到 `>512 KiB` 大文件（如 `1.07 MB` L0 大屏 HTML）静默跳过并在套用补丁时误报 `search_not_found`（`D-034/035`）。
  - **取舍建议**：新增独立模块 `v2/fde/builder_spi.py`（**不膨胀** `worker_runtime.py` `1348/1350` 行上限），实现受管 Builder SPI（`REM-07`）：支持本地强模型、受控外部 CLI（Claude/Codex/DSH 并采集标准 Diff + 测试回执）与 UI 导入补丁向导（`REM-08`）；**安全红线**：凡 `data_level == "L2"` 的客户气隙项目，Builder SPI 在未获显式解封开关前**Fail-Closed 阻断**任何外部云端模型调用，只允许本地模型或本地离线导入补丁；同时把 `patch_sandbox.py` 大文件跳过逻辑抽至 `v2/fde/patch_filter.py`（保 `≤650` 行预算），遇 `>512 KiB`/`>800 行` 时显式报 `file_skipped_too_large` 而非误报 `search_not_found`（`REM-09`）。

#### D2. OpenHands Sandboxed Coding Runtime
- **来源名称**：OpenHands (Sandboxed Coding Agent Runtime)
- **完整真实 URL**：`https://www.openhands.dev/`
- **核心工程/产品机制**：将“AI 代码生成（Builder）”与“容器化执行验证环境（Runtime Sandbox）”彻底解耦，并支持针对前后端全栈项目的真实编译命令（`npm run build`、`tsc`、`pytest`、`playwright`）与完整终端事件流捕获。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：[v2/fde/patch_docker_runner.py:26,29,35,361-370,577-579](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/patch_docker_runner.py#L26) 存在三大硬伤：① 默认裸 `python:3.14-slim` 缺少 `fastapi`/`sqlalchemy`/`duckdb` 等依赖，且无一键预制镜像命令（`D-008/051`、`P-004`）；② `npm_test` 仅跑 `npm test --offline`，遇到只有 `tsc -b && vite build` 的前端（如 `stock-tool/frontend`）直接无效，且影子树跳过 `node_modules`（`D-029`）；③ 不支持 `backend/` 子目录与非敏感路径 env 注入，只能靠手工 `.pth` 绕过（`D-009`）。
  - **取舍建议**：① 在 `v2/fde/patch_docker_runner.py` 新增 `bandi env-build` 项目验证镜像构建器，自动扫描 `pyproject.toml`/`requirements.txt`/`package.json` 一键生成 `bandi-verifier:<project>` 并支持只读挂载共享 `node_modules`（只读禁止篡改宿主依赖）；② Tier-1 自动降级支持 `tsc --noEmit && npm run build` 验证前端 TSX 可编译性，并建立 Red-First 测试基线工位（`v2/fde/red_baseline.py`，`REM-09`）；③ UI 封装一键 `Pack → Verify → Apply → Merge` 流水线与跨文件盲审 + 浏览器 E2E 挂载（`REM-08`），保持轻量单机容器隔离即可。

#### D3. Langfuse Agent Session Replay & Trace
- **来源名称**：Langfuse Agent Session Replay & Tracing
- **完整真实 URL**：`https://langfuse.com/docs/observability/features/sessions`
- **核心工程/产品机制**：以 `Session` 为单位把每一次 AI 调用的输入上下文、模型推理参数、工具执行、沙箱报错与耗时串成可回放的时间线树；任何协作者点开某个 Session 即可从头看懂“AI 试了几次、卡在哪个报错、最后怎么修通的”。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：`stock-tool` 一期之所以有“50% 靠外脑代工且同事无法接盘”，很大原因在于班底里的 `acrun` 记录分散在 JSON 与零散日志里（且 `D-017` SSE 运行时进度卡死 `0/4`、`D-020` TDRL 轮次展示矛盾），而大量关键动作（红灯基线测试 `D-052`、双盲交叉审查 `D-055`、浏览器 E2E `D-056`）全都在班底外运行、没进 Session 轨迹。
  - **取舍建议**：不需要部署外部 Langfuse 服务端（避免增加运维负担），而是用其 **Session-Trace 数据结构**改造班底 `ac-runs` + `events.jsonl` 投影：把“Red 基线构建 → Builder 补丁 → Tier-1 编译单测 → 双盲审查 → HITL 接管 → 复核合并”沉淀为 `AcDeliveryPlaybook` 时间线（`v2/fde/playbook_store.py`，`REM-07`），在 `fde-ui` 懒加载 `PlaybookTraceDrawer` 展示完整步骤回放，并同步修复 TDRL 轮次计数早停（`D-018`，`REM-09`）与 `AcJobStreamView` SSE 实时步数/折叠（`REM-14`）。

#### D4. Devin Interactive Playbooks & Palantir AI FDE Playbook
- **来源名称**：Devin Playbooks & Palantir FDE / AI FDE Best Practices
- **完整真实 URL**：
  - `https://docs.devin.ai/product-guides/creating-playbooks`
  - `https://www.palantir.com/docs/jp/foundry/ai-fde/best-practices`
- **核心工程/产品机制**：
  1. **Devin Playbooks**：把资深工程师摸索成功的排障与交付序列（如“建隔离库 → 写红灯用例 → 构建验证镜像 → 跑 E2E 演练 → 导出交付包”）固化为可分享、参数化、一步步引导新手执行的可复跑 Playbook；
  2. **Palantir AI FDE**：要求 FDE 在客户现场解决的每一个定制模式必须**反哺沉淀为平台标准加速器（Accelerators）**，同时强制输出可视化工作流血缘（Workflow Lineage）与权限边界护栏，防止项目永远绑定在某一个核心工程师个人脑子里。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：本次试炼中 `run_stage2_full_rehearsal.py`、`run_hitl_takeover.py`、`export_pack.py`、`prepare_20261231_final_acceptance.ps1`、`cutover_and_rollback_production.ps1` 本质上就是资深交付者人肉摸出的“隐性 Playbook”，但班底没有把这套序列纳管成一等公民；此外 `bandi discover`（[v2/fde/repo_intake.py:449,605,627-628,682](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/repo_intake.py#L449)）因 `max_symbols=1000` 被 Python 吃光导致 TS/TSX 零符号且漏扫 `AGENTS.md`/`briefs/` 与 FastAPI 路由（`D-007`），[scripts/fde_cli/](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/scripts/fde_cli) 堆叠 **94** 处扁平 `add_parser(` 命令（`D-010`），严重阻碍同事与助理上手。
  - **取舍建议**：① 把 `AcDeliveryPlaybook` 轨迹沉淀（`REM-07`）、“UI 补丁导入 + 一键 `Pack→Verify→Apply→Merge` + 跨文件盲审 & E2E 挂载（`REM-08`）”与“Red-First 基线 + `bandi env-build`（`REM-09`）”直接内置进班底标准 Playbook 引擎与 UI 向导；② 改造 `repo_intake.py` 按语言分桶配额分配符号上限、纳入 `AGENTS.md/briefs/` 与 FastAPI `@router` AST 解析（`REM-11`）；③ 将 **94** 个扁平 CLI 命令收敛为 **5** 大顶层动词族（`init/up/preflight`, `eng`, `ac`, `portal`, `admin`，`REM-13`）。

---

### 3.5 Track E：售前大白话翻译 ARD/AC + 主动式 Pre-Mortem 风险反问（`REM-10`、`REM-11`）

#### E1. GitHub Spec Kit & AWS Kiro Spec Mode (`EARS`)
- **来源名称**：GitHub Spec Kit (`spec.md`/`plan.md`/`tasks.md`) & AWS Kiro Spec-Driven Development (`EARS`)
- **完整真实 URL**：
  - `https://github.com/github/spec-kit`
  - `https://kiro.dev/docs/specs/`
- **核心工程/产品机制**：反对“拿到口语想法就直接让 AI 写代码”，强制要求走三步结构化漏斗：**口语意图 → 规范化需求（采用 `WHEN ... IF ... THE SYSTEM SHALL ...` 的 EARS 句式消除自然语言歧义）→ 架构设计/ARD → 依赖排序的任务清单（Tasks）**，并将其作为单一事实源驱动后续编码。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：[v2/fde/field_discovery.py:1-1047](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/field_discovery.py#L1-L1047) 与 [v2/fde/discovery.py:350-465](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/discovery.py#L350-L465) 只验收已结构化的 Brief JSON，[v2/fde/copilot_engine.py:90-128,351](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/v2/fde/copilot_engine.py#L90-L128) 是无大模型的纯关键词路由，且 `fde-ui` 甚至允许没填 Discovery Brief 就直接锁定 ARD v1（`D-013`），完全接不住老板发来的“14 条口语想法 + 验收三句话 + 五条红线”（`D-001`）。
  - **取舍建议**：不引入 Kiro 重型 IDE，而是在班底新增轻量“**口语立项向导（`v2/fde/intake_wizard.py`，Oral-to-EARS/ARD/AC）**”：输入老板原话 + `discover` 摸底摘要（由 `REM-11` 补全多语言配额与文档/路由提取），自动拆解为结构化 EARS 验收条目 + 矛盾/半成品对照表 + **开工前置四件套骨架**（工期报价拆解、白话版验收清单、上下游切换回滚方案、通道/成本封顶表，解决 `D-002`）（`REM-10`），并在本仓遵循 `openspec/` 优先流程落地。

#### E2. Google SRE PRR & AWS Operational Readiness Review (ORR) + Custom Lens
- **来源名称**：Google SRE Production Readiness Review (PRR) & AWS Operational Readiness Review (ORR) / Custom Lens
- **完整真实 URL**：
  - `https://sre.google/sre-book/evolving-sre-engagement-model/`
  - `https://docs.aws.amazon.com/wellarchitected/latest/operational-readiness-reviews/wa-operational-readiness-reviews.html`
  - `https://github.com/awslabs/operational-readiness-review-custom-war-lens`
- **核心工程/产品机制**：
  1. **只收实证、不收口头承诺**：上线/立项前强制核对外部依赖退化（如某外部数据源断连时首页如何显式标红）、回滚时间 SLA 演练、告警阈值与运维交接文档；
  2. **Custom Lens（自定义风险透镜）**：把每次线上/试炼踩出的历史事故（COE/Postmortem）沉淀成按业务特征（定时任务、多环境并跑、只读下游等）动态激活的必答审计项。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：阶段 0 靠人工摸底才发现 `quant-lens` 每日 `21:20` 只读快照耦合（[snapshot_sync.py:1-180](file:///G:/workagent1/quant-lens/src/quant_lens/core/snapshot_sync.py#L1-L180)），阶段 2 靠临上线巡检才救出 6 颗并跑雷（`D-050`、`D-059`）；班底自身没有“按系统指纹触发强制审计问题”的机制。
  - **取舍建议**：建立班底内置的 `v2/fde/premortem.py`（JSON/YAML 透镜，`REM-10`）：只要 `discover` 扫到“定时任务/cron/Task Scheduler”、“外发推送通道（微信/SMTP/Webhook）”、“SQLite/DB 文件”、“多端口/守护脚本”或“外部下游仓库引用”，立项锁 ARD 前与发布切换前**强制弹出对应反问核验卡**，未填处置策略与验证证据不允许进入下一阶段。

#### E3. Gary Klein Pre-Mortem & Amazon Working Backwards (PR/FAQ)
- **来源名称**：Gary Klein Project Premortem (HBR) & Amazon Working Backwards (PR/FAQ)
- **完整真实 URL**：`https://hbr.org/2007/09/performing-a-project-premortem`
- **核心工程/产品机制**：
  1. **Pre-Mortem（事前验尸）**：在开工前假设“项目在交付当天彻底失败/被老板当场打回”，倒推最可能的致命原因（如“老板在 UU 远程里看不懂页面”、“旧口令没清干净”、“试用期每天早间推送把老板和同事手机同时刷爆”、“切生产撞上 `21:20` 下游备份”）；
  2. **Working Backwards（逆向工作法）**：动工前先写出面向非技术用户的“未来发布一页纸 + 外部/内部 FAQ”，用客户听得懂的语言检验方案价值与边界，比写完代码返工成本低一个数量级。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：班底阶段 1 直到 B2 门户首发被打回、阶段 2 直到临切前 1 天才暴露“老板实际用 UU 远程看页面、单日终验如何防双推、客户员工明日到本机怎么看懂 `18765` vs `18086/portal/`”等真实场景盲区（`D-050`、`D-059`）。
  - **取舍建议**：把 Working Backwards 融入 `REM-10` 开工向导的最后一步——锁 ARD 前必须生成一份《客户白话验收预期预览（含真实使用设备/网络/时点场景与 Pre-Mortem 5 问自检表）》，让非技术老板在**写第一行代码前**就拍板“对，这就是我要试的样子”；交付收尾时则通过 `REM-12` 导出分受众白话交付包。

---

### 3.6 Track F：多环境并发副作用隔离门禁与切换 Runbook（`REM-06`）

#### F1. 12-Factor Config & Outbound Sink Intercept Pattern
- **来源名称**：The Twelve-Factor App (III. Config) & Outbound Sink Intercept Pattern
- **完整真实 URL**：`https://12factor.net/config`
- **核心工程/产品机制**：严格分离代码与环境配置，**代码内绝对禁止硬编码物理绝对路径、固定生产端口或默认生产外发通道**；任何外发副作用（短信/微信/邮件/Webhook）在非 `production` 环境下默认进入 **Sink Intercept（静音沙箱池/白名单测试通道）**，必须显式配置合法非生产环境标识与白名单类别才可真发。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：生产仓 [watchdog.py:26](file:///G:/workagent1/stock-tool/scripts/watchdog.py#L26) 硬编码 `ROOT = Path(r"G:\workagent1\stock-tool")` 且无条件执行日志轮转；生产 [push_service.py](file:///G:/workagent1/stock-tool/backend/app/services/push_service.py) 无环境隔离门禁，导致阶段 2 并跑时险些同时触发 `09:26` 双推与写穿生产日志/影子库（`D-058`）。后期隔离版虽在 [team_push_orchestrator.py:27,39-47,105](file:///G:/tmp/bandi-phase-a/stock-tool-trial/backend/app/services/team_push_orchestrator.py#L27) 与隔离 [watchdog.py:28-30,47-48](file:///G:/tmp/bandi-phase-a/stock-tool-trial/scripts/watchdog.py#L28-L30) 补了补丁，但班底本身缺少自动检测这种雷的门禁。
  - **取舍建议**：在班底 Tier-0 静态扫描中新增**并发副作用隔离扫描器（`v2/fde/side_effect_scanner.py`，`REM-06`）**（AST/规则级，**严禁违反 R6 去 grep `stderr` 判成败**）：自动标红隔离副本代码里硬编码的宿主/生产目录字面量、硬编码生产端口与无条件日志轮转、未受 `ENV` 门卫保护的定时任务/推送出口、以及无条件写生产库的默认连接串。

#### F2. Signadot Staging Isolation & Temporal Execution Replay
- **来源名称**：Signadot Staging Environments & Temporal Durable Execution / Replay
- **完整真实 URL**：
  - `https://www.signadot.com/staging-environments/`
  - `https://docs.temporal.io/workflows`
  - `https://activewizards.com/blog/indestructible-ai-agents-a-guide-to-using-temporal/`
- **核心工程/产品机制**：
  1. **Signadot 多环境并跑隔离**：通过上下文路由键/环境标签隔离流量与有状态副作用，避免测试环境污染共享数据库与下游消费方；
  2. **Temporal 持久化执行与防重复副作用**：以不可变事件历史（Event History）与幂等去重账本保障任务/切换步骤在中断重跑后**绝不重复触发外部副作用**，配合标准化切换 Runbook（切换窗口检查 → 只读预备备份 → 停旧启新 → 唯一进程验真 → 2 分钟内可回滚）。
- **与班底现状 `file:line` 对照及可迁移取舍建议**：
  - **现状对照**：阶段 2 依赖手工编写的 [prepare_20261231_final_acceptance.ps1](file:///G:/tmp/bandi-phase-a/deliverables/prepare_20261231_final_acceptance.ps1)、[cutover_and_rollback_production.ps1](file:///G:/tmp/bandi-phase-a/deliverables/cutover_and_rollback_production.ps1) 和 [run_stage2_full_rehearsal.py](file:///G:/tmp/bandi-phase-a/deliverables/run_stage2_full_rehearsal.py) 来守住 `quant-lens` `21:10-21:35` 只读窗口（[snapshot_sync.py:60-87](file:///G:/workagent1/quant-lens/src/quant_lens/core/snapshot_sync.py#L60-L87)）、防双推与唯一进程检查。同时需要注意：**班底 R2 红线禁止在非白名单 `v2/**` 文件中使用 `idempot`/`budget`/`audit` 标识符**（`scripts/verify.py:143`）。
  - **取舍建议**：① 不引入 Temporal 服务端（过重，违背轻量单机原则），而是把“**窗口防撞闸（Time-Window Guard）+ 切后唯一进程与通道静音快检（`v2/fde/cutover_gate.py`）+ 既有 `bandi-data`（`eng-2026-01`）向后兼容迁移与 `--rollback`（`v2/fde/data_migration.py`）**”收编为班底 P0 门禁（`REM-06`），内部命名采用 `dedup_ledger` / `push_receipt` 等合规词汇避开 R2 禁词，确保 `verify.py --level policy` 5/5 全绿；② 配合 `REM-08`/`REM-09` 的 E2E 挂载与环境容器构建器，为目标业务仓提供可复用的 `push_ledger` + `muted_trial_sink` 检查模版。

---

## 4. 行业机制向班底 `v4.4+` 架构映射矩阵（对齐 Doc 3 `REM-01`～`REM-15`）

下表将上述 6 路行业标杆机制与班底（Bandi）`v4.4+` 规划的 15 项整改任务（`REM-01`～`REM-15`，与 [Doc 3](file:///C:/Users/38628/.gemini/antigravity/worktrees/Agentwork_v2/bandi_kernel_freeze_handover/docs/phase-a-remediation-dispatch-plan.md) 第 3、4 节编号及技术口径 **100% 一一对齐**）：

| `REM-ID` | 所属 Wave / 优先级 | 核心整改主题 | 映射缺陷 (`D-*`/`P-*`) | 对应行业对标（Track & 标杆） | 班底轻量化落地与约束边界 |
|---|---|---|---|---|---|
| **`REM-01`** | **Wave 0** / **P0** | `v2/portal/http_api.py`（961 行回归）拆分为 `http_read.py` / `http_write.py`（降至 **≤840 行**）+ `fde_routes.py` / `AcWorkerPanel.tsx` 减负 | 实测回归（`961 > 950`）+ 6 个近上限文件 | 架构前置门禁（为 Track A/B 扩模块腾挪预算） | 将 `http_api.py` 拆入 `v2/portal/http_read.py`、`v2/portal/http_write.py`（保留公开门面兼容，降至 **≤840 行**）；`fde_routes.py` ≤760 行、`AcWorkerPanel.tsx` ≤420 行；禁 R2 禁用词、零复活退役模块 |
| **`REM-02`** | **Wave 1** / **P0** | FDE ↔ Portal 双向收发信（`portal_messages.py`）+ AI 大白话信件总结草稿（`letter_drafter.py`） | `D-047`, `D-057`, **R1-2** | **Track A**：Rocketlane Client Portal / AI Updates、Moxo、Linear、Zendesk Human-Reviewed Auto-Draft | `Thread-to-Object` JSONL 消息线程 + 三段式大白话草稿（仅 `draft` 态人审后发送）；`data_level="L2"` 项目外网 LLM 出站 **fail-closed**；Portal 消息面板懒加载保 `≤85 KiB` |
| **`REM-03`** | **Wave 1** / **P0** | FDE 代提 CR 解锁单老板 SoD 死锁 + `MilestoneSignoff`（`milestone_signoff.py`）+ `computeTodos` 修复 + 移除 CR `.slice(0,80)`（`:132`）+ `D-038` | `D-038`, `D-042`, `D-045`, `D-048`, `D-049`, **R1-2/4** | **Track A**：SoD On-Behalf-Of Proposal Pattern、Rocketlane Milestone Approvals | 保留 `self_approval_forbidden` 底线，新增 `submit_fde_proposal`；新增 `milestone_signoff.py` 解耦无 SMTP 演示签认；修 `portalHelpers.ts:146` 与 `portalRequestsPanels.tsx:132`；兼容旧 CR JSON |
| **`REM-04`** | **Wave 1** / **P0** | Portal 双视角（`boss_plain` / `tech_audit`）+ 首屏 3 步向导 + 19↔8 合同映射 + 被测系统直达 | `D-027`, `D-046`, `D-060`, `D-061`, **R1-4** | **Track B**：Vanta Trust Center vs Auditor Portal、Drata Audit Portal、JSM UAT | 同一 Snapshot API 驱动双视图；首屏 3 步向导独立懒加载保 `≤85 KiB`；`target_system_links` 禁存密码（仅提示账号与 URL）；兼容旧 Snapshot #5 |
| **`REM-05`** | **Wave 1** / **P0** | FDE Tauri v2 + WinSW 桌面/服务封装（非管理员自动降级 Per-User）+ Portal 托管/本地 `0.0.0.0` 双模 & Tailscale Serve/Cloudflare Tunnel/`frp` 安全暴露 + 异机 `Preflight` & 脱敏 `SupportBundle` | `D-005`, `D-012`, `D-062`, `D-063`, `D-064`, **R1-5** | **Track C**：Tauri v2 Tray + Sidecar、WinSW v3 / NSSM、Tailscale Serve/Funnel、Cloudflare Tunnel、`fatedier/frp`、Replicated `troubleshoot.sh` | 无管理员权限自动降级 `%LOCALAPPDATA%` Per-User 自启；公网隧道仅允许 `--portal-only`；强制 `require_read_auth=True`、`PORTAL_TRUST_PROXY`、CSRF、滑动窗口限流；`SupportBundle` 离线脱敏 |
| **`REM-06`** | **Wave 1** / **P0** | Tier-0 并发副作用静态扫描 + 窗口切生产门禁 + `bandi-data`（`eng-2026-01`）向后兼容迁移与 `--rollback` | `D-058`, `D-064` + 阶段 2 六颗雷与四条硬规矩 | **Track F**：12-Factor Config、Signadot Staging Isolation、Outbound Sink Intercept、Temporal Cutover Gate | 新增 `side_effect_scanner.py`、`cutover_gate.py`（避开 R2 禁词、禁 R6 `stderr` 扫描）、`data_migration.py`（先备份再迁移并校验已有快照 SHA-256 + 秒级 `--rollback`）；强制校验 `quant-lens` `21:10–21:35` 只读窗口 |
| **`REM-07`** | **Wave 2** / **P1** | 受管外部 Builder SPI（`builder_spi.py`，L2 气隙 fail-closed）+ 四眼 SoD + `AcDeliveryPlaybook` 轨迹沉淀 | `D-014`, `D-032`, `D-033`, `D-053`, **R1-3** | **Track D**：GitHub Agent HQ、OpenHands、Langfuse Session Replay、Devin Playbooks | 独立 `builder_spi.py` 不撑爆 `worker_runtime.py`；L2 气隙硬拒云端 Builder；强制 Builder ≠ Reviewer；轨迹固化为可重放 Playbook |
| **`REM-08`** | **Wave 2** / **P1** | UI 补丁导入弹窗 + 一键 `Pack→Verify→Apply→Merge` + 跨文件盲审 & 浏览器 E2E 挂载 | `D-054`, `D-055`, `D-056`, **R1-3** | **Track D**：GitHub Copilot PR Review Gate、Palantir AI FDE Lineage | 懒加载 `PatchImportWizardModal` + `delivery_pipeline.py`（淘汰外部手工脚本）；跨文件盲审注入调用方与关联测试摘要；L2 禁云端盲审 |
| **`REM-09`** | **Wave 2** / **P1** | `bandi env-build` 项目 Docker 镜像 + `tsc/vite` 前端 Tier-1 + Red-First 测试基线工位 + TDRL 轮次修复 + `>512 KiB`/`>800 行` 透明诊断 | `D-008`, `D-009`, `D-018`, `D-029`, `D-034`, `D-035`, `D-051`, `D-052`, `P-001`～`P-004` | **Track D/F**：OpenHands Project Container Builder、TDD Red-First Gate | 自动构建 `bandi-verifier:<project>` 并降级适配 `tsc --noEmit && npm run build`；抽离 `patch_filter.py` 保 `patch_sandbox.py <= 650` 行，显式报 `file_skipped_too_large` |
| **`REM-10`** | **Wave 2** / **P1** | 口语→EARS/ARD/AC 向导 + 开工四件套骨架 + 生命周期 Pre-Mortem 风险反问 | `D-001`, `D-002`, `D-050`, `D-059`, **R1-1** | **Track E**：GitHub Spec Kit、AWS Kiro (EARS)、Google SRE PRR、AWS ORR + Custom Lens、Gary Klein Pre-Mortem、Amazon PR/FAQ | 新增 `intake_wizard.py` + `premortem.py`（先走 `openspec/`）；高风险标签未答反问禁止 `ard-lock`；L2 禁云端转写 |
| **`REM-11`** | **Wave 2** / **P1** | 大仓摸底多语言分桶配额 + `AGENTS.md`/`briefs/` 纳入 + FastAPI `@router` 路由提取 | `D-006`, `D-007` | **Track E/D**：Spec-Driven Codebase Discovery、Palantir FDE 代码图谱 | 改造 `repo_intake.py` 按语言分桶保底 `.ts/.tsx`/`.rs` 符号；补扫 `AGENTS.md`/`briefs/`/`knowledge/` 与 `@router` 接口提取 |
| **`REM-12`** | **Wave 2** / **P1** | 分受众白话交付包生成器（老板一页纸 vs 甲方技术包） | `D-057`, **R1-2/4** | **Track A/B**：Audience-Aware Handover Packager | 扩展 `handover_report.py` + `handover_templates.py`，老板版术语扫描命中为 0 并联动 `REM-02` 生成信件草稿 |
| **`REM-13`** | **Wave 3** / **P2** | CLI **94→5** 大顶层动词族收敛（`init/up/preflight`, `eng`, `ac`, `portal`, `admin`）+ `bandi up` 快捷参数 | `D-010`, `D-012` | **Track C/D**：Git/Cloudflare-style Noun-Verb CLI Hierarchy | 收敛 `scripts/fde_cli/` 94 处扁平命令为 5 大族（旧命令保留弃用别名）；`bandi up` 补 `--workspace/--llm-url/--enable-docker/--lan` |
| **`REM-14`** | **Wave 3** / **P2** | FDE 工作台 UI 信息架构梳理（Discovery Brief、资料全文抽屉、SSE 折叠、`04` 页瘦身、窄屏换行与 Toast 避让） | `D-011`, `D-013`, `D-017`, `D-021`, `D-026`, `D-046` | **Track B**：Progressive Disclosure UI Cleanup | `ArdView` 恢复 Brief 表单；`ContextLedgerPanel` 拆分全文查看；`OverviewView` 加 `overflow-wrap: anywhere`；`AcJobStreamView` 修 SSE 步数与折叠；`fde-ui <= 115 KiB` |
| **`REM-15`** | **Wave 3** / **P3** | `doctor.rs` 只读零写入默认模式 + 正式退役旧 `install_autostart.ps1` / `install_console_autostart.ps1`（纳入 `audit_legacy_retirement.py`） | `D-004`, `D-062`, `P-001`～`P-003` | **Track C**：Zero-Write Health Probe & Legacy Installer Retirement | `doctor.rs` 默认仅查权限元数据（显式 `--probe-write` 才写探针）；清理退役残留旧 Feishu/M1 自启脚本并纳入防回流门禁 |

---

*报告产出完成，严格遵守零业务源码修改、零运行态扰动与零凭据泄露边界。*
