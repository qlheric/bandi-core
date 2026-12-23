# Release v0.9.0 — 多项目经营驾驶舱 + Operate 自动回归巡检调度 + 模板复用与人审升格闭环

- **日期**：2026-12-23
- **分支 / 基线**：`master`（承接 `v0.8.0` `869914c`）
- **定位**：在 `v0.8.0` 单项目执行闭环之上，补齐 FDE 团队规模化并行交付、上线后长期 Operate 巡检与跨客户产品化沉淀的三块经营与自动化闭环。

## 1. 核心交付内容

### 1.1 多项目经营驾驶舱（D-011 / D-012 / D-035 / D-043）
- 新增 `v2/fde/portfolio.py` 与 `GET /api/fde/portfolio`、`scripts/fde.py portfolio`：
  - 跨授权 Engagement 汇总阶段分布（`phase0`–`phase4`）、密级分布（`L1`–`L3`）、真实度阶梯分布（诚实统计 `l3_real_acceptance_count=0`）、三段交付门禁就绪率（`client_approved`/`release_ready`/`operate_ready`）及 7 类核心风险计数；
  - 输出确定性按 `P0 > P1 > P2` 排序的 `attention_queue` 行动队列；
  - 严格遵守 `engagement_scopes` 权限隔离（不泄露越权项目的存在、ID 或客户名），单项目数据损坏 fail-isolated 记入 `corrupt_engagements` 不拖垮全局。
- 升级 `fde-ui/src/views/ListView.tsx`：升级右侧 `PORTFOLIO TELEMETRY` 经营总览、优先行动队列直达跳转与“批量回归巡检”入口。

### 1.2 Operate 自动回归巡检与脱敏告警调度（D-028 / D-037 / D-041）
- 新增 `v2/fde/operate_patrol.py`、`GET/POST /api/fde/engagements/{eid}/patrol*`、`POST /api/fde/portfolio/patrol`（仅 `fde_lead`/`tenant_admin`）、CLI `patrol-config`/`patrol-run`/`patrol-portfolio`：
  - 巡检工作区 `workspace_subdir` 严格囚禁在 `engagement_dir` 内（拦截 `..`、盘符与绝对路径）；
  - 每次巡检复用 `v2/fde/eval_evidence.py` 产生不可变 `EvalRun` + 磁盘字节 64 位 `artifact_sha256` 并追加至 `patrol-runs.jsonl`；
  - 同步联动 `value_operate` 30/60/90d 复盘漂移与紧急 CR 复盘逾期判定，检出异常时通过 `v2/portal/notifier.py` fail-open 推送纯脱敏元数据告警（绝不外发客户名或文件内容）；
  - `fde_api.engagement_detail` 暴露 `patrol_summary`，`fde-ui/src/views/EvidenceView.tsx` 新增 `OPERATE PATROL` 面板。

### 1.3 模板不可变版本演进与人审单步升格闭环（D-048 / D-049）
- 新增 `v2/fde/template_lifecycle.py`、`/api/fde/catalog-lifecycle/{reuse,feedback,promote}`（与只读 `/api/fde/templates` 严格解耦）、CLI `template-reuse`/`template-feedback`/`template-promote`：
  - 所有复用记账、产品回流与等级升格强制递增 SemVer 并派生不可变新版本（绝不覆写既有版本）；
  - `customer_ref` 强制脱敏校验（拒绝邮箱、手机号与空白），且复用记账校验目标 `engagement_id` 范围权限；
  - `promote` 仅限 `fde_lead`/`tenant_admin`，强制单步升格（`pattern → accelerator → certified_solution`）、强制通过 `template_catalog.evaluate_template` 契约硬门且强制独立复核人禁自审（`self_review_forbidden`）。
- 新增 `fde-ui/src/components/TemplateLifecyclePanel.tsx` 挂载于管理台 `TeamGovernancePanel.tsx`（保留 `AdminView.tsx` 原只读 `TEMPLATES` 面板与 3 块 `section.panel` 结构完全不变）。

### 1.4 路由收敛与 v0.9 契约升级
- 新增 `v2/console/fde_routes_operations.py` 承接 v0.9 路由分发，`v2/console/fde_routes.py` 保持 988 行（`< 1000`）且严守 `handle_fde_write` 不含 `"templates"` 的静态隔离契约；
- 升级 SDD 机器可执行契约至 `openspec/contracts/fde-api-v0.9.schema.json`（含 `patrol_summary` 必填与元素级约束）。

## 2. 实跑验证证据

- **单元与红队对抗测试**：`uv run pytest ...` **291 passed**（涵盖 `test_fde_v09_portfolio_patrol_template_lifecycle.py`、`test_fde_v08_execution_routing_eval.py`、`test_fde_contract_schema_compliance.py` 及全部 v0.5–v0.7 / Template / Console / Policy 回归）。
- **真 Chrome 端到端测试**：`uv run pytest tests/e2e/ -q` **7 passed**（24.13s，0 非预期网络错误日志）。
- **前端生产构建**：`fde-ui` `tsc --noEmit && vite build` 0 错误（41 modules，774ms）。
- **契约 / 制度 / 需求门禁**：
  - `scripts/check_contract_drift.py`：48/48 一致；
  - `scripts/touchstone.py`：命中 0 处；
  - `scripts/verify.py --level policy`：5/5 通过；
  - `scripts/dev_gate.py --only requirements`：GREEN（exit 0）。

## 3. 诚实边界与下一阶段方向

- 坚持不拿真实客户业务进行试点：`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0` 口径保持完全诚实。
- 至此路线图 `v0.8.0`（执行闭环）与 `v0.9.0`（经营/巡检/模板演进闭环）均已封版，下一阶段即可进入 **`v1.0.0-rc`（全仓收口 + 私有化交付手册与一键预检 CLI + 双跨族最终安全与架构总审）**。
