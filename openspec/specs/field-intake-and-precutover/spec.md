# field-intake-and-precutover Specification

## Purpose

修复只读仓库摄取中的多语言符号饿死、协作文档漏扫与代码路由零提取缺陷（D-007），拔雷移植净化版多源摸底雷达（去 SQLite 明细抽样、zhclean 可选降级、去硬编码 ROI），并沉淀持久化 Pre-Cutover 必答门禁卡与四行业现场追问 Skill/Rubric 资产包。

## Requirements

### Requirement: Balanced Multi-Language Symbols, Priority Docs, and Code Route Extraction in Repo Intake
`v2/fde/repo_intake.py` SHALL 根治 `D-007` 三处 Day-1 摸底盲区：对混合语言仓库执行按语言桶均衡的只读代码符号提取（防止 Python 文件吃光额度导致前端 TS/TSX/JS/JSX/Vue 0 符号）；将 `AGENTS.md`、`CLAUDE.md`、`HANDOFF*.md`、`briefs/**`、`sops/**` 与 `runbook*.md` 纳入优先文档及跨文档口径冲突扫描；静态只读提取 FastAPI/Flask/Express/Spring 代码路由并输出结构化接口候选（写路由候选明确标识需补 `approval_policy`，绝不绕过写门禁）。

#### Scenario: Heavy Python repo does not starve frontend TypeScript or React symbols
- **WHEN** 目标仓库同时包含超过 1,000 个 Python 函数定义与若干 `.tsx`/`.ts` 前端组件文件并执行 `intake_repo`
- **THEN** `code_symbols_summary` MUST 同时包含后端 `.py` 与前端 `.ts`/`.tsx` 符号且标明 `coverage_balanced=true`，前端符号数绝不为 0

#### Scenario: AGENTS.md and briefs documents participate in cross-doc conflict detection
- **WHEN** 仓库根目录 `AGENTS.md` 与 `briefs/delivery-brief.md` 对同一 SLA 响应时限声明不同数值（如 `4小时` vs `24小时`）并执行 `intake_repo`
- **THEN** 两份文档 MUST 进入 `raw_sources_draft` 且 `conflict_signals` MUST 检出该跨文档口径冲突

#### Scenario: FastAPI and Express code routes are extracted as structured interface candidates
- **WHEN** 仓库包含 `@app.get("/api/orders")`、`@router.post("/api/orders/approve")` 或 Express `router.get("/health", ...)` 且无 OpenAPI JSON 文件
- **THEN** `intake_repo` MUST 在 `system_interface_candidates` 中抽出对应路由（含 `http_method`、`route_path` 与 `detected_access_mode`），且在 `apply=true` 时严守 `context_ledger` 写接口审批底线不旁路绕过

### Requirement: Defused Multi-Source Intake Radar Without SQLite Row Sampling or Hardcoded ROI
`v2/fde/intake_radar.py` SHALL 提供净化版多源只读摸底雷达：SQLite 仅做只读无痕 Schema/行数/疑似 PII 列名探测（严禁抽样明细行），并对 `.db`/`.sqlite`/`.sqlite3` 豁免 32 MB 整文件大小上限（限定表数上限、只读 `PRAGMA` 且跳过整文件 SHA-256 读盘），仅对非 SQLite 文本数据文件保留 32 MB 上限；`zhclean` 可选平滑降级；立项 5 件套无硬编码 ROI 与明文 PII 泄露。

#### Scenario: SQLite radar inspects schema only without reading or exporting row values
- **WHEN** 对包含敏感明细行数据的 `.sqlite` 数据库执行 `run_radar_data`（且环境中未安装 `zhclean`）
- **THEN** 雷达 MUST 仅通过只读无痕模式读取表名、列名、总行数与敏感列类别并输出 `data_radar_card.json`，绝不导出 CSV 明细行或回显任何单元格原值，且缺失 `zhclean` 时平滑降级成功

#### Scenario: Docs radar detects four SOP hazard classes with zero plaintext PII leak
- **WHEN** 对包含同名多版本/作废混排、空白不可解析文件、缺元数据文档及含手机号/邮箱文本的文档目录执行 `run_radar_docs`
- **THEN** 报告 MUST 准确归类四类隐患与综合红黄绿就绪度，且报告文件中绝不出现原始手机号或邮箱明文

#### Scenario: Five-piece discovery pack contains no hardcoded ROI estimates and never auto-locks ARD
- **WHEN** 以 `industry="manufacturing_erp"` 或 `"creative_studio"` 执行 `run_discover_pack`
- **THEN** 输出的立项 5 件套 MUST 不包含硬编码美元/百分比假 ROI 数值、明确标示 `requires_human_ard_lock=true`，且 03 模板仅保留待客户填报的参数占位结构

#### Scenario: Large SQLite database over 32 MB succeeds with metadata-only read-only scan
- **WHEN** 对体积超过 32 MB 的 `.db`/`.sqlite` 文件执行 `run_radar_data`
- **THEN** 雷达 MUST 不触发 `file_too_large`，在不读取业务明细行且不做整文件哈希读盘的前提下完成表结构、行数与疑似 PII 列名只读画像

### Requirement: Persistent Pre-Cutover Mandatory Checklist and Four-Industry Field Rubric Skill
系统 SHALL 为每个项目维护双模持久化的切服前必答门禁卡（`pre-cutover-checklist.json`，内置 `D-075`/`D-078a`/`D-078b`/`D-073`/`D-066` 5 项必答门禁，支持 CLI/HTTP 读写与四态评估），内部工作台发布管理视图 MUST 展示与后端同源的只读 `Pre-Cutover 5 项门禁卡` 状态面板；仓内沉淀便携 Skill 与四行业现场追问 Rubric 包。

#### Scenario: Incomplete pre-cutover checklist reports explicit blocking items
- **WHEN** 项目仅完成部分 Pre-Cutover 门禁勾选或尚未填写并查询切服前就绪态
- **THEN** 系统 MUST 返回 `ready_for_cutover=false` 及逐项未完成清单（含对应 `D-075`/`D-078`/`D-073`/`D-066` 编码与提示）；全部必答项确认并附证据引用（或填写显式豁免理由）后返回 `ready_for_cutover=true`

#### Scenario: Corrupt pre-cutover checklist fails closed and respects HA roundtrip
- **WHEN** `pre-cutover-checklist.json` 文件损坏，或在 `sqlite_ha` 零共享盘模式下迁移/读回
- **THEN** 损坏时系统 MUST fail-closed 判定 `status="corrupt"` 与 `ready_for_cutover=false`；HA 模式下读写与 `export_engagement_to_files` MUST 与 File-First 100% 一致

#### Scenario: Four-industry interview rubric and cutover skill exist in portable skills directory
- **WHEN** FDE 或外部强 Agent 加载 `skills/bandi-field-discovery-and-cutover/`
- **THEN** 目录 MUST 提供完整 `SKILL.md` 与覆盖原画创意、硬件制造 ERP、传统 Java 政企与强监管金融医药四行业的现场追问与 Pre-Mortem 话术 Rubric 文档

#### Scenario: Workbench AdminView renders Pre-Cutover 5-item readiness status card
- **WHEN** FDE 打开项目发布管理视图（`AdminView`）
- **THEN** 页面 MUST 加载并只读展示 5 项 Pre-Cutover 必答门禁状态灯与就绪结论（未填写/部分完成/全部通过/配置损坏）
