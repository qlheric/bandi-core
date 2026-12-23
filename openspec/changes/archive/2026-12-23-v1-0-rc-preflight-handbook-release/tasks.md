# Tasks: v1.0.0-rc 交付预检引擎、私有化运维总册与全仓 RC 契约收口

- [x] 1. 实现 `v2/fde/preflight.py`（8 项确定性交付与私有化上线预检，支持 `strict_privatization` 与 `allowed_engagements` 隔离）
- [x] 2. 接线 `GET /api/fde/system/preflight`（`fde_routes_operations.py`）、`scripts/fde.py preflight` 与 `openspec/contracts/fde-api-v1.0.schema.json`
- [x] 3. 升级 `fde-ui`（`TeamGovernancePanel.tsx` 一键交付预检展示）并编写私有化部署/灾备/回滚总册 `docs/fde-privatization-operations-handbook.md`
- [x] 4. 编写 `tests/unit/test_fde_v10_rc_preflight_and_readiness.py`，验证 `fde-ui` & `fde-portal` 双构建，并跑通全仓 `tests/unit/`、7/7 Chrome E2E、隔离 PG16 Docker 反事实冒烟与全套门禁
- [x] 5. 更新 `docs/requirements-map.json`、`docs/signoff.json`、`docs/release-v1.0.0-rc.md`，归档 OpenSpec 并封版打标 `v1.0.0-rc`
