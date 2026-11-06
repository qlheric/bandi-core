# TASK-027（V2；T11e-2）· 执行链接 M1 结案端点：worker 前后 start/finish

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 14:10 脑验收：504 绿；真机探针 status=succeeded/审计三条/usage 透传；4 处旧断言按契约更新已确认；gateway 14:02:54 以新链重连） |
| _Boundary:_ | 改：`v2\bridge\client.py`、`v2\chain.py`、`tests\integration\test_chain_worker.py`、`tests\unit\test_chain_state_calls.py`（新建）、`.handoff\outbox\RESULT-027.md` |
| _Depends:_ | M1 `TASK-026`（`e01c446`）：`POST /runs/{id}/start`、`/finish`，198 测试；脑侧真机探针已过 |
| 依据 | 真机事故：worker 跑完，M1 run 停在 `created`；飞书卡说成功但账本没结案 |

## 1. 目标（一句话）

执行链在 **worker 开始前** `start`、**worker 结束后** `finish`，让 M1 账本与飞书卡一致：`succeeded/completed` 或 `failed/<原因>`。

## 2. 要改什么

### 2.1 `v2/bridge/client.py` 新增两个方法
```python
def start_execution(self, run_id: str) -> dict   # POST /runs/{id}/start ⇒ 快照
def finish_execution(self, run_id: str, *, status: str, reason: str,
                     detail: str | None = None, usage: Mapping | None = None) -> dict
```
- 走既有 `_request`；非 2xx ⇒ `M1ClientError`（带 `http_status` 与 M1 错误码）；
- **不重试**（重试策略在链/调度层；本层只报错）。

### 2.2 `v2/chain.py`（`run_dispatch` 与 `run_dispatch_guarded` 两条路径）
- 在 **worker 之前**：`client.start_execution(run_id)`；
- 在 **worker 之后**：按 worker 结果映射调用 `finish_execution`：
  | worker 结果 | finish |
  |---|---|
  | `success=True`（`reason_kind=="completed"`） | `status="succeeded", reason="completed"` |
  | `reason_kind` 含 `timeout` | `status="failed", reason="deadline_exceeded"` |
  | 其余失败 | `status="failed", reason="tool_error"` |
  | 无 worker（只建 run） | **不 start、不 finish**（行为不变） |
  - `detail` = worker 文本（若有，截断 500 字）；`usage` 若 worker 提供则透传（没有就不传）；
  - **start/finish 失败不许吞掉业务结果**：捕获 ⇒ 记 `fact_log` 一条 `{"stage":"m1_state","ok":false,"error":…,"http_status":…}` + `logger.warning`；worker 结果照常返回；
  - 成功 ⇒ 记一条 `{"stage":"m1_state","ok":true,"final_status":…,"reason":…}`（**可核**）。
- **审批路径**（`resolve_approval` 里 approve 后跑 worker）：resume 已把状态推进到 running ⇒ 只补 `finish`（不再 start）；deny ⇒ 不 finish（M1 已处理）。

### 2.3 测试（≥10 条）
1. 有 worker：调用序列 = `start → worker → finish`（用注入的 fake client 记录顺序）；
2. worker 成功 ⇒ finish(succeeded, completed)；
3. worker 超时 ⇒ finish(failed, deadline_exceeded)；
4. worker 其他失败 ⇒ finish(failed, tool_error)；
5. 无 worker ⇒ **没有** start/finish 调用（回归）；
6. start 抛 M1ClientError ⇒ worker 仍跑、结果照返、事实日志有 `ok:false`；
7. finish 抛错 ⇒ 同上（结果不丢）；
8. 审批 approve 路径 ⇒ 只 finish、不 start（resume 已 running）；
9. 审批 deny ⇒ 不 finish；
10. `detail` 超 500 字被截断（断言长度）。

## 3. 判据
1. `pytest tests -q` 全绿（**484 基线一条不许红**）。
2. 真机（脑侧配合）：飞书发一句 ⇒ 完成后 M1 `GET /runs/{id}` 的 `status=succeeded`、`termination.reason=completed`、审计含 `run_started`+`run_finished`。
3. 契约零改动 `git status --porcelain -- vendor` 空。

## 4. 纪律
先写代码再跑测试；start/finish **不重试**；不打印 secret；不 commit/push/改 TASK 状态；完成后写 `RESULT-027.md`。
