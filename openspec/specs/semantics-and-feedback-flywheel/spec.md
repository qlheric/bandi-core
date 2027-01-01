# semantics-and-feedback-flywheel Specification

## Purpose

定义基于既有上下文台账扩展的轻量业务语义层、严守 R4 禁自动重试的运行期三态反馈账本，以及“原始样本区/标注区/独立复核区”三区隔离失败回流黄金集飞轮契约。

## Requirements

### Requirement: Lightweight Semantic Layer On Existing Context Ledger
系统 SHALL 直接在既有 `context-ledger.json` 的 `business_facts` 与 `system_interfaces` 上支持可选且向后兼容的结构化语义元数据（`semantic_meta` 含规范术语键 `term_key`、同义别名 `aliases`、口径表达式 `metric_formula`、实体域 `entity_domain` 与边界规则 `boundary_rules`；`contract_meta` 含 `http_method`、`path_pattern`、`side_effect_level` 与 `retry_safety`），绝不另起第二套独立语义账本；系统 MUST 提供只读语义投影视图并自动检出同一 `term_key` 下的多条活跃业务事实口径冲突。

#### Scenario: Legacy context ledger without semantic metadata loads unchanged
- **WHEN** 系统加载历史上未填写 `semantic_meta` 或 `contract_meta` 的 `context-ledger.json`
- **THEN** 系统 MUST 正常加载且不破坏既有字段与摘要计数，只读语义投影视图返回合法空语义映射而不报错

#### Scenario: Duplicate active term_key across business facts raises semantic conflict
- **WHEN** 同一项目在 `context_ledger.business_facts` 中登记两条处于 `active` 状态且具有相同 `semantic_meta.term_key` 但不同口径描述的业务事实
- **THEN** 只读语义投影视图 MUST 将该 `term_key` 标入 `term_conflicts` 并提示在 ARD 锁版前统一唯一口径

#### Scenario: Write interface declares side effect level and retry safety
- **WHEN** 操作员通过 `context_ledger.add_system_interface` 登记 `access_mode="write_action"` 且附带合法 `approval_policy` 与 `contract_meta={"side_effect_level": "mutating_write", "retry_safety": "non_replayable"}`
- **THEN** 系统 MUST 持久化该接口契约元数据并在只读语义视图中显式标注其写副作用等级与不可自动重放约束；非法 `side_effect_level` 或 `retry_safety` 枚举 MUST fail-closed 拒绝

### Requirement: Three-Layer Runtime Feedback Ledger Enforcing R4 No Auto-Retry
系统 SHALL 为每个项目维护双模持久化的轻量运行反馈流（`runtime-feedback.jsonl`，接入统一 HA 注册表、零新增 PG 表），按 `model_error`、`tool_error` 与 `business_outcome` 三态分类记录运行异常与业务纠偏，并对文本执行 PII/密钥脱敏；当 `outcome_status="outcome_unknown"` 或关联接口声明 `retry_safety="non_replayable"` 时，系统 MUST 强制派生存档 `auto_retry_allowed=false` 且拒绝任何自动重试放行请求（严守 R4 红线）。

#### Scenario: Unknown outcome strictly forbids automatic retry under R4
- **WHEN** 调用方记录一条 `outcome_status="outcome_unknown"` 的运行反馈（即便请求参数试图声明 `request_auto_retry=true`）
- **THEN** 系统 MUST 将持久化结果固定为 `auto_retry_allowed=false` 并附明确阻断码 `R4_outcome_unknown_no_auto_retry`，绝不允许自动重试

#### Scenario: Non-replayable write interface blocks automatic retry even on known tool error
- **WHEN** 运行反馈绑定了 `context_ledger` 中 `retry_safety="non_replayable"` 的写接口并上报 `feedback_layer="tool_error"`
- **THEN** 系统 MUST 自动判定 `auto_retry_allowed=false` 并说明关联写接口不可自动重放

#### Scenario: Feedback text scrubs PII and secrets before persistence
- **WHEN** 运行反馈摘要中包含手机号、邮箱或 Bearer 令牌片段
- **THEN** 系统 MUST 在落盘前完成脱敏替换，磁盘与 HA 仓储中绝不留存明文 PII 或凭据

### Requirement: Three-Zone Isolated Human Review and Golden Regression Flywheel
系统 SHALL 实现“原始样本区（`raw_zone`）→ 标注区（`annotation_zone`）→ 独立复核区（`review_zone`）”三区物理/结构隔离的数据回流飞轮（`human-review-zones.json`，接入统一 HA 注册表）：原始区记录一经捕获只读不可篡改，标注区由标注员补充三态归因与候选工作区断言规格，复核区 MUST 强制独立四眼签认（`reviewer != annotator`），且仅已通过独立复核的样本方可晋升回流至项目黄金评测集（`golden_eval`）。

#### Scenario: Self-review by annotator is blocked fail-closed
- **WHEN** 同一身份既在 `annotation_zone` 标注某失败样本又试图在 `review_zone` 批准该样本
- **THEN** 系统 MUST 拒绝签认并返回 `sod_violation` 错误码

#### Scenario: Unreviewed or rejected sample cannot pollute golden eval set
- **WHEN** 调用方尝试将仅停留在 `raw_zone`、`annotation_zone` 或在 `review_zone` 被驳回的样本直接回流至项目黄金评测集
- **THEN** 系统 MUST fail-closed 拒绝晋升，保证黄金集零未复核样本污染

#### Scenario: Four-eyes approved review sample promotes cleanly into golden eval aligned to candidate path
- **WHEN** 独立复核人批准 `annotation_zone` 样本并执行回流晋升，且目标路径指向候选工作区产物（而非历史只读账本）
- **THEN** 系统 MUST 在项目黄金评测集中生成可执行的确定性黄金用例、保持幂等不重复写入，并在 `review_zone` 记录 `promoted_golden_case_id` 完成回流闭环
