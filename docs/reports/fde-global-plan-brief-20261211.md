# FDE × 班底 全局升级联合规划 Brief

- 日期：2026-12-11
- 发起：老大（FDE，金融/政企等复杂客户现场）
- 目的：请 Codex、Antigravity、Claude Code 各自独立给出全局升级方案，供主助手对照、核实、合并。
- 任务性质：**只读规划**。不要改文件、不要提交、不要运行会改环境的命令；结论必须可核，引用来源。

## 1. 用户与真实场景

老大已经任职 FDE（Forward Deployed Engineer），覆盖金融、政企等几乎全部领域。需求不是“再做一个 coding agent”，而是把班底升级成能贴身辅助 FDE 完成客户交付的强助手：

- 能承接客户现场从发现、方案、构建、eval、shadow、上线、培训、handover 到持续运营的完整工作。
- 能在金融/政企的权限、合规、审计、数据隔离约束下工作。
- 人保留客户信任、范围/合同、架构与风险取舍、最终验收；AI 承担大部分执行与证据整理。
- 先做内部能力升级，**不改对外话术**。

## 2. 班底现状（已核实）

- 形态：本地控制台 + 任务账 + 多 Agent 执行 + 审批 + 八步门 + 审计 + 飞书触达。
- 前端 8 个页签：今日、业务、经验、全局、交付、团队、工具、自动化。
- 今日页：KPI、业务流转、今日重点、团队态势、待拍板、最近执行、风险提示、下一条任务、派单记录。
- 业务页：任务看板、Orca 活跃、合并队列；任务抽屉有状态、为什么/下一步/证据、时间线、验收/打回/重试。
- 团队页：11 张 AgentCard（DSH、Claude 只读/写、Z.AI、ZCode、Kimi、Hermes、MiniMax、Codex、OpenCode、Cursor），字段含 runtime/capabilities/models/permissions/verified/health。
- 产线：native 默认；Orca 仅在显式 `orca:*` 时使用；**无自动跨线 fallback**。
- 质量：八步质量门（需求覆盖、边界、安全、性能、可维护、测试、监控回滚、签字）；门禁是确定性/候选混合，最终人工签字。
- 强项：任务状态机、事件账、审批、审计、worktree/租约、门禁、人验收。
- 缺口：没有客户/Engagement 对象；没有 ARD 一等工件；没有验收基线锁定；没有 eval/shadow/go-live/handover；前端是经营 KPI，不是 FDE 作战台。

## 3. 本地 FDE 调研（已读）

来源：
- `G:/Obsidian/点将台/产品/03-领域知识/2026-09-10-FDE-学习笔记.md`
- `G:/Obsidian/超级大脑/50-领域/AI变现机会/09-AI变现-交付与验收SOP.md`
- `G:/Obsidian/点将台/产品/04-产品设计/2026-09-10-验收标准-需求拆解-数据需求-四问定稿.md`

关键事实/判断：

- Palantir 式 FDE：**one customer, many capabilities**；吸收前线痛苦、排出产品；嵌入客户现场，hands-on-keyboard，own 从第一次 workshop 到上线的端到端结果。
- 时间分配（本地调研记录）：**47% 客户面对 / 31% 编码 / 22% 内部协调与研究**。
- FDE 的核心缺口是 **Last Mile Gap**：demo 能跑，真实业务崩；FDE 是人类抽象层，负责把通用能力适配到客户独特现实。
- FDE 不是纯顾问/售前/支持；要写生产级代码，系统不跑起来不走；并把经验回传产品。
- 交付 SOP：签约前写死交付物清单、验收标准、边界；交付过程留证据；验收用客户侧可执行动作；尾款绑定验收；变更有正式变更单；复盘转介绍。
- 验收：**AC（客户定什么算成）与 DoD（我们守什么算做好）分离**；AC 必须可客观验证；写非目标；假设台账（负责人+验证日期）；收益兑现（benefits realisation）在交付后复查。

## 4. 外部最新研究

### 4.1 Anthropic FDE 13 步

原文：https://claude.com/resources/articles/how-anthropics-engineers-turn-ideas-into-ai-agents

- 五阶段 13 步：Prioritize → Discover/Design（ARD/架构/平台/验收）→ Build/Eval/Hillclimb/Prod/Shadow → Go-live sign-off → Rollout/Maintain。
- 核心论点：**原型几天，生产很久；大部分时间在 Agent 周边工作**——系统权限、SME 时间、风险/合规签字。
- 验收标准必须开建前书面锁定：准确率、关键错误、人工检查点、读写权限、交互、业务指标。
- eval 用生产数据快照，冻结版本、保留 held-out、保留判定理由、处理敏感数据；失败聚类后改 prompt/tool/skill，版本化发布。
- 生产先 shadow mode 与现有团队并行，再按证据 go/no-go；上线后指定 owner、持续测量、逐步减少人工复核。

### 4.2 最新 FDE 岗位要求（外部样本）

