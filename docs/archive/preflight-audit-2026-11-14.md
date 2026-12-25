# 真跑前审计与优化方案

基线：`0170a96`；866+ tests（最近全量 868 passed / 4 skipped）；控制台 `18086`、M1 `18085`、gateway 在跑。

## 一、全链路运行节点

```text
飞书消息
  → Gateway 去重(event_id+message_id) / 建 Dispatch
  → chain.run_dispatch_guarded → M1 run
  → 审批（人工）→ M1 running
  → Console job（可选绑定 task_id）
  → _job_workspace：worktree + repo lease + Context Pack
  → Agent adapter（claude/kimi/codex/hermes/opencode）
  → worker 子进程（cwd=worktree）
  → Job 终态 → lease release → MergeQueue enqueue
  → Task 事件 / Result Envelope / context_delta
  → Memory candidate
  → 验收/签署（四权）→ MergeQueue merge
  → Task done / memory consolidate / projects close
```

对应入口：`v2/touch/gateway.py`、`v2/chain.py`、`v2/console/server.py`、`v2/console/jobs.py`、`v2/console/agent_adapters.py`、`v2/memory/store.py`、`v2/console/tasks.py`。

## 二、P0：真跑前必须处理

| # | 问题 | 证据 | 建议 |
|---|---|---|---|
| P0-1 | **无效 `task_id` 被静默忽略**：dispatch 带一个不存在的任务，仍能跑，Context Pack 退化成仓库 Brief | `server.py:1000` 只 `get_task`，`None` 不报错 | `_serve_dispatch` 前置校验 task 存在且非终态；无效 ⇒ 400 |
| P0-2 | **Claude/Kimi 适配器是只读的**：它们不能改文件，`agent:claude-code` 做代码任务会“看起来跑了但不写” | `executors_adapters.py:155` deny `Write/Edit/NotebookEdit/Bash`；Kimi 也是 advisor | 明确 `write=False`；代码任务只派 Codex/OpenCode/worker，或另建受控写权限 profile |
| P0-3 | **Codex 写模式没有真跑过**：`--sandbox workspace-write` 可能仍要审批/失败 | `agent_adapters.py:170` | 先在一个一次性 git repo 跑 `codex exec` 最小命令，验证退出码、文件改动、耗时 |
| P0-4 | **worktree 成功不回收**：只在准备失败/lease 失败时 remove；成功 job 等合并，若人不合并会累积 | `server.py:992/1024` 两处都是失败路径 | 增加成功合并后/超期 worktree 回收；至少 doctor 报告数量与磁盘 |
| P0-5 | **`run-now` 只是写 `nextRunAt`**：不等于立即执行，调度器不取就不会跑 | `schedules.py:482` | UI/API 文案明确“请求下一轮”；真跑前用测试 cron 验证 DSH 轮询是否取 |
| P0-6 | **没有记忆/任务账备份与恢复演练**：SQLite WAL、tasks.jsonl、jobs.jsonl 都是单点 | `memory/store.py:614`、`var/console/*.jsonl` | 真跑前做一次快照/恢复演练；至少复制到独立目录并校验行数/hash |
| P0-7 | **记忆 Brief 可能被注入/泄密**：active 记忆会进所有 Agent prompt；候选晋升后可影响未来任务 | `store.brief()` 直接拼 body | 晋升前人工审阅；禁止把密钥/客户隐私写进记忆；Brief 做长度/敏感词检查 |
| P0-8 | **任务账 append 锁不是事务**：跨进程只保护单次写，read-modify-write 仍有竞态 | `tasks.py:42` 的 append 锁 | 真跑前限定单写者（只通过 console API 写），不要多进程同时改同一任务 |

## 三、P1：首轮前最好处理

1. **AgentCard 与实际 adapter 不一致**：Cursor 卡写“CLI 已装、未登录”，adapter 现在是 unsupported；应统一状态，避免 UI 骗人。
2. **MCP 没有真实客户端验收**：`scripts/memory_mcp.py` 只测 handler；真跑前用实际 Claude/Codex 客户端连一次。
3. **调度编辑 UI 只暴露 schedule/timeout**；后端支持 prompt/priority/retries，前端没给全。
4. **无全局搜索/⌘K**；任务多了找不到。
5. **无跨节点 correlation**：`event_id / run_id / job_id / task_id / context_id / memory_id` 没统一 trace，出问题只能拼日志。
6. **MergeQueue 没有自动合并/冲突人审流程**；冲突会停，真跑前定谁处理。
7. **Feishu 真实消息未验**；gateway 去重逻辑已有（`gateway.py:516`），但没有真实群消息演练。
8. **移动端/无障碍**未做完整验收。

