# RESULT-105　对应 TASK-105

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-17 |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/fde/template_catalog.py` | 新增：Template Catalog 纯契约内核（异常/常量/`validate_template`/`evaluate_template`） | 约 290 行 |
| `tests/unit/test_fde_template_catalog.py` | 新增：契约测试 100 条（参数化展开后） | 约 380 行 |
| `docs/fde-template-catalog-contract.md` | 新增：课程三级回流 + D-048/D-049 + 字段/门槛/未接边界/后续计划 | 约 130 行 |
| `.handoff/outbox/RESULT-105.md` | 新增：本回执 | — |

未改动旧模块 / API / store / events / Portal / 前端 / 旧测试 / 旧数据；未读、未改 review-receipts；未 commit/push。

## 2. 关键 diff 摘要（新文件要点）

- 常量：
  - `TEMPLATE_LEVELS = ("pattern", "accelerator", "certified_solution")`
  - `MIN_SUCCESSFUL_REUSES = {"pattern": 0, "accelerator": 1, "certified_solution": 2}`
  - `MIN_DISTINCT_CUSTOMERS = {"pattern": 0, "accelerator": 1, "certified_solution": 2}`
- 异常：`TemplateCatalogError(Exception)`，`code` 缺省 `"invalid"`；消息只带字段路径 + 原因，不回显正文。
- `validate_template(data)`：
  - `format_version == 1`（bool 不算）；`template_id/name/owner/version/measured_at/evaluation_ref/upgrade_policy/deprecation_policy` 非空 str；`level ∈ TEMPLATE_LEVELS`；
  - `measured_at` 用 `datetime.fromisoformat` 校验（ISO 日期/日期时间可解析，不猜时区）；
  - `limitations` 非空 `list[str]`、元素非空、**拒重复**；
  - `product_feedback` 为 dict，必须含 `knowledge_refs/component_refs/lesson_refs`，每个为 `list[str]`（可为空、元素非空、**拒重复**，固定拒绝不做去重）；
  - `reuse_evidence` 为 list（可为空）；每项 dict 含 `engagement_id/customer_ref/evidence_ref/verified_by` 非空 str、`success` 必须 bool、可选 `notes` 必须 str；未知 extra 忽略；重复 engagement/customer 不报错。
- `evaluate_template(data)`（先 validate；纯函数；不改输入）：
  - `successful_reuses` = `success is True` 的全部条数（不按客户去重）；
  - `distinct_customers` = 成功记录的 `customer_ref` 去重排序列表（`success=False` 不计、不入列）；
  - `feedback_ref_count` = 三个回流列表元素总数（不去重）；
  - blockers 固定顺序：① `product_feedback_missing`（仅 accelerator/certified 且 feedback 计数为 0）② `insufficient_successful_reuses:<actual>/<required>` ③ `insufficient_distinct_customers:<actual>/<required>`；
  - `eligible = len(blocked_reasons) == 0`；pattern 无复用/回流要求，validate 通过即 `eligible=True`。
- 纯标准库：仅导入 `__future__` / `datetime` / `typing`；无 DB/网络/子进程/IO。

## 3. 探针 / 基线（§1.5）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git rev-parse HEAD
1c79e5082d6622ae83cfd586eb9ad0fca4b3199a
$ git status --porcelain -uall
 M .handoff/inbox/TASK-104.md
?? .handoff/inbox/TASK-105.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

- 基线 HEAD 为 `1c79e50`，与 `_Depends:_` 一致；未跟踪 review-receipts 未读未改。

## 4. 我亲跑过的自测（真实输出）

判据 1（新模板目录契约测试）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_template_catalog.py -q -p no:cacheprovider
........................................................................ [ 72%]
............................                                             [100%]
100 passed in 0.13s
```

判据 2（FDE 回归）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_discovery.py tests/unit/test_fde_events.py tests/unit/test_fde_capability_handover.py tests/unit/test_fde_gate_api.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_models.py -q -p no:cacheprovider
........................................................................ [ 18%]
........................................................................ [ 36%]
........................................................................ [ 54%]
........................................................................ [ 72%]
........................................................................ [ 90%]
.......................................                                  [100%]
399 passed in 3.70s
```

判据 3（边界与卫生）：

```
$ git status --porcelain -uall
 M .handoff/inbox/TASK-104.md
