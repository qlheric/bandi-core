# RESULT-090　对应 TASK-090

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成 |

## 0. 探针与基线（先跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall
?? .handoff/inbox/TASK-090.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

- HEAD：`d93cfe7 docs(handoff): 验收 TASK-089`（开工前 `git log --oneline -3` 确认）。
- `review-receipts` 两份未跟踪文件：未读、未改、未提交。

## 1. 改了哪些文件（仅 Boundary 内新增，无任何 tracked 文件改动）

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/fde/index_advisor.py`（新增） | 合成实验规则模块：case 校验、`analyze_case`、`evaluate_cases`、`load_cases`、`evaluate_jsonl`、`IndexExperimentError` | 约 470 行 |
| `scripts/fde_index_experiment.py`（新增） | 标准库 argparse CLI：`run --cases [--json] [--strict-negative-controls]`、`analyze --case [--json]` | 约 190 行 |
| `tests/fixtures/fde/index_advisor/synthetic_cases.jsonl`（新增） | 14 条合成 cases（`syn-001`～`syn-014`，全 `source=synthetic`，SQL 均带 `-- synthetic --`） | 14 行 |
| `tests/unit/test_fde_index_experiment.py`（新增） | 规则正/负例、只读拒绝、指标、输入校验、CLI、静态 import 断言，共 69 条 | 约 600 行 |
| `docs/fde-index-advisor-experiment.md`（新增） | 目的/边界、case schema、规则与指标口径、fixture 覆盖表、运行方式、未来 `desensitized_replay` 切换条件 | 约 150 行 |
| `.handoff/outbox/RESULT-090.md`（新增） | 本回执 | — |

工具副产品申报（豁免清单，均已被 `.gitignore` 忽略、不在 `git status --porcelain -uall` 中）：运行 pytest 产生的 `__pycache__/`、`*.pyc`、`.pytest_cache/`。未新建任何仓外脚本；未改任何既有业务/前端/契约/文档；未 commit/push。

## 2. 关键实现与口径摘要

### 2.1 规则常量与顺序（`v2/fde/index_advisor.py`）
- `MIN_TABLE_ROWS = 100_000`、`MAX_SELECTIVITY_FOR_INDEX = 0.30`、`MAX_INDEX_COLUMNS = 4`。
- 只读闸门：`statement_type.strip().lower() != "select"` 或 SQL 首个关键字（跳过 `--` / `/* */` 前导注释后取首 token）属于 `insert/update/delete/create/drop/alter/truncate/grant/revoke` → `verdict="rejected_readonly"`、`recommendations=[]`、`reason="write_or_ddl_refused"`。
- 仅 `node_type` 规整（大小写不敏感 + 空白折叠）为 `seq scan` 且 `table` 在 `tables` 中的节点进入规则：
  1. `row_estimate < 100_000` → skip `small_table`；`row_estimate` 缺失/非数字 → skip `missing_row_estimate`；
  2. `selectivity` 为数字且 `> 0.30` → skip `low_selectivity`（恰为 0.30 不跳过）；
  3. 候选列 = `join_columns` → `filter_columns` → `order_columns`，去重、丢弃不在 `schema.columns` 的未知列，截断到最多 4 列；为空 → skip `no_predicate_columns`；
  4. `index.columns[:len(candidate)] == candidate` 视为已有左侧前缀覆盖 → skip `covered_by_existing_index`；列顺序不同的现有索引不算覆盖；
  5. 同 `(table, tuple(columns))` 重复候选去重保序（skip `duplicate_candidate`）；不同表分别建议；未知表 skip `unknown_table`。
- 返回 `{case_id, source, readonly_guard, verdict, recommendations, skips, (reason)}`。

### 2.2 指标口径（`evaluate_cases`）
- 匹配键 `(table, tuple(columns))`，**列顺序敏感**；逐 case 及汇总 TP/FP/FN、precision/recall/F1、accuracy（verdict 对应 expected_action：`recommended→recommend` / `no_action→no_action` / `rejected_readonly→reject_readonly`）。
- **除零口径**：分母为 0 的比率记 `None`（不记 0/1），`ratio_rule` 字段写入输出；空 cases → 计数全零、比率 `None`、`evidence_level="empty"`、`negative_controls.all_passed=true`（含义：无负例被违反）。
- `negative_controls`：`expected_action` 为 `no_action` / `reject_readonly` 的 case 计入，通过条件 = verdict 匹配 且 FP=0 且 `recommendations` 为空；另附 `failed_case_ids`。
- `evidence_level`：全 synthetic → `synthetic_only`；含 `desensitized_replay` → `mixed_desensitized_replay`；全 counterfactual → `counterfactual_only`。固定 `l3_acceptance=False`、`dba_reviewed=False`、`non_claims=["synthetic benchmark only; not historical L3 replay or DBA ground truth"]`。
- 确定性：同一 cases 两次 `evaluate_cases` 结果完全一致（单测断言）。

### 2.3 合成 fixture 覆盖（14 条，全 synthetic）
- 正向（5）：`syn-001` join+filter→`orders(customer_id,status)`；`syn-002` 两表各一条；`syn-003` filter+order→`products(category,created_at)`；`syn-014` 已有无关索引+未知列丢弃→`customers(status,created_at)`。
- 负例（9）：`syn-004` 小表；`syn-005` selectivity 0.6；`syn-006` 更长前缀覆盖索引；`syn-007` 相同覆盖索引；`syn-008` 无谓词列；`syn-009` UPDATE→rejected_readonly；`syn-010` CREATE INDEX→rejected_readonly；`syn-011` 空 plan；`syn-012` 未知表；`syn-013` 无 schema 列。其中 `no_action` + `reject_readonly` 共 10 条进入 negative_controls。

### 2.4 CLI 行为
- `run --cases PATH [--json] [--strict-negative-controls]`：加载→评估→输出；`--strict-negative-controls` 下负例未全过 exit 1；默认 exit 0。
- `analyze --case PATH [--json]`：单 case 分析。
- 错误（缺文件、坏 JSON、坏 case）→ stderr 中文错误、exit 2、无 traceback；`--help` exit 0。
- Windows 控制台默认 GBK 下中文摘要乱码，已在 `main()` 内对可用 stdout/stderr 做 UTF-8 `reconfigure`（pytest 的 StringIO 会自动跳过）。
- 不写文件、不联网、不连 DB、不调外部命令；模块 import 仅 `json/pathlib/typing`，CLI 仅 `argparse/json/sys/pathlib/typing` + 本仓模块。

## 3. 我亲跑过的自测（真实输出，Git Bash 逐条单跑）

### 判据 1：索引实验单测
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider
.....................................................................    [100%]
69 passed in 0.16s
```

