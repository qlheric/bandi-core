## ADDED Requirements

### Requirement: Snapshot-Fingerprint Locked Publish and Single-Transaction Atomic Batch AC Signoff
内部门户快照发布与客户批签链路 SHALL 彻底消除 TOCTOU 版本漂移与半提交撕裂：
1. 内部 `POST /api/fde/engagements/{eid}/release/publish` 在调用方传入 `expected_candidate_sha256` 时 MUST 核对其与当次即将发布候选快照哈希完全一致，不一致时 fail-closed 返回 HTTP `409 snapshot_stale`；
2. 客户门户新增单事务原子批签端点 `POST /api/portal/ac-approvals/batch`，要求携带 `expected_snapshot_sha256`、逐条显式 `decision`（拒绝空决定列表或缺少单条决策）及存在未覆盖环境维度时的显式 `honesty_gaps_acknowledged=true` 确认，并在单一锁/事务边界内全成功落账或全回滚，绝不产出半签认状态。

#### Scenario: Publish rejects stale preview candidate hash
- **WHEN** FDE 在预览候选快照后项目证据或 ARD 发生变化，再携带旧 `expected_candidate_sha256` 调用发布接口
- **THEN** 服务端 MUST 拒绝发布并返回 `409 snapshot_stale`，且不覆盖 `current-release.json`

#### Scenario: Atomic batch AC signoff rolls back completely on validation or snapshot mismatch
- **WHEN** 客户批准人向 `POST /api/portal/ac-approvals/batch` 提交多条 AC 审批，但其中一条 AC 编号非法、缺失显式决定或 `expected_snapshot_sha256` 已过期，或存在未覆盖环境维度而未传 `honesty_gaps_acknowledged=true`
- **THEN** 服务端 MUST 拒绝整批请求（返回 400/409）且零条审批落盘，绝不出现前 N 条归档而后 M 条失败的半成品状态

#### Scenario: Valid atomic batch AC signoff persists all decisions in one commit with Part 11 metadata
- **WHEN** 客户批准人携带匹配的 `expected_snapshot_sha256`、全部显式逐条决定与必要的诚实缺口确认提交 `POST /api/portal/ac-approvals/batch`
- **THEN** 服务端 MUST 在单一原子事务内落盘全部 AC 审批与 Part 11 审计轨迹并返回完整回执列表
