---
name: pg-index-governance
description: Read-only PostgreSQL slow-query triage, composite index selectivity discipline, lock-safe DDL review, and rollback verification.
target_roles: [discovery_ard, independent_reviewer, ops_handover]
source_origin: bandi-core/v2/fde/index_advisor.py
source_sha256: 3aa031acf1b9f02e88e303a1ee96f89103ffdb73e0432448ac0257c4b9c5f526
effective_date: 2026-12-26
---

# PostgreSQL Slow-Query & Index Governance Checklist

1. **Read-Only Evidence First**: Base every recommendation strictly on exported `EXPLAIN (ANALYZE, BUFFERS)` or `pg_stat_statements` snapshots; never execute live DDL or DML.
2. **Selectivity & Table Size Gate**: Reject composite index suggestions on tables below 100k rows or predicates with selectivity worse than 0.30 unless covering an index-only hot path.
3. **Write Amplification Cap**: Flag tables already carrying 6 or more indexes and require explicit write-amplification tradeoff sign-off from an independent DBA.
4. **Lock-Safe Rollout & Rollback**: Require bounded `lock_timeout`, `CREATE INDEX CONCURRENTLY` outside transaction blocks, `pg_index.indisvalid` verification, and deterministic `DROP INDEX CONCURRENTLY` rollback steps.
5. **Honest L3 Boundary**: Label synthetic or offline plan analysis `l3_acceptance=false` and `dba_reviewed=false` until independent desensitized replay sign-off is recorded.
