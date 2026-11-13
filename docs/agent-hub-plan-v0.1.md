# 班底 · Agent Hub 与注意力工作台规划 v0.1

> 2026-11-14 · 依据老大目标：飞书下命令 → 班底调度 → 代码/业务派 Claude Code 或 Hermes → DSH 交叉审查 → 前端 MiniMax Code / Kimi Code 并行设计 → DSH 统一打包测试 → 模型可选、交付可查、流程可追踪、异常回飞书。
> 本文件是**计划与架构基线**，不是宣传稿；每条能力都标注“已验证 / 待验证 / 不做”。

## 0. 一句话结论

- **后端按我们自己的 Phase 1–2D+ 计划已基本完整**（运行、审计、产物、执行器、派活、队列、审批、调度启停、自动路由）；
- **按 Super-agent / Autoloop 的标准还缺三层**：统一任务总线、Router–Worker 并行隔离、可回放的任务账本；
- **当前控制台只“链接了模型”，没有“链接 Agent”**：`executor:model` 只是线路选择，不是可发现、可探活、可装配能力的 Agent 实体；
- **前端要从“数据库浏览器”升级为“注意力工作台”**：首页只回答“现在需要我做什么”。

## 1. 现状审计

### 1.1 后端：已完成（有路由/测试为证）

| 域 | 已有 | 证据 |
|---|---|---|
| 运行与审计 | 运行列表/详情/账链/校验、M1 对账 | `GET /api/runs*`、`/audit/verify` |
| 产物 | 日报/简报/报告/回执列表与预览 | `GET /api/artifacts*` |
| 执行器 | 注册表读写、快照、回滚、6 档模型 | `GET/POST /api/executors*`、`/snapshots`、`/rollback` |
| 派活 | 异步 job、FIFO 队列、取消、自动路由/回退 | `POST /api/dispatch`、`/api/jobs*`、`/api/routing` |
| 审批 | 本地卡 + M1-only 拍板、幂等、审计 | `/api/approvals*` |
| 调度 | DSH 内置只读 + cron 启停（快照+原子写+审计） | `GET /api/schedules`、`POST /api/schedules/{id}/enable|disable` |
| 质量 | 八步门 6 门 + L2 三件（7d/`/review`/`/code-review`）+ 全仓 tracked 绿 | `scripts/dev_gate.py`、`scripts/l2_review.py` |
| 壳 | Tauri 窗口加载 18086 | `console/tauri`，已重构建验收 |

### 1.2 后端：原计划内的小缺口

1. 调度“改阈值”未做（只做启停）；
2. 调度写前有快照，但**没有一键回滚接口**（executors 有）；
3. 审批只认 console token，没有飞书 open_id 白名单；
4. DSH 内置调度只读（刻意），cron 才能写。

### 1.3 后端：Super-agent 级缺口

1. **统一任务总线**：Feishu / cron / GitHub / 控制台 / DSH 会话是四条入口，没有统一 Task 模型与事件日志。
2. **Agent 实体缺失**：现在只有 `executor:model` 字符串；没有 AgentCard（运行时、能力、健康、并发、权限、启动方式）。
3. **Router–Worker 并行与上下文隔离**：单个 lead + 手/worker 串行；没有多 Worker 并行 + 独立目录/会话。
4. **可回放账本**：M1 audit、chain 日志、`jobs.jsonl` 三套账，缺“一条任务为什么跑、跑了什么、证据在哪”的单一时间线。
5. **按需能力装配**：skill/tool/plugin 没有“能力包”抽象，无法按任务给不同 harness 装配。

### 1.4 前端诊断（截图见 `var/console-current.png`）

- 首页是“状态盘”，不是“工作台”：5 张等权状态卡 + 空待审批 + 6 个裸 `run_id`；老板看完不知道下一步。
- 信息层级错：最该突出的“等我拍板/异常”被压成普通卡片；运行卡没有人类可读标题、负责人、下一步。
- 交互断点：详情靠跳转/alert，无抽屉、无骨架、无就地失败解释；宽表格拥挤。
- 导航不可扩展：顶部 4 个平铺页签，缺“任务/员工/能力/设置”一级域。
- 视觉偏工程监控后台，不像“AI 员工经营 OS”。

## 2. 外部对标（深入调研）

### 2.1 DSH 官方 Super-agent

