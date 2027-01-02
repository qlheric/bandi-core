# evidence-fidelity Specification

## Purpose

定义交付证据的环境真伪元数据标签与项目级诚实缺口汇总契约，强制区分轻量演示/局部单测/人工自述与真实全量/冷开浏览器/确定性运行器实测，防止以局部绿灯掩盖生产环境未验证风险。

## Requirements

### Requirement: Structured Evidence Environment Fidelity Metadata
每条交付证据（Evidence）SHALL 支持可选且向后兼容的环境真伪元数据对象 `fidelity`，包含受控枚举字段 `data_scale`、`surface`、`time_regime`、布尔字段 `dep_lock_verified`、服务端派生字段 `verified_by_runner` 与可选三态溯源字段 `verification_source`（`self_declared` / `bandi_docker_runner` / `external_probe_receipt`），以及脱敏且经标点空白归一化去重的 `unverified_gaps`；非法枚举值 MUST 被拒绝。

#### Scenario: Legacy evidence without fidelity loads without breakage
- **WHEN** 系统读取历史未包含 `fidelity` 字段的 File-First JSON 或 PostgreSQL HA 证据记录
- **THEN** 系统 MUST 正常加载该证据且不抛出反序列化异常，并将其环境真伪维度视为未声明（`unknown` / `false`）纳入诚实缺口统计

#### Scenario: Invalid fidelity enum rejected fail-closed
- **WHEN** 调用方登记或晋升证据时传入不在受控枚举内的 `data_scale`（例如 `"production_ish"`）或 `surface` 值
- **THEN** 系统 MUST 拒绝写入并返回参数非法错误，绝不静默落盘非法标签

#### Scenario: PII and host absolute paths scrubbed from unverified_gaps
- **WHEN** 调用方在 `unverified_gaps` 中传入包含邮箱、手机号或宿主机绝对路径的说明文本
- **THEN** 系统 MUST 在落盘前执行脱敏清理，并限制条目数量与单条长度上限

#### Scenario: Verification source distinguishes Docker runner, external probe receipt, and self-declared
- **WHEN** 系统分别为隔离 Docker 晋升证据、经 `gate-branch` 验真的外部探针证据与人工登记证据规范化 `fidelity`
- **THEN** 服务端 MUST 分别记录 `verification_source="bandi_docker_runner"`、`verification_source="external_probe_receipt"` 与 `verification_source="self_declared"`，且人工入参无法伪造前两者

#### Scenario: Explicit unverified gaps deduplicated after punctuation and whitespace normalization
- **WHEN** 多条有效证据包含仅在全角/半角标点或多余空格不同的重复 `unverified_gaps` 文本
- **THEN** `summarize_fidelity_gaps` MUST 做标点/空白归一化去重，避免门户诚实披露卡重复堆叠同义告警

### Requirement: Server-Derived Runner Trust Distinction
系统 SHALL 由服务端客观派生 `fidelity.verified_by_runner` 字段，严禁外部调用方通过人工登记接口自行伪造 `verified_by_runner=true`；仅当证据源自经过密码学完整性核验的确定性运行器（如通过 Tier-1 隔离容器测试的 AC 执行晋升或受验回执）时，服务端方可置为 `true`。

#### Scenario: Manual evidence registration cannot spoof verified_by_runner
- **WHEN** 调用方通过人工登记证据接口传入 `fidelity: {"data_scale": "full_prod_mirror", "verified_by_runner": true}`
- **THEN** 系统 MUST 忽略调用方自填的 `verified_by_runner` 并强制落盘为 `false`，以如实区分“人工自述”与“运行器实证”

#### Scenario: Tier-1 verified AC run promotion marks runner trust truthfully
- **WHEN** 一条经隔离容器 Tier-1 测试实跑通过且独立四眼批准的 AC 执行被晋升为证据
- **THEN** 系统 MUST 自动将派生证据的 `fidelity.verified_by_runner` 设为 `true` 且默认标记 `surface="unit"`（或对应受验运行器层级），而不凭空虚报 `full_prod_mirror` 或 `cold_browser`

### Requirement: Honest Project-Level Fidelity Gap Summary
系统 SHALL 提供项目级环境真伪缺口只读汇总能力，对所有有效且未作废、未因 ARD 修订过期的证据统计未覆盖维度（`missing_full_scale`、`missing_cold_browser`、`missing_dep_lock`、`self_declared_only`、`demo_only_evidence_ids`、`explicit_unverified_gaps`），并在任一关键生产真实度维度缺失或存在显式未验证说明时将 `honesty_banner_required` 置为 `true`。

