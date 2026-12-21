# FDE 本地模拟 PostgreSQL 业务库 + 真实 EXPLAIN 驱动的 synthetic 回放基准（TASK-111）

> 状态：**本机隔离 PostgreSQL 18.1 集群 + 纯合成电商/订单数据 + 真实 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 采集 + synthetic bundle/评估报告已交付**。
> 口径：结果恒为 `source="synthetic"`、`l3_acceptance=false`、`dba_reviewed=false`、`independent_dba_signoff=false`；
> **不是真实 L3、无独立 DBA 复核、无生产/业务效果测量**；`ground_truth.jsonl` 是**合成预期**，不是独立 DBA ground truth。

## 1. 目的与边界

开发阶段不接真实客户库。本工具在**本机隔离的 PostgreSQL 18.1 集群**里建立一套**纯合成**的电商/订单业务数据（表、数据量、索引、慢查询），
真实执行 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 采集计划，再整理成现有 `v2.fde.index_review` / `v2.fde.index_advisor` 可评估的 `synthetic` bundle，并输出评估报告。

硬边界：

- **纯合成数据**：无真实姓名/邮箱/手机号/证件/客户明细；`customers.email_local` 固定为 `'user-<序号>@example.invalid'` 占位；所有列值为计算/固定枚举。
- **不触碰已有实例**：不连接/不停止/不写入 `5432`（`.pg0`）与 `55432`（`AA-Postgres`）；脚本里 `FORBIDDEN_PORTS = {5432, 55432}` 硬拒绝。
- **独立集群**：独立数据目录（默认 `var/fde-sim-pg/`）、独立端口（默认 `55433`，仅绑定 `127.0.0.1`）、`pg_hba.conf` 仅 `127.0.0.1/32 trust` 与 `::1/128 trust`，**不使用密码、不读任何密钥文件**。
- **写/DDL 不执行**：`EXPLAIN` 只对 SELECT 只读执行；`UPDATE` / `CREATE INDEX` 等只作为查询文本与 ground truth 负例，**永不执行**（`write_queries_executed=false`、`counterfactual_ddl_executed=false`）。
- **不自称 L3**：`meta.source` 只能是 `synthetic`（不写 `desensitized_replay`）；`l3_acceptance` 恒为 `false`；不声称真实 L3 或独立 DBA 复核。
- **不改既有代码**：只新增 `scripts/fde_sim_pg.py`、`tests/unit/test_fde_sim_pg.py`、本文档；不改 `v2/fde/*`、旧 fixtures、旧脚本/旧测试/前端/Portal。
- **不联网、不联网跑 LLM**；运行产物只写 gitignored 的 `var/fde-sim-pg/**` 与 `var/fde-sim/**`（`.gitignore` 第 51 行 `var/`），**不提交**。

## 2. 环境前提

| 项 | 值 |
|---|---|
| PostgreSQL 二进制 | 优先 `C:\Users\38628\.pg0\installation\18.1.0\bin`（实测 `postgres (PostgreSQL) 18.1`），可用 `--pg-bin <dir>` 覆盖；其次 PATH |
| 必需工具（运行前校验） | `initdb.exe`、`pg_ctl.exe`、`psql.exe`、`postgres.exe`（缺 `psql.exe` 的其它安装不依赖） |
| 隔离端口 | 默认 `55433`（`--port` 可改；`5432` / `55432` 硬拒绝，越界/非整数/bool 也拒绝） |
| 绑定地址 | `listen_addresses = '127.0.0.1'`；客户端一律 `-h 127.0.0.1` |
| 认证 | 本地 loopback `trust`（仅限 `127.0.0.1/32`、`::1/128`），无密码、无连接串 |
| Python | 仓库 `.venv\Scripts\python.exe`（纯标准库实现，不引入第三方依赖） |
| 系统 | Windows；Git Bash 或 PowerShell 均可 |

> 说明：`--pg-bin` 缺目录、缺任一必需工具 → `错误：...` 到 stderr，exit 2，无 traceback。

## 3. 目录结构（全部 gitignored）

