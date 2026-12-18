# RESULT-108　对应 TASK-108

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-19（按 TASK-108 卡片日期） |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 |
|---|---|
| `v2/fde/l3_replay.py` | 新增：L3/DBA 回放入场包校验与导入器（纯标准库、只读；`ReplayPackageError` / `validate_manifest` / `load_replay_package` / `validate_replay_package` / `evaluate_replay_package`，`__all__` 共 5 项） |
| `scripts/fde_l3_replay.py` | 新增：CLI（`validate --package <dir> [--json]`、`evaluate --package <dir> [--json]`；坏包 stderr 简短错误、exit 2、无 traceback；`--help` 明示不代表 L3 通过） |
| `tests/unit/test_fde_l3_replay.py` | 新增：`tmp_path` 合成 desensitized 回放包测试，共 162 条（参数化展开后） |
| `docs/fde-l3-replay-intake.md` | 新增：D-027/D-031 file-first 入场包契约、manifest/ground_truth schema、哈希、DBA 复核、数据存放建议、`l3_acceptance` 恒 false 原因、后续步骤 |
| `.handoff/outbox/RESULT-108.md` | 新增：本回执 |

未改动 `index_review` / `index_advisor` / 旧模块 / API / Portal / 前端 / 旧测试 / 旧数据 / 配置 / settings；
未读、未改、未提交 `review-receipts`；未 commit / push；未联网；未调其它 agent；未连接任何 DB、未执行 SQL/DDL/反事实；
未读取/写入真实客户数据，未在仓库添加真实数据样例；未新建仓外临时脚本或文件；未使用内联替换脚本（修改已存在文件均用 `Write` 整份重写）。

## 2. 关键实现摘要（新文件要点）

### 2.1 回放包布局与读取规则

- 固定目录包：`manifest.json` + `meta.json` + `tables.json` + `queries.jsonl` + `ground_truth.jsonl`（只读五个直接子文件）。
- 不使用 manifest 中任何路径字段；不读包内无关文件；拒绝符号链接；拒绝非普通文件/路径逃逸；单文件上限 `20MB`（`MAX_REPLAY_FILE_BYTES = 20 * 1024 * 1024`，含 `manifest.json`）。
- `meta.json` / `tables.json` / `queries.jsonl` 复用 `v2.fde.index_review.load_review_input(package_dir)` 校验，
  并额外要求 `meta.source == "desensitized_replay"`（`synthetic` / `counterfactual` / 缺失一律拒绝）。
- 错误消息只含错误码、字段路径、行号/列号、计数与固定文件名；不回显 manifest 字段值、ground truth 行内容、SQL 或文件正文；外部 `index_review` 消息经单行压缩/限长 200 字符后再包装。

### 2.2 `v2/fde/l3_replay.py`

- `ReplayPackageError(ValueError)`：`code` 为 `invalid` 或 `integrity_error`，`str(exc)` 为 `"<code>: <message>"`。
- `validate_manifest(manifest)`（公开可单独调用）：
  - `format_version` 必须为 int `1`（`bool` 拒绝）；
  - `source_kind` 必须严格等于 `"desensitized_replay"`；
  - `package_id` / `source_system` / `owner` 非空 str；
  - `window.start/end` 非空 ISO 日期时间（`datetime.fromisoformat`），两端时区状态必须一致，且 `end > start`；
  - `anonymization.method/reviewed_by` 非空 str，`reviewed_at` ISO；
  - `dba_review.reviewer/role` 非空 str，`reviewed_at` ISO，`decision == "approved"`；
  - `contains_raw_customer_data` 必须显式为 `False`（`true`/缺省/`0`/`"false"` 皆拒绝）；
  - `files` 恰好包含四个固定数据文件键（缺键拒绝、额外文件键 strict 拒绝），每项 `sha256` 为 64 位小写 hex、`bytes` 为非负 int（`bool` 拒绝）；
  - 未知顶层字段忽略。
