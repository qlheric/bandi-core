# TASK-052（V2；T14c）· V2 适配契约 v0.5.0（annotations 一致性 + result_digest）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-09 01:12 脑验收：conformance 361 绿；全量 856+4skip；vendor 零改动；result_digest 归属按契约原文裁决，M1 侧 schema pattern 已覆盖） |
| _Boundary:_ | 改：`v2\bridge\contract_check.py`、`v2\bridge\snapshot.py`、`v2\bridge\mapping.py`、`tests\conformance\test_mapping.py`、`tests\unit\test_snapshot_migration.py`、`.handoff\outbox\RESULT-052.md`；**不许改** `vendor/**`（只读） |
| _Depends:_ | vendor 已升级到 M1 契约 **v0.5.0**（48 文件 FREEZE 一致）；M1 `--all` = valid 14/14 + invalid 14/14 |
| 依据 | 脑侧亲跑 `pytest tests/conformance -q` ⇒ **2 failed / 359 passed**：`invalid_tool_annotations_mismatch` 在 V2 侧"本应被拒却通过"——V2 的 `contract_check.py` 还没实现 v0.5 的两条新纪律 |

## 1. 目标
V2 侧校验器与快照构造跟上 v0.5.0：**工具注解一致性**与 **result_digest** 两条规则落地，conformance 与全量全绿。

## 2. 要改什么

### 2.1 校验器（`v2\bridge\contract_check.py`）
1. **annotations 四键必填**：`tool_entry.annotations` 含 `readOnlyHint/destructiveHint/idempotentHint/openWorldHint`（boolean）；
2. **映射一致性**（与 M1 同口径，判红路径 `/run/tools/<i>/annotations`）：
   - `tier = destructive if destructiveHint else (read if readOnlyHint else write)`；
   - `side_effect = none if readOnlyHint else (idempotent if idempotentHint else non_idempotent)`；
3. **result_digest**：`audit_payload` 里 `result` 删除、`result_digest` 必填且 `^[0-9a-f]{64}$`，否则 `/run/audit/<i>/payload/result_digest`；
4. 既有纪律（权威表、链、replay）保持。

### 2.2 快照构造（`v2\bridge\snapshot.py`）
- 生成的 tool entry 自动带 `annotations`（按 tier/side_effect 反推四 hint，与映射表互逆）；
- audit 条目用 `result_digest`（sha256 of canonical bytes），不再放 `result` 文本。

### 2.3 测试
- conformance：`pytest tests/conformance -q` ⇒ **0 failed**（数量随 fixtures 变化）；
- 新增单测 ≥8 条：annotations 缺失/类型错/不一致路径；result_digest 缺失/非 64 hex；快照 annotations 与 tier 互逆；正常快照包含两新字段。

## 3. 判据（贴真实输出）
1. `pytest tests/conformance -q` ⇒ 0 failed；
2. `pytest tests -q` ⇒ 全绿（基线 827+4skip，TASK-051 合入后会更多）；
3. 3 组负向对照：去掉 annotations 一致性检查 ⇒ 对应测试红；恢复 ⇒ 绿；`result_digest` 格式检查同理；
4. `git diff --name-only -- vendor/` 为空。

## 4. 纪律
先写代码再跑测试；**不许改 vendor**；不 commit/push/改 TASK 状态。
