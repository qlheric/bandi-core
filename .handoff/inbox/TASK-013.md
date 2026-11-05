# TASK-013（V2；T6b-1）· 用量与打回率（metrics 模块 + CLI）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-05 12:05 脑验收：306 绿；我独立 13 条断言全过（缺键不补0/禁浮点/未知键报/坏 JSONL exit 2/打回率）；见 `T6b-1-verdict.md`） |
| _Boundary:_ | 只许**新建/修改**：`v2\governance\metrics.py`（新建）、`scripts\governance.py`（加 `metrics` 子命令）、`tests\conformance\test_governance_metrics.py`（新建）、`.handoff\outbox\RESULT-013.md` |
| _Depends:_ | T6a（259 测试绿；`Governor` 已就位）· `v2/approval/context.py`（双库，只读复用） |
| 依据 | 交接件 §三.3 L139「usage 记账 = `step_end.usage` 的 5 字段（**input/output/cacheRead/cacheWrite/total**）」；M1 现为 `price_snapshot_id=stub` ⇒ **无价格源** |

## 1. 目标（一句话）

只做**用量记账与打回率**两块：把 worker 的 `usage` 5 字段（整数 token，缺键不补 0、禁浮点）落盘并汇总；从审批双库算**打回率**（denied / (approved+denied)）；配 `governance.py metrics` 查询。**不接 chain**（T6b-2 接）。

## 2. 要交付什么

### 2.1 `v2/governance/metrics.py`

```python
USAGE_KEYS = ("input", "output", "cacheRead", "cacheWrite", "total")

def parse_usage(raw: Mapping) -> dict      # 只保留 5 键；值必须 int（bool 不算）、>=0
def record_usage(base_dir: Path, run_id: str, usage: Mapping, at: str) -> dict
def usage_totals(base_dir: Path) -> dict   # 各键求和（只求出现过的键）
def rejection_rate(rows: Sequence[Mapping]) -> dict
def metrics_snapshot(base_dir: Path, *, rows: Sequence[Mapping] = ()) -> dict
```

规则：
- `parse_usage`：缺键**不补 0**（结果里没有该键）；未知键**忽略但在返回里报 `ignored_keys`**；浮点/负数/bool ⇒ `ValueError`。
- `record_usage`：追加 `base_dir/usage.jsonl`：`{run_id, at, usage:{…}, cost_micro_usd: null, pricing:"absent"}`（**无价格源就写 null，不造假数**）。
- `usage_totals`：逐键求和；只含出现过的键；无记录 ⇒ `{}`。
- `rejection_rate(rows)`：只看 `kind=="decided"` 的行，`choice` 接受 `"deny"/"denied"/"reject"/"rejected"` 与 `"approve"/"approved"`，其余忽略；返回 `{approved, denied, total, rate}`，`total==0` ⇒ `rate=None`。
- `metrics_snapshot`：`{"usage_totals":…, "usage_records":n, "rejection_rate":…, "cost_micro_usd": None, "note": "price snapshot absent (stub)"}`。

### 2.2 `scripts/governance.py`：加 `metrics` 子命令

```bash
python scripts/governance.py --dir var/governance metrics [--context-file PATH.jsonl]
```
- 输出**单行 JSON**；`--context-file` 给了就把它读成 rows 传给 `rejection_rate`。
- 退出码：成功 0；参数错 1；数据坏 2。

### 2.3 `tests/conformance/test_governance_metrics.py`（≥10 条）

1. `parse_usage` 合法 5 键 ⇒ 原样；缺 `cacheWrite` ⇒ 结果无该键（**不补 0**）。
2. 浮点值 ⇒ `ValueError`；负数 ⇒ `ValueError`；`True` ⇒ `ValueError`（bool 不是 int）。
3. 未知键 ⇒ 被忽略且 `ignored_keys` 里报出来。
4. `record_usage` 两次 ⇒ `usage.jsonl` 两行、每行可 json 解析、`cost_micro_usd` 为 null。
5. `usage_totals`：两 run 的 input 求和正确；只出现过的键才在结果里。
6. `rejection_rate`：0 条 ⇒ `rate=None`；1 批（1 approved + 1 denied）⇒ `rate=0.5`；`"reject"`/`"rejected"` 也计 denied。
7. 混合无关 kind 的行（event/answer）⇒ 不计入分母。
8. `metrics_snapshot` 形状正确（含 note）。
9. CLI `metrics --dir 临时目录` ⇒ 单行合法 JSON、exit 0。
10. 坏 JSONL（一行不是 JSON）⇒ 抛错/exit 2（**不许静默跳过**）。

## 3. 判据
1. `pytest tests -q` 全绿（259 不许红）。
2. `python scripts/governance.py --dir <tmp> metrics` 真实输出 + exit 0。
3. drift exit 0；vendor 零改动。
4. ≥10 条用例逐条贴名与结果。
5. 回执 `.handoff/outbox/RESULT-013.md` 七节 + 真实输出。

## 4. 纪律
纯标准库；不新增依赖；**第一步就 Write 建 `metrics.py`**；不改 vendor/M1/既有测试；不 commit/push/改 TASK 状态；遇到错误原样报停。
