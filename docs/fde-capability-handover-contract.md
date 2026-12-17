# 岗位能力验收矩阵与交接演练契约内核（TASK-100）

> 文件：`v2/fde/capability_matrix.py`、`v2/fde/handover_drill.py` · 测试：`tests/unit/test_fde_capability_handover.py` · TASK-100
> 状态：**纯 Domain 契约内核**（未接入 API / Portal / 持久化 / 事件账 / 真实备份恢复；不改旧 modules / store / events / 前端 / 旧测试 / 旧数据）
> 依赖：HEAD `fdc4a99`；TASK-097/098/099 已验收。

## 1. 课程来源与本项目落点

本模块把 FDE 工程师训练营课程最后两条可落地方法补齐为自包含纯内核：

1. **岗位能力验收矩阵**：按角色逐项记录能力测试（单任务 / 批量任务 / 阴性对照 / 产物可追溯 / 人工复核）与阴性对照，
   全部能力 `passed=True` 且每个角色至少一个通过能力才 `ready`。**不绑定短视频角色**，通用供 FDE AgentCard / Capability Pack 使用。
2. **交接备份/恢复演练契约**：客户操作者亲手演练 `use / troubleshoot / restore / train` 四动作，
   提供备份 / 恢复 / 交付清单引用与证据引用，并声明恢复已验证、凭据已轮换；全过才 `ready_for_handover`。
   **只校验结构化契约**：不执行真实备份/恢复、不读文件、不接触/不保存任何密钥，也**不冒充真实演练通过**。

课程内容只是工程方法的参考素材，不是官方标准；字段、取值、门禁规则以本模块常量与下方说明为准，可按项目需要调整。

- 纯标准库（仅 `typing`）；纯函数、确定性、不修改输入；无 DB / 网络 / subprocess / 文件 I/O；不落盘、无 CLI。

## 2. A. `v2/fde/capability_matrix.py`

导出：`CapabilityError`、`CAPABILITY_CHECKS`、`validate_matrix`、`evaluate_matrix`（`__all__`）。

### 2.1 常量与异常

- `CAPABILITY_CHECKS = ("single_task", "batch_task", "negative_control", "artifact_trace", "human_review")`
- `CapabilityError(Exception)`：`code="invalid"`；消息只含**字段路径**（如 `roles[0].capabilities[1].passed: 必须是布尔值`），不回显正文。

### 2.2 输入 schema（`validate_matrix(data)`）

```json
{
  "format_version": 1, "engagement_id": "e1", "version": 1,
  "roles": [
    {"role": "builder",
     "capabilities": [
       {"capability": "index_review", "test_id": "cap-1",
        "checks": ["single_task", "negative_control", "artifact_trace"],
        "input_ref": "fixture:...", "expected_ref": "...", "observed_ref": "...",
        "negative_control_ref": "neg:...", "reviewer": "reviewer@local", "passed": true}
     ]}
  ]
}
```

校验规则（坏类型 / 缺失 / 空串 → `CapabilityError("invalid")`）：

- 顶层：`format_version == 1`（bool 不算）；`engagement_id` 非空 str；`version` 正整数（bool 不算）；`roles` 非空 list。
- 角色：`role` 非空 str、不重复；`capabilities` 非空 list。
- 能力：`capability` / `test_id` / `input_ref` / `expected_ref` / `observed_ref` / `negative_control_ref` / `reviewer` 全非空 str；
  `test_id` **全局唯一**（跨角色）；`checks` 非空 `list[str]`、元素非空、属于 `CAPABILITY_CHECKS`、无重复；
  `passed` 是 bool。未知 extra 字段忽略（向前兼容）。

### 2.3 门禁 `evaluate_matrix(data) -> dict`

先 `validate_matrix`；纯函数/确定性/不改输入。返回：

```json
{"ready": true, "blocked_reasons": [], "role_count": 2, "capability_count": 3,
 "passed_count": 3, "failed_capabilities": [], "roles_without_passing": []}
```

- 按输入 `roles` → `capabilities` 顺序：每个 `passed is False` 的能力追加 blocker
  `capability_failed:<role>:<capability>:<test_id>` 并列入 `failed_capabilities`（`{role, capability, test_id}`）；
