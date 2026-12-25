# Bandi FDE v1.9.0 发布说明

> 发布日期：2026-12-25（本地封版，承接 `v1.8.0` `a021934`，与 `v1.8.0` 共同构成经 DeepSeek Harness `DeepSeek-V4.1-Flash (max)` + Claude Code `claude-opus-5-5 (high)` 双跨族架构评审修订通过的双视角与生态兼容闭环）
> 诚实交付边界：`zero_external_customer_data=true`、`l3_acceptance=false`、`dba_reviewed=false`、`l3_real_acceptance_count=0`、`regulatory_certification=false`

## 1. 本版核心交付

1. **ALCOA+ 单文件离线合规证据包（`v2/fde/handover_bundle.py`，复用既有交接包安全原语，拒绝造第二套引擎）**：
   - 新增 `export_compliance_pack` 与 `verify_compliance_pack`，以及统一 CLI `fde compliance-pack-export`（同时注册别名 `export-compliance-pack`）与 `fde compliance-pack-verify`；
   - 严格区分受众视图（`audience="client"` 默认剥离内部证据、明文 DRI 邮箱与宿主机绝对路径；`audience="internal_review"` 用于内部复核），输出离线零外链零 `<script>` HTML（复用 `handover_report._esc` / `_INLINE_CSS`）+ 规范化 `compliance-evidence.json` + `events.jsonl`（若存在）+ `manifest.json` 逐文件 SHA-256 与整包 `bundle_sha256`；
   - 闭合「仅哈希正文区」盲区：`verify_compliance_pack` 校验 ZIP 全量 HTML/JSON/事件链逐字节 SHA-256、禁止未声明夹带成员、校验零 `<script>` 与零 `http(s)://` 外链，并在全包各处诚实声明 `regulatory_certification=false`、`l3_acceptance=false`、`dba_reviewed=false`（ALCOA+ 九维证据索引，不构成监管机构合规认证）。
2. **框架无关便携知识资产包（`v2/fde/template_store.py`，纯 JSON + JSONL + Markdown + SHA-256，零第三方/底层 AI 框架绑定）**：
   - 新增 `export_template_pack` 与 `import_template_pack`，以及 CLI `fde template-export` 与 `fde template-import`；
   - 导出包包含机器真源 `templates.jsonl` + 人类可读 `templates/<id>@<ver>.md` + 逐文件 SHA-256 `pack-manifest.json`（不引入第三方 YAML 库、不污染 `pyproject.toml` / `uv.lock`）；
   - 导入强安全护栏：全量内存预校验（哈希/契约/无额外文件/跨目录穿越拦截）、复用 `template_lifecycle` 的 PII 扫描拦截（邮箱/手机号/身份证/宿主机路径任一命中即原子拒绝、零写盘）、强制降级 `level="pattern"` 并清零外部 `reuse_evidence`（原外源段位与计数记入 `provenance`，杜绝伪造 `certified_solution` 或外部自证跳过本地两阶段晋升）、同版本 `version_conflict` fail-closed 拒覆盖。
3. **备份与恢复演练外部回执核验 + 离线展示页与 5 分钟 Demo 同步**：
   - `v2/fde/airgap_ops.py:verify_and_restore_drill` 扩展核验恢复后的 `operating-profile.json`、`vendor-governance/{trusted-benchmarks,submissions}.json` 以及每个 `external-receipts/raw/<sha>.json` 的逐字节 SHA-256，磁盘篡改任意 1 字节即 fail-closed 拦停；
   - `scripts/demo_v14_sandbox.py` 同步自动生成并离线验真 `artifacts/compliance-pack-<eid>.zip` 与 `artifacts/template-pack-builtins.zip`（保持 15 步兼容与零宿主机路径/邮箱脱敏摘要）；
   - 同步更新离线 [`docs/showcase/index.html`](showcase/index.html)（`v1.9.0` 里程碑与零外链守卫）及私有化运维总册 [`docs/fde-privatization-operations-handbook.md`](fde-privatization-operations-handbook.md) §6.8。

## 2. 推送前双跨族代码复审清零表（DeepSeek-V4.1-Flash `max` + Claude `Opus 5.5` `high`）

在推送远端前，针对 `50d13d9..a7b6e17` 全部 35 个增量文件执行了独立双跨族只读代码复审，经逐行源码核实后 **100% 清零全部实证 P0/P1 项**：

