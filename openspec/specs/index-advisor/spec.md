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