- 仓库：[deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype)（23k stars，MIT，研究原型）。
- 架构：**双层 Router / Worker**；常驻 Router 收 GitHub/飞书消息 → 开工单 → 独立会话 + 独立目录执行 → 回原对话交付（如 PR）；事件订阅直通、异步 ReAct、存算分离、外部 Watchdog。
- 关键数字：约 300 条消息/20 项请求，任务 p50 **12.4 分钟**、p95 **15.7 分钟**；单会话 + Subagent p95 29.5 分钟。
- 产品原则：**系统接管会话管理，人只做目标与验收**；面板只显示“需要人的事”。
- 对我们的启示：Task 不是“一次聊天”，而是有独立会话、目录、证据、交付物的实体；Router 要能拒绝/合并/排队，而不是把所有事塞给一个 lead。

### 2.2 卡兹克 Agent-Autoloop

- 仓库：[KKKKhazix/agent-autoloop](https://github.com/KKKKhazix/agent-autoloop)（5.1k stars，MIT）。
- 定位：极轻量自动化中台；零依赖内核；事件源/Agent/通道/交付四类插件；没有后台界面，**只在需要拍板时发卡片**。
- 关键机制：
  - **挂起零消耗**：等人拍板时进程退出、不占 Token，回答后接回原会话；
  - **事件溯源**：只追加日志 + 事务写入，`why` 一条命令查清来龙去脉；
  - **指令数据分离**：外部文字只作为资料文件，不拼进提示词；`cwd/agent/access` 只由本机规则决定；
  - **跳数熔断**：Agent 互相派活累计层数，超过 8 层只记录不派活；
  - CLI 优先：`status / runs / why / answer / pause / resume / replay`。
- 对我们的启示：控制台不是必须的“主界面”；真正的产品是**任务内核 + 拍板通道**。我们的飞书网关已有卡片，但缺任务账本、挂起、跳数熔断。

### 2.3 AgentHub / A2A

- [owulveryck/agenthub](https://pkg.go.dev/github.com/owulveryck/agenthub)：Agent 用 `AgentCard` 注册到 broker；卡里带 **Skills**、协议版本；注册触发事件，编排器（Cortex）发现新 Agent 并派活。
- [@zshuangmu/agenthub](https://www.npmjs.com/package/@zshuangmu/agenthub)：把 Agent 的 personality/memory/skills 打包成可分发、可安装、可升级的 Bundle（类似 Docker Hub/npm）。
- 对我们的启示：**AgentCard = 我们的 Agent 实体**；能力包 = 可分发 Bundle；Agent Hub = 注册/发现/探活/装配/派活的统一层，不是“模型下拉”。

### 2.4 Hermes

- [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)：CLI Agent，Skills 生态（skills.sh / ClawHub）、cron、subagent、可观测元数据（model/tokens/duration/tool trace）、权限审批。
- 对我们：Hermes 适合作为**代码/业务执行手**；能力装配走它的 skills 目录 + 工具配置；适配器需验证非交互 `-p`、会话续接、结果/usage 输出。

### 2.5 MiniMax Code

- [MiniMax Code 文档](https://agent.minimax.cn/docs/code/welcome)：桌面端 Agent 应用；Coding/Work 模式、工作区、内置浏览器、电脑操控、文件/变更/终端、Agent Team、插件/记忆/Mini App、Remote Control/IM。
- 对我们：适合作为**设计/前端并行手**的人机协作形态；但桌面 GUI 大概率没有稳定 headless CLI，不能假设可脚本化；需先验证其 Remote/IM 或本地 API，再决定“自动派活”还是“人机协同工位”。

### 2.6 Kimi Code CLI

- [Kimi Code CLI 文档](https://www.kimi.com/code/docs/en/kimi-code-cli/changelog.html)：斜杠命令、`/model`、`/effort`、`/secondary-model`、`/swarm`、权限模式、Skill 命令。
- 对我们：可做**前端/设计并行手**（headless 跑产出 HTML/设计稿）；能力装配走 skills/agent 文件；swarm 可做多方案并行。

### 2.7 共同规律

1. **人的注意力是稀缺资源**：产品只该在“需要人”时出现。
2. **Agent 不是模型**：Agent = 运行时 + 能力 + 权限 + 目录 + 会话 + 证据。
3. **任务内核比 UI 重要**：事件日志/状态机/路由/挂起，决定可靠性。
4. **能力要可装配**：skills/tools/plugins 按任务挂载，不能全局硬编码。
5. **安全边界是产品能力**：指令/数据分离、来源白名单、最小权限、跳数熔断。

## 3. 内部资产（我们已有的，不要重造）

- **手脑方案**：脑拆单/验收，手做生产；TASK/RESULT 单据；最小权限（评审不带技能）。见 `超级大脑/40-治理/手脑交接.md`。
- **多 Agent 协作对照**：Toonflow teams 的“导演/编剧/评审”三角色、只有入口能委派、评审只审不产。见 `超级大脑/50-领域/漫剧制作/11-多Agent协作对照.md`。
- **Super Brain 能力库**：角色、能力域、治理包、工程规范、来源审查；可作为能力包目录。
- **八步门 + L2 三件**：确定性门 + 跨家族审查；已全仓 tracked 绿。
- **执行器适配器**：Claude Code（隔离配置/只读）、Kimi（只读 agent）、DeepSeek API；可扩展成 Harness Adapter。
- **M1 控制面**：run 状态机、审计链、审批、预算；是 Task 内核的现成“执行账本”。

## 4. 目标架构

```text
飞书 / 控制台 / GitHub / cron
        │  (事件, 人话)
        ▼
┌──────────────────────────────────────────────┐
│ Task Kernel（任务内核）                       │
│  Task/Event 日志 · 状态机 · 路由 · 排队 · 挂起 │
│  why/trace · 跳数熔断 · 预算/超时 · 告警       │
└───────────────┬──────────────────────────────┘
                │ 需要什么能力？
                ▼
┌──────────────────────────────────────────────┐
│ Agent Hub（Agent 注册/发现/探活/装配）         │
│  AgentCard：运行时/能力/权限/并发/健康/成本     │
│  Capability Registry：Skill/Tool/Plugin 包     │
└───────────────┬──────────────────────────────┘
                │ 选 Agent + 装能力 + 建隔离工作区
                ▼
┌──────────────────────────────────────────────┐
│ Harness Adapters（统一协议）                  │
│  DSH · Claude Code · Hermes · Kimi Code ·     │
│  MiniMax Code（人机协同，待验证）              │
│  probe / dispatch / status / logs / artifacts │
└───────────────┬──────────────────────────────┘
                ▼
   Workspace（独立目录/配置/临时 skill） → 证据/产物
                │
                ▼
   Review：DSH 交叉审查 + 八步门 + L2 → Package → Deliver
                │
                ▼
   飞书通知（需要人/完成/异常） + 控制台任务时间线
```

### 4.1 核心模型

**AgentCard**
```json
{
  "id": "claude-code",
  "name": "Claude Code",
  "runtime": "claude-code",
  "version": "2.x",
  "transport": "cli",
  "capabilities": ["code.edit", "test.run", "git.diff", "review.readonly"],
  "models": ["claude-opus-5-5", "claude-fable-5-2"],
  "permissions": {"write": true, "network": "allowlist"},
  "concurrency": 1,
  "health": {"state": "ok", "checked_at": "..."},
  "cost": {"currency": "USD", "unit": "token"},
  "workspace": "per-task",
  "notes": "隔离 CLAUDE_CONFIG_DIR；禁全局配置"
}
```

**CapabilityPack**
```json
{
  "id": "review.eight-step-gate",
  "kind": "skill",
  "version": "0.1.2",
  "compatible": ["dsh", "claude-code", "hermes", "kimi-code"],
  "install": {"mode": "copy", "target": ".skills/eight-step-gate"},
  "permissions": ["read", "exec:node"],
  "verify": "node cli/edge-conditions.mjs --self-test",
  "source": "super-brain:30-工程/AI代码八步质量门"
}
```

**Task / Event**
- `Task`: id, source, title, prompt/ref, required_capabilities, risk, status, owner, workspace, parent_id, depth, budget, deadline.
- `TaskEvent`: append-only：created/assigned/started/needs_human/answered/completed/failed/reviewed/delivered。
- 一条任务一个 `trace_id`；前端“为什么跑/做了什么/证据”都读这条日志。

## 5. Agent Hub 设计

### 5.1 后端
- `GET /api/agents`：AgentCard 列表 + 健康 + 当前负载 + 最近任务。
- `GET /api/agents/{id}`：能力、模型、权限、最近证据。
- `POST /api/agents/{id}/probe`：探活（只读，不派活）。
- `GET /api/capabilities`、`POST /api/tasks`（未来）。
- 先做**只读注册表 + 探活**，不做自动安装；能力装配在 P1。

### 5.2 前端 Agent Hub 页
- Agent 卡：头像/名称/运行时/状态灯/能力 chips/并发/最近一次任务。
- 点开抽屉：能力清单、模型选择、权限、最近 trace、示例任务。
- 空状态与错误明确；“未验证” Agent 标灰，不假装可用。

## 6. 按需能力装配（Capability Packs）

### 6.1 原则
- **按任务装配，不全局改配置**：每个任务一个隔离配置目录/工作区；结束后回收。
- **能力包有清单、版本、兼容矩阵、安装方式、验证命令、权限**。
- **来源可信**：只从 Super Brain 目录/已审仓库装；外部 skill 先过 `vet-thirdparty`。
- **失败可回滚**：装前快照，失败清理；不污染全局 `~/.claude`、`~/.dsh`、`~/.kimi`。

### 6.2 适配器矩阵（当前）

| Agent | 非交互派活 | 能力装配 | 状态/证据 | 结论 |
|---|---|---|---|---|
| DSH | `dsh headless` / 本会话 | skills 注册、profile 插件 | 输出/JSON/账本 | **已验证** |
| Claude Code | `claude -p` | `CLAUDE_CONFIG_DIR` + 项目 `.claude/skills` | stdout/result | **已验证**（只读隔离） |
| Kimi Code | `kimi -p` / agent-file | skills/agent 文件 | stdout | **部分验证** |
| Hermes | `hermes` CLI | skills 目录/插件 | 待验证 | **待验证**（安装后做 probe） |
| MiniMax Code | 桌面 GUI / Remote | 插件/记忆/Mini App | 待验证 | **人机协同优先**，不假设可 headless |

### 6.3 与 Super Brain 的关系
- Super Brain 是**能力目录/来源**，不是运行时；
- 每个能力包从 Super Brain 的岗位/能力域/治理包生成 manifest；
- 装配时按 Agent 兼容性转换格式（DSH SKILL.md、Claude skill、Kimi agent、Hermes skill）；
- 版本与审查记录留在能力包，不复制正文到多处（沿用“薄指针”纪律）。

## 7. 任务编排（目标流程）

1. **Feishu 命令** → 网关收消息（来源白名单，外部文本落文件，不拼 prompt）。
2. **Task Kernel** 建 Task：识别业务类型/风险/所需能力；重复任务合并；超并发排队。
3. **Router** 选 Agent：
   - 代码/业务 → Claude Code 或 Hermes（按能力/健康/负载/成本）；
   - 前端/设计 → MiniMax Code（人机协同）或 Kimi Code（headless）；
   - 审查 → DSH（跨家族 + 八步门 + L2）；
   - 打包 → DSH/脚本。
4. **每任务独立工作区**：目录、配置、临时能力包、日志。
5. **需要人** → 飞书卡片/控制台待办；任务挂起，不占 Token。
6. **完成** → 证据/产物入账；DSH 审查；不通过打回（跳数+1）。
7. **交付** → 打包/测试/回执；飞书通知；控制台可查 trace。
8. **异常/超时** → 飞书告警；任务状态不伪装。

## 8. 前端重构：注意力工作台

### 8.1 信息架构
- 左侧导航：**首页 / 任务 / 员工（Agent Hub）/ 能力 / 产物 / 调度 / 设置**。
- 首页只回答四个问题：
  1. **等我拍板**（审批/选择/确认）
  2. **正在跑**（谁在跑、跑了多久、下一步）
  3. **出异常**（需要处理/重试/升级）
  4. **今日产出**（可验收/可下载）
- 任务详情用右侧抽屉：概览 → 时间线（created/assigned/started/needs_human/...）→ 证据 → 产物 → 操作。

### 8.2 视觉与动效
- 浅色为主（老大偏好），三层表面：背景 `#f7f8fa` / 卡片 `#fff` / 浮层带柔和阴影。
- 字体：正文 ≥15px；标题 20/24；数字等宽。
- 动效：120–220ms `cubic-bezier(.2,.8,.2,1)`；抽屉滑入、卡片 hover 抬升 2px、状态灯呼吸、加载 skeleton；尊重 `prefers-reduced-motion`。
- 光影：低对比阴影（0 8px 24px rgba(20,30,60,.06)），避免重阴影；状态色只用于状态，不铺满。
- 交互：按钮 loading、toast 替代 alert、失败就地解释、空状态给下一步；键盘 `⌘K` 命令面板（P2）。

### 8.3 首版页面
1. 首页（注意力队列）
2. Agent Hub（卡片 + 抽屉）
3. 任务详情（时间线）
4. 审批卡（正文/影响/操作）
5. 原有产物/调度/设置保留，逐步迁移。

## 9. 分阶段计划

### P0 · 2–3 天：骨架与门面
- 后端：AgentCard 注册表 + `GET /api/agents` + `/api/agents/{id}`（只读、探活可选）。
- 前端：左侧导航 + 首页注意力队列 + Agent Hub 页 + 任务抽屉骨架 + 设计 token/动效。
- 验收：Agent 列表能显示“运行时/能力/健康/最近任务”；首页只显示需要人的事；旧功能不回归。

### P1 · 1–2 周：任务内核 + 适配器
- Task/Event 日志、任务状态机、Feishu 建任务、Router 选 Agent。
- Claude Code/Hermes adapter 探活与派活；Kimi Code 并行方案；MiniMax Code 先人机协同。
- 验收：一条飞书命令生成 Task，派给 Claude/Hermes，证据入账，控制台可追踪。

### P2 · 1–2 周：并行 + 审查 + 交付
- 多 Worker 并行（代码/设计不同工作区）；DSH 交叉审查 + 八步门；打包测试；飞书状态通知。
- 验收：代码 + 设计并行，审查打回，最终产物可下载；全链路 trace 可查。

### P3 · 2 周：能力按需装配
- CapabilityPack 模型、Super Brain → 能力包、按任务装配、权限/快照/回滚。
- 验收：同一 Agent 在不同任务装不同 skill；全局配置零污染；缺能力时明确报错。

### P4 · 持续：体验与治理
- 动效/光影打磨、Agent Hub 市场（内部）、成本/预算面板、审计与合规。

## 10. 验收指标

- **注意力**：首页首屏 ≤5 个待办；“需要人”平均处理时长下降。
- **可追踪**：任意任务一条 trace 能回答“谁跑的/为什么/证据在哪/失败原因”。
- **可靠性**：任务状态不丢（事件日志）；异常 100% 飞书可达。
- **安全**：全局配置零修改；外部文本不拼 prompt；能力包有版本/权限/验证。
- **质量**：八步门 + L2 全绿才交付；打回可追踪。

## 11. 风险与开放问题

1. **MiniMax Code 是否可 headless**：待验证；若不可，只做“人机协同工位”，不纳入自动派活。
2. **Hermes 本机未装/未验**：先 probe，再谈适配。
3. **能力装配的兼容性**：不同 harness 的 skill 格式不同，需要转换层；先做 2 个（DSH/Claude）跑通再扩。
4. **权限与注入**：飞书/GitHub 外部文本必须落文件；来源白名单；Agent 权限最小化。
5. **成本**：并行 Worker 会放大 token；任务预算与并发上限必须先于自动化。

## 12. 第一刀（本次实施）

1. 新增 `v2/console/agenthub.py`：AgentCard 静态注册表（DSH/Claude Code/Hermes/Kimi Code/MiniMax Code），字段含运行时、能力、模型、权限、验证状态。
2. 新增 `GET /api/agents`、`GET /api/agents/{id}`（只读）。
3. 前端“执行器”页先加 Agent Hub 区块（不替换旧视图），显示“已验证/待验证”。
4. 测试覆盖：列表、未知 id、字段完整性。
5. 不改全局配置、不装新工具；Hermes/MiniMax 标“待验证”。

> 后续每阶段以本文件为基线；能力包与适配器验证结果回写本文件，不另起炉灶。


## 13. 实施进度（2026-11-14）

**P0 第一版已落地（V2 `13b0fed`）**
- 左侧导航：驾驶舱 / 产物中心 / 员工 / 执行器 / 调度；导航带待审批红点。
- 首页：今日 Hero（“待你处理”计数）+ 需要你拍板 + 正在跑/最近运行 + 异常；空态给下一步。
- 任务抽屉：run 卡 / job 卡点开即看详情与时间线，不跳页；Esc/遮罩可关。
- 动效/光影：浅色三层表面、卡片抬升、抽屉滑入、状态点、`prefers-reduced-motion` 降级。
- 员工页：8 张 AgentCard，卡面显示能力 chips 与“已验证/降级/待登录/仅桌面”。
- 验证：console 113 tests 绿；八步门 changed 绿；截图 `var/console-final.png`、`var/console-agents2.png`。
- 未做（下一刀）：任务列表独立页、审批抽屉化、全局搜索/⌘K、移动端细化；P1 任务内核/适配器未动。


**P1 第一版 · 业务看板（V2 `6092a4b`）**
- `GET /api/board`：job/run/审批三源聚合为五列：待开始 / 进行中 / 等我拍板 / 已完成 / 异常。
- 同 run 有审批时只留审批卡（去重）；来源坏掉进 errors，不 500、不假成功。
- 前端「任务」页：列计数、卡片状态/执行器/时间/下一步；job/run 点开原详情抽屉；审批卡跳驾驶舱并高亮。
- 验证：`tests/unit/test_console_board.py` + endpoint；console 113 tests 绿、八步门绿；截图 `var/console-board.png`。
- 仍是“聚合视图”，**不是统一 Task 账本**：P1 下一步把 Feishu/cron/GitHub 入口落成同一 Task/Event 记录。


**P1 第一版 · 统一任务账（V2 `21e00d6`）**
- `v2/console/tasks.py`：`var/console/tasks.jsonl` 追加式 Task/Event 账；任务状态 todo/doing/human/done/blocked；幂等键；坏行进 errors。
- API：`GET /api/tasks`、`GET /api/tasks/{id}`、`POST /api/tasks`、`POST /api/tasks/{id}/events`（写操作 token 闸 + 审计）。
- 看板：task 卡优先于同 run 的裸 run 卡；任务抽屉显示完整时间线，可“开始/等我拍板/完成/失败”推进。
- 前端：「＋ 记一条业务」可直接建任务（来源/预览）；任务卡点开看进度。
- 验证：任务账单测 + endpoint + board 单测；console 117 tests 绿、八步门绿；截图 `var/console-task-drawer.png`。
- **未做**：Feishu 网关自动建任务/自动回写事件；job/run 状态变化自动同步到 Task（当前手工/API 推进）。


**P1 第二版 · 飞书自动落任务账（V2 `4ac9262`）**
- Gateway 增可选 `task_recorder`；飞书消息成功派单后自动 `create_task`（source=feishu，幂等键 `feishu:<event_id>`，run_id 关联）。
- 进度回写：`assigned`（派单/接单）、`needs_human`（审批卡）、`completed/failed`（结果卡）、`answered`（卡片拍板）；账本失败只 warning，不阻塞飞书。
- `scripts/feishu_gateway.py` 注入真任务账；网关已重启，长连接已建立。
- 验证：gateway recorder 单测（成功/坏账不阻塞）+ 全量 181 tests；八步门绿。
- **仍缺**：控制台 dispatch job / M1 run 状态变化自动同步 Task（目前只有飞书入口自动；job/run 卡仍独立）。


**P1 第三版 · 控制台派活自动同步任务账（V2 `2108fe5`）**
- `JobRunner` 增 `on_state` 回调（queued/running/ok/failed/timeout；注入 runner 也能接上）。
- 控制台 `POST /api/dispatch` ⇒ 自动建任务（source=console、job_id 关联、幂等 `job:<id>`）+ 回写 `assigned/started/completed/failed`。
- 看板按 `job_id` 去重：有 task 的 job 不再重复出裸 job 卡。
- 验证：`test_dispatch_syncs_task_ledger` + 全量 169 console/job/task/board tests + 67 gateway tests；八步门绿。
- **仍缺**：M1 run 外部状态变化（不是经 job 的 run）自动同步；Claude/Hermes 适配器尚未接。


**P1 第四版 · M1 run 拉取同步任务账（V2 `1b2e45b`）**
- `v2/console/run_sync.py`：看板每轮拉 M1 run 后同步 Task。
- 活动 run（created/running/waiting_approval/paused）无 Task ⇒ 建 `source=m1` 任务（标题只写短 run id，不编业务标题）；已有 Task 按状态回写 assigned/started/needs_human/completed/failed。
- 同 run 同状态幂等；历史终态无 Task **不追建**（避免历史噪音）；单条失败进 errors。
- 实测：看板自建 5 个活动 run 的 Task 卡，原 run 卡不再重复；17 条业务、5 张 m1 任务卡；截图 `var/console-board-synced.png`。
- 验证：run_sync 单测 + board/task 全量 121 tests；八步门绿。

