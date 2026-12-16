# TASK-092　索引顾问最小闭环：文件导入 → 建议报告 → 可选 AC 存证（合成/只读）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：新闭环+旧实验 179 passed；FDE 回归 30 passed；CLI 合成输入 exit 0） |
| **_Boundary:**（只许动） | `v2/fde/index_review.py`（新增）、`scripts/fde_index_review.py`（新增）、`tests/fixtures/fde/index_advisor/synthetic_review_input.json`（新增）、`tests/unit/test_fde_index_review.py`（新增）、`docs/fde-index-advisor-experiment.md`、`.handoff/outbox/RESULT-092.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在申报内写明）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得连任何数据库 |
| **_Depends:_**（依赖） | 当前 HEAD `50d6423`；TASK-090 已验收（`index_advisor.py` 规则/评估）；用户已同意进入下一阶段内部研发 |
| **_Commit:_**（对应提交） | d43c779 |

## 1. 目标

把 TASK-090 的合成实验规则推进成**只读索引顾问的最小产品闭环**（全部本地文件，不连 DB、不执行 SQL/DDL）：
1. 导入一份「共享 schema + 多条查询/计划」的 JSON 扫描/审查输入（文件导入；合成数据的自包含 fixture）。
2. 复用 `v2/fde/index_advisor.analyze_case` 的确定性规则，对每条查询输出建议/跳过/只读拒绝，并按目标索引 `(table, columns)` 聚合为一份可追溯报告（哪些 query 贡献了证据、出现次数、代表节点 rows、现有索引、跳过原因）。
3. 可选把报告作为内部 `Evidence` 关联到指定 AC（通过 `fde_store.save_evidence`），形成「导入→建议→可追溯证据」的本地闭环；不自动发布/不自动可见给客户、不改 ARD/GoStage。
4. 报告/CLI 必须明确：`evidence_level=synthetic_only`（输入全是 synthetic 时）或相应 input source；`l3_acceptance=false`、`dba_reviewed=false`、`ddl_executed=false`、`database_connections=0`、`not_a_dba_decision=true` 的非声明；绝不承诺真实效果百分比。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `50d6423`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只新增/修改 Boundary；不改 `v2/fde/index_advisor.py`、旧实验 runner/fixture、业务 API/前端/Portal；纯标准库、无 DB/网络/子进程 SQL。

### A. 新模块 `v2/fde/index_review.py`

1. 异常 `IndexReviewError`（含坏输入/坏文件/坏 engagement 等清晰消息）；允许使用 `index_advisor.IndexExperimentError` 的校验错误在边界转换或原样上抛（测试固定一种）。
2. 输入 JSON schema（`format_version: 1`）：
   ```json
   {
     "format_version": 1,
     "source": "synthetic",
     "engine": "postgresql",
     "tables": { "<table>": {"row_estimate": 5000000, "columns": ["..."], "indexes": [{"name":"...", "columns":["..."], "unique": true}]} },
     "queries": [
       {"query_id": "q-001", "sql": "-- synthetic -- SELECT ...", "statement_type": "select",
        "plan": [{"node_type":"Seq Scan","table":"orders","rows":4200000,"filter_columns":["status"],"join_columns":["customer_id"],"order_columns":[],"selectivity":0.02}]}
     ]
   }
   ```
   - `load_review_input(path) -> dict`：读 UTF-8 JSON；拒绝坏 JSON/非对象/format_version != 1/source 不在 `synthetic|desensitized_replay|counterfactual`/tables 非对象/queries 非非空 list/超过 MAX_REVIEW_QUERIES（建议 1000）/query_id 非空或重复/statement_type 非空/sql 非 str/plan 非 list；缺失 sql 可按空串，其余必需明确。不得读取 `path` 之外的任何文件（不跟随 `$ref` 等），不执行输入中任何 SQL。
   - 复用 `index_advisor.analyze_case`（构造单条 case: case_id=query_id, source=input source, tables=input tables, plan/query fields）。不重写规则。
3. `build_review(data) -> dict`（可接受已加载 dict；校验一次）：
   - 对每条 query 调 `analyze_case`；输出：
     ```
     {
       "format_version": 1,
       "review_id": "ir_<sha16>",            # 由 canonical input（sort_keys/ensure_ascii=False/紧凑或稳定）sha256 派生
       "input_sha256": "<64hex>",
       "source": "<input source>",
       "evidence_level": "synthetic_only" | ...,
       "l3_acceptance": false, "dba_reviewed": false,
       "no_database_connection": true, "database_connections": 0,
       "ddl_executed": false, "sql_executed": false,
       "not_a_dba_decision": true,
       "queries": [ {"query_id","verdict","recommendation_count","skip_reasons"?} ... 摘要，可含每 query 的规则输出但避免重复超大内容 ],
       "recommendations": [
         {"table": "orders", "columns": ["customer_id","status"], "reason": "seq_scan_large_table",
          "evidence_query_ids": ["q-001","q-004"], "occurrences": 2,
          "evidence": {"rows": 4200000, "node_type": "Seq Scan", "existing_indexes": ["..."]}, 
          "draft_only": true, "not_executed": true}
       ],
       "skips": [ {"query_id","table","reason"} ...],
       "rejected_readonly": [ {"query_id","reason":"write_or_ddl_refused"} ...],
       "query_count": N, "recommendation_count": M
     }
     ```
   - 聚合按首次出现顺序去重 `(table, tuple(columns))`；`evidence_query_ids` 去重保序；`occurrences` 为命中次数（同 query 重复节点可在单次 analyze 已去重，按结果计）；`rows` 取最大或首个（写清口径，测试固定）；若两个 query 相同索引但证据不同，主 evidence 保留首个或最大，可在报告内不要求全部明细；**禁止输出任何可执行 DDL 语句**，建议只给列。
   - `evidence_level`: 全 synthetic → `synthetic_only`；含 desensitized_replay → `contains_desensitized_replay_not_dba_reviewed`（或等价清晰值，不自动成为 L3）；其他同理；同时 `l3_acceptance/dba_reviewed` 恒 false。
   - `build_review`/`load_review_input` 均只读输入、不写盘；`review_id` 确定性（同输入同 id，改输入不同 id）。
4. 持久化 + 存证（仅显式调用）：
   - `save_review(data_dir, engagement_id, report, *, ac_ids=(), now=None) -> dict`：
     * `data_dir = Path(data_dir)`；用 `fde_store.load_engagement(data_dir, engagement_id)` 校验存在/合法（不存在 → `IndexReviewError("not_found", ...)`，不建目录）；`engagement_id` 来自可信调用者/校验安全 id；
     * 写 `<data_dir>/fde/engagements/<eid>/index-reviews/<review_id>.json`（原子写 temp+replace，utf-8、稳定 JSON；同 id 同内容幂等可覆盖；不得覆盖另一个 id）；
     * 若 `ac_ids` 非空：校验都是非空字符串且去重保序；用 `fde_store.save_evidence(data_dir, Evidence(evidence_id=f"ev_{review_id}" 或等价安全 id, engagement_id=eid, ac_ids=tuple, kind="index_review", ref=f"index-reviews/{review_id}.json", sha256=<报告文件字节或 canonical JSON 的 sha256>))`；默认 visibility internal（不要自动 client！）；若同 ev id 已存在可按同内容幂等或报错明确，测试固定；返回 `{"report_path": str(相对或绝对), "review_id", "input_sha256", "evidence_id" or "", "saved": True}`；
     * `ac_ids` 为空则不创建 Evidence（仅保存报告）；不修改 ARD/其他文件；不写审计（本模块不接 Portal 审计）；不自动发布。
   - 可选 `report_sha256` 字段/返回值写清；不把文件内容或 SQL 执行。
5. 导出清晰 API：`IndexReviewError`, `load_review_input`, `build_review`, `save_review`（+ __all__）。

### B. 新 CLI `scripts/fde_index_review.py`

6. argparse 子命令 `review`：
   `python scripts/fde_index_review.py review --input <input.json> [--data-dir <dir> --engagement <eid> [--ac <AC-1> ...]] [--json]`
   - 无 `--data-dir` 时只读加载+build 并输出报告（不落盘）；给了 `--data-dir` 必须同时给 `--engagement` 否则用法错误非0；
   - 给了 `--data-dir/--engagement` 调 `save_review`（`--ac` 可重复，默认空）；`--json` 输出机器可读 JSON（报告或含保存结果），非 `--json` 输出简短中文摘要（建议条数/跳过条数/来源/evidence_level/是否存证；不打印敏感内容）；
   - 坏文件/坏输入/未知 engagement → stderr 简短错误、exit 非 0、**无 traceback**；不联网/不连 DB/不执行 SQL。
   - `--help` 清楚说明只读/合成/不执行 DDL。

### C. 合成 fixture `tests/fixtures/fde/index_advisor/synthetic_review_input.json`

7. 一个新的共享 schema + 8～12 条查询的合成输入（全部 `"source":"synthetic"`，SQL/表名/数据均为合成，不真实客户）。至少包含：
   - 多条 SELECT 查询命中同一建议（验证聚合 occurrences≥2、evidence_query_ids 去重保序）；
   - 两条不同表/不同列建议；
   - 小表/低选择性/已有覆盖索引/无谓词列的 skip；
   - 一条 `statement_type:"update"` 或 DDL 查询带 Seq Scan → rejected_readonly，不产生建议；
   - 一条没有 Seq Scan 或未知表的查询 → no_action/skip；
   - 可选 order_columns 候选列顺序；
   - fixture 合法可被 `build_review` 通过，报告 `evidence_level=="synthetic_only"`、`l3_acceptance false`。

### D. 测试 `tests/unit/test_fde_index_review.py`

8. 覆盖：
   - 输入加载/校验：坏 JSON、非对象、坏 format_version/source、空/非 list queries、重复 query_id、缺 statement_type/plan、坏 tables、坏 sql、超 1000 条、合法 fixture 通过；读取不写盘、不执行输入任何命令；
   - 聚合：同一索引多 query 聚合 counts/query_ids 顺序；首次出现顺序；rows 口径；skips/rejected_readonly 汇总正确；`no_database_connection`, `database_connections=0`, `ddl_executed=false`, `sql_executed=false`, `not_a_dba_decision=true`；报告不含 `CREATE INDEX`/DDL 执行文本；deterministic review_id（重复 build 相等，改输入变化）；source 变体 evidence_level 不冒充 L3；
   - 持久化：seed Engagement e1；`save_review` 写 `index-reviews/<review_id>.json` 可读且 sha/内容一致；无 ac_ids 不建 Evidence；有 ac_ids 建 Evidence kind=`index_review`、ref、sha256、默认 visibility internal、ac_ids 正确，且不修改已有 ARD/其他证据；未知 engagement → not_found 且不建目录；坏 ac_ids 拒绝；
   - CLI：`main(["review","--input",fixture,"--json"])` exit0 输出可解析 JSON；带临时 data_dir/engagement/ac 保存成功；坏输入/缺 engagement 配套 exit 非0 无 traceback；`--help`；不联网/DB/子进程（静态检查模块/脚本无 sqlite3/psycopg/urllib/requests/socket/subprocess 等，标准库允许 json/hashlib/argparse/dataclasses/pathlib/copy）。
   - 回归：`tests/unit/test_fde_index_experiment.py` 仍全绿。

### E. 文档更新 `docs/fde-index-advisor-experiment.md`

9. 增补一节（保持之前合成限制，不重写整篇、不夸大）：文件导入 JSON schema、`scripts/fde_index_review.py review` 运行方法、报告字段（evidence_query_ids/draft_only/未执行）、AC Evidence 存证路径与 `visibility=internal`、与旧 `fde_index_experiment.py` 评估的区别；再次声明本闭环仍是合成基准/无 DB/无 DDL/L3=false。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新最小闭环测试 + 旧实验回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_index_review.py tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider` | 全绿 |
| 2 | CLI 合成输入真跑（不写盘） | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\fde_index_review.py review --input tests\fixtures\fde\index_advisor\synthetic_review_input.json --json` | exit 0；JSON 含 `evidence_level=synthetic_only`、`l3_acceptance=false`、`ddl_executed=false`、`database_connections=0`、`recommendation_count>0` |
| 3 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `index_advisor.py` 既有规则/旧实验 fixture；不改业务 API/前端/Portal/审批；不连 DB、不执行 SQL/DDL、不产生可执行 DDL 文本；不把 evidence 设为 client/不自动发布；不修改 ARD/packet/approval。
- 不把合成结果标成 L3/DBA/真实效果；不隐藏负例；不伪造数据；不写 raw token/OTP/key。

## 5. 回滚

删除新增模块/脚本/fixture/测试与回执，回退文档到 `50d6423`；无生产数据/旧功能影响。

## 6. 回执要求

写 `.handoff/outbox/RESULT-092.md`：探针/基线、新增文件+关键规则/聚合/存证口径、§3 命令真实完整输出（CLI 摘要核心字段）、新测试与修复前会红理由、合成限制/遗留项（真实 L3/DBA 未做）、下次第一件事。禁止写 raw token/OTP/key。
