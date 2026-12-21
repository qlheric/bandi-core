# FDE L3/DBA 回放入场包校验与导入（TASK-108）

> 状态：**本地回放入场包校验/导入器与合成测试已交付；未接真实 L3 数据、未做真实 DBA 复核、未连接任何数据库、未执行 SQL/DDL/反事实**。
> 口径不变：`l3_acceptance` **恒为 `false`**；`validated=true` / `dba_reviewed=true` 只表示入场包完整性与 manifest 声明通过 schema 校验，
> **不是 L3 通过**。仍需独立 DBA/人复核评估报告后才可能升级 L3 口径。
> 开发阶段若需真实 PostgreSQL 计划驱动的 synthetic 基准，见 `scripts/fde_sim_pg.py` 与 `docs/fde-simulated-postgres-replay.md`（`source=synthetic`、`l3_acceptance=false`，非真实 L3、无独立 DBA 复核）；本 `l3_replay` 仅等待将来经授权的真实脱敏回放包与独立 DBA 复核。

## 1. 定位与边界（D-027 / D-031）

- **D-027 file-first（v0.1 文件导入）**：本单只做「本地脱敏回放包」的文件导入/校验/规则评估，不接只读数据库、不执行 SQL/DDL/反事实。
- **D-031 file-first**：回放包是本地目录 + 固定文件（`meta.json`、`tables.json`、`queries.jsonl`、`ground_truth.jsonl`、`manifest.json`），
  是唯一真相源；不引入数据库/隐式状态。
- **纯标准库、只读**：校验与导入不写盘、不修改输入文件、不联网、不调用子进程、不读包内其它文件、不跟随符号链接。
- **不自称 L3 通过**：本单所有输出 `l3_acceptance` 恒为 `false`，`l3_acceptance_note` 固定为：
  `入场包完整性与声明已校验；仍需独立 DBA/人复核评估报告后才可升级 L3 口径`。

## 2. 回放包目录结构

```
<package_dir>/
  manifest.json        # 来源 / 时间窗 / owner / 脱敏与 DBA 复核声明 / 四个数据文件 sha256+bytes
  meta.json            # {"format_version":1,"source":"desensitized_replay","engine":"postgresql"}
  tables.json          # 与 index_review 相同（表 schema / row_estimate / indexes）
  queries.jsonl        # 与 index_review 相同（每行一个 query；query_id 唯一；最多 1000 条）
  ground_truth.jsonl   # 每行一条独立 DBA 标注（与 queries.jsonl 精确一一对应）
```

读取规则（实现固定）：

- **固定文件名**：只读取上述五个直接子文件，不使用 manifest 中任何路径字段，不读取目录内其它文件（无关文件/坏 JSON 文件不读）。
- **拒绝符号链接**：五个文件都必须是常规文件且 `is_symlink()` 为假（即使指向包内也拒绝）；解析后的路径必须仍在包目录内（parent 必须等于包目录解析路径）。
- **大小上限**：单个文件（含 `manifest.json`）≤ `20MB`（`MAX_REPLAY_FILE_BYTES = 20 * 1024 * 1024`）。
- **meta.json**：复用 `v2.fde.index_review.load_review_input(package_dir)` 校验（`format_version==1`、只允许 `format_version/source/engine` 三个键、`engine` 为字符串或可缺省为空串）；
  额外要求 `meta.source == "desensitized_replay"`——`synthetic` / `counterfactual` / 缺失一律拒绝（不能拿合成包冒充 L3 回放包）。
- **tables.json / queries.jsonl**：复用 `index_review` 的校验（表结构、query 非空、`statement_type`、`plan`、重复 `query_id`、上限等）。

## 3. manifest.json schema

