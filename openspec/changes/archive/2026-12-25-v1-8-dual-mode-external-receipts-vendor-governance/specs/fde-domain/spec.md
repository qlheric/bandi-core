## ADDED Requirements

### Requirement: 独立双视角配置与外部标准化只读回执验真存证（v1.8.0）
系统 MUST 通过独立侧挂文件 `operating-profile.json` 管理 `operating_mode`、`compliance_profile` 与 `vendor_gate_required`（缺省 `false` 且不修改 `engagement.json`），并提供 `v2/fde/external_receipts.py` 不可变接入 `DataQualityReceipt v1.0` 与 `VendorEvalReceipt v1.0`，杜绝自报伪造、PII 泄露与盲测题面泄露。

#### Scenario: 外部只读回执三态验真与原始 PII/盲测题面剥离
- **WHEN** 导入真实 `zhclean` `DataQualityReceipt v1.0` 或 `zh-agent-bench` `VendorEvalReceipt v1.0` 原始字节
- **THEN** 系统 MUST 先按原始字节计算不可变 64 位 SHA-256 落盘并在每次读取时重算验真；`DataQualityReceipt` MUST 按 `PASS/WARN/BLOCK` 与真实 `counts` 复算一致性、剥离 `cross_column_findings` 明文 PII 且对 `dry_run=true` 标记未完成清洗；`VendorEvalReceipt` MUST 强制唯一 `candidate_id`、剥离 `task_catalog` 与答案明文、逐条重算 `records` 指标/红线并比对买方冻结基准哈希与 `split=="blind"`；未命中冻结基准、使用 `dev`/`reference`/`synthetic`、存在 `infra_error` 或被截断的回执 MUST 判为 `unverified` 或 `rejected`，绝不自动放行，且绝不写入 `eval-runs/` 或改写 `l3_acceptance=false`。

### Requirement: 轻量候选/供应商准入治理与零回归独立门禁（v1.8.0）
系统 MUST 在 `v2/fde/vendor_governance.py` 提供挂于 `/api/fde/engagements/{eid}/...` 的供应商提交、回执绑定与独立复核裁决闭环（API + CLI + `fde-ui`），并通过独立门禁守卫保证旧项目零回归与三方 Schema 同步。

#### Scenario: 强主键防串台、SoD 独立裁决与旧项目零回归
- **WHEN** 在某 Engagement 下登记冻结基准与供应商提交、绑定回执并由 `fde_lead`/`tenant_admin` 搭配独立复核人执行 `admitted`/`conditional`/`returned` 裁决
- **THEN** 同一 `(receipt_sha256, candidate_id)` MUST 不可改绑至其他 `vendor_id`；提交者自批或未达 `verified` 状态的回执 MUST 被拒绝 `admitted`；裁决摘要 MUST 复用 `events.jsonl` 既有合法事件类型入链而不破坏旧离线验真器；当 `vendor_gate_required=false`（全部既有项目默认值）时，`delivery_gates.release_ready` 与 `release_blockers` MUST 与升级前完全一致；`scripts/check_fde_schema_sync.py` MUST 同时校验 23 项必填字段与 v1.8 新增可选子域的三方一致性。
