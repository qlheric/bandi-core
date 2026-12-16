# FDE 索引顾问自包含合成实验（开发阶段，不冒充 L3）

> 任务：TASK-090　日期：2026-12-16
> 结论口径：`evidence_level=synthetic_only`、`l3_acceptance=false`、`dba_reviewed=false`
> ——**仅合成基准，不证明真实效果，不替代 DBA 复核、真实 L3 回放或反事实分析**。

## 1. 目的

在没有任何真实慢查询、数据库或外部数据的条件下，为 FDE 索引顾问做一套**可复现、确定性、只读**的开发实验：

- 以导入的合成结构化查询/计划/索引/schema 数据（JSONL）为输入；
- 用保守的确定性规则给出索引建议（仅 SELECT 只读查询）；
- 用 ground truth 评估 precision/recall/F1、负例控制与只读拒绝结果；
- 预留 `desensitized_replay` 来源与 DBA ground truth 字段，以后有真实脱敏数据时可直接切 L3 回放。

## 2. 边界（不做什么）

- **不连任何数据库**、不执行 SQL/DDL、不调用外部命令或网络、不装包；
- **不是 SQL 解析器**：`sql` 字段仅作证据展示，只扫描首个关键字判断是否明显为写/DDL（INSERT/UPDATE/DELETE/CREATE/DROP/ALTER/TRUNCATE/GRANT/REVOKE）；不解析语法、不执行；
- 纯标准库：模块只用 `json`/`pathlib`/`typing`，CLI 只用 `argparse`/`json`/`sys`/`pathlib`；
- 不读 cases 路径之外的任何文件、不写任何文件；
- 不含真实客户 schema/查询；fixture 全部 `source="synthetic"` 且 SQL 带 `-- synthetic --` 标注。

## 3. Case schema

JSONL 每行一个对象：

```json
{
  "case_id": "syn-001",
  "source": "synthetic",
  "engine": "postgresql",
  "sql": "-- synthetic -- SELECT ...",
  "statement_type": "select",
  "tables": {
    "orders": {
      "row_estimate": 5000000,
      "columns": ["id", "customer_id", "status", "created_at"],
      "indexes": [{"name": "orders_pkey", "columns": ["id"], "unique": true}]
    }
  },
  "plan": [
    {"node_type": "Seq Scan", "table": "orders", "rows": 4200000,
     "filter_columns": ["status"], "join_columns": ["customer_id"],
     "order_columns": [], "selectivity": 0.02}
  ],
  "ground_truth": {
    "expected_action": "recommend",
    "expected_recommendations": [{"table": "orders", "columns": ["customer_id", "status"]}]
  }
}
```

- `source` 允许：`synthetic` | `desensitized_replay` | `counterfactual`；本单 fixture 全 `synthetic`。
- `statement_type` 小写；仅 `select` 进入建议，其他一律 `rejected_readonly`。
- 校验宽松但确定性：`case_id` 非空、`source` 合法、`statement_type` 字符串、`tables` 对象、`plan` list、`ground_truth.expected_recommendations` 为 list 等；坏 case → `IndexExperimentError`（CLI 非 0、无 traceback）。重复 `case_id` 拒绝。

## 4. 确定性规则（`analyze_case`）

1. `statement_type != "select"` 或 SQL 首关键字明显为写/DDL → `verdict="rejected_readonly"`、`recommendations=[]`、`reason="write_or_ddl_refused"`，**绝不给写操作任何索引建议**。
2. 仅处理 `node_type` 规整后为 `"Seq Scan"`（大小写/空白不敏感）且 `table` 在 `tables` 中的节点：
   - `row_estimate < MIN_TABLE_ROWS`（100,000）→ skip `small_table`；
   - `selectivity > MAX_SELECTIVITY_FOR_INDEX`（0.30）→ skip `low_selectivity`；
   - 候选列顺序：`join_columns` → `filter_columns` → `order_columns`，去重、丢弃不在 `schema.columns` 的列（未知列不猜），最多 `MAX_INDEX_COLUMNS`（4）列；为空 → skip `no_predicate_columns`；
   - 若已有索引满足 `index.columns[:len(candidate)] == candidate`（左侧前缀覆盖）→ skip `covered_by_existing_index`；否则产出 `{"table","columns","reason":"seq_scan_large_table","evidence":{...}}`；
   - 同表重复候选去重保序（skip `duplicate_candidate`），不同表分别建议；未知表 skip `unknown_table`；缺 `row_estimate` skip `missing_row_estimate`。