```json
{
  "format_version": 1,
  "package_id": "l3-pkg-001",
  "source_kind": "desensitized_replay",
  "source_system": "客户/系统/数据集说明（非空 str）",
  "window": {
    "start": "2026-01-01T00:00:00+00:00",
    "end": "2026-02-01T00:00:00+00:00"
  },
  "owner": "数据 owner（非空 str）",
  "anonymization": {
    "method": "脱敏方法（非空 str）",
    "reviewed_by": "脱敏复核人（非空 str）",
    "reviewed_at": "ISO 日期时间"
  },
  "dba_review": {
    "reviewer": "DBA 复核人（非空 str）",
    "role": "DBA 角色（非空 str）",
    "reviewed_at": "ISO 日期时间",
    "decision": "approved"
  },
  "contains_raw_customer_data": false,
  "files": {
    "meta.json": {"sha256": "<64 位小写 hex>", "bytes": 0},
    "tables.json": {"sha256": "<64 位小写 hex>", "bytes": 0},
    "queries.jsonl": {"sha256": "<64 位小写 hex>", "bytes": 0},
    "ground_truth.jsonl": {"sha256": "<64 位小写 hex>", "bytes": 0}
  }
}
```

校验规则（`validate_manifest`，非法 → `ReplayPackageError("invalid", ...)`，消息带 `manifest.<字段路径>`，不回显字段值）：

| 字段 | 规则 |
|---|---|
| `format_version` | 必须是整数 `1`（`bool` 不算） |
| `package_id` / `source_system` / `owner` | 必须是非空字符串（strip 后非空） |
| `source_kind` | 必须严格等于 `"desensitized_replay"` |
| `window.start` / `window.end` | 非空字符串且可被 `datetime.fromisoformat` 解析；两端时区状态必须一致（同为 aware 或同为 naive）；`end > start` |
| `anonymization.method` / `reviewed_by` | 非空字符串 |
| `anonymization.reviewed_at` | 可解析 ISO 日期时间 |
| `dba_review.reviewer` / `role` | 非空字符串 |
| `dba_review.reviewed_at` | 可解析 ISO 日期时间 |
| `dba_review.decision` | 必须严格等于 `"approved"` |
| `contains_raw_customer_data` | 必须显式为 `false`（缺省/`true`/`0`/字符串 `"false"` 皆拒绝） |
| `files` | 必须是对象，且**恰好**包含四个固定数据文件键（缺键拒绝、额外文件键拒绝，strict） |
| `files[name].sha256` | 64 位小写十六进制字符串 |
| `files[name].bytes` | 非负整数（`bool` 不算） |
| 未知顶层字段 | 忽略（允许未来扩展）；`files` 内额外文件键拒绝 |

`files` 的哈希/字节数校验：实际读取四个数据文件的原始字节，按 UTF-8/原始字节计算 `sha256`（小写 hex）与 `len(bytes)`，
任何不一致或缺失/非普通文件/符号链接/超限 → `ReplayPackageError("integrity_error", ...)`。
`manifest_sha256` 为 `manifest.json` 原始字节的 sha256（小写 hex）。

## 4. ground_truth.jsonl schema

每行一个 JSON 对象（空行跳过），对应一条 query 的独立 DBA 标注：

```json
{"query_id":"q-001","expected_action":"recommend","expected_recommendations":[{"table":"orders","columns":["customer_id","status"]}]}
```

规则（非法 → `ReplayPackageError("invalid", ...)`，消息带行号/字段路径，不回显整行内容）：

- `query_id`：非空字符串；在 `ground_truth.jsonl` 内不可重复；必须与 `queries.jsonl` 的 `query_id` **精确一一对应**（无缺、无多）。
- `expected_action`：必须 ∈ `{"recommend", "no_action", "reject_readonly"}`。
- `expected_recommendations`：必须是 list，每项必须是对象：
  - `table`：非空字符串；
  - `columns`：非空 list，每个元素是非空字符串（元素顺序敏感，参与匹配）。
