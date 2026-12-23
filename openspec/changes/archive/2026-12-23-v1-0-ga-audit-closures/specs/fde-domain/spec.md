## ADDED Requirements

### Requirement: Pre-GA Execution Dispatch Hardening Invariants (v1.0.0 GA)
系统 MUST 在 `POST /api/dispatch` 传入 `fde_role` 时强制绑定 `engagement_id` 并拒绝与安全路由计划冲突的显式 `executor`（409 `executor_conflict`）；`independent_reviewer` MUST 硬筛选 `readonly_only=true`、启用只读任务白名单并要求 `builder_model_family` 或 `exclude_families`；`agent_routing` 注册入口 MUST 拒绝 `ollama:*` 与非 `worker:local-*` 本地执行器，执行前复核 MUST 再次核验目标本地卡仍处于 `active` 且满足生效密级。

#### Scenario: Explicit executor conflict or degraded local agent fails closed
- **WHEN** 派单显式传入与 `fde_role` 计划冲突的 `executor`，或本地隔离员工卡在排队期间降级为 `degraded`
- **THEN** 系统 MUST 返回 `409 executor_conflict` 并在执行前拦截该任务，绝不绕过跨家族或密级硬门。

### Requirement: Pre-GA EvalRun Promotion Binding and Baseline Verification (v1.0.0 GA)
`promote_agent_with_eval_run` MUST 同时校验 `verdict == "PASS"`、零失败/未知用例、无基线回归与非空匹配的 `target_agent_id`；截断套件缺失基线 PASS 用例 MUST 记入 `missing_baseline_cases` 并判 `regression_detected=true`；指定与自动基线均 MUST 经单次读盘 SHA-256 验真且损坏即 fail-closed，`index.jsonl` MUST 原子写盘，静态参数校验 MUST 发生于落盘之前。

#### Scenario: Failing, unbound, or truncated EvalRun blocked from promotion
- **WHEN** 凭非 PASS、未绑定 `target_agent_id` 或删减基线 PASS 用例的 EvalRun 晋级员工，或篡改历史基线文件
- **THEN** 系统 MUST 拒绝并返回 `eval_evidence_required` / `agent_mismatch` / `eval_regression_detected` / `integrity_error`。

### Requirement: Pre-GA Operations Scope Isolation, Template Attestation, and Preflight Honesty (v1.0.0 GA)
`portfolio`、`operate_patrol` 与 `preflight` 单项目核查对空名单 `allowed_engagements=[]` MUST 按零授权项目 fail-closed；`patrol-runs.jsonl` MUST 逐条校验结构与状态一致性，先原子落盘再 fail-open 通知并显式告警子系统异常；模板演进 MUST 强制无前导零 SemVer、最新基线 CAS 防分叉、NFKC 白名单脱敏、复用去重、规范化防自审及两阶段复核（`POST /api/fde/catalog-lifecycle/review`）；`preflight` MUST 实测 `BANDI_CONSOLE_TOKEN_FILE` 可读非空与 Schema 结构，缺失 `events.jsonl` 时绝不宣称哈希链完好。

#### Scenario: Empty allowlist, unreadable token file, and missing events.jsonl fail closed without false green
- **WHEN** 传入 `allowed_engagements=[]`，或 `BANDI_CONSOLE_TOKEN_FILE` 不可读，或在缺失 `events.jsonl` 时运行预检
- **THEN** 组合与巡检 MUST 仅作用于 0 个项目，不可读令牌文件 MUST 判 `fail`，缺失事件链在严格模式 MUST 判 `fail`、常规模式 MUST 判 `warn`。
