# RESULT-013　对应 TASK-013（T6b-1 · 用量与打回率：metrics 模块 + CLI）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-05 |
| 结论 | 完成 |

---

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/governance/metrics.py` | **新建**：用量记账与打回率（`parse_usage` / `record_usage` / `usage_totals` / `rejection_rate` / `metrics_snapshot` / `read_jsonl_rows` / `usage_records`） | 约 340 行 |
| `scripts/governance.py` | **修改**：加 `metrics` 子命令（`--context-file`）、`_run_metrics` 辅助函数；退出码表补「数据坏 = 2」；模块 docstring 补 `metrics` 用法 | 约 240 行（原 165） |
| `tests/conformance/test_governance_metrics.py` | **新建**：47 条用例（判据点名 10 条全覆盖 + 边界 + 阴性对照） | 约 380 行 |
| `.handoff/outbox/RESULT-013.md` | **新建**：本回执 | — |

**边界核对**：`git status --porcelain -uall` 全程只显示上述 3 个业务文件 + 本回执，**无越界**：

```
 M scripts/governance.py
?? tests/conformance/test_governance_metrics.py
?? v2/governance/metrics.py
```

`git diff --name-only vendor/` **输出为空** ⇒ **vendor 零改动**。
未改动 M1 / 既有测试 / `v2/governance/__init__.py` / `v2/approval/**`。

**未 commit / 未 push / 未改 TASK 状态**（按交接契约，这三件归脑）。

---

## 2. 关键 diff 摘要

### 2.1 三条硬规矩（`v2/governance/metrics.py`）

```python
USAGE_KEYS: tuple[str, ...] = ("input", "output", "cacheRead", "cacheWrite", "total")

# ① 缺键不补 0：只把「报上来的键」放进结果
for key, value in raw.items():
    if key not in USAGE_KEYS:
        ignored.append(str(key)); continue
    # ② bool 是 int 的子类 ⇒ 必须先单独判掉，否则 True 会被当成 1 收下
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"usage[{key!r}] 必须是整数 token 数（bool / 浮点都不许），收到：{value!r}")
    if value < 0:
        raise ValueError(f"usage[{key!r}] 不能是负数，收到：{value!r}")
    clean[key] = value
# ③ 未知键报了名：只有真有未知键才加 `ignored_keys` ⇒ 合法输入下 parse_usage(raw) == raw
if ignored:
    clean["ignored_keys"] = sorted(ignored)
```

### 2.2 无价格源就写 `null`（不造假数）

```python
record = {
    "run_id": run_id,
    "at": at,
    "usage": _usage_part(parsed),
    # 无价格源（M1 现为 price_snapshot_id=stub）⇒ 显式 null，不造假数。
    "cost_micro_usd": None,
    "pricing": PRICING_ABSENT,   # "absent"
}
```

### 2.3 打回率：只算 `decided`，其余忽略

```python
for row in rows:
    if row.get("kind") != "decided":
        continue                      # event / answer 不是「决定」
    choice = row.get("choice")
    if not isinstance(choice, str):
        continue
    normalized = choice.strip().lower()
    if normalized in DENIED_CHOICES:      # deny/denied/reject/rejected
        denied += 1
    elif normalized in APPROVED_CHOICES:  # approve/approved
        approved += 1
    # 其余：忽略（还没决定 / 别的词 ⇒ 不该污染分母）
total = approved + denied
rate = (denied / total) if total else None   # total==0 ⇒ None（不是 0）
```

### 2.4 坏行不许静默跳过

```python
try:
    rows.append(json.loads(line))
except json.JSONDecodeError as exc:
    raise ValueError(f"{file_path} 第 {lineno} 行不是合法 JSON：{exc}") from exc
```

### 2.5 CLI：`metrics` 子命令（`scripts/governance.py`）

```python
metrics_parser = sub.add_parser("metrics", help="打印用量与打回率（一行 JSON）")
metrics_parser.add_argument("--context-file", default=None,
                            help="审批双库 JSONL（每行一条记录）；给了才算打回率")
metrics_parser.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)
```

```python
# `metrics` 只读，不需要状态机 ⇒ 单独走一条路（不建 Governor、不建目录）。
if args.command == "metrics":
    return _run_metrics(args)
```

退出码：**0** 成功 · **1** 参数错（上下文文件不存在） · **2** 数据坏
（上下文 / 用量账有坏行 ⇒ 抛错，**不许静默跳过**）。

---

## 3. 我亲跑过的自测（真实输出）

### 3.1 本单用例全绿（47 条）

```
$ .venv/Scripts/python.exe -m pytest tests/conformance/test_governance_metrics.py -q
...............................................                          [100%]
47 passed in 1.12s
```

### 3.2 全量测试（判据 1：259 不许红）

```
$ .venv/Scripts/python.exe -m pytest tests -q
306 passed in 195.51s (0:03:15)
```

**基线核对**（剔除本单新文件后 = TASK 点名的 259 条）：

```
$ .venv/Scripts/python.exe -m pytest tests -q --ignore=tests/conformance/test_governance_metrics.py
259 passed in 191.63s (0:03:11)
```

⇒ 259 全绿（既有测试一条没红），本单新增 47 条 ⇒ 全量 306。

### 3.3 契约漂移（判据 3）

```
$ .venv/Scripts/python.exe -c "import subprocess,sys; p=subprocess.run([sys.executable,'scripts/check_contract_drift.py'],capture_output=True); print('DRIFT_EXIT=%d'%p.returncode)"
DRIFT_EXIT=0
```

```
$ .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 34 ���ļ��� FREEZE.sha256 һ�£�autoloop-contract 11��djt-contract 4��m1-contract 19��
```

> ⚠️ 第二条是本机 **GBK 控制台**的回显（`���` = 乱码），原文是「OK: 34 个文件与 FREEZE.sha256 一致，autoloop-contract 11、djt-contract 4、m1-contract 19」。退出码 0 是可信信号。

### 3.4 vendor 零改动（判据 3）

```
$ git diff --stat vendor/ && git diff --name-only vendor/
（无输出 ⇒ vendor 零改动）
```

### 3.5 判据 2：CLI `metrics` 真实输出（exit 0）

脚本 `var/t6b1_probe.py`（放 `var/` ⇒ 不入库；理由见 §5.3）：

```
$ .venv/Scripts/python.exe var/t6b1_probe.py
=== A) metrics（无 context-file） ===
EXIT=0
STDOUT={"cost_micro_usd": null, "note": "price snapshot absent (stub)", "rejection_rate": {"approved": 0, "denied": 0, "rate": null, "total": 0}, "usage_records": 2, "usage_totals": {"cacheRead": 17920, "cacheWrite": 0, "input": 2548, "output": 2, "total": 20470}}
STDERR=
=== B) metrics --context-file（打回率 = 0.5） ===
EXIT=0
STDOUT={"cost_micro_usd": null, "note": "price snapshot absent (stub)", "rejection_rate": {"approved": 1, "denied": 1, "rate": 0.5, "total": 2}, "usage_records": 2, "usage_totals": {"cacheRead": 17920, "cacheWrite": 0, "input": 2548, "output": 2, "total": 20470}}
STDERR=
=== C) 坏 context-file -> exit 2 ===
EXIT=2
STDOUT=
STDERR=ERROR: 上下文文件坏了：<tmp>\bad.jsonl 第 1 行不是合法 JSON：Expecting property name enclosed in double quotes: line 1 column 3 (char 2)
=== D) 空目录 -> exit 0 ===
EXIT=0
STDOUT={"cost_micro_usd": null, "note": "price snapshot absent (stub)", "rejection_rate": {"approved": 0, "denied": 0, "rate": null, "total": 0}, "usage_records": 0, "usage_totals": {}}
STDERR=
```

> ⚠️ 上面的中文（`===` 行、stderr 消息）在**本机 GBK 控制台**上是乱码（`������`）。
> 原文如右：`=== A) metrics（无 context-file） ===` /
> `ERROR: 上下文文件坏了：… 第 1 行不是合法 JSON：Expecting property name enclosed in double quotes: line 1 column 3 (char 2)`。
> **JSON 主体是纯 ASCII，未受影响**；退出码与 JSON 内容均为真实值。

四条语义（都在上面真实输出里）：

* **A** —— 无 `--context-file` ⇒ 打回率全 0、`rate=null`；用量逐键求和正确
  （`input` = 2538 + 10 = 2548，`total` = 20460 + 10 = 20470）；
* **B** —— 带 `--context-file` ⇒ `approved=1 / denied=1 / rate=0.5`（`event` 行不进分母）；
* **C** —— 坏 JSONL ⇒ **exit 2**（数据坏，**不许静默跳过**）；
* **D** —— 空目录 ⇒ exit 0 + `usage_records: 0`（什么都没记过不是错）。

### 3.6 阴性对照（改松校验 ⇒ 必须变红；恢复 ⇒ 必须变绿）

脚本 `var/t6b1_negative.py`（备份 → 注入放松 → 跑用例 → 恢复）：

```
$ .venv/Scripts/python.exe var/t6b1_negative.py
======================================================================
CASE: 放松 bool 检查（去掉 isinstance(value, bool) 判定）
  target test: rejects_bool_value
  pytest exit=1  (0=绿 / 非0=红)
  =========================== short test summary info ===========================
FAILED tests/conformance/test_governance_metrics.py::test_parse_usage_rejects_bool_value
1 failed, 46 deselected in 0.07s
  => RED (符合预期：放松校验后用例变红)
======================================================================
CASE: 放松整数检查（允许浮点）
  target test: rejects_float_values
  pytest exit=1  (0=绿 / 非0=红)
  FAILED tests/conformance/test_governance_metrics.py::test_parse_usage_rejects_float_values[float-zero]
FAILED tests/conformance/test_governance_metrics.py::test_parse_usage_rejects_float_values[nan]
3 failed, 1 passed, 43 deselected in 0.07s
  => RED (符合预期：放松校验后用例变红)
======================================================================
CASE: 放松负数检查
  target test: rejects_negative_value
  pytest exit=1  (0=绿 / 非0=红)
  FAILED tests/conformance/test_governance_metrics.py::test_parse_usage_rejects_negative_value
1 failed, 46 deselected in 0.06s
  => RED (符合预期：放松校验后用例变红)
======================================================================
CASE: 坏行静默跳过（usage_totals 不再抛 ValueError）
  target test: bad_jsonl_line_raises_instead_of_skipping
  pytest exit=1  (0=绿 / 非0=红)
  FAILED tests/conformance/test_governance_metrics.py::test_bad_jsonl_line_raises_instead_of_skipping
1 failed, 46 deselected in 0.19s
  => RED (符合预期：放松校验后用例变红)
======================================================================
CASE: 恢复原文件
  pytest exit=0  (0=绿)
  ...............................................                          [100%]
  47 passed in 1.22s
  => GREEN (恢复后变绿)
======================================================================
finally: metrics.py 已还原到备份
还原后 pytest exit=0
  ...............................................                          [100%]
  47 passed in 1.19s
```

**一处需说明（非缺陷）**：浮点那组是 `3 failed, 1 passed` —— `neg-float`（`-0.5`）那条**仍然绿**，
因为放开浮点后它仍会撞上**负数**检查而抛 `ValueError`（错误理由变了，但仍是 `ValueError`）。
其余三条（`float` / `float-zero` / `nan`）都变红 ⇒ **校验确实被测到了**。

**还原完整性已单独核对**：

```
$ .venv/Scripts/python.exe -c "import pathlib; t=pathlib.Path('v2/governance/metrics.py').read_text(encoding='utf-8'); print('LEN=%d'%len(t)); print('HAS_BOOL_CHECK=%s'%('isinstance(value, bool) or not isinstance(value, int)' in t)); print('HAS_RAISE_JSON=%s'%('raise ValueError(f\"{file_path} 第 {lineno} 行不是合法 JSON：{exc}\") from exc' in t))"
LEN=9761
HAS_BOOL_CHECK=True
HAS_RAISE_JSON=True
```

```
$ .venv/Scripts/python.exe -m pytest tests/conformance -q
259 passed in 2.42s
```

### 3.7 ≥10 条用例逐条贴名与结果（判据 4）

`pytest tests/conformance/test_governance_metrics.py -v` 的真实输出（**47 条全 PASSED**）：

| # | 用例名 | 结果 |
|---|---|---|
| 1 | `test_parse_usage_keeps_all_five_keys_as_is` | PASSED |
| 2 | `test_parse_usage_missing_key_is_not_filled_with_zero` | PASSED |
| 3 | `test_parse_usage_empty_mapping_gives_empty_result` | PASSED |
| 4 | `test_parse_usage_rejects_non_mapping` | PASSED |
| 5 | `test_parse_usage_rejects_float_values[float]` | PASSED |
| 6 | `test_parse_usage_rejects_float_values[float-zero]` | PASSED |
| 7 | `test_parse_usage_rejects_float_values[neg-float]` | PASSED |
| 8 | `test_parse_usage_rejects_float_values[nan]` | PASSED |
| 9 | `test_parse_usage_rejects_negative_value` | PASSED |
| 10 | `test_parse_usage_rejects_bool_value` | PASSED |
| 11 | `test_parse_usage_rejects_string_value` | PASSED |
| 12 | `test_parse_usage_raises_before_returning_anything` | PASSED |
| 13 | `test_unknown_key_is_ignored_and_reported` | PASSED |
| 14 | `test_unknown_key_absent_means_no_ignored_keys_key` | PASSED |
| 15 | `test_record_usage_appends_two_lines` | PASSED |
| 16 | `test_record_usage_writes_null_cost_and_absent_pricing` | PASSED |
| 17 | `test_record_usage_does_not_fill_missing_usage_keys` | PASSED |
| 18 | `test_record_usage_rejects_bad_run_id` | PASSED |
| 19 | `test_record_usage_rejects_bad_at` | PASSED |
| 20 | `test_record_usage_rejects_invalid_usage` | PASSED |
| 21 | `test_usage_totals_sums_across_runs` | PASSED |
| 22 | `test_usage_totals_only_contains_appeared_keys` | PASSED |
| 23 | `test_usage_totals_empty_when_no_records` | PASSED |
| 24 | `test_usage_totals_ignores_unknown_keys_in_records` | PASSED |
| 25 | `test_rejection_rate_zero_rows_is_none` | PASSED |
| 26 | `test_rejection_rate_one_approved_one_denied_is_half` | PASSED |
| 27 | `test_rejection_rate_counts_all_deny_vocabulary[deny]` | PASSED |
| 28 | `test_rejection_rate_counts_all_deny_vocabulary[denied]` | PASSED |
| 29 | `test_rejection_rate_counts_all_deny_vocabulary[reject]` | PASSED |
| 30 | `test_rejection_rate_counts_all_deny_vocabulary[rejected]` | PASSED |
| 31 | `test_rejection_rate_counts_all_approve_vocabulary[approve]` | PASSED |
| 32 | `test_rejection_rate_counts_all_approve_vocabulary[approved]` | PASSED |
| 33 | `test_rejection_rate_ignores_other_kinds` | PASSED |
| 34 | `test_rejection_rate_ignores_unknown_choice_values` | PASSED |
| 35 | `test_rejection_rate_all_denied_is_one` | PASSED |
| 36 | `test_metrics_snapshot_shape` | PASSED |
| 37 | `test_metrics_snapshot_default_rows_is_empty` | PASSED |
| 38 | `test_bad_jsonl_line_raises_instead_of_skipping` | PASSED |
| 39 | `test_read_jsonl_rows_missing_file_is_empty` | PASSED |
| 40 | `test_cli_metrics_prints_one_line_json` | PASSED |
| 41 | `test_cli_metrics_with_context_file_computes_rejection_rate` | PASSED |
| 42 | `test_cli_metrics_bad_context_file_exits_2` | PASSED |
| 43 | `test_cli_metrics_bad_usage_file_exits_2` | PASSED |
| 44 | `test_cli_metrics_missing_context_file_exits_1` | PASSED |
| 45 | `test_cli_metrics_on_empty_dir_still_exits_0` | PASSED |
| 46 | `test_cli_metrics_dir_flag_accepted_after_subcommand` | PASSED |
| 47 | `test_usage_keys_are_the_five_contract_keys` | PASSED |

---

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（259 不许红） | ✅ **306 passed**；剔除新文件后 **259 passed**（既有零红） | §3.1 / §3.2 |
| 2 | `python scripts/governance.py --dir <tmp> metrics` 真实输出 + exit 0 | ✅ **EXIT=0** + 单行合法 JSON（含 A/B/C/D 四场景） | §3.5 |
| 3 | drift exit 0；vendor 零改动 | ✅ `DRIFT_EXIT=0`；`git diff --name-only vendor/` 空 | §3.3 / §3.4 |
| 4 | ≥10 条用例逐条贴名与结果 | ✅ **47 条逐条列出**（§3.7）+ 4 处阴性对照（§3.6） | §3.6 / §3.7 |
| 5 | 回执七节 + 真实输出 | ✅ 本文件（模板：`G:\Agentwork_mvp\m1-agent-run-control-plane\.handoff\RESULT模板.md`） | — |

**判据 §2.3 的 10 条要求逐条落地**：

| TASK §2.3 要求 | 落在哪条用例 |
|---|---|
| ① 合法 5 键原样 / 缺 `cacheWrite` 不补 0 | 用例 1 / 2 |
| ② 浮点 / 负数 / `True` ⇒ `ValueError` | 用例 5–10 |
| ③ 未知键忽略且报 `ignored_keys` | 用例 13 / 14 |
| ④ `record_usage` 两次 ⇒ 两行 / 可解析 / `cost_micro_usd` 为 null | 用例 15 / 16 |
| ⑤ `usage_totals` 两 run 求和 / 只含出现过的键 | 用例 21 / 22 |
| ⑥ `rejection_rate` 0 条 ⇒ `rate=None`；1+1 ⇒ 0.5；`reject`/`rejected` 也计 denied | 用例 25 / 26 / 27–30 |
| ⑦ 无关 kind（event/answer）不进分母 | 用例 33 |
| ⑧ `metrics_snapshot` 形状（含 note） | 用例 36 |
| ⑨ CLI `metrics --dir 临时目录` ⇒ 单行合法 JSON、exit 0 | 用例 40 |
| ⑩ 坏 JSONL ⇒ 抛错 / exit 2（不许静默跳过） | 用例 38 / 42 / 43 |

---

## 5. 遗留 / 不确定 / 需要拍板

1. **`parse_usage` 的返回形状是「扁平 dict + 可选 `ignored_keys`」** —— TASK 写的是
   「未知键**忽略但在返回里报 `ignored_keys`**」。若返回里**总是**带 `ignored_keys`，
   则「合法 5 键 ⇒ **原样**」就不成立（`parse_usage(raw) == raw` 会假）。
   本单的取舍：**只有真有未知键时才加这个键** ⇒ 两个要求同时成立。
   代价：合法输入下 `result["ignored_keys"]` 会 `KeyError`（用 `.get(..., [])` 取）。
   **若脑要的是「总是带 `ignored_keys`」**，改 `parse_usage` 一处 + 用例 1/14 两条，
   一分钟可改。
2. **`--context-file` 只吃「一个文件」** —— 审批双库是**每事项一个文件**
   （`base_dir/<item_id>.jsonl`，见 `v2/approval/context.py`）。
   TASK §2.2 只点名 `--context-file PATH.jsonl`（单文件），本单照做。
   **多事项汇总**（扫目录拼 rows）**本单未做** —— TASK §1 也没要求。是否要加「`--context-dir`」，
   请脑拍板。
3. **`var/t6b1_probe.py` / `var/t6b1_negative.py` 是本单临时脚本** ——
   放在 `var/` ⇒ 被 `.gitignore` 排除、**不入库**（豁免清单允许，但据实申报）。
   要长期保留可挪进 `scripts/`（**本单未做**，越界）。
4. **`metrics` 子命令不建 `Governor`** —— 只读，不需要状态机，
   也不该因为看一眼用量就把 `var/governance/` 目录建出来。
   这与 `status`（会建目录）行为不同，是有意的。
5. **`usage.jsonl` 无轮转/上限**（同 RESULT-012 §6 第 5 条）—— 只追加，
   长时间运行会无限增长。生产化要加轮转。
6. **`cost_micro_usd` 恒为 `null`** —— M1 现为 `price_snapshot_id=stub` ⇒ 无价格源。
   **本单不造价格表**（造了就等于编账）。真要算成本 ⇒ 需要价格快照源（另派单）。
7. **`v2/governance/__init__.py` 未加 metrics 导出** —— 它不在 TASK §Boundary 里
   （Boundary 只列了 `metrics.py` / `scripts/governance.py` / 测试 / 回执），
   **越界 ⇒ 手不动**。目前 `from v2.governance.metrics import ...` 直接可用，
   `v2.governance` 顶层暂未转出。要不要补，**请脑拍板**（或在下一单的 Boundary 里点名）。

---

## 6. 建议下一步（**不在本单范围，手未执行**）

1. **T6b-2：接 chain**（TASK §1 明说「**不接 chain**（T6b-2 接）」）——
   在 `v2/chain.py` 的 worker 调用点把 `WorkerResult.usage` 经 `record_usage` 记账，
   并把审批双库的 `decided` 行喂给 `rejection_rate`。
   本单已备好 `record_usage` / `rejection_rate` 两个入口。
2. **给 `v2/governance/__init__.py` 补 metrics 导出**（下一单 Boundary 里点名即可）。
3. **价格快照源**（`price_snapshot_id` 从 `stub` 变成真表）⇒ 才能把 `cost_micro_usd` 从 `null` 变成真数。
4. **`usage.jsonl` 轮转**（按大小或条数截断）。
5. **把 `metrics` 挂到 `scripts/delivery_gate.py`** 的门禁里（作为只读一步）。

---

## 7. 下次接着做什么（**写给下一轮的你**）

- **做到哪了**：T6b-1 已交付并全绿 —— `v2/governance/metrics.py`（新建）
  + `scripts/governance.py`（加 `metrics` 子命令）
  + `tests/conformance/test_governance_metrics.py`（47 条）。
  全量 **306 passed**（既有 259 零红），drift exit 0，vendor 零改动，**未 commit**（提交归脑）。
- **下一步第一件事**：读本回执 §5 第 2 条与第 7 条 ——
  下一单大概率是 **T6b-2（接 chain）**：
  ① 在 `v2/chain.py` 的 worker 调用点调 `record_usage`（usage 来自 `WorkerResult.usage`，
  键名是 `inputTokens/outputTokens/cacheReadTokens/cacheWriteTokens/totalTokens`
  —— **注意与本单的 5 键名不同，要做一次显式改名**，见 RESULT-004 §3 的实测输出）；
  ② 把 `ContextStore` 的 `decided` 行喂给 `rejection_rate`。
  动手前先确认「**要不要补 `v2/governance/__init__.py` 的导出**」与「**要不要加 `--context-dir` 多事项汇总**」。
- **要绕开的坑**：
  * 本机 `Edit` 工具**不在权限白名单**（只有 `Read`/`Write`）⇒ 改已存在的文件必须**整份 `Write` 重写**。
  * 复合命令（`cmd && echo`）会被权限拦 ⇒ 判据命令要**单独跑**；要拿退出码就用
    `python -c "import subprocess,sys; ..."` 包一层。
  * 本机控制台是 **GBK**，直接 print 中文会 `UnicodeEncodeError` ⇒ 打印中文用
    `subprocess` + `encoding='utf-8'` 取，或只取退出码；**多行 `python -c` 会被 shell 拦**
    （"Newline followed by #"）⇒ 破坏/恢复脚本**写成 `.py` 文件**再跑（放 `var/`，不入库）。
  * `pytest tests -q` 要 **约 3 分 15 秒** ⇒ 会超过 Bash 工具的 120s 默认超时
    ⇒ 用 `run_in_background: true` 跑，再读输出文件（别在前台等）。
  * 阴性对照脚本**必须先备份再改、且 `finally` 里还原**（本单已做，见 §3.6）；
    还原后要单独核对文件内容与用例数（§3.6 末两段）。
  * `metrics` 的 `--context-file` **坏行 ⇒ exit 2**、**文件不存在 ⇒ exit 1**，
    两者别搞混（判据 §2.2 要求「参数错 1；数据坏 2」）。

---

*V2 · T6b-1 · 2026-11-05 · 手：Claude Code*
