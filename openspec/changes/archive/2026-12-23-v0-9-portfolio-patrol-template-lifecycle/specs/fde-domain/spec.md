## ADDED Requirements

### Requirement: Scope-Isolated Multi-Engagement Portfolio Operating View (D-011 / D-012 / D-035)
系统 MUST 通过 `v2/fde/portfolio.py` 与 `GET /api/fde/portfolio` 提供跨项目经营驾驶舱聚合视图，汇总阶段分布、密级分布、三段交付门禁（`client_approved`/`release_ready`/`operate_ready`）、真实度阶梯分布（诚实暴露 `l3_real_acceptance_count`）、风险计数与按 `P0 > P1 > P2` 排序的 `attention_queue`；聚合过程 MUST 严格按操作员 `engagement_scopes` 白名单过滤（绝不泄露越权项目的存在、ID、客户名或计数），且单项目数据损坏 MUST fail-isolated 记入 `corrupt_engagements` 而不拖垮全盘驾驶舱。

#### Scenario: Scoped operator portfolio excludes unauthorized engagements and isolates corrupt projects
- **WHEN** 仅授权 `engagement_scopes=["eng-a"]` 的操作员访问 `GET /api/fde/portfolio`，或全盘视图中存在单个 `engagement.json` 损坏的项目
- **THEN** scoped 操作员响应 MUST 仅包含 `eng-a` 且不含其他项目标识；全盘视图 MUST 正常返回 200 并把损坏项目归入 `corrupt_engagements` 与 `P0` 行动队列。

### Requirement: Operate Automated Regression Patrol and Sanitized Alerting (D-028 / D-037 / D-041)
系统 MUST 通过 `v2/fde/operate_patrol.py`、`POST/GET /api/fde/engagements/{eid}/patrol*` 与 `POST /api/fde/portfolio/patrol`（仅 `fde_lead`/`tenant_admin`）支持项目级与全授权组合级自动回归巡检；巡检工作区 MUST 严格囚禁在 `engagement_dir` 内（拒绝 `..`、盘符与绝对路径）；每次巡检 MUST 复用 `v2/fde/eval_evidence.py` 生成不可变 `EvalRun` 与 64 位磁盘字节 `artifact_sha256` 并追加至 `patrol-runs.jsonl`；检出阈值未达、基线回归、Operate 复盘漂移或紧急变更复盘逾期时 MUST 标为 `alert` 且仅经 `v2/portal/notifier.py` 发送纯脱敏元数据（绝不外发客户名或文件内容）；配置文件损坏时 MUST fail-closed 报 `status="corrupt"` 与 `alert_active=true`；系统 MUST 通过 `openspec/contracts/fde-api-v0.9.schema.json` 校验 `patrol_summary`。

#### Scenario: Regression during patrol triggers sanitized alert without leaking customer secrets
- **WHEN** 巡检工作区产物退化导致通过率下降并相对基线回归，调用 `run_engagement_patrol`
- **THEN** 巡检记录 MUST 标为 `status="alert"`、`regression_detected=true`，发出的通知载荷 MUST 仅含脱敏元数据（`engagement_id`/`action`/`object_id`/`result`）且不包含客户名称或产物正文。

### Requirement: Immutable Template Reuse Ledger, Product Feedback, and Human-Gated Stepwise Promotion (D-048 / D-049)
系统 MUST 通过 `v2/fde/template_lifecycle.py` 与 `/api/fde/catalog-lifecycle/{reuse,feedback,promote}`（与只读 `/api/fde/templates` 严格解耦）提供模板演进闭环：所有变更 MUST 校验递增 SemVer 并落盘为新的不可变版本（绝不覆写既有版本）；复用记账 MUST 校验 `customer_ref` 为脱敏匿名代号（拒绝邮箱、手机号与空白）且操作员具备目标 `engagement_id` 权限，且复用与产品回流操作 MUST 保持原 `level` 不变；模板升格 MUST 仅允许 `fde_lead`/`tenant_admin` 执行单步升格（`pattern → accelerator`、`accelerator → certified_solution`），强制目标等级满足 `template_catalog.evaluate_template` 硬门（`eligible=true`）并强制独立复核人（`reviewed_by != actor`，禁自审）。

#### Scenario: Template promotion enforces contract gate, single step, and independent reviewer
- **WHEN** 尝试向 `customer_ref` 写入邮箱、尝试从 `pattern` 跳级至 `certified_solution`、在未满足契约门禁时升格、或由操作人自审升格
- **THEN** 系统 MUST 拒绝并返回对应错误码（`pii_in_customer_ref` / `invalid_promotion_step` / `promotion_blocked` / `self_review_forbidden`），既有模板版本字节保持不变。
