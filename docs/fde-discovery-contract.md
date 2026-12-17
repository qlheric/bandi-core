# FDE Discovery 契约内核设计说明（TASK-097）

> 文件：`v2/fde/discovery.py` · 测试：`tests/unit/test_fde_discovery.py` · TASK-097
> 状态：**纯 Domain 契约内核**（未接入 API / Portal / 持久化 / 事件账；不改旧 `models.py` / `store.py` / `api.py` / 前端 / 旧测试 / 旧数据）
> TASK-098 追加：版本化文件存储 + 只读/保存 CLI（见 §8），仍是纯文件、无 DB/API/事件账。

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

## 7. 当前未集成 / 后续计划（TASK-097 时点）

- **未集成**：本模块没有接入 API、Portal、前端、事件账（`v2.fde.events`）、`store.py` 或任何落盘位置；
  也不改变旧 `models.py` 的 `Engagement` / `ARD` / `Evidence` 结构。
- **未落盘**：Brief 数据只以 dict 形式进出，没有持久化、版本迁移或 CLI。
- 后续可选步骤（不在 TASK-097 范围）：Brief 持久化与版本化 → CLI 校验命令 → API 路由接入 →
  与事件账/审计对接 → 在 Portal 显示 blocker 列表。是否实施由后续任务单决定。
- TASK-098 已落地其中前两步（版本化文件存储 + CLI），详见 §8；API / Portal / 事件账对接**仍未做**。

## 8. 版本化存储与 CLI（TASK-098，文件优先 D-031）

> 新增：`save_brief` / `load_brief` / `list_brief_versions` / `latest_brief`（`v2/fde/discovery.py`）
> 与 `scripts/fde_discovery.py`（check / save / show）；测试 `tests/unit/test_fde_discovery_store.py`。
> 仍是**纯文件、无 DB、无 API、无 Portal、不写事件账**；TASK-097 的校验/门禁语义未改。

### 8.1 存储路径与不可变版本

- 路径：`<data_dir>/fde/engagements/<engagement_id>/discovery/brief-<version>.json`
  （如 `brief-1.json`）；只识别无前导零的 `brief-<正整数>.json`，其余文件忽略且不读不删。
- `engagement_id` 必须非空且不含路径分隔符/`..`（经 `fde_store.engagement_dir` 校验，非法 →
  `DiscoveryError(code="invalid")`，不建目录）。
- `version` 必须是 `>=1` 的正整数 int；`bool` / `float` / 字符串 / 路径字符一律 `invalid`。
- **保存前校验**：`validate_brief(brief)`；校验中任何裸 `KeyError`/类型异常统一转
  `DiscoveryError("invalid")`，不裸抛。
- **Engagement 必须存在**：`fde_store.load_engagement` 校验；缺失 → `DiscoveryError("not_found")`，
  **不创建任何目录或文件**。
- **版本不可变**：
  - 已有同版本且 canonical JSON（`sort_keys=True, ensure_ascii=False, indent=2`）相同 →
    幂等返回原路径，**不重写**（mtime 不变）；
  - 内容不同 → `DiscoveryError("version_conflict")`，**不覆盖旧版本、不写临时文件**；
  - 已有文件损坏（坏 JSON/非对象）→ `DiscoveryError("corrupt")`，同样不覆盖。
- **原子写**：`discovery/` 目录按需创建；先写同目录唯一临时文件 `brief-<v>.json.<...>.tmp`，
  再 `replace` 原子替换；失败清理临时文件。写入 UTF-8（`ensure_ascii=False, indent=2, sort_keys=True`）。
- 不写其他文件、不改 Engagement/ARD/证据、不写事件账；`now` 仅为接口兼容接受，不写时间戳。

### 8.2 读取函数

| 函数 | 说明 | 错误码 |
|---|---|---|
| `save_brief(data_dir, brief, *, now=None) -> Path` | 版本化保存（见 8.1） | `invalid` / `not_found` / `version_conflict` / `corrupt` / `io_error` |
| `load_brief(data_dir, engagement_id, version) -> dict` | 读回并 `validate_brief`；返回独立 dict（无共享状态）；缺必需 role 不在此报错 | `invalid` / `not_found` / `corrupt` |
| `list_brief_versions(data_dir, engagement_id) -> list[int]` | 目录不存在 → `[]`；升序；忽略无关文件/坏文件名/子目录 | `invalid` |
| `latest_brief(data_dir, engagement_id) -> tuple[int, dict] \| None` | 无版本 → `None`；最大版本损坏抛 `corrupt`（不静默跳过） | `invalid` / `corrupt` / `not_found` |

`load_brief` / `list_brief_versions` / `latest_brief` 均为只读，不修改目录文件集合或字节；
`discovery/` 目录只在 `save_brief` 时创建。

### 8.3 CLI `scripts/fde_discovery.py`

纯本地文件、无 DB、无网络、不执行 SQL；`check` / `show` 只读不写盘；错误输出 stderr 简短中文、无 traceback。

```bash
# 只读校验：Brief 门禁（可叠加证据分层门）
python scripts/fde_discovery.py check --input brief.json --json
python scripts/fde_discovery.py check --input brief.json --claims claims.json --target mvd --json

# 版本化保存（--engagement 必须与 brief.engagement_id 一致且 Engagement 已存在）
python scripts/fde_discovery.py save --data-dir <dir> --engagement e1 --input brief.json --json

# 读取最新或指定版本
python scripts/fde_discovery.py show --data-dir <dir> --engagement e1 --json
python scripts/fde_discovery.py show --data-dir <dir> --engagement e1 --version 1
```

- `check`：`--claims` 与 `--target` 必须同时给出（或都不给）；`--json` 输出固定含
  `gate` 与 `evidence_gate`（未给 claims 时为 `null`）；非 JSON 摘要只打印门禁布尔与 blocker，
  不回显 Brief 正文。
  - exit `0`：`ready_for_ard` 为 true 且（若给了 evidence_gate）`gate_satisfied` 为 true；
  - exit `1`：校验通过但门禁未通过；
  - exit `2`：文件缺失/坏 JSON/结构非法/参数配对错误。
- `save`：输出路径与 gate（`--json` 为 `{path, engagement_id, version, gate}`）。
  - exit `0`：保存成功（含同内容幂等）；
  - exit `1`：业务冲突（`version_conflict` / `corrupt` / `io_error`）；
  - exit `2`：坏输入 / engagement 不一致 / 未知 engagement / engagement_id 非法。
- `show`：`--json` 返回 `{engagement_id, version, brief, gate}`；非 JSON 仅摘要。
  - exit `0`：成功；exit `1`：尚无任何版本；exit `2`：参数非法 / 不存在 / 损坏。

### 8.4 仍未接的部分

- 未接入 API 路由、Portal、前端、事件账（`v2.fde.events`）；`save` 不写审计/审批/发布，
  也不改 `store.py` 既有 `Engagement`/`ARD`/`Evidence` 文件。
- 旧测试 `tests/unit/test_fde_discovery.py` 的「只导入 stdlib+models、无 open/exec/eval」静态约束保持成立：
  存储实现复用相对导入的 `store` 模块中的 `Path` / `json`，不新增绝对导入。
