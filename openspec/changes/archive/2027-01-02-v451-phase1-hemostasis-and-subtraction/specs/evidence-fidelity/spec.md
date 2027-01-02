## ADDED Requirements

### Requirement: True Blind Independent Review With Three-Tier Verification Grading
AC 独立 AI 复核（`v2/fde/ac_worker_review.py`）SHALL 严守盲审原则并如实分级披露复核可信度：送入复核模型的提示词 MUST 剥离构建者标识（`builder_agent_id` 与 `builder_model_family`），并完整馈入 ARD 验收标准、关键业务确认事实、分块产物/补丁 Diff（突破固定 3000 字符硬截断）与 Tier-0/1 客观报告；落盘结果 MUST 明确记录三档 `review_verification_tier`（`cross_family_llm_blind`、`single_local_llm_only` 或 `structural_only`），仅当实际完成跨模型家族 LLM 盲审时方可将 `cross_family_verified` 置为 `true`，规则降级或单家族模型复核 MUST 将 `cross_family_verified` 置为 `false`。

#### Scenario: Blind review prompt omits builder identity and includes full diff context
- **WHEN** 系统对某条 AC 执行记录发起跨家族只读 AI 复核并构造发送给复核模型的提示词
- **THEN** 提示词 MUST 不包含 `builder_agent_id` 或 `builder_model_family` 字样，且超出 3000 字符的补丁 Diff 或产物内容 MUST 按安全分块预算保留关键变更上下文而非机械截断

#### Scenario: Deterministic structural fallback never claims cross_family_verified true
- **WHEN** 未配置可用跨家族复核模型端点（或复核端点调用失败且 `require_llm=False`），复核降级为确定性结构核查
- **THEN** 落盘的 `ai_review` MUST 标记 `review_verification_tier="structural_only"` 且 `cross_family_verified=false`，绝不把规则降级伪装成跨家族 LLM 已验通过
