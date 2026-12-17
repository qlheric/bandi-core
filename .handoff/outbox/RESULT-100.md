# RESULT-100　岗位能力验收矩阵与交接备份/恢复演练契约（纯内核）

## 1. 探针 / 基线（亲跑输出）

命令（Git Bash 等价，权限白名单形式）：

```bash
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
git log --oneline -3
```

真实输出（开工时）：

```
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-100.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
fdc4a99 docs(handoff): 记录课程启发的第三段交付
fd35518 docs(handoff): 验收 TASK-099
7c8c538 feat(fde): TASK-099 事件账决策/交付物/采用/交接演练事件
```

基线符合：工作目录 `G:/Agentwork_v2`，HEAD `fdc4a99`；未跟踪仅 TASK-100 与既有 review-receipts（未读未改未提交）。

## 2. 改动文件（仅 Boundary，全部新增）

| 文件 | 变更 |
|---|---|
| `v2/fde/capability_matrix.py` | 新增：岗位能力验收矩阵纯内核 |
| `v2/fde/handover_drill.py` | 新增：交接备份/恢复演练契约纯内核 |
| `tests/unit/test_fde_capability_handover.py` | 新增：134 条测试（含 parametrize 展开） |
| `docs/fde-capability-handover-contract.md` | 新增：契约说明文档 |
| `.handoff/outbox/RESULT-100.md` | 本回执 |

未改任何旧文件（`git diff --stat` 为空）；未改 API/store/events/Portal/前端/旧测试；未落盘、无 CLI；未读/改/提交 review-receipts；未 commit/push。
工具副产品：`__pycache__/`（被 .gitignore 忽略，豁免清单允许）；仓外临时目录 `t100_red_*`（用于红对照，已 `shutil.rmtree` 自删，输出 `tmp removed: True`）。

### 关键设计摘要

**A. `v2/fde/capability_matrix.py`**
- `CapabilityError(Exception)`，`code="invalid"`，消息只含字段路径（如 `roles[0].capabilities[1].passed: 必须是布尔值`）。
- `CAPABILITY_CHECKS = ("single_task","batch_task","negative_control","artifact_trace","human_review")`。
- `validate_matrix(data)`：顶层 `format_version==1`（bool 不算）、`engagement_id` 非空 str、`version` 正整数（bool 不算）、`roles` 非空 list；role 非空 str 且不重复、`capabilities` 非空 list；capability 的 `capability/test_id/input_ref/expected_ref/observed_ref/negative_control_ref/reviewer` 全非空 str，`test_id` 全局唯一，`checks` 非空 list[str] 元素非空/属于全集/无重复，`passed` 是 bool；未知 extra 忽略。
- `evaluate_matrix(data) -> dict`：先 validate，纯函数；返回 `ready/blocked_reasons/role_count/capability_count/passed_count/failed_capabilities/roles_without_passing`。按输入顺序每个 `passed is False` → `capability_failed:<role>:<capability>:<test_id>`；某角色无任何 passed → 追加 `role_without_passing:<role>`；`ready = len(blocked_reasons)==0`。
- `__all__` 导出异常/常量/函数。

**B. `v2/fde/handover_drill.py`**
- `HandoverError(Exception)`，`code="invalid"`；`HANDOVER_ACTIONS = ("use","troubleshoot","restore","train")`。
- `validate_handover_drill(data)`：`format_version==1`、`version` 正整数（bool 不算）；`engagement_id/operator/verified_by/verified_at` 非空 str；`performed` 非空 list[str]、元素属于全集、不得重复、可为子集；`backup_ref/restore_ref/solution_manifest_ref` key 存在且为 str（允许空串，由 gate 报 missing）；`evidence_refs` 为 list[str]、元素非空（允许空 list）；`restore_verified/secrets_rotated` 是 bool；未知 extra 忽略。
- `evaluate_handover_drill(data) -> dict`：先 validate，纯函数；返回 `ready_for_handover/blocked_reasons/missing_actions/performed/operator/evidence_count`。blockers 固定顺序：`missing_action:<action>`（按 `HANDOVER_ACTIONS` 顺序）→ `backup_ref_missing` / `restore_ref_missing` / `solution_manifest_ref_missing` / `evidence_refs_missing` → `restore_not_verified` / `secrets_not_rotated`。不检查引用真实存在、不读文件、不执行备份恢复。
- `__all__` 导出。