```
var/
  fde-sim-pg/                      # 独立模拟集群根目录（--data-dir 默认）
    data/                          # PGDATA（initdb 生成）
    postgres.log                   # 集群日志
    cluster.json                   # 集群元信息（port / database / data_dir / pg_major）
  fde-sim/
    <batch>/                       # 批次目录（--batch，默认例 sim-001；--out-dir 可改根）
      bundle/                      # 现有 index_review 可直接读取的目录包
        meta.json                  # {"format_version":1,"source":"synthetic","engine":"postgresql"}
        tables.json                # 6 表 schema / row_estimate（真实 pg_class.reltuples 四舍五入）/ 真实 catalog 索引
        queries.jsonl              # 10 条 query：{query_id, sql, statement_type, plan}（不含 ground truth）
        ground_truth.jsonl         # 10 条：合成预期 {query_id, expected_action, expected_recommendations}
        raw_explain/<query_id>.json  # 仅 SELECT 的原始 EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) 输出
      review_report.json           # 评估报告（见 §7）
```

- `var/` 已在 `.gitignore`（第 51 行），`git status --porcelain -uall` 不会出现上述产物；**不入库、不提交**。
- 集群可整体删除重建（合成数据可复现）；`run` 每次 `DROP DATABASE IF EXISTS bandi_sim WITH (FORCE)` + `CREATE DATABASE bandi_sim` 重建，保证幂等。

## 4. 一条运行命令

```powershell
Set-Location 'G:\Agentwork_v2'
& '.\.venv\Scripts\python.exe' scripts\fde_sim_pg.py run --pg-bin 'C:\Users\38628\.pg0\installation\18.1.0\bin' --port 55433 --batch sim-001
```

