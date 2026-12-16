# RESULT-096　对应 TASK-096

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-17 |
| 结论 | 完成 |
| 基线 | `36ad22b`（与 TASK `_Depends:_` 一致） |

## 0. 探针与基线（先跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall
?? .handoff/inbox/TASK-096.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ git log --oneline -3
36ad22b docs(handoff): 验收 TASK-095
c698b91 feat(fde): TASK-095 事件账只读对账与迁移预检
7641de8 docs(handoff): 记录下一阶段首段交付

$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_index_review.py tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider
179 passed in 1.09s
```

- 改前基线：`test_fde_index_review.py` 110 条 + `test_fde_index_experiment.py` 69 条 = 179 条全绿；改后 246 条全绿（+67 条新增，旧断言未删未弱化）。
- 两份 `review-receipts` 未读、未改、未提交；TASK 卡未改；未 commit/push；未联网；未调其它 agent；未改 settings。
- 工具副产品申报：pytest 产生的 `__pycache__/`、`*.pyc`（已被 `.gitignore` 忽略）；
  仓外临时目录 `C:/Users/38628/AppData/Local/Temp/` 下 3 个临时文件（`fde_096_append_test.txt`、`fde_096_doc_append.md`、
  `fde_096_cli_out.json`）用于给测试/文档做单次文本追加与 CLI 输出暂存，**跑完已删**，复查 `leftover: []`；仓内未新建临时文件。

## 1. 改了哪些文件（全部在 Boundary 内）

| 文件 | 改动 |
|---|---|
| `v2/fde/index_review.py` | 修改（+172/-1：新增目录包常量、`_read_dir_file`/`_load_json_object`/`_validate_meta`/`_load_queries_jsonl`/`_load_review_dir`，`load_review_input` 对目录分支；单文件路径原样） |
| `scripts/fde_index_review.py` | 修改（仅 `--input` 帮助文字 + 子命令 description 提及目录包，其它行为不变；numstat 16+/7-） |
| `tests/fixtures/fde/index_advisor/synthetic_bundle/meta.json` | **新增** |
| `tests/fixtures/fde/index_advisor/synthetic_bundle/tables.json` | **新增**（4 张 `syn_*` 合成表） |
| `tests/fixtures/fde/index_advisor/synthetic_bundle/queries.jsonl` | **新增**（8 条合成 query + 1 个空行） |
| `tests/unit/test_fde_index_review.py` | 追加 542 行（该文件 110→177 条，+67；旧 110 条未删未改） |
| `docs/fde-index-advisor-experiment.md` | 追加 §10.8「目录包输入（TASK-096）」（+49 行，纯追加，原文 0 改动） |
| `.handoff/outbox/RESULT-096.md` | 本回执 |

`git diff --stat`：

```
 docs/fde-index-advisor-experiment.md |  49 ++++
 scripts/fde_index_review.py          |  23 +-
 tests/unit/test_fde_index_review.py  | 542 +++++++++++++++++++++++++++++++++++
 v2/fde/index_review.py               | 173 ++++++++++-
 4 files changed, 779 insertions(+), 8 deletions(-)
