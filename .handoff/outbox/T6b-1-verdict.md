# T6b-1 脑侧复核（用量与打回率）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑 |
| 日期 | 2026-11-05 12:05 |
| 结论 | **通过** |

## 我亲跑的结果
- `pytest tests -q` ⇒ **306 passed**（259 基线 + 47 新增）。
- drift ⇒ `OK`（FREEZE 34 文件一致）。
- **我独立写脚本验了 13 条**（不采信回执）：
  - `parse_usage` 缺 `cacheWrite/total` ⇒ **结果里就没有这两个键**（不补 0）✓；
  - 未知键 `weird` ⇒ 被忽略且 `ignored_keys=['weird']` ✓；
  - `1.5` / `-1` / `True`（bool 不是 int）⇒ 全部 `ValueError` ✓；
  - `record_usage` 两行落盘、每行 `cost_micro_usd is None`、`pricing="absent"` ✓；
  - `usage_totals`：input 15、output 20、total 30，未出现的 `cacheWrite` 不在结果里 ✓；
  - `rejection_rate({})` ⇒ `rate=None,total=0`；混合（1 approved + denied + rejected + 无关行）⇒ `{approved:1,denied:2,total:3,rate:2/3}` ✓；
  - CLI `metrics` ⇒ 单行合法 JSON、exit 0 ✓；
  - **坏 JSONL ⇒ exit 2**，报 `第 1 行不是合法 JSON`（不静默跳过）✓；有效数据 ⇒ exit 0 且 `usage_records=1` ✓。

## 三点口径（脑侧已定）
1. **`ignored_keys` 只在真有未知键时出现**：接受——「合法 5 键原样返回」与「报未知键」两条不冲突。
2. **`v2/governance/__init__.py` 不补 metrics 导出**：接受——直接 `from v2.governance.metrics import …` 即可，不制造多余出口。
3. **`--context-file` 只吃单文件**：接受。审批双库是「每事项一文件」；多事项目录汇总留到真需要时再做（T6b-2 或 T7）。

## 一个坑（记给 T6b-2）
CLI 写错误信息走 **stderr**、退出码 2 —— 这是**报告错误**，不是"用 stderr 判成败"（R6 不冲突）；T6b-2 接 chain 时沿用退出码/异常，别去读 stderr。
