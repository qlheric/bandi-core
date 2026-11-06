# 提案：Agent Run 语义契约 v0.2（M1 run semantics contract）

> **状态（2026-11-06 20:20）**：**v0.2 已发布**，等待至少 2 位独立实现者/维护者的技术回应。
> - 公开仓：https://github.com/qlheric/agent-run-semantics-contract（含契约件 + Python 参考校验器 + CI，CI 已绿）
> - 回应入口：https://github.com/qlheric/agent-run-semantics-contract/issues/1
> - **对外主动征询（v0.2 新增）**：A2A 官方 Discussions 已发 scope 问题 —— https://github.com/a2aproject/A2A/discussions/2429
> - **v0.2 关键变化**：新增「Related work & differences」——正面对比 A2A v1.0.0、MCP Tasks 扩展（`2026-07-28`）、OTel GenAI 语义约定、以及 "ambiguous outcomes" 技术笔记（Oswald/Once，DOI [10.5281/zenodo.22969881](https://doi.org/10.5281/zenodo.22969881)），**承认重叠**并把问题改成「该做 A2A profile / MCP extension，还是独立 schema？」；另加「10 分钟审阅路径」。
> - 同步入口：`scripts/sync_public_contract.ps1`（契约件/校验器单源同步；PROPOSAL.md 为公开仓自有文风，人工维护）
>
> 本文是**内部工作稿**（含内部路径与验收口径）；对外版以公开仓 `PROPOSAL.md` 为准，两者口径必须一致。
> 收到 ≥2 家外部技术回应后，更新本文头部与 README「提案状态」表。

---

## 1. 要解决的问题

多 agent 系统里，"一次 run 的可靠性语义"（状态机、幂等、预算、审计、超时、重试）目前**没有跨语言、跨实现的公共契约**：

- 各框架各自定义 run/step 状态与终止原因，**不能互操作**；
- 同一个副作用在重试/崩溃恢复时**是否重复执行**，取决于实现细节；
- 预算与审计的**单位与口径**不统一（浮点 vs 整数、链式哈希 vs 普通日志）；
- 控制面（调度/审批/门禁）与执行面（agent 运行时）之间**没有可核对的边界**。

本提案给出**一份最小但完整的 run 语义契约**（JSON Schema + 14 个正/负 fixtures + 双语言 conformance 协议），并用两份独立实现验证其可实现性。

## 2. 契约形状（v0.1）

- 一份 run 文档 = `{spec, run, step[]}` + 根级 `x-status-transitions`；`additionalProperties: false` 逐层生效。
- **18 项必进字段**，其中与本提案最相关的：

| 字段 | 口径 |
|---|---|
| `run.status` | 9 态：`created / running / waiting_approval / paused / degraded / succeeded / failed / cancelled / outcome_unknown` |
| 状态转移表 | **唯一权威 = `status-transitions.json`**（9 状态 + 每条合法边；schema 只定形状，fixtures 的 `x-status-transitions` 只是样例） |
| `run.budget.max_cost_usd` | **整数 micro-USD**，禁浮点；扣费两段：`reserve → settle`，重试**不二次预扣**、差额退回 |
| `step.attempt` / `run.policy.max_attempts` | 第几次尝试 / 重试上限 |
| `step.idempotency_scope` | `run_id/step_id/tool` 形式的幂等范围（可 null） |
| `run.termination.reason` | `completed / tool_error / budget_exhausted / deadline_exceeded / approval_denied / cancelled_by_caller / degraded_circuit_break` |
| `run.audit[]` | append-only 哈希链：`hash = sha256(seq|ts|type|run_id|step_id|attempt|canonical(payload)|prev_hash)`，首条 `prev_hash` = 64 个 0 |
| `run.tools[]` | 按 `policy.capability_tier`（`read/write/destructive`）过滤后下发的工具目录 |
| `outcome_unknown` | 副作用可能已发生：**禁止自动重试**，恢复时先查幂等存储再决定 |

- **canonical JSON** 规范：键按码位序、数组保序、null 键剔除、NFC 归一化、UTF-8 不转义、浮点一律拒绝（exit 2）。

## 3. 双端一致性（conformance）

- Python 侧校验器（`tools/contract_check.py`）与 Java 侧独立实现（`java/control-plane`）对**同一组 fixture**分别校验：
  - 全部 `valid/` 通过、全部 `invalid/` 拒绝，且**拒绝路径与退出码逐字节一致**；
  - canonical JSON 与 `sha256` **逐字节相同**（14 个 fixture）。
- 退出码纪律：`mvn exec:java` 会折叠退出码（≥1 → 1），**退出码敏感的对拍必须直连 JVM 形态**（已写进 CONFORMANCE.md）。

## 4. 参考实现（可用于评估可实现性）

| 实现 | 语言 | 覆盖 | 测试 |
|---|---|---|---|
| M1 控制面（`G:\Agentwork_mvp\m1-agent-run-control-plane`） | Java 21 / JDK 25 | run 创建/幂等落盘/预算账本/可注入时钟/HTTP/审计哈希链+MCP 策略代理+降级执行器/故障注入+启动对账 | **182** |
| V2 翻译层（`G:\Agentwork_v2`） | Python 3.14 | dispatch⇄run 映射、真 HTTP 客户端、事件链（真起 headless worker）、审批 ask/card、治理（总开关/墙钟/死人开关/usage 5 字段/打回率）、八步交付门禁、两级 verify/touchstone | **364** |

关键行为都有**阴性对照**：篡改审计链必须被 `verify()` 检出；`outcome_unknown` 绝不自动重试；降级态拒写但放读；坏目录/坏日志 fail-loud。

## 5. 请求外部回应的 5 个具体问题

1. **状态转移边的唯一权威该放哪？** 我们放在独立文件 `status-transitions.json`（schema 只定形状）。你们更倾向 schema 内联常量、独立文件，还是"从实现代码导出"？
2. **`outcome_unknown` 的重试决策归谁？** 控制面（有账本）还是执行面（有工具上下文）？我们的选择是控制面查账本、执行面只报事实；是否有反例？
3. **审计链的跨语言互操作**：canonical JSON 的细节（NFC/键序/浮点禁入）是否足以让别人独立实现？是否应直接采用 JCS（RFC 8785）？
4. **18 项必进字段是否过多/过少？** 特别是 `step.idempotency_scope` 与工具级幂等键模板的关系，以及 step 级审批（`approval`）是否该有更标准的形状。
5. **是否已有等价契约/实现？** 如果你们的框架/协议已经解决了其中大部分问题，请指出对应标准（如 MCP、A2A、OTel GenAI 语义约定、CloudEvents 等）与差异——我们愿意改为兼容，而不是另造一套。

## 6. 本提案**不**主张什么

- 不主张一个新的 agent 框架、编排引擎或 trace/eval 平台；
- 不主张"我们是第一个"；相反，**如果已有标准，请直接指出**；
- 不主张 schema 已冻结：v0.1 的已知缺口（见 §7）欢迎作为回应提出。

## 7. 已知缺口与未验项（诚实清单）

1. 「16 个主流 harness 未提供 agent-step 级可靠性语义」的依据是 **README grep**，未逐个读源码，可能存在已实现但未宣传的先例。
2. 「JVM 侧无治理层」依据是三个 Java 仓库的 README 能力表，未验证是否有未文档化的运行时模块。
3. Spring Boot 对 Java 25 的支持矩阵、Lombok/Byte Buddy 兼容性未核（实现里按"不用 Lombok + target 21"规避）。
4. OTel GenAI 语义约定在 2026-11 的成熟度未核（按"自定义扩展属性、不塞 `gen_ai.*`"处理）。
5. `status-transitions.json` 与 fixtures 里的样例表**尚不一致**（样例仅示例、非权威），是否要强制对齐待回应。
6. 预算的 `cost` 采集目前**只记 token**（无价格源时 `cost_micro_usd=null`，不造数）；价格快照的标准化未定。

## 8. 回应方式

- 在本仓 **GitHub Discussions**（推荐）或 Issue 留言，标题带 `[run-semantics]`；
- 或指出标准/实现（附链接），我们会按兼容性评估并公开记录采纳/不采纳理由；
- 我们承诺：**每条外部回应都会在 README「提案状态」里列名并写清采纳/分歧**，不改写、不隐藏。