- `load_replay_package(package_dir)`：目录校验 → 读取 `manifest.json`（常规文件/非 symlink/限长）→ `validate_manifest` → 读取四个数据文件并核对 `bytes` 与 `sha256`（不一致/缺失/symlink/逃逸/超限 → `integrity_error`）→ 复用 `index_review.load_review_input` → 检查 `meta.source` → 解析并校验 `ground_truth.jsonl` → 构造 `cases`（`case_id=query_id`，`source="desensitized_replay"`）→ 调用 `index_advisor.evaluate_cases(cases)` **仅取** `metrics` / `negative_controls`。
  - 返回 `{manifest, manifest_sha256, files, input, ground_truth, cases, metrics, negative_controls}`（JSON 可序列化；只读、不写盘、不修改输入）。
- `ground_truth.jsonl` 校验：每行 JSON 对象（空行跳过），`query_id` 非空/不可重复/与 queries 精确一一对应（无缺、无多）；`expected_action ∈ {"recommend","no_action","reject_readonly"}`；`expected_recommendations` 为 list，每项 `{table: 非空str, columns: 非空 list[非空str]}`；`recommend` 必须非空，`no_action`/`reject_readonly` 必须为空 list；未知字段忽略。
- 深度嵌套 JSON 收口：`_parse_json_object`、`_load_ground_truth` 捕获 `json.loads` 的 `RecursionError` → `invalid`；`ir.load_review_input` 与 `ia.evaluate_cases` 的 `RecursionError` 也收口为 `invalid`；同时捕获 `IndexReviewError` / `IndexExperimentError` → `invalid`。
- `validate_replay_package(package_dir)`：返回 `{validated: True, package_id, dba_reviewed: True, contains_raw_customer_data: False, file_count: 4, query_count, ground_truth_count, errors: []}`；坏包抛 `ReplayPackageError`（不返回 invalid 摘要）。
- `evaluate_replay_package(package_dir)`：返回 `format_version=1`、`package_id`、`validated=True`、`source="desensitized_replay"`、`dba_reviewed=True`、`dba_review`（4 字段）、`contains_raw_customer_data=False`、`l3_acceptance=False`、`l3_acceptance_note="入场包完整性与声明已校验；仍需独立 DBA/人复核评估报告后才可升级 L3 口径"`、`metrics`、`negative_controls`、`case_count`、`manifest_sha256`、`files`；`l3_acceptance` 恒为 `False`（manifest 里即便写 `l3_acceptance: true` 也被忽略）。
- `manifest_sha256` 为 `manifest.json` 原始字节的 sha256（小写 hex）；`files` 为按 manifest 四个固定文件键核验后的 `{sha256, bytes}`；`file_count=4` 指四个数据文件（`manifest.json` 单独校验）。

### 2.3 `scripts/fde_l3_replay.py`

- `argparse`：`validate --package <dir> [--json]`、`evaluate --package <dir> [--json]`；
- 成功 exit 0（`--json` 输出可解析 JSON；否则中文短摘要，不打印 manifest/SQL/ground truth 正文）；
- 坏包/缺文件/结构/哈希/ground truth 问题 → stderr `错误：<code>: ...`、exit 2、无 traceback；
- `--help` 与子命令 description 明示：只做入场校验与规则评估、`l3_acceptance` 恒为 false、不代表 L3 通过、仍需独立 DBA/人复核；
- 不写盘、不连 DB、不联网、不执行 SQL/DDL；`_ensure_utf8_console` 仅用于 Windows 控制台中文显示。

### 2.4 `tests/unit/test_fde_l3_replay.py`（162 条）

