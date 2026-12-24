# Bandi FDE v1.6.0 发布说明

> **发布日期**：2026-12-25 · **基于**：`v1.5.0`（`dc6eee4`）
> **主题**：纯标准库有界线程池 HTTP 运行时与 `SIGTERM` 优雅排空、Portal HTTP 层模块化瘦身、三方 API Schema 契约一致性守卫、100 项目规模与并发锁序/R4 压测基准

---

## 1. 核心变更一览

### 1.1 有界并发 HTTP 运行时与优雅排空（`v2/console/http_runtime.py`）
- 以纯 Python 3.12 标准库 `ThreadPoolExecutor` + `HTTPServer` 实现 `BoundedConsoleHTTPServer`（通过 `ConsoleHTTPServer` 兼容导出），取代原无界 `ThreadingHTTPServer` 每请求开线程模型：
  - `BANDI_HTTP_MAX_WORKERS`（默认 `32`，安全边界 `4..128`）防止突发并发耗尽线程；
  - `BANDI_HTTP_REQUEST_TIMEOUT_S`（默认 `30s`，安全边界 `1..300s`）对客户端 socket 施加读写超时，抵御 Slowloris 慢连接；
  - 优雅排空状态机（`begin_drain()` / `wait_for_drain()` / `shutdown_gracefully()`）与 `SIGTERM`/`SIGINT` 信号接入 `scripts/console.py`：进入排空后 `/readyz` 与 `/portal/readyz` 立即返回 `503 {"status": "draining", "ready": false}` 供 K8s/反代摘流，条件变量等待在途请求安全归零后再退出；
  - `v2/console/observability.py` `/metrics` 新增脱敏低基数运行态指标：`bandi_http_draining`、`bandi_http_inflight_requests`、`bandi_http_max_workers`。

### 1.2 结构深化瘦身
- **`v2/portal/http_api.py`（`1,115 → 871` 行，-244 行）**：将底层协议响应头、Cookie 编解码、严格 Content-Length JSON 读取与静态目录防穿越服务抽离至 `v2/portal/http_support.py`，保持 `PORTAL_DIST` / `UPLOAD_SCANNER` / `_scanner` 全兼容及全部静态卫生边界；
- **`v2/console/server.py`（`3,233 → 3,204` 行）**：将服务器基类与排空运行时下沉至 `v2/console/http_runtime.py`。

### 1.3 三方 API Schema 契约一致性守卫（`scripts/check_fde_schema_sync.py`）
- 零依赖确定性核对三方真源：`openspec/contracts/fde-api-v1.0.schema.json`（23 项 `required` + 核心子对象）× `fde-ui/src/types.ts` / `fde-portal/src/types.ts` × 临时沙箱实跑 `v2/fde/api.py:engagement_detail` 返回键集合；
- 首次上线即捕获并修复 `fde-ui/src/types.ts` `EngagementDetail` 遗漏 `lifecycle_shadow` 的真实契约漂移（现三方 23/23 零漂移，阴性对照漂移检测返回退出码 `2`）。

### 1.4 100 项目规模、并发锁序与 R4 故障恢复压测套件（`scripts/stress_v16_concurrency_recovery.py`）
- **100 项目规模与 D-031 SQLite 索引加速实测**：直读文件真源 `1,093.69 ms` vs D-031 只读索引 **`17.97 ms`**（**提速 60.8 倍**，100/100 逐字段 100% 一致）；
- **6 线程并发事件账写入 + Portal 快照发布 + 邀请签发锁序压测**：30 轮并发操作 `409.68 ms`，0 异常、0 死锁、`events.jsonl` 31 条事件哈希链 100% 完整验真；
- **R4 `outcome_unknown` 恢复守卫实测**：确认映射为 `acknowledged`（绝不自动重试），无外部 `evidence_ref` 试图越权离开 `outcome_unknown` 被 `v2/bridge/replay.py` 精准标红拦下。

---

## 2. 实测验证证据（2026-12-25）

- **`v1.6.0` 新增单测 + Portal/Console/v1.2 回归**（`test_fde_v16_*` + `test_portal_http` + `test_portal_scanner_integration` + `test_fde_v12_*` + `test_console_read_auth`）：**115 passed, 0 failed**；
- **三方 Schema 契约守卫**（`scripts/check_fde_schema_sync.py`）：**OK（23/23 零漂移）** + 阴性对照漂移可红；
- **100 项目规模/并发/R4 压测**（`scripts/stress_v16_concurrency_recovery.py`）：**`passed=true`**（D-031 索引 `17.97ms` vs 直读 `1,093.69ms`，并发 0 错误，哈希链完好）；
- **真机 Chrome E2E**（`uv run pytest tests/e2e/ -q`）：**7 passed, 0 failed** + `fde-ui` 44 modules 0 错误构建；
- **提交后 5 项硬门禁**：`dev_gate` **GREEN**、`verify.py --level policy` **5/5**、`check_contract_drift.py` **48/48**、`touchstone.py` **0 命中**、`check_supply_chain.py` **5/5**；
- **OpenSpec 活规格**：`2026-12-25-v1-6-runtime-stability-modular-schema-stress` 已归档合并至 `openspec/specs/fde-domain/spec.md`。

---

## 3. 诚实边界声明

- 压测全程在独立临时沙箱合成数据下运行，零外部客户数据，继续保持 `l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`。
- 零新增第三方运行依赖（纯 Python 3.12 标准库）。
