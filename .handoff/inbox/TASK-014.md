# TASK-014（V2；T6b-2）· 治理接进 chain（起跑闸 + 墙钟 + 用量记账）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 12:35 脑验收：317 绿；11 条治理链用例逐条过；拦截在建 run 之前；见 `T6b-2-verdict.md`） |
| _Boundary:_ | 只许改：`v2\chain.py`、`tests\integration\test_governance_chain.py`（新建）、`.handoff\outbox\RESULT-014.md` |
| _Depends:_ | T6a（`Governor`）· T6b-1（`metrics.record_usage`）· 全量 306 绿 |
| 依据 | T6a 结论「`read_only` 只是闸门，真正拦写路径要消费方查 `can_start_run()`」 |

## 1. 目标（一句话）

把治理接进 `v2/chain.py`：**起跑前过`can_start_run()`闸门**、**worker 前后采墙钟**、**worker 回来记 usage**；不传 governor 时行为与现在一字不差。

## 2. 要改什么（`v2/chain.py`）

新增可选参数，**旧签名兼容**：
```python
def run_dispatch_guarded(dispatch, *, dispatch_id, client, worker=None,
                         context_store=None, ask_options=None, item_id=None,
                         governor=None, governance_dir=None) -> dict
```
行为：
1. **起跑闸**：`governor` 非空且 `not governor.can_start_run()` ⇒ 抛 `GovernanceBlocked`（异常消息说清原因：switch 值 / deadman 未心跳）。
   **必须在建 run 之前抛**（不许先建 run 再拦）。
2. **墙钟**：worker 真跑前后用 `time.monotonic()` 计时；`governor.tick_run(run_id, elapsed_s)`；`WallclockExceeded` **原样透出**（不许吞）。
3. **用量**：`governance_dir` 非空且 worker 结果有 usage ⇒ `metrics.record_usage(governance_dir, run_id, usage, at=ISO8601)`；usage 为空/None ⇒ 不记（不造假）。
4. `governor=None` 且 `governance_dir=None` ⇒ 与现有行为**逐键一致**（现有 5 条集成用例不许红）。

`GovernanceBlocked` 放 `v2/chain.py` 里（不新建模块）。

## 3. 测试 `tests/integration/test_governance_chain.py`（≥5 条，真 M1）

1. **fail-closed 拦截**：governor 无心跳 ⇒ `GovernanceBlocked`，且 **M1 里没有新 run**（GET runs / runs.jsonl 无新增）。
2. **switch=off 拦截**：心跳后设 off ⇒ 同样抛，且无新 run。
3. **正常放行 + 记账**：心跳 + on ⇒ 放行；worker 返回带 usage（假函数）⇒ `governance_dir/usage.jsonl` 出现该 run 的记录，`cost_micro_usd is None`。
4. **墙钟超限透出**：governor `wallclock_limit_s=0` + 假 worker ⇒ `WallclockExceeded` 抛出（消息含 run_id）。
5. **向后兼容**：不传 governor/governance_dir ⇒ 结果与 `run_dispatch` 键集一致（对照现有用例）。

## 4. 判据
1. `pytest tests -q` 全绿（306 不许红）。
2. drift exit 0；vendor 零改动。
3. ≥5 条用例逐条贴名与结果（含"无新 run"的证据）。
4. 回执 `.handoff/outbox/RESULT-014.md` 七节 + 真实输出。

## 5. 纪律
- 纯标准库；不新增依赖；**第一步就改 chain.py**。
- 不改 vendor/M1/既有测试；不 commit/push/改 TASK 状态；不改 worker/approval 模块。
- 端口随机/19xxx；结束杀 M1 进程；遇到错误原样报停。
