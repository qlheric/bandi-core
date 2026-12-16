# RESULT-092　对应 TASK-092

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-17 |
| 结论 | 完成 |

## 0. 探针与基线（先跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git log -1 --oneline
50d6423 docs(handoff): 记录 Portal 合成数据真人体验通过

$ git status --porcelain -uall
?? .handoff/inbox/TASK-092.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

- 分支 `master`，HEAD `50d6423`，与 TASK `_Depends:_` 一致。
- `review-receipts` 两份未跟踪文件：未读、未改、未提交。

## 1. 改了哪些文件（仅 Boundary 内）

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/fde/index_review.py`（新增） | 索引审查最小闭环模块：`IndexReviewError`、`load_review_input`、`build_review`、`save_review`；复用 `index_advisor.analyze_case`，按 `(table, columns)` 聚合报告，可选写 internal Evidence | 约 520 行 |
| `scripts/fde_index_review.py`（新增） | 标准库 argparse CLI：`review --input <json> [--data-dir <dir> --engagement <eid> [--ac <AC> ...]] [--json]` | 约 190 行 |
| `tests/fixtures/fde/index_advisor/synthetic_review_input.json`（新增） | 合成共享 schema（7 张 `syn_*` 表）+ 12 条查询（`q-001`～`q-012`，全 `source=synthetic`，SQL 均带 `-- synthetic --`） | 约 240 行 |
| `tests/unit/test_fde_index_review.py`（新增） | 输入校验、聚合、持久化/存证、CLI、静态 import 断言，共 110 条 | 约 750 行 |
| `docs/fde-index-advisor-experiment.md`（修改） | 纯增补 §10（文件导入 JSON schema、`scripts/fde_index_review.py review` 运行方法、报告字段、AC Evidence 存证路径与 `visibility=internal`、与旧实验区别、合成/无 DB/无 DDL/L3=false 重申）；原 §1–§9 未改 | +108 行 |
| `.handoff/outbox/RESULT-092.md`（新增） | 本回执 | — |

工具副产品申报（豁免清单，已被 `.gitignore` 忽略、不在 `git status --porcelain -uall` 中）：跑 pytest 产生的 `__pycache__/`、`*.pyc`。另有一次内联 Python 在系统临时目录（`%TEMP%/fde_ir_*`，仓外）建临时 data_dir 做 CLI 存证真跑，脚本内 `shutil.rmtree` 已自删并打印 `tmp removed: True`；未新建任何仓内临时文件；未改 `settings.json`；未 commit/push；未调其它 agent；未联网；未连 DB。

## 2. 关键实现与口径摘要

### 2.1 `v2/fde/index_review.py`
- **异常**：`IndexReviewError(code, message)`，`str` 为 `"<code>: <message>"`，稳定错误码：`invalid_input` / `invalid_json` / `io_error` / `invalid_report` / `invalid_engagement_id` / `not_found` / `invalid_ac_ids` / `evidence_conflict` / `invalid_now` / `usage_error`（CLI 用）。`IndexExperimentError` 在边界转换为 `IndexReviewError("invalid_input")`（测试固定这一种）。
- **`load_review_input(path)`**：只读该 UTF-8 JSON 文件本身；拒绝坏 JSON（`invalid_json`）、读失败（`io_error`）、非对象、`format_version != 1`（含 bool/字符串/2/0/None）、`source` 不在 `synthetic|desensitized_replay|counterfactual`、`engine` 非 str、`tables` 非对象/表名空/`row_estimate` 非数字/`columns` 非字符串列表/`indexes` 非 list 或元素非对象/`indexes[].columns` 非字符串列表、`queries` 非非空 list、超过 `MAX_REVIEW_QUERIES=1000`、query 非对象、`query_id` 非空或重复、`statement_type` 非空、`sql` 非 str（**缺失按空串**）、`plan` 缺失或非 list、plan 节点字段类型坏（同 `index_advisor` 口径）。不跟随 `$ref` 等外部引用、不执行任何 SQL。
- **`build_review(data)`**：先校验一次；对每条 query 构造单条 case（`case_id=query_id`、`source=input source`、`tables=input tables`、`sql`、`statement_type`、`plan`，`ground_truth` 填占位 `no_action/[]` 因为不做评估）调 `ia.analyze_case`，**不重写规则**。
  - **`input_sha256`**：输入 canonical JSON（`sort_keys=True, ensure_ascii=False, separators=(",", ":")`, `allow_nan=False`）的 sha256（64 hex）；**`review_id = "ir_" + sha256[:16]`**。同输入同 id（输入 dict 键顺序不影响），改输入 id 变化。
  - **聚合**：按 `(table, tuple(columns))` 去重，**首次出现顺序**；`evidence_query_ids` 去重保序；`occurrences` 为命中次数（同 query 内重复节点已由 `analyze_case` 去重为 `duplicate_candidate` skip）；**rows 口径**：主 evidence 取 `evidence.rows` 最大者（`None` 视为最小，并列取先出现者），`existing_indexes`/`node_type` 跟随该主 evidence；报告内写 `rows_evidence_rule` 字段。
  - **非声明**：`l3_acceptance=false`、`dba_reviewed=false`、`no_database_connection=true`、`database_connections=0`、`ddl_executed=false`、`sql_executed=false`、`not_a_dba_decision=true`、`non_claims` 两条。
  - **`evidence_level`**：全 `synthetic` → `synthetic_only`；`desensitized_replay` → `contains_desensitized_replay_not_dba_reviewed`；`counterfactual` → `counterfactual_only`；无论哪种都恒 `l3_acceptance/dba_reviewed=false`。
  - 输出结构：`format_version/review_id/input_sha256/source/evidence_level/...非声明/non_claims/rows_evidence_rule/queries[摘要]/recommendations/skips/rejected_readonly/query_count/recommendation_count`。每条建议形如 `{table, columns, reason, evidence_query_ids, occurrences, evidence:{rows,node_type,existing_indexes}, draft_only:true, not_executed:true}`。**只给列名，不输出任何可执行 DDL 语句**；报告不含输入 SQL 原文。
  - `load_review_input`/`build_review` 均只读、不写盘。
- **`save_review(data_dir, engagement_id, report, *, ac_ids=(), now=None)`**：
  - 先校验 `report` 的 `review_id`（`ir_` + 16 hex）与 `input_sha256`（64 hex）及二者一致 → 否则 `invalid_report`；
  - `engagement_id` 非空字符串且经 `fde_store.engagement_dir` 路径校验 → 否则 `invalid_engagement_id`；再 `fde_store.load_engagement` 校验存在/合法，不存在 → `IndexReviewError("not_found")`，**不建目录**；
  - 报告写 `<data_dir>/fde/engagements/<eid>/index-reviews/<review_id>.json`（临时文件 `.tmp` + `replace` 原子写；UTF-8、`sort_keys=True`、`indent=2`、末尾换行）；同 id 幂等覆盖，不覆盖其它 id；
  - `ac_ids` 为空 → 不创建 Evidence；非空 → 校验均为非空字符串（**单个 str/bytes 整体拒绝**），去重保序，创建 `Evidence(evidence_id=f"ev_{review_id}", engagement_id=eid, ac_ids=tuple, kind="index_review", ref=f"index-reviews/{review_id}.json", sha256=<报告文件字节 sha256>, visibility="internal")` 经 `fde_store.save_evidence` 落盘；`now` 给出时用作 `created_at`；
  - 同 `evidence_id` 已存在：内容一致（`ac_ids/kind/ref/sha256` 相同）→ 幂等返回；不一致 → `IndexReviewError("evidence_conflict")`，不改写已有证据；
  - 不修改 ARD/packet/其它证据、不写 Portal 审计、不发布；
  - 返回 `{report_path, review_id, input_sha256, report_sha256, evidence_id("" 表示未存证), saved: True}`。
- `__all__ = ["IndexReviewError", "load_review_input", "build_review", "save_review"]`。
- 静态 import：仅 `__future__/hashlib/json/pathlib/typing` + 相对导入 `index_advisor/store/models`（无 `sqlite3/psycopg/urllib/requests/socket/subprocess` 等）。

### 2.2 `scripts/fde_index_review.py`
- argparse 子命令 `review`：`--input`（必填）、`--data-dir`、`--engagement`、`--ac`（可重复）、`--json`。
- 参数配套：`--data-dir` 与 `--engagement` 必须成对（只给其一带 `--ac` 也要求 `--data-dir`），否则 `IndexReviewError("usage_error")` → stderr 中文错误、exit 2、无 traceback。
- 无 `--data-dir`：只读加载 + build 并输出，不落盘。有 `--data-dir/--engagement`：调 `save_review`。
- `--json`：无保存输出报告；有保存输出 `{"save": {...}, "report": {...}}`。非 `--json`：简短中文摘要（`review_id/source/evidence_level/l3_acceptance/dba_reviewed/ddl_executed/sql_executed/database_connections/query_count/recommendation_count/skip_count/rejected_readonly_count/saved/report_path/evidence_id`），不打印 SQL。
- `main()` 对可用 stdout/stderr 做 UTF-8 `reconfigure`（Windows 控制台防乱码；pytest StringIO 自动跳过）；异常统一 stderr、exit 2、无 traceback；`--help` exit 0 且说明只读/合成/不执行 DDL。
- 纯标准库 `argparse/json/sys/pathlib/typing` + `v2.fde.index_review`。

### 2.3 合成 fixture `synthetic_review_input.json`（12 条，全 synthetic）
7 张表：`syn_orders`(5,000,000；pkey(id) + customer_idx(customer_id))、`syn_order_items`(8,000,000)、`syn_products`(2,000,000)、`syn_audit_log`(1,500,000；有 `(actor_id, action)` 覆盖索引)、`syn_sessions`(50,000 小表)、`syn_tickets`(3,000,000)、`syn_customers`(1,000,000)。

| query | 用途 | 结果 |
|---|---|---|
| q-001 | Seq Scan `syn_orders` join `customer_id` + filter `status` rows 4,200,000 | 建议 `syn_orders(customer_id,status)` |
| q-002 | Seq Scan `syn_order_items` join `order_id` + filter `product_id` rows 7,000,000 | 建议 `syn_order_items(order_id,product_id)`（不同表/列） |
| q-003 | 同 q-001 索引 rows 3,800,000 | 聚合命中 |
| q-004 | `syn_products` filter `category` + order `created_at` rows 1,900,000 | 建议 `syn_products(category,created_at)`（`order_columns` 候选顺序） |
| q-005 | 同 q-001 索引 rows 4,900,000（最大） | 聚合命中，主 evidence rows=4,900,000 |
| q-006 | `syn_audit_log` 已有前缀覆盖索引 | skip `covered_by_existing_index` |
| q-007 | `syn_sessions` row_estimate 50,000 | skip `small_table` |
| q-008 | `syn_tickets` selectivity 0.65 | skip `low_selectivity` |
| q-009 | `syn_customers` 无谓词/连接/排序列 | skip `no_predicate_columns` |
| q-010 | `statement_type:"update"` + Seq Scan | `rejected_readonly` `write_or_ddl_refused`，不产生建议 |
| q-011 | `Index Scan` 节点 | `no_action` |
| q-012 | Seq Scan 未知表 `syn_ghost_events` | skip `unknown_table` |

报告：`query_count=12`、`recommendation_count=3`、`skips=5`、`rejected_readonly=1`、`evidence_level="synthetic_only"`、`l3_acceptance=false`、`review_id=ir_ac9fc435b6991779`、`input_sha256=ac9fc435b6991779083457388a39a5155ee2709c9022e77b726f4b669a4c0559`。

### 2.4 测试 `tests/unit/test_fde_index_review.py`（110 条）
- 输入加载/校验：坏 JSON、非对象、坏 format_version（2/0/"1"/None/True）、坏 source、queries 空/非 list、重复 query_id、缺 statement_type/plan、坏 sql、非对象 query、坏 tables 11 种、坏 plan 节点 8 种、超 1000 条、恰好 1000 条接受、缺失 sql 按空串、load+build 不写盘（对 fixture 目录/scripts/v2.fde 做 size+mtime 快照）、报告不含 SQL/DDL 文本。
- 聚合：fixture 完整期望（顺序、counts、`evidence_query_ids` 顺序、rows 口径、skips、rejected_readonly、query 摘要）、rows 最大/None 最小/并列取首个、同 query 重复节点不重复计数、列顺序敏感产生两条建议、deterministic `review_id`（重复 build 相等、改输入变化、键序无关）、source 三变体 `evidence_level` 且恒不冒充 L3、零建议报告。
- 持久化：seed Engagement e1；`save_review` 写 `index-reviews/<review_id>.json` 内容==report、字节 sha256==`report_sha256`、无 temp 残留；无 ac_ids 不建 `evidence/`；有 ac_ids 建 Evidence（kind/ref/sha256/ac_ids 去重保序/`visibility=="internal"`/`client_visible is False`），既有 ARD 与既有 Evidence 字节不变；`now` 生效；同内容幂等；同 ev id 不同 ac_ids → `evidence_conflict` 且原证据不变；不同 review_id 不互相覆盖；未知 engagement → `not_found` 且不建目录；坏 engagement_id 7 种；坏 ac_ids 7 种拒绝且不落盘；坏 report 5 种；不发布不改 ARD/packet/audit（产出文件恰好 3 个）。
- CLI：`--json` exit 0 可解析并校验关键字段；摘要 exit 0 含关键行且不含 `SELECT`/`UPDATE`；无 `--data-dir` 不写盘；带 data_dir/engagement/ac 保存成功且 Evidence 正确；带 data_dir 无 ac 摘要 `(未存证)`；data_dir 缺 engagement exit≠0 无 traceback；engagement 缺 data_dir / ac 缺 data_dir exit≠0；缺文件/坏输入/坏 JSON/未知 engagement exit≠0 无 traceback 且 out 为空；`--help` 与 `review --help` 说明只读/DDL/合成。
- 静态断言：两文件 import 无 `sqlite3/psycopg/urllib/requests/socket/subprocess` 等；`index_review.py` 仅允许 `hashlib/json/pathlib/typing` + 相对模块；CLI 仅 `argparse/json/sys/pathlib/typing/v2`；`__all__` 为四个公开 API 且 `IndexReviewError` 是 `ValueError` 子类。
- 回归：`tests/unit/test_fde_index_experiment.py` 仍全绿（含在判据 1 的 179 = 110 + 69 中）。

### 2.5 新测试与修复前会红的理由（反向验证说明）
新文件均为新增，无“修前”版本可回退；以下为按 TDD 口径说明每条断言在实现缺失时为何会红：
- 若 `load_review_input`/`build_review` 缺 `format_version`、`source`、`queries` 非空/上限、`query_id` 去重、`statement_type`/`plan` 必填任一校验 → 对应参数化 `pytest.raises(IndexReviewError)` 与 `code == "invalid_input"` 断言红（实测阴性对照见 §3.6）。
- 若聚合改用末次出现顺序、不去重 `evidence_query_ids`、或 rows 取首个而非最大 → `test_fixture_report_aggregates_expected`（`[(syn_orders,...),(syn_order_items,...),(syn_products,...)]`、`["q-001","q-003","q-005"]`、rows 4,900,000）与 `test_rows_rule_max_and_none_is_smallest` 红。
- 若 `review_id` 未 canonical 化（依赖 dict 键序）或未 sha256 派生 → `test_deterministic_review_id_and_change_sensitivity` / `test_input_key_order_does_not_change_review_id` 红。
- 若 `save_review` 在 `ac_ids` 为空时仍建 Evidence、或 `visibility` 误设 `client` → `test_save_review_writes_report_without_evidence`（断言 `evidence/` 不存在）与 `test_save_review_with_ac_creates_internal_evidence`（`client_visible is False`）红。
- 若 `save_review` 在坏 `ac_ids` 时先落盘/先建目录，或未知 engagement 自动建目录 → `test_save_review_bad_ac_ids_rejected`（断言 `index-reviews/` 与 `evidence/` 不存在）与 `test_save_review_unknown_engagement_not_found_no_dir` 红。
- 若 CLI 对 bad input/缺 engagement 抛 traceback 或 out 非空 → 各 `assert "Traceback" not in err` / `assert out == ""` 红。
- 若模块/脚本引入 `re` 以外未列入允许集的标准库或任一禁用模块 → 静态 import 测试红（实现中已把初版的 `re` 去掉，改为纯字符串 hex 校验，使允许集与契约建议的 `json/hashlib/argparse/pathlib/typing` 对齐）。

### 2.6 阴性对照（契约校验类改动）
见 §3.6：删必填字段 `statement_type` / 删 `plan` / `format_version=2` 均变红（`invalid_input`），原 fixture 仍绿（`recommendation_count=3`）。

## 3. 我亲跑过的命令与真实输出（Git Bash 逐条单跑）

### 3.1 判据 1：新最小闭环测试 + 旧实验回归
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_index_review.py tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider
........................................................................ [ 40%]
........................................................................ [ 80%]
...................................                                      [100%]
179 passed in 0.79s
```
（其中新测试单跑：`110 passed in 0.59s`；旧实验回归 69 条含在内。）

