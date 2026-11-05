# TASK-015（V2；TASK-014b）· `resolve_approval` 也接治理

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 15:20 脑验收：323 绿；6 条逐条过；手在写回执前被误杀中断，脑侧代跑收尾，见 `TASK-014b-verdict.md`） |
| _Boundary:_ | 只许改：`v2\chain.py`、`tests\integration\test_governance_approval.py`（新建）、`.handoff\outbox\RESULT-015.md` |
| _Depends:_ | T6b-2（`2c4e705`，317 绿；`run_dispatch_guarded` 已接治理） |
| 依据 | `T6b-2-verdict.md` §三.1「`resolve_approval` 侧尚未接治理，记为待补」 |

## 1. 目标（一句话）

把治理接到**审批放行这条写路径**上：`resolve_approval(..., governor=None, governance_dir=None)` 同样做「起手闸 → 真墙钟 → usage 记账」，缺省参数时行为与现在一字不差。

## 2. 要改什么（`v2/chain.py`）

1. **起手闸**：`decision=="approve"` 且 `worker` 非空 且 `governor` 非空 且 `not governor.can_start_run()` ⇒ 抛 `GovernanceBlocked`。
   **必须在调用 `client.resume_run` 之前**（治理关停时连 resume 都不该发）。
2. **墙钟**：worker 前后 `time.monotonic()`；`governor.tick_run(run_id, elapsed)`；`WallclockExceeded` 原样透出。
3. **用量**：`governance_dir` 非空且 worker 有 usage ⇒ `metrics.record_usage(governance_dir, run_id, usage, at=UTC ISO)`；空 usage 不记。
4. 缺省（两个参数都不传）⇒ 现有 11 条集成用例 + 既有测试全绿。

## 3. 测试 `tests/integration/test_governance_approval.py`（≥4 条，真 M1）

1. 无心跳 governor ⇒ `GovernanceBlocked`，且**该 run 状态仍 `waiting_approval`**（resume 没发出去）。
2. switch=off ⇒ 同上。
3. 心跳+on ⇒ approve 放行：run 变 `running`、worker 调 1 次、`usage.jsonl` 出现该 run（cost null）。
4. 缺省 governor ⇒ 与旧行为一致（对照现有用例断言）。

## 4. 判据
1. `pytest tests -q` 全绿（317 不许红）。
2. drift exit 0；vendor 零改动。
3. ≥4 条用例逐条贴名与结果（含"状态仍 waiting_approval"证据）。
4. 回执 `RESULT-015.md` 七节。

## 5. 纪律
纯标准库；第一步改 `chain.py`；只碰这 3 个文件；不改 vendor/M1/既有测试；不 commit/push/改 TASK 状态；端口随机/19xxx；遇到错误原样报停。
