# 班底双产线（native / orca）

## 规则

- **native（原链路）**：任务 `agent` 为空或 `agent:<id>|<model>`；走控制台 `/api/dispatch` → 控制台 job/M1/DSH。默认建单走这条。
- **orca（可选执行层）**：任务 `agent` 以 `orca:` 开头；走 `/api/tasks/{id}/orca`，在 Orca 新建可见 chat worktree。
- **任务级选择**：建单时在「交给谁」选择；重试沿原 `agent` 前缀，不自动改线。
- **不自动跨线回退**：Orca 失败不会静默改走 native，native 失败也不会自动丢给 Orca。跨线必须人工新建/明确改派，避免同一副作用执行两次。
- 两条线的状态都回写同一任务账；M1 仍是 run 状态唯一真源。

## 可见性

- `GET /api/lanes`：只读摘要（两条线任务数、活跃数、native 活跃 job）。
- 任务详情返回 `lane`；看板卡片带 `production_line`；控制台顶部显示「产线 native/orca」。
- `GET /api/orca/active`：Orca 活跃 worker（5 秒快照，避免看板轮询 N+1）。

## 为什么不全走 Orca

Orca 是执行/监控层，不是任务真源；它带来可见 worktree 和独立 agent，但也多了：
- 一个外部进程/工作区生命周期；
- 独立的超时、并发、证据语义；
- 跨线自动回退会带来重复副作用。

所以保留 native 作为默认生产线，Orca 作为需要可见 worktree 或特定 agent 时的可选产线。

## 失败语义

- native job 失败/超时：`failed`/`timeout`，`STATUS_TIMEOUT` 不自动 fallback；等人工处理。
- Orca worker 失败/超时：任务账写 `failed` 或 `needs_human`；不会自动转 native。
- 两条线都必须带证据（命令/测试/工作区状态）才可 PASS 回写。
