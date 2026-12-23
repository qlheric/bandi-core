## ADDED Requirements

### Requirement: Hardened Single-Statement Read-Only SQL Whitelist and Accurate Multi-Table/Self-Join Attribution (v0.7)
索引顾问与只读 PG 采样器（`v2/fde/index_advisor.py`、`v2/fde/pg_readonly_intake.py`）MUST 在剥离注释、单引号及 PostgreSQL dollar-quoted 字面量（`$$...$$`、`$tag$...$tag$`）后实施单语句纯只读白名单校验，严格阻断写 CTE（`WITH ... DELETE/UPDATE/INSERT`）、行锁（`FOR UPDATE`/`FOR SHARE`）、`SELECT ... INTO`、侧写函数（`nextval`/`setval`/`set_config`/`pg_advisory_lock`/`lo_import`/`lo_export`）、`COPY`/`DO`/`CALL`/`MERGE` 与多语句分号；`sanitize_sql_literals` MUST 同步脱敏 dollar-quoted 字面量；`parse_pg_explain_plan` 在连接表达式含限定别名（`alias.col`）时 MUST 禁止回退裸列名匹配，并按扫描节点 `Alias` 精准归属三表同名列与自连接列。

#### Scenario: CTE write, SELECT INTO, side-effect functions, and cross-table alias bleed prevented
- **WHEN** 输入包含 `WITH ... DELETE`、`SELECT * INTO`、`SELECT nextval(...)`、`SELECT 1; COPY ...` 或三表同名列/自连接 EXPLAIN 计划
- **THEN** `_sql_has_write_or_ddl` MUST 返回 `true` 予以拦截，且 `parse_pg_explain_plan` MUST 仅将属于目标别名的连接列归属到对应扫描节点。
