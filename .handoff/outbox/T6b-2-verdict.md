# T6b-2 脑侧复核（治理接进 chain）· T6 收口

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 12:35 |
| 结论 | **通过；T6 收口** |

## 我亲跑的结果
- `pytest tests -q` ⇒ **317 passed**（306 基线 + 11 新增）。
- 11 条治理链用例逐条 PASSED，覆盖：
  - **无心跳 / switch=off / read_only 三种拦截，且都"建 run 之前"拦**；
  - 心跳+on 放行并记账；**空 usage 不记**；usage 与**规范键名**两条都过；
  - 墙钟超限原样透出；**墙钟跨 run 累计**；
  - 不传 governor ⇒ 旧行为逐键一致（两条对照）。
- drift ⇒ `OK`（FREEZE 34 文件一致）。
- 代码位置核对：`USAGE_KEY_ALIASES`（L120）、`GovernanceBlocked`（L129）、`time.monotonic()` 计时（L396-398）均在位。

## 手挖出的一个真坑（重要）
dsh 上报键是 `inputTokens/outputTokens/cacheReadTokens/cacheWriteTokens/totalTokens`，治理口径是 `input/output/cacheRead/cacheWrite/total`。
**不显式改名 ⇒ `parse_usage` 会把 5 个键全当未知键丢掉，账本只剩空壳，而且不报错。**
已加集中式 `USAGE_KEY_ALIASES` 改名表 + 阴性对照实测（不改名则测试红）。**这类"静默丢数据"比抛错危险，记一笔。**

## 三处口径（脑侧已定）
1. **`resolve_approval` 侧尚未接治理**：接受为已知缺口。它是第二条跑 worker 的路径（审批放行后），**理应也过闸/记账**；记为 **TASK-014b 待补**（不阻断 T6 收口，进 T7 前补）。
2. **`v2/governance/__init__.py` 不导出 metrics**：接受，chain 直接 `from .governance import metrics`。
3. **用量 `at` 用 UTC、事实日志 `ts` 用本地时区**：接受并存（后者是 T3a 既有行为，改它会动既有断言）；口径差异写进本 verdict 留档。