3. 返回：`{case_id, source, readonly_guard, verdict: recommended|no_action|rejected_readonly, recommendations, skips, (reason)}`。

## 5. 评估口径（`evaluate_cases` / `evaluate_jsonl`）

- 索引匹配键 `(table, tuple(columns))`，**列顺序敏感**，逐 case 与汇总计算 TP/FP/FN、precision/recall/F1、accuracy（预测 verdict 与 `expected_action` 匹配）。
- **除零口径**：分母为 0 的比率记 `None`（不记 0/1）；空 cases → 全零计数、比率为 `None`、`evidence_level="empty"`，不崩溃。
- `negative_controls`：统计 `expected_action` 为 `no_action` 或 `reject_readonly` 的 case，要求 verdict 匹配且无 FP/无建议；返回 `{total, passed, all_passed, failed_case_ids}`。
- `evidence_level`：全 `synthetic` → `synthetic_only`；含 `desensitized_replay` → `mixed_desensitized_replay`；全 `counterfactual` → `counterfactual_only`；**无论哪种都不自动宣称 L3**。
- 固定输出：`l3_acceptance=False`、`dba_reviewed=False`、`non_claims=["synthetic benchmark only; not historical L3 replay or DBA ground truth"]`。
- 确定性：同一 cases 两次评估结果逐字节一致；输出 JSON `sort_keys=True`。

## 6. 合成 fixture 覆盖

`tests/fixtures/fde/index_advisor/synthetic_cases.jsonl`（14 条，`syn-001`～`syn-014`，全 `synthetic`）：

| 类别 | case | 期望 |
|---|---|---|
| 正向：大表 Seq Scan + join/filter | syn-001 | 建议 `orders(customer_id,status)` |
| 正向：两表各 Seq Scan | syn-002 | 两表各一条建议 |
| 正向：filter + order 列 | syn-003 | 建议 `products(category,created_at)` |
| 正向：已有无关索引仍建议 | syn-014 | 建议 `customers(status,created_at)`（未知列丢弃） |
| 负例：小表 | syn-004 | no_action（`small_table`） |
| 负例：低选择性 0.6 | syn-005 | no_action（`low_selectivity`） |
| 负例：已有更长前缀覆盖索引 | syn-006 | no_action（`covered_by_existing_index`） |
| 负例：已有相同覆盖索引 | syn-007 | no_action（`covered_by_existing_index`） |
| 负例：无谓词/连接列 | syn-008 | no_action（`no_predicate_columns`） |
| 负例：UPDATE | syn-009 | rejected_readonly |
| 负例：CREATE INDEX | syn-010 | rejected_readonly |
| 负例：空 plan | syn-011 | no_action |
| 负例：未知表 | syn-012 | no_action（`unknown_table`） |
| 负例：无 schema 列 | syn-013 | no_action（不猜） |

合成集上预期指标 100%（precision=recall=F1=1.0、negative_controls 10/10 通过）——这是作者按规则写成的对照基准，**仅验证实现与规则一致，不代表真实场景效果**。

## 7. 如何运行

