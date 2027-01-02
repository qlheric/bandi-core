## ADDED Requirements

### Requirement: Single Persistent Worker Dispatch Queue and Deduplicated AC Execution
`bandi-core` 内核 SHALL 移除 `v2/fde/http_app.py` 中未纳入 64 域 `PERSISTENT_STATE_REGISTRY` 的内存 `_dispatch_jobs` / `_dispatch_pool`，所有异步派发收口至已登记持久化 `worker_job` 队列；同时统一 `v2/fde/ac_worker.py` 与 `v2/fde/worker_spi.py` 执行入口并抽离 `v2/fde/patch_tdrl_adapter.py`，释放核心文件行数预算。

#### Scenario: Async FDE dispatch uses persistent registered queue rather than in-memory ghost pool
- **WHEN** 客户端触发内部异步 AC 派发并轮询任务状态
- **THEN** 任务状态 MUST 经由已登记持久化 `worker_job` 队列读写，不依赖进程内未登记 `_dispatch_jobs` 字典

### Requirement: Readonly Host and Local Completion Parameter Correctness
`v2/fde/mcp_readonly_host.py` 的 `readonly_docling_parse` 工具与 `v2/fde/local_executor.py` 的 `run_local_chat_completion` SHALL 正确传递绑定参数，不得出现未定义变量运行时崩溃或静默丢弃 `max_tokens` 与 `force_final_synthesis` 参数。

#### Scenario: MCP readonly docling parse and local chat max_tokens execute without runtime defect
- **WHEN** 调用 `run_readonly_tool(..., "readonly_docling_parse", ...)` 或携带 `max_tokens=512, force_final_synthesis=True` 调用 `run_local_chat_completion`
- **THEN** `readonly_docling_parse` MUST 正确传入 `eng.engagement_id` 而不抛 `NameError`，且 `run_local_chat_completion` 发出的请求载荷 MUST 正确包含 `max_tokens=512` 与最终收口指令

### Requirement: Frozen Conformance Package Import Boundary and Harness Constitutional Gate
`scripts/verify.py` 与 `scripts/audit_legacy_retirement.py` SHALL 保留 `tests/conformance/` 12/12 依赖的历史契约参考包（`v2/{approval,domain,gate,governance,memory,scheduler,worker}`），同时硬性禁止 `v2/fde`、`v2/harness` 与 `v2/portal` 新增任何对其导入，并预置 `v2/harness/` 宪法限高门禁（`<= 1,500` 行、`<= 6` 原语、零凭据透传）。

#### Scenario: Frozen conformance packages stay intact for conformance suite while blocked from new runtime imports
- **WHEN** 运行 `pytest tests/conformance -q` 与 `scripts/verify.py`
- **THEN** `tests/conformance/` 12/12 契约一致性测试 MUST 全部通过；若在 `v2/fde/` 或 `v2/harness/` 新增导入 `v2.approval` 等冻结参考包，`scripts/verify.py` MUST fail-closed 报错
