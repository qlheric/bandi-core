# harness-delivery-closure Specification

## Purpose

定义班底 Harness 会话从待复核产物（`awaiting_review`）经独立双人四眼（SoD）与 `events.jsonl` 哈希链签收晋升为正式交付证据（`Evidence`），以及直接导出标准离线防篡改补丁交接包（`bandi-patch-handoff-pack/1.0`）直连 `bandi apply-pack` 的最后一公里闭环契约。

## ADDED Requirements

### Requirement: Four-Eyes Promotion of Harness Sessions to Formal Evidence
系统 SHALL 提供受双人四眼（SoD）与 `events.jsonl` 哈希链门控的晋升接口（`promote_harness_session_to_evidence`）：仅当 `session.phase == "awaiting_review"`、`verification_summary.passed is True`、复核人身份经归一化后与会话发起人不同（`reviewer_actor != session.actor`），且最新跨家族盲审结论不为 `changes_requested` 时，方可先写入 `signoff.recorded` 事件再登记正式 `Evidence`，并将 `session.phase` 标记为 `promoted`。

#### Scenario: Same-actor self-promotion or failed verification is rejected fail-closed
- **WHEN** 会话发起人尝试自批晋升，或目标会话的 `verification_summary.passed` 为 `false`、最新跨家族盲审为 `changes_requested`
- **THEN** 系统 MUST 返回 `sod_violation`、`verification_not_passed` 或 `blind_review_not_approved` 错误，严禁写入 `Evidence` 或修改会话阶段

#### Scenario: Independent reviewer promotes verified session with honest evidence fidelity
- **WHEN** 与会话发起人不同身份的独立复核人对洁净重验通过的 `code_patch` 或 `noncode_eval` 会话发起晋升
- **THEN** 系统 MUST 在 `events.jsonl` 记录 `signoff.recorded` 锚点并登记正式 `Evidence`；仅当 Tier-1 容器实测通过或非代码确定性试点零红线通过时 `verified_by_runner` 方可为 `true`，否则 MUST 诚实标为 `false`

### Requirement: Offline Verifiable Patch Handoff Pack Export From Promoted Harness Sessions
系统 SHALL 提供从已四眼晋升的 `code_patch` Harness 会话导出离线防篡改补丁交接包的能力（`export_harness_session_patch_pack`），严格复用既有 `bandi-patch-handoff-pack/1.0` 清单、应用前后 64 位 `file_hashes` 与 `apply-safe.sh`/`apply-safe.ps1` 脚本，并在导出前交叉校验 `events.jsonl` 最新签收事件、补丁路径集合与 SHA-256 完整性，导出产物 MUST 能直接通过 `verify_patch_handoff_pack` 与 `bandi apply-pack --dry-run`。

#### Scenario: Unpromoted session cannot export patch handoff pack
- **WHEN** 调用方对尚未完成独立四眼晋升（无 `signoff.recorded` 锚点）的 Harness 会话请求导出补丁交接包
- **THEN** 系统 MUST 以 `sod_approval_required` fail-closed 拒绝导出

#### Scenario: Promoted code_patch session exports pack verifiable by bandi apply-pack
- **WHEN** 已完成四眼晋升的 `code_patch` 会话导出补丁交接包并送入 `verify_patch_handoff_pack` 与 `bandi apply-pack --dry-run`
- **THEN** 离线验签与试应用 MUST 全部返回通过，原目标仓未被修改，且篡改包内 `patch.diff` 后验签 MUST 失败
