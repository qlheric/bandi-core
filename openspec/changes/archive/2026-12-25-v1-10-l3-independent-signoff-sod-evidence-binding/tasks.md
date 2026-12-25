# Tasks: L3 独立复核签认入口

- [x] 1. 在 `v2/fde/change_quota_realism.py` 实现 `record_l3_acceptance` 与强化 `_check_real_l3_acceptance`（双轨 `db_replay`/`domain_replay`、证据哈希绑定、三方 SoD、事件链镜像与原子回滚、读时反向对账）
- [x] 2. 在 `v2/console/fde_routes_delivery.py`、`v2/console/fde_routes.py`、`v2/console/fde_routes_common.py` 与 `scripts/fde_cli/core_cmds.py` 接线 `POST /api/fde/engagements/{eid}/l3-acceptance` 与 CLI `fde l3-accept`
- [x] 3. 扩展 `v2/fde/airgap_ops.py:verify_and_restore_drill` 校验 `l3-acceptance.json` 完整性与反篡改
- [x] 4. 编写 `tests/unit/test_fde_v110_l3_independent_signoff.py` 覆盖正例（`db_replay` + `domain_replay`）、防自审/假哈希/未锁 ARD/证据作废撤回/磁盘篡改/事件回滚/HTTP scope 与 Portal 隔离/CLI 与备份演练
- [x] 5. 运行定向及全仓关键回归与全部 6 项硬门禁，校验并归档 OpenSpec