- 合成包：`syn_orders`（2,000,000 行）+ `syn_small_items`（5,000 行）；5 条 query（q-001 recommend、q-002 no_action、q-003 reject_readonly、q-004 recommend、q-005 Index Scan no_action）与对应 ground truth；`_write_package` 自动计算四文件 `sha256`/`bytes` 写 manifest。
- 正常包：`load`/`validate`/`evaluate`；`metrics`（total_cases=5、tp=2、fp=0、fn=0、precision/recall/f1=1.0、verdict_matches=5、accuracy=1.0）与 `negative_controls`（total=3、passed=3、all_passed=True）与直接调用 `index_advisor.evaluate_cases` 一致；`l3_acceptance is False`、`dba_reviewed is True`、`manifest_sha256` 匹配、只读（目录快照前后一致）。
- 坏包：缺 manifest/四个数据文件、manifest 与数据文件 symlink、manifest 为目录、坏 JSON/非对象、缺 10 个必填字段、标量/window/anonymization/dba_review/contains 标记/files 段大量非法值、哈希/字节数不符、超限、meta source `synthetic`/`counterfactual`/缺失/坏 schema、tables 坏 schema、queries 重复/坏 JSON、ground truth 缺/多/重复/非法动作/动作-推荐不一致/非法推荐列/坏 JSON/非对象/坏编码/空文件/缺 query_id、JSON 深度嵌套（manifest/ground truth/queries/meta）、错误不回显哨兵值。
- CLI：`validate`/`evaluate` JSON 与中文摘要 exit 0、坏包/缺包 exit 2 无 traceback、`--help` 含 L3 免责声明、不写盘、输出不含 SQL/ground truth 哨兵、不打印失败 query ids（只打印计数）。
- 静态：模块/脚本纯标准库、import 白名单、无 DB/网络/子进程 import、无 `eval/exec/compile/__import__/system/popen/Popen/connect/execute/executemany` 调用。

### 2.5 `docs/fde-l3-replay-intake.md`

- §1 定位边界（D-027/D-031、`l3_acceptance` 恒 false）；
- §2 目录结构/固定文件名/拒绝 symlink/20MB/meta source 必须 `desensitized_replay`；
- §3 manifest schema 与逐字段规则/错误码/integrity；
- §4 ground_truth schema 与一一对应/动作一致性；
- §5 校验与评估流程、`evaluate`/`validate` 输出示例、错误码表、安全消息；
- §6 模块 API/CLI 用法与退出码；
- §7 数据存放建议：开发仅放 `G:\Agentwork_v2\var\fde-l3\<engagement-id>\<package-id>\`（`var/` 已在 `.gitignore` 第 51 行，不入 Git、不外发）；正式客户/生产数据放客户受控存储（只读脱敏导出、最小权限、密钥不入库）；
- §8 为什么 `l3_acceptance` 恒为 `false`（manifest 是自声明，需独立 DBA/人复核评估报告后才可升级口径）；
- §9 后续步骤；§10 验证命令与测试覆盖（162 条）；§11 明确未做/禁区。

## 3. 探针 / 基线（§1.5，开工时真实输出）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall
?? .handoff/inbox/TASK-108.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
$ git rev-parse HEAD
6ddb33de06bf73874a16d1e5a371f5c8816aba4e
$ git log --oneline -3
6ddb33d docs(handoff): 验收 TASK-107
50cac32 feat(portal): TASK-107 ClamAV 扫描器适配器与本地假扫描器测试
4ce4b54 docs(handoff): 验收 TASK-106
```

- 基线 HEAD `6ddb33d`（`docs(handoff): 验收 TASK-107`），与任务卡 `_Depends:_` 一致。
- 未跟踪 review-receipts 只在 `git status` 中看到文件名，未读未改未提交。

## 4. 我亲跑过的自测（真实输出）

> 本会话 shell 为 Git Bash；判据的 PowerShell 命令等价改写为 `.venv/Scripts/python.exe -m pytest ...`
> （正斜杠、无 `./` 前缀、单条命令、无多层 shell 嵌套）。

