# FDE Discovery 契约内核设计说明（TASK-097）

> 文件：`v2/fde/discovery.py` · 测试：`tests/unit/test_fde_discovery.py` · TASK-097
> 状态：**纯 Domain 契约内核**（未接入 API / Portal / 持久化 / 事件账；不改旧 `models.py` / `store.py` / `api.py` / 前端 / 旧测试 / 旧数据）

## 1. 课程来源与本项目落点

本模块把 **FDE（Forward Deployed Engineer）工程师训练营**课程中「发现阶段」的方法论
（进场地图 / PSF / 目标约定 / PoC 与 MVD 证据分层）落成**可测试、可配置的内部契约**：

- 课程内容只是工程方法的**参考素材**，不是官方规范或标准；本契约是本项目内部的约定，
  字段、取值、门禁规则都写在 `v2/fde/discovery.py` 的常量里，可按项目需要调整。
- 本单只交付**内核**：三个纯函数 + 常量 + 异常。不落盘、不建表、不动事件账，
  也不改现有 `Engagement` / `ARD` / `Evidence` 对象或任何 API/Portal。
- 目的：后续 Brief 进入 ARD 前，用同一个门禁函数做检查；证据分层门为后续
  MVD/Shadow/Production 的推进提供统一判定。

## 2. 五份进场地图（Brief 的 `maps`）

进入 ARD 之前，Discovery Brief 必须带齐五份地图：

| 地图 | 字段 | 关键内容 |
|---|---|---|
| 干系人 | `stakeholders` | `role`（见下）、`name`、`responsibility` |
| 业务流程 | `process` | `steps`、`exceptions`、`pain_points`（均为 `list[str]`，可为空但 gate 要求 `steps` 有非空项） |
| 系统与数据 | `systems_data` | `systems`（`name`/`interface`/`owner`）与 `data_sources`（`name`/`authoritative`/`fields`/`quality`/`access_owner`/`update_mode`） |
| 风险与权限 | `risk_permissions` | `data_level`（复用 `DATA_LEVELS`：L1/L2/L3）、`allowed_scope`、`prohibited`、`human_review`、`rollback` |
| 价值与决策 | `value_decision` | `metrics`、`decision_owner`、`continue_criteria`、`stop_conditions`、`pause_conditions` |

### 2.1 必填干系人

- 角色全集：`STAKEHOLDER_ROLES = ("business_owner","real_user","data_owner","it_system","risk_security","decision_maker","other")`
- 必填角色（固定顺序）：`REQUIRED_STAKEHOLDER_ROLES = ("business_owner","real_user","data_owner","decision_maker")`
  即：业务负责人、真实使用者、数据解释/责任人、最终裁决人。
- 同一角色可以有多人；缺必填角色**不在 `validate_brief` 报非法**，而是 `evaluate_brief_gate` 的 blocker
  （`stakeholder_missing:<role>`）。

## 3. PSF 与 AI 适用性

`psf` 三格 + AI 适用性：

- `specific`：`who` / `task` / `frequency` / `consequence` 全部非空字符串（校验期强制）。
- `valuable`：`time` / `quality` / `revenue` / `risk` / `adoption` 五个 key 必须齐全且都是字符串
  （可为空）；gate 要求**至少一项非空**（否则 `psf_valuable_missing`）。
- `feasible`：`data` / `technology` / `system` / `security` / `people` / `time` 六个 key 必须齐全，
  全部为 bool；任一 `false` 即阻塞，blocker 为 `psf_feasibility_false:<key>`（按 `FEASIBILITY_KEYS` 顺序）。
- `ai_fit`：`"suitable"` 或 `"not_suitable"`；`not_suitable` 即阻塞（`psf_ai_not_suitable`）；
  `ai_fit_reason` 必须是非空字符串。

## 4. 结果约定与停止/暂停条件

- `value_decision.metrics`：至少一条（gate 为空则 `outcome_metrics_missing`）；
  每条含 `name` / `baseline` / `target` / `source` / `window` / `decision_owner`，
  值可以是**非空字符串或有限数字**（bool 不算数字；float 拒绝 NaN/Inf）；`name` 唯一。
- `decision_owner` 非空；`continue_criteria` / `stop_conditions` / `pause_conditions` 均为 `list[str]`。
- 结构上三个条件列表都必须存在（可为空）；**停止条件（`stop_conditions`）非空是 gate 硬条件**
  （为空 → `stop_conditions_missing`）；`pause_conditions` 暂定可空，不阻塞。

## 5. 证据分层门（累积 + real-only）

`evaluate_evidence_gate(claims, target)`：

- 层级（由低到高）：`EVIDENCE_TIERS = ("poc","mvd","shadow","production")`
- 来源：`EVIDENCE_SOURCES = ("synthetic","desensitized_replay","real")`
- 目标 `target` 的必需层级为 **累积前缀**：
  - `poc` → `["poc"]`
  - `mvd` → `["poc","mvd"]`
  - `shadow` → `["poc","mvd","shadow"]`
  - `production` → `["poc","mvd","shadow","production"]`
