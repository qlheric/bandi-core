# index-advisor Specification

## Purpose

定义 FDE 首个只读交付物（数据库索引优化顾问）的只读安全边界、合成实验评估、L3 脱敏回放入场包校验与本地模拟 PostgreSQL 基准口径（D-025～D-028）。

## Requirements

### Requirement: Strictly Read-Only Advisory Without DDL Execution
索引顾问 MUST 仅对 `SELECT` 查询产出 `(table, columns)` 建议，拒绝写/DDL 语句（`rejected_readonly`），不执行任何 SQL/DDL，不输出可直接执行的 DDL 语句。

#### Scenario: Write or DDL statement rejected
- **WHEN** 输入包含 `UPDATE` / `CREATE INDEX` / `DROP` 等非只读语句
- **THEN** 规则引擎 MUST 返回 `verdict="rejected_readonly"` 且 `recommendations=[]`。

### Requirement: Honest Evidence Level and Non-L3 Claims
在未获取经授权的真实历史脱敏回放包、独立 DBA ground truth 与独立复核之前，所有合成实验、模拟 PostgreSQL 基准与 L3 入场包校验输出 MUST 恒标注 `l3_acceptance=false`，不得冒充真实 L3 或生产效果。

#### Scenario: Simulated PostgreSQL replay stays synthetic
- **WHEN** `scripts/fde_sim_pg.py` 运行本地隔离集群（严禁触碰 5432/55432）并产出评估报告
- **THEN** 报告 MUST 标明 `source="synthetic"`、`l3_acceptance=false`、`dba_reviewed=false`。