- Anthropic FDE：嵌入战略客户，ship advanced AI applications，跨 Post-Sales/Product/Engineering，工程能力 + 前沿 AI 应用理解 + 客户采用。
- Amazon Sr. FDE：嵌入客户，设计/构建/部署/运行 AI 生产系统，写 production-grade software，own 端到端结果，沉淀可复用架构/模式。
- Google Cloud GenAI FDE：embedded builder，客户现场交付，跨业务/技术团队。
- McCain FDE：own high-value AI use cases from problem discovery through delivery, adoption, measured business value；符合 Responsible AI/security/governance。

共识：FDE = **customer-facing + hands-on engineering + production ownership + adoption/value + reusable patterns**，不是单纯写代码。

## 5. 我们设想的升级方向（请批判，不要照抄）

### 5.1 定位

班底 = **FDE 的交付操作系统（FDE Delivery OS）**：不是 IDE，不是 CRM，不是单纯 agent 编排器；拥有“客户/交付/验收/证据/复用”，执行层可接 Orca/DSH/Claude/Codex/Antigravity。

### 5.2 五个新对象（复用现有 Task/Event/Agent/Gate）

1. **Engagement**：客户、项目、阶段、干系人、合同/SOW、预算、时间线、成功指标。
2. **ARD**：问题、现状流程、目标流程、范围/非目标、AC/DoD、假设台账、风险、数据/系统权限、eval 计划、上线计划。
3. **EvalRun**：golden dataset 版本、运行结果、关键错误、人工复核、回归对比。
4. **ShadowRun**：与现有团队并行运行的结果、差异、人工干预、是否达到 go-live 门槛。
5. **GoLivePacket**：验收证据、风险签字、runbook/回滚、培训、owner、rollout 计划、价值报告。

### 5.3 交付流水线

`发现 → ARD/验收锁定 → 方案/平台/安全 → 构建 → eval → shadow → go-live → rollout → maintain`

现有八步门作为“代码质量子门”；新增 FDE 阶段门：
- ARD 完整性/AC 可验证
- 数据访问/安全/合规
- eval 覆盖与关键错误
- shadow 对比
- go-live 证据包
- handover/owner/rollback

### 5.4 前端

从“今日 KPI”升级为 **FDE 作战台**：
- 客户/项目切换；阶段与阻塞；干系人/数据权限/风险
- ARD 与验收就绪度
- 任务图/员工分配/worktree
- eval/shadow 结果
- go-live 证据包与签字
- 代码 diff/PR 可接 Orca，不自建 IDE

### 5.5 角色/能力

FDE Lead（人）、方案架构、集成工程师、Eval/数据工程师、安全合规、技术写作/培训、运维支持；现有 AgentCard 按能力映射；Antigravity 先 candidate 探针。

### 5.6 行业包

金融/政企优先：数据分级、租户隔离、审计、权限矩阵、人工复核、模型/供应商审批、变更控制；沉淀可复用连接器/模板/评测集，但不得把客户数据混用。

## 6. 请你们各自回答

请独立给出，不要假设主助手已有结论：

1. **判断**：上述 FDE Delivery OS 方向是否成立？哪里过度设计、哪里不足？
2. **MVP**：如果只有 4 周，先做哪 3 件事？为什么？明确不做什么。
3. **架构**：给出对象模型/数据流/状态机；如何复用现有 Task/Event/AgentCard/Gate，而不是重写。
4. **交付闭环**：从自然语言需求到 ARD、验收、任务分发、代码、eval、shadow、人验收、PR/合并，逐段定义输入/输出/责任人/门禁。
5. **人机分工**：哪些必须人判定，哪些 AI 可完全胜任，哪些需要“AI 初判 + 人复核”。
6. **UI**：FDE 作战台最小信息架构；与 Orca/T3code 的边界；是否值得做桌面窗口。
7. **员工/模型**：Codex(GPT6.2 Astra high)、Antigravity(Gemini 4 Neon high)、Claude(Opus5.5 high) 各自适合什么角色；如何路由/验收，避免自我审查。
8. **风险**：金融/政企的合规、数据、安全、责任风险；最可能失败的 3 个点。
9. **路线图**：30/60/90 天；每阶段可验收指标；第一个真实客户试点怎么选。
10. **反方意见**：如果你认为不该按这个方向做，给出替代方案和证据。

## 7. 输出格式

- 中文；先结论，再证据；引用来源/file:line。
- 不超过 2500 字（可附结构化表/清单）。
- 明确“事实 / 推断 / 建议”。
- 不改文件、不提交；只返回规划文本。

## 8. 分发对象与模型

- Codex：GPT6.2 Astra（high）
- Antigravity：Gemini 4 Neon（high）
- Claude Code：Opus5.5（high）；用户要求通过 `cc10` 启动，但本机 PATH 未找到 `cc10`，主助手会用 `claude` 等价参数并在回执中标注。