| 级别 | 问题摘要 | 修复落点与闭环回归 |
|---|---|---|
| P0 | 客户端合规证据包夹带原样 `events.jsonl`、原始 `evidence_index.ref` 宿主机路径与 `solution-manifest.json` 内部邮箱 | `v2/fde/handover_bundle.py`：`client` 受众改为脱敏 `events-summary.json`、`engagement` 白名单、`ref` 剥离宿主机路径、脱敏 `updated_by`；`verify_compliance_pack` 补全受众白名单、畸形 JSON 异常包装与 `javascript:/on*=/协议相对` 检查 |
| P0 | 外部回执仅校验 `raw/<sha>.json` 哈希而轻信可变 `summaries/*.json`，且 `submissions.json` 缺少事件链反向对账 | `v2/fde/external_receipts.py` + `v2/fde/vendor_governance.py`：`verify_external_receipt_integrity` 改为从 `raw` 全量重算比对摘要；`evaluate_vendor_gate` 强制对 `admitted` 提交反向核验 `events.jsonl` 哈希链 `signoff.recorded` 与 SoD |
| P0 | 同一多候选回执连续导入不同候选时按单一 `<sha>.json` 覆写摘要导致跨候选串台 | `v2/fde/external_receipts.py` + `vendor_governance.py`：摘要按 `(sha, candidate_id, source_id)` 分文件落盘并按三元组去重；`bind`/`adjudicate`/`evaluate_vendor_gate` 强绑 `candidate_id` 与冻结数据集哈希 |
| P0 | 模板资产包 PII 正则弱于 `template_lifecycle` 且扫描早于剥离 `reuse_evidence`，既可绕过又误杀含 `verified_by` 的真实模板 | `v2/fde/template_store.py`：先清外部 `reuse_evidence` 并降级 `pattern`，再对最终落盘对象键+值执行 NFKC 强 PII/宿主机路径扫描；确定性 `source_exported_at` + 脱敏 `imported_by_ref` 恢复幂等重放 |
| P1 | 多模板导入中途冲突留半成品、ZIP 炸弹依赖头声明、演练未闭环校验 index↔summary↔raw、锁路径未复用到全仓 `.fde.lock`、`events.jsonl` 写盘失败无回滚、`DataQualityReceipt` `backup_checksum_missing` 不可达与 `counts` 算术未复算、买方 `max_p95_latency_ms`/`max_infra_error_rate` 未严格执行、`list_engagements` 未对齐 `vendor_gate`、HTTP 回执 1 MiB 截断与 Schema 守卫缺可选入必填拦截 | 全部在对应模块逐项闭合，并在 `test_fde_v18`（新增 `test_v18_cross_family_review_hardening_guards`）与 `test_fde_v19` 补齐 100% 阴性回归测试 |

## 3. 复审加固后全仓 9 步端到端验证证据（2026-12-25T19:52:54+08:00）

| # | 验收项 | 命令 | 实测结果 |
|---|---|---|---|
| 1 | 全仓单元测试 | `uv run pytest tests/unit/ -q` | **3,601 passed, 0 failed, 4 skipped**（529.28s） |
| 2 | 真机 Chrome 端到端测试 | `uv run pytest tests/e2e/ -q` | **7 passed, 0 failed**（32.60s） |
| 3 | 15 步零外部数据内部自举 | `uv run python scripts/smoke_v13_internal_dogfood.py` | **15/15 PASS**（`l3_acceptance=false`, `dba_reviewed=false`, `l3_real_acceptance_count=0`） |
| 4 | 100 项目规模/并发锁序/R4 压测 | `uv run python scripts/stress_v16_concurrency_recovery.py` | **PASS**（D-031 索引 `45.47ms` vs 文件直读 `1,456.27ms` 提速 **32.0×**，6 线程 30 并发 0 错 0 死锁，哈希链完好） |
| 5 | 隔离 PG16 Docker 反事实联调 | `uv run python scripts/smoke_v06_counterfactual_pg_docker.py` | **PASS**（port `56433`，`3335.15 → 604.55` **`-81.87%`** cost，`Seq Scan → Index Scan`） |
| 6 | 双前端生产构建 | `fde-ui` & `fde-portal` `npm run build` | `fde-ui` **45 modules（0 errors）**；`fde-portal` **32 modules（0 errors）** |
| 7 | 五项静态/制度/契约/供应链/Schema 门禁 | `verify` / `check_contract_drift` / `touchstone` / `check_supply_chain` / `check_fde_schema_sync` | **5/5**、**48/48**、**0 命中**、**5/5**、**三方 0 漂移（required=23 / EngagementDetail=26 / EngagementView=11）** |
| 8 | 一键上线前预检 | `uv run python scripts/fde.py --json preflight` | **`ready=true`，exit 0**（7 pass, 2 warn, 0 fail；`l3_real_acceptance_count=0`） |
| 9 | 需求追踪门禁与 OpenSpec 归档 | `dev_gate.py --only requirements` & `openspec archive` | 复审加固提交后全绿复核 + 活规格已归档合并 |
