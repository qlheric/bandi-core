## ADDED Requirements

### Requirement: Top-Level Boss Plain vs Audit Perspective Switch
客户门户（`fde-portal`）SHALL 将「老板白话 / 审计视图」双视角提升至顶层全局状态：在「老板白话」视角下 MUST 隐藏所有 3 字母内部卡片码（如 `STG`/`NXT`/`GOL`/`EVD`）、内部英文枚举（如 `full_prod_mirror`）与原始内部错误码，优先回答“交付了什么 / 哪些已验哪些未验 / 要我确认什么 / 确认后怎样”；在「审计视图」下完整保留 64 位 SHA-256、Part 11 三要素与离线验真指引。

#### Scenario: Boss plain view hides internal 3-letter codes while audit view preserves full hashes
- **WHEN** 客户在门户顶栏切换「老板白话」与「审计视图」
- **THEN** 「老板白话」视角 MUST 不渲染 `STG`/`GOL`/`EVD` 等内部编码与裸英文枚举；切换至「审计视图」后 MUST 展示完整 64 位 SHA-256 与技术校验详情

### Requirement: In-Memory Review Draft Bag With Concurrent Snapshot Reconciliation and Atomic Batch Signoff
客户门户验收页 SHALL 提供纯内存审阅草稿袋（严禁写入 `localStorage`），允许客户批准人逐条标记「认可」或「驳回（必填原因）」暂存待签清单，绝不提供“一键全选同意”；当 SSE 通知存在新快照并由用户触发刷新时，`reconcileDraftOnRefresh` MUST 逐条比对 AC 内容及关联证据指纹，保留未变动 AC 的暂存批注并仅将变动项标为需重核；客户在草稿袋点击统一确认提交时 MUST 经单次确认弹窗调用 `POST /api/portal/ac-approvals/batch`（带 `expected_snapshot_sha256` 与必要的 `honesty_gaps_acknowledged`）完成单事务原子批签。

#### Scenario: Concurrent snapshot refresh preserves unchanged AC draft decisions and flags modified ACs
- **WHEN** 客户批准人在草稿袋暂存 `AC-1` 认可与 `AC-2` 驳回理由后，新快照仅修改了 `AC-2` 的关联证据而未改 `AC-1`，客户点击刷新核对最新版
- **THEN** `reconcileDraftOnRefresh` MUST 保留 `AC-1` 的暂存批注、将 `AC-2` 移出已核草稿并醒目标注“内容已更新，请重新审阅”，且全程 `localStorage` 零写入

#### Scenario: Draft bag submits atomic batch signoff with explicit honesty acknowledgment when gaps exist
- **WHEN** 客户批准人在存在未覆盖环境维度的项目中，通过草稿袋提交多条显式 AC 决定
- **THEN** 统一确认弹窗 MUST 要求勾选诚实缺口确认后方可提交，并一次性发送 `POST /api/portal/ac-approvals/batch` 锁定当前 `snapshot_sha256`
