# Release v1.0.0 GA — 班底 FDE 交付 OS 正式版

- **日期**：2026-12-23
- **分支 / 基线**：`master`（承接 `v1.0.0-rc` `55c06bc`，完整覆盖 `v0.1.0` → `v1.0.0` 全部 FDE 交付 OS 里程碑）
- **GA 放行依据**：经双跨族只读总审——**Codex `0.179.0`（`gpt-6.3-astra`, `high`）** 与 **Claude Code `cc 10`（`claude-opus-5-5`, `high`）**——逐项核实全部 P0 / P1 / P2 发现、滤除跨层误报并 100% 实码清零与红队回归验真后正式封版。

---

## 1. 双跨族终审清零总表（GA 加固项）

| 领域 | 审出关键风险（Codex + Claude 交叉复核） | GA 落地修复 | 回归验证落点 |
|---|---|---|---|
| **派单与路由执行闭环** | 显式 `executor` 绕过 `fde_role` 路由计划；只读岗位黑名单漏拦截 `delete`/`migrate` 等；`independent_reviewer` 未强制 `readonly_only` 与 `builder_model_family`；`agent_routing` 未在注册层拦截 `ollama:*`；`_worker_profiles` 未过滤非 `active` 卡；执行前未复核本地卡仍为 `active` | `POST /api/dispatch` 显式 `executor` 冲突返回 `409 executor_conflict`，`fde_role` 强绑 `engagement_id` 并支持从任务推导构建者家族；只读岗位改白名单 `_READONLY_TASK_TYPES`；`independent_reviewer` 硬滤 `readonly_only=True` 且必传 `builder_model_family`/`exclude_families`；移除无护栏 `allow_draft`；注册即拒 `ollama:*` 与非 `worker:local-*` 本地执行器；`_execution_data_level_blocker` 执行前重查注册表 `active` 状态与非 `draft` 态；能力包 `.bandi` 防符号链接逃逸、caller `entry_ids` 类别白名单/上限 20、完整 64 位 `pack_sha256` | `test_dispatch_executor_conflict_readonly_allowlist_and_execution_gate_reverify`<br>`test_capability_pack_mount_blocks_foreign_category_and_bad_entry_ids` |
| **EvalRun 账本与晋级绑定** | 首跑失败（如 9/10=0.90）无基线仍可晋级；空 `target_agent_id` 可被任意员工冒领；删减基线 PASS 用例截断套件可逃逸回归检测；自动基线读取失败静默降级为 `None`；`index.jsonl` 追加写非原子；`EvalCase.from_dict` 缺断言类型检查 | `promote_agent_with_eval_run` 强制先判无回归再判 `verdict == "PASS"` + 零失败/未知 + 非空匹配 `target_agent_id` + 重算 `pass_rate`；`_compute_regression_diff` 纳入 `missing_baseline_cases` 并重算基线通过率；指定与自动基线统一走单次读盘字节 SHA-256 验真（损坏即 fail-closed）；`index.jsonl` 改原子写；静态参数前置校验不烧 `run_id` 并补独立 `record_evidence_from_eval_run`；`summarize_eval_runs` 加锁并验真最新产物 SHA-256 | `test_eval_run_promotion_bounds_truncated_suite_and_tampered_baseline` |
| **Operate 巡检与 Portfolio** | `allowed_engagements=[]` 空列表按全量放行（fail-open）；`patrol-runs.jsonl` 缺字段/状态一致性校验可伪造 `healthy`；先通知后落账且通知异常丢巡检记录；`readiness` 异常静默吞没；`min_pass_rate` 极小值舍入归零；Portfolio 投影期字段异常未隔离 | `allowed_engagements is not None` 严格区分全局与空列表（`[]` 返回 0 项目）；巡检账本逐条校验必填字段、64 位 SHA、唯一 `patrol_id` 与健康态自洽；统一锁内去重 + 先原子落盘再 `try/except` 脱敏通知；`readiness` / `value_operate` 异常显式写入 `readiness_unavailable` / `value_operate_unavailable`；先四舍五入再校验阈值并拆分 `eval_below_threshold` 与 `eval_verdict_not_pass`；Portfolio 单项目全投影过程纳入异常隔离 | `test_operate_patrol_and_portfolio_empty_scope_corrupt_ledger_and_notify_resilience` |
| **模板生命周期与运维路由** | 允许前导零 SemVer 与旧版分叉写盘；`customer_ref` 黑名单漏拦带横杠手机号/全角邮箱/身份证号；同证据换马甲刷多客户；空白/全角/去域名自审绕过；缺两阶段独立复核凭证；`notify="false"` 解析为 `None` 与 `reuse` 缺 `engagement_id` 校验 | 严格无前导零 SemVer + 存储锁内最新基线 CAS 防分叉（`version_fork_forbidden`）；NFKC 白名单匿名 `customer_ref` + `notes`/`reason` 自由文本 PII 拦截；`(engagement_id, evidence_ref)` 去重禁刷数；拒绝裸字符串回流参数；NFKC/去空白/本地名防自审；新增两阶段独立复核签认 `record_promotion_review` 与 `POST /api/fde/catalog-lifecycle/review`；路由层纵深复核 scope、必填 `engagement_id` 及正确解析字符串布尔值 | `test_template_lifecycle_semver_cas_pii_dedupe_and_two_party_review` |
| **预检、契约与运维总册** | 缺失 `events.jsonl` 仍报告“事件哈希链完好”；`BANDI_CONSOLE_TOKEN_FILE` 仅查环境变量非空不查文件可读；单项目预检未直接校验 `allowed_engagements`；Schema 检查过宽；`data_opportunity.engagement_id` 未声明类型；手册口吻未区分发布阻断门与运营提醒门 | 缺失 `events.jsonl` 时严格模式判 `fail`、常规模式判 `warn`（绝不宣称完好）；调用 `secret_provider.load_secret_from_file` 实测令牌文件存在可读非空；`_check_single_engagement` 直接校验 `allowed_engagements`；`contract_schema` 做 Draft202012 元校验与版本/结构检查；各检查项异常隔离；补齐 `fde-api-v1.0.schema.json` 中 `data_opportunity.properties.engagement_id` 并对齐运维总册 `v1.0.0` 口径 | `test_preflight_secret_file_missing_events_scope_and_schema_validation` |