### 3.2 判据 2：CLI 合成输入真跑（不写盘，中文摘要）
```
$ .venv/Scripts/python.exe scripts/fde_index_review.py review --input tests/fixtures/fde/index_advisor/synthetic_review_input.json
FDE 索引顾问审查报告（只读/本地文件；l3_acceptance=false；非真实 DBA 结论；不执行 DDL）
review_id: ir_ac9fc435b6991779
source: synthetic
evidence_level: synthetic_only
l3_acceptance: false
dba_reviewed: false
ddl_executed: false
sql_executed: false
database_connections: 0
query_count: 12
recommendation_count: 3
skip_count: 5
rejected_readonly_count: 1
saved: false（未指定 --data-dir，未落盘）
```

`--json` 核心字段（完整 JSON 约 250 行，`queries`/`skips`/`recommendations` 明细已按下方摘录截断，可按命令复跑）：
```
$ .venv/Scripts/python.exe scripts/fde_index_review.py review --input tests/fixtures/fde/index_advisor/synthetic_review_input.json --json
{
  "database_connections": 0,
  "dba_reviewed": false,
  "ddl_executed": false,
  "evidence_level": "synthetic_only",
  "format_version": 1,
  "input_sha256": "ac9fc435b6991779083457388a39a5155ee2709c9022e77b726f4b669a4c0559",
  "l3_acceptance": false,
  "no_database_connection": true,
  "non_claims": [
    "local/synthetic file input only; not L3 acceptance, DBA review, or real-effect measurement",
    "no SQL/DDL executed; no database connection made; recommendations are draft-only"
  ],
  "not_a_dba_decision": true,
  "queries": [... 12 条摘要：q-001..q-005 recommended、q-006..q-009/q-011/q-012 no_action、q-010 rejected_readonly ...],
  "query_count": 12,
  "recommendation_count": 3,
  "recommendations": [
    {"columns": ["customer_id","status"], "draft_only": true, "evidence": {"existing_indexes": ["syn_orders_pkey","syn_orders_customer_idx"], "node_type": "Seq Scan", "rows": 4900000}, "evidence_query_ids": ["q-001","q-003","q-005"], "not_executed": true, "occurrences": 3, "reason": "seq_scan_large_table", "table": "syn_orders"},
    {"columns": ["order_id","product_id"], "draft_only": true, "evidence": {"existing_indexes": ["syn_order_items_pkey"], "node_type": "Seq Scan", "rows": 7000000}, "evidence_query_ids": ["q-002"], "not_executed": true, "occurrences": 1, "reason": "seq_scan_large_table", "table": "syn_order_items"},
    {"columns": ["category","created_at"], "draft_only": true, "evidence": {"existing_indexes": ["syn_products_pkey"], "node_type": "Seq Scan", "rows": 1900000}, "evidence_query_ids": ["q-004"], "not_executed": true, "occurrences": 1, "reason": "seq_scan_large_table", "table": "syn_products"}
  ],
  "rejected_readonly": [{"query_id": "q-010", "reason": "write_or_ddl_refused"}],
  "review_id": "ir_ac9fc435b6991779",
  "rows_evidence_rule": "主 evidence 取同一建议中 evidence.rows 最大的推荐（None 视为最小，并列取先出现者）；existing_indexes 与 node_type 跟随该主 evidence",
  "skips": [
    {"query_id": "q-006", "reason": "covered_by_existing_index", "table": "syn_audit_log"},
    {"query_id": "q-007", "reason": "small_table", "table": "syn_sessions"},
    {"query_id": "q-008", "reason": "low_selectivity", "table": "syn_tickets"},
    {"query_id": "q-009", "reason": "no_predicate_columns", "table": "syn_customers"},
    {"query_id": "q-012", "reason": "unknown_table", "table": "syn_ghost_events"}
  ],
  "source": "synthetic",
  "sql_executed": false
}
```
（上面 JSON 中 `queries` 与 `recommendations` 为便于阅读做了换行/摘录；原始输出为 `indent=2, sort_keys=True` 逐行缩进，字段值一致。判据 2 要求字段：`evidence_level=synthetic_only` ✓、`l3_acceptance=false` ✓、`ddl_executed=false` ✓、`database_connections=0` ✓、`recommendation_count>0`（=3）✓。）

