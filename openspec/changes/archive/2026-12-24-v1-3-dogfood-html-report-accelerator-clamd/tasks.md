# Tasks: v1.3.0 Internal Shadow Dogfooding, Offline HTML Handover Report, Second Readonly Accelerator & clamd Daemon Acceleration

- [x] 1. OpenSpec 变更建档并通过 `openspec validate --strict` 校验
- [x] 2. 升级 Portal 扫描器支持 `clamdscan --fdpass` 模式（`v2/portal/scanner.py`）与纯标准库 `clamd` `zINSTREAM` 守护进程直连协议（`v2/portal/clamd_scanner.py`）并接入 `v2/portal/http_api.py`
- [x] 3. 落地单文件离线 HTML 客户交付/验收报告引擎（`v2/fde/handover_report.py`）、只读 HTTP 端点、CLI `handover-report` 与 `fde-ui` 一键导出入口
- [x] 4. 落地第二个只读诊断加速器引擎与模板种子（`v2/fde/sla_triage_accelerator.py` + CLI `sla-triage` / `template-seed-builtins`）
- [x] 5. 落地零外部客户数据的内部 Shadow Dogfooding 全链路自举引擎（`v2/fde/shadow_dogfood.py` + `scripts/smoke_v13_internal_dogfood.py` + CLI `dogfood-run`）
- [x] 6. 补齐 `tests/unit/test_fde_v13_dogfood_report_accelerator_clamd.py` 全面单测与负例红队测试，执行实跑自举烟雾、全量回归、Chrome E2E、PG16 Docker 烟雾与全套门禁
- [x] 7. 同步文档（`docs/release-v1.3.0.md`、`docs/fde-scanner-adapter.md`、`docs/fde-privatization-operations-handbook.md`、`deploy/.env.example`、`docs/requirements-map.json`、`docs/signoff.json`、`README.md`、`docs/README.md`），归档 OpenSpec 并本地封板 `v1.3.0`
