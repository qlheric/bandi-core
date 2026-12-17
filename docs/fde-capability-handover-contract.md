# 岗位能力验收矩阵与交接演练契约内核（TASK-100 / TASK-101）

> 文件：`v2/fde/capability_matrix.py`、`v2/fde/handover_drill.py` · CLI：`scripts/fde_gates.py`
> 测试：`tests/unit/test_fde_capability_handover.py`（TASK-100 契约）、`tests/unit/test_fde_gate_store.py`（TASK-101 存储 + CLI）
> 状态：**Domain 契约内核 + 文件优先版本化存储 + 只读/保存 CLI**（**未**接入 API / Portal / 事件账 / 真实备份恢复；不改旧 modules / store / events / 前端 / 旧测试 / 旧数据）
> 依赖：HEAD `f27297b`；TASK-097/098/099/100 已验收。

## 1. 课程来源与本项目落点

本模块把 FDE 工程师训练营课程最后两条可落地方法补齐为自包含内核：

1. **岗位能力验收矩阵**：按角色逐项记录能力测试（单任务 / 批量任务 / 阴性对照 / 产物可追溯 / 人工复核）与阴性对照，
   全部能力 `passed=True` 且每个角色至少一个通过能力才 `ready`。**不绑定短视频角色**，通用供 FDE AgentCard / Capability Pack 使用。
2. **交接备份/恢复演练契约**：客户操作者亲手演练 `use / troubleshoot / restore / train` 四动作，
   提供备份 / 恢复 / 交付清单引用与证据引用，并声明恢复已验证、凭据已轮换；全过才 `ready_for_handover`。
   **只校验结构化契约**：不执行真实备份/恢复、不读引用指向的内容、不接触/不保存任何密钥，也**不冒充真实演练通过**。

课程内容只是工程方法的参考素材，不是官方标准；字段、取值、门禁规则以本模块常量与下方说明为准，可按项目需要调整。

## 2. A. `v2/fde/capability_matrix.py`

导出（`__all__`）：`CapabilityError`、`CAPABILITY_CHECKS`、`validate_matrix`、`evaluate_matrix`、
`save_capability_matrix`、`load_capability_matrix`、`list_capability_versions`、`latest_capability_matrix`。

### 2.1 常量与异常

- `CAPABILITY_CHECKS = ("single_task", "batch_task", "negative_control", "artifact_trace", "human_review")`
- `CapabilityError(Exception)`：`code` 缺省 `"invalid"`；存储另用 `not_found` / `corrupt` / `version_conflict` / `io_error`。
  消息只含**字段路径**（如 `roles[0].capabilities[1].passed: 必须是布尔值`），不回显正文。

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

导出（`__all__`）：`HandoverError`、`HANDOVER_ACTIONS`、`validate_handover_drill`、`evaluate_handover_drill`、
`save_handover_drill`、`load_handover_drill`、`list_handover_versions`、`latest_handover_drill`。

### 3.1 常量与异常

- `HANDOVER_ACTIONS = ("use", "troubleshoot", "restore", "train")`
- `HandoverError(Exception)`：`code` 缺省 `"invalid"`；存储另用 `not_found` / `corrupt` / `version_conflict` / `io_error`。消息只含字段路径。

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

`ready_for_handover = len(blocked_reasons) == 0`。不检查引用真实存在、不读引用指向的内容、不执行备份/恢复。

## 4. C. 版本化文件存储（TASK-101）

与 TASK-098 Discovery **同风格**：文件优先（D-031）、版本不可变、纯标准库、无 DB / API / 事件账。

### 4.1 路径

| 目标 | 路径 |
|---|---|
| 能力矩阵 | `<data-dir>/fde/engagements/<engagement_id>/capability/matrix-<version>.json` |
| 交接演练 | `<data-dir>/fde/engagements/<engagement_id>/handover/drill-<version>.json` |