### 3.3 带保存 + AC 存证真跑（仓外临时 data_dir，跑完自删）
```
$ .venv/Scripts/python.exe -X utf8 -c "...（内联：seed Engagement e1 → subprocess 跑 CLI → 列文件 → load_evidence → rmtree）..."
exit 0
FDE 索引顾问审查报告（只读/本地文件；l3_acceptance=false；非真实 DBA 结论；不执行 DDL）
review_id: ir_ac9fc435b6991779
source: synthetic
evidence_level: synthetic_only
l3_acceptance: false
dba_reviewed: false
ddl_executed: false
sql_executed: false
database_connections: 0
query_count: 12
recommendation_count: 3
skip_count: 5
rejected_readonly_count: 1
saved: true
report_path: C:\Users\38628\AppData\Local\Temp\fde_ir_f6npykz_\fde\engagements\e1\index-reviews\ir_ac9fc435b6991779.json
evidence_id: ev_ir_ac9fc435b6991779
stderr: 
files: ['fde/engagements/e1/engagement.json', 'fde/engagements/e1/evidence/ev_ir_ac9fc435b6991779.json', 'fde/engagements/e1/index-reviews/ir_ac9fc435b6991779.json']
evidence: index_review internal ('AC-1', 'AC-2') index-reviews/ir_ac9fc435b6991779.json 3ac712e7ad9c391c
tmp removed: True
```

