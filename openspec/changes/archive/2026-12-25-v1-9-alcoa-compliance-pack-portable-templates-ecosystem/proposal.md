# Proposal: v1.9.0 ALCOA+ 离线合规审计包、框架无关知识资产包与全生态 Showcase/Demo 同步

## Why
继 `v1.8.0` 落地独立双视角配置（`operating-profile.json`）、外部只读回执三态验真（`DataQualityReceipt v1.0` & `VendorEvalReceipt v1.0`）与轻量供应商准入治理之后，甲乙双侧生态闭环仍缺最后两块后段拼图：
1. 面向医药/金融/国央企审计官的一站式离线 ALCOA+ 合规证据归档与全包验真；
2. 将只读模板库打包为人类可读、Git 友好、跨客户/跨供应商气隙可迁移的框架无关知识资产包（同时严防外部包伪造 `certified_solution` 或注入 PII）。

## What Changes
1. **ALCOA+ 离线合规审计证据包（复用 `v2/fde/handover_bundle.py` 与 `handover_report.py` 原语）**：
   - 新增 `export_compliance_pack` 与 `verify_compliance_pack`，100% 复用既有脱敏、防 XSS、防 Zip Slip/Bomb 与 `events.jsonl` 哈希链核验原语；
   - 显式区分 `audience`（默认 `client` 剔除内部证据与明文邮箱；可选 `internal_review`），输出 ALCOA+ 九维证据索引矩阵（诚实标注非监管机构认证且保持 `l3_acceptance=false`、`dba_reviewed=false`）；
   - 将全量 `compliance-report.html`（零外链零 `<script>`）、`compliance-evidence.json`、`events.jsonl` 与外部回执脱敏摘要纳入 `bundle-manifest.json` 逐文件 + 整包 SHA-256 离线验真；
   - 接线统一 CLI `fde compliance-pack-export`（兼容别名 `export-compliance-pack`）与 `fde compliance-pack-verify`。
2. **框架无关便携知识资产包导入导出（扩展 `v2/fde/template_store.py`，纯标准库零新依赖）**：
   - 新增 `export_template_pack` 与 `import_template_pack`：以规范化 JSON + JSONL 作为机器真相源（避免自造 YAML 解析器歧义与第三方依赖），配套人类可读 Markdown 审阅页与 `pack-manifest.json` SHA-256 清单；
   - 导入采用全量内存预校验 + PII 守卫（拦截邮箱/手机号/身份证号）+ **强制降级 `level="pattern"`** + **外部复用证据绝不计入本地晋升** + 不可变防覆盖（`version_conflict` fail-closed）；
   - 接线统一 CLI `fde template-export` 与 `fde template-import`。
3. **备份恢复演练覆盖与全生态 Showcase/Demo 同步**：
   - 扩展 `v2/fde/airgap_ops.py:verify_and_restore_drill`，对恢复沙箱内的 `operating-profile.json`、`vendor-governance/*.json` 与 `external-receipts/raw/<sha>.json` 执行字节级 SHA-256 验真；
   - 扩展 `scripts/demo_v14_sandbox.py` 顺手生成并离线验真 ALCOA+ 合规包与模板资产包（保持 15 步兼容与零路径/零邮箱脱敏），更新离线 `docs/showcase/index.html`、`pyproject.toml`、`README.md` 与运维总册。