```

未改：`index_advisor.py`、旧实验 runner/fixture、API/Portal/前端/审批、旧测试、settings、TASK 卡、`review-receipts`。

## 2. 关键 diff 与规则

### 2.1 目录包加载（`v2/fde/index_review.py`）

- 常量：`REVIEW_DIR_META_FILE="meta.json"`、`REVIEW_DIR_TABLES_FILE="tables.json"`、`REVIEW_DIR_QUERIES_FILE="queries.jsonl"`、
  `REVIEW_DIR_FILES`（固定三文件，不读 meta 指定的任意路径、不读目录内其它文件）、`MAX_REVIEW_DIR_FILE_BYTES = 20MB`。
- `load_review_input(path)`：`path.is_dir()` → `_load_review_dir(path)`；否则走原有单文件读取（代码原样，错误消息不变）。
  目录不存在按普通文件路径走 `io_error`（原有行为）。
- `_read_dir_file(dir, dir_resolved, name)`：
  - 缺文件 → `IndexReviewError("invalid_input", "目录包缺少必需文件 <name>")`；
  - symlink 且解析后不在目录内 → `invalid_input`（"不允许是指向目录外的符号链接"）；目录内 symlink 按普通文件读；
  - 非普通文件（如成员是目录）→ `invalid_input`；`stat`/读失败 → `invalid_input`（不抛裸异常）；
  - 大小 > `MAX_REVIEW_DIR_FILE_BYTES` → `invalid_input`（带大小与上限）；
  - `read_text(encoding="utf-8")` 非 UTF-8 → `invalid_input`（仅给异常类型，不回显内容）。
- `meta.json`：`_load_json_object` 要求 JSON 对象；`_validate_meta`：未知字段拒绝（只允许 `format_version`/`source`/`engine`）；
  `format_version` 必须 int 且 ==1（bool 拒绝）；`source` 必须 ∈ `VALID_SOURCES`；可选 `engine` 缺省 `""`，存在必须 str。
- `tables.json`：`_load_json_object` 要求 JSON 对象，直接作为 `tables`（不接受包裹 list）；表定义校验沿用 `_validate_tables`。
- `queries.jsonl`：`text.splitlines()` 行号从 1 起；`line.strip()` 空行跳过；坏 JSON → `invalid_input`
  `目录包文件 queries.jsonl 第 <lineno> 行非法 JSON: <msg>（第 <col> 列）`（**带行号，不回显该行原文**）；非对象行 → `invalid_input` 带行号；
  逐行累计 > `MAX_REVIEW_QUERIES` → `invalid_input` 带上限与行号；0 条 → `invalid_input` "不含任何查询"。
  重复/缺失/空 `query_id`、缺 `statement_type`/`plan` 等由组装后的 `_validate_review_input` 报错（同一口径）。
- 组装：`{"format_version":1,"source":meta["source"],"engine":meta.get("engine",""),"tables":tables,"queries":queries}`
  → 调同一 `_validate_review_input` → 返回该 dict。canonical 算法（`build_review` 内 `_canonical_json`）未改，
  故同内容目录包与单 JSON bundle 的 `input_sha256`/`review_id`/报告完全一致。
- 只读：全程无任何 `mkdir`/写文件/锁；`load_review_input` 目录分支只 `read_text`。
- `build_review`/`save_review` 未改；`__all__` 未改；仅用标准库 `json`/`pathlib`/`hashlib`。

### 2.2 CLI（`scripts/fde_index_review.py`）

- `review --input` 帮助改为「单 JSON bundle 文件，或目录包（meta.json+tables.json+queries.jsonl）」，`review` 子命令 description 提及两种输入；
  其余参数/逻辑/错误处理未动；`review --input <dir> --json` 以及带 `--data-dir/--engagement/--ac` 保存均走同一 `load_review_input`。

### 2.3 新合成目录包 fixture（`synthetic_bundle/`）

- `meta.json`：`{"format_version":1,"source":"synthetic","engine":"postgresql"}`（完全合成）。
- `tables.json`：4 张 `syn_*` 合成表：`syn_ledger_entry`（400 万行，已有 `(account_id, entry_date)` 索引）、`syn_shipment`（250 万行）、
  `syn_coupon`（2 万行小表）、`syn_parcel_tag`（120 万行）。
- `queries.jsonl`：8 条合法 query（另含 1 行空行验证跳过），全部 `sql` 带 `-- synthetic --`，仅作数据、不被执行：
  - `q-dir-001`/`q-dir-002`：`syn_ledger_entry` 同索引 `(account_id, kind)` 两次命中聚合（`occurrences=2`，rows 取最大 4100000）；
  - `q-dir-003`：`syn_shipment(carrier_code, shipped_on)`（含 order 列）第二条建议；
  - `q-dir-004` 小表 skip、`q-dir-005` 已有前缀索引覆盖 skip、`q-dir-008` 低选择性 skip；
  - `q-dir-006` UPDATE → `rejected_readonly`；`q-dir-007` Index Scan → `no_action`。
  - 结果：`query_count=8`、`recommendation_count=2`、`skips=3`、`rejected_readonly=1`、`review_id=ir_293a69eca87261f3`。

### 2.4 测试增补（`tests/unit/test_fde_index_review.py`，追加 67 条）

- 目录 fixture：加载成功；结构字段等于把三文件合为单 bundle 读取结果（`source/engine/tables/queries` 及整 dict 相等）；
  `build_review` 对目录与等价单 JSON bundle 得到相同 `input_sha256`、`review_id`、整份报告；`synthetic_only`/`l3_acceptance=false`/
  `database_connections=0`/`ddl_executed=false`/`recommendation_count=2`；报告不含 DDL 与 SQL 原文/敏感片段；空行跳过；
- 确定性/只读：加载+构建前后目录文件 (size, mtime_ns) 不变、不新增 lock/tmp 文件；放无关文件（`notes.txt`、坏 `extra_queries.jsonl`）
  不影响结果，删掉后报告相同；缺省 engine 等价 `""` 且与显式 `""` 单 bundle 同 `review_id`；
- 错误（全部 `IndexReviewError`、`code="invalid_input"`，缺目录 `io_error`）：缺 meta/tables/queries；meta 坏 JSON/非对象/
  format_version≠1/缺失/坏 source/非 str engine/未知字段；tables 坏 JSON/非对象/坏结构；queries 坏 JSON 行（错误带"第 3 行"且不含标记原文）、
  非对象行（带行号）、重复 query_id、缺/空 query_id、缺 statement_type/plan、全空/非 UTF-8、>1000 条、恰好 1000 条可接受、
  文件超大小上限（monkeypatch 常量）、成员为目录、坏输入不新建任何文件、指向目录外的 symlink 拒绝（环境不支持则 skip）；
- 回归：旧 110 条未删未弱化，单文件 `load_review_input`/`build_review`/`save_review`/CLI 旧断言全部保留并通过；
  静态导入断言保留（`index_review.py` 只多了 `json`/`pathlib`/`hashlib` 内已有导入，无 DB/网络/subprocess）；
- CLI 目录包：`review --input <fixture_dir> --json` exit0 报告字段齐全且 `recommendation_count>0`；不写盘；
  带临时 data_dir/engagement/ac 保存（报告 + internal Evidence）；与等价单 bundle 同 review_id；
  坏目录/missing tables 文件 → exit 非 0、`Traceback` 不出现、stderr 含 `错误`/`invalid_input`、stdout 空；`review --help` 提及目录包与三文件名。

## 3. 验收判据真实输出（亲跑）

> 权限闸说明：本机 allow 列表不含 PowerShell 的 `Set-Location; &` 形式与 shell 管道 `PIPESTATUS`，以下用等价
> `.venv/Scripts/python.exe -m pytest` 直接运行；CLI 判据用 `.venv/Scripts/python.exe -c` 内子进程跑同一命令行取退出码与输出。

### 判据 1：索引最小闭环 + 旧实验回归

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_index_review.py tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider
........................................................................ [ 29%]
........................................................................ [ 58%]
........................................................................ [ 87%]
..............................                                           [100%]
246 passed in 1.53s
```