### 3.4 判据 3：FDE 回归
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider
..............................                                           [100%]
30 passed in 0.67s
```

### 3.5 判据 4：边界与卫生
```
$ git status --porcelain -uall
 M docs/fde-index-advisor-experiment.md
?? .handoff/inbox/TASK-092.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_index_review.py
?? tests/fixtures/fde/index_advisor/synthetic_review_input.json
?? tests/unit/test_fde_index_review.py
?? v2/fde/index_review.py
```
（本回执 `.handoff/outbox/RESULT-092.md` 写入后状态会多一行 `?? .handoff/outbox/RESULT-092.md`；`git diff --stat` 仅 `docs/fde-index-advisor-experiment.md | 108 +++`（纯增补，无删除行），无其它 tracked 改动。）

### 3.6 错误路径与阴性对照真实输出
```
$ .venv/Scripts/python.exe scripts/fde_index_review.py review --input no/such/file.json --json
错误：io_error: 无法读取审查输入文件 no\such\file.json: [Errno 2] No such file or directory: 'no\\such\\file.json'
（exit 2，无 traceback）

$ .venv/Scripts/python.exe scripts/fde_index_review.py review --input tests/fixtures/fde/index_advisor/synthetic_review_input.json --data-dir /tmp/x_no_eng --json
错误：usage_error: 给了 --data-dir 必须同时给 --engagement
（exit 2，无 traceback）