- 动作一致性：
  - `recommend` 时 `expected_recommendations` **必须非空**；
  - `no_action` / `reject_readonly` 时 `expected_recommendations` **必须为空 list**。
- 坏 JSON 行、非对象行、非 UTF-8 内容、空文件（缺少 query 标注）均拒绝；错误只报行号/列号，不吐行内容。
- 行/推荐项中的未知字段不参与评估（忽略）；评估只使用 `expected_action` 与 `expected_recommendations`。

## 5. 校验与评估流程

`load_replay_package(package_dir)` 的顺序：

1. `package_dir` 必须存在且为目录（解析符号链接后的真实目录）；
2. 读取 `manifest.json`（常规文件、非 symlink、限长）→ JSON 对象 → `validate_manifest`；
3. 读取四个数据文件（常规文件、非 symlink、路径不逃逸、限长），核对 `bytes` 与 `sha256`；
4. 复用 `index_review.load_review_input(package_dir)` 校验 `meta.json`/`tables.json`/`queries.jsonl`；额外检查 `meta.source == "desensitized_replay"`；
5. 读取并校验 `ground_truth.jsonl`，检查与 queries 的一一对应；
6. 构造 `cases`：每个 query 合并 `tables`/`plan`/`sql`/`statement_type` 与对应 `ground_truth`，`case_id = query_id`，`source = "desensitized_replay"`；
7. 调用 `index_advisor.evaluate_cases(cases)`，**只取** `metrics` 与 `negative_controls`（不使用其 `non_claims` / `l3_acceptance` 等字段）。

`evaluate_replay_package(package_dir)` 输出（必调 `load_replay_package` 校验）：

```json
{
  "format_version": 1,
  "package_id": "l3-pkg-001",
  "validated": true,
  "source": "desensitized_replay",
  "dba_reviewed": true,
  "dba_review": {"reviewer": "...", "role": "...", "reviewed_at": "...", "decision": "approved"},
  "contains_raw_customer_data": false,
  "l3_acceptance": false,
  "l3_acceptance_note": "入场包完整性与声明已校验；仍需独立 DBA/人复核评估报告后才可升级 L3 口径",
  "metrics": {"total_cases": 5, "tp": 2, "fp": 0, "fn": 0, "precision": 1.0, "recall": 1.0, "f1": 1.0, "verdict_matches": 5, "accuracy": 1.0, "ratio_rule": "..."},
  "negative_controls": {"total": 3, "passed": 3, "all_passed": true, "failed_case_ids": []},
  "case_count": 5,
  "manifest_sha256": "<64 位小写 hex>",
  "files": {"meta.json": {"sha256": "...", "bytes": 0}, "...": {}}
}
```

- `dba_reviewed=true` **仅**表示 `manifest.dba_review` 声明通过 schema（`decision=="approved"`），不代表独立复核已完成；
- `l3_acceptance` 恒为 `false`（manifest 里的任何额外字段都不能改写它；即使 manifest 声称 `l3_acceptance: true` 也忽略）。

`validate_replay_package(package_dir)` 返回摘要（坏包直接抛错，不返回 invalid 摘要）：

```json
{
  "validated": true,
  "package_id": "l3-pkg-001",
  "dba_reviewed": true,
  "contains_raw_customer_data": false,
  "file_count": 4,
  "query_count": 5,
  "ground_truth_count": 5,
  "errors": []
}
```

- `file_count` = 通过校验的四个数据文件数（`manifest.json` 单独校验）；`query_count` = queries 条数；`ground_truth_count` = 标注条数。

### 错误码与安全消息

| code | 适用 |
|---|---|
| `invalid` | package_dir 缺失/非目录；`manifest.json` 缺失/symlink/非普通文件/坏 JSON/结构或字段错；meta source 非 `desensitized_replay`；tables/queries 校验失败；ground_truth 格式/动作/覆盖/重复/非法推荐列；JSON 嵌套过深导致解析递归溢出 |
| `integrity_error` | 四个数据文件缺失、symlink、非普通文件、路径逃逸、超过大小上限、`bytes` 与 manifest 不一致、`sha256` 与 manifest 不一致 |