- 接受规则：claim 的 `valid is True`，并且：
  - `tier == "poc"`：任何 source 都可接受；
  - `tier` 为 `mvd` / `shadow` / `production`：**必须 `source == "real"`**；
    `desensitized_replay` / `synthetic` 不能充当这些层的通过证据。
- 不在目标必需层级内的 claim 不参与判定（忽略，不列入 rejected）。
- 必需层级内的 claim 判定：
  - `valid` 非 True → 拒绝，`reason = "invalid"`；
  - `valid is True` 且层级非 poc 且 `source != "real"` → 拒绝，`reason = "source_not_real_for_tier"`；
  - 其余 → 接受，ref 记入 `accepted_by_tier[tier]`（按首次出现顺序去重）。
- `missing`：必需层级中尚无被接受证据的 tier（按顺序）；`gate_satisfied = (missing == [])`。

## 6. 接口

### 6.1 `validate_brief(data) -> None`

- 输入：JSON 可序列化 dict（见 §2–§4 结构）。
- 通过返回 `None`；非法抛 `DiscoveryError(message, code="invalid")`。
- 顶层未知键忽略（向前兼容）；`format_version == 1`；`engagement_id` 非空 str；
  `version` 为 >=1 的 int（bool 不算）；嵌套对象/list 类型严格；字符串不得全空白；
  `maps.risk_permissions.data_level` 必须 ∈ L1/L2/L3；重复 metric `name` 非法；
  `psf.ai_fit` 必须 ∈ `AI_FIT_VALUES`。
- 错误 message 仅含**字段路径与原因**（如 `problem.statement: 必须是非空字符串`），不回显用户正文。

### 6.2 `evaluate_brief_gate(brief) -> dict`

先调用 `validate_brief`（非法即抛错）。纯函数、不改输入、JSON 可序列化。返回固定字段：

```json
{
  "ready_for_ard": true,
  "blocked_reasons": [],
  "stakeholder_roles_present": ["business_owner", "real_user", "data_owner", "decision_maker"],
  "missing_required_roles": [],
  "outcome_metrics_count": 1,
  "psf": {"specific": true, "valuable": true, "feasible": true, "ai_fit": true},
  "psf_feasibility_failed": []
}
```

`blocked_reasons` 顺序固定：

1. `stakeholder_missing:<role>`（按 `REQUIRED_STAKEHOLDER_ROLES` 顺序）
2. `process_steps_missing`（`process.steps` 无非空项）
3. `systems_missing`（`systems == []`）
4. `authoritative_data_source_missing`（无 `authoritative == True` 的 data_source）
5. `outcome_metrics_missing`（`metrics == []`）
6. `stop_conditions_missing`（`stop_conditions` 无非空项）
7. `psf_valuable_missing`（`psf.valuable` 五项全为空字符串）
8. `psf_feasibility_false:<key>`（按 `FEASIBILITY_KEYS` 顺序）
9. `psf_ai_not_suitable`（`ai_fit == "not_suitable"`）

`ready_for_ard = (len(blocked_reasons) == 0)`；`stakeholder_roles_present` 为实际出现的角色
（按 `STAKEHOLDER_ROLES` 顺序去重）。

### 6.3 `evaluate_evidence_gate(claims, target) -> dict`

- `claims`：`list[dict]`，每项 `tier` / `source` / `valid`（bool）/ `ref`（非空 str），可选 `note`（str）；
  未知额外键忽略；坏形状/非 list/未知 tier 或 source/`valid` 非 bool/`ref` 空 → `DiscoveryError("invalid")`。
- `target`：必须是 `EVIDENCE_TIERS` 之一，否则 `DiscoveryError("invalid")`。
- 返回固定字段：

```json
{
  "target": "mvd",
  "gate_satisfied": true,
  "required_tiers": ["poc", "mvd"],
  "accepted_by_tier": {"poc": ["p1"], "mvd": ["m1"], "shadow": [], "production": []},
  "missing": [],
  "rejected_claims": []
}
```

`accepted_by_tier` 固定含四个 tier key；目标之外层级为空 list。`rejected_claims` 每项仅含
`tier` / `source` / `ref` / `reason`。纯函数、不改输入、确定性。

## 7. 当前未集成 / 后续计划

- **未集成**：本模块没有接入 API、Portal、前端、事件账（`v2.fde.events`）、`store.py` 或任何落盘位置；
  也不改变旧 `models.py` 的 `Engagement` / `ARD` / `Evidence` 结构。
- **未落盘**：Brief 数据只以 dict 形式进出，没有持久化、版本迁移或 CLI。
- 后续可选步骤（不在 TASK-097 范围）：Brief 持久化与版本化 → CLI 校验命令 → API 路由接入 →
  与事件账/审计对接 → 在 Portal 显示 blocker 列表。是否实施由后续任务单决定。
