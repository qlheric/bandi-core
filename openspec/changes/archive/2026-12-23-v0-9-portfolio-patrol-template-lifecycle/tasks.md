# Tasks: v0.9.0 多项目经营驾驶舱 + 自动回归巡检调度 + 模板复用与人审升格闭环

- [x] 1. 实现 `v2/fde/operate_patrol.py`（工作区囚禁配置、单项目与全授权组合自动回归巡检、脱敏告警桥接与 `patrol_summary` 只读投影）
- [x] 2. 实现 `v2/fde/portfolio.py`（遵循 `engagement_scopes` 隔离与单项目损坏容错的多项目经营驾驶舱与 `attention_queue`）
- [x] 3. 实现 `v2/fde/template_lifecycle.py`（不可变新版本脱敏复用记账、产品回流挂接与单步契约门禁+独立复核人审升格）
- [x] 4. 新增 `v2/console/fde_routes_operations.py` 并接线至 `fde_routes.py`、`fde_api.py`、`scripts/fde.py` 与 `openspec/contracts/fde-api-v0.9.schema.json`
- [x] 5. 升级 `fde-ui`（`ListView` 多项目经营驾驶舱与行动队列、`EvidenceView` 自动回归巡检面板、`TeamGovernancePanel` 模板生命周期面板）并验证生产构建
- [x] 6. 编写全面单测与安全红队对抗测试、跑通全量回归与 7/7 Chrome E2E 及制度/需求/契约门禁、归档 OpenSpec 并封版 `v0.9.0`
