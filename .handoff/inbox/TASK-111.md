# TASK-111　本地模拟 PostgreSQL 业务库 + 真实 EXPLAIN 驱动的 synthetic 回放基准

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-21 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-21 脑验收：新测 78 passed；真实 PostgreSQL 18.1 6 表 1,250,012 行、8 EXPLAIN、10 case 评估 tp=3 fp=0 fn=0、negative 7/7；旧回归 408 passed） |
| **_Boundary:**（只许动） | `scripts/fde_sim_pg.py`（新增）、`tests/unit/test_fde_sim_pg.py`（新增）、`docs/fde-simulated-postgres-replay.md`（新增）、`.handoff/outbox/RESULT-111.md`；运行产物仅允许写入 gitignored 的 `var/fde-sim-pg/**`、`var/fde-sim/**`（并在回执申报） |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe`、本机 PostgreSQL 18.1 二进制（优先 `C:\Users\38628\.pg0\installation\18.1.0\bin`，可用 `--pg-bin` 覆盖）、本地 loopback 55433 端口；允许临时脚本放仓外并自删；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得启动/停止现有 `.pg0`/`AA-Postgres` 服务 |
| **_Depends:_**（依赖） | 当前 HEAD `31e8653`；TASK-090/092/096/108 已验收；用户明确开发阶段不用真实业务库，要建立模拟业务库 |
| **_Commit:_**（对应提交） | d8d0a51 |

## 1. 目标

开发阶段不接真实客户库：在 **本机隔离的 PostgreSQL 18.1 集群**里建立一套**纯合成**的电商/订单业务数据（表、数据量、索引、慢查询），真实执行 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 采集计划，再整理成现有 `index_review`/`index_advisor` 能评估的 `synthetic` bundle。必须：

- 只用合成数据（无真实姓名/邮箱/手机号/证件/客户明细）；
- 不触碰已有 PostgreSQL 实例（5432 的 `.pg0`、55432 的 `AA-Postgres`）；用独立数据目录、独立端口（默认 55433，仅绑定 `127.0.0.1`，trust 只限本机循环）；
- 生成结果必须标 **`meta.source="synthetic"`**（不允许 `desensitized_replay`），`l3_acceptance` 必须为 false，不是真实 L3、无独立 DBA 复核、无真实业务结果测量；
- 流程可复现：一条命令建库/灌数/采集/生成 bundle/评估报告；运行后默认停止独立集群（或提供 `--keep-running`）。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
Test-Path 'C:\Users\38628\.pg0\installation\18.1.0\bin\postgres.exe'
& 'C:\Users\38628\.pg0\installation\18.1.0\bin\postgres.exe' --version
git status --porcelain -uall
```

HEAD `31e8653`；未跟踪 review-receipts 不读不改不提交。**不要把真实 SQL/连接串/密码写进文件**；使用独立集群本地 trust，不读 `AA-selfhost/.env.local` 等密钥文件。

## 2. 契约

只新增 Boundary；不改既有 `v2/fde/*`、`tests/fixtures/*`、旧脚本/旧测试/前端/Portal。纯标准库（subprocess 调本机 PostgreSQL 客户端可）。脚本运行不得联网。
### A. 新脚本 `scripts/fde_sim_pg.py`