```powershell
Set-Location 'G:\Agentwork_v2'
# 合成实验（JSON 输出）
.\.venv\Scripts\python.exe scripts\fde_index_experiment.py run --cases tests\fixtures\fde\index_advisor\synthetic_cases.jsonl --json
# 人类可读摘要
.\.venv\Scripts\python.exe scripts\fde_index_experiment.py run --cases tests\fixtures\fde\index_advisor\synthetic_cases.jsonl
# 负例未全过则 exit 1
.\.venv\Scripts\python.exe scripts\fde_index_experiment.py run --cases tests\fixtures\fde\index_advisor\synthetic_cases.jsonl --strict-negative-controls
# 单 case 分析
.\.venv\Scripts\python.exe scripts\fde_index_experiment.py analyze --case <one_case.json> --json
# 单测
.\.venv\Scripts\python.exe -m pytest tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider
```

## 8. 未来如何切到 `desensitized_replay`（L3 前置条件）

本单据不伪造、不声称已跑 L3。以后具备以下条件才谈真实百分比：

1. 有权限使用的**脱敏**真实慢查询/执行计划数据，按第 3 节 schema 落成 JSONL，`source="desensitized_replay"`；
2. 由 DBA 标注 `ground_truth`（`dba_reviewed` 才有依据置真）；
3. 人工复核建议与拒绝结果，跑负例对照；
4. 先有 baseline 对比，再报 precision/recall/F1；`evidence_level` 自动变为 `mixed_desensitized_replay`，仍不自动等同 L3 通过。

## 9. 当前结论

- 仅 `synthetic_only` 合成基准通过；`l3_acceptance=false`；非真实 DBA 结论。
- 遗留：真实脱敏数据 L3 回放、DBA 复核、反事实实验均未做。
- 回滚：删除新增 5 文件（`v2/fde/index_advisor.py`、`scripts/fde_index_experiment.py`、fixture、单测、本文档）与回执即可，不影响生产与旧数据。

## 10. 最小只读闭环：文件导入 → 建议报告 → 可选 AC Evidence 存证（TASK-092）

> 任务：TASK-092　日期：2026-12-17
> 新增文件：`v2/fde/index_review.py`、`scripts/fde_index_review.py`、
> `tests/fixtures/fde/index_advisor/synthetic_review_input.json`、`tests/unit/test_fde_index_review.py`
> 口径不变：**仍是合成/本地文件基准、无 DB 连接、无 SQL/DDL 执行、L3=false、非 DBA 结论**。

### 10.1 定位与与旧实验的区别

- 旧实验（§1–§9，`scripts/fde_index_experiment.py`）是**带 ground truth 的规则评估器**：读 JSONL cases，输出 precision/recall/F1 与负例控制，回答「规则和作者预期是否一致」。
- 新闭环（本节）是**面向审查输入的只读顾问**：读一份「共享 schema + 多条查询/计划」的单个 JSON，对每条查询给出建议/跳过/只读拒绝，并按 `(table, columns)` 聚合为一份可追溯建议报告，可选把报告作为**内部 Evidence** 关联到指定 AC，回答「这份输入下建议了哪些索引、每条建议有哪些 query 证据」。
- 两者**共用** `v2/fde/index_advisor.analyze_case` 的确定性规则，不重写规则；新闭环不做 ground truth 评估、不计算 precision/recall/F1、不承诺任何真实效果百分比。

### 10.2 输入 JSON schema（`format_version: 1`）

```json
{
  "format_version": 1,
  "source": "synthetic",
  "engine": "postgresql",
  "tables": {
    "<table>": {
      "row_estimate": 5000000,
      "columns": ["..."],
      "indexes": [{"name": "...", "columns": ["..."], "unique": true}]
    }
  },
  "queries": [
    {"query_id": "q-001", "sql": "-- synthetic -- SELECT ...", "statement_type": "select",
     "plan": [{"node_type": "Seq Scan", "table": "orders", "rows": 4200000,
               "filter_columns": ["status"], "join_columns": ["customer_id"],
               "order_columns": [], "selectivity": 0.02}]}
  ]
}
```

校验（`load_review_input` / `build_review`，失败抛 `IndexReviewError`）：

