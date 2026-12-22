# Change Proposal: v0.4 数据机会地图、七维记分卡与运营复盘、四段灰度晋级与项目级权限隔离

## Why

在 `v0.3.0` 完成多 FDE 角色鉴权、POC/ShadowRun 硬门与真机双容器隔离验证后，对照《班底 FDE 产品决策台账（D-001～D-049）》，FDE 端到端交付操作系统仍缺四块核心拼图：
1. **进场考古与需求前置（D-029）**：缺 ARD 之前的结构化 `Data Opportunity Map`（数据机会地图），无法系统性盘点客户数据源质量、密级、访问路径与阻塞项。
2. **七维验收、Adoption 成熟度与 30/60/90 天 Operate 复盘（D-035 / D-033 / D-037）**：缺 Go-Live 前后分层验收（Hard Gate / Scorecard / Post-Launch Review）、E0–E4 证据等级、Goodhart 防刷分护栏，以及上线后监控/回归/漂移/SLA 底线校验。
3. **四段渐进灰度晋级硬门（D-046）**：`poc_shadow.py` 已实现 `shadow` 硬门，但尚缺 `sandbox_replay → shadow → canary (1%→5%→25%) → full_cutover` 的防跳段校验与「高风险不可逆动作禁止自动 Full Cutover」红线。
4. **Engagement 级数据范围硬隔离（D-012 闭环）**：多 FDE 命名操作员目前仅按角色鉴权，尚不能把特定 `fde`/`reviewer` 限定在授权客户项目（`engagement_scopes`）内，存在跨客户只读/写入越界风险。

## What Changes

- 新增 `v2/fde/data_opportunity.py`（D-029）：文件优先 `<engagement_dir>/data-opportunity-map.json`、跨进程锁、数据密级默认 L3 fail-closed、`evaluate_data_opportunity` 派生评估（含 `ready_for_ard`、最高密级、按 `opportunity_score * quality_score` 排序的 top opportunities 与损坏 fail-closed）。
- 新增 `v2/fde/value_operate.py`（D-035 / D-033 / D-037）：文件优先 `<engagement_dir>/scorecard.json`（7 维 + E0–E4 + 三类门 + ≥1 条 Goodhart 护栏 + Adoption `assisted`/`supervised`/`autonomous` 计划 + Operate 监控/回归/漂移/SLA/回滚配置）与 append-only `<engagement_dir>/post-launch-reviews.jsonl`（30d/60d/90d 复盘账本）；派生 `operate_readiness` 与分层汇总。
- 扩展 `v2/fde/poc_shadow.py`（D-046）：支持完整 4 段 `sandbox_replay` / `shadow` / `canary`（`canary_pct` 1..25） / `full_cutover`，防跳段晋级（`canary` 须先过 `shadow`，`full_cutover` 须先过 `canary`），并在 `high_risk_irreversible=True` 时硬阻断 `full_cutover`（`irreversible_full_cutover_forbidden`），保持 100% 向后兼容。
- 扩展 `v2/fde/team_auth.py` 与 `v2/console/fde_routes.py`（D-012）：`Operator` 新增可选 `engagement_scopes`（空列表 = 全范围兼容旧逻辑；非空列表 = 仅可访问白名单 Engagement，跨项目 GET/POST 一律 403 `engagement_scope_forbidden`，列表接口自动按范围过滤）。
- 接入 `v2/fde/api.py`（`engagement_detail` 附带 `data_opportunity`、`value_operate`、`rollout`）、`v2/console/fde_routes.py` 新增路由、`scripts/fde.py` 新增子命令，并在 `fde-ui` 落地 `V04DeliveryPanels.tsx` 与 `TeamGovernancePanel.tsx` scope 配置。

## Impact

- 后端新增：`v2/fde/data_opportunity.py`、`v2/fde/value_operate.py`
- 后端修改：`v2/fde/poc_shadow.py`、`v2/fde/team_auth.py`、`v2/fde/api.py`、`v2/console/fde_routes.py`、`scripts/fde.py`
- 前端新增/修改：`fde-ui/src/components/V04DeliveryPanels.tsx`、`fde-ui/src/components/TeamGovernancePanel.tsx`、`fde-ui/src/views/OverviewView.tsx`、`fde-ui/src/api.ts`、`fde-ui/src/types.ts`
- 文档与测试：`tests/unit/test_fde_v04_opportunity_scorecard_rollout_scope.py`、`docs/requirements-map.json`
- 红线保证：不触碰 `vendor/**`、`l3_acceptance` 保持 `false`、无新增未白名单 R2 关键词。