- 所有错误消息只含错误码、字段路径、行号/列号、计数与固定文件名；**不回显 manifest 字段值、ground truth 行内容、SQL 或文件正文**；
- 外部 `index_review` 错误消息经压缩/单行/限长（200 字符）后包装为 `ReplayPackageError("invalid")`。

## 6. 模块 API 与 CLI

### 6.1 模块 `v2/fde/l3_replay.py`

`__all__`：

- `ReplayPackageError(ValueError)`：`code` 为 `invalid` / `integrity_error`，`str(exc)` 为 `"<code>: <message>"`；
- `validate_manifest(manifest) -> dict`：校验 manifest，合法原样返回；
- `load_replay_package(package_dir) -> dict`：返回 `{manifest, manifest_sha256, files, input, ground_truth, cases, metrics, negative_controls}`（JSON 可序列化，只读）；
- `validate_replay_package(package_dir) -> dict`：校验摘要（坏包抛错）；
- `evaluate_replay_package(package_dir) -> dict`：入场校验 + 规则评估结果（`l3_acceptance` 恒 `false`）。

### 6.2 CLI `scripts/fde_l3_replay.py`

```powershell
Set-Location 'G:\Agentwork_v2'
# 入场校验摘要（JSON）
.\.venv\Scripts\python.exe scripts\fde_l3_replay.py validate --package <package_dir> --json
# 入场校验 + 规则评估（JSON）
.\.venv\Scripts\python.exe scripts\fde_l3_replay.py evaluate --package <package_dir> --json
# 中文短摘要（不打印 manifest/ground truth/SQL 正文）
.\.venv\Scripts\python.exe scripts\fde_l3_replay.py evaluate --package <package_dir>
```

- 成功 exit `0`；坏包/缺文件/结构/哈希/ground truth 问题 → stderr 简短错误（`错误：<code>: ...`）、exit `2`、无 traceback；
- `--help` 明示：本工具只做入场校验与规则评估，**不代表 L3 通过**（`l3_acceptance=false`）；
- 不写盘、不连 DB、不联网、不执行 SQL/DDL；摘要与 `--json` 输出不包含包原文。

## 7. 数据存放位置建议

