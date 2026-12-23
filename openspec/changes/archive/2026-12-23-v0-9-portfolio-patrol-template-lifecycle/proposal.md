# Change Proposal: v0.9.0 多项目经营驾驶舱 + 自动回归巡检调度 + 模板复用与人审升格闭环

## Why

`v0.8.0` 已打通单项目内的能力包挂载、路由真派单与版本化 `EvalRun` 证据链，但当 FDE 团队并行推进多个客户项目并进入长期 Operate 与产品化沉淀阶段时，仍缺三块关键经营与自动化能力：
1. **跨项目经营视图缺失**：当前只有平铺项目列表，无法跨项目聚合阶段、密级、三段 `delivery_gates`、变更配额耗尽、回归告警、紧急复盘逾期与优先行动队列（且需严格遵守 `engagement_scopes` 权限边界）；
2. **Operate 回归巡检未闭环**：`value_operate` 定义了回归集与漂移开关、`eval_evidence` 可执行确定性评测，但缺少可配置、可单项目/批量定时调度的自动回归巡检账本与脱敏告警通道；
3. **模板产品化缺操作闭环**：`template_catalog` / `template_store` 已建立三级不可变模板契约，但缺少受控的脱敏复用记账、回流引用挂接与“必须满足契约门禁 + 仅 lead/admin + 禁自审”的显式人审升格路径。

## What Changes

- 新增 `v2/fde/operate_patrol.py`（D-028/D-037/D-041）：项目级只读确定性回归巡检配置（工作区严格囚禁在项目目录内）、append-only `patrol-runs.jsonl` 账本、单项目与全授权组合巡检执行器、复用 `v2/fde/eval_evidence.py` 与 `v2/portal/notifier.py` 脱敏告警，并在 `fde_api.engagement_detail` 暴露 `patrol_summary`。
- 新增 `v2/fde/portfolio.py`（D-011/D-035/D-043）：严格遵循 `engagement_scopes` 的多项目经营驾驶舱聚合器与确定性优先级 `attention_queue`（单项目损坏 fail-isolated 不拖垮全局）。
- 新增 `v2/fde/template_lifecycle.py`（D-048/D-049）：基于 `template_store` 不可变版本存储，实现脱敏复用记账、回流引用挂接与“单步升格 + 契约硬门 + 独立复核禁自审”的新版本升格闭环（绝不覆写旧版本、绝不自动认证）。
- 新增 `v2/console/fde_routes_operations.py` 挂载新路由（`/api/fde/portfolio*`、`/api/fde/engagements/{eid}/patrol*`、`/api/fde/catalog-lifecycle/*`），保持 `fde_routes.py < 1000` 行且不破坏 `/api/fde/templates` 只读守卫；更新 `scripts/fde.py` CLI、升级契约至 `openspec/contracts/fde-api-v0.9.schema.json`，并升级 `fde-ui`（`ListView` 多项目经营驾驶舱、`EvidenceView` 回归巡检卡片、`TeamGovernancePanel` 模板生命周期卡片）。
