# 班底 FDE 产品决策台账（2026-12-11）

> 状态：冻结候选。D-001～D-049 来自 2026-12-11 与老大的连续讨论。
> 标记：ACCEPTED=已确认；SUPERSEDED=已被后续决策取代；PENDING=方向认可但细节待展开。
> 本文件是讨论记录，不是实现规格；v0.1 Spec 另出。

## A. 核心对象与生命周期

- **D-001 ACCEPTED**：Engagement（客户交付项目）为第一等对象，Task（任务/工单）降为执行层；Task 必须有 `engagement_id`。
- **D-002 ACCEPTED**：Engagement 阶段由签认事件推导，界面只做投影，不允许手改阶段。
- **D-003 ACCEPTED**：Engagement 两层门槛——Draft（草稿，可建但不接客户数据/不派开发任务）与 Active（激活，需 NDA/SOW 引用、数据分级、权限、客户 DRI、安全合规路径）。
- **D-021 SUPERSEDED by D-043**：原内部 7 段生命周期（Draft → Discovery → Design/ARD → Build → Prove → Go-Live → Operate）被 D-043 的客户 4 步 + 内部 5 段替代；避免双阶段机并存。
- **D-043 ACCEPTED**：客户侧 4 步（需求拆解与边界 → 2 周真实 POC → 私有化与灰度 → 移交与周会运营）+ 内部 5 段（Phase 0 准入清障、Phase 1 需求/边界、Phase 2 真实 POC、Phase 3 私有化+灰度、Phase 4 移交+运营）。POC 以 2 周为目标；延期不自动成立，必须在 POC Contract 中另批，4 周不是默认上限。
- **D-038 ACCEPTED**：16 个规范对象：Tenant、Engagement、Stakeholder、Brief、ARD、AcceptanceCriterion、Assumption、ChangeRequest、SolutionManifest、Task、Evidence、EvalRun、ShadowRun、GoLivePacket、Signoff、AuditEvent；v0.1 先落 9 个：Tenant、Engagement、Brief、ARD、AcceptanceCriterion、Task、Evidence、SolutionManifest、GoLivePacket。
- **D-039 ACCEPTED**：append-only event log（只追加事件账）+ projection（投影）；阶段和证据由事件推导；证据可 `invalidated` 但不删除。
- **D-031 ACCEPTED**：file-first（文件优先）；Markdown/YAML/JSONL + Git 是唯一真相源，数据库只做索引/查询/UI 投影。

## B. 需求、变更与验收

- **D-004 ACCEPTED**：三速变更 + 10% 变更预算：澄清 / 小变更 / 重大变更（CR，变更单）；预算用完必须重新谈范围/工期/费用。
- **D-005 ACCEPTED**：两层 ARD——Draft 一页 Brief；Active 后完整 ARD；未锁 AC/DoD 不正式开工，允许明确标注的 timeboxed prototype。
- **D-006 ACCEPTED**：Shadow（影子运行）默认是 Go-Live 硬门槛；例外需签字；高风险/不可逆动作不允许例外。
- **D-044 ACCEPTED**：POC Contract（概念验证契约）+ 预先证伪条件 + 客户 DRI 与 FDE 共同做 Go / Conditional Go / No-Go。
- **D-029 ACCEPTED**：ARD 之前做 Data Opportunity Assessment（数据机会评估），输出 Data Opportunity Map（数据机会地图）；不直接问客户“哪些数据有用”。
- **D-034 SUPERSEDED by D-035**：原提议 Value Case 作为 ARD/GoLive 必填、30/60/90 天复查；方向保留，但“唯一/硬门”表述被 D-035 修正。
- **D-035 ACCEPTED**：七维验收（AC、DoD、Adoption、Value、Risk/Compliance、Operability、Economics）+ 三类门（Hard Gate、Scorecard、Post-Launch Review）+ 证据等级 E0–E4 + Goodhart 护栏。
- **D-036 ACCEPTED**：Handover 是 Go-Live 硬门；客户 owner 必须独立完成一次真实操作 + 回滚演练；账号/密钥/权限必须转交/轮换。
- **D-047 ACCEPTED**：Data Lifecycle（数据生命周期）：Retention、Export、Deletion（含备份/缓存/索引）、Legal Hold、跨客户复用限制、备份可恢复演练。