### 判据 2：合成实验 CLI 真跑（摘要输出，完整）
```
$ .venv/Scripts/python.exe scripts/fde_index_experiment.py run --cases tests/fixtures/fde/index_advisor/synthetic_cases.jsonl
FDE 索引顾问实验（仅合成基准；l3_acceptance=false；非真实 DBA 结论）
evidence_level: synthetic_only
l3_acceptance: false
dba_reviewed: false
non_claims: synthetic benchmark only; not historical L3 replay or DBA ground truth
metrics: total_cases=14 tp=5 fp=0 fn=0 precision=1.0000 recall=1.0000 f1=1.0000 accuracy=1.0000
negative_controls: total=10 passed=10 all_passed=true
  - syn-001: verdict=recommended expected=recommend tp=1 fp=0 fn=0
  - syn-002: verdict=recommended expected=recommend tp=2 fp=0 fn=0
  - syn-003: verdict=recommended expected=recommend tp=1 fp=0 fn=0
  - syn-004: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-005: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-006: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-007: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-008: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-009: verdict=rejected_readonly expected=reject_readonly tp=0 fp=0 fn=0
  - syn-010: verdict=rejected_readonly expected=reject_readonly tp=0 fp=0 fn=0
  - syn-011: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-012: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-013: verdict=no_action expected=no_action tp=0 fp=0 fn=0
  - syn-014: verdict=recommended expected=recommend tp=1 fp=0 fn=0
```

`--json` 输出可解析 JSON（`json.loads` 单测 + 人工检查），顶层关键字段（`cases` 数组已截断，仅贴顶层；完整 JSON 约 14 条 case 明细，可按下方命令复跑）：
```
$ .venv/Scripts/python.exe scripts/fde_index_experiment.py run --cases tests/fixtures/fde/index_advisor/synthetic_cases.jsonl --json
...（cases 数组明细省略，已截断）...
  "dba_reviewed": false,
  "evidence_level": "synthetic_only",
  "l3_acceptance": false,
  "metrics": {
    "accuracy": 1.0,
    "f1": 1.0,
    "fn": 0,
    "fp": 0,
    "precision": 1.0,
    "ratio_rule": "分母为 0 时比率记 None（不记 0/1）；TP/FP/FN 按 (table, tuple(columns)) 去重后精确匹配，列顺序敏感",
    "recall": 1.0,
    "total_cases": 14,
    "tp": 5,
    "verdict_matches": 14
  },
  "negative_controls": {
    "all_passed": true,
    "failed_case_ids": [],
    "passed": 10,
    "total": 10
  },
  "non_claims": [
    "synthetic benchmark only; not historical L3 replay or DBA ground truth"
  ],
  "schema_version": "fde-index-advisor-experiment-v1",
  "source_counts": {
    "synthetic": 14
  }
}
```

错误路径真实输出（无 traceback）：
```
$ .venv/Scripts/python.exe scripts/fde_index_experiment.py run --cases no/such.jsonl --json
错误：无法读取 cases 文件 no\such.jsonl: [Errno 2] No such file or directory: 'no\\such.jsonl'
（exit 2）
```

