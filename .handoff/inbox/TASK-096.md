# TASK-096　索引顾问目录包导入（meta.json + tables.json + queries.jsonl）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：索引闭环+实验 246 passed；FDE 回归 44 passed；目录包 CLI exit 0） |
| **_Boundary:**（只许动） | `v2/fde/index_review.py`、`scripts/fde_index_review.py`、`tests/fixtures/fde/index_advisor/synthetic_bundle/`（新增：`meta.json`、`tables.json`、`queries.jsonl`）、`tests/unit/test_fde_index_review.py`、`docs/fde-index-advisor-experiment.md`、`.handoff/outbox/RESULT-096.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得连任何数据库 |
| **_Depends:_**（依赖） | 当前 HEAD `36ad22b`；TASK-092 最小闭环已验收 |
| **_Commit:_**（对应提交） | 3348f3d |

## 1. 目标

扩展 TASK-092 的只读索引顾问输入：除现有单文件 JSON bundle 外，**`load_review_input(path)` 也支持目录包**（`meta.json` + `tables.json` + `queries.jsonl`），方便把 schema/索引与慢查询/计划分开维护、逐行追加合成查询；保持完全离线（不连 DB/不执行 SQL/DDL）、`synthetic_only`/`l3_acceptance=false` 语义不变。
目录包要求：`meta.json`（format_version=1、source、可选 engine）、`tables.json`（表 schema 对象）、`queries.jsonl`（每行一条 query；跳过空行；坏行报行号；最多 1000 条）；组装后与等价单 JSON bundle 走同一校验/构建，**同一内容得到同一 `input_sha256`/`review_id`**。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `36ad22b`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改 `index_advisor.py` 规则、旧实验 runner/fixture、API/Portal/前端/旧测试；纯标准库。

### A. `v2/fde/index_review.py`

1. 保留现有 `load_review_input(path)` 对单 JSON 文件的行为/错误消息尽量兼容；新增：`path` 为目录时按以下后缀读取**固定文件名**（不读取 meta 中给出的任意路径、不跟随 `$ref`）：
   - `meta.json`：必须存在且为 JSON 对象；`format_version == 1`；`source` 合法；可选 `engine` str（缺省 `""`；非 str 拒）；未知字段可忽略/或拒绝但测试固定；
   - `tables.json`：必须存在且为 JSON 对象（直接是表名→表定义映射，与 bundle 的 `tables` 相同；不接受包裹 list 等）；表定义校验沿用现有；
   - `queries.jsonl`：必须存在，UTF-8；每行 strip 后空行跳过；每行必须是 JSON 对象、以 `\n` 分行（`splitlines()` 即可）；坏 JSON → `IndexReviewError`/清晰 `invalid_input` 带行号（不吐整行敏感内容），重复 `query_id`、缺失/空 `query_id` 等由现有校验报错；总查询数 0 或 >1000 → 拒；
   - 缺任一必需文件/不是文件/读取失败 → `IndexReviewError("invalid_input", ...)`（不抛 FileNotFoundError 裸异常、不创建任何目录/文件）；目录不存在/普通文件按原来文件路径处理（不存在清晰 error）；
   - 文件大小保护可选：建议对每个文件有合理最大字节（如 20MB）并清晰拒绝；不跟随 symlink 到目录外（若实现复杂，至少固定读取上述三个直接子路径）；不读取目录中其他文件；只读不写；
   - 组装 dict：`{"format_version":1,"source":meta["source"],"engine":meta.get("engine",""),"tables":tables,"queries":queries}`，然后调用与单文件相同的 `_validate_input`（或等价）；返回组装后的 dict。等价单 JSON bundle 的 input_sha/review_id 必须相同（因 canonical 算法不变）。
2. 现有 `build_review`/`save_review` 不变；CLI 只需更新 `--input` 帮助文字为“单 JSON bundle 或目录包（meta.json+tables.json+queries.jsonl）”，其它行为不变（`review --input <dir> --json` 应工作，包括可选 `--data-dir/--engagement/--ac` 保存）。
3. 错误处理：目录包坏输入（缺 meta/缺 tables/缺 queries/坏 JSONL 行/format_version 非1/坏 source/0 queries/重复 query_id）均 exit 非0 无 traceback；错误消息不含巨大原文/敏感内容。

### B. 新合成目录包 fixture `tests/fixtures/fde/index_advisor/synthetic_bundle/`

4. 三个文件，全部合成数据：
   - `meta.json`: `{"format_version":1,"source":"synthetic","engine":"postgresql"}`
   - `tables.json`: 3～5 张 `syn_*` 合成表（可参考 synthetic_review_input.json 的 schema；字段名/类型完全合成、不含真实客户）；
   - `queries.jsonl`: 6～10 行合法 query（每行 JSON 对象；至少包含同一索引多次命中聚合、小表/覆盖索引等 skip、UPDATE 只读拒绝、非 Seq Scan no_action；可含一行空行验证跳过；所有 `sql` 为合成示例且不被执行）。
   fixture 可被 `load_review_input` + `build_review` 通过；报告 `evidence_level="synthetic_only"`, `l3_acceptance=false`, `ddl_executed=false`, `database_connections=0`、有建议且无 DB。

### C. 测试 `tests/unit/test_fde_index_review.py` 增补

5. 覆盖（不删/弱化旧断言）：
   - 目录 fixture：`load_review_input(dir)` 加载成功，结构字段等于把同内容合为单 bundle 读取的结果（source/engine/tables/queries）；`build_review` 对两者得到相同 `input_sha256` 和 `review_id` 及报告（canonical 一致）；
   - 目录读取确定性/只读：调用前后目录文件集合/字节不变；不读取无关文件/不创建 lock/缓存/输出（放一个无关文件确认不影响结果也可调用前后不变）；
   - 错误：目录缺 meta/tables/queries；meta 坏 JSON/非对象/format_version!=1/坏 source/非 str engine；tables 坏 JSON/非对象；queries 坏 JSON 行（错误带行号但不漏整行原文）、非对象行、重复 query_id、空/缺 query_id、空查询（全空行/0 条）、>1000 条（可生成/限制或 monkeypatch 常量）；缺目录/不存在路径；错误类型清晰、均 IndexReviewError 不抛裸异常；
   - 现有单文件 `load_review_input`/`build_review`/`save_review`/CLI 行为回归；CLI `--input <fixture_dir> --json` exit0 报告含 synthetic_only/l3=false/no DB/DDL、recommendation_count>0；带临时 data_dir/engagement/ac 保存同样工作；坏目录 CLI exit 非0 无 traceback；`--help` 提及目录包；
   - 静态无 DB/网络/subprocess/DDL 执行检查保留；`build_review` 不含可执行 DDL 文本。
6. 旧 `tests/unit/test_fde_index_experiment.py` 全绿；旧 110 条 `test_fde_index_review.py` 不删弱。

### D. 文档更新 `docs/fde-index-advisor-experiment.md`

7. 在 §10 最小闭环文档内/后追加一小节（保持原合成/无 DB/无 DDL 限制说明，不重写整篇、不夸大）：目录包布局、`meta.json`/`tables.json`/`queries.jsonl` 约束、与单 JSON bundle 等价性、CLI 示例 `review --input <dir> --json`、错误行号/只读说明；再次说明仍合成基准、非 L3/DBA。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 索引最小闭环测试 + 旧实验回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_index_review.py tests/unit/test_fde_index_experiment.py -q -p no:cacheprovider` | 全绿 |
| 2 | CLI 目录包真跑（不写盘） | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' scripts\fde_index_review.py review --input tests\fixtures\fde\index_advisor\synthetic_bundle --json` | exit 0；JSON `evidence_level=synthetic_only`、`l3_acceptance=false`、`database_connections=0`、`ddl_executed=false`、`recommendation_count>0` |
| 3 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `index_advisor.py` 规则/旧实验 fixture；不改 API/Portal/前端/审批；不连 DB、不执行 SQL/DDL、不输出可执行 DDL 文本；不把合成结果标成 L3/DBA/真实效果；不把输入写成可被误读为真实客户数据；不写 raw token/OTP/key；不写任何持久化文件（仅显式 CLI save 测试用临时目录）。

## 5. 回滚

回退 Boundary 到 `36ad22b` 并删除新目录包 fixture/测试/回执；无现有行为影响（单文件 JSON 兼容）。

## 6. 回执要求

写 `.handoff/outbox/RESULT-096.md`：探针/基线、改动文件+关键导入/校验/等价性 diff、§3 真实完整输出、新测试与修复前会红理由、合成限制/遗留（真实 L3/DBA 未做）、下次第一件事。禁止写 raw token/OTP/key。