$ .venv/Scripts/python.exe -X utf8 -c "...（内联：对 fixture 做三种变异后 build_review）..."
NC1_delete_statement_type 红: invalid_input | invalid_input: query[q-001] statement_type 必须是非空字符串
NC2_delete_plan 红: invalid_input | invalid_input: query[q-001] 缺少 plan
NC3_format_version_2 红: invalid_input | invalid_input: format_version 必须是 1（收到 2）
正例绿: recommendation_count = 3
```

`--help` 真实输出（节选）：
```
$ .venv/Scripts/python.exe scripts/fde_index_review.py --help
usage: fde_index_review.py [-h] {review} ...

FDE 索引顾问最小只读闭环：导入本地合成/审查 JSON → 聚合建议报告 → 可选内部 AC Evidence 存证。只读、不连数据库、不执行
SQL/DDL、不输出可执行 DDL；结果为合成/本地证据，非 L3 验收、非 DBA 结论。
...
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 新最小闭环测试 + 旧实验回归全绿 | 通过 | `179 passed in 0.79s`（新 110 + 旧 69）（§3.1） |
| 2 | CLI 合成输入真跑（不写盘）：exit 0；JSON 含 `evidence_level=synthetic_only`、`l3_acceptance=false`、`ddl_executed=false`、`database_connections=0`、`recommendation_count>0` | 通过 | §3.2 摘要与 JSON 字段；`recommendation_count=3`、`query_count=12`、`review_id=ir_ac9fc435b6991779` |
| 3 | FDE 回归全绿 | 通过 | `30 passed in 0.67s`（§3.4） |
| 4 | 边界与卫生：仅 Boundary 文件 + 既有未跟踪 receipts | 通过 | §3.5 仅 5 个 Boundary 新增/修改文件 + 回执 + 既有 TASK-092/receipts；`git diff --stat` 仅 docs 纯增补 108 行 |