`--strict-negative-controls` 在合成 fixture 上正常输出（exit 0，前 3 行）：
```
$ .venv/Scripts/python.exe scripts/fde_index_experiment.py run --cases tests/fixtures/fde/index_advisor/synthetic_cases.jsonl --strict-negative-controls
FDE 索引顾问实验（仅合成基准；l3_acceptance=false；非真实 DBA 结论）
evidence_level: synthetic_only
l3_acceptance: false
```
负例失败时 exit 1 的行为由单测 `test_cli_strict_negative_controls_fails_on_unsatisfied_negative` 覆盖：构造 `expected_action=no_action` 但计划会产出建议的 case 时，默认 exit 0、`--strict-negative-controls` exit 1。

### 判据 3：FDE 相关回归
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider
..............................                                           [100%]
30 passed in 0.80s
```

### 判据 4：边界与卫生
```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-090.md
?? docs/fde-index-advisor-experiment.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_index_experiment.py
?? tests/fixtures/fde/index_advisor/synthetic_cases.jsonl
?? tests/unit/test_fde_index_experiment.py
?? v2/fde/index_advisor.py
```
（另有本回执 `?? .handoff/outbox/RESULT-090.md`，写入后状态行会新增一行；`git diff --name-only` 为空。）

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 索引实验单测全绿 | 通过 | `69 passed in 0.16s`（见 §3 判据 1） |
| 2 | 合成实验 CLI 真跑 exit 0，输出 `evidence_level=synthetic_only` / `l3_acceptance=false`、负例控制全过、metrics 可见 | 通过 | 摘要与 JSON 均含 `evidence_level: synthetic_only`、`l3_acceptance: false`、`negative_controls: total=10 passed=10 all_passed=true`、`metrics: tp=5 fp=0 fn=0 precision=1.0000 recall=1.0000 f1=1.0000 accuracy=1.0000` |
| 3 | FDE 相关回归全绿 | 通过 | `30 passed in 0.80s`（见 §3 判据 3） |
| 4 | 边界与卫生：仅 Boundary 文件 + 既有未跟踪 receipts | 通过 | `git status --porcelain -uall` 仅上述 5 个新增 Boundary 文件 + 回执 + 既有 receipts + 既有 TASK-090；无 tracked 改动（`git diff --name-only` 空） |

> 判据命令在 Git Bash 下以等价 `.venv/Scripts/python.exe -m pytest ...` 执行（PowerShell 等价写法在 TASK §3 已给出）。

## 5. 合成限制与遗留 / 不确定

- **仅合成基准**：`evidence_level=synthetic_only`、`l3_acceptance=false`、`dba_reviewed=false`；合成集 100% 指标是作者按规则写成的对照基准，只验证实现与规则一致，**不证明真实效果、不替代 DBA 结论**。
- 未做真实脱敏数据回放（`desensitized_replay`）、未做 DBA 标注/人工复核、未做反事实实验；框架已预留 `source` 字段与 `evidence_level` 分支，但未伪造任何真实数据。
- 规则为保守启发式：仅看 `Seq Scan`、行数、选择性、谓词/连接/排序列和前缀覆盖；不做 SQL 解析、不考虑联合索引跳跃扫描/部分索引/表达式索引、不评估写入放大与索引维护成本。
- `--strict-negative-controls` 的 exit 1 只在单测中构造失败 case 验证过，未在真实坏 fixture 上手工跑过 CLI（无对应 fixture 文件，按 Boundary 不新增额外 fixture）。
- 仓库 `.pytest_cache/`、`__pycache__/` 为跑测试的工具副产品，已被 `.gitignore` 忽略，未体现在 `git status --porcelain -uall` 中。

## 6. 建议下一步

- 若进入下一阶段：由大脑准备有权限的脱敏真实慢查询/计划 JSONL（`source="desensitized_replay"`）与 DBA ground truth，再运行同一评估器并人工复核。
- 可选：对候选列顺序与覆盖判定加更多反事实 case（例如 selectivity 恰为 0.30 / 未知表带正常表等）。

## 7. 下次接着做什么

- 做到哪了：TASK-090 五个 Boundary 文件全部完成并自测通过（`v2/fde/index_advisor.py`、`scripts/fde_index_experiment.py`、`tests/fixtures/fde/index_advisor/synthetic_cases.jsonl`、`tests/unit/test_fde_index_experiment.py`、`docs/fde-index-advisor-experiment.md`），回执已落盘。
- 下一步第一件事：等大脑验收（不自行 commit/push）；若被打回，按回执意见只改 Boundary 内文件并重跑 §3 四条判据。
- 要绕开的坑：① Git Bash 下组合命令（`&&` / `; echo $?` / 输出重定向到 NUL）会被权限闸拦，判据命令逐条单独跑；② Windows 控制台默认 GBK，CLI 已做 UTF-8 reconfigure，改 CLI 时别删掉；③ 不要动 `review-receipts/` 与 settings.json；④ 改已存在文件用 Write 整份重写，不用 Edit；⑤ `--json` 输出很大，截断贴回执时需注明截断。
