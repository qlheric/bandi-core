# 班底 goal-loop 模板（P2 设计，复用现有链路）

目标：让长目标有“起草 → 固定测试 → 独立审查 → 修正 → 复审 → 验收”的闭环，但**不新增第二个 run 状态机**。M1 仍是 run 真相，任务账只记业务进度。

## 怎么做

1. 建父任务：`task_type=general`，标题写目标，`acceptance` 写可验收标准。
2. 建子任务并设依赖：
   - `draft`（todo）→ `test`（依赖 draft）→ `review`（依赖 test）→ `fix`（依赖 review）→ `retest`（依赖 fix）→ `accept`（依赖 retest）。
   - 每步用 `depends_on`，父任务进入 `waiting_dependency`；不要自动跨线。
3. 每步都必须交回执：`record_result`（PASS/FAIL/UNKNOWN）+ 真实命令/产物；失败进入 blocked，不自动重跑。
4. 复审由独立 Agent 或人执行，不能和执行者同人（四权分离）；通过后父任务 `verified`，再由 lead `signed` 收尾。
5. 最多 4 次执行角色调用；耗尽或阻塞就停在 `blocked`，明确写原因，不假装完成。

## 前端呈现

任务抽屉已显示 `为什么 / 下一步 / 证据` 三段；goal-loop 父任务只需把六步依赖展示出来，不新增页面。

## 不做什么

- 不复制对标项目的本地 code runner/验收器；班底已有 M1、tasks、门禁、Orca。
- 不新增“goal”状态；用现有 `todo/doing/review/verified/blocked`。
- 不做自动跨线回退；Orca 只在显式 `orca:*` 时走。