流程：校验参数与二进制 → 若独立集群不存在则 `initdb`（`-U postgres -A trust -E UTF8 --locale=C --no-sync`）→ 启动（仅 `127.0.0.1:<port>`）→ 重建 `bandi_sim` 数据库 → 建表/建两个二级索引 → `generate_series` 批量灌合成数据 → `ANALYZE` → 读真实 catalog/行数 → 对 SELECT 执行 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` → 写 bundle → 用现有 `index_review` 读取 + 评估 → 写 `review_report.json` → **默认停止集群**（`--keep-running` 保留）。

运行结束打印短摘要（**不打印 SQL 正文、不打印原始计划全文**），实测示例：

```text
FDE 模拟 PostgreSQL 回放（纯合成；source=synthetic；l3_acceptance=false；非真实 L3/无独立 DBA 复核/无生产效果测量）
batch: sim-001
db: postgresql 18.1 (bandi_sim, 127.0.0.1:55433)
table_rows: customers=120000, order_items=600000, orders=300000, payments=200000, products=30000, regions=12
query_count: 10 (select=8, non_select=2)
bundle: var/fde-sim/sim-001/bundle
review_report: var/fde-sim/sim-001/review_report.json
metrics: total_cases=10 tp=3 fp=0 fn=0 precision=1.0000 recall=1.0000 f1=1.0000 accuracy=1.0000
negative_controls: total=7 passed=7 all_passed=true
cluster: stopped
```

### 子命令与参数

| 子命令 | 说明 |
|---|---|
| `run --pg-bin <dir> --port 55433 --batch sim-001 [--keep-running]` | 全流程；默认结束停止集群，`--keep-running` 保留供检查 |
| `stop [--data-dir <dir>] [--pg-bin <dir>]` | 只停止 `--data-dir` 指定的独立集群（不触碰其它实例） |
| `status [--data-dir <dir>] [--pg-bin <dir>]` | 输出 `initialized` / `running` / `port`（只读） |
| `--help`（含各子命令） | 用法与边界说明 |

`run` 可选：`--data-dir`（默认 `var/fde-sim-pg`）、`--out-dir`（默认 `var/fde-sim`）、`--batch`（默认 `sim-001`，只允许 `[A-Za-z0-9][A-Za-z0-9._-]{0,63}` 且不含 `..`）。

### 安全/隔离保护

- `validate_port`：拒绝 bool / 非 int / 越界（须 1–65535）/ `5432` / `55432`；
- `_guard_forbidden_cluster`：若 `postmaster.pid` 第 4 行端口或 `cluster.json` 指向 5432/55432，直接拒绝该 `--data-dir`；
- 集群已运行时若请求端口不同 → 报错「请先 stop 或沿用同一端口」；端口被其它进程占用 → 报错「拒绝启动独立模拟集群（不会触碰占用进程）」；
- 子进程环境变量**剔除全部 `PG*`**（避免继承宿主连接串/密码），仅设 `PGCLIENTENCODING=UTF8`、`PGCONNECT_TIMEOUT=10`、`PGAPPNAME=fde_sim_pg`；
- `psql` 固定 `-X -q -t -A -v ON_ERROR_STOP=1 -h 127.0.0.1 -p <port> -U postgres -d <db>`，SQL 经 stdin 传入，无连接串/密码；
- 脚本不联网、不读 `AA-selfhost/.env.local` 等密钥文件、不打印 SQL 正文/计划全文到 CLI；错误统一 `错误：...` 到 stderr（exit 2，无 traceback）。

## 5. 模拟业务数据库（纯合成；库名 `bandi_sim`）

| 表 | 行数（实测） | 列（顺序） | 索引（真实 catalog） | 用途 |
|---|---|---|---|---|
| `regions` | 12 | `id, code, name` | `regions_pkey (id)` | 小表阴性对照 |
| `customers` | 120,000 | `id, region_id, status, email_local, created_at` | `customers_pkey (id)` | 大表+多列过滤推荐；无 region_id/status 索引 |
| `products` | 30,000 | `id, category_id, price_cents, active` | `products_pkey (id)` | 小表阴性对照（< 100,000） |
| `orders` | 300,000 | `id, customer_id, status, channel, created_at, total_cents` | `orders_pkey (id)`、`orders_customer_id_idx (customer_id)` | 大表 Seq Scan 推荐 / 已覆盖阴性 / 低选择性阴性；`status='paid'` 约占 50% |
| `order_items` | 600,000 | `id, order_id, product_id, quantity, unit_price_cents` | `order_items_pkey (id)`、`order_items_order_id_idx (order_id)` | 已有索引 Index Scan 阴性 |
| `payments` | 200,000 | `id, order_id, status, method, paid_at, amount_cents` | `payments_pkey (id)` | 另一张大表 Seq Scan 推荐；无 status/paid_at 索引 |

- 灌数全部用 `generate_series` 批量 `INSERT ... SELECT`（单次 SQL，纯 SQL 合成取值），灌完 `ANALYZE`。
- `tables.json` 的 `row_estimate` 来自真实 `pg_class.reltuples`（`_round_half_up` 四舍五入取整，实测 6 表与 `table_rows` 一致）；`columns` / `indexes` 来自真实 catalog（含主键索引）；索引形状 `{name, columns, unique}`。
- `email_local` 固定 `'user-' || g || '@example.invalid'`（保留 `.invalid` 占位域，不写真实邮箱域）。

## 6. 合成 workload（10 条：阳性 3 + 阴性 5 + 写/DDL 拒绝 2）

| query_id | 类别 | statement_type | 合成 selectivity | 期望（ground truth） | 说明 |
|---|---|---|---|---|---|
| `q-01-orders-status-created-at` | 大表 Seq Scan 推荐 | select | 0.08 | recommend `orders [status, created_at]` | `orders` WHERE `status='paid'` AND `created_at >= ...` ORDER BY `created_at` |
| `q-02-payments-status-paid-at` | 大表 Seq Scan 推荐 | select | 0.01 | recommend `payments [status, paid_at]` | `payments` WHERE `status='failed'` AND `paid_at >= ...` |
| `q-03-customers-region-status` | 大表+多列过滤推荐 | select | 0.06 | recommend `customers [region_id, status]` | `customers` WHERE `region_id = ?` AND `status='active'` |
| `q-04-orders-customer-id` | 已覆盖阴性 | select | 0.00001 | no_action `[]` | `orders` WHERE `customer_id = ?`（`orders_customer_id_idx` 已覆盖；实际计划为 Bitmap Heap Scan） |
| `q-05-order-items-order-id` | 已有索引 Index Scan 阴性 | select | 0.00001 | no_action `[]` | `order_items` WHERE `order_id = ?`（实际走 `order_items_order_id_idx` 的 Index Scan） |
| `q-06-products-category-id` | 小表阴性 | select | 0.05 | no_action `[]` | `products` WHERE `category_id = ?`（30,000 < 100,000 → skip `small_table`） |
| `q-07-orders-status-paid` | 低选择性阴性 | select | 0.50 | no_action `[]` | `orders` WHERE `status='paid'`（> 0.30 → skip `low_selectivity`） |
| `q-08-regions-code` | 小表阴性 | select | 0.08 | no_action `[]` | `regions` WHERE `code = ?`（12 行 → skip `small_table`） |
| `q-09-orders-update-cancel` | 写拒绝 | update | — | reject_readonly `[]` | `UPDATE orders SET status='cancelled' WHERE id = 1`，**不执行**，`plan=[]` |
| `q-10-orders-create-index` | DDL 拒绝 | ddl | — | reject_readonly `[]` | `CREATE INDEX ... ON orders (status, created_at)`，**不执行**，`plan=[]` |

**EXPLAIN 采集口径**：

- 只对 `statement_type == "select"` 的查询执行 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) <sql>`（会话内 `SET statement_timeout = '30s'`，psql 子进程超时 90s）；原始 JSON 存 `bundle/raw_explain/<query_id>.json`。
- 写/DDL 只保留查询文本与 ground truth 负例，**不执行**、`plan=[]`、无 raw_explain 文件。
- `plan` 归一化（`normalize_explain_plan`）只保留含 `Relation Name` 的计划节点：`node_type` = 实际 `Plan Node Type`、`table` = 实际 `Relation Name`、`rows` = 实际 `Plan Rows`（整数；实测顶层节点即带 Relation Name）；`filter_columns` / `join_columns` / `order_columns` 来自该查询的 workload 元数据（对应表），`selectivity` 为该查询的合成选择性参数（与推荐/低选择性分类一致）。
- `queries.jsonl` 每行 `{query_id, sql, statement_type, plan}`，不含 ground truth；`ground_truth.jsonl` 每行 `{query_id, expected_action, expected_recommendations}`。
- 推荐列顺序与 advisor 规则一致：`join → filter → order`，去重，≤ 4 列，仅已知列（`build_expected_recommendations`）；`recommend` 非空，`no_action` / `reject_readonly` 为空列表。