建议 argparse 子命令（等价实现可，但必须一条 `run` 能全流程）：
- `run --pg-bin <dir> --port 55433 --batch sim-001 [--keep-running]`：初始化独立集群（若不存在）→ 启动→创建/重置 `bandi_sim` 数据库 → 建表/索引/灌合成数据→ ANALYZE → 执行 SELECT 的 EXPLAIN（真实 EXPLAIN JSON）→ 生成 bundle + 评估报告 → 默认停止集群；`--keep-running` 保留用于检查。
- `stop --data-dir ...` / 可选 `status`；`--help`。
- 集群目录默认 `G:\Agentwork_v2\var\fde-sim-pg\`（initdb 数据、日志、socket/port 配置）；端口冲突/集群异常 → 非零退出、清晰简短错误，不破坏其它实例。**禁止对 5432/55432 连接/停止/写。**
- `--pg-bin` 默认自动查找 `C:\Users\38628\.pg0\installation\18.1.0\bin`（不存在时找 PATH），必须在运行时验证 `initdb.exe`/`pg_ctl.exe`/`psql.exe`/`postgres.exe`。目录中可能缺 `psql.exe` 的其它安装不要依赖。

### B. 模拟业务数据库（纯合成）

在 `bandi_sim` 数据库建至少这些表/数据（可用 `generate_series` 批量 INSERT；所有列值用计算/哈希/固定枚举合成，不引入真实 PII）：
- `customers`：≥120,000 行；列 `id, region_id, status, email_local, created_at`（`email_local` 用 `'user-' || id || '@example.invalid'` 之类合成占位，不写真实邮箱）；主键 id；无索引 on region_id/status（用于 Seq Scan 推荐）。
- `orders`：≥300,000 行；列 `id, customer_id, status, channel, created_at, total_cents`；主键 id；**现有索引 `orders_customer_id_idx (customer_id)`**（用于已覆盖阴性对照）；`status` 合成枚举如 paid/pending/cancelled 中 paid 约占 50%（用于低选择性阴性对照）。
- `order_items`：≥600,000 行；列 `id, order_id, product_id, quantity, unit_price_cents`；主键 id；**现有索引 `order_items_order_id_idx (order_id)`**（查询按 order_id 走 Index Scan，阴性对照）。
- `payments`：≥200,000 行；列 `id, order_id, status, method, paid_at, amount_cents`；主键 id；无 status/paid_at 索引（用于 Seq Scan 推荐）。
- `products`：≥30,000 行且远小于 100,000（小表阴性对照）；列 `id, category_id, price_cents, active`；主键 id。
- `regions`：≤30 行（小表对照）；列 `id, code, name`。
- 灌数后 `ANALYZE`；`tables.json` 的 `row_estimate` 取自实际 `pg_class.reltuples`（integer 四舍五入）；columns/indexes 从实际 catalog（或等价结构化查询）得到；索引字段 `{name, columns, unique}`。
- **不得**在模拟库上执行 UPDATE/INSERT/DDL 反事实写操作；写/DDL 只作为查询文本和 ground truth 负例，不执行。`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` 对 SELECT 只读执行，可加 `SET statement_timeout`。

### C. 合成 workload（≥9 条 query；含阳性+阴性）

至少覆盖以下类别（query_id 稳定如 `q-01-...`；`sql` 是真实可执行 SELECT/写文本，SELECT 执行 EXPLAIN）：
1. 大表 Seq Scan 推荐：`orders` WHERE status='paid' AND created_at ≥ ... ORDER BY created_at（filter/order columns -> 候选 `[status, created_at]` 或明确顺序；期望 recommend）。
2. 另一张表 Seq Scan 推荐：`payments` WHERE status='failed' AND paid_at ≥ ...（候选 `[status, paid_at]`；期望 recommend）。
3. 大表+多列过滤推荐：`customers` WHERE region_id = ? AND status='active'（候选 `[region_id, status]`；期望 recommend）。
4. 已有索引前缀/Index Scan 阴性：`orders WHERE customer_id = ?`（`orders_customer_id_idx` 已覆盖；期望 no_action）。
5. 已有索引 Index Scan 阴性：`order_items WHERE order_id = ?`（期望 no_action）。
6. 小表阴性：`products WHERE category_id = ?`（row_estimate < 100,000；期望 no_action）。
7. 低选择性阴性：`orders WHERE status = 'paid'`（selectivity > 0.30；期望 no_action）。
8. 小表 `regions WHERE code = ?`（期望 no_action）。
9. 写/DDL 拒绝：`UPDATE orders SET status='cancelled' WHERE id = 1`（**不执行**，statement_type=update；期望 reject_readonly、expected_recommendations=[]）。
可以加更多；确保每类至少 1 个。
- 每条 SELECT 的 plan 必须从**实际 PostgreSQL EXPLAIN JSON** 提取：可只保留有 `Relation Name` 的节点，`node_type` 用实际 `Node Type`，`table` = 实际 relation name，`rows` 用实际 `Plan Rows`（或明确记录选择；数值），`filter_columns`/`join_columns`/`order_columns` 按该查询 workload 元数据（对应表）填入，`selectivity` 用该查询的合成选择性参数（与低选择性/推荐分类一致）。非 SELECT 的 plan=[]（不要执行）；保证现有 `index_review` schema 校验通过。
- `queries.jsonl`：每行 `{query_id, sql, statement_type, plan}`；不含 `ground_truth`（独立文件）。`tables.json`：表映射。`meta.json`：`{"format_version":1,"source":"synthetic","engine":"postgresql"}`。
- `ground_truth.jsonl`：每行 `{query_id,expected_action,expected_recommendations:[{table,columns}]}`；推荐列顺序要与 advisor 规则一致（join→filter→order，去重，≤4，仅已知列）；`recommend` 非空，`no_action`/`reject_readonly` 空列表。**明确这是合成预期，不是独立 DBA ground truth**。

### D. 输出与评估

- bundle 目录建议 `var/fde-sim/<batch>/bundle/`（含 meta/tables/queries；可选 `raw_explain/<qid>.json` 保存原始 EXPLAIN JSON，全部合成、可 gitignored）。输出 `var/fde-sim/<batch>/review_report.json`（或等价）：
  - `source="synthetic"`, `evidence_level="synthetic_only"`, `l3_acceptance=false`, `dba_reviewed=false`, `independent_dba_signoff=false`, 非声明“不是真实 L3/无 DBA/无生产效果”；
  - 复用 `v2.fde.index_review.build_review(index_review_input)` 的 metrics/negative_controls；记录 case/query 数、bundle 路径、数据库版本、表行数（实际）。
  - 调用 `v2.fde.index_review.load_review_input(bundle)` 验证 bundle 可被现有入口读取；不需要写 AC evidence。
- CLI 打印短摘要（DB rows、query counts、metrics、bundle 路径、synthetic 非 L3）；不打印 SQL 正文或原始计划全文。

### E. 新测试 `tests/unit/test_fde_sim_pg.py`

1. 纯函数单测：schema/workload 元数据完整性、>=9 条且覆盖阳性+阴性+写拒绝、ground truth 动作/推荐形状合法、plan 归一化函数（用假 EXPLAIN JSON）保留 node_type/table/rows 且只对实际节点；`tables` mapping 形状；`--help`；脚本对错误 `--port`/缺失二进制给出非零短错误不 traceback。
2. 不把“必须有 PostgreSQL/启动服务”写进默认单测（若本机无 PG 可 skip/略）；但**回执必须附真实手工运行**：`python scripts/fde_sim_pg.py run --pg-bin C:\Users\38628\.pg0\installation\18.1.0\bin --port 55433 --batch sim-001`，展示真实行数、EXPLAIN 非空、`load_review_input` 成功、metrics/negative_controls、bundle 文件清单、集群已停止；**不要打印真实连接串/密码**（本地 trust 无密码）。
3. 旧回归：`tests/unit/test_fde_index_experiment.py tests/unit/test_fde_index_review.py tests/unit/test_fde_l3_replay.py` 全绿。

### F. 文档 `docs/fde-simulated-postgres-replay.md`

说明：模拟库目的/边界（纯合成、非真实客户、非 L3、无独立 DBA）、PostgreSQL 18.1 路径与隔离端口 55433、目录 `var/fde-sim-pg` + `var/fde-sim/<batch>`（gitignored）、一条运行命令、表/数据量/查询类型/阴性对照、bundle source synthetic、`l3_acceptance=false`、`dba_reviewed=false`、未来独立 DBA 复核仍不可替代；不得放真实凭据。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新脚本测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_sim_pg.py -q -p no:cacheprovider` | 全绿 |
| 2 | 真实模拟库+采集+评估 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\fde_sim_pg.py run --pg-bin 'C:\Users\38628\.pg0\installation\18.1.0\bin' --port 55433 --batch sim-001` | exit 0；真实 PostgreSQL 建库/灌数/EXPLAIN/生成 synthetic bundle + report；结束集群停止 |
| 3 | 现有入口读取生成 bundle | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\fde_index_review.py --help` 或代码调用 `load_review_input('var/fde-sim/sim-001/bundle')` 成功（回执贴摘要） | bundle 合法，metrics/negative_controls 输出 |
| 4 | 旧回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_index_experiment.py tests/unit/test_fde_index_review.py tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider` | 全绿 |
| 5 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts（var/ 是 gitignored） |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不触碰 5432 `.pg0`、55432 `AA-Postgres` 服务/数据；不读 `AA-selfhost/.env.local`；不写任何真实客户/个人数据；不把 `source` 写成 `desensitized_replay`；不声称真实 L3/DBA 复核；不把合成 ground truth 冒充独立 DBA 意见；不在自动测试依赖必须跑 PG；不写 raw token/OTP/key。
- 不改既有 `v2/fde/*`、旧 fixtures、旧脚本、旧测试/Portal/前端；不把 `var/` 运行产物提交。
## 5. 回滚

删除新增脚本/测试/文档/回执；`var/fde-sim-pg`/`var/fde-sim` 可删除（未跟踪运行时数据）。
## 6. 回执要求

写 `.handoff/outbox/RESULT-111.md`：探针/基线、DB/表/行数规模、EXPLAIN 样例摘要（不含敏感内容）、bundle/report 路径与指标、§3 真实完整输出、修复前会红理由、未做真实 L3/DBA 说明、下次第一件事。禁止写 raw token/OTP/key/真实凭据。