---

## 2. GA 全仓总验收矩阵（实测证据）

| 验收维度 | 执行命令 | 实测结果 |
|---|---|---|
| 全仓单元测试（含 GA 终审清零 6 组红队闭环测试） | `uv run pytest tests/unit/ -q` | **3,565 passed, 0 failed**, 4 skipped（480.94s） |
| 真 Chrome 端到端测试 | `uv run pytest tests/e2e/ -q` | **7 passed, 0 failed**（28.33s，无抢占全绿） |
| 隔离 PG16 Docker 反事实联调 | `python scripts/smoke_v06_counterfactual_pg_docker.py` | **PASS**（port `56433`，`-81.87%` cost，`Seq Scan → Index Scan`，`l3_acceptance=false, dba_reviewed=false`） |
| 双前端生产构建 | `fde-ui` & `fde-portal`: `npm run build` | **双 0 错误**（`fde-ui` 41 modules / `fde-portal` 30 modules） |
| 制度层门禁（R1/R2/R6/回执/凭据） | `python scripts/verify.py --level policy` | **5/5 PASS（exit 0）** |
| 冻结契约漂移 / 红线探测 | `python scripts/check_contract_drift.py` & `python scripts/touchstone.py` | **48/48 一致（exit 0）** / **0 命中（exit 0）** |
| 实跑一键预检 CLI | `python scripts/fde.py --json preflight` | **`schema_version=1.0.0`, `ready=true`（6 pass / 1 warn / 0 fail, `l3_real_acceptance_count=0`, exit 0）** |
| 需求映射门禁 & OpenSpec 归档 | `python scripts/dev_gate.py --only requirements --map docs/requirements-map.json` & `openspec archive` | **GREEN（exit 0）**；`2026-12-23-v1-0-ga-audit-closures` 0 warning 归档同步至 `openspec/specs/fde-domain/spec.md` |

---

## 3. 诚实交付边界声明（未宣称项）

- 本版本严格保持不拿真实客户业务进行试点；全仓保持 **`l3_acceptance=false`**、**`dba_reviewed=false`**、**`l3_real_acceptance_count=0`** 的诚实口径。
- 私有化客户现场落地前，按 [docs/fde-privatization-operations-handbook.md](fde-privatization-operations-handbook.md) 执行受控密钥挂卷、OIDC/SSO 配置、气隙离线验真与 `fde.py preflight --strict-privatization`。
