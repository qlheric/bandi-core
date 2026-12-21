# RESULT-111　对应 TASK-111

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-21 |
| 结论 | 完成（本机隔离 PostgreSQL 18.1 集群 + 纯合成数据 + 真实 EXPLAIN → synthetic bundle + 评估报告；非真实 L3 / 无独立 DBA 复核） |

## 1. 改了哪些文件（均为 Boundary 内新增）

| 文件 | 改了什么 | 规模 |
|---|---|---|
| `scripts/fde_sim_pg.py` | **新增**：独立 PostgreSQL 18.1 模拟集群（`initdb`/`pg_ctl`/`psql` 子进程，仅 `127.0.0.1:55433`，默认目录 `var/fde-sim-pg`）→ 重建 `bandi_sim` 库 → 6 张合成表 + 2 个二级索引 + `generate_series` 批量灌数 + `ANALYZE` → 读真实 catalog/`pg_class.reltuples` → 对 8 条 SELECT 执行真实 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`（写/DDL 2 条不执行）→ 生成 `var/fde-sim/<batch>/bundle`（`meta.json`/`tables.json`/`queries.jsonl`/`ground_truth.jsonl`/`raw_explain/`）与 `review_report.json` → 默认停止集群；子命令 `run` / `stop` / `status` | 1445 行 / 56,791 bytes |
| `tests/unit/test_fde_sim_pg.py` | **新增**：78 条单测（纯函数 / 规则一致性 / CLI 错误 / 静态卫生；**不依赖 PostgreSQL、不启动服务**） | 914 行 / 35,247 bytes |
| `docs/fde-simulated-postgres-replay.md` | **新增**：目的与边界、PostgreSQL 18.1 路径与隔离端口 55433、`var/fde-sim-pg` + `var/fde-sim/<batch>`（gitignored）、一条运行命令、表/数据量/查询类型/阴性对照、EXPLAIN 采集口径、bundle/report 字段与口径、非 L3 声明、明确未做/不可替代 | 223 行 / 21,652 bytes |
| `.handoff/outbox/RESULT-111.md` | 本回执（新增） | — |

**豁免申报 / 卫生说明**（均为 gitignored 运行产物，未出现在 `git status`）：

- `var/fde-sim-pg/**`：独立模拟集群（`data/` PGDATA、`postgres.log`、`cluster.json`）——`run` 运行时生成，结束已停止。
- `var/fde-sim/sim-001/**`：本次验收运行产物，13 个文件（`bundle/` 4 个固定文件 + `bundle/raw_explain/` 8 个 SELECT 原始计划 + `review_report.json` 14,219 bytes）。
- `var/fde-sim/sim-002/**`：此前用 `--keep-running` 验证集群生命周期/端口冲突时生成的另一批次（与 sim-001 同结构，13 个文件）；对应集群已 `stop`。
- `__pycache__/`、`*.pyc`（gitignored）；`.pytest_cache/` 未生成（所有 pytest 均带 `-p no:cacheprovider`）。
- 仓外临时目录：验证「端口被占用」时在系统 Tmp 建的 `fde-sim-conflict-*` 临时目录已 `shutil.rmtree` 删除（`temp removed: True`）；未留文件。
- 未读取/未修改/未提交 `fde-portal/review-receipts/`、`fde-ui/review-receipts/`（开工前既有未跟踪文件，原样保留）；未改 `.handoff/inbox/TASK-111.md`。
- 未改既有 `v2/fde/*`、`tests/fixtures/*`、旧脚本、旧测试、前端/Portal；未改任何现有文件（全部为新增）；未 commit / push / 改 TASK 状态 / 调其它 agent / 联网 / 改 settings；未触 5432 `.pg0`、55432 `AA-Postgres` 服务/数据；未读 `AA-selfhost/.env.local`；未写任何真实客户/个人数据；未写 raw token / OTP / key / 真实凭据。
- 落盘方式：3 个新增文件用 `Write`；后续小幅修订（含测试修复、docstring 文案、`_init_cluster` 简化、文档数值同步）用 `.venv/Scripts/python.exe` 单行内联脚本做**唯一命中**精确替换（每次断言 `count == 1`）；未使用 `Edit`。

## 2. 关键 diff 摘要（均为新增文件）

`scripts/fde_sim_pg.py` 关键常量与保护：

```python
DEFAULT_PORT = 55433
FORBIDDEN_PORTS = frozenset({5432, 55432})
DEFAULT_PG_BIN = Path(r"C:\Users\38628\.pg0\installation\18.1.0\bin")
DEFAULT_CLUSTER_DIR = REPO_ROOT / "var" / "fde-sim-pg"
DEFAULT_OUT_ROOT = REPO_ROOT / "var" / "fde-sim"
SIM_DB_NAME = "bandi_sim"
SIM_META = {"format_version": 1, "source": "synthetic", "engine": "postgresql"}
REQUIRED_PG_TOOLS = ("initdb", "pg_ctl", "psql", "postgres")
```

- `validate_port`：拒绝 bool / 非 int / 越界 / 5432 / 55432；`_guard_forbidden_cluster`：`postmaster.pid` 第 4 行端口或 `cluster.json` 指向 5432/55432 即拒绝该 `--data-dir`；`_port_in_use` 占用时 exit 2 且不触碰占用进程。
- `_write_pg_hba`：仅 `host all all 127.0.0.1/32 trust` + `host all all ::1/128 trust`；`_write_cluster_conf` 追加带标记块：`listen_addresses='127.0.0.1'`、`port=<port>`、`max_connections=20`、`shared_buffers='128MB'`、`fsync=off`、`synchronous_commit=off`、`full_page_writes=off`、`logging_collector=off`、`log_min_messages=warning`、`lc_messages='C'`、`jit=off`（仅 `_init_cluster` 新建后与 `_start_cluster` 启动前写入；已初始化且运行中的分支不改写）。
- `PgRunner`：`psql -X -q -t -A -v ON_ERROR_STOP=1 -h 127.0.0.1 -p <port> -U postgres -d <db>`，SQL 经 stdin；子进程 env 先剔除全部 `PG*`，仅设 `PGCLIENTENCODING=UTF8` / `PGCONNECT_TIMEOUT=10` / `PGAPPNAME=fde_sim_pg`（无密码/无连接串）。
- 合成表/灌数：`LOAD_COUNTS = {regions:12, customers:120000, products:30000, orders:300000, order_items:600000, payments:200000}`；仅 `orders_customer_id_idx (customer_id)` 与 `order_items_order_id_idx (order_id)` 两个二级索引；`email_local = 'user-' || g || '@example.invalid'`；`orders.status='paid'` 按 `g % 2 = 0` 约占 50%；灌数后 `ANALYZE`。
- EXPLAIN：只对 `statement_type == "select"` 执行 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`（`SET statement_timeout = '30s'`，psql 超时 90s）；写/DDL 不执行、`plan=[]`。`normalize_explain_plan` 只保留含 `Relation Name` 的节点：`node_type = Node Type`、`table = Relation Name`、`rows = Plan Rows`；`filter_columns`/`join_columns`/`order_columns` 来自 workload 元数据，`selectivity` 为该查询合成参数。
- `_evaluate_bundle`：`ir.load_review_input(bundle_dir)` → `ir.build_review(loaded)`；再按与 `l3_replay` 同款构造 case 调 `ia.evaluate_cases(cases)` 得 `metrics`/`negative_controls`（不改 `v2/fde/*`）。
- `review_report.json` 顶层标志：`source="synthetic"`、`evidence_level="synthetic_only"`、`l3_acceptance=false`、`dba_reviewed=false`、`independent_dba_signoff=false`、`not_real_l3=true`、`not_a_dba_decision=true`、`ground_truth_is_synthetic_expectation=true`、`bundle_load_ok=true`、`write_queries_executed=false`、`counterfactual_ddl_executed=false`；并含 `bundle_path`/`review_report_path`/`raw_explain_dir`/`ground_truth_path`、`database`、`table_rows`、`table_row_estimates`、`review`、`metrics`、`negative_controls`、`cases`。
- CLI：`run --pg-bin <dir> --port 55433 --batch sim-001 [--data-dir] [--out-dir] [--keep-running]`、`stop`、`status`；错误统一 `错误：...` 到 stderr、exit 2、无 traceback；摘要不打印 SQL 正文/原始计划全文。

`tests/unit/test_fde_sim_pg.py`（78 条，不依赖 PG）覆盖要点：

- 常量/边界（`DEFAULT_PORT`、`FORBIDDEN_PORTS`、默认目录、`SIM_META`、`REQUIRED_PG_TOOLS`、`DEFAULT_PG_BIN`）；`validate_port` / `validate_batch` 参数化；
- `TABLE_SPECS` / `LOAD_COUNTS` / schema SQL（6 表、主键、仅两个二级索引）/ load SQL（`@example.invalid`、`ANALYZE`、`generate_series` 数量、无 UPDATE/DELETE/TRUNCATE/DROP、无真实邮箱域、纯 ASCII）；
- `WORKLOAD`（10 条、id 唯一稳定、覆盖 positive/negative/reject）与 advisor 规则一致性；`ground_truth` 形状与正例列顺序；`build_expected_recommendations`（join→filter→order、去重、≤4、未知列）；
- `normalize_explain_plan`（假 EXPLAIN JSON：只保留带 Relation Name 节点、嵌套、dict 包装、未知表、非表节点、坏输入抛 `SimPgError`）；`build_tables_mapping`（形状、四舍五入、坏 catalog 行）；
- 纯函数生成 bundle 可被 `load_review_input`/`build_review` 读取；`build_report_header` 非 L3 标志；`format_summary`（含 `synthetic` / `l3_acceptance=false` / `negative_controls` / `cluster: stopped|running`，不含 SQL）；
- CLI：`--help`、错误端口（5432/55432/70000/0/-1/abc）、缺失 `--pg-bin`、缺工具目录、非法 `--batch`、未知命令 → exit 2 + 短错误、无 traceback；
- 静态卫生：仅标准库（无联网库），脚本源码不含 `settings.json` / `review-receipts` / `AA-selfhost`。

### 新测试「修复前会红」理由

- **TDD 红步**：先写 `tests/unit/test_fde_sim_pg.py`、此时 `scripts/fde_sim_pg.py` 尚未存在 → `pytest tests/unit/test_fde_sim_pg.py` 在 collection 阶段红：`ImportError: cannot import name 'fde_sim_pg' from 'scripts' (unknown location)`（导入失败即红，非跳过）。
- **首次实现后仍有 2 条红**（已修）：
  1. `test_build_expected_recommendations_order_dedupe_limit_and_known_columns`：测试把未知列 `"ghost"` 误传为 `known_columns` 参数，导致断言 `build_expected_recommendations(spec, ["ghost"]) == []` 失败 → 改为传已知列 `["zzz"]`、候选含未知列 `"ghost"`（测试自身笔误，非实现缺陷）。
  2. `test_script_does_not_reference_settings_or_receipts`：脚本 docstring 里写了「不改 settings.json；不读/写 review-receipts」导致静态断言失败 → 改写为「不改用户设置；不读/写审查回执」。
- **规则一致性反证**：若 `WORKLOAD` 的 selectivity/列顺序偏离 advisor 规则（如 q-07 选择性 ≤0.30、q-01 列序不是 join→filter→order），`ia.analyze_case` 对照断言会红；q-06/q-08 若把 `products`/`regions` 行数改到 ≥100,000，`small_table` 断言会红。
- **真实/non-mock 反证（运行中实测）**：`--port 55432` → exit 2「端口 55432 属于既有实例，禁止连接/停止/写入」；`--pg-bin C:\no\such\pg-bin` → exit 2「PG 二进制目录不存在」；`--keep-running` 后再对同一 data-dir 用被占用端口启动第二实例 → exit 2「端口 55433 已被占用；拒绝启动独立模拟集群（不会触碰占用进程）」且原集群仍 `running: true`；`stop` 输出「模拟集群已停止」；`status` 显示 `running: false`；随后 55433 `connect_ex: 10035`（无监听）。
- 未改 `v2/fde/*`，旧回归（§3.4）全部保持绿。

## 3. 我亲跑过的自测（真实输出）

> 以下命令在本会话 Git Bash 下以 `.venv/Scripts/python.exe ...` 等价形式执行（与 TASK §3 PowerShell 写法一致）。

### 3.0 开工基线 / 探针

```text
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git rev-parse --short HEAD
31e8653

$ git log --oneline -3
31e8653 docs(handoff): 记录阿里云 DirectMail 真实 SMTP 验收与配置
de778df docs(handoff): 记录 ClamAV 安装、外部适配器接线与阿里云准备
32ab8ac docs(handoff): 验收 TASK-110

$ Test-Path 'C:\Users\38628\.pg0\installation\18.1.0\bin\postgres.exe'   # 等价：Path(...).is_file()
True

$ & 'C:\Users\38628\.pg0\installation\18.1.0\bin\postgres.exe' --version
postgres (PostgreSQL) 18.1

$ git status --porcelain -uall   # 改动前基线
?? .handoff/inbox/TASK-111.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

# 端口/目录基线：127.0.0.1:55433 空闲（connect_ex 10035 连接被拒）；var/fde-sim-pg 与 var/fde-sim 初始不存在
```

> 说明：`.pg0`/`AA-Postgres` 既有服务（5432/55432）未被触碰；未读 `AA-selfhost/.env.local`；未读/改 review-receipts。

### 3.1 判据 1（新脚本测试）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_sim_pg.py -q -p no:cacheprovider
........................................................................ [ 92%]
......                                                                   [100%]
78 passed in 0.23s
```

### 3.2 判据 2（真实模拟库 + 真实 EXPLAIN + 评估；结束集群停止）

```text
$ .venv/Scripts/python.exe scripts/fde_sim_pg.py run --pg-bin 'C:\Users\38628\.pg0\installation\18.1.0\bin' --port 55433 --batch sim-001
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

$ .venv/Scripts/python.exe scripts/fde_sim_pg.py status --pg-bin 'C:\Users\38628\.pg0\installation\18.1.0\bin'
initialized: true
running: false
port: 55433
data_dir: G:\Agentwork_v2\var\fde-sim-pg
```

- 退出码：`run` exit 0（上面为 stdout 完整内容，无 stderr 输出）。
- 说明：`run` 默认结束 `pg_ctl stop` 停止独立集群；`--keep-running` 已在另一批次 `sim-002` 验证可保留（`status` 显示 `running: true`），随后手工 `stop` 并确认 `running: false`。

**DB / 表 / 行数规模（本次实测 `table_rows`）**

| 表 | 实际行数 | 索引（tables.json 真实 catalog） |
|---|---|---|
| `regions` | 12 | `regions_pkey (id)` |
| `customers` | 120,000 | `customers_pkey (id)` |
| `products` | 30,000 | `products_pkey (id)` |
| `orders` | 300,000 | `orders_pkey (id)`、`orders_customer_id_idx (customer_id)` |
| `order_items` | 600,000 | `order_items_pkey (id)`、`order_items_order_id_idx (order_id)` |
| `payments` | 200,000 | `payments_pkey (id)` |

`table_row_estimates`（`pg_class.reltuples` 四舍五入）与上表一致：`customers=120000, order_items=600000, orders=300000, payments=200000, products=30000, regions=12`。

**EXPLAIN 样例摘要（本次运行的 8 条 SELECT 原始计划全部非空；不含敏感内容）**

| query_id | 实际顶层节点（Plan Rows / Actual Rows） | 子节点 / 索引 | Execution Time (ms) |
|---|---|---|---|
| `q-01-orders-status-created-at` | Sort → Seq Scan `orders`（25,299 / 24,925.0） | Seq Scan Shared Hit Blocks 2,500 | 37.779 |
| `q-02-payments-status-paid-at` | Gather → Seq Scan `payments`（928 / 791.5） | 并行 Seq Scan；Shared Hit Blocks 1,725 | 59.816 |
| `q-03-customers-region-status` | Seq Scan `customers`（7,145 / 8,000.0） | Shared Hit Blocks 1,237 | 14.159 |
| `q-04-orders-customer-id` | Bitmap Heap Scan `orders`（3 / 3.0） | Bitmap Index Scan `orders_customer_id_idx` | 0.242 |
| `q-05-order-items-order-id` | Index Scan `order_items`（2 / 2.0） | 索引 `order_items_order_id_idx` | 0.099 |
| `q-06-products-category-id` | Seq Scan `products`（1,500 / 1,500.0） | Shared Hit Blocks 163 | 2.454 |
| `q-07-orders-status-paid` | Seq Scan `orders`（151,390 / 150,000.0） | Shared Hit Blocks 2,500 | 35.586 |
| `q-08-regions-code` | Seq Scan `regions`（1 / 1.0） | Shared Hit Blocks 1 | 0.081 |

> 数值来自本次真实 EXPLAIN（`Plan Rows` 受 `ANALYZE` 随机采样影响、耗时有波动，重跑会小幅变化，以 `bundle/raw_explain/` 为准；上表已从该目录抽取核对）。`q-09`（update）与 `q-10`（ddl）未执行，`plan=[]`，无 raw_explain 文件。
> 归一化后 `queries.jsonl` 的 `plan`（只保留带 `Relation Name` 节点）：q-01 `Seq Scan orders rows=25299`、q-02 `Seq Scan payments rows=928`、q-03 `Seq Scan customers rows=7145`、q-04 `Bitmap Heap Scan orders rows=3`、q-05 `Index Scan order_items rows=2`、q-06 `Seq Scan products rows=1500`、q-07 `Seq Scan orders rows=151390`、q-08 `Seq Scan regions rows=1`；q-09/q-10 `[]`。

**bundle / report 路径与指标**

- bundle：`var/fde-sim/sim-001/bundle/`（`meta.json` = `{"format_version":1,"source":"synthetic","engine":"postgresql"}`；`tables.json`；`queries.jsonl` 10 行；`ground_truth.jsonl` 10 行；`raw_explain/` 8 个文件；目录内共 13 个文件含 `review_report.json`）。
- report：`var/fde-sim/sim-001/review_report.json`（14,219 bytes）。
- 本次 report 关键值：`review_id = ir_af500ba57cecacbe`，`input_sha256 = af500ba57cecacbe2c042a37f5aa1947f904dbf37173893038085064c691dddf`（每次 run 重建 bundle，随 EXPLAIN `Plan Rows` 小幅波动而变化）；`source=synthetic`、`evidence_level=synthetic_only`、`l3_acceptance=false`、`dba_reviewed=false`、`independent_dba_signoff=false`、`bundle_load_ok=true`、`write_queries_executed=false`、`counterfactual_ddl_executed=false`。
- `review.recommendations`（3）：`orders [status, created_at]`（q-01，evidence rows=25299）、`payments [status, paid_at]`（q-02，rows=928）、`customers [region_id, status]`（q-03，rows=7145）。
- `review.skips`（3）：q-06 `products` `small_table`、q-07 `orders` `low_selectivity`、q-08 `regions` `small_table`。
- `review.rejected_readonly`（2）：q-09、q-10 → `write_or_ddl_refused`。
- `metrics`：`total_cases=10, tp=3, fp=0, fn=0, precision=1.0, recall=1.0, f1=1.0, accuracy=1.0, verdict_matches=10`。
- `negative_controls`：`total=7, passed=7, all_passed=true, failed_case_ids=[]`。

### 3.3 判据 3（现有入口读取生成 bundle）

```text
$ .venv/Scripts/python.exe scripts/fde_index_review.py --help
usage: fde_index_review.py [-h] {review} ...

FDE 索引顾问最小只读闭环：导入本地合成/审查 JSON 或目录包 → 聚合建议报告 → 可选内部 AC Evidence 存证。只读、不连数据库、不执行
SQL/DDL、不输出可执行 DDL；结果为合成/本地证据，非 L3 验收、非 DBA 结论。

positional arguments:
  {review}
    review    读取审查输入并输出聚合建议报告（可选落盘与内部 Evidence 存证；不执行 DDL）

options:
  -h, --help  show this help message and exit
```

```text
$ .venv/Scripts/python.exe -c "from v2.fde import index_review as ir, index_advisor as ia; ... load_review_input('var/fde-sim/sim-001/bundle') ... build_review ... evaluate_cases ..."
load_review_input ok: synthetic postgresql tables= 6 queries= 10
review_id: ir_af500ba57cecacbe | input_sha256: af500ba57cecacbe2c042a37f5aa1947f904dbf37173893038085064c691dddf
review: source=synthetic evidence_level=synthetic_only l3_acceptance=False dba_reviewed=False ddl_executed=False sql_executed=False database_connections=0
review: query_count= 10 recommendation_count= 3 skip_count= 3 rejected_readonly_count= 2
metrics: total_cases=10 tp=3 fp=0 fn=0 precision=1.0 recall=1.0 f1=1.0 accuracy=1.0 verdict_matches=10
negative_controls: {'total': 7, 'passed': 7, 'all_passed': True, 'failed_case_ids': []}
```

> 标注：上面代码调用为单行内联脚本（`load_review_input` → `build_review`；cases 构造与 `scripts/fde_sim_pg.py::_evaluate_bundle` 相同：`case_id=query_id, source="synthetic", sql, statement_type, tables, plan, ground_truth` → `evaluate_cases`），输出与 `review_report.json` 一致；`scripts/fde_index_review.py review --input var/fde-sim/sim-001/bundle` 此前也已跑通（同一 review_id、query_count=10、recommendation_count=3、skip_count=3、rejected_readonly_count=2、saved=false）。

### 3.4 判据 4（旧回归）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_index_experiment.py tests/unit/test_fde_index_review.py tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider
........................................................................ [ 17%]
........................................................................ [ 35%]
........................................................................ [ 52%]
........................................................................ [ 70%]
........................................................................ [ 88%]
................................................                         [100%]
408 passed in 3.43s
```

### 3.5 判据 5（边界与卫生）

```text
$ git status --porcelain -uall
?? .handoff/inbox/TASK-111.md
?? .handoff/outbox/RESULT-111.md
?? docs/fde-simulated-postgres-replay.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_sim_pg.py
?? tests/unit/test_fde_sim_pg.py
```

> 说明：`var/` 已被 `.gitignore`（第 51 行）忽略，运行产物（`var/fde-sim-pg/**`、`var/fde-sim/**`）未出现在 `git status`。`.handoff/inbox/TASK-111.md` 与 `fde-portal/review-receipts/receipts.jsonl`、`fde-ui/review-receipts/receipts.jsonl` 为开工前既有未跟踪文件（未读/未改）；其余 `??` 均为 Boundary 内新增的 4 个文件（脚本/测试/文档/本回执）。

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 新脚本测试 | 通过：78 passed（不依赖 PG、不启动服务） | §3.1 |
| 2 | 真实模拟库+采集+评估 | 通过：exit 0；真实 PostgreSQL 18.1 建库 `bandi_sim`/灌数（6 表：12 / 120,000 / 30,000 / 300,000 / 600,000 / 200,000 行）/ 8 条 SELECT 真实 EXPLAIN（非空）/ 生成 synthetic bundle + report / 结束 `cluster: stopped` | §3.2 |
| 3 | 现有入口读取生成 bundle | 通过：`load_review_input('var/fde-sim/sim-001/bundle')` 成功（`synthetic postgresql tables=6 queries=10`）；`build_review` 输出 `review_id` 等；`metrics`/`negative_controls` 由 `evaluate_cases` 给出 tp=3 fp=0 fn=0、7/7 | §3.3 |
| 4 | 旧回归 | 通过：408 passed | §3.4 |
| 5 | 边界与卫生 | 通过：仅 Boundary 4 文件 + 开工前既有未跟踪的 TASK 卡与两份 receipts（`var/` gitignored 不出现） | §3.5 |

## 5. 遗留 / 不确定 / 需要拍板

- **`metrics`/`negative_controls` 口径**：`v2.fde.index_review.build_review` 的返回**不含** `metrics`/`negative_controls`；本报告把 `build_review` 原样输出放 `review`，同时复用 `v2.fde.index_advisor.evaluate_cases`（与 `v2.fde.l3_replay.evaluate_replay_package` 同款 case 构造）把 `metrics`/`negative_controls` 并列写入顶层。未改 `v2/fde/*`；如果大脑希望只保留 `review` 或另立单改模块，请拍板。
- **重跑数值会小幅波动**：真实 EXPLAIN 的 `Plan Rows` 受 `ANALYZE` 随机采样影响、耗时有运行时波动，因此 `queries.jsonl` 的 `rows`、`review_id`/`input_sha256` 每次 `run` 可能不同（结构/动作/指标稳定）。文档与回执已注明「以当次 `raw_explain/` 与 `review_report.json` 为准」。
- **`sim-002` 为验证残留**：是用 `--keep-running` 验证集群生命周期/端口冲突时生成的批次（gitignored，集群已停）；不参与验收，可随时删除。`var/fde-sim-pg` 集群数据目录同理可删后重建。
- **真实 PostgreSQL 运行未放进自动测试**：单测不依赖 PG（TASK 要求）；真实手工运行结果见 §3.2，环境前提是 `C:\Users\38628\.pg0\installation\18.1.0\bin`（含 `psql.exe` 等 4 个工具）与空闲端口 55433。
- **未做真实 L3 / 独立 DBA 复核**：`l3_acceptance=false`、`dba_reviewed=false`、`independent_dba_signoff=false`；`ground_truth.jsonl` 是合成预期、不是独立 DBA 意见；未使用 `desensitized_replay`；未做生产效果测量；`UPDATE`/`CREATE INDEX` 负例从未执行。
- 无需拍板的冲突项；无越界改动。

## 6. 建议下一步

- 大脑验收本单（commit / push 由大脑处理）。
- 可选：在 `docs/fde-simulated-postgres-replay.md` 基础上补一份「真实客户库接入前的 DBA 复核清单」；或后续另立单把 `review_report.json` 与 `scripts/fde_l3_replay.py` 的输出口径对齐（见 §5 第一条）。
- 如需把模拟库用于更多表/查询：在 `scripts/fde_sim_pg.py` 的 `TABLE_SPECS` / `LOAD_COUNTS` / `WORKLOAD` 扩展即可（保持 `source=synthetic` 与非 L3 声明）。

## 7. 下次接着做什么（**写给下一轮的你**）

- 做到哪了：TASK-111 已交付 `scripts/fde_sim_pg.py`（run/stop/status；默认 `var/fde-sim-pg`、端口 55433、仅 127.0.0.1）、`tests/unit/test_fde_sim_pg.py`（78 passed）、`docs/fde-simulated-postgres-replay.md`、本回执；真实运行 `sim-001` 成功（6 表共 1,250,012 行；8 条 SELECT 真实 EXPLAIN；bundle `var/fde-sim/sim-001/bundle`；report `var/fde-sim/sim-001/review_report.json`；metrics tp=3 fp=0 fn=0；negative_controls 7/7；集群已停止）。
- 下一步第一件事：读 `.handoff/inbox/` 最新一单；如大脑验收前需复跑，先跑 `tests/unit/test_fde_sim_pg.py`，再跑 `scripts/fde_sim_pg.py run --pg-bin 'C:\Users\38628\.pg0\installation\18.1.0\bin' --port 55433 --batch sim-001`（会重建 `bandi_sim` 并覆盖 `var/fde-sim/sim-001/`），最后 `status` 确认 `running: false`。
- 要绕开的坑：① 真实运行依赖本机 `postgres` 18.1 二进制（必须有 `psql.exe`）且 55433 空闲；② 端口 5432/55432 被脚本硬拒绝，别改常量去碰既有实例；③ `EXPLAIN` 只对 SELECT，写/DDL 永不执行；④ `ANALYZE` 随机采样导致 `Plan Rows`/`review_id` 每次略变，别把某一 run 的数字写死进断言；⑤ 本机无 `Edit` 权限，改已存在文件用 `Write` 整份重写或 `.venv/Scripts/python.exe` 内联唯一命中替换；⑥ 组合命令（`&&`/`;`/`|`）易被权限闸拦，判据命令单独跑；⑦ 不读/不改 `review-receipts`，不 commit/push，不联网，不改 settings。
