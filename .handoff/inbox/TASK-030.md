# TASK-030（V2；T11h）· finish 细节截断 off-by-one + 失败兜底（run 不许卡在 running）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 17:55 脑验收：553+2skip；真因=UTF-16 口径非省略号；400 兜底已加；卡住的 run 已手工结案） |
| _Boundary:_ | 改：`v2\chain.py`、`tests\unit\test_chain_state_calls.py`、`.handoff\outbox\RESULT-030.md` |
| _Depends:_ | T11e-2（504 绿）；真机事故 2026-11-06 17:28：run `run_4c258dd6…` finish 被 M1 拒（400，`detail` 501 字 > 500）⇒ **run 卡在 `running`** |
| 依据 | 真机 chain 日志：`m1_state.ok=false, http_status=400, error=detail 超长（上限 500 字），实际 501 字` |

## 1. 缺陷（两个，同一条链上）

1. **off-by-one**：链把 worker 文本截成 500 字符后**又加了省略号**（`…`）⇒ 实际 501；M1 严格 ≤500 ⇒ 400。
2. **没有兜底**：finish 400 之后**不重试、不降级** ⇒ run 永远 `running`（账本上等于"这活没结案"）。

## 2. 要改什么（只改 `v2/chain.py` + 测试）

### 2.1 `_detail_for_worker(text) -> str`（新 helper）
- 目标长度 **≤ 480 字符**（给 M1 的 500 留余量，防未来 UTF-16/字节口径差）；
- 超长 ⇒ 截到 479 + `…`（总长 480）；**不许**出现 501 这种边界值；
- 空/None ⇒ 返回 `None`（不传 detail）。

### 2.2 finish 失败兜底（**关键**）
```
try finish(detail=…)
except M1ClientError as e:
    if e.http_status == 400:            # 多半是 detail/usage 口径
        记 warning，retry finish(detail=None)   # 仅一次
    else 记录失败（保持现状：不吞业务结果）
```
- **只对 400 重试一次**（409=状态机不许，重试无意义；5xx 不重试，留给上层）；
- 两次都失败 ⇒ 事实日志 `m1_state.ok=false` 带两次错误摘要；
- 重试成功 ⇒ 事实日志标 `retried_without_detail: true`（**可核**）。

## 3. 测试（≥6 条）
1. `_detail_for_worker("x"*1000)` 长度 ≤480 且以 `…` 结尾；
2. `_detail_for_worker("short")` 原样返回（不加省略号）；
3. `_detail_for_worker(None)` ⇒ `None`；
4. finish 第一次抛 `M1ClientError(400)` ⇒ 自动以 `detail=None` 重试、最终成功、事实日志有 `retried_without_detail`；
5. finish 抛 409 ⇒ **不重试**（断言只调一次）且业务结果照返；
6. finish 两次都 400 ⇒ 事实日志两次错误、worker 结果仍返回。

## 4. 判据
1. `pytest tests -q` 全绿（521+2skip 基线不许红）。
2. ≥6 条逐条贴名与结果。
3. **真机收尾**：对卡住的 `run_4c258dd6-f219-4607-9390-5fbdd315787b` 手工 finish（脑侧做；`detail` 短）⇒ `succeeded`，审计 `run_finished` 出现。
4. 契约零改动。

## 5. 纪律
先写代码再跑测试；只碰 `chain.py` + 一个测试文件；不 commit/push/改 TASK 状态。
