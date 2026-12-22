# Tasks: v0.6 五岗位 AI 员工路由与晋级 + 多表 JOIN 与反事实 EXPLAIN 索引顾问

- [x] 1. 实现 `v2/fde/agent_routing.py`（D-022/D-024 五岗位、`AgentCard` 状态机评测硬门、L2/L3 本地红线与跨模型家族评审硬门）
- [x] 2. 升级 `v2/fde/pg_readonly_intake.py` 与 `v2/fde/index_advisor.py` 支持多表 JOIN 别名下推与驱动/被驱动内表扫描证据
- [x] 3. 实现 `v2/fde/counterfactual_pg.py`（隔离沙箱反事实 `EXPLAIN` 量化对比引擎，诚实标注 `l3_acceptance=false`）与真机 Docker 脚本 `scripts/smoke_v06_counterfactual_pg_docker.py`
- [x] 4. 接入 `v2/console/fde_routes.py`、`scripts/fde.py` 与前端 `fde-ui/src/components/AgentRoutingPanel.tsx`
- [x] 5. 补齐 `tests/unit/test_fde_v06_agent_routing_and_counterfactual.py`、更新 `docs/requirements-map.json`
- [x] 6. 实跑前端构建、真机隔离 PG16 反事实联调、全部单测、7/7 真 Chrome E2E 与全套门禁，归档 OpenSpec 并封版 `v0.6.0`
