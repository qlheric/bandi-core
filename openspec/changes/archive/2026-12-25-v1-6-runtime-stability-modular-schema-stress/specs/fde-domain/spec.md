## ADDED Requirements

### Requirement: 有界并发 HTTP 运行时与优雅排空关停（v1.6.0）
Console 与 Portal HTTP 服务 MUST 运行于有界工作线程池并配置 socket 请求超时，支持优雅排空（draining）关停，避免无界线程耗尽与滚动发布中断在途写操作。

#### Scenario: 排空态摘流与在途请求平滑完成
- **WHEN** 服务调用 `begin_drain()` 或收到 `SIGTERM` 信号
- **THEN** `/readyz` 与 `/portal/readyz` MUST 立即返回 HTTP `503`（`status="draining"`、`ready=false`），`/metrics` 暴露脱敏低基数 `bandi_http_draining 1` 与 `bandi_http_inflight_requests`，且 `wait_for_drain()` MUST 等待在途请求结束或超时后再安全关闭。

### Requirement: 三方 Schema 契约一致性守卫与 100 项目并发/R4 压测基线（v1.6.0）
仓库 MUST 提供离线零依赖脚本确定性校验 `fde-api-v1.0.schema.json`、双前端 `types.ts` 与后端真实返回结构的一致性，并提供 100 项目规模、跨线程并发锁序与 R4 执行中断恢复的自动化压测脚本。

#### Scenario: Schema 三方漂移自动拦截与 100 项目并发零损坏
- **WHEN** 运行 `scripts/check_fde_schema_sync.py` 与 `scripts/stress_v16_concurrency_recovery.py`
- **THEN** Schema 守卫在一致时退出码为 `0`、漂移时返回 `2`；压测套件在 100 项目规模下 D-031 SQLite 索引与文件真源对账一致、多线程并发事件写入与 Portal 发布零死锁且哈希链验真通过、执行中断记录严格遵循 R4 标 `outcome_unknown` 不重复执行。
