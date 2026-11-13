# AI_Project_Memory 审计与可复用协议（2026-11-14）

> 对象：`G:\Obsidian\AI_Project_Memory`（4-AI 团队共享记忆库 / stock-tool 实战）
> 方法：抽读 `README.md`、`AGENTS.md`（角色/派单/碰撞规约）、`00-Inbox/Dispatch-Queue/README.md`、`01-Projects/Active/stock-tool/Tasks.md`；统计目录与状态。
> 结论：**它是很好的“协议来源”，不是适合照搬的“运行时存储”。**

## 1. 它是什么

- 4-AI 团队：DSH（负责人）/ Claude Code（工程）/ 豆包（设计）/ CB-Worker（任务管家，接替 WorkBuddy）。
- 共享记忆 + 派单总线：`00-Inbox/Dispatch-Queue` + `AI-Suggestions` + `Pending-Review` + `Drafts`。
- 个人记忆：`02-Agents/<agent>/config.md` + `memory.md`。
- 项目：stock-tool（A 股监控/选股），目标真实盈利；当前阶段 Beta 4 附近。
- 规则权威：`AGENTS.md`（**267,970 B，v1.8.73**）+ Dispatch-Queue README。

## 2. 规模与健康度（实测）

| 指标 | 数值 | 判断 |
|---|---:|---|
| 总文件 | 9,976 | 大型 vault，检索负担高 |
| `00-Inbox` | 6,409 | 收件箱巨大，噪声/积压明显 |
| `Drafts` | 3,381 | 草稿堆积 |
| `AI-Suggestions` | 1,170 | 递件很多 |
| `Pending-Review` | 176 | 待验收积压 |
| `Dispatch-Queue` | 230（pending 132 / ack 17 / done 80 / 无状态 1） | **超过 README 自定的 100 上限；132 条 pending** |
| 最早 pending | 2026-10-18 | 至少 **近一个月** 未闭环 |
| `AGENTS.md` 备份 | 40 个 | 版本/备份治理不足 |
| `04-Decisions` | 仅 1 个文件（记分卡） | 决策账不集中 |
| `Tasks.md` 最后同步 | 2026-09-21 | 与 11-13 的活跃记录**脱节** |
| Git 工作区 | 大量 M/D 未提交 | “记录即真相”打折 |

**两个具体矛盾**：
- `AGENTS.md` frontmatter：`version: v1.8.73`，但 `rule_version_for_pollers: v1.8.88` ⇒ **规则版本与轮询器版本不一致**。
- README 说队列保持 **<100 文件**（>188 曾让平台 Agent 的 Glob 报错、静默成“无活”），实际 **230**。

## 3. 值得直接吸收的协议

### 3.1 派单状态机与异常

- `pending → acknowledged → done`，验收后另加 `📬 批复`；**`done` ≠ 已验收**。
- `due` + `retries`；催办 3 次未闭环 ⇒ **`dead-letter`**，不再自动催。
- **ack 必须附开工证据**（开工时间 + 中间产物路径），无证据视为未开工；ack 后 2 小时无产物 ⇒ 疑似未执行。
- 队列必须**归档/轮转**（终态单移 `_archive`），否则工具读不动、员工静默“无活”。

### 3.2 TASK / RESULT 契约

TASK 七项：目标、基线、`_Boundary:_`、`_Capability:_`、`_Depends:_`、可复制判据、状态。
- 边界必须覆盖**判据所需的一切产物**（样例/夹具/CI），否则越界是必然；
- 能力最小集；没写清按“只读 + 只跑判据”处理；
- 禁止递归委派：手不得再派手，需要更多人由脑开新单。

RESULT 四项：判据、命令、输出、证据；**输出必须与命令对得上**；手不改状态。
打回分三层：`实现 / 方案 / 方向`，避免让执行方替决策方背锅。

### 3.3 四权分离（最值钱）

