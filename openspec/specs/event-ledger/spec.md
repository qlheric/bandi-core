# event-ledger Specification

## Purpose

定义 FDE append-only 事件账内核（`v2/fde/events.py`）、哈希链校验、只读对账与 Portal 签认桥接及双投影安全选源规范（D-002 / D-039）。

## Requirements

### Requirement: Append-Only Hash-Chained Ledger
事件账 MUST 以 `<data_dir>/fde/engagements/<eid>/events.jsonl` 为只追加 JSONL 存储，每条含固定 9 字段与 SHA-256 哈希链，跨进程文件锁保护；检测到损坏或篡改时 MUST fail-closed 拒绝写入与投影。

#### Scenario: Tampered event log blocks append
- **WHEN** 既有 `events.jsonl` 某行哈希失配或序号不连续
- **THEN** `append_event` MUST 抛出 `EventLogError("corrupt_log")` 且原文件字节不变。

### Requirement: Portal Signoff Bridge with Rollback
Portal 新写入的 AC 与 Go-Live `ApprovalRecord` MUST 幂等同步一条 `signoff.recorded` 事件（`actor="portal"`, `evidence_ref="portal-approval:<approval_id>"`）；事件写入失败 MUST 回滚本次新 ApprovalRecord 并返回 503 `event_log_error`。

#### Scenario: Event log failure rolls back new approval
- **WHEN** 新 AC/Go-Live 审批触发事件同步失败
- **THEN** 本次新建的 ApprovalRecord 文件 MUST 被删除、不写成功审计，HTTP 返回 503 `event_log_error`。

### Requirement: Dual-Projection Safe Lifecycle Selection
读取 Engagement `lifecycle` 时 MUST 经 `select_lifecycle` 安全选源：仅当事件账合法非空且事件阶段与 legacy 阶段一致时选用 `event_log`，否则回退 `legacy_stage_mapping`；内部详情通过 `lifecycle_shadow` 显式暴露 `mismatch`/`corrupt`，客户 Portal 只暴露 selected。

#### Scenario: Legacy engagement receives first portal signoff
- **WHEN** 旧项目 `stage="prove"`（phase2）首次写入 Portal 签认导致事件投影停在 `phase0`
- **THEN** `select_lifecycle` MUST 标记 `shadow.status="mismatch"` 并回退 legacy 投影，避免阶段跳变。

### Requirement: Production Write Loop Event Synchronization
FDE 生产写路径（`v2/fde/writer.py`）在执行 `activate_engagement`、`record_evidence` 与 `invalidate_evidence` 时 MUST 同步向 `events.jsonl` 追加对应 `signoff.recorded(phase1)`、`evidence.recorded` 与 `evidence.invalidated` 事件；若目标 Engagement 既有 `events.jsonl` 已损坏，写操作 MUST fail-closed 返回 `event_log_corrupt`（HTTP 409）且不覆写文件。

#### Scenario: Activation promotes dual-projection to event_log
- **WHEN** Draft 项目通过 `activate_engagement` 完成 D-003 准入激活
- **THEN** `events.jsonl` MUST 追加 `phase1` 签认事件，且 `engagement_detail` 的 `lifecycle.source` 切换为 `event_log`。