?? .handoff/inbox/TASK-105.md
?? docs/fde-template-catalog-contract.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_template_catalog.py
?? v2/fde/template_catalog.py
```

- 仅新增 Boundary 三个文件 + 本回执；既有未跟踪项（TASK-104.md 改动、TASK-105.md、两个 review-receipts）保持原样。
- 说明：本会话 shell 为 Git Bash，提交的 PowerShell 判据等价改写为 `.venv/Scripts/python.exe -m pytest ...`（正斜杠、无 `./` 前缀，未套多层 shell）；输出为完整输出，无截断。
- 副产品申报：`.venv` 内 pytest 运行时可能生成 `__pycache__`（已存在于仓库状态中未出现在 `git status`，因为被忽略）；本单未新增落盘文件以外的产物。未新建仓外临时脚本。

## 5. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 新模板目录契约测试 全绿 | 通过 | 见 §4 判据 1：`100 passed in 0.13s` |
| 2 | FDE 回归 全绿 | 通过 | 见 §4 判据 2：`399 passed in 3.70s` |
| 3 | 仅 Boundary 文件 + 既有未跟踪 receipts | 通过 | 见 §4 判据 3 |

覆盖对照（TASK §2.B 第 5 条）：

- 合法 pattern（空 reuse/空 feedback）→ validate 通过、eligible True、blockers[]、required 0（`test_pattern_empty_evidence_and_feedback_eligible`、`test_pattern_ignores_failed_evidence`）；
- accelerator：1 条成功 + feedback 1 ref → eligible（`test_accelerator_one_success_and_feedback_eligible`）；无成功（空 / success False）→ `insufficient_successful_reuses:0/1`（`test_accelerator_no_success_blocked`）；feedback 空 → `product_feedback_missing` 且与 insufficient 按顺序（`test_accelerator_missing_feedback_blocker_first`、`test_accelerator_only_missing_feedback_blocked`）；success True 但 evidence_ref/verified_by 空 → invalid（`test_evidence_missing_required_field_is_invalid`）；
- certified：2 条成功来自 customer-a/customer-b + feedback → eligible、distinct 排序、successful_reuses 2（`test_certified_two_customers_eligible`）；2 条同一客户 → `insufficient_distinct_customers:1/2`（`test_certified_two_success_same_customer_blocked`）；0/1 条成功的 blockers 顺序与 actual（`test_certified_zero_success_order_and_actuals`、`test_certified_one_success_order_and_actuals`）；重复 engagement 同 customer 计 2 但 distinct 1 → 阻塞（`test_certified_duplicate_engagement_same_customer_blocked`）；混合 success False 不计（`test_certified_mixed_success_false_not_counted`）；feedback 任一项 1 个 ref 即 count≥1（`test_certified_feedback_any_single_ref_counts`、`test_feedback_ref_count_is_total_across_three_lists`）；
- invalid：非 dict、format_version、顶层空串/缺失、坏 level、坏 measured_at、limitations、product_feedback、reuse_evidence 各类坏值、坏 success、notes 非 str（`test_invalid_top_level_not_dict`、`test_invalid_field_cases`（参数化 80+ 例）、`test_invalid_missing_required_keys`、`test_invalid_in_evaluate_also_raises`），每类均 `TemplateCatalogError` 且 code=="invalid"，不崩；未知 extra 忽略、`measured_at` 支持 ISO 日期时间、`notes` 可省略（`test_unknown_extra_fields_ignored`、`test_measured_at_accepts_iso_datetime`、`test_evidence_notes_optional`）；
- 不修改输入 / deepcopy 一致、deterministic、返回 JSON 可序列化、静态无 IO/网络（`test_does_not_mutate_input_and_is_deterministic`、`test_returned_distinct_customers_not_shared_with_input`、`test_module_is_pure_stdlib_no_io_or_network`）；旧测试全绿（判据 2）。

### 新测试「修复前会红」理由

- 本单是纯新增模块 + 新测试（无旧代码需修复）。新测试文件在 `tests/unit/test_fde_template_catalog.py` 顶部 `from v2.fde import template_catalog as tc` 导入；在 `v2/fde/template_catalog.py` 及其实现尚未落地时，采集阶段即 `ModuleNotFoundError` 变红；即使模块存在但任一校验/门禁规则缺失或不符（如缺 `MIN_DISTINCT_CUSTOMERS`、缺 blockers 顺序、未拒重复 feedback、未校验 measured_at、改输入），对应断言会变红。反向验证（回退实现 → 变红 → 恢复 → 变绿）未执行：本单无旧行为可回退，且 Capability 限制只允许对 Boundary 文件做一次精确替换；上述为构造性理由，非实测回退输出。

## 6. 遗留 / 不确定 / 需要拍板

- 无功能阻塞。
- 口径确认（已按 TASK 固定实现，测试已说明）：`limitations` 与 `product_feedback.*_refs` 均**拒绝重复元素**（固定拒，不做去重）；`feedback_ref_count` 为三列表元素总数（不去重）；重复 engagement/customer 允许多条，仅计数与去重客户集合；未知 extra 忽略。
- 未接范围（按 TASK）：未接 API/CLI/目录查询/持久化/事件账；不自动认证；不校验引用真实存在；不接触真实客户数据。

## 7. 建议下一步

- 持久化：按 TASK-101 风格做 Template Catalog 版本化文件存储（文件优先 D-031、不可变版本、冲突检测）；
- CLI：`template check` / `template save`（参考 `scripts/fde_gates.py` 输出 shape 与退出码）；
- 目录查询：按 level/owner/customer 过滤 + 认证候选列表；
- 产品回流 owner 与事件账投影衔接；
- 接入 API/工作台只读展示等级与阻塞原因。

## 8. 下次接着做什么

- 做到哪了：TASK-105 纯内核完成，已新增 `v2/fde/template_catalog.py`、`tests/unit/test_fde_template_catalog.py`、`docs/fde-template-catalog-contract.md` 与本回执；新测试 100 绿、FDE 回归 399 绿、git status 仅 Boundary 新增 + 既有未跟踪。
- 下一步第一件事：等大脑验收 TASK-105；若接下一单（如 TASK-106 持久化/CLI），先读 `.handoff/inbox/` 最新 TASK 再按 Boundary 执行。
- 要绕开的坑：① Git Bash 下不要把判据命令和 `tail`/`echo` 用 `;` 串起来（会被权限闸拦成需批准），直接单独跑 `.venv/Scripts/python.exe -m pytest ...`；② 旧 TASK-100 静态纯净性测试锁死了 capability_matrix/handover_drill 的导入白名单，新模块别去动它们；③ `product_feedback` 的重复元素是「拒绝」不是「去重」，别在后继持久化层静默去重。