- 某 role 没有任何 `passed is True` 的能力 → 追加 `role_without_passing:<role>` 并列入 `roles_without_passing`（即使另一角色全通过，整体仍不 ready）；
- 固定顺序：先该角色能力失败 blocker（输入顺序），再该角色的 `role_without_passing`；
- `ready = len(blocked_reasons) == 0`；全部 `passed=True` → `ready=true`、blockers `[]`。

## 3. B. `v2/fde/handover_drill.py`

导出：`HandoverError`、`HANDOVER_ACTIONS`、`validate_handover_drill`、`evaluate_handover_drill`（`__all__`）。

### 3.1 常量与异常

- `HANDOVER_ACTIONS = ("use", "troubleshoot", "restore", "train")`
- `HandoverError(Exception)`：`code="invalid"`；消息只含字段路径。

### 3.2 输入 schema（`validate_handover_drill(data)`）

```json
{
  "format_version": 1, "engagement_id": "e1", "version": 1,
  "operator": "客户运维-角色/姓名",
  "performed": ["use", "troubleshoot", "restore", "train"],
  "backup_ref": "...", "restore_ref": "...", "solution_manifest_ref": "...",
  "evidence_refs": ["..."],
  "restore_verified": true, "secrets_rotated": true,
  "verified_by": "fde@local", "verified_at": "2026-12-17T..."
}
```

校验规则（坏类型 / 缺字段 → `HandoverError("invalid")`）：

- `format_version == 1`（bool 不算）；`version` 正整数（bool 不算）；
- `engagement_id` / `operator` / `verified_by` / `verified_at` 非空 str；
- `performed`：非空 `list[str]`、元素非空且属于 `HANDOVER_ACTIONS`、不得重复（可为子集）；
  未知/重复/非 str/空 list → invalid；
- `backup_ref` / `restore_ref` / `solution_manifest_ref`：key 必须存在且为 str，**允许空字符串**（由 gate 报 missing）；
- `evidence_refs`：`list[str]`，元素非空（**允许空 list**，由 gate 报 missing）；
- `restore_verified` / `secrets_rotated` 是 bool；未知 extra 忽略。

### 3.3 门禁 `evaluate_handover_drill(data) -> dict`

先 validate；纯函数。返回：

```json
{"ready_for_handover": true, "blocked_reasons": [], "missing_actions": [],
 "performed": [...], "operator": "客户运维-角色/姓名", "evidence_count": 2}
```

blockers 固定顺序：

1. 缺每个动作，按 `HANDOVER_ACTIONS` 顺序 → `missing_action:<action>`（并列入 `missing_actions`）；
2. `backup_ref` 空/全空白 → `backup_ref_missing`；`restore_ref` 空 → `restore_ref_missing`；
   `solution_manifest_ref` 空 → `solution_manifest_ref_missing`；`evidence_refs` 空 list → `evidence_refs_missing`；
3. `restore_verified is False` → `restore_not_verified`；`secrets_rotated is False` → `secrets_not_rotated`。

`ready_for_handover = len(blocked_reasons) == 0`。不检查引用真实存在、不读文件、不执行备份/恢复。

## 4. 错误码

| 模块 | 异常 | `code` | 触发 |
|---|---|---|---|
| capability_matrix | `CapabilityError` | `"invalid"` | 任一结构/类型/取值非法 |
| handover_drill | `HandoverError` | `"invalid"` | 任一结构/类型/取值非法 |

## 5. 边界与未接范围

- 只新增 Boundary 内文件；不改旧 modules / API / store / events / Portal / 前端 / 旧测试 / 旧数据。
- 不落盘、无 CLI；**不执行真实备份/恢复、不接触/不保存密钥**；不伪造证据。
- 门禁不读取任何引用指向的文件/服务，只判定结构字段是否齐全；
- 未齐全的演练/能力矩阵永远不会被判 ready（缺失/失败均进 blocker）。

## 6. 后续计划

- 与 Discovery（TASK-097/098）同风格的版本化持久化（文件优先、不可变版本）与只读/保存 CLI；
- 接入 Handover / Evidence / GoLive 门与 `SolutionManifest`，与 TASK-099 事件账投影衔接；
- 继续保持「不冒充真实演练通过」：真实演练需由客户操作者在场完成，本内核只校验契约。
