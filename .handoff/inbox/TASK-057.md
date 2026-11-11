# TASK-057（V2；T20a）· 派活排队（FIFO，替代 409 busy）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-11 14:10 脑验收：连派 3 条位次 1/2/3 串行完成（2/4/6）；全量 1087+4skip；浏览器回归过） |
| _Boundary:_ | 改：`v2\console\jobs.py`、`v2\console\server.py`、`v2\console\index.html`；测试 `tests\unit\test_console_jobs.py`、`test_console_server.py`；`.handoff\outbox\RESULT-057.md` |
| _Depends:_ | 2D 派活（TASK-056 已上线） |
| 依据 | 老大 2026-11-11 要求"派活排队"；设计见 `docs/executor-routing-v0.1.md` §四 |

## 1. 目标

把"同一时刻只允许 1 条、忙就 409"改成 **FIFO 队列**：提交即入队（`queued`），后台单线程顺序执行；队列满才拒绝。

## 2. 行为

- 队列：内存 `deque` + 持久化在 `jobs.jsonl`（状态字段：`queued/running/ok/failed/timeout`）；
- 并发：仍为 **1**（顺序执行，不并发跑 worker，避免额度/进程互踩）；
- 队列上限：**20**（含 running）；满 ⇒ 429 `queue_full`（这是"拒绝"，不是静默丢）；
- 提交：`POST /api/dispatch` 成功 ⇒ **202** `{job_id, status:"queued", position:N}`；
- 轮询：`GET /api/jobs` 每条带 `position`（queued 的序号，1 起；running/结束的为 0/null）；
- 取消（可选）：`POST /api/jobs/{id}/cancel` 只允许取消 `queued` 的 job（token + 审计）；
- 队列顺序：FIFO；不实现优先级（下一单再说）；
- 服务重启：`queued` 的 job 不自动重跑（避免重启风暴）——启动时把遗留 `queued` 标 `failed(queue_lost_on_restart)` 并写审计，**不静默丢**。

## 3. 前端

- 派活卡片：提交后显示「已入队，第 N 位」；最近派活列表显示 `queued（第N位）`/`running`/`ok`/`failed`；
- 队列满时按钮报 429 文案；
- 取消按钮仅 queued 可见（可选实现，没做也行，但要在回执里说明）。

## 4. 判据（贴真实输出）

1. 连续提交 3 条 ⇒ 全部 202，`position=1,2,3`；实际按序执行（job 完成顺序 = 提交顺序）。
2. 队列满（21 条）⇒ 第 21 条 429，前 20 不丢。
3. 服务重启：遗留 `queued` 变 `failed(queue_lost_on_restart)`，审计有记录。
4. 无 token ⇒ 401；`hand:*` ⇒ 400（保持）。
5. 全量 `pytest tests -q` 全绿（基线 1068+4skip）；新增测试 ≥12 条。

## 5. 纪律
只改队列语义，不改执行器；不 commit/push/改 TASK 状态；回执贴排队顺序与重启行为证据。
