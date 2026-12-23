# Release v0.8.0 — 执行闭环（D-023 岗位能力包 + 路由真派单 + 版本化 EvalRun 证据链）

- **日期**：2026-12-23
- **分支 / 基线**：`master`（承接 `v0.7.0` `4386637`）
- **定位**：在 `v0.7.0` 安全与交付完整性双跨族复审通过的基线上，打通 FDE 日常交付的最后三条**真实执行闭环**——让五岗位能力包可挂载、让 AI 员工路由真正驱动 Console 派单、让确定性评测自动产出可验真 SHA-256 证据并驱动候选员工晋级。

## 1. 核心交付内容

### 1.1 D-023 / D-024 五岗位能力包与只读知识挂载
- 新增 `v2/fde/capability_packs.py`：
  - 为 `fde_lead` / `discovery_ard` / `builder` / `independent_reviewer` / `ops_handover` 五岗位定义确定性能力边界（`allowed_tools`、`forbidden_actions`、`readonly_only`、`requires_cross_family_review`、`pack_sha256`）。
  - `validate_role_dispatch` 强制拦截向 `independent_reviewer` 派发任何写类任务（`role_readonly_violation`）。
  - 复用 `v2/knowledge/superbrain.py` 做只读知识指针检索与隔离工作区 `.bandi/capability-pack.json` 挂载（绝不复制知识正文、绝不写回 vault、离线优雅降级 `unavailable`）。

### 1.2 D-001 / D-003 / D-022 路由真派单接线（Console `/api/dispatch`）
- 增强 `v2/fde/agent_routing.py`：为所有默认基线与新注册 `AgentCard` 绑定显式 `executor_ref`（严格遵循 TASK-059 不恢复 `ollama:*`，本地隔离通道统一使用 `worker:local-*`）。
- 新增 `v2/fde/dispatch_bridge.py` 并真实接线至 `v2/console/server.py`（`POST /api/dispatch`、`_worker_profiles`、`_execution_data_level_blocker`）：
  - **D-003 硬阻断**：`stage="draft"` 项目拒绝派单（403 `draft_engagement_dispatch_forbidden`）；
  - **D-012 范围隔离**：带 `engagement_scopes` 的命名操作员禁止通过 `/api/dispatch` 跨项目派单（403 `engagement_scope_forbidden`）；
  - **D-007 权威密级双保险**：L2/L3 仅允许 `deployment=="local"` + `worker:local-*` 放行，未带 `fde_role` 或云端执行器继续 403 `data_level_blocked`，且后台执行前 `_execution_data_level_blocker` 按同一口径复核；
  - **D-022 跨家族评审回避**：`independent_reviewer` 自动回避 `builder_model_family`，强行 pin 同家族返回 409 `same_family_review_forbidden`。

### 1.3 D-022 / D-028 / D-038 版本化确定性 EvalRun 账本与自动证据/晋级闭环
- 加固 `v2/eval/runner.py`：`_safe_path` 拒绝 `:` 并以 `Path.is_relative_to` 防止兄弟前缀目录逃逸。
- 新增 `v2/fde/eval_evidence.py`：
  - 复用 `v2.eval.runner.run_case`，写入不可变 `eval-runs/<run_id>.json` 与 append-only `eval-runs/index.jsonl`（统一 `.fde.lock` 并在索引写失败时回滚产物），记录精确磁盘字节 64 位 `artifact_sha256`。
  - 自动生成确定性 `failure_clusters` 与相对同套件上一轮/指定基线的 `regression_diff`（`newly_failed_cases`、`pass_rate_delta`、`regression_detected`）。
  - 仅在全量 `PASS` 且无回归时允许 `auto_record_evidence=True` 写入锚定 `ard_version`/`ac_digests` 的 `visibility="internal"` 证据。
  - `promote_agent_with_eval_run` 先验真磁盘字节 SHA-256、拒绝篡改/未知/回归/员工错配/自审，再以实测 `pass_rate` 与 `artifact_sha256` 晋级候选 `AgentCard` 至 `verified`。
- 新增 HTTP API（`GET /api/fde/capability-packs`、`POST /api/fde/engagements/{eid}/dispatch-plan`、`GET/POST /api/fde/engagements/{eid}/eval-runs` 工作区严格囚禁在项目目录内、`POST .../eval-runs/{rid}/promote-agent` 仅 lead/admin）、`scripts/fde.py` 四个子命令、`fde-ui` 能力包条与 EvalRun 面板/一键验真晋级下拉框，并升级契约至 `openspec/contracts/fde-api-v0.8.schema.json`。

## 2. 实跑验证证据

- **单元与红队对抗测试**：`uv run pytest ...` **423 passed**（涵盖 `test_fde_v08_execution_routing_eval.py`、`test_fde_contract_schema_compliance.py` 及全部 Console / Policy / Eval / SuperBrain / v0.6 / v0.7 回归）。
- **真 Chrome 端到端测试**：`uv run pytest tests/e2e/ -q` **7 passed**。
- **前端生产构建**：`fde-ui` `tsc --noEmit && vite build` 0 错误（40 modules）。
- **契约 / 制度 / 需求门禁**：
  - `scripts/check_contract_drift.py`：48/48 一致；
  - `scripts/touchstone.py`：命中 0 处；
  - `scripts/verify.py --level policy`：5/5 通过；
  - `scripts/dev_gate.py --only requirements`：GREEN（exit 0）。

## 3. 诚实边界与未宣称项

- 仍遵守当前阶段约束：**不拿真实客户业务进行交付试点**；`l3_acceptance=false`、`dba_reviewed=false` 口径保持完全诚实，真实度阶梯不越级假绿。
- 本地隔离执行器通道（`worker:local-*`）已完成路由解析、队列入队与执行前密级闸闭环；本机真实本地模型推理后端接入待客户现场/下一阶段私有化环境按需配置。