### 4.1 红：模块未实现时（先落测试、后写模块）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider
ERROR collecting tests/unit/test_fde_l3_replay.py
ImportError: cannot import name 'l3_replay' from 'v2.fde' (G:\Agentwork_v2\v2\fde\__init__.py)
1 error in 0.47s
```

> 输出已截断（仅保留关键行）；采集阶段 `ImportError`，与预期一致。

### 4.2 中间一轮（首次实现后）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider
1 failed, 160 passed in 5.17s
```

> 失败用例：`test_cli_help_exit_0_and_disclaims_l3`（`evaluate --help` 子命令描述最初未含大写 `L3`，断言 `"L3" in out3` 不满足）。
> 修复：整份重写 `scripts/fde_l3_replay.py`，给 validate/evaluate 两个子命令的 `help` 与 `description` 加上“不代表 L3 通过”，实现按契约保留；重跑 161 全绿。
> 随后自查发现 `json.loads` 对极深嵌套 JSON 会抛 `RecursionError` 而不是 `JSONDecodeError`，已整份重写 `v2/fde/l3_replay.py`：
> `_parse_json_object`、`_load_ground_truth`、`load_replay_package` 的 `ir.load_review_input`/`ia.evaluate_cases` 调用处全部收口为 `ReplayPackageError("invalid")`；
> 在测试中新增 `test_deeply_nested_json_rejected_as_replay_error`（manifest/ground_truth/queries/meta 各用 `"["*5000 + "]"*5000` 构造坏包），
> 加固后该用例实跑通过，测试总数 161 → 162。
>
> 说明：深度嵌套用例是在加固后新加的，**未在加固前单独实跑变红**；属于自查发现的异常路径加固，特此如实标注。

### 4.3 判据 1：新 L3 入场测试（最终）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_l3_replay.py -q -p no:cacheprovider
........................................................................ [ 44%]
........................................................................ [ 88%]
..................                                                       [100%]
162 passed in 3.18s
```

### 4.4 判据 2：索引/旧实验回归（最终）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_index_experiment.py tests/unit/test_fde_index_review.py tests/unit/test_fde_events.py tests/unit/test_fde_discovery.py tests/unit/test_fde_models.py -q -p no:cacheprovider
........................................................................ [ 15%]
........................................................................ [ 31%]
........................................................................ [ 46%]
........................................................................ [ 62%]
........................................................................ [ 77%]
........................................................................ [ 93%]
...............................                                          [100%]
463 passed in 5.12s
```

### 4.5 CLI 冒烟（真实输出）

```
$ .venv/Scripts/python.exe scripts/fde_l3_replay.py --help
usage: fde_l3_replay.py [-h] {validate,evaluate} ...

FDE L3/DBA 回放入场包校验与导入（本地只读、不连 DB、不执行
SQL/DDL）。本工具只做入场包完整性与声明校验及确定性规则评估；l3_acceptance 恒为 false，不代表 L3 通过，仍需独立
DBA/人复核评估报告。

positional arguments:
  {validate,evaluate}
    validate           校验回放包入场完整性/声明（不代表 L3 通过）
    evaluate           校验回放包并输出规则评估 metrics/negative_controls（不代表 L3 通过）

options:
  -h, --help           show this help message and exit
```

```
$ .venv/Scripts/python.exe scripts/fde_l3_replay.py evaluate --package var/no-such-l3-package --json
错误：invalid: package_dir 不存在或不是目录
（实测退出码：2）
```

### 4.6 判据 3：边界与卫生

写本回执前（实跑）：

```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-108.md
?? docs/fde-l3-replay-intake.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_l3_replay.py
?? tests/unit/test_fde_l3_replay.py
?? v2/fde/l3_replay.py
$ git diff --name-only
（空输出）
```

写完本回执后的最终状态（实跑）：

```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-108.md
?? .handoff/outbox/RESULT-108.md
?? docs/fde-l3-replay-intake.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? scripts/fde_l3_replay.py
?? tests/unit/test_fde_l3_replay.py
?? v2/fde/l3_replay.py
$ git diff --name-only
（空输出）
```