**实测 EXPLAIN 样例摘要**（`sim-001` 一次实测运行的真实数值；8 条 SELECT 均有原始计划在 `bundle/raw_explain/`）：

| query_id | 实际顶层节点 | 实际子节点 / 索引 | Plan Rows | Actual Rows | 说明 |
|---|---|---|---|---|---|
| `q-01-orders-status-created-at` | Sort → Seq Scan `orders` | — | 25,299 | 24,925.0 | Seq Scan Shared Hit Blocks 2,500；Execution Time 37.779 ms |
| `q-02-payments-status-paid-at` | Gather → Seq Scan `payments` | — | 928 | 791.5 | Parallel Seq Scan；Execution Time 59.816 ms |
| `q-03-customers-region-status` | Seq Scan `customers` | — | 7,145 | 8,000.0 | Execution Time 14.159 ms |
| `q-04-orders-customer-id` | Bitmap Heap Scan `orders` | Bitmap Index Scan `orders_customer_id_idx` | 3 | 3.0 | 非 Seq Scan → no_action |
| `q-05-order-items-order-id` | Index Scan `order_items` | `order_items_order_id_idx` | 2 | 2.0 | 非 Seq Scan → no_action |
| `q-06-products-category-id` | Seq Scan `products` | — | 1,500 | 1,500.0 | 小表 → skip `small_table` |
| `q-07-orders-status-paid` | Seq Scan `orders` | — | 151,390 | 150,000.0 | 低选择性 → skip `low_selectivity` |
| `q-08-regions-code` | Seq Scan `regions` | — | 1 | 1.0 | 小表 → skip `small_table` |

> 数值说明：`Plan Rows` 来自真实 EXPLAIN，受 `ANALYZE` 随机采样影响；执行耗时受运行时波动影响——**重跑会有小幅差异**，以当次 `raw_explain/` 与 `queries.jsonl` 为准。归一化后 `plan` 的 `rows` 只保留带 `Relation Name` 的节点（q-01 为 25,299）。