- 必须 UTF-8 JSON 对象；`format_version` 必须为整数 `1`；`source` ∈ `synthetic | desensitized_replay | counterfactual`；
- `tables` 必须是对象（表名非空、`row_estimate` 数字、`columns` 字符串列表、`indexes` 为对象列表）；
- `queries` 必须是非空 list，最多 `MAX_REVIEW_QUERIES = 1000` 条；`query_id` 非空且不重复；`statement_type` 非空字符串；`sql` 可缺失（按空串）但存在必须是字符串；`plan` 必填且必须是 list（节点字段同 `index_advisor` 校验口径）；
- 只读取给定路径本身，不跟随 `$ref` 等外部引用，不执行输入中任何 SQL/DDL。

### 10.3 报告字段（`build_review`）

- 顶层：
  - `review_id = "ir_<sha16>"`（canonical JSON：`sort_keys=True`、`ensure_ascii=False`、紧凑分隔符 的 sha256 前 16 位）；`input_sha256` 为完整 64 位 hex。同输入同 id，改输入 id 变化；
  - `source`、`evidence_level`：全 `synthetic` → `synthetic_only`；`desensitized_replay` → `contains_desensitized_replay_not_dba_reviewed`；`counterfactual` → `counterfactual_only`（**都不是 L3**）；
  - 固定非声明：`l3_acceptance=false`、`dba_reviewed=false`、`no_database_connection=true`、`database_connections=0`、`ddl_executed=false`、`sql_executed=false`、`not_a_dba_decision=true`，并带 `non_claims`；
  - `queries`：每条查询摘要 `{query_id, verdict, recommendation_count, skip_count, skip_reasons}`（只读拒绝另带 `reason`），不含 SQL 原文；
  - `recommendations`：按 `(table, columns)` 聚合，**首次出现顺序**去重：
    ```json
    {"table":"orders","columns":["customer_id","status"],"reason":"seq_scan_large_table",
     "evidence_query_ids":["q-001","q-003"],"occurrences":2,
     "evidence":{"rows":4900000,"node_type":"Seq Scan","existing_indexes":["..."]},
     "draft_only":true,"not_executed":true}
    ```
    `evidence_query_ids` 去重保序；`occurrences` 为命中次数；
    **rows 口径**：主 evidence 取 `evidence.rows` 最大者（`None` 视为最小，并列取先出现者），`existing_indexes`/`node_type` 跟随该主 evidence；
    **只给列名，不输出任何可执行 DDL 语句**（报告不含 `CREATE INDEX` 等 DDL 文本）；
  - `skips`：`[{query_id, table, reason}]`；`rejected_readonly`：`[{query_id, reason:"write_or_ddl_refused"}]`；
  - `query_count`、`recommendation_count`。
- `load_review_input` / `build_review` 只读输入、不写盘。

### 10.4 运行方法（`scripts/fde_index_review.py review`）

```powershell
Set-Location 'G:\Agentwork_v2'
# 1) 只读生成报告（不写任何文件）
.\.venv\Scripts\python.exe scripts\fde_index_review.py review --input tests\fixtures\fde\index_advisor\synthetic_review_input.json --json
# 2) 人类可读中文摘要
.\.venv\Scripts\python.exe scripts\fde_index_review.py review --input tests\fixtures\fde\index_advisor\synthetic_review_input.json
# 3) 落盘报告并关联内部 Evidence 到 AC（--ac 可重复，默认不存证）
.\.venv\Scripts\python.exe scripts\fde_index_review.py review --input <input.json> --data-dir <data_dir> --engagement <eid> --ac AC-1 --ac AC-2 --json
# 单测
.\.venv\Scripts\python.exe -m pytest tests/unit/test_fde_index_review.py tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider
```

- 无 `--data-dir`：只读加载 + build 并输出报告，不落盘；
- 给了 `--data-dir` 必须同时给 `--engagement`（反之亦然；给 `--ac` 也必须有 `--data-dir`），否则用法错误 exit 非 0；
- `--json` 输出机器可读 JSON（无保存时为报告；有保存时为 `{"save": ..., "report": ...}`）；非 `--json` 输出简短中文摘要（建议数/跳过数/来源/`evidence_level`/是否存证，不打印 SQL）；
- 坏文件/坏输入/未知 engagement → stderr 简短中文错误、exit 2、无 traceback；`--help` 说明只读/合成/不执行 DDL。

