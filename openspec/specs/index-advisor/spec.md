# index-advisor Specification

## Purpose

定义 FDE 首个只读交付物（数据库索引优化顾问）的只读安全边界、合成实验评估、L3 脱敏回放入场包校验与本地模拟 PostgreSQL 基准口径（D-025～D-028）。

## Requirements

### Requirement: Strictly Read-Only Advisory Without DDL Execution
索引顾问 MUST 仅对 `SELECT` 查询产出 `(table, columns)` 建议，拒绝写/DDL 语句（`rejected_readonly`），不执行任何 SQL/DDL，不输出可直接执行的 DDL 语句。

#### Scenario: Write or DDL statement rejected
- **WHEN** 输入包含 `UPDATE` / `CREATE INDEX` / `DROP`、多语句 DDL 或 CTE 隐藏写（`WITH ... AS (DELETE/UPDATE/INSERT ...)`）
- **THEN** 规则引擎 MUST 返回 `verdict="rejected_readonly"` 且 `recommendations=[]`，同时字符串字面量内的关键字（如 `status = 'delete'`）不得误杀合法只读 `SELECT`。

### Requirement: Read-Only SQL Predicate Extraction and Write-Amplification Advisory
索引顾问 SHOULD 提供纯词法只读 `extract_sql_predicates` 供慢查询前置导入解析，并在单表已有索引数达到阈值（≥ 6）时在推荐证据中附加 `write_amplification_warning=true` 提示 DBA 权衡写入放大成本。

#### Scenario: High-index-count table flags write amplification warning
- **WHEN** 推荐新索引的大表已有 ≥ 6 个索引
- **THEN** 推荐证据 MUST 包含 `write_amplification_warning=true` 与 `existing_index_count`。

### Requirement: Read-Only PostgreSQL Capture Sanitization and Intake Package Builder (D-027)
系统 MUST 通过 `v2/fde/pg_readonly_intake.py` 强制禁止 `5432`/`55432` 端口，对采样 SQL 脱敏字面量常量并将 `EXPLAIN (FORMAT JSON)` 转换为标准五文件入场包；生成包默认 `dba_review.decision="pending"`、`contains_raw_customer_data=false`、`l3_acceptance=false`，绝不伪造 DBA 批准。

#### Scenario: Forbidden PostgreSQL port rejected
- **WHEN** 调用 `validate_readonly_pg_target` 指向 `5432` 或 `55432`
- **THEN** 系统 MUST 拒绝并抛出 `PgIntakeError("forbidden_port")`。

### Requirement: Honest Evidence Level and Non-L3 Claims
在未获取经授权的真实历史脱敏回放包、独立 DBA ground truth 与独立复核之前，所有合成实验、模拟 PostgreSQL 基准与 L3 入场包校验输出 MUST 恒标注 `l3_acceptance=false`，不得冒充真实 L3 或生产效果。

#### Scenario: Simulated PostgreSQL replay stays synthetic
- **WHEN** `scripts/fde_sim_pg.py` 运行本地隔离集群（严禁触碰 5432/55432）并产出评估报告
- **THEN** 报告 MUST 标明 `source="synthetic"`、`l3_acceptance=false`、`dba_reviewed=false`。

### Requirement: Multi-Table JOIN Plan Pushdown and Inner-Scan Diagnosis (D-026)
系统 MUST 在 `v2/fde/pg_readonly_intake.py` 的 `parse_pg_explain_plan` 中解析 `Hash Join`/`Merge Join`/`Nested Loop` 的连接条件并按 `Alias → Relation Name` 下推 `join_columns` 与 `join_role`（`inner`/`outer`）至对应扫描表节点；`index_advisor.analyze_case` MUST 保持 `join → filter → order` 候选列优先级并在推荐证据中标注多表内表全表扫描特征。

#### Scenario: Hash Join or Nested Loop pushes join condition columns to respective tables
- **WHEN** 输入包含两表 `JOIN` 的 PostgreSQL `EXPLAIN (FORMAT JSON)`，且 `Hash Cond` / `Join Filter` 位于父节点
- **THEN** `parse_pg_explain_plan` MUST 按表别名把连接列准确下推至对应表节点的 `join_columns` 并标注 `join_role`。

### Requirement: Isolated Sandbox Counterfactual EXPLAIN Evaluation (D-028)
系统 MUST 通过 `v2/fde/counterfactual_pg.py` 在隔离沙箱（严禁触碰 `5432`/`55432` 与生产库）中对比加索引前后的 `EXPLAIN (FORMAT JSON)` 计划成本与扫描类型变化，量化 `cost_reduction_pct` 与 `plan_switched_to_index`；产物 MUST 强制标明 `source="counterfactual"`、`l3_acceptance=false`、`dba_reviewed=false` 及非生产承诺声明。

#### Scenario: Counterfactual comparison quantifies cost drop without faking L3 acceptance
- **WHEN** 对比基线 `Seq Scan` 计划与隔离沙箱建索引后的 `Index Scan` 计划
- **THEN** `evaluate_counterfactual_delta` MUST 准确计算成本降幅与 `improved=true`，且 `l3_acceptance` 与 `dba_reviewed` 恒为 `false`。

### Requirement: Hardened Single-Statement Read-Only SQL Whitelist and Accurate Multi-Table/Self-Join Attribution (v0.7)
索引顾问与只读 PG 采样器（`v2/fde/index_advisor.py`、`v2/fde/pg_readonly_intake.py`）MUST 在剥离注释、单引号及 PostgreSQL dollar-quoted 字面量（`$$...$$`、`$tag$...$tag$`）后实施单语句纯只读白名单校验，严格阻断写 CTE（`WITH ... DELETE/UPDATE/INSERT`）、行锁（`FOR UPDATE`/`FOR SHARE`）、`SELECT ... INTO`、侧写函数（`nextval`/`setval`/`set_config`/`pg_advisory_lock`/`lo_import`/`lo_export`）、`COPY`/`DO`/`CALL`/`MERGE` 与多语句分号；`sanitize_sql_literals` MUST 同步脱敏 dollar-quoted 字面量；`parse_pg_explain_plan` 在连接表达式含限定别名（`alias.col`）时 MUST 禁止回退裸列名匹配，并按扫描节点 `Alias` 精准归属三表同名列与自连接列。

#### Scenario: CTE write, SELECT INTO, side-effect functions, and cross-table alias bleed prevented
- **WHEN** 输入包含 `WITH ... DELETE`、`SELECT * INTO`、`SELECT nextval(...)`、`SELECT 1; COPY ...` 或三表同名列/自连接 EXPLAIN 计划
- **THEN** `_sql_has_write_or_ddl` MUST 返回 `true` 予以拦截，且 `parse_pg_explain_plan` MUST 仅将属于目标别名的连接列归属到对应扫描节点。