- **开发阶段（合成/脱敏候选包）**：只放 **`G:\Agentwork_v2\var\fde-l3\<engagement-id>\<package-id>\`**。
  `var/` 已在 `.gitignore`（第 51 行），**绝不提交 Git、绝不外发**。
  本机脱敏包只是 **intake candidate**（入场候选），不入 Git；真实运行前需 **DBA / 数据 owner 授权**。
  开发阶段的模拟业务库基准见 `scripts/fde_sim_pg.py` / `docs/fde-simulated-postgres-replay.md`（`source=synthetic`，非真实 L3，不进入本回放入场包）。
- **正式客户/生产数据**：放在**客户受控存储**（如客户对象存储/受控文件服务器）：
  - 只读、脱敏导出；最小权限访问（按 engagement 隔离）；
  - 凭据/密钥不入库、不入仓、不写进 manifest/日志/回执；
  - 脱敏导出与 DBA 复核留痕（谁导出、何时、何方法、复核人与 `decision`）；
  - 回放包目录只做只读输入；不落盘拷贝、不修改原包。
- 本单仓库内**不添加**任何真实客户数据或真实数据样例；测试只用 `tmp_path` 内的合成包。

## 8. 为什么 `l3_acceptance` 恒为 `false`

- `manifest.json`（脱敏复核、DBA 复核 `decision=approved`、不包含原始客户数据声明）是**自声明**：
  工具能校验字段是否齐全、格式是否正确、哈希是否一致，但**不能证明**声明内容真实；
- 因此 `validated=true` / `dba_reviewed=true` 只代表「入场包完整性 + manifest 声明 schema 校验通过」；
- 评估产出的 `metrics` / `negative_controls` 仍是**规则输出**，需要独立 DBA/人复核评估报告（含 baseline 对比、反例/负例复核、数据授权确认）后才可能升级 L3 口径；
- 在此之前任何输出/文档/报告都不得宣称 L3 通过或真实效果百分比。

## 9. 后续步骤

开发阶段可先用本地模拟 PostgreSQL 生成 synthetic bundle 验证链路（`scripts/fde_sim_pg.py`、`docs/fde-simulated-postgres-replay.md`），但 `source=synthetic` 不是 L3；下面仍是本 `l3_replay` 升级口径前的待办。

1. **真实数据/哈希/复核**：拿到经 DBA/owner 授权的脱敏历史回放数据后，按 §2–§4 落成包、计算四文件哈希/字节数、补齐 `manifest.json` 的脱敏与 DBA 复核声明；
2. **真实运行报告**：用 `evaluate --json` 产出完整评估结果，交独立 DBA/人复核（先有 baseline 对比，再谈 precision/recall/F1）；
3. **隔离 EXPLAIN 反事实**：在独立/隔离环境中做反事实分析（本单不执行、不连 DB）；
4. **升级口径**：独立复核报告与授权齐全后才讨论是否升级 L3 验收口径（当前 `l3_acceptance` 仍为 `false`）。

## 10. 本单测试与验证

```powershell
Set-Location 'G:\Agentwork_v2'
# 1) 新 L3 入场测试
.\.venv\Scripts\python.exe -m pytest tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider
# 2) 索引/旧实验回归
.\.venv\Scripts\python.exe -m pytest tests/unit/test_fde_index_experiment.py tests/unit/test_fde_index_review.py tests/unit/test_fde_events.py tests/unit/test_fde_discovery.py tests/unit/test_fde_models.py -q -p no:cacheprovider
# 3) 边界与卫生
git status --porcelain -uall
```

测试覆盖（合成包，`tests/unit/test_fde_l3_replay.py`，162 条）：

- 正常包：`load`/`validate`/`evaluate`、`metrics`/`negative_controls` 与 `index_advisor.evaluate_cases` 一致、`case_count`、`l3_acceptance is False`、`dba_reviewed is True`、`manifest_sha256`、只读（目录快照前后一致）；
- 坏包：缺 manifest / 四个数据文件之一、symlink（manifest 与四个数据文件）、哈希/字节数不符、meta source `synthetic`/缺失、manifest `source_kind` 非 `desensitized_replay`、`contains_raw_customer_data` 为 true/缺失、window 非法/倒置/时区混用、DBA `decision` 非 approved/缺 reviewer/时间、脱敏方法缺失、ground_truth 缺/多/重复/未知动作/recommend 空/no_action 非空/推荐列非法、queries 重复/坏 JSON、tables 坏 schema、manifest 坏 JSON/未知 files extra、文件超限、JSON 深度嵌套（manifest/ground truth/queries/meta）统一收口为 `invalid` 不崩溃；
- CLI：`validate`/`evaluate` 合成包 exit 0 JSON 可解析、坏包 exit 2 无 traceback、`--help`、不写盘、不泄露 SQL/ground truth 哨兵；
- 静态：模块/脚本纯标准库，无 DB/网络/子进程/执行 SQL 调用；不修改 `index_review` / `index_advisor`。

## 11. 明确未做 / 禁区

- 未连接任何数据库、未执行 SQL/DDL/反事实、未联网、未装/调用其它 agent；
- 未读取/写入真实客户数据，未在仓库添加真实数据样例；
- 未提交 Git、未改 `settings.json`、未读/改 `review-receipts`；
- 未把自声明 manifest 当作 L3 通过；未做真实 L3 回放与真实 DBA 复核。
