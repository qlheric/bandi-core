# Proposal: v1.8.0 双视角配置、外部只读证据回执接入与轻量供应商准入治理

## Why
经过 DeepSeek Harness（`DeepSeek-V4.1-Flash` `max`）与 Claude Code（`claude-opus-5-5` `high`）双跨族架构交叉评审并回源核实，确立了 `bandi-core` 同时服务**乙方交付 FDE**与**甲方治理 FDE**的三层演进架构（不变内核 + 双视角侧挂配置 + 松耦合生态插槽）。在 `v1.8.0` 中优先落地前两大插槽，确保零第三方新增依赖、零破坏既有 `engagement.json` / `events.jsonl` / `fde-api-v1.0.schema.json` 23 项必填契约，并全部闭合双跨族评审指出的 8 项 P0 风险。

## What Changes
1. **独立双视角侧挂配置（`operating-profile.json`，绝不修改 `engagement.json`）**：
   - 在 `v2/fde/vendor_governance.py` 管理 `<engagement_dir>/operating-profile.json`（`operating_mode`: `delivery` / `buyer_governance` / `hybrid`；`compliance_profile`: `standard` / `alcoa_plus` / `finance_strict`；`vendor_gate_required`: 默认 `false`）；
   - 未配置时读路径零写盘返回缺省值，保证全部 `v1.0–v1.7` 现有项目行为与 Portal 快照 SHA 100% 零回归。
2. **外部标准化只读回执接入层（`v2/fde/external_receipts.py`）**：
   - 买方冻结基准登记表（`trusted-benchmarks.json`）：登记 `benchmark_id`、`scenario`、`split`、`dataset_sha256`、`manifest_sha256`（64-hex 非空）、`task_count` 与买方 `gate_policy`；
   - 原生验真并不可变落盘 **`DataQualityReceipt v1.0`**（精准对齐 `zhclean` 真实产出：`schema_version="1.0"`, `receipt_type="DataQualityReceipt"`, `verdict ∈ {PASS,WARN,BLOCK}`, `counts.{green,yellow,red,total_cells,auto_fixed,flagged,blocked,cross_column_violations}`，一致性复算、`dry_run=true` 不算完成清洗、剥离 `cross_column_findings` 原始 PII 与宿主机绝对路径、`rollback_commands` 绝不执行）；
   - 原生验真并不可变落盘 **`VendorEvalReceipt v1.0`**（精准对齐 `zh-agent-bench` 真实产出：`schema_version="vendor_eval_receipt/1.0"`, 多候选 `candidates[]` 强制指定唯一 `candidate_id` 防串台、`redline_violations` 真实对象结构含 `infra_unverified`、逐条 `records` 指标与红线复算、强比对买方冻结基准与 `split=="blind"`、禁止 `reference`/`synthetic` 与截断 `limit`、剥离 `task_catalog` 盲测原文与 `records` 答案明文）；
   - 输出三态可信状态（`verified` / `unverified` / `rejected`），每次读取与门禁评估重算磁盘原始字节 SHA-256；绝不写入 `eval-runs/`、绝不自动覆盖 AC、绝不触动 `l3_acceptance=false`。
3. **轻量级候选/供应商准入治理与独立门禁（`v2/fde/vendor_governance.py` + `v2/fde/api.py` + HTTP/CLI/`fde-ui`）**：
   - 登记候选/供应商提交（`submission_id`, `vendor_id`, `candidate_id`, `artifact_sha256`, `benchmark_id`）、强主键 `(engagement_id, vendor_id, candidate_id, receipt_sha256)` 不可改绑防串台、独立复核人 SoD 裁决（`admitted` / `conditional` / `returned`，要求 `fde_lead`/`tenant_admin` 且禁自审，镜像复用 `events.jsonl` 既有合法事件 `signoff.recorded`/`decision.recorded`）；
   - 在 `delivery_gates` 追加独立 `vendor_admitted` / `vendor_blockers`（仅当 `vendor_gate_required=true` 时才参与 `release_ready` 阻断，不改既有 5 键语义与 `client_approved`）；
   - 所有 HTTP 路由挂于 `/api/fde/engagements/{eid}/...`（强制 `_check_engagement_scope` + 请求体字节上限、禁宿主机任意路径、Portal-only 404），同步新增 CLI、升级 `scripts/check_fde_schema_sync.py` 双向检查可选子域，并在 `fde-ui` 落地沉稳金属质感 `VendorGovernancePanel.tsx`。
4. **Non-Goals**：
   - 不在客户 Portal（18087）混入多供应商登录/上传；不 `import zhclean` / `zh_agent_bench`；不修改 `l3_acceptance=false` 诚实边界；ALCOA+ 合规包与模板资产包留待 `v1.9.0`。
