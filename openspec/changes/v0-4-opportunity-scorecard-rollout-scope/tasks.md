# Tasks: v0.4 数据机会地图、七维记分卡与运营复盘、四段灰度晋级与项目级权限隔离

- [x] 1. 实现 `v2/fde/data_opportunity.py`（D-029 Data Opportunity Map，跨进程锁 + L3 fail-closed + 评估派生）
- [x] 2. 实现 `v2/fde/value_operate.py`（D-035/D-033/D-037 七维记分卡 + E0-E4 + Goodhart 护栏 + Adoption + Operate 30/60/90 天复盘账本）
- [x] 3. 扩展 `v2/fde/poc_shadow.py`（D-046 四段渐进灰度晋级防跳段与高风险不可逆动作禁自动 Full Cutover）
- [x] 4. 扩展 `v2/fde/team_auth.py` 与 `v2/console/fde_routes.py`（D-012 操作员 Engagement 级数据范围硬隔离，跨项目 403 + 列表过滤）
- [x] 5. 接入 `v2/fde/api.py`、`v2/console/fde_routes.py` 与 `scripts/fde.py` 统一读写接口与 CLI
- [x] 6. 在 `fde-ui` 新增 `V04DeliveryPanels.tsx` 与操作员 `engagement_scopes` 配置，完成 `fde-ui`/`fde-portal` 生产构建
- [x] 7. 补齐 `tests/unit/test_fde_v04_opportunity_scorecard_rollout_scope.py`、更新 `docs/requirements-map.json`，跑通全部单测、真浏览器 E2E 与制度/契约/需求覆盖门禁
