# Tasks: v0.8.0 执行闭环（能力包 + 路由真派单 + 版本化 EvalRun 证据链）

- [x] 1. 实现 `v2/fde/capability_packs.py`（D-023 五岗位能力包、只读边界校验与 SuperBrain 只读指针解析/工作区挂载）
- [x] 2. 为 `v2/fde/agent_routing.py` 补充 `executor_ref` 映射，实现 `v2/fde/dispatch_bridge.py` 并真实接线至 `v2/console/server.py`（`/api/dispatch` 强绑 Draft 拦截、scope 隔离、密级本地隔离 `worker:local-*`、跨家族 SoD 与岗位只读守卫）
- [x] 3. 加固 `v2/eval/runner.py` 路径越界判断并实现 `v2/fde/eval_evidence.py`（版本化不可变 EvalRun、基线回归 diff、失败聚类、SHA-256 验真、自动转内部 Evidence、凭实测 EvalRun 晋级 AgentCard）
- [x] 4. 接入 HTTP API（`capability-packs` / `dispatch-plan` / `eval-runs` / `promote-agent`）、`scripts/fde.py` CLI、`fde_api.engagement_detail` 投影与 `openspec/contracts/fde-api-v0.8.schema.json`
- [x] 5. 更新 `fde-ui`（`AgentRoutingPanel` 展示能力包与凭 EvalRun 晋级；`EvidenceView` 展示版本化 EvalRun 与失败聚类）并验证生产构建
- [x] 6. 编写全量单测与安全负向测试、跑通 7/7 Chrome E2E 与全部制度/需求/契约门禁、归档 OpenSpec 并封版 `v0.8.0`