**C. 测试**：覆盖 §2.C 要求的全部条目（合法路径、逐项 blocker、固定顺序、跨角色重复 test_id、重复 role、空 roles/空 capabilities、checks 各类非法、缺 ref/reviewer/negative_control_ref/空串、passed 非 bool、坏 format/version/engagement_id、refs 空串过 validate 但 gate 阻塞、bad bool、非修改输入/deepcopy 一致、deterministic、extra 忽略）；另含静态纯净性断言：两模块只导入 `__future__`/`typing`，AST 无 `open/exec/eval/compile/__import__`、无 `system/popen/run` 属性、无 `connect/urlopen/Popen/mkdir/write_text/write_bytes` 调用。

## 3. 验收判据真实输出（Git Bash，权限白名单形式 `.venv/Scripts/python.exe -m pytest`）

> 任务卡判据是 PowerShell 写法；被权限白名单限制时按卡内说明改用等价 `.venv/Scripts/python.exe -m pytest`（cwd = `G:\Agentwork_v2`）。

### 判据 1：新能力/交接契约测试
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_capability_handover.py -q -p no:cacheprovider
```
输出：
```
........................................................................ [ 53%]
..............................................................           [100%]
134 passed in 0.13s
```

### 判据 2：FDE 回归
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_discovery.py tests/unit/test_fde_events.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider
```
输出：
```
........................................................................ [ 28%]
........................................................................ [ 56%]
........................................................................ [ 84%]
.........................................                                [100%]
257 passed in 3.83s
```

### 判据 3：边界与卫生
```bash
git status --porcelain -uall
```
输出：
```
?? .handoff/inbox/TASK-100.md
?? docs/fde-capability-handover-contract.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_capability_handover.py
?? v2/fde/capability_matrix.py
?? v2/fde/handover_drill.py
```
仅 Boundary 文件（两模块、测试、文档）+ 既有未跟踪 TASK-100 与 review-receipts（未读未改）；写回执后新增 `?? .handoff/outbox/RESULT-100.md`。未 commit/push。

## 4. 新测试与「修复前会红」理由 + 阴性对照

- **修复前会红理由**：`fdc4a99` 上不存在 `v2/fde/capability_matrix.py` 与 `v2/fde/handover_drill.py`，测试模块导入即失败。
- **反向对照真跑**（仓外临时目录 `t100_red_*`：复制 `v2/` 并删去两个新模块 + 复制新测试，跑 `pytest` 后 `shutil.rmtree` 自删，输出 `tmp removed: True`）：
```
returncode= 2
ERROR tests/unit/test_fde_capability_handover.py
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 0.26s
```
- **阴性对照**（同一 `.venv/Scripts/python.exe` 内联脚本，导入测试构造器）：删 `roles[0].capabilities[0].negative_control_ref` → `CapabilityError: roles[0].capabilities[0].negative_control_ref: 必须是非空字符串`；`evidence_refs=[]` → gate `blocked_reasons == ['evidence_refs_missing']`。
- **修复轮次**：首跑 4 failed / 131 passed，均为测试自身数据/断言错误（内核符合契约）：① 单失败用例原本令 reviewer 唯一能力失败，会额外触发 `role_without_passing:reviewer`，改为令 builder 一条失败（保留 cap-2 通过）；② 两条缺动作参数期望写反（`["train","use"]`、`["restore","train"]`），按其 computed performed 推导后修正期望；③ `bad_evidence_refs_element` 参数里误含 `"ev"`（合法非空串）已删。用 `.venv/Scripts/python.exe` 一次内联脚本做 3 处精确替换（均 `count==1`，输出 `replaced 3`），无其它修复轮次；替换后 134 passed。

## 5. 遗留项 / 未接边界

- 仅纯内核：**未接入** API / Portal / 事件账 / 持久化 / CLI / 前端；未迁移旧数据；未改任何旧模块/测试。
- 只校验结构化契约：不检查引用真实存在、不读文件、不执行真实备份/恢复、不接触/不保存密钥、不冒充真实演练通过。
- 未 commit/push（按契约）；未读/改/提交 review-receipts。

## 6. 下次接着做什么（建议下一步）

1. 按 Discovery（TASK-097/098）同风格为这两个契约补版本化文件持久化 + 只读/保存 CLI（文件优先、不可变版本）。
2. 将 `capability_matrix` / `handover_drill` 门禁接入 Handover / Evidence / GoLive 门与 `SolutionManifest`，并与 TASK-099 事件账投影（`handover_completed` 等）做对账。