## 7. 输出、评估与口径

### 7.1 bundle

- `var/fde-sim/<batch>/bundle/`：`meta.json` + `tables.json` + `queries.jsonl` + `ground_truth.jsonl` + `raw_explain/`。
- `meta.json` 固定 `{"format_version": 1, "source": "synthetic", "engine": "postgresql"}`（**不允许 `desensitized_replay`**）。
- bundle 用现有入口 `v2.fde.index_review.load_review_input('var/fde-sim/sim-001/bundle')` 读取校验（`load_review_input` 固定读 `meta.json` / `tables.json` / `queries.jsonl`，忽略 `ground_truth.jsonl` 与 `raw_explain/` 等其它文件）。

### 7.2 `review_report.json`

- 标志字段：`source="synthetic"`、`evidence_level="synthetic_only"`、`l3_acceptance=false`、`dba_reviewed=false`、`independent_dba_signoff=false`、`not_real_l3=true`、`not_a_dba_decision=true`、`ground_truth_is_synthetic_expectation=true`、`bundle_load_ok=true`、`write_queries_executed=false`、`counterfactual_ddl_executed=false`；
- 路径字段：`bundle_path`、`review_report_path`、`raw_explain_dir`、`ground_truth_path`（相对仓库根的展示路径）；
- 数据库：`database = {engine:"postgresql", server_version:"18.1", host:"127.0.0.1", port:55433, database:"bandi_sim", isolated_cluster_dir:"var/fde-sim-pg"}`（不含连接串/密码）；
- 行数：`table_rows`（实际 `count(*)`）与 `table_row_estimates`（`tables.json` 的 `row_estimate`）；
- 计数：`query_count=10`、`select_query_count=8`、`non_select_query_count=2`、`case_count=10`、`ground_truth_count=10`；
- `review`：`v2.fde.index_review.build_review(index_review_input)` 的原样输出（`review_id` / `input_sha256` / `queries` / `recommendations` / `skips` / `rejected_readonly` / `non_claims` 等）；
- `metrics` 与 `negative_controls`：**复用 `v2.fde.index_advisor.evaluate_cases(cases)`**（与 `v2.fde.l3_replay.evaluate_replay_package` 同款构造：`case_id=query_id`、`source="synthetic"`、`sql`、`statement_type`、`tables`、`plan`、`ground_truth`）。
  > 口径说明：`build_review(...)` 本身**不返回** `metrics` / `negative_controls`（其输出只含 `review_id`/`queries` 摘要/`recommendations`/`skips`/`rejected_readonly` 等）；本报告把 `build_review` 的输出放在 `review`，同时把 `evaluate_cases` 的 `metrics` / `negative_controls` 并列写入顶层，便于与 L3 回放入口同口径对比，且**未改** `v2/fde/*`。
- `cases`：逐 case 的 `expected_action` / `verdict` / `verdict_matches_expected` / `tp/fp/fn` 等。

### 7.3 实测指标（`sim-001`）

| 指标 | 实测值 |
|---|---|
| `review_id` / `input_sha256` | `ir_af500ba57cecacbe` / `af500ba57cecacbe2c042a37f5aa1947f904dbf37173893038085064c691dddf`（本次运行；每次 `run` 重建 bundle，`review_id` 随真实 EXPLAIN 的 `Plan Rows` 小幅波动而变化，以当次 `review_report.json` 为准） |
| `review.recommendations` | 3 条：`orders [status, created_at]`（q-01）、`payments [status, paid_at]`（q-02）、`customers [region_id, status]`（q-03） |
| `review.skips` | 3 条：q-06 `products` `small_table`、q-07 `orders` `low_selectivity`、q-08 `regions` `small_table` |
| `review.rejected_readonly` | 2 条：q-09、q-10 均 `write_or_ddl_refused` |
| `metrics` | `total_cases=10, tp=3, fp=0, fn=0, precision=1.0, recall=1.0, f1=1.0, accuracy=1.0, verdict_matches=10` |
| `negative_controls` | `total=7, passed=7, all_passed=true, failed_case_ids=[]` |

> 以上是**合成 workload 在合成数据上的规则一致性结果**，不是生产效果、不是真实 L3、不是独立 DBA 结论。

