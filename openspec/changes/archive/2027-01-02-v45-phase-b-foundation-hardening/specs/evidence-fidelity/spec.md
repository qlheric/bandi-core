## MODIFIED Requirements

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