碰撞规约 v1：**发起 ≠ 归集 ≠ 裁判 ≠ 签署**；DSH 不签自己的结论。
- 归集/裁判由非作者（脚本或另一 Agent）做；
- 签署由未参与本轮的人做；
- 禁止互看清单（避免相互污染）；
- 唯一输入源 + 6 字段输出契约 + 自检门 + 样本门槛/证伪判据。

这条直接回答“主 Agent 决定如何保证正确”：**不是保证正确，而是保证不同权、不自我签署、可被外部证伪。**

### 3.4 角色/权限

- 只有入口（director/Lead）能委派；
- 评审不带技能、只审不产；
- 目录级读写权限（`02-Agents` 对应 AI 读写，其他只读）；
- 高风险/生产变更由人执行（DSH 自身家目录类操作不外包）。

### 3.5 证据文化

- 亲跑判据、边界检查、入库可核、收尾对账；
- 证据指纹（md5 + 字节 + mtime）；复验要趁窗口期；
- “文件改成功 ≠ 生效”，状态类修复必须等真实触发；
- 员工有证据顶回错误要求是“好苗子”，不是不服从。

## 4. 不能照搬的部分

1. **Markdown 文件队列当运行时**：230 个文件、132 pending，状态靠 frontmatter/regex 解析；规模一大就不可靠。
2. **单体 268KB AGENTS**：模型无法稳定通读，规则漂移/重复/版本不一致；40 个备份说明维护靠人肉。
3. **同一事实多份权威**：README、AGENTS、skill、config、Tasks.md 多处重复；Tasks.md 已过期。
4. **决策账分散**：`04-Decisions` 几乎空，决策散在项目 knowledge 与单里。
5. **无机器可读 schema**：派单/回执字段靠约定；只有碰撞 lint 是机器门。
6. **无 lease/worktree**：多 Agent 同库写没有隔离（我们另一份审计已指出）。

## 5. 对 Bandi / Agent Hub 的改造建议

### 5.1 Task Kernel 直接映射

```
pending        → queued
acknowledged   → claimed（必须带 ack 证据）
running        → running
（done 自报）   → review（待验收）
验收通过        → verified / done
催办 3 次失败   → dead_letter
```

字段：`due_at`、`retries`、`max_retries`、`ack_evidence`、`boundary`、`capabilities`、`depends_on`、`artifact_hash`、`verified_by`、`signed_by`。

### 5.2 四权分离做成权限模型

- `requested_by` / `executed_by` / `verified_by` / `signed_by`；
- 高风险任务：**四者不得同一 Agent**；至少 `executed_by != verified_by`；
- Verifier **只读**，不能修生产代码；
- “签署”是独立事件，不是 `done` 的同义词。

### 5.3 队列与存储

- 不用 Markdown 文件队列；用 SQLite/JSONL **追加式事件账** + 索引；
- 状态字段只由服务端写；Agent 只提交事件；
- 归档/保留策略：终态 30 天转冷存，队列上限硬约束；
- schema 在写入时校验（Task/Result/Decision）。

### 5.4 规则治理

- 把 268KB AGENTS 拆成**领域规则包**（派单/验收/权限/生产安全/记忆），按需加载；
- 单一版本源 + 变更日志 + 机器校验（版本号、引用存在性）；
- 备份只保留 N 份并自动清理；禁止同目录堆 40 个 `.bak`。

### 5.5 看板

- 列：`排队 / 执行 / 等我拍板 / 待验收 / 死信 / 已完成`；
- 卡片显示：ack 证据、due、retries、verifier、artifact hash；
- 132 pending 这种积压要变成**告警**，不是静态列表。

## 6. 一句话

**这个 vault 证明了两件事：**
① 文件化记忆 + 派单 + 验收 + 四权分离在真实项目里**能跑**；
② 但**规模、版本、状态、存储**不工程化，最终会变成 132 条 pending、268KB 规则和一堆过期快照。
**Bandi 要吸收它的协议灵魂，不要复制它的文件泥潭。**