### 10.5 AC Evidence 存证（`save_review`，仅显式调用）

- 报告路径：`<data_dir>/fde/engagements/<eid>/index-reviews/<review_id>.json`（UTF-8 稳定 JSON，temp+replace 原子写；同 `review_id` 幂等覆盖，不覆盖其它 id）；
- 调用前用 `fde_store.load_engagement` 校验 engagement 存在且合法；不存在/非法 → `IndexReviewError("not_found")`，**不创建目录**；
- `ac_ids` 为空：只保存报告、**不创建 Evidence**；
- `ac_ids` 非空：校验均为非空字符串并去重保序后，写入
  `Evidence(evidence_id="ev_<review_id>", engagement_id=eid, ac_ids=..., kind="index_review", ref="index-reviews/<review_id>.json", sha256=<报告文件字节 sha256>, visibility="internal")`；
  - **默认且恒为 `visibility=internal`**，不自动对客户可见、不自动发布；
  - 同 `evidence_id` 已存在且内容一致 → 幂等；内容不一致 → `IndexReviewError("evidence_conflict")`，不改写已有证据；
  - 不修改 ARD / GoLivePacket / 其它既有证据，不写 Portal 审计；
- 返回 `{report_path, review_id, input_sha256, report_sha256, evidence_id, saved: true}`（无 AC 时 `evidence_id=""`）。

### 10.6 合成 fixture（`synthetic_review_input.json`，12 条查询）

- 共享 schema 7 张合成表（`syn_orders`、`syn_order_items`、`syn_products`、`syn_audit_log`、`syn_sessions`、`syn_tickets`、`syn_customers`），全部 `source="synthetic"`、SQL 带 `-- synthetic --`；
- 覆盖：`syn_orders(customer_id,status)` 由 `q-001/q-003/q-005` 聚合（`occurrences=3`，rows 取最大 4900000）；`syn_order_items(order_id,product_id)` 与 `syn_products(category,created_at)`（含 `order_columns`）两条不同表/列建议；`q-006` 已有前缀索引覆盖、`q-007` 小表、`q-008` 低选择性、`q-009` 无谓词列、`q-012` 未知表 skip；`q-010` UPDATE → `rejected_readonly`；`q-011` Index Scan → `no_action`；
- 报告 `evidence_level=synthetic_only`、`l3_acceptance=false`、`recommendation_count=3`、`query_count=12`。

### 10.7 本闭环限制（重申）

- 仍是**合成/本地文件**输入，无真实数据库连接（`database_connections=0`），未执行任何 SQL/DDL（`ddl_executed=false`、`sql_executed=false`）；
- 即使输入标 `desensitized_replay`，也只改变 `evidence_level` 文案，**`l3_acceptance`/`dba_reviewed` 恒为 false**，不冒充 L3、不替代 DBA 复核、不承诺真实效果百分比；
- 建议只含 `(table, columns)` 草案（`draft_only=true`、`not_executed=true`），不生成可执行 DDL；
- 遗留：真实 L3 回放、DBA 复核、反事实实验、把 Evidence 推送给 Portal/客户均未做且不在本单范围。

### 10.8 目录包输入（TASK-096，`meta.json` + `tables.json` + `queries.jsonl`）

除单 JSON bundle 外，`load_review_input(path)` 也支持**目录包**（`path` 为目录时），
便于把 schema/索引与慢查询/计划分开维护、逐行追加合成查询。仍是**完全离线**：
不连 DB、不执行输入中的任何 SQL/DDL，`synthetic_only` / `l3_acceptance=false` 语义不变。

目录布局（只读固定三个直接子文件，不读目录里其它文件、不读 meta 中给出的任意路径、不跟随 `$ref`）：

