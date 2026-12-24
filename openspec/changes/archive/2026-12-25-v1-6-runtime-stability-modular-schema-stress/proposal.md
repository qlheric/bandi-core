# Proposal: v1.6.0 Bounded ThreadPool HTTP Runtime, Graceful Drain, Portal HTTP Modularization, Schema Sync Guard & 100-Engagement Concurrency/R4 Stress Suite

## Why
1. `v2/console/server.py` 目前使用标准库无界 `ThreadingHTTPServer`，缺少最大并发线程上限、socket 读写超时防慢连接耗尽，以及 K8s 滚动发布/容器关停时的 `SIGTERM` 优雅排空（先让 `/readyz` 与 `/portal/readyz` 返回 503 摘流，再等在途请求与写锁安全退出）；
2. `v2/portal/http_api.py`（1,115 行）与 `v2/console/server.py`（3,233 行）仍偏大，适合将 HTTP 运行时底座与 Portal 底层协议/静态服务支撑拆离，降低耦合；
3. 后端 Python 响应、`openspec/contracts/fde-api-v1.0.schema.json` 与 `fde-ui`/`fde-portal` TypeScript 接口三处仍靠人工对齐，缺乏自动化确定性漂移守卫；
4. 缺少 100 项目规模、并发锁竞争与故障中断 R4 恢复的自动化压测基准。

## What Changes
1. **有界并发 HTTP 运行时与优雅排空（`v2/console/http_runtime.py` + `server.py` + `observability.py` + `scripts/console.py`）**：
   - 纯标准库 `ThreadPoolExecutor` 有界工作池（`BANDI_HTTP_MAX_WORKERS`，默认 32，支持 `BANDI_HTTP_REQUEST_TIMEOUT_S` socket 超时防 Slowloris）；
   - `begin_drain()` / `wait_for_drain()` / `shutdown_gracefully()`：排空期间 `/readyz` 与 `/portal/readyz` 立即返回 `503 draining`，`/metrics` 暴露脱敏低基数 `bandi_http_inflight_requests`、`bandi_http_draining`、`bandi_http_max_workers`；`scripts/console.py` 注册 `SIGTERM` 优雅关停；
   - `server.py` 保持 `ConsoleHTTPServer` 与 `make_server` 100% 向后兼容。
2. **Portal HTTP 层模块化瘦身（`v2/portal/http_support.py` + `v2/portal/http_api.py`）**：
   - 将响应/Cookie/JSON body 解析与静态资源防穿越服务抽至 `v2/portal/http_support.py`，使 `v2/portal/http_api.py` 降至 `< 950` 行，完整保持 `PORTAL_DIST`/`UPLOAD_SCANNER`/`_scanner` 兼容与静态卫生边界。
3. **三方 Schema 契约一致守卫（`scripts/check_fde_schema_sync.py`）**：
   - 确定性校验 `fde-api-v1.0.schema.json`、前端 `types.ts` 与实跑后端返回结构的一致性（退出码 0 绿 / 2 漂移）。
4. **100 项目规模、并发锁与 R4 恢复压测套件（`scripts/stress_v16_concurrency_recovery.py`）**：
   - 验证 100 Engagement 规模下 D-031 SQLite 索引与文件真源 100% 对账一致、并发事件/Portal 锁序零死锁且哈希链完好、以及执行中断 R4 恢复不二次重复执行。

## Non-Goals
- 不引入第三方 Web 服务器（保持纯 Python 3.12 标准库零膨胀）；
- 不改动 `vendor/**` 冻结契约与 R1–R6 红线；不碰真实客户数据。