- 仅 Boundary 新增文件 + 既有未跟踪项（`.handoff/inbox/TASK-108.md` 与两份 review-receipts）；`git diff --name-only` 为空（无已跟踪文件改动）。
- 副产品申报：pytest / Python 运行时生成的 `__pycache__/`、`*.pyc`（已被仓库忽略，未出现在 `git status`）；
  全程使用 `-p no:cacheprovider`，未生成 `.pytest_cache/`；未新建仓外临时脚本或文件。
- 文档数据存放建议中的 `var/` 忽略已核对：`git check-ignore -v var/fde-l3/x/y` → `.gitignore:51:var/`。

## 5. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 新 L3 入场测试 全绿 | 通过 | §4.3：`162 passed in 3.18s` |
| 2 | 索引/旧实验回归 全绿 | 通过 | §4.4：`463 passed in 5.12s` |
| 3 | 仅 Boundary 文件 + 既有未跟踪 receipts | 通过 | §4.6：仅 Boundary 新增 + 既有未跟踪；`git diff --name-only` 为空 |

### 对照 TASK §2 契约覆盖

- A 回放包布局：`meta.json`/`tables.json`/`queries.jsonl`/`ground_truth.jsonl`/`manifest.json` 固定五文件；`test_valid_package_load_evaluate_and_readonly`、`test_unknown_top_level_manifest_key_and_unrelated_package_files_ignored`、`test_missing_data_file_rejected`、`test_symlink_data_file_rejected_even_inside_package`、`test_missing_manifest_rejected`。
- manifest 规则：`test_manifest_missing_required_field_rejected`（10 个必填字段逐一删除）、`test_manifest_bad_scalar_and_window_fields_rejected`（含 window 倒置/时区混用）、`test_manifest_bad_anonymization_dba_review_and_flag_rejected`（DBA reviewer/role/reviewed_at/decision、脱敏方法缺失、`contains_raw_customer_data` true/缺失/0/字符串）、`test_manifest_bad_files_section_rejected`（files 缺键/extra/非对象/sha256/bytes 非法）、`test_manifest_bad_json_or_non_object_rejected`、`test_manifest_errors_do_not_echo_values`、`test_validate_manifest_public_api_and_exports`。
- B.2 `load_replay_package`：Python 目录/文件校验、哈希/字节数匹配（`test_hash_mismatch_rejected_without_echoing_content`、`test_manifest_sha256_mismatch_rejected`、`test_manifest_bytes_mismatch_rejected`）、大小上限（`test_file_size_limit_rejected`）、meta source `desensitized_replay`（`test_meta_source_or_schema_rejected`）、tables/queries 复用 `index_review`（`test_tables_bad_schema_rejected`、`test_queries_duplicate_query_id_rejected`、`test_queries_bad_json_line_rejected_without_echoing_line`）、ground truth 覆盖/唯一/动作一致/推荐列（`test_ground_truth_*` 系列）、cases 构造与 `evaluate_cases` 一致（`test_valid_package_load_evaluate_and_readonly`、`test_metrics_reflect_ground_truth_mismatch`）、只读不写盘（同前目录快照断言 + `test_cli_does_not_write_files`）。
- B.3 `evaluate_replay_package` / `validate_replay_package`：`test_valid_package_load_evaluate_and_readonly` 断言 `format_version/package_id/validated/source/dba_reviewed/dba_review/contains_raw_customer_data/l3_acceptance is False/l3_acceptance_note/metrics/negative_controls/case_count/manifest_sha256/files` 及 `validate` 摘要精确字段；`test_manifest_cannot_claim_l3_acceptance` 断言 manifest 写 `l3_acceptance: true` 仍为 False。
- B.4 `__all__`：`test_validate_manifest_public_api_and_exports` 精确断言 5 项导出。
- C CLI：`test_cli_validate_json_exit_0`、`test_cli_evaluate_json_exit_0`、`test_cli_summaries_exit_0_and_no_raw_content`、`test_cli_bad_package_exit_2_no_traceback`、`test_cli_missing_package_exit_2_no_traceback`、`test_cli_help_exit_0_and_disclaims_l3`、`test_cli_does_not_write_files`。
- D 测试与静态卫生：全部 162 条通过；静态用例 `test_new_modules_do_not_import_db_network_subprocess`、`test_l3_replay_only_uses_allowed_imports`、`test_l3_replay_cli_only_uses_allowed_imports`、`test_no_eval_exec_or_db_calls`；旧实验/闭环回归 463 条通过（§4.4）。
- E 文档：`docs/fde-l3-replay-intake.md` 已覆盖 §2 契约 7 项要求（§2.5 摘要）。

