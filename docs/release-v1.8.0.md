# Bandi FDE v1.8.0 发布说明

> 发布日期：2026-12-25（本地封版，承接 `v1.7.0` `50d13d9`，完整落实 DeepSeek Harness `DeepSeek-V4.1-Flash (max)` + Claude Code `claude-opus-5-5 (high)` 双跨族架构评审全部 8 项 P0 护栏）
> 诚实交付边界：`zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`

## 1. 本版核心交付

1. **独立双视角侧挂配置（`operating-profile.json`，零侵入 `engagement.json`）**：
   - 在 `v2/fde/vendor_governance.py` 管理 `<engagement_dir>/operating-profile.json`（`operating_mode`: `delivery` / `buyer_governance` / `hybrid`；`compliance_profile`: `standard` / `alcoa_plus` / `finance_strict`；`vendor_gate_required`: 默认 `false`）；
   - 不改动 `models.Engagement` 7 字段与 `engagement.json`，未配置时零写盘返回缺省值，保证 `v1.0–v1.7` 全部项目与客户 Portal 快照 100% 零回归。
2. **外部标准化只读回执验真存证层（`v2/fde/external_receipts.py`，零第三方依赖、零 `import zhclean`/`zh_agent_bench`）**：
   - **买方冻结基准登记表（`trusted-benchmarks.json`）**：不可变登记 `benchmark_id`、`scenario`、`split`、`dataset_sha256`、`manifest_sha256`、`task_count` 与买方 `gate_policy`，彻底消除未签名自报回执的信任真空；
   - **原始字节不可变落盘 + 读时重算 SHA-256**：先按原始导入字节（上限 2 MiB）计算 64 位 SHA-256 写入 `external-receipts/raw/<sha>.json`，每次读取与门禁评估均重算磁盘字节哈希，篡改任意 1 字节立即 fail-closed 判 `corrupt`；
   - **`DataQualityReceipt v1.0`（精准对齐 `zhclean` v2.0 真实契约）**：校验 `schema_version=="1.0"`、`receipt_type=="DataQualityReceipt"`、`verdict ∈ {PASS,WARN,BLOCK}` 与 `counts` 8 键一致性复算；`dry_run=true` 不算已完成清洗；彻底剥离 `cross_column_findings` 中的原始 PII（身份证/姓名/主键）与宿主机绝对路径；动态只读挂接至 `Data Opportunity Map`；
   - **`VendorEvalReceipt v1.0`（精准对齐 `zh-agent-bench` v2.0 真实契约）**：校验 `schema_version=="vendor_eval_receipt/1.0"`、多候选强制显式指定 `candidate_id`、真实对象型 `redline_violations`（`fabricated_citation` / `obsolete_sop_adoption` / `critical_risk_missed` / `ungrounded_fabrication` + `infra_unverified`）、逐条重算 `records` 指标防篡改与 `limit` 截断、按买方冻结基准重评三态可信状态（`verified` / `unverified` / `rejected`）、彻底剥离 `task_catalog` 盲测原文与答案明文；绝不写入 `eval-runs/`、绝不自动覆盖 AC、绝不改写 `l3_acceptance=false`。
3. **轻量候选/供应商准入治理与零回归独立门禁（`v2/fde/vendor_governance.py` + `v2/fde/api.py` + HTTP + CLI + `fde-ui`）**：
   - 强主键 `(engagement_id, vendor_id, candidate_id, receipt_sha256)` 不可改绑防跨供应商串台；
   - 强制 SoD 职责分离：仅 `fde_lead` / `tenant_admin` 可裁决，禁止提交人自批，`admitted`（绿灯准入）强制独立复核人（`reviewed_by != adjudicator != submitted_by`）且回执达 `verified`（盲测 + 零红线 + 零 infra 错误 + 非 `reference`/`synthetic`）；
   - 裁决摘要镜像复用 `events.jsonl` 既有合法事件 `signoff.recorded`（`scope="deliverable"`），100% 兼容封闭 6 项 `EVENT_TYPES` 与旧版离线验真器；
   - 在 `delivery_gates` 追加独立 `vendor_gate_required` / `vendor_admitted` / `vendor_blockers`（不碰 `client_approved`；旧项目 `vendor_gate_required=false` 时 `release_ready` 与 `release_blockers` 100% 零变化）；
   - 7 条 HTTP 路由全部挂于 `/api/fde/engagements/{eid}/...`（强制 `_check_engagement_scope`、禁宿主机路径、Portal-only 404），新增 7 条统一 CLI 子命令（`profile-set` / `benchmark-register` / `receipt-import` / `vendor-submit` / `vendor-bind` / `vendor-adjudicate` / `vendor-status`），升级 `scripts/check_fde_schema_sync.py` 双向核验可选子域与 Portal 隔离红线，并在 `fde-ui` 落地 `VendorGovernancePanel.tsx`。

## 2. 验证证据（2026-12-25）

| 验收项 | 命令 | 结果 |
|---|---|---|
| `v1.8.0` 专项 + 核心回归单测（含本机 6,652 行真实 `zh-agent-bench` 回执夹具） | `uv run pytest tests/unit/test_fde_v18_*.py tests/unit/test_fde_api.py tests/unit/test_fde_ui_admin.py tests/unit/test_fde_event_extensions.py tests/unit/test_fde_v15_*.py tests/unit/test_fde_v16_*.py tests/unit/test_fde_v17_*.py -q` | **140 passed, 0 failed** |
| `fde-ui` 生产构建 | `Push-Location fde-ui; npm run build` | **45 modules，0 errors**（805ms） |
| 真机 Chrome E2E | `uv run pytest tests/e2e/ -q` | **7 passed, 0 failed**（26.28s） |
| 制度 / 冻结契约 / 红线 / 供应链 / 三方 Schema | `verify` / `check_contract_drift` / `touchstone` / `check_supply_chain` / `check_fde_schema_sync` | **5/5**、**48/48**、**0 命中**、**5/5**、**required=23 + 3 可选子域 + Portal 隔离 0 漂移** |
| 上线前预检 | `uv run python scripts/fde.py --json preflight` | **`ready=true`，exit 0**（`l3_real_acceptance_count=0`） |
| OpenSpec 活规格 | `OPENSPEC_TELEMETRY=0 openspec archive ...` | 已校验通过并归档合并至主规格 |