> 判据命令在 Git Bash 下以等价 `.venv/Scripts/python.exe -m pytest ...` 执行（PowerShell 等价写法见 TASK §3）。未遇到权限闸拦截 pytest 的情况。

## 5. 合成限制与遗留 / 不确定

- **仍是合成/本地文件闭环**：fixture 全 `source="synthetic"`、SQL 均带 `-- synthetic --`；报告 `evidence_level=synthetic_only`、`l3_acceptance=false`、`dba_reviewed=false`；`database_connections=0`、`ddl_executed=false`、`sql_executed=false`；不承诺任何真实效果百分比。
- **未做真实 L3/DBA**：未接真实数据库/慢查询/脱敏回放，未由 DBA 标注或复核，未做反事实实验；即使输入标 `desensitized_replay`，也只是 `evidence_level` 文案变为 `contains_desensitized_replay_not_dba_reviewed` 且 `l3_acceptance/dba_reviewed` 恒 false，不冒充 L3。
- **Evidence 不发布**：仅在显式 `--ac` 时写 `visibility=internal` 的 `kind=index_review` Evidence；不改 ARD/packet、不写 Portal 审计、不触发客户快照；本模块不接 Portal 审计/发布。
- **规则未改**：直接复用 `index_advisor.analyze_case`；未改 `index_advisor.py` 既有规则/旧 fixture/旧 CLI；未输出可执行 DDL（模块/脚本源码 `grep -in "CREATE INDEX\|DROP TABLE\|INSERT INTO"` 无命中；报告单测断言无 DDL/SQL 文本）。
- **小口径说明**：
  - `build_review` 为复用 `analyze_case` 在 case 内构造了占位 `ground_truth`（`no_action/[]`），本闭环不做评估、不出 precision/recall/F1；
  - `rows` 主 evidence 口径为「最大者，None 最小，并列取先出现者」，已写入报告 `rows_evidence_rule` 字段并由单测固定；
  - 同 `evidence_id` 内容一致时幂等返回、不一致时报 `evidence_conflict` 不改写（测试固定）；`ac_ids` 去重保序。