### 新测试「修复前会红」理由

- 已实测红：测试先于模块落盘运行，采集阶段 `ImportError: cannot import name 'l3_replay' from 'v2.fde'`（§4.1）。
- 模块存在但契约缺失时对应断言会红（构造性说明，非逐条实测）：
  - 若不做 `bytes`/`sha256` 校验 → `test_hash_mismatch_rejected_without_echoing_content` / `test_manifest_sha256_mismatch_rejected` / `test_manifest_bytes_mismatch_rejected` 红；
  - 若允许 symlink/目录/非普通文件 → symlink 与目录用例红；
  - 若不强制 `meta.source == "desensitized_replay"` → `test_meta_source_or_schema_rejected` 的 `synthetic`/`counterfactual`/缺失用例红；
  - 若 `contains_raw_customer_data` 允许缺省/truthy → `test_manifest_missing_required_field_rejected[contains_raw_customer_data]` 与 `test_manifest_bad_anonymization_dba_review_and_flag_rejected` 红；
  - 若 manifest 自声明可改写 `l3_acceptance` → `test_manifest_cannot_claim_l3_acceptance` 与 CLI evaluate 用例红；
  - 若 ground truth 不检查覆盖/重复/动作一致性/推荐列 → `test_ground_truth_*` 系列红；
  - 若错误消息带出 manifest 值/JSONL 行/SQL → 哨兵断言用例红；
  - 若 CLI 坏包带 traceback 或非 exit 2 → `test_cli_bad_package_exit_2_no_traceback` / `test_cli_missing_package_exit_2_no_traceback` 红；
  - 若源码出现 DB/网络/子进程/执行 SQL 调用 → 静态用例红。
- 阴性对照（契约必填项校验）：
  - `test_manifest_missing_required_field_rejected` 参数化删除 10 个必填字段（`format_version`/`package_id`/`source_kind`/`source_system`/`window`/`owner`/`anonymization`/`dba_review`/`contains_raw_customer_data`/`files`），每次均抛 `ReplayPackageError("invalid")`，消息含对应字段名——实跑通过（计入 162 条）；
  - `test_validate_manifest_public_api_and_exports` 删除 `dba_review.reviewer` 后 `validate_manifest` 抛 `invalid` 且路径为 `manifest.dba_review.reviewer`——实跑通过。
- 反向验证（回退改动 → 变红 → 恢复 → 变绿）未执行：本单为纯新增模块/CLI/测试/文档，无旧行为可回退；Capability 也未用于回退实验；回滚方式为按 TASK §5 删除新增文件。

## 6. 遗留 / 不确定 / 需要拍板

- 未接真实 L3：未连接任何数据库、未执行 SQL/DDL/反事实、未读取/写入真实客户数据、未在仓库添加真实数据样例；
  **未做真实 L3 回放与真实 DBA 复核**；当前仅本地合成 desensitized 回放包测试。
