# Proposal: L3 独立复核签认入口（SoD + 证据哈希绑定 + 事件链反向对账）

## Why
- 进入真实业务实战试点（Stage 0）前，D-019 真实度阶梯的 `L3` 仅支持手工放 `l3-acceptance.json` 且口径硬绑定 `dba_reviewed=true`，缺少带权限与防自审的正式签认通道，也无法诚实区分「数据库回放（强制独立 DBA 复核）」与「非数据库 AI 工作流/投研/合规回放（独立领域 QA/架构师复核，`dba_reviewed=false`）」。

## What Changes
1. 在 `v2/fde/change_quota_realism.py` 新增 `record_l3_acceptance(...)` 与增强读时校验 `_check_real_l3_acceptance(...)`：
   - 区分 `review_track`：`db_replay`（强制 `reviewer_role="independent_dba"` 且 `dba_reviewed=True`）与 `domain_replay`（允许 `independent_qa`/`independent_architect`/`independent_domain_reviewer`，诚实保持 `dba_reviewed=False`）；
   - 硬前置校验：项目已激活（非 `draft`）、ARD 已锁定、显式声明 `sanitization_verified=True`、存在未作废 `replay_evidence_id` 且其 64 位 `sha256` 与入参精确匹配、绑定 64 位 `replay_dataset_sha256`；
   - SoD 职责分离（NFKC + 本地别名同人归一化）：仅 `fde_lead`/`tenant_admin` 可落签 `approved_by`，且独立复核人 `reviewer` 严禁与 `submitted_by` 或 `approved_by` 为同一身份；
   - 镜像入链与防篡改：`signoff.recorded`（`scope="deliverable"`, `target=f"l3-acceptance:{eid}"`）写入 `events.jsonl`（落盘失败原子回滚），读时反向核验 `events.jsonl` 哈希链 + Evidence 未作废与哈希一致（任意一环失效即 fail-closed 退回 `l3_acceptance=False`）。
2. 暴露 HTTP `POST /api/fde/engagements/{eid}/l3-acceptance`（scope + `can_emergency_lead` + Portal-only 404）与统一 CLI `fde l3-accept`。
3. 扩展 `airgap_ops.py:verify_and_restore_drill` 核验恢复后的 `l3-acceptance.json` 完整性；保持既有无 `l3-acceptance.json` 项目与所有演示/自举脚本 `l3_acceptance=False` / `l3_real_acceptance_count=0` 零回归。
