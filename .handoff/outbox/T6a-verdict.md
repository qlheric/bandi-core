# T6a 脑侧复核（治理状态机）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 11:40 |
| 结论 | **通过** |

## 我亲跑的结果
- `pytest tests -q` ⇒ **259 passed**（223 基线 + 36 新增）。
- drift ⇒ `OK`（FREEZE 34 文件一致）。
- **我独立写脚本验了 13 条**（不采信回执，假时钟 + 临时目录）：
  - 初始无心跳 ⇒ `deadman_ok=False`、`can_start_run=False`（**fail-closed** ✓）；
  - 心跳 ⇒ 可开跑；假时钟 +61s（TTL=60）⇒ 自动关闭 ✓；
  - `off`/`read_only` ⇒ 都不可开跑 ✓；
  - 墙钟 60+30=90s ✓；再 +20 ⇒ 抛 `WallclockExceeded: run r1 墙钟超限：已用 110s > 上限 100s` ✓；
  - 负数/NaN 秒 ⇒ `ValueError` ✓；
  - 新实例读回 `switch` 与墙钟累计一致 ✓；`state.json` 可解析、无 `.tmp` 残留 ✓；`events.jsonl` 6 条 ✓；
  - CLI `status` ⇒ 单行合法 JSON、exit 0 ✓（`can_start_run:false` 因无心跳，正确）。

## 手申报的三点与脑侧口径

1. **默认开关 `on`**：接受——因为**无心跳仍 fail-closed**，默认 `on` 不会造成"默认放行"。
2. **`read_only` 只是闸门，不是拦截器**：接受。真正的写路径拦截由消费方查 `can_start_run()` 实现；**T6b-2 把 chain 接上**（起跑前必查）。
3. **墙钟手工 `tick_run`**：接受。自动采集属 T6b；当前 API 是显式注入，符合"可注入时钟"的要求。

## 手自己抓的一个量具漏洞（值得记）

反向验证"破坏原子写"时发现**判据 8 原写法测不出原子性**（只查 tmp 不残留，直接覆写也同样不留 tmp）。
⇒ 补了 `test_atomic_write_uses_replace`（掐掉 `os.replace`，要求旧状态文件完好），破坏后真变红。
**这和之前"终态不可再变"是同一类问题：断言看着在测，实际空转。**
