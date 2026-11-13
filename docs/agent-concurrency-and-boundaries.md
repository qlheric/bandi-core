# 多 Agent 同库协作：冲突、边界、失败与等待（现状 + 目标协议）

> 2026-11-14 · 回答老大的问题：按现在的设计，多个 Agent 同时操作同一个库会不会冲突？边界和失败等待有没有机制？
> 结论先写：**会冲突；现有机制只覆盖“串行/超时/审批”，不覆盖“同库并行写”。**

## 1. 结论

| 问题 | 现状 |
|---|---|
| 同库并行写会不会冲突 | **会**。多个 Agent 的 `cwd` 都是同一个 repo 根；只有配置目录隔离，没有工作区/文件锁。 |
| 控制台内部并发 | **不会**。JobRunner 单后台线程 + FIFO，队列最多 20，同一时刻只跑 1 条。 |
| 飞书/控制台/M1 之间并发 | **可能并发**。飞书回调与 M1 外部 run 没有全局单飞；多个入口可同时改同一个库。 |
| 任务账会不会写坏 | **有风险**。`tasks.jsonl` 是跨进程追加，没有跨进程锁；看板 GET 同步也会写。 |
| 失败处理 | 有：超时 360s、路由回退最多 2 次、重启遗留标 failed；**没有**通用重试/死信/自动恢复。 |
| 等待机制 | 有：审批卡、Task `needs_human`、M1 `waiting_approval`；**没有**“释放工作区/零成本挂起”的进程级机制。 |
| 边界管理 | 有：token 闸、执行器白名单、只读 Agent、临时配置目录；**没有** per-task 工作区、路径白名单、lease。 |

## 2. 当前真实机制（代码为证）

### 2.1 控制台派活是串行的

- `v2/console/jobs.py:129` `MAX_QUEUE=20`；
- `v2/console/jobs.py:197` `DEFAULT_TIMEOUT_S=360`；
- `v2/console/jobs.py:538` 内存锁只保护队列/流水追加；
- 单后台线程 FIFO ⇒ **同进程内**同一时刻只有 1 条 job 在跑。

### 2.2 但 Agent 的工作目录是同一个库

- `v2/console/server.py:853` 构造 worker 时 `cwd=Path(self.repo_root)`；
- `v2/console/executors_adapters.py:515` / `654` Claude/Kimi 的 `workdir` 也是传入的同一路径；
- 隔离的只是 **配置文件**（Claude 临时 `CLAUDE_CONFIG_DIR`、Kimi 临时只读 agent、只读工具集），**不是文件系统**。

⇒ 两个 Agent（或同一 Agent 两条 run）同时写同一个文件，会出现：
- 后写覆盖先写；
- 读到半写状态；
- 测试/构建互相踩；
- git 工作区出现混合改动，无法判断哪条业务产生的。

### 2.3 多个入口没有全局单飞

- `v2/touch/ws.py:296` 飞书回调直接调 `gateway.handle_message(msg)`；
- M1 外部 run 可独立创建；
- 控制台 job 只约束自己进程内的队列；
- 三者之间**没有跨进程的 repo lease**。

### 2.4 任务账是跨进程追加，没有跨进程锁

- `v2/console/tasks.py:118` `_append()` 直接 open append；
- 飞书网关、控制台写操作、看板 GET 的 `run_sync` 都会写同一个 `tasks.jsonl`；
- 同进程内没有锁，跨进程更没有 ⇒ 并发写可能交错，幂等键检查也可能 race。

## 3. 边界/失败/等待：现状矩阵

| 场景 | 有没有机制 | 缺什么 |
|---|---|---|
| 两个任务改同一文件 | 无 | per-task 工作区 + 文件/目录 lease |
| 任务 A 在跑，任务 B 要改同一库 | 只有队列（同进程） | 跨进程 lease、等待队列、可视化“谁占着库” |
| Agent 写了不该写的路径 | 只有工具权限 | 允许路径清单 + 事后 diff 检查 |
| Agent 失败 | 有 status=failed / error | 通用重试策略、死信、自动升级飞书 |
| Agent 超时 | 360s 看门狗 | 分阶段超时、心跳、卡住检测 |
| Agent 等人审批 | 审批卡 + needs_human | 释放工作区/挂起进程、零成本等待、超时升级 |
| 服务重启 | 遗留 queued 标 failed | 恢复/续跑策略（当前刻意不自动重跑） |
| 两个 Agent 产出冲突 | 无 | DSH 统一 review/merge，禁止直接写主分支 |

