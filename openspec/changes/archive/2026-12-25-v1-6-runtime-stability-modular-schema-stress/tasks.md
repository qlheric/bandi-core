# Tasks: v1.6.0 Bounded ThreadPool HTTP Runtime, Graceful Drain, Portal HTTP Modularization, Schema Sync Guard & 100-Engagement Concurrency/R4 Stress Suite

- [x] 1. 建档 `v1.6.0` OpenSpec 变更并通过 `openspec validate --strict` 校验
- [x] 2. 落地 `v2/console/http_runtime.py`（有界线程池、socket 超时、优雅排空与信号钩子），接入 `v2/console/server.py`、`v2/console/observability.py` 与 `scripts/console.py`
- [x] 3. 抽离 `v2/portal/http_support.py` 瘦身 `v2/portal/http_api.py`（保持全量静态卫生与接口兼容）
- [x] 4. 落地 `scripts/check_fde_schema_sync.py`（Schema × 前端 TS × 后端实跑三方一致守卫）与 `scripts/stress_v16_concurrency_recovery.py`（100 项目规模 + 并发锁序 + R4 中断恢复压测）
- [x] 5. 补齐 `tests/unit/test_fde_v16_runtime_modular_schema_stress.py`、同步 `docs/release-v1.6.0.md`/`deploy/.env.example`/`README.md`/`docs/README.md`/`docs/requirements-map.json`/`docs/signoff.json`，全量验证并归档封板 `v1.6.0`
