# Tasks: v1.7.0

- [x] 1. 在 `v2/fde/local_executor.py` 实现囚禁只读多步工具循环 `run_local_readonly_tool_loop` 与 `make_local_worker` 兼容接入，新增 CLI `fde local-tool-run`
- [x] 2. 在 `v2/fde/index_advisor.py` 实现 `pg_stat_statements` CSV/JSON 脱敏分析、写放大与存储上限权衡排序，新增 CLI `fde index-stat-analyze`
- [x] 3. 在 `v2/fde/sla_triage_accelerator.py` 实现 Nginx/Envoy/KV/JSONL 日志流自动去 PII 解析与 `analyze_sla_log_streams`，扩展 CLI `fde sla-triage`
- [x] 4. 升级 `v2/portal/notifier.py` 支持飞书/企微/钉钉/通用脱敏 Webhook、SSRF 防护与 `notify_ops_alert`
- [x] 5. 编写 `tests/unit/test_fde_v17_local_tools_accelerators_alerts.py` 覆盖正反例与 CLI 集成
- [x] 6. 更新 `deploy/.env.example`、运维手册、`docs/release-v1.7.0.md`、`docs/requirements-map.json`、`docs/signoff.json`、`README.md`、`docs/README.md` 与 `docs/showcase/index.html`
- [x] 7. 执行全仓单测、E2E、自举/压测/PG16 冒烟与全套契约/制度/需求门禁，归档 OpenSpec 并本地封版 `v1.7.0`
