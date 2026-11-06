# TASK-025（V2；T11d）· 接单卡必须"秒回"：ack 前置（不等 worker）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 12:00 脑验收：484 绿；两组阴性对照真红；**脑侧重启时抓修启动级 bug `timeout`→`timeout_s`**；真机待一次用户消息） |
| _Boundary:_ | 改：`v2\chain.py`（**只加可选回调参数，默认行为不变**）、`v2\touch\gateway.py`、`scripts\feishu_gateway.py`（仅日志/接线）、`tests\unit\test_touch_gateway.py`、`.handoff\outbox\RESULT-025.md` |
| _Depends:_ | T11c（475 绿）；真机事故：2026-11-06 11:24 老板发消息后 **42 秒无任何回复** |
| 依据 | 真机日志：11:24:00 收到 → 11:24:40 worker 成功 → 11:24:42 才发卡。**接单卡被 worker 阻塞** |

## 1. 目标（一句话）

**老板发完消息 2 秒内必须看到「已接单」**；worker 在后台跑，跑完再补一张**结果卡**。不许让"接单确认"等执行。

## 2. 要改什么

### 2.1 `v2/chain.py`：加"已建 run"回调（默认 None ⇒ 行为一字不变）
```python
def run_dispatch_guarded(..., on_dispatched: Callable[[dict], None] | None = None) -> dict
def run_dispatch(..., on_dispatched: Callable[[dict], None] | None = None) -> dict
```
- 在**建 run 成功之后、跑 worker 之前**调用 `on_dispatched(result_so_far)`（含 `run_id/dispatch_id/created`）；
- 回调抛异常 ⇒ **吞掉并记日志**（不许因为发卡失败中断执行），但异常类型要能区分（用 `logger.warning`）。

### 2.2 `v2/touch/gateway.py`
- `handle_message` 调 runner 时传 `on_dispatched=_on_dispatched`；`_on_dispatched` 里发**接单卡**（用已有 `cards.build_dispatch_ack`）；
- worker 跑完后：**不再重发接单卡**，只发**结果卡**（若 worker 段存在）；
- 若 runner 抛异常且接单卡已发 ⇒ 只补一条失败文本（不要"失败"卡）；
- 返回里加 `ack_sent`（沿用）+ `result_sent`（新）。

### 2.3 `scripts/feishu_gateway.py`
- 日志：`收到消息 → 已发接单卡（run=…）→ worker 开始 → worker 完成（success/reason/耗时）→ 已发结果卡`，**每步一行，带时间**（便于下次事故定位）。

### 2.4 测试（≥7 条）
1. 有 worker 时：`on_dispatched` 在 worker **之前**被调（用假 runner 记录调用顺序：ack → worker）；
2. 接单卡内容含 run_id（回调里能拿到）；
3. `on_dispatched` 抛异常 ⇒ worker 仍执行、最终结果卡仍发；
4. 无 worker ⇒ 行为与现在一致（一条接单卡）；
5. `needs_approval=True` ⇒ **不发接单卡**、发审批卡（回归）；
6. 结果卡在 worker 之后发、且只发一次（断言 send_card 调用序列）；
7. `chain.run_dispatch(..., on_dispatched=None)` 默认路径键集不变（回归）。

## 3. 判据
1. `pytest tests -q` 全绿（475 基线一条不许红）。
2. **真机（脑侧配合，只跑一次）**：老板发「回复两个字：收到」⇒ **2 秒内接单卡**；≤90 秒结果卡。
3. 日志能一眼看出四步（收单/发卡/worker 起/worker 完）。
4. 契约零改动。

## 4. 纪律
先写代码再跑测试；不打印 secret；真机测试前告知脑侧；不 commit/push/改 TASK 状态。