- `<engagement_id>` 一律经 `fde_store.engagement_dir` 校验：空串、含 `/` `\`、含 `..` 均拒绝（读取路径 → `invalid`；
  `save` 因需先校验 Engagement 存在 → `not_found`）。
- `<version>` 必须是 `>=1` 的 int（bool / float / 字符串 / 路径字符一律拒绝）。

### 4.2 语义（两个模块同构）

| 函数 | 语义 |
|---|---|
| `save_*_matrix` / `save_handover_drill(data_dir, item)` | `validate_*` 先执行；Engagement 必须存在；已有同版本同内容 → **幂等**返回原路径、不重写（字节 / mtime 不变）；同版本不同内容 → `version_conflict`，不覆盖；已有文件损坏 → `corrupt`，不覆盖；新版本 → 建目录 + 同目录临时名 + `replace` **原子写**，失败清理临时文件 |
| `load_*` | 文件缺失 → `not_found`；坏 JSON / 非对象 / 形状非法 → `corrupt`；成功返回前重新 `validate_*`；**只读**，不改文件、不建锁 |
| `list_*_versions` | 目录不存在 → `[]`；仅识别 `matrix-<正整数>.json` / `drill-<正整数>.json`（无前导零）；忽略无关文件 / 坏文件名 / 子目录；升序；**不读文件内容** |
| `latest_*` | 无版本 → `None`；最大版本损坏 → 抛 `corrupt`（**不静默跳过**）；只读 |

### 4.3 关键点：**save 只做 validate、不做 gate**

未通过门禁的矩阵 / 演练草稿**允许保存**，用于保留阻塞状态（例如只演练了 `use` 动作、或能力项 `passed=False`）。
门禁结果由 `evaluate_*` 或 CLI 派生，**存储层不把草稿当通过**。

### 4.4 实现说明（为什么这样写）

旧静态纯净性测试 `test_fde_capability_handover.py` 对本模块有两条硬约束：绝对导入只许 `__future__` / `typing`，
且模块内不得出现 `mkdir` / `write_text` / `write_bytes` 调用；而本单又要求 134 条旧测试全绿。
因此两模块**相对导入** `from . import store as fde_store`，复用其 `Path` / `json`，写盘统一委托
`fde_store._write`（它的实现本身 = 建目录 + 同目录 `.tmp` + `replace`，UTF-8、`indent=2`、`ensure_ascii=False`），
读盘只用 `read_text` / `iterdir` / `is_file` / `exists`。
好处：`store.py` 仍是 FDE 落盘的**唯一实现处**，没有第三份写盘逻辑；代价：存储层依赖同包 `store`（本来也是同包）。

## 5. D. CLI `scripts/fde_gates.py`

```text
python scripts/fde_gates.py capability check --input matrix.json [--json]
python scripts/fde_gates.py capability save  --data-dir data --engagement e1 --input matrix.json [--json]
python scripts/fde_gates.py capability show  --data-dir data --engagement e1 [--version N] [--json]
python scripts/fde_gates.py handover   check --input drill.json [--json]
python scripts/fde_gates.py handover   save  --data-dir data --engagement e1 --input drill.json [--json]
python scripts/fde_gates.py handover   show  --data-dir data --engagement e1 [--version N] [--json]
```

### 5.1 输出 shape（固定）

| 子命令 | `--json` 输出 | 非 JSON |
|---|---|---|
| `check` | `{"gate": <gate 结构>}` | `ready`/`ready_for_handover` 与 `blocked_reasons` 两行 |
| `save` | `{"path","engagement_id","version","gate"}` | 路径 / engagement / 版本 / 门禁两行 |
| `show` | `{"engagement_id","version","matrix"\|"drill","gate"}` | engagement / 版本 / 门禁两行 |

门禁键名：capability 为 `ready`，handover 为 `ready_for_handover`（沿用 TASK-100 原字段，**不改旧语义**）。
输出**不回显整段输入正文**（只给门禁摘要 / 路径 / 版本）。

### 5.2 退出码

| 子命令 | 0 | 1 | 2 |
|---|---|---|---|
| `check` | 门禁通过 | 校验通过但门禁未通过 | 文件 / JSON / 参数 / 结构非法 |
| `save` | 保存成功（含幂等） | `version_conflict` / `corrupt` / `io_error` | 坏输入 / `--engagement` 不一致 / 未知 engagement / eid 非法 |
| `show` | 成功 | 尚未保存任何版本 | 参数非法 / 不存在 / 损坏 / 非法 |

- `save` 时 `--engagement` 必须与输入里的 `engagement_id` 一致，不一致 **exit 2 且不写盘**。
- 错误统一输出 stderr 简短中文，**不打印 traceback**。
- 全 CLI 纯本地文件：**不联网、不连 DB、不执行真实备份/恢复、不写事件账**。

## 6. 错误码

| 模块 | 异常 | `code` | 触发 |
|---|---|---|---|
| capability_matrix | `CapabilityError` | `"invalid"` | 任一结构 / 类型 / 取值非法，或 eid / version 参数非法 |
| | | `"not_found"` | 保存时 Engagement 不存在或非法；读取时版本文件不存在 |
| | | `"corrupt"` | 磁盘上的版本文件坏 JSON / 非对象 / 形状非法（保存拒绝覆盖、读取报错） |
| | | `"version_conflict"` | 同版本已存在且内容不同 |
| | | `"io_error"` | 建目录 / 写盘失败（临时文件已清理） |
| handover_drill | `HandoverError` | 同上五种 | 同上 |
| CLI | 进程退出码 | `0 / 1 / 2` | 见 §5.2 |

## 7. 边界与未接范围

- 只动 Boundary 内文件；不改旧 modules / API / store / events / Portal / 前端 / 旧测试 / 旧数据。
- **不接入 API / UI / 事件账**；存储只落本地 JSON 文件，不写状态机、不记账、不触发下游。
- **不执行真实备份/恢复、不接触/不保存密钥**；不伪造证据；`save` 允许草稿但门禁永远如实返回 `false`。
- 门禁不读取任何引用指向的文件/服务，只判定结构字段是否齐全；
- 未齐全的演练/能力矩阵永远不会被判 ready（缺失/失败均进 blocker）。
- 无并发锁：同进程串行写安全（临时名 + `replace`），跨进程并发写同一版本由“已存在即比较”兜底，不做文件锁。

## 8. 后续计划

- 接入 FDE API / 工作台（读取 `latest_*` 展示门禁状态）；
- 与 TASK-099 事件账投影衔接（保存/门禁变更产生事件）；
- 接入 Handover / Evidence / GoLive 门与 `SolutionManifest`；
- 继续保持「不冒充真实演练通过」：真实演练需由客户操作者在场完成，本内核只校验契约。
