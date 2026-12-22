## ADDED Requirements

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