## C. 数据、权限与安全

- **D-007 ACCEPTED**：数据默认 fail-closed（默认拒绝）+ L1 公开/合成、L2 客户机密/个人信息、L3 强监管/核心数据；未定级按 L3。
- **D-012 ACCEPTED**：v1 六个固定角色（Tenant Admin、FDE、Reviewer、Client Reviewer、Client Approver、Auditor）+ Engagement 级数据范围 + 职责分离（SoD）。
- **D-032 ACCEPTED**：客户门户只允许评论/批准/上传，不直接编辑 ARD/任务/代码/内部证据；客户变更走 CR。
- **D-045 ACCEPTED**：私有化最低标准：容器化、IaC、默认不出网、SSO/OIDC、Vault/KMS、可观测、备份/升级/回滚、可选 air-gapped（离线气隙）安装。
- **D-046 ACCEPTED**：灰度四段渐进晋级：Sandbox Replay（沙箱回放）→ Shadow（影子）→ Canary（金丝雀 1%→5%→25%）→ Full Cutover（全量）；每段有 Gate 和停止/回退条件；高风险/不可逆动作不走全量自动切换。

## D. 产品形态、页面与建设路线

- **D-008 SUPERSEDED by D-009**：原提议把“今日 KPI”主入口改为 Engagement 作战台；未单独确认，被三面产品形态取代。
- **D-009 ACCEPTED**：三面产品：FDE Workspace（FDE 工作台）、Client Review Portal（客户评审门户）、Admin & Governance（管理治理台）。
- **D-010 ACCEPTED**：建设顺序：共享内核 + 最小治理 → FDE 工作台 → 客户门户 → 完整管理台。
- **D-011 ACCEPTED**：部署策略：local-first（本地优先）+ self-hosted（客户自托管）为主，Managed SaaS（托管版）后置；同一 API/代码多形态部署。
- **D-013 ACCEPTED**：第一用户是老大本人；第一 ICP 是 5–20 人 FDE/交付团队（SI/咨询/AI 实施公司）；大型企业终端客户后置。
- **D-018 ACCEPTED**：v0.1 单 FDE + 单客户 + 单交付物 + 本地运行；schema 预留 tenant_id/engagement_id。
- **D-040 ACCEPTED**：v0.1 四页面：Engagements（项目列表）、Engagement Home（项目首页）、ARD、Evidence。
- **D-041 ACCEPTED**：strangler pattern（逐步替换）：保留旧班底，新建 FDE Domain API + 新工作台，不重写、不继续塞旧单体。

## E. 交付物、定制与模板

- **D-014 ACCEPTED**：核心不按客户 fork；客户差异走 L0 配置 / L1 组合 / L2 扩展 / L3 Fork；每个交付物必须有 SolutionManifest（交付清单）。
- **D-015 ACCEPTED**：Core 用 SemVer；扩展独立版本、独立测试；升级是一次正式交付；L3 Fork 不承诺跟随核心升级；弃用提前通知。
- **D-016 ACCEPTED**：v1 聚焦 Agent 应用 + Workflow；Integration 做支撑；Mini-system 后置；Advisory 不作主产品。
- **D-025 ACCEPTED**：v0.1 首个交付物 = 只读 Agent 应用，不先做 Workflow。
- **D-026 ACCEPTED**：v0.1 首场景 = 只读数据库/索引优化顾问，禁止执行 DDL。
- **D-027 ACCEPTED**：v0.1 文件导入（schema/慢查询/执行计划/索引）；v0.2 才接只读数据库；写权限永远后置。
- **D-048 ACCEPTED**：先建 Template Catalog（模板目录），再开发模板；模板不是预制答案，是 Solution Accelerator（解决方案加速器）。
- **D-049 ACCEPTED**：模板三级治理——Pattern（模式）/ Accelerator（加速器）/ Certified Solution（认证方案）；只有 Certified 能对客户承诺；模板必须有 owner、版本、实测日期、评测、限制、升级/弃用策略。

## F. 岗位、模型与路由