## 四、优化方案（按顺序）

### Phase 0 · 真跑前（不改业务行为）
- 修 P0-1、P0-2/P0-3 的“可写/只读”口径；给 codex 做最小真跑。
- 增加 worktree 数量/磁盘告警，写一个 GC 计划。
- 备份 `var/console/tasks.jsonl`、`jobs.jsonl`、`var/memory/memory.db`，并做一次恢复校验。
- 用**临时 data_dir + 一次性 git 仓库**跑一条假任务，确认 Context Pack、result、memory candidate、SSE 全链。

### Phase 1 · 组件级真跑（不碰生产）
- 飞书测试群发一条：验证去重、建单、M1 run、审批卡。
- 用 Codex 在一次性 repo 做一条只改 README 的任务，验证写文件、测试命令、Result、MergeQueue。
- 用故意失败的测试验证 `test FAIL → fix child → parent waiting`。
- 用两个并发 job 验证 lease、SSE、队列。

### Phase 2 · 小业务真跑
- 选一条低风险、可回滚业务（非生产数据）；手动盯 approval、worktree、merge。
- 记录每一步 event/job/task/memory ID；结束后做复盘。
- 确认成功后再接生产飞书群。

## 五、验收判据（每条要能红）

| 节点 | 阳性 | 阴性/反例 |
|---|---|---|
| dispatch | 有效 task_id → job 带 task 标题 | 无效 task_id → 400，不建 job |
| agent | Codex 改 README → diff 存在 | Claude 写任务 → 必须拒绝/标记只读 |
| lease | 两 job 同 repo 串行 | 第二 job 不抢 lease 跑 |
| task | 完成→验收→签署 | 同权签署被拒 |
| test | FAIL→fix 子任务 | 无失败不建 fix |
| merge | 顺序合并成功 | 冲突 `merge --abort` 停下 |
| memory | result delta→候选→Brief | 未签核候选不进 active Brief |
| scheduler | 编辑后 JSON 更新 | `run-now` 写 nextRunAt，不谎称已执行 |
| SSE | 任务变化收到 state | 断线回落轮询 |

## 六、回滚/停手

1. 停 gateway（只留 console）；
2. 停 job queue，取消排队 job；
3. 保留 worktree/分支，不删除；
4. 恢复 Phase 0 快照的 tasks/jobs/memory；
5. 关闭本轮 M1 run（cancelled）；
6. 写事故/复盘记录，不在旧账上改。

## 七、需要老大拍板（按单条问）

1. **首跑用哪条业务/哪个执行器**：我建议先选低风险测试业务 + Codex（可写），Claude 仅做只读分析。
2. 是否允许向飞书测试群发一条真实消息。
3. 合并策略：首跑是否全手动合并（建议是）。
4. 记忆晋升：是否只由 Lead 签核（建议是）。

## 八、修复进展（本轮）

- P0-1 已修：无效/终态 `task_id` 在 dispatch 前置 404/400。
- P0-2 已修：Claude/Kimi 标只读，代码任务前置 400；test 任务要求只读适配器。
- P0-3 已验参数：Codex `read-only/workspace-write` 用假 CLI 验；真实 Codex 留首跑。
- P0-4 已修：合并成功自动回收 worktree+分支；doctor 报 worktree 数量/体量。
- P0-6 已补：`scripts/backup_state.py` backup/verify/restore + pre-restore。
- P0-7 已补：记忆拒写明显密钥；Brief 跳过旧敏感条目。
- P0-8 已修：`create_task/append_event/set_dependencies` 全程持 `tasks.txn.lock` 事务锁（进程内线程锁 + 跨进程文件锁），并发 append 测试通过。
- 新增非开发业务类型：`report/summary/analysis/research`（见 `docs/business-task-types.md`）。

## 九、我的结论

现在“能跑”，但**不建议直接接生产飞书**。先用临时 data_dir/测试仓库做 Phase 0/1；P0-1/P0-2/P0-3 本轮已收敛（Codex 真实写仍留首跑），首跑会出现“看起来成功但没写/没上下文”的假成功。
