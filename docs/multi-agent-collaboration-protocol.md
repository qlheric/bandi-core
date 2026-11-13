# 多 Agent 协同自动化协议（v0.1）

> 2026-11-14 · 回答老大的三个问题：
> ① 开发 Agent 想让别的 Agent 做测试，怎么汇报？
> ② 每个任务都有主 Agent 管控，怎么保证主 Agent 的决定正确？
> ③ 我下指令、拆解 Agent 怎么保证拆解准确？
> 同时把“全自动化”升级为“**多 Agent 协同自动化**”：不是让 Agent 更自由，而是让**责任、证据、验收、升级**更清楚。

## 0. 一句话结论

**“主 Agent 一定正确”不可保证，也不该作为设计目标。**
可保证的是：**错误能被独立验证发现、能被硬门拦截、能被回滚、能升级给人**。
拆解准确性同理：靠**需求契约 + 可执行验收 + 独立复核 + 覆盖账 + 执行方有权拒单**，不靠“让拆解 Agent 更聪明”。

## 1. 本机已有做法（不是从零设计）

### 1.1 手脑方案（`超级大脑/40-治理/手脑交接.md`）

- **脑**：讨论方向、拆 TASK、推进、**亲跑验收**、改状态、提交；不写业务代码。
- **手**：读 TASK、执行、写 RESULT、附命令与输出；**不改状态**、不越界、不替主人拍板。
- **验收方**（可选）：只读复检，不下场、不碰内容。
- TASK **七项必填**：目标、基线、`_Boundary:_`、`_Capability:_`、`_Depends:_`、可复制执行的判据、状态。
- RESULT **四项必填**：判据、命令、输出、证据；**贴的输出必须与命令对得上**。
- 状态流转**只有脑能改**；打回分三层：`实现 / 方案 / 方向`，避免让执行方替决策方背锅。
- **禁止递归委派**：手不得再派手；需要更多人 ⇒ 由脑开新 TASK。
- 评审纪律：「没有依据时说明不确定，不制造问题，也不把未看到的素材当作已经检查」。

### 1.2 Toonflow 多 Agent 对照（`超级大脑/50-领域/漫剧制作/11-多Agent协作对照.md`）

- 团队 `team.json` 把 **delegates / tools / skills / knowledge** 写死；
- **只有入口（director）能委派**；**评审不带技能、只审不产**；
- 明令禁止成员互相递归委派；
- 对应我们的：入口 Agent 才能开子任务，评审只读。

### 1.3 Team OS（`multi-ai-team-os` skill）

- 派单总线：`pending → acknowledged → done`；回执闭环；阅即批；
- 验收五步：收件 → 亲跑复现 → 对照标准 → 拍板落库 → 提炼三行；
- **员工有证据地顶回错误要求**是“好苗子的标志”，不是不服从；
- 负责人也会错：要求“被纠正=第一输入源”，当场认账、亲验、改规则。

## 2. 外部对标（可借鉴的机制）

