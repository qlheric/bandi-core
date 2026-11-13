# 调研补丁：Agent 协作协议的新发现（2026-11-14）

> 老大问得对：闭门造车会漏掉标准与本机踩过的坑。这一轮重点查了 **A2A 任务模型、worktree 编排、HITL 恢复、验证失效**，结论是：
> **我们的大方向对，但任务状态、Task/Artifact 字段、worktree 合并、等待恢复四处要修。**

## 1. A2A v1.0：任务状态机是标准件，不该自己发明

来源：[A2A v1.0 Builder's Guide](https://aaif.io/blog/a2a-v1-0-a-builder-s-guide-part-1-discovery-tasks-and-clients)、[A2A 协议速查](https://a2a-protocol.org/latest/llms-full.txt)

A2A 的 Task 有 **9 个状态**：
- 活跃：`SUBMITTED`、`WORKING`
- 中断：`INPUT_REQUIRED`、`AUTH_REQUIRED`
- 终态：`COMPLETED`、`FAILED`、`CANCELED`、`REJECTED`
- 零值：`UNSPECIFIED`

规则：
- 终态后再发消息 ⇒ `UnsupportedOperationError`；取消终态 ⇒ `TaskNotCancelableError`；
- 每次状态变化发 `TaskStatusUpdateEvent`；客户端可轮询 / SSE / webhook；
- `SendMessage` **默认阻塞**到终态或中断态；长任务必须显式异步/流式，否则网关超时；
- Task 包含 `id / contextId / state / history / artifacts`；Artifact 是产物，Message 是输入；
- `contextId` 用于跨任务保持同一上下文。

**对我们的修正**：
- 我们的 `todo/doing/human/review/verified/done/blocked/dead_letter` 是内部态，必须补一层 **A2A 映射**：

| Bandi 内部 | A2A |
|---|---|
| todo | SUBMITTED |
| doing | WORKING |
| human / review | INPUT_REQUIRED |
| auth_required（新增） | AUTH_REQUIRED |
| done | COMPLETED |
| blocked / dead_letter | FAILED |
| cancelled | CANCELED |
| rejected（新增：执行方拒单） | REJECTED |

- `review/verified` 是 Bandi 内部治理态，A2A 不表达；对 A2A 客户端仍报 `WORKING/INPUT_REQUIRED`。
- Task 必须补 `context_id / artifacts / history`；我们的 `events` 可映射 history，但缺 artifact 对象。
- 不要为本机去实现 A2A 的 gRPC/JSONRPC/HTTP 三种绑定；**先采用它的数据模型与状态语义**，将来要对接再包适配层。

## 2. Worktree 编排：SwarmGit 验证了 T2 的做法

来源：[SwarmGit](https://pypi.org/project/swarmgit/)

它解决的就是“多个 coding agent 同库互相覆盖”：
- 每个 agent 一个 `git worktree` + 永久绑定的分支（`swarm/agent-N`）；
- **agent 永远不执行 `git checkout`**，主仓始终在 main；
- AgentMonitor 监视完成；**MergeCoordinator 顺序合并**；冲突策略 `ask / auto / ...`；
- 有 `status / peek / diff / merge / clean` 生命周期命令；
- 前置 `swarm doctor` 检查 git/agent 可用性。

**对我们的修正（T2）**：
- T2 不只是“建 worktree”，还要有 **merge queue**：完成后进入 `ready_to_merge`，由 DSH/合并器顺序合入，冲突必须显式停下问人；
- worktree 目录、分支、base sha、owner task 必须写进 Task；
- 清理策略：合并/放弃后回收，不长期堆积；
- 需要 `doctor` 式预检：git worktree 可用、磁盘、agent CLI 可用。

## 3. OpenAI Agents SDK：handoff / guardrail / session / tracing 是四个独立概念

来源：[OpenAI Agents SDK 文档](https://openai.github.io/openai-agents-python/)

它的原语：
- Agent、**handoff**（把控制权交给另一个 Agent）、**guardrail**（输入/输出校验）、**session**（跨轮状态）、**tracing**（可观测）。

**对我们的修正**：
- 我们的“子任务”要区分 **handoff（控制权转移）** 与 **delegation（派子任务，父仍负责）**；
- 主 Agent 不应把“测试”直接 handoff 掉责任，而是 **delegate 子任务**，父任务保持 `waiting_dependency`；
- guardrail 应该独立于 prompt，落到 schema/权限/验收门；
- tracing 对应我们的 Task Event + 证据；不能只有最终结果。

## 4. Human-in-the-loop：中断必须可恢复，恢复必须幂等

来源：[LangGraph Human-in-the-loop](https://docs.langchain.com/oss/python/langchain/frontend/human-in-the-loop)、[LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)

关键事实：
- `interrupt()` 抛异常暂停，运行时保存 state；恢复时 **节点从开头重新执行**（不是从 interrupt 那一行继续）；
- 所以 interrupt 前的副作用必须幂等/可重放；恢复要带 checkpoint。

**对我们的修正**：
- 我们的 `needs_human`/审批恢复不能简单“继续跑”；必须：
  1. 暂停前把状态、工作区、artifact、已执行步骤写进 Task Event；
  2. 恢复时先核对幂等键/已执行步骤，避免重复副作用；
  3. 长任务用 checkpoint，不从零重跑。

## 5. 验证失效：MAST 与 Agent-as-Judge 的警告

来源：[MAST: Why Do Multi-Agent LLM Systems Fail?](https://arxiv.org/abs/2503.13657)、[Agent-as-a-Judge survey](https://arxiv.org/abs/2601.05111)、[verifier finding](https://export.arxiv.org/pdf/2610.04829)

- MAST 把多 Agent 失败大量归到 **“没有验证/验证不完整/验证错误”**；
- LLM-as-judge 有位置、长度、自我增强偏差；**自评/自证不可靠**；
- 有研究提出 fail-closed 错误路径 + 多模型 critic/unanimity。

**对我们的修正（T1/T3）**：
- 四权分离不够，还要 **fail-closed**：
  - 没有 verifier ⇒ 任务**不得**进入 `done`；
  - verifier 输出必须是 `PASS / FAIL / UNKNOWN` 三态，**UNKNOWN 不允许放行**；
  - 高风险任务用 **多模型/多评审**，不一致 ⇒ 升级给人；
- 生产者不能自评；同模型自评不算独立验证；
- 验证器只能读冻结 artifact（commit sha + hash），不能读“最新工作区”。

## 6. 修正后的 T2/T3 设计

### T2（worktree + lease + 锁）
1. `TaskWorkspace`：`task_id/base_sha/branch/worktree_path/owner`；
2. `RepoLease`：TTL/心跳/抢占；拿不到 ⇒ `queued_waiting_lease`；
3. `MergeQueue`：`ready_to_merge → merging → merged/conflict`；冲突停下问人；
4. `tasks.jsonl` 跨进程锁；
5. `doctor` 预检。

### T3（任务图 + 测试交接）
- Task 增加 `context_id / parent_id / depends_on / artifacts[] / history[]`；
- 开发交 `commit + hash + test evidence`；
- QA 读冻结 artifact，输出 `PASS/FAIL/UNKNOWN` + 命令/输出；
- 失败开 `fix` 子任务；`UNKNOWN` 升级；
- 父任务 `waiting_dependency` 不计“进行中”。

## 7. 不采纳/暂缓

- 不实现 A2A 的三种传输绑定（gRPC/JSONRPC/HTTP）——本机先借数据模型；
- 不把 SwarmGit 直接装进来（它的 LLM 拆任务不是我们的治理模型）；借 worktree/merge 设计；
- 不采用“LLM 自评即通过”；验证必须独立 + fail-closed。

## 8. 结论

**要联网调研，而且这轮确实发现了要改的四处：**
① 任务状态应对齐 A2A 语义；② Task 要补 context/artifact/history；③ worktree 必须有顺序 merge queue；④ 等待恢复要 checkpoint + 幂等，验证要 fail-closed。
这些会写进 T1.5（A2A 兼容字段）与 T2/T3，不改变“先隔离、再并行、后接 Agent”的顺序。