## 8. 测试与验证

```powershell
Set-Location 'G:\Agentwork_v2'
# 1) 新脚本单测（纯函数/CLI/静态卫生；不依赖 PostgreSQL、不启动服务）
& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_sim_pg.py -q -p no:cacheprovider
# 2) 真实模拟库 + 采集 + 评估（手工运行；见 §4）
& '.\.venv\Scripts\python.exe' scripts\fde_sim_pg.py run --pg-bin 'C:\Users\38628\.pg0\installation\18.1.0\bin' --port 55433 --batch sim-001
# 3) 现有入口读取 bundle
& '.\.venv\Scripts\python.exe' scripts\fde_index_review.py review --input var\fde-sim\sim-001\bundle
# 4) 旧回归
& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_index_experiment.py tests/unit/test_fde_index_review.py tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider
# 5) 边界与卫生（var/ 是 gitignored，不应出现运行产物）
git status --porcelain -uall
```

单测覆盖（`tests/unit/test_fde_sim_pg.py`，78 条，不依赖 PG）：

- 常量/边界：`DEFAULT_PORT=55433`、`FORBIDDEN_PORTS={5432, 55432}`、默认目录 `var/fde-sim-pg` / `var/fde-sim`、`SIM_META`、`REQUIRED_PG_TOOLS`、默认 `--pg-bin` 路径；
- `validate_port` / `validate_batch` 参数化（bool、非 int、0/-1/70000、5432、55432；非法批次/路径穿越）；
- `TABLE_SPECS` / `LOAD_COUNTS` / schema SQL（6 表、主键、仅两个二级索引）/ load SQL（`@example.invalid`、`ANALYZE`、`generate_series` 数量、无 UPDATE/DELETE/TRUNCATE/DROP、无真实邮箱域、纯 ASCII）；
- `WORKLOAD`：≥9 条且覆盖 positive/negative/reject、query_id 唯一稳定、各查询元数据与 advisor 规则一致；
- `ground_truth` 形状与正例列顺序；`build_expected_recommendations` 的 join→filter→order / 去重 / ≤4 / 未知列；`normalize_explain_plan`（假 EXPLAIN JSON：只保留带 Relation Name 节点、嵌套、dict 包装、未知表、非表节点、坏输入抛 `SimPgError`）；
- `build_tables_mapping`（形状、四舍五入、坏 catalog 行）；纯函数生成 bundle 可被 `load_review_input`/`build_review` 读取，并与 `index_advisor.analyze_case` 规则一致；
- `build_report_header` 非 L3 标志、`format_summary`（含 `synthetic`/`l3_acceptance=false`/`negative_controls`/`cluster: stopped|running`，不含 SQL 正文）；
- CLI：`--help`、错误端口（5432/55432/70000/0/-1/abc）、缺失 `--pg-bin`、缺工具目录、非法 `--batch`、未知命令 → exit 2 + 短错误、无 traceback；
- 静态卫生：仅标准库（无联网库），脚本源码不引用 `settings.json` / `review-receipts` / `AA-selfhost`。

## 9. 明确未做 / 不可替代

- **不是真实 L3**：本流程只在本地隔离 PostgreSQL 上用合成数据做规则回放；`l3_acceptance=false`、`dba_reviewed=false`、`independent_dba_signoff=false`；
- **`ground_truth.jsonl` 是合成预期**（由 workload 元数据推导），**不是独立 DBA 意见**，不得冒充；
- **未使用 `desensitized_replay`**：不读取/不生成脱敏真实回放包，不触碰 `AA-Postgres`（55432）/`.pg0`（5432）；
- **未做生产效果测量**：`metrics` / `negative_controls` 只反映合成 workload 上的规则一致性；
- **未来独立 DBA 复核仍不可替代**：要把口径升级到 L3，仍需真实/经授权的脱敏回放包（见 `docs/fde-l3-replay-intake.md`）、独立 DBA/人复核评估报告、baseline 对比与数据授权确认；本工具的合成结果不能替代这一步。
- 未 commit / push；未改 `TASK-111` 状态；未读/改 `review-receipts`；未改 `settings.json`；未联网；未调用其它 agent。