| 项目/模式 | 关键机制 | 对我们 |
|---|---|---|
| **Magentic-One**（[arXiv 2411.04468](https://arxiv.org/abs/2411.04468)） | Orchestrator 维护 **Task Ledger**（事实/猜测/计划）与 **Progress Ledger**（每步问：完成了吗/在打转吗/有进展吗/谁下一个/问什么）；卡住就重置上下文并重规划 | 主 Agent 不是“全知”，而是**持续检查是否卡住/计划是否还成立** |
| **Anthropic 多 Agent 研究系统**（[工程文](https://www.anthropic.com/engineering/multi-agent-research-system)） | orchestrator-worker；子任务必须写清 **目标/输出格式/工具与来源/边界**；否则重复、漏项、误解；多 Agent 约 **15× token**；编码任务并行度低 | 派单必须“契约化”；不是所有任务都值得多 Agent；要算 token 账 |
| **MetaGPT**（[arXiv 2308.00352](https://arxiv.org/abs/2308.00352)） | 把软件公司 SOP 编码进角色（PM/架构/工程/QA），产出结构化 PRD/设计/代码 | 拆解不是聊天，是**结构化交付物**（PRD、验收、任务图） |
| **CrewAI Hierarchical**（[文档](https://docs.crewai.com/en/concepts/processes)） | manager Agent 分派任务给 worker，manager 负责规划与整合 | 主 Agent 应有“经理”职责，但需要独立 QA/验证 |
| **Contract Net Protocol** | 任务广播 → 候选 Agent 投标（能力/成本/时间）→ 授标 | 未来 Agent Hub 可按能力/负载**招标**，而不是硬编码路由 |
| **MAST 失败分析**（[arXiv 2503.13657](https://arxiv.org/abs/2503.13657)） | 多 Agent 失败大多可追到**验证缺失/验证坏了** | 验证者必须是独立角色，不能由生产者自证 |

## 3. 目标协议：Task Contract + 三段验收

### 3.1 角色与权限（最小权限）

| 角色 | 能做什么 | 不能做什么 |
|---|---|---|
| **主人（人）** | 定目标、拍不可逆决策、最终验收高风险 | 不被琐事打扰 |
| **Lead / Orchestrator** | 拆解、建任务图、选 Agent、整合、推进、升级 | **不能自批高风险**；不能替人改目标 |
| **Worker** | 执行一个有边界的子任务，交 RESULT | 不能直接命令别的 Worker；不能改状态；不能越界 |
| **Verifier / QA** | 独立跑判据、查边界、给通过/打回 | **只读，不修生产代码**；不带“生产者技能” |
| **Critic** | 在开跑前挑战需求/方案/拆分 | 不下场实现 |
| **Router / Scheduler** | 按能力、负载、lease 选人 | 不替 Lead 做业务判断 |

**双签原则**：高风险任务 = Lead 方案 + Verifier/Human 放行；**生产者不能给自己发合格证**。

### 3.2 需求契约（拆解准确性的第一道闸）

拆解 Agent 先产出 `RequirementSpec`，不是直接派活：

```yaml
goal: 一句话说明“什么变了”
users: 谁用、什么场景
in_scope: [...]
out_of_scope: [...]
acceptance:            # 必须可执行/可观察
  - id: AC-1
    given: ...
    when: ...
    then: ...
constraints:           # 技术/合规/时间/预算
unknowns:              # 未决问题（必须列，不许沉默假设）
  - question: ...
    blocking: true|false
    default_if_silent: 不派活 / 停下来问
risk: low|medium|high
```

**Definition of Ready（DoR）**：以下缺一，**不许开工**：
- 目标可验收；② 边界可写路径；③ 依赖明确；④ 未知项有处理策略；⑤ 验收判据能复制执行。

**拆解四步**：
1. **歧义清单**：把“优化一下/做个看板”拆成可判定的问题；阻塞项**一次性**问主人（不逐条打扰）。
2. **任务图**：每个子任务有独立产物与验收，不按“角色”切，按**可验证的纵切**切。
3. **覆盖矩阵**：`需求 → 子任务 → 验收用例`，一条需求至少一个用例；空覆盖 = 不许派。
4. **Critic 复核**：另一个 Agent/模型只做“挑错”：目标漂移、边界漏项、判据不可执行、依赖环。
5. **执行方拒单权**：Worker 发现任务歧义/矛盾/越界，**带证据拒绝**，不硬做；Lead 改单或升级。

### 3.3 委派信封（Task Envelope）

所有派活（包括“开发让测试做测试”）都走同一种信封：

```yaml
task_id: task_xxx
parent_id: task_parent
trace_id: trace_xxx
type: implement|test|review|design|integrate
requester: developer-agent
assignee: qa-agent
objective: 要验证什么
inputs:
  commit: <sha>          # 不可变引用，不传“最新代码”
  workspace: <path>
  spec: <path>
boundary:
  allowed_paths: [...]
  readonly_paths: [...]
capabilities: [test.run, coverage.read]
acceptance:
  - 命令 + 期望结果
deadline_s: 900
risk: low|medium|high
depends_on: [task_a]
```

### 3.4 回执信封（Result Envelope）

```yaml
task_id: task_xxx
status: done|failed|blocked|needs_human
summary: 一句话结果
artifacts:
  - path: ...
    sha256: ...
commands:
  - cmd: ...
    exit: 0
    output_ref: ...      # 原始输出文件，不只贴结论
tests:
  passed: N
  failed: N
  skipped: N
deviations: []           # 和任务书的差异，必须显式
assumptions: []          # 用了哪些假设
open_questions: []
confidence: 0.0-1.0      # 自评，不当作正确性证明
next_action: ...
```

**铁律**：
- 状态字段**只有 Lead/系统**能改终态；Worker 只交 `status=done/failed/blocked` 建议；
- 结果必须带**可复跑命令 + 原始输出 + 产物 hash**；
- 不写“已完成”三个字当证据。

### 3.5 开发 Agent 要测试 Agent 做测试：标准流程

```text
developer 完成任务
  → RESULT：commit sha + diff + 自测命令/输出 + 已知限制
  → Lead 建 test 子任务（不可变 commit、测试范围、验收、环境）
  → QA 只读拉取该 commit/工作区
  → QA 跑测试 + 边界检查 + 覆盖率
  → RESULT：通过/失败 + 复现命令 + 原始日志 + 缺陷清单
  → 通过：Lead 合并/交付
  → 失败：Lead 开 fix 子任务给 developer；QA 不修代码
  → 争议：Verifier/Critic 或人复核
```

关键点：
- **不点对点私聊**：所有请求走 Task Kernel，保留父子关系与责任链；
- QA **没有写权限**（或只写测试产物目录），避免“测试顺手改代码”；
- 失败**不回退成“再试试”**：必须带复现与根因假设，Lead 决定返工/降级/升级；
- 测试任务等待时，父任务状态是 `waiting_dependency`，不是“进行中”。

## 4. 主 Agent 的决定怎么保证正确？

### 4.1 先承认：不能保证“一定正确”

LLM 主 Agent 也会错。Magentic-One 用 Task/Progress Ledger 检测“卡住/打转”，Anthropic 用详细派单与评估减少漏项，但都不是正确性证明。
**目标改成：错误可发现、可拦截、可回滚、可追责。**

### 4.2 五道控制

1. **决策分级（Authority Matrix）**
   - 可逆/局部：Lead 可拍；
   - 跨模块/影响他人：Lead + Critic；
   - 不可逆/生产/资金/对外：**人拍**，Lead 只给选项与代价。
2. **独立验证**：Verifier 不复用生产者的上下文/工具；跑硬门（测试、八步门、L2）。
3. **Task/Progress Ledger**：
   - Task Ledger：已知事实、假设、计划、未决项；
   - Progress Ledger：每轮问“完成了吗/重复了吗/有进展吗/下一步谁/问什么”；
   - 连续无进展 ⇒ 重规划/换 Agent/升级，不许硬转。
4. **决策记录**：每个关键决定写 `decision_id / 依据 / 备选 / 代价 / 可逆性 / 复核人`；事后可审计。
5. **反方机制**：Critic / Red Team 专门找反例；Worker 有证据可顶回；**被纠正不是丢脸，是量具**。

### 4.3 “主 Agent 管控”不等于“主 Agent 独裁”

- 主 Agent 是**整合者/责任人**，不是所有知识的拥有者；
- 主 Agent 不能自批高风险，不能改主人目标，不能覆盖 Verifier 的硬失败；
- 主 Agent 的错误必须能被人/Verifier/Worker 任何一方**带证据推翻**。

## 5. 失败、等待、冲突

| 状态 | 机制 |
|---|---|
| 失败 | `failed` + 根因 + 复现；按阶段重试（有限次），超过 ⇒ dead-letter + 飞书 |
| 超时 | 分阶段超时（执行/测试/审查），心跳；卡住检测 |
| 等人 | `needs_human`：释放进程/租约，保留工作区；人回答后 resume；超时升级 |
| 等依赖 | `waiting_dependency`：父任务不被算作“进行中”，看板显示等谁 |
| 冲突 | per-task worktree + repo lease（见 `docs/agent-concurrency-and-boundaries.md`） |
| 重启 | `outcome_unknown`，按 lease/工作区恢复或人工确认，不静默重跑 |
| 争议 | Verifier/Critic/人三方裁决；记录 decision log |

## 6. 从“全自动”到“协同自动化”

建议明确 **自主等级**：

- **L0 人工**：人做；
- **L1 辅助**：Agent 建议，人执行；
- **L2 受监督自动（默认）**：Agent 自动规划/执行/验证，**高风险/歧义/冲突**找人；
- **L3 自主**：仅限低风险、可逆、有硬判据、有预算上限的领域。

**自动化的定义**：自动路由、自动执行、自动取证、自动升级；
**不是**自动宣布正确。人的注意力只花在：目标歧义、不可逆决定、验证失败、冲突。

## 7. 落地顺序

**P0（本周）**
1. `RequirementSpec` + `Task Envelope` + `Result Envelope` schema；
2. Task 图（parent/depends_on）+ `waiting_dependency`；
3. Verifier 角色 + 独立验收（复用八步门/L2）；
4. 任务看板显示“等谁/卡在哪/证据在哪”。

**P1**
5. Task/Progress Ledger + 卡住检测/重规划；
6. 决策日志 + 风险分级 + 人工升级；
7. 子任务拒单/打回三层（实现/方案/方向）。

**P2**
8. worktree + lease + 跨进程任务账锁（冲突治理）；
9. Contract Net 式能力招标（Agent Hub 扩展）。

## 8. 验收指标

- 需求覆盖率 100%（每条需求至少一个验收用例）；
- 一次验收通过率、返工率、返工原因分布（实现/方案/方向）；
- 主 Agent 决策被推翻次数与平均发现时间；
- 人介入次数/时长（只算必要介入）；
- 卡住检测命中率、dead-letter 率；
- 冲突/合并失败率；
- 多 Agent token 成本（对比单 Agent）。

## 9. 一句话给老大

**多 Agent 协同自动化的核心不是“让主 Agent 更聪明”，而是：**
**契约写清、责任分开、验证独立、证据可复跑、错误可升级。**
主 Agent 可以错；但系统不能让错误**无声地**过去。