## 4. 目标协议（建议）

### 4.1 每任务一个工作区（最重要）

- 每个 Task 从基线 commit 建 **git worktree**：
  `var/workspaces/<task_id>/`，分支 `task/<task_id>`；
- Agent 的 `cwd` 指向自己的 worktree，**不允许直接写主工作区**；
- 产出 = 分支 + commit + diff + 测试证据；
- 合并由 DSH/Review 阶段统一做（八步门 + L2），冲突在合并时显式解决，而不是在运行中互相覆盖。

### 4.2 仓库租约（lease）而不是全局锁死

- `repo:<repo_id>` lease：`owner_task_id / acquired_at / expires_at / heartbeat_at / scope(paths)`；
- 任务开跑前必须拿到 lease；拿不到 ⇒ `queued_waiting_lease`，看板显示“等库空闲”；
- 心跳续租；超时未续 ⇒ 可回收（stale lease）；
- 可选路径级 lease（`path:src/...`）允许读多写一；
- lease 记录进 Task/Event，看板/飞书都能看到“谁占着、占多久”。

### 4.3 任务状态机（失败与等待）

```text
queued
  → leased
  → running
  → waiting_human（审批/选择/缺信息）
  → review（DSH 审查）
  → done / failed / cancelled
```

- 每次转换写 Task Event；
- `waiting_human`：**释放 CPU/进程**，保留 worktree 与上下文；人回答后 resume；
- 失败：按阶段重试（最多 N 次，指数退避），超过 ⇒ dead_letter + 飞书告警；
- 超时：分阶段（执行/审查/合并）而非一个 360s；
- 重启：`running` 任务标 `outcome_unknown`，按 lease 恢复或人工确认，**不静默重跑**。

### 4.4 边界契约

- Task 声明 `allowed_paths` / `readonly_paths` / `required_capabilities`；
- Agent 启动前注入工作区路径与能力清单；
- 运行后检查 diff：越界写 ⇒ 任务失败并保留证据；
- 敏感文件/凭据不进 worktree，不读全局配置；
- 两个 Agent 的写入通过分支隔离，合并前必须 review。

### 4.5 任务账的并发安全

- `tasks.jsonl` 加**跨进程文件锁**（Windows `msvcrt.locking` / 文件锁封装），或改 SQLite WAL；
- 写事件走“读最新 → 幂等检查 → 追加”临界区；
- 看板 GET 的 `run_sync` 改为后台同步器（或显式 `POST /api/tasks/sync`），**GET 不写账**；
- 网关/控制台/看板共用同一个 tasks store。

## 5. 实施顺序

**P0（先做，解决最痛的冲突）**
1. Task worktree + `cwd` 注入；
2. repo lease（单库单写，先不做路径级）；
3. 看板显示“等库空闲/谁占着”；
4. tasks 文件跨进程锁。

**P1（失败/等待）**
5. Task 状态机 + 心跳 + 阶段超时；
6. waiting_human 挂起/恢复；
7. 重试/dead-letter/飞书告警。

**P2（边界/合并）**
8. allowed_paths diff 检查；
9. DSH 统一 review/merge；
10. 路径级 lease、并发读写优化。

## 6. 验收判据（必须能红）

- 并发两条任务改同一文件 ⇒ 第二条在 `queued_waiting_lease`，不会同时写；
- lease 过期 ⇒ 可回收，且原任务收到 `outcome_unknown`；
- 故意越界写 ⇒ 任务失败 + diff 证据；
- 网关/控制台同时写 tasks.jsonl 100 次 ⇒ 无坏行、无丢事件；
- 等待审批 30 分钟 ⇒ 进程/CPU 不占，恢复后继续原工作区；
- 合并冲突 ⇒ DSH review 阶段显式报冲突，不静默覆盖。

## 7. 现状一句话

**我们现在有“串行执行 + 超时 + 审批 + 审计”，但没有“同库并行写隔离”和“租约等待”。**
在接 Claude Code / Hermes / 多入口并行之前，P0 必须先做，否则越并行越容易互相踩。
