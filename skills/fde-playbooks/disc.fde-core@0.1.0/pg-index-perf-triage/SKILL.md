---
name: pg-index-perf-triage
description: Read-only PostgreSQL and SQL performance audit checklist covering query plans, write amplification, implicit type casts breaking indexes, lock-safe DDL, and N+1 patterns.
target_roles: [discovery_ard, independent_reviewer, ops_handover]
source_origin: agency-agents/engineering/engineering-database-optimizer.md
source_sha256: 3aa031acf1b9f02e88e303a1ee96f89103ffdb73e0432448ac0257c4b9c5f526
effective_date: 2026-12-26
---

# Database & Index Performance Triage Checklist

1. **Query Plan & Full Scan Verification**: Inspect `EXPLAIN` plans and `pg_stat_statements` for `Seq Scan` on large tables, large discrepancies between estimated vs actual rows, and high shared buffer reads.
2. **Write Amplification & Index Bloat**: Flag wide composite indexes or redundant overlapping indexes proposed on write-heavy tables without quantifying write amplification, storage budget, or index-only scan benefit.
3. **Index-Breaking Predicates**: Flag implicit type casts (e.g. comparing `VARCHAR` column to integer), leading-wildcard `LIKE '%x'`, or unindexed function calls (`LOWER(col)`, `DATE(ts)`) that silently disable B-tree index usage.
4. **N+1 & Over-Fetching**: Flag queries executed inside loops over parent rows and `SELECT *` pulling wide unused columns across network/buffers.
5. **Lock-Safe & Reversible Migrations**: Production DDL must bound `lock_timeout` in short transactions, build indexes with `CREATE INDEX CONCURRENTLY` (outside transaction blocks, checking for `INVALID` leftovers), and ship tested `DOWN` rollback steps.
6. **Foreign Keys & Pooling**: Check unindexed foreign keys causing slow parent deletes/joins and reject per-request unpooled database connections under concurrency.
7. **Read-Only Guard**: Never claim production DDL execution or DBA sign-off; cite exact query ID, table/column, plan metric, and file line.