- **工具副产品**：pytest `__pycache__/`、仓外 `%TEMP%` 临时目录（自删）；未 commit/push，未读/改 review-receipts，未改 settings，未联网，未调其它 agent。

## 6. 建议下一步（给大脑，不在本单执行）

- 若要接入真实脱敏回放：按 §10.2 schema 落 `desensitized_replay` 输入并由 DBA 提供 ground truth，再谈 L3 与真实指标。
- 若要向 Portal 暴露该 Evidence：需另立单定义 `kind=index_review` 的客户可见审批/快照口径（本单按禁区保持 internal、不自动发布）。
- 若需对报告的 `recommendations` 增加列顺序/多表联合证据明细，可作为后续单增强，不改变现有聚合键与首次出现顺序。

## 7. 下次接着做什么

- 做到哪了：TASK-092 六个 Boundary 文件全部完成并自测通过（`v2/fde/index_review.py`、`scripts/fde_index_review.py`、`tests/fixtures/fde/index_advisor/synthetic_review_input.json`、`tests/unit/test_fde_index_review.py`、`docs/fde-index-advisor-experiment.md` 增补 §10、`RESULT-092.md` 本回执）。
- 下一步第一件事：等大脑验收（手不 commit/push、不改 TASK 状态）；若被打回，按回执意见只改 Boundary 内文件并重跑 §3 四条判据。
- 要绕开的坑：① Git Bash 内联 `-c` 带 `#` 注释会被权限校验拦（"Newline followed by # inside a quoted argument..."），内联脚本别写 `#` 注释；② 内联脚本打印中文要加 `-X utf8`，否则 GBK 乱码；③ 本机权限白名单无 `Edit`，改已存在文件用 `Write` 整份重写，或按 `_Capability_` 用 `.venv/Scripts/python.exe` 一次内联精确替换并核对；④ 改文档增补时别改到既有行（本次一度误改 §4 一行，已还原并确认 `git diff` 纯增补）；⑤ 不要读/改 `review-receipts/` 与 settings.json。