- **D-022 ACCEPTED**：按能力选人，不按模型名；AgentCard（员工卡）+ Capability Pack（能力包）；数据分级/权限/可用性/成本路由；人工可 pin；写码与最终评审不同模型家族；员工状态 candidate → verified → active → degraded → retired。
- **D-023 PENDING**：少而强的岗位（5–6 个）+ 岗位能力包 + 依托 LLM Wiki/类似超级大脑的公共技能库/知识库/素材库；详细目录/工具/skill 待展开。
- **D-024 ACCEPTED**：五岗位保留：FDE Lead（人）、Discovery/ARD、Builder、Independent Reviewer、Ops/Handover；v0.1 完整做 Discovery/ARD + Builder，Reviewer 轻量，Ops/Handover 模板化。
- **MODEL-ROLE（D-016 相关模型分工，未单独编号）**：FDE Lead 人+DSH；Discovery/ARD 以 Claude 为主、Antigravity 挑战、Codex 校验；Builder 以 Claude 为主、Codex 补丁；Independent Reviewer 以 Codex 为主、Antigravity 第二；Ops/Handover DSH+Claude+Codex。Antigravity 先 candidate，不直接生产。

## G. 商业与运营

- **D-017 ACCEPTED**：收费 = Platform Seat（平台席位）+ Active Engagement（活跃项目额度）+ Professional Services（实施服务）+ Accelerator License（加速器授权）；不按 token 收费；客户门户含在平台费；自托管收年度 license + 实施费。
- **D-030 ACCEPTED**：Discovery Sprint（发现冲刺）单独收费、1–2 周、固定交付物；可抵扣实施费；不付费/数据拿不到/DRI 不出现则不进入 Build。
- **D-033 ACCEPTED**：Adoption（采用率）作为交付指标；Agent 嵌入现有工作流，不另开学习门户；Assisted → Supervised → Autonomous；ARD/GoLive 写 adoption 计划与指标。
- **D-037 ACCEPTED**：Operate 阶段包含监控、回归、漂移、事故分级、SLA、回滚；没有监控/回归的 Agent 不算生产级。

## H. 验证与 v0.1 验收

- **D-019 ACCEPTED**：真实度阶梯 L0 单测 → L1 脚本回放 → L2 合成真实项目 → L3 历史脱敏回放 → L4 只读影子 → L5 受控真实交付 → L6 常规生产；v0.1 至少到 L3 才能进入受控真实使用。
- **D-020 ACCEPTED**：v0.1 质量门优先：零数据越界、零假完成、AC 全可追溯、失败可恢复、人验收；效率指标第二。
- **D-028 ACCEPTED**：索引顾问三层评测：合成基准、脱敏真实回放（DBA ground truth）、可选反事实验证；baseline 前不承诺百分比；有阴性对照；DBA/人复核。
- **D-042 NOT ACCEPTED / SUPERSEDED by D-043**：原 8 步 v0.1 流程未确认；由客户 4 步 + 内部 5 段替代。

## I. 关键未决/需评审

1. **v0.1 单 FDE 与 5–20 人团队目标如何过渡**：schema 预留但实际多租户/团队协作何时做？
2. **Value Case 的硬/软门**：D-035 说不是硬门，但 D-034 旧表述仍易混淆；需在 Spec 中定清楚“Go-Live 前看 readiness，Value 看 30/60/90 天”。
3. **模板目录优先级**：第一个 Certified Template 选“政企知识问答嵌入”还是“索引优化顾问”？两者与 v0.1 场景关系需定。
4. **Antigravity 的 candidate 评测**：能力/权限/数据分级/成本未实测，不能直接当生产员工。
5. **cc10 缺失**：本机 PATH 无 `cc10`，ClaudeCode 用 `claude` 等价参数；如 cc10 是专用 wrapper，需补路径/别名。
6. **“所有员工适配 agent-cast”范围**：已挂 DSH/Claude/Codex/Antigravity/Kimi/ZCode；OpenCode/Hermes 等仅能被 agent-cast 调用，不能声称已加载 skill。
7. **POC 2 周 vs 4 周**：D-043 只锁定“2 周为目标”；4 周来自旧 brief 的提议，不是已批准上限。延期必须在 POC Contract 中单独批准，默认不自动延长。