#### Scenario: Demo-only and unit-only evidence triggers honesty disclosure
- **WHEN** 某项目 100% 的 AC 均有有效证据，但全部证据均标为 `data_scale="synthetic_demo"` 与 `surface="unit"` 且 `dep_lock_verified=false`
- **THEN** 项目级缺口汇总 MUST 返回 `honesty_banner_required=true`，并在 `missing_dimensions` 中明确列出 `missing_full_scale`、`missing_cold_browser` 与 `missing_dep_lock`

#### Scenario: Full-scale cold-browser lock-verified evidence clears missing dimensions
- **WHEN** 某项目有效证据集合覆盖 `data_scale="full_prod_mirror"`、`surface="cold_browser"`、`dep_lock_verified=true`、`verified_by_runner=true` 且 `explicit_unverified_gaps` 为空
- **THEN** 项目级缺口汇总 MUST 返回空的 `missing_dimensions` 且 `honesty_banner_required=false`

### Requirement: Declarative Verifier and Non-Code Eval Fidelity Mapping
系统 SHALL 为容器化分支门禁（`gate-branch`）声明式钩子与非代码试点评测结果提供确定性环境真伪映射：由服务端根据实际通过的钩子客观派生 `fidelity`（`verified_by_runner=true` 仅赋予实际通过的受验运行器结果），凡未声明、未执行或失败的 `dep_lock_check`、`cold_browser_smoke`、`full_scale_smoke`、`dist_freshness` 钩子 MUST 自动转化为明确的 `unverified_gaps` 并保持对应维度为未满足状态，绝不凭空标绿。

#### Scenario: Branch gate with only unit tests discloses missing fidelity dimensions
- **WHEN** `bandi gate-branch` 在离线容器中跑通全部单元测试，但项目未声明 `dep_lock_check`、`cold_browser_smoke` 与 `full_scale_smoke` 钩子
- **THEN** 映射生成的 `fidelity` 对象 MUST 置 `verified_by_runner=true`、`surface="unit"`、`data_scale="unknown"`、`dep_lock_verified=false`，并在 `unverified_gaps` 中显式列出未执行的验证项

#### Scenario: Passed build, dep lock, cold browser, and full scale hooks upgrade fidelity truthfully
- **WHEN** `bandi gate-branch` 实际执行并验真通过 `dep_lock_check`、`cold_browser_smoke` 与 `full_scale_smoke` 钩子回执
- **THEN** 映射生成的 `fidelity` 对象 MUST 客观置 `verified_by_runner=true`、`dep_lock_verified=true`、`surface="cold_browser"` 与 `data_scale="full_prod_mirror"`，并在项目级缺口汇总中消除对应已验缺口

### Requirement: True Blind Independent Review With Three-Tier Verification Grading
AC 独立 AI 复核（`v2/fde/ac_worker_review.py`）SHALL 严守盲审原则并如实分级披露复核可信度：送入复核模型的提示词 MUST 剥离构建者标识（`builder_agent_id` 与 `builder_model_family`），并完整馈入 ARD 验收标准、关键业务确认事实、分块产物/补丁 Diff（突破固定 3000 字符硬截断）与 Tier-0/1 客观报告；落盘结果 MUST 明确记录三档 `review_verification_tier`（`cross_family_llm_blind`、`single_local_llm_only` 或 `structural_only`），仅当实际完成跨模型家族 LLM 盲审时方可将 `cross_family_verified` 置为 `true`，规则降级或单家族模型复核 MUST 将 `cross_family_verified` 置为 `false`。

#### Scenario: Blind review prompt omits builder identity and includes full diff context
- **WHEN** 系统对某条 AC 执行记录发起跨家族只读 AI 复核并构造发送给复核模型的提示词
- **THEN** 提示词 MUST 不包含 `builder_agent_id` 或 `builder_model_family` 字样，且超出 3000 字符的补丁 Diff 或产物内容 MUST 按安全分块预算保留关键变更上下文而非机械截断

#### Scenario: Deterministic structural fallback never claims cross_family_verified true
- **WHEN** 未配置可用跨家族复核模型端点（或复核端点调用失败且 `require_llm=False`），复核降级为确定性结构核查
- **THEN** 落盘的 `ai_review` MUST 标记 `review_verification_tier="structural_only"` 且 `cross_family_verified=false`，绝不把规则降级伪装成跨家族 LLM 已验通过
