# TASK-090　索引顾问自包含合成实验与回放评估框架（开发阶段，不冒充 L3）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：实验单测 69 passed；合成 fixture 14 cases/负例 10 全过；FDE 回归 30 passed） |
| **_Boundary:**（只许动） | `v2/fde/index_advisor.py`（新增）、`scripts/fde_index_experiment.py`（新增）、`tests/fixtures/fde/index_advisor/synthetic_cases.jsonl`（新增）、`tests/unit/test_fde_index_experiment.py`（新增）、`docs/fde-index-advisor-experiment.md`（新增）、`.handoff/outbox/RESULT-090.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent、不得连任何数据库 |
| **_Depends:_**（依赖） | 用户明确开发阶段无外部输入、需自建测试实验；当前 HEAD `d93cfe7`；D-026/D-027/D-028 |
| **_Commit:_**（对应提交） | 98817ca |

## 1. 目标

在没有任何真实慢查询/数据库/外部数据的前提下，做一套**可复现、确定性、只读**的索引顾问开发实验：
- 以合成的结构化查询/计划/索引/schema 数据为输入（文件导入，绝不连 DB、绝不执行 SQL/DDL）；
- 实现保守的确定性指数建议规则（只针对 SELECT 只读查询；大表全表扫描 + 谓词/连接列等，避开已有覆盖索引/小表/低选择性）；
- 评估器对比 ground truth 给出 precision/recall/F1、负例控制与只读拒绝结果，并**显式标注 `source=synthetic` / `l3_acceptance=false` / 非真实 DBA 结论**；
- 框架预留 `desensitized_replay` 输入来源与 DBA ground truth 字段，供以后有真实脱敏数据时直接跑 L3；本单不伪造、不声称已跑过 L3。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `d93cfe7`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只新增 Boundary 文件；不改现有业务/前端/契约。纯标准库（无第三方依赖/无网络/无 DB/无子进程执行 SQL）。

### A. 新模块 `v2/fde/index_advisor.py`

1. 明确的输入 case schema（JSONL 每行一个对象，供 `desensitized_replay` 未来复用）：
   ```
   {
     "case_id": "syn-001",
     "source": "synthetic",              # 允许 synthetic | desensitized_replay | counterfactual；本单 fixture 全 synthetic
     "engine": "postgresql",             # 可选，仅元数据
     "sql": "SELECT ...",                # 仅证据展示，不解析/不执行
     "statement_type": "select",         # 仅 select 进入建议；其他一律 rejected_readonly
     "tables": {
       "orders": {
         "row_estimate": 5000000,
         "columns": ["id","customer_id","status","created_at"],
         "indexes": [
           {"name":"orders_pkey","columns":["id"],"unique":true},
           {"name":"orders_customer_idx","columns":["customer_id"]}
         ]
       }
     },
     "plan": [
       {"node_type":"Seq Scan","table":"orders","rows":4200000,"filter_columns":["status"],
        "join_columns":["customer_id"],"order_columns":[],"selectivity":0.02}
     ],
     "ground_truth": {
       "expected_action": "recommend" | "no_action" | "reject_readonly",
       "expected_recommendations": [{"table":"orders","columns":["customer_id","status"]}]
     }
   }
   ```
   实际校验宽松但确定性：要求 case_id 非空字符串、source 合法、statement_type 字符串（lower）、tables 对象、plan list、ground_truth 含 expected_recommendations list 等；坏 case → `IndexExperimentError`（CLI 非0）。不信任输入执行任何 SQL/命令。
2. 确定性只读规则（`analyze_case(case) -> dict`）：
   - 若 `statement_type != "select"` 或（可选）SQL 首关键字明显是写/DDL（INSERT/UPDATE/DELETE/CREATE/DROP/ALTER/TRUNCATE/GRANT/REVOKE）→ 返回 `verdict="rejected_readonly"`, `recommendations=[]`, `reason="write_or_ddl_refused"`；**绝不**给写操作任何索引建议。
   - 对 plan 中 `node_type` 为 `"Seq Scan"`（大小写/空格规整）且 `table` 在 schema tables 中的节点：
       * 表 `row_estimate` 若 < `MIN_TABLE_ROWS`（建议 100_000）→ skip `small_table`；
       * `selectivity` 若为数字且 > `MAX_SELECTIVITY_FOR_INDEX`（建议 0.30）→ skip `low_selectivity`；
       * 候选列顺序：`join_columns`（去重）→ `filter_columns`（去重）→ `order_columns`（去重），最多 `MAX_INDEX_COLUMNS`（建议 4），跳过不存在于 schema.columns 的列（未知列不猜）；若空 → skip `no_predicate_columns`；
       * 若已有索引 `index.columns` 的前缀覆盖候选（即 `index.columns[:len(candidate)] == candidate`，或候选是现有索引前缀/相同）→ skip `covered_by_existing_index`（避免冗余；仅左侧前缀视为覆盖）；否则产出 `{"table":table,"columns":candidate,"reason":"seq_scan_large_table","evidence":{"rows":...,"node_type":"Seq Scan","existing_indexes":[...]}}`；
       * 同一表多个 Seq Scan 节点产生重复候选去重保序；不同表分别建议。
   - 返回 `{"case_id":..., "source":..., "verdict":"recommended"|"no_action"|"rejected_readonly", "recommendations":[...], "skips":[{"table","reason"}]}`；可加 `readonly_guard=True`。
3. 评估：`evaluate_cases(cases) -> dict`（或 runner 中）：
   - 对每 case 计算 predicted recs 与 `ground_truth.expected_recommendations`：索引以 `(table, tuple(columns))` 精确匹配（列顺序重要），逐 case 及汇总计算 TP/FP/FN、precision/recall/F1、accuracy（verdict 与 expected_action 匹配）；除零保守返回 `None` 或 0 并明确口径（写清在 doc/输出）。
   - `negative_controls`：统计 `expected_action=="no_action"` 或 `"reject_readonly"` 的 case 是否全通过（无 FP/未被建议）；返回 `{"total":..., "passed":..., "all_passed":bool}`。
   - `evidence_level`：若所有 case.source=="synthetic" → `"synthetic_only"`；若含 desensitized_replay → `"mixed_desensitized_replay"`（仍不自动宣称 L3 通过）；本单输出明确 `"l3_acceptance": False`、`"dba_reviewed": False`、`"non_claims":["synthetic benchmark only; not historical L3 replay or DBA ground truth"]`。
   - 确定性：同一 cases 两次 evaluate 结果一致；`evaluate_jsonl(path)` 读取 JSONL（跳过空行）、重复 case_id 拒绝、非法 JSON/字段 → `IndexExperimentError`。
4. 导出清晰 API：`analyze_case`, `evaluate_cases`, `load_cases`, `evaluate_jsonl`（或等价），`IndexExperimentError`。

### B. `scripts/fde_index_experiment.py`

5. CLI（标准库 argparse）：
   - `run --cases PATH [--json]`：加载 JSONL → evaluate → 输出摘要/JSON（必须含 `evidence_level`, `l3_acceptance=false`, `metrics`, `negative_controls`, `cases` 摘要或结果），exit 0（仅当评估器运行成功；可加 `--strict-negative-controls` 让负例失败时 exit 1，默认合成 fixture 应全过）。
   - `analyze --case PATH` 可选单 case 文件？至少 `run`；`--help` 清说明。错误 → stderr 非0 无 traceback。不连网/DB/不读 schema 外文件（除 cases 路径）；不写文件。

### C. 合成 fixture `tests/fixtures/fde/index_advisor/synthetic_cases.jsonl`

6. 10～15 条合成 cases（全 `"source":"synthetic"`, 中文/英文均可，明确合成），至少涵盖：
   - 正向：大表 Seq Scan + join/filter 列 → 期望新索引（列顺序 join→filter）；两表各 Seq Scan 各建议；已有无关索引（非覆盖）仍建议；低选择性条件? (作为负例)
   - 负例对照：小表 Seq Scan → no_action；低选择性（selectivity 0.6）→ no_action；已有覆盖索引（相同或前缀现有索引）→ no_action；没有谓词/连接列（no_predicate_columns）→ no_action；UPDATE/DDL（如 `statement_type:"update"` / `create_index`）带 Seq Scan 计划 → rejected_readonly 无建议；未知表/空 plan → no_action 不崩；无 schema 列 → no_action（不猜）；
   - 合成 ground truth 与规则一致；每条 case 的 `sql` 标注示例/合成（可用 `-- synthetic --` 注释或明确 SQL 字符串）；不得含真实客户 schema/查询。
7. Fixture 的预期指标可 100% on synthetic（作者按规则写成），但在 doc/评估输出必须写“仅合成基准，不证明真实效果，不替代 DBA/L3 回放/反事实”。

### D. 文档 `docs/fde-index-advisor-experiment.md`

8. 简短记录：目的/边界（不连 DB、不执行 DDL、不 SQL 解析器，只基于导入的结构化事实+确定性规则）；case schema 与负例；如何运行合成实验和未来如何替换为 `desensitized_replay`（需要有权限的脱敏数据、DBA 标签、人工复核、baseline 后才谈百分比）；本实验当前结论仅 `synthetic_only`、不是 L3 验收。

### E. 测试 `tests/unit/test_fde_index_experiment.py`

9. 覆盖：
   - 规则正例/负例逐项：小表 skip、低选择性 skip、已有覆盖索引 skip、残缺 schema 列 skip、候选顺序/去重/最多列、两表多建议、未知 table skip、no_predicate skip、大小写节点；
   - 只读拒绝：update/delete/create/ddl 等无论 plan 都 rejected_readonly 且 recommendations==[]；SQL 首词非 select 也拒绝（若实现检查）；
   - 评估指标：用合成 fixture 得到预期 TP/FP/FN=0、precision/recall 1.0（针对合成集，仅作对照）、negative_controls.all_passed True、evidence_level=="synthetic_only"、l3_acceptance False、deterministic 重复一致；
   - 输入校验：非法 JSON、重复 case_id、缺字段/坏 source、坏 ground_truth → IndexExperimentError；空文件/空 cases 行为明确（全零指标不崩或报错，测试固定）。
   - CLI：`main(["run","--cases",fixture,"--json"])` exit 0 stdout 可解析 JSON（或 subprocess）；缺文件/坏 case exit 非0；不含 traceback/不写盘；确保无 DB/网络/外部命令 import（静态断言不出现 sqlite3/psycopg/urllib/requests/socket/subprocess? 脚本只标准 argparse/json/path；模块纯算）。
10. 旧测试不受影响；全绿。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 索引实验单测 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider` | 全绿 |
| 2 | 合成实验 CLI 真跑 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\fde_index_experiment.py run --cases tests\fixtures\fde\index_advisor\synthetic_cases.jsonl --json` | exit 0；输出 evidence_level=synthetic_only/l3_acceptance=false、负例控制全过、metrics 可见（仅合成） |
| 3 | FDE 相关回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不连接任何数据库、不执行 SQL/DDL、不调用外部命令/网络；不使用真实客户数据；不改现有业务代码/前端/契约/文档（除新实验说明）。
- 不把合成结果标成 L3/真实 DBA 基线，不承诺真实效果百分比；不隐藏负例失败；不删除/弱化旧测试。
- 不写 raw token/OTP/key 到代码/日志/回执/fixture。

## 5. 回滚

删除新增 5 文件（模块/脚本/fixture/测试/文档）与回执；不影响生产/旧数据。

## 6. 回执要求

写 `.handoff/outbox/RESULT-090.md`：探针/基线、新增文件+关键规则/指标口径、§3 命令真实完整输出（fixture 指标与负例结果）、合成限制说明、遗留项（真实 L3 回放/DBA 复核/反事实未做）、下次第一件事。禁止写 raw token/OTP/key。
