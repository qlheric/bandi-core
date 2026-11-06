# TASK-044（V2；T14b）· V2 适配契约 v0.4.0（vendor 已升级，消除 6 个 conformance 红）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-07 05:40 脑验收：conformance 357/0；全量 753+4skip；vendor 零改动；手被 429 中断，回执脑侧补录） |
| _Boundary:_ | 改：`v2\bridge\**`、`v2\chain.py`（仅快照字段映射）、`tests\conformance\**`、`tests\unit\**`、`.handoff\outbox\RESULT-044.md`；**不许改** `vendor/**`（只读，已由 pull_contract 升级到 v0.4.0）、`v2\touch\**` |
| _Depends:_ | vendor 已升级到 M1 `e3b1f9a` 契约（v0.4.0；30 文件；FREEZE 46 文件一致） |
| 依据 | 脑侧亲跑 `pytest tests/conformance -q` ⇒ **6 failed / 327 passed**：4 条新 invalid fixture 未纳入硬编码期望、`tier_privilege_escalation` 路径期望、`test_stub_run_snapshot_conforms_to_contract` 快照仍是旧形状（`step` 单对象 / `ts` / 无 reservations / 无 side_effect_unknown 等） |

## 1. 目标
V2 侧快照与映射**完全符合 v0.4.0**，conformance 与全量全绿；`vendor/` 零改动。

## 2. 要改什么
1. **stub/快照构造**：`step` 改数组、`ts_ms`（epoch 毫秒）、`run.reservations`（数组，可空）、`side_effect_unknown`、`error: null`、`effective_tier`（=min(policy, tool)）、`spec.version="0.4.0"`、`dedupe_scope`/`idempotency_key` 命名、`audit_entry.type` 允许 `state_transition`；
2. **conformance 测试**：invalid fixtures 期望改为**动态枚举**（读 `vendor/m1-contract/fixtures/invalid/*.json` 与期望路径映射），不再硬编码 5 条；新增 4 条（`invalid_audit_chain`、`invalid_illegal_edge`、`invalid_replay_gap`、`invalid_unknown_no_evidence`）与 `tier_privilege_escalation` 的期望路径：`/run/audit/1/hash`、`/run/audit/2/payload`、`/run/audit/1/payload/from`、`/run/audit/2/payload/evidence_ref`、`/step/0/effective_tier`；
3. **replay 接入**：`v2/bridge` 增加对审计 `state_transition` 的解析（若存在），供后续控制台/日报使用；无则空列表，不造数；
4. 修完跑：`pytest tests/conformance -q`、`pytest tests -q` 全绿；`scripts/check_contract_drift.py` OK。

## 3. 判据
1. `pytest tests/conformance -q` ⇒ **0 failed**（数量随动态枚举变化）。
2. `pytest tests -q` ⇒ 全绿（此前那条 `test_get_run_returns_contract_shaped_snapshot` 应在适配后转绿）。
3. `check_contract_drift.py` ⇒ OK；`vendor/FREEZE.sha256` 校验一致。
4. `git diff --stat -- vendor/` 为空。

## 4. 纪律
先写代码再跑测试；**不许改 vendor 迁就代码**；不 commit/push/改 TASK 状态；回执写清：旧→新字段映射表、动态枚举实现方式、全量结果。