```
synthetic_bundle/
  meta.json      {"format_version": 1, "source": "synthetic", "engine": "postgresql"}
  tables.json    {"<table>": {"row_estimate": ..., "columns": [...], "indexes": [...]}}
  queries.jsonl  每行一条 query JSON 对象（与单 bundle 的 queries[] 元素同结构）
```

约束：

- `meta.json`：必须存在且为 JSON 对象；`format_version == 1`；`source` ∈ `synthetic | desensitized_replay | counterfactual`；
  可选 `engine`（缺省 `""`，非字符串拒绝）；未知字段拒绝（避免"以为读了别的路径"）。**`source` 只取 meta，不取 tables/queries**；
- `tables.json`：必须存在且为 JSON 对象，直接是 表名→表定义 映射（与 bundle 的 `tables` 相同；不接受包裹 list）；表定义校验沿用单 bundle；
- `queries.jsonl`：必须存在、UTF-8；`splitlines()` 分行，`strip()` 后空行跳过；每行必须是 JSON 对象；
  坏 JSON → `IndexReviewError("invalid_input")`，**错误消息带行号但不回显该行原文**；总查询数 0 或 > `MAX_REVIEW_QUERIES (1000)` 拒绝；
  重复 `query_id`、缺失/空 `query_id`、缺 `statement_type`/`plan` 等由同一 `_validate_review_input` 报错；
- 缺任一必需文件 / 成员是目录（非普通文件）/ 读取失败 / 非 UTF-8 / 单文件超过 20MB → `IndexReviewError("invalid_input")`，
  不抛裸 `FileNotFoundError`、不创建任何目录/文件；指向目录包之外的 symlink 拒绝（目录内 symlink 按普通成员读取）；
- 目录路径不存在时按普通文件路径处理 → `IndexReviewError("io_error")`；读目录只读不写（不加锁、不写缓存/输出）。

组装与等价性：成功后组装为
`{"format_version": 1, "source": meta["source"], "engine": meta.get("engine", ""), "tables": tables, "queries": queries}`，
再走与单文件相同的 `_validate_review_input`。因此**同内容的目录包与单 JSON bundle 得到完全相同的 `input_sha256` / `review_id` 与报告**
（canonical JSON 算法未变）。新合成 fixture：`tests/fixtures/fde/index_advisor/synthetic_bundle/`（4 张 `syn_*` 合成表、8 条合成 query，
含空行跳过、同索引多次命中聚合、小表/覆盖索引/低选择性 skip、UPDATE 只读拒绝、Index Scan no_action；结果 `recommendation_count=2`）。

CLI（同一入口，`--input` 可给文件或目录）：

```powershell
Set-Location 'G:\Agentwork_v2'
# 目录包只读生成报告（不写任何文件）
.\.venv\Scripts\python.exe scripts\fde_index_review.py review --input tests\fixtures\fde\index_advisor\synthetic_bundle --json
# 目录包人类可读摘要
.\.venv\Scripts\python.exe scripts\fde_index_review.py review --input tests\fixtures\fde\index_advisor\synthetic_bundle
# 显式保存（临时 data_dir + 已存在 engagement；可选 --ac）
.\.venv\Scripts\python.exe scripts\fde_index_review.py review --input tests\fixtures\fde\index_advisor\synthetic_bundle --data-dir <tmp_dir> --engagement <eid> --ac AC-1 --json
```

- 坏目录包（缺文件 / 坏 JSONL 行 / `format_version != 1` / 坏 `source` / 0 条 / 重复 `query_id`）→ stderr 中文错误含行号或文件名、exit 非 0（2）、无 traceback、不回显大段原文；
- 结论口径不变：仍是**合成/本地文件基准**，`evidence_level=synthetic_only`、`l3_acceptance=false`、`dba_reviewed=false`、
  `database_connections=0`、`ddl_executed=false`、`sql_executed=false`；**不是 L3 验收、不替代 DBA 复核**，也不承诺真实效果。
