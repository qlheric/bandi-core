# 班底 FDE 专属版 v0.6.0 里程碑发布说明

> **里程碑 Tag**：`v0.6.0`（2026-12-23，基于 `v0.5.0` + `v0.6` 阶段 1/2/3 完整交付）
> **定位**：完成 D-022/D-024 五岗位 AI 员工能力包路由与候选评测晋级引擎，并深化 D-026/D-028 只读索引顾问（多表 JOIN 别名下推分析 + 隔离沙箱 PG16 反事实 `EXPLAIN` 量化对比）；全程不依赖真实客户试点，真实 L3 / 独立 DBA 签认仍保持诚实口径 `l3_acceptance=false`。

---

## 1. 自 `v0.5.0` 以来的核心交付

| 阶段 | 模块 / 文件 | 交付内容 |
|---|---|---|
| **阶段 1：五岗位 AI 员工路由与晋级引擎（D-022 / D-024）** | `v2/fde/agent_routing.py`、`v2/console/fde_routes.py`、`scripts/fde.py`、`fde-ui/src/components/AgentRoutingPanel.tsx` | 落地 D-024 五大固定岗位（`fde_lead`/`discovery_ard`/`builder`/`independent_reviewer`/`ops_handover`）与 D-022 `AgentCard` 状态机（`candidate → verified → active → degraded → retired`）；严禁 `candidate` 直跳 `active`（如 `antigravity-candidate` 默认 `candidate` 不自动进生产），晋级 `verified` 须提供 `pass_rate >= 0.85` 评测证据与独立复核人；路由与人工 pin 强制执行 D-007（`L2`/`L3` 严禁云端模型、仅走 `deployment="local"`）与跨模型家族评审硬门（`same_family_review_forbidden`）；全栈接入 API/CLI 与 Admin 页可视化路由试算面板（保住 `section.panel === 3` 守卫）。 |
| **阶段 2：多表 JOIN 下推与隔离反事实 EXPLAIN（D-026 / D-028）** | `v2/fde/pg_readonly_intake.py`、`v2/fde/index_advisor.py`、`v2/fde/counterfactual_pg.py`、`scripts/smoke_v06_counterfactual_pg_docker.py` | 升级 `parse_pg_explain_plan` 按 `Alias → Relation Name` 把父节点 `Hash Join`/`Merge Join`/`Nested Loop` 的连接条件精准下推至目标扫描表 `join_columns` 并标注 `join_role`（`outer`/`inner`）与 `join_strategy`；增强 `index_advisor.analyze_case` 识别多表 JOIN 大表扫描并在证据中输出 `join_strategy`/`join_role`/`join_inner_scan`；新增纯函数反事实对比引擎 `evaluate_counterfactual_delta`（端口红线禁 `5432`/`55432`、强制 `source="counterfactual"`、`l3_acceptance=false`、`dba_reviewed=false`）；在隔离 `postgres:16-alpine` 容器（端口 `56433`）实测两表 JOIN（`customers` 10k × `orders` 150k），自动命中 `orders(customer_id, status, created_at)` 并实证优化器成本从 `3335.9` 降至 `604.51`（**-81.88%**，`Seq Scan → Index Scan`）。 |
| **阶段 3：OpenSpec 同步与全量验证封版** | `openspec/specs/{fde-domain,index-advisor}/spec.md`、`tests/unit/test_fde_v06_agent_routing_and_counterfactual.py` | 归档 `v0-6-agent-routing-and-counterfactual-advisor` 自动合并新增 Requirement 至两份活规格；319 项回归（含 7/7 真 Chrome 浏览器 E2E）与全部契约/凭据/制度/需求门禁全绿。 |

---

## 2. 实测验证基线

| 检查项 | 命令 / 范围 | 实测结果 |
|---|---|---|
| 真机隔离 PG16 多表 JOIN 反事实联调 | `scripts/smoke_v06_counterfactual_pg_docker.py`（端口 `56433`，严禁 `5432`/`55432`） | **PASS**：父节点 `Hash Join` 下推命中 `orders(customer_id, status, created_at)`，反事实总成本 `3335.9 → 604.51`（`-81.88%`），`Seq Scan → Index Scan`，`l3_acceptance=false`、`dba_reviewed=false`，容器 0 残留 |
| 索引顾问全集 + `v0.2-d`～`v0.6` + Schema + UI 守卫 + 全量 Chrome E2E | `pytest` 12 套件 + `tests/e2e` | **PASS**：**319 passed**（含 **7/7** 真 Chrome 浏览器 E2E） |
| 前端生产构建 | `fde-ui` `npm run build` | **PASS**（1.34s，零报错） |
| 契约指纹防漂移 / 凭据扫描 / 制度门禁 / 需求覆盖门 | `check_contract_drift.py` / `touchstone.py` / `verify.py --level policy` / `dev_gate.py --only requirements` | **ALL GREEN**：48/48 一致、0 凭据命中、5/5 制度门通过、变更文件 100% 需求覆盖 |

---

## 3. 诚实已知限制

1. **真实客户 L3 / 独立 DBA 复核未完成**：反事实 `EXPLAIN` 仅在本地隔离沙箱验证优化器成本变化，不替代真实脱敏历史回放与独立 DBA 签认，`l3_acceptance` 与 `dba_reviewed` 恒为 `false`。
2. **建议进入外部独立交叉审查窗口**：`v0.1.0 → v0.6.0` 连续 6 个里程碑均由单一模型家族完成设计与实现；按 D-022 跨家族评审纪律，下一步开展更大版本前，强烈建议引入跨模型家族独立审查（如 Codex / Claude）对安全边界、跨模块耦合与过度工程风险做一次无盲区复核。
