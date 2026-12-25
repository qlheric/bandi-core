## 1. L0 / L1 历史包袱清理与文档收口
- [x] 1.1 移除 `console/tauri/` 与 `scripts/repair_duplicate_run_tasks.py`（0 代码/测试引用）
- [x] 1.2 清理本地未追踪杂目录（`Client Portal/`、`doc/`、`*review-receipts/`、`.pytest_tmp_report/`）
- [x] 1.3 归档 17 份根级 `docs/2026-11-*` 历史流水文档至 `docs/archive/`
- [x] 1.4 建立单一 `CHANGELOG.md` 并同步更新 `README.md`、`docs/README.md` 与 `docs/desktop-shortcut.md`

## 2. 零旧依赖独立 `fde_server` 运行时
- [x] 2.1 新增 `v2/fde/http_app.py`（`FdeApp` / `FdeHandler` / `make_fde_server`），严守零旧控制台/Orca/飞书/M1 导入
- [x] 2.2 新增 `scripts/fde_server.py` CLI 入口（支持 `--portal-only`、`--host`、`--port`、`--data-dir`、`--no-open`、`SIGTERM` 优雅排空与实例锁）
- [x] 2.3 升级 `deploy/Dockerfile`（入口切 `scripts/fde_server.py` 并去除非必需 `lark-oapi`）及桌面双启动器 `scripts/bandi_fde_open.vbs` / `scripts/bandi_portal_open.vbs`

## 3. 合规包 L3 诚实联动与测试门禁
- [x] 3.1 `v2/fde/handover_bundle.py` 接入 `verify_l3_acceptance_file` 实时联动并在 `verify_compliance_pack` 中加固 `l3_acceptance=True` 防伪验真
- [x] 3.2 新增 `tests/unit/test_fde_v111_slimming_and_standalone_server.py` 覆盖零旧依赖、全链路 HTTP、合规包 L3 联动/防篡改与文档防漂移
- [x] 3.3 全量回归测试、`verify.py --level policy`、6 项门禁与 OpenSpec `--strict` 校验并归档