- 数据存放建议（已写入文档 §7）：开发阶段仅放 `G:\Agentwork_v2\var\fde-l3\<engagement-id>\<package-id>\`（`var/` 已 gitignore，绝不提交/外发）；
  正式客户/生产数据放客户受控存储（只读脱敏导出、最小权限、密钥不入库）；本机脱敏包只是 intake candidate，真实运行前需 DBA/owner 授权。
- 口径已按 TASK 固定并写入文档/测试，如需调整请大脑拍板：
  - `meta.engine` 复用 `index_review` 规则：必须是字符串，缺省回填空串（不额外强制非空）；若要求严格非空需再加一层校验；
  - `window` 使用 `datetime.fromisoformat`，只要求可解析、两端时区状态一致且 `end > start`；同 naive 或同 aware 均可，date-only 字符串也可解析（未强制 timezone-aware）；
  - `ground_truth.jsonl` 行内与推荐项内未知字段忽略；manifest 未知顶层字段忽略；`files` 内额外文件键 strict 拒绝；
  - `file_count=4` 指四个数据文件（`manifest.json` 单独校验）；`manifest_sha256` 为 `manifest.json` 原始字节 sha256；
  - `invalid` vs `integrity_error` 边界：`manifest.json` 缺失/symlink/非普通文件/坏 JSON/字段错 → `invalid`；四个数据文件缺失/symlink/非普通文件/逃逸/超限/bytes 或 sha256 不符 → `integrity_error`；
  - `validate_replay_package` 坏包抛 `ReplayPackageError`（不返回 invalid 摘要），CLI 映射 exit 2；
  - 包内 JSON 深度嵌套导致 `json.loads` 抛 `RecursionError` 统一收口为 `invalid`（`meta/tables/queries` 由 `index_review` 触发时也收口）；
  - CLI 中文摘要对失败 negative controls 只打印计数，不打印 case_ids；`--json` 输出含完整错误摘要结构不含包正文。
- 基线无偏差：实际 HEAD `6ddb33d` 与卡片一致。

## 7. 建议下一步 / 下次接着做什么

- 做到哪了：TASK-108 L3/DBA 回放入场包校验与导入器完成，已新增 `v2/fde/l3_replay.py`、`scripts/fde_l3_replay.py`、
  `tests/unit/test_fde_l3_replay.py`、`docs/fde-l3-replay-intake.md` 与本回执；新测试 162 绿、索引/旧实验回归 463 绿、
  `git diff --name-only` 为空、`git status` 仅 Boundary 新增 + 既有未跟踪。
- 下一步第一件事：等大脑验收 TASK-108；若接下一单，先读 `.handoff/inbox/` 最新 TASK 再按 Boundary 执行。
- 真实脱敏回放数据到位后（需 DBA/owner 授权）：
  1. 按文档 §2–§4 在 `var/fde-l3/<engagement-id>/<package-id>/` 落包、计算四文件 `sha256`/`bytes`、补齐 manifest 脱敏与 DBA 复核声明；
  2. 运行 `.venv/Scripts/python.exe scripts/fde_l3_replay.py validate --package <dir> --json` 与 `evaluate --package <dir> --json`；
  3. 产出真实评估报告，交独立 DBA/人复核（含 baseline 对比、负例复核、数据授权确认）；
  4. 在独立/隔离环境做 EXPLAIN 反事实（本单未做）；独立复核与授权齐全后才讨论是否升级 L3 口径——当前 `l3_acceptance` 仍恒为 `false`。
- 要绕开的坑：① 判据命令单独跑 `.venv/Scripts/python.exe -m pytest ...`，别串联；② 本单包只读、固定文件名、不跟 symlink；
  ③ `l3_acceptance` 永远 false，不得把 manifest 自声明当 L3 通过；④ 错误/摘要不得输出包正文、SQL、ground truth 行或凭据；
  ⑤ 真实数据不入 Git、不进 fixture/回执，凭据不入库；⑥ 修改已存在文件用 `Write` 整份重写，不用 `Edit`。

## 8. 下次交接提醒

- 回执已落盘 `.handoff/outbox/RESULT-108.md`；本单未 commit / 未 push，状态字段未改（归大脑）。
- 未读取/修改任何 `fde-portal/review-receipts/`、`fde-ui/review-receipts/` 内容。
