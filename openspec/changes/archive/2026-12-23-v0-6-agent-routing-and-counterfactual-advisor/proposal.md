# Change Proposal: v0.6 五岗位 AI 员工能力包路由与晋级引擎（D-022/D-024）+ 多表 JOIN 与隔离反事实 EXPLAIN 索引顾问深化（D-026/D-028）

## Why

在 `v0.5.0` 完成企业私有化安全基础设施与 SDD JSON Schema 契约后，对照《班底 FDE 产品决策台账》仍有两个核心工程深化方向（均不依赖真实客户试点）：
1. **D-022 / D-024 五岗位 AI 员工能力包路由与候选员工晋级**：目前 `v2/console/router.py` 仅维护静态代码/审查路由表，尚未把 D-024 五大 FDE 岗位（`fde_lead` / `discovery_ard` / `builder` / `independent_reviewer` / `ops_handover`）与 D-022 `AgentCard` 生命周期（`candidate → verified → active → degraded → retired`）、按能力与数据分级路由、跨模型家族评审硬红线及评测晋级留痕产品化。
2. **D-026 / D-028 只读索引顾问引擎深化**：目前 `parse_pg_explain_plan` 未把父节点 `Hash Join`/`Merge Join`/`Nested Loop` 的连接条件按 `Alias → Relation Name` 下推到对应扫描表，且尚缺在隔离只读沙箱 PostgreSQL 容器内执行「加索引前后反事实 `EXPLAIN` 计划成本量化对比」的引擎与可复现验证。

## What Changes

- **阶段 1（D-022 / D-024）**：新增 `v2/fde/agent_routing.py`（`AgentCard` 文件优先存储、跨进程锁、五岗位能力包、`candidate → verified → active → degraded → retired` 评测门禁状态机、按能力/数据分级/跨模型家族回避/人工 pin 路由引擎）；接入 HTTP API（`GET/POST /api/fde/agents`、`POST /api/fde/agents/{id}/transition`、`POST /api/fde/agents/route`）、CLI `scripts/fde.py` 与前端 Admin 页 `AgentRoutingPanel.tsx`。
- **阶段 2（D-026 / D-028）**：升级 `v2/fde/pg_readonly_intake.py` `parse_pg_explain_plan` 支持多表 JOIN（`Hash Join`/`Merge Join`/`Nested Loop`）别名归属下推与内外表角色标注；增强 `v2/fde/index_advisor.py` 识别多表 JOIN 内表扫描并输出 `join_inner_scan` 证据；新增 `v2/fde/counterfactual_pg.py`（纯函数反事实 `EXPLAIN` 成本与计划对比器，强制 `source="counterfactual"`、`l3_acceptance=False`、`dba_reviewed=False`）及真机隔离 PG16 Docker 反事实联调脚本 `scripts/smoke_v06_counterfactual_pg_docker.py`（隔离端口 `56433`，严禁 `5432`/`55432`）。
- **阶段 3（整合验证与封版）**：补齐 `tests/unit/test_fde_v06_agent_routing_and_counterfactual.py`、更新 `docs/requirements-map.json`、归档 OpenSpec 同步活规格、封版 `v0.6.0` 里程碑。