### 判据 2：CLI 目录包真跑（不写盘）

```
$ .venv/Scripts/python.exe scripts/fde_index_review.py review --input tests/fixtures/fde/index_advisor/synthetic_bundle --json
（经子进程捕获）exit= 0 stderr= ''
{'review_id': 'ir_293a69eca87261f3', 'evidence_level': 'synthetic_only', 'l3_acceptance': False,
 'dba_reviewed': False, 'database_connections': 0, 'ddl_executed': False, 'sql_executed': False,
 'query_count': 8, 'recommendation_count': 2}
```

（另：直接管道运行 `... --json | python -c 提取字段` 也得到同一组字段：`l3_acceptance False`、`database_connections 0`、
`ddl_executed False`、`recommendation_count 2`。）

### 判据 3：FDE 回归

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider
............................................                             [100%]
44 passed in 1.21s
```

### 判据 4：边界与卫生

```
$ git status --porcelain -uall
 M docs/fde-index-advisor-experiment.md
 M scripts/fde_index_review.py
 M tests/unit/test_fde_index_review.py
 M v2/fde/index_review.py
?? .handoff/inbox/TASK-096.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/fixtures/fde/index_advisor/synthetic_bundle/meta.json
?? tests/fixtures/fde/index_advisor/synthetic_bundle/queries.jsonl
?? tests/fixtures/fde/index_advisor/synthetic_bundle/tables.json
```

仅 Boundary 文件 + 既有未跟踪 `TASK-096.md` 与两份 receipts（未读未改）。

## 4. 新测试「修复前会红」理由（实测）

用 `git show HEAD:v2/fde/index_review.py` 的旧版模块直接执行（不改工作区文件）：

```
old code -> io_error | 无法读取审查输入文件 tests\fixtures\fde\index_advisor\synthetic_bundle: [Errno 13] Permission denied ...
```

旧版 `load_review_input` 把目录当文件 `read_text` → 失败（`io_error`）；目录包全部 67 条新增测试在旧代码下均会红（无法加载目录、CLI 目录 exit 非 0、无目录错误分支）。
新版下全部 246 条绿。

## 5. 合成限制与遗留

- 仍是**合成/本地文件基准**：`evidence_level=synthetic_only`、`l3_acceptance=false`、`dba_reviewed=false`、
  `database_connections=0`、`ddl_executed=false`、`sql_executed=false`、`not_a_dba_decision=true`；**不是 L3 验收、不替代 DBA 复核**，不承诺真实效果；
- 未执行任何 SQL/DDL（输入 `sql` 仅作数据，含 `-- synthetic --` 标记），未连接任何数据库；报告只含 `(table, columns)` 草案，无可执行 DDL；
- 目录包加载不跟随 `$ref`、不读目录其它文件、不写任何文件/锁/缓存；单文件 20MB 大小上限为保守保护；
- 遗留：真实 L3 回放、DBA 复核、反事实实验、Portal/客户推送均未做且不在本单范围。

## 6. 下次接着做什么

- 待大脑验收本单；若后续要把目录包作为团队输入标准，可在下一单评估 CLI 增加 `--strict`/输出目录包路径等（需另派单，不在本单范围）。
