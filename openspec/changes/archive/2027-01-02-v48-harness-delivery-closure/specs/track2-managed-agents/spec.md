## ADDED Requirements

### Requirement: Live Incremental Event Flushing and Cooperative Cancellation for Track-2 Runs
轨道 2 异步启动（`run_sync=false`）SHALL 同步预分配 `session_id` 并落盘初始 `running` 会话头立即返回 `202 {"session", "events"}` 供前端即时挂接 SSE；运行期 `execute_managed_cli` MUST 支持节流实时事件刷盘（工具调用或每 `0.6s` 增量落盘）并轮询会话取消标记，一旦感知 `cancel_requested=true` MUST 立即调用进程树强杀终止子进程树并将终态落为 `cancelled`（`retryable=false`）。

#### Scenario: Async Track-2 session returns session header immediately and flushes live events before exit
- **WHEN** 客户端以 `run_sync=false` 启动轨道 2 引擎并挂接 `GET .../harness/sessions/{sid}/stream`
- **THEN** `POST .../harness/sessions` MUST 立即返回 HTTP `202` 与完整 `session.session_id`，且在子进程尚未退出前即经 `BlobStore` SHA-256 校验（`verify`）向 SSE 推送增量工具与文本事件

#### Scenario: Cancelling a running Track-2 session terminates its process tree promptly
- **WHEN** 客户端对正在运行的轨道 2 会话调用 `POST .../harness/sessions/{sid}/cancel`
- **THEN** 调度器 MUST 在协作检查周期内强杀整棵外部进程树，并将终态落盘为 `phase="cancelled"` 与 `turn_end_reason.kind="cancelled"`
