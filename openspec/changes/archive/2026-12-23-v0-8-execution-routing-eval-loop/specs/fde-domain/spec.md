## ADDED Requirements

### Requirement: Five-Role Capability Packs and Read-Only SuperBrain Mounting (D-023 / D-024)
系统 MUST 通过 `v2/fde/capability_packs.py` 定义 D-024 五大固定岗位（`fde_lead`/`discovery_ard`/`builder`/`independent_reviewer`/`ops_handover`）的显式能力包（工具白名单、禁止动作、`readonly_only`、`requires_cross_family_review` 与确定性 `pack_sha256`）；`independent_reviewer` 岗位 MUST 拒绝写类任务（`role_readonly_violation`）；知识挂载 MUST 只读复用 `v2/knowledge/superbrain.py`（仅写指针与哈希，绝不复制知识正文、绝不写回 vault），在离线或缺失目录时优雅降级为 `knowledge_status="unavailable"`。

#### Scenario: Independent reviewer blocked from write tasks and knowledge mounted read-only
- **WHEN** 向 `independent_reviewer` 校验 `requested_write=true` 或 `task_type="code"`，或调用 `mount_role_pack` 挂载 SuperBrain 知识指针
- **THEN** 写任务 MUST 被拒绝并抛出 `role_readonly_violation`；挂载产物 MUST 仅包含只读指针且不含知识库原文，离线时降级为 `unavailable`。

### Requirement: Capability-Routed Real Console Dispatch Enforcement (D-001 / D-003 / D-022 / D-023)
系统 MUST 通过 `v2/fde/dispatch_bridge.py` 将岗位能力包与 `agent_routing.select_agent_for_role` 真实接入 `POST /api/dispatch` 与 `POST /api/fde/engagements/{eid}/dispatch-plan`：处于 `draft` 态的 Engagement MUST 被拒绝派单（403 `draft_engagement_dispatch_forbidden`）；操作员越权向 `engagement_scopes` 外的项目派单 MUST 返回 403 `engagement_scope_forbidden`；`L2`/`L3` 权威密级下仅允许路由至 `deployment="local"` 且执行器为严格本地隔离通道（`worker:local-*`，遵循 TASK-059 绝不恢复 `ollama:*`）的员工，无 `fde_role` 或云端执行器 MUST 继续被 403 `data_level_blocked` 拦截，且后台执行前 `_execution_data_level_blocker` MUST 复核同一口径。

#### Scenario: Active L3 engagement dispatches to local isolated worker while draft and same-family review stay blocked
- **WHEN** 对激活态 L3 项目通过 `POST /api/dispatch` 指定 `fde_role="builder"` 与 `fde_role="independent_reviewer"`（附 `builder_model_family="local_qwen"`）
- **THEN** `builder` MUST 解析至 `worker:local-qwen-airgap` 并入队，`independent_reviewer` MUST 自动跨家族解析至 `worker:local-deepseek-reviewer`；对 `draft` 项目或同家族 pin MUST 返回 403/409。

### Requirement: Versioned Deterministic EvalRun Ledger and Cryptographic Evidence/Promotion Loop (D-022 / D-028 / D-038)
系统 MUST 加固 `v2/eval/runner.py` 路径边界（拒绝 `:` 并以 `is_relative_to` 防兄弟目录逃逸），并通过 `v2/fde/eval_evidence.py` 提供基于 `v2.eval.runner.run_case` 的不可变版本化 `EvalRun` 账本（`eval-runs/<run_id>.json` + `eval-runs/index.jsonl`）、确定性 `failure_clusters`、基线回归 `regression_diff` 与真实磁盘字节 `artifact_sha256` 验真；自动转内部 `Evidence`（锚定 `ard_version`/`ac_digests`）与凭 `EvalRun` 晋级 `AgentCard` 至 `verified` MUST 验真磁盘 SHA-256、拒绝未全通/含 `UNKNOWN`/相对基线回归/篡改产物/错配员工与自审；HTTP `POST /api/fde/engagements/{eid}/eval-runs` MUST 将工作区严格囚禁在项目目录内，且 `promote-agent` 仅允许 `fde_lead`/`tenant_admin`；系统 MUST 通过 `openspec/contracts/fde-api-v0.8.schema.json` 校验 `eval_summary` 契约。

#### Scenario: Regressed or tampered EvalRun blocked from evidence auto-recording and agent promotion
- **WHEN** EvalRun 相对同套件基线出现新增失败用例或磁盘 JSON 被篡改 1 字节
- **THEN** 系统 MUST 标出 `regression_detected=true` 与 `failure_clusters`，拒绝 `auto_record_evidence` 与 `promote_agent_with_eval_run`（返回 `eval_not_passed` / `eval_regression_detected` / `integrity_error`）。
