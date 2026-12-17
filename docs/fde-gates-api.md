# FDE API 派生 gates 摘要与 next_action 门禁（TASK-102）

> 文件：`v2/fde/api.py` · 测试：`tests/unit/test_fde_gate_api.py`
> 状态：**后端 API 派生字段 + 门禁提示**（只读；UI 已由 TASK-103 接入）
> 依赖：HEAD `2dad028`；TASK-097～101 已验收（Discovery Brief / 能力矩阵 / 交接演练的
> 内核契约与版本化存储均已落盘）。
> TASK-103：内部工作台已展示 gates 三块状态（`fde-ui/src/App.tsx`；静态守护
> `tests/unit/test_fde_gates_ui.py`）；客户 Portal 仍未接入。

## 1. 这单做了什么

`v2/fde/api.py` 的两个只读投影新增派生字段 `gates`：

| 响应 | 位置 | 说明 |
|---|---|---|
| `list_engagements(data_dir)` | 每项新增 `"gates"` | 同一 Engagement 的摘要与详情一致 |
| `engagement_detail(data_dir, eid)` | 顶层新增 `"gates"` | `engagement` raw dict 键集**不变** |

`gates` 是一份**门禁摘要**，不是数据本身：

- 它只回答"这条 gate 现在过没过、卡在哪、涉及多少条"；
- 它**不包含** Brief / Matrix / Drill 的正文、引用内容、证据内容或任何内部路径；
- 它是**只读派生**：不创建目录、不创建锁、不写事件账、不改任何文件、不改内核校验与存储语义。

## 2. 响应形状

```json
{
  "discovery": null,
  "capability": null,
  "handover": null
}
```

三键固定、顺序固定。每块取值：`null`（无文件 / 没有任何版本）或一个对象。

### 2.1 Discovery 块

```json
{
  "discovery": {
    "present": true,
    "latest_version": 2,
    "status": "ready",
    "ready": true,
    "blocked_reasons": [],
    "missing_required_roles": [],
    "outcome_metrics_count": 1
  }
}
```

| 字段 | 语义 |
|---|---|
| `present` | 恒为 `true`（块为 `null` 时不出现该字段） |
| `latest_version` | 最新有效版本号（`discovery.latest_brief`）；损坏时为 `null` |
| `status` | `"ready"` / `"blocked"` / `"corrupt"` |
| `ready` | `evaluate_brief_gate(...)["ready_for_ard"]` 的同值映射 |
| `blocked_reasons` | 门禁 blocker 列表（固定顺序，见 `docs/fde-discovery-contract.md` §6） |
| `missing_required_roles` | 缺失的必需干系人角色（`business_owner` / `real_user` / `data_owner` / `decision_maker` 顺序） |
| `outcome_metrics_count` | 结果指标条数（计数，不含指标正文） |

### 2.2 Capability 块

```json
{
  "capability": {
    "present": true,
    "latest_version": 1,
    "status": "blocked",
    "ready": false,
    "blocked_reasons": ["capability_failed:builder:index_review:cap-1"],
    "role_count": 2,
    "capability_count": 4,
    "passed_count": 1,
    "roles_without_passing": ["builder"]
  }
}
```

| 字段 | 语义 |
|---|---|
| `ready` | `evaluate_matrix(...)["ready"]` 的同值映射 |
| `role_count` / `capability_count` / `passed_count` | 计数（不含矩阵正文） |
| `roles_without_passing` | 没有任何通过能力的角色（按输入 `roles` 顺序） |

### 2.3 Handover 块

```json
{
  "handover": {
    "present": true,
    "latest_version": 1,
    "status": "blocked",
    "ready": false,
    "blocked_reasons": ["missing_action:restore", "restore_not_verified"],
    "missing_actions": ["restore"],
    "evidence_count": 2
  }
}
```

| 字段 | 语义 |
|---|---|
| `ready` | `evaluate_handover_drill(...)["ready_for_handover"]` 的同值映射 |
| `missing_actions` | 未完成的演练动作（`use` / `troubleshoot` / `restore` / `train` 顺序） |
| `evidence_count` | 证据引用条数（不含证据内容） |

## 3. 三种状态语义

| 状态 | 何时 | `ready` | 说明 |
|---|---|---|---|
| （块为 `null`） | 无任何版本文件 | — | **旧 API 行为与 `next_action` 完全不变** |
| `ready` | 最新版本存在且门禁通过 | `true` | 可进入下一步 |
| `blocked` | 最新版本存在但门禁未通过 | `false` | `blocked_reasons` 给出固定顺序的原因 |
| `corrupt` | 文件存在但内容损坏 / 形状非法 | `false` | 见 §3.1，**fail-closed** |

### 3.1 `corrupt` 的统一形状

文件存在但读不出来（坏 JSON、非对象、形状非法、编码非法等，对应内核的
`DiscoveryError` / `CapabilityError` / `HandoverError`）时，该块固定为：

```json
{
  "present": true,
  "latest_version": null,
  "status": "corrupt",
  "ready": false,
  "blocked_reasons": ["gate_file_corrupt"]
}
```

规则：

- **不抛穿**整个列表 / 详情（其它 Engagement、其它两块照常返回）；
- **不把损坏当 ready**（`ready` 恒 `false`）；
- **不泄露**内部文件名、路径或原始正文；
- 三类损坏用**同一个** `gate_file_corrupt` 原因码，调用方按块名区分；
- 最新版本损坏**不静默回退**到旧的 ready 版本（取最大版本，坏了就是坏）；
- 其它**未预期异常不吞**（继续上抛，保持代码 bug 可见）。

## 4. `next_action` 的顺序

`_next_action(...)` 新增可选参数 `gates: dict[str, Any] | None = None`（放在最后，
旧调用不传时行为完全不变）。判定顺序：

1. **Discovery 门禁非空且 `not ready`**（含 blocked / corrupt）→ `补齐 Discovery 门禁`
   —— 优先于旧的 ARD / AC / 证据 / packet / 发布 / 双签分支；
2. 旧逻辑原样：`补 ARD 与 AC` → `锁定 AC/DoD` → `补证据（x/y AC）` →
   `生成 GoLivePacket` → `发布客户版本` → `等待客户验收签字`；
3. **紧急变更复盘逾期**仍优先于新门禁：`补紧急变更复盘（逾期）`；
4. **Capability 非空且 not ready** → `补齐岗位能力验收`；
5. **Handover 非空且 not ready** → `补齐交接恢复演练`；
6. 旧收尾：ready → `进入运营复查`，兜底 `等待客户验收签字`。

要点：

- 只有走到旧 `readiness.ready` 分支（发布 / AC 全批 / Go-live 双签已过 / 紧急变更已复盘）
  才会检查 capability / handover；未到该分支时新门禁**不提前插队**；
- 即使 `readiness.ready` 为 `true`，只要有未通过的能力 / 交接门禁，仍返回对应补齐动作；
- capability 与 handover 都不 ready 时，先提示 capability；补齐后提示 handover；
- `gates=None` / 空 dict / 三块均 `null` 或 ready 时，旧测试结果不变。

## 5. 只读与影响面

- **只读派生**：`latest_*` 只读；不建目录、不建 `events.lock`、不写 `events.jsonl`；
  循环内每个 Engagement 各自读文件，可接受；
- **不改数据**：不改 Engagement / ARD / Evidence / packet / 发布 / 审批 / 快照；
  不改 Discovery / Capability / Handover 内核校验与存储语义；
- **Portal 客户面不受影响**：`v2.portal.http_api.engagement_view` 走已发布快照，
  不经过 `v2.fde.api`，客户看不到内部 gate 摘要；
- **UI 已接入（TASK-103）**：内部工作台 Overview 的 `GATE / SHADOW` 面板展示三块门禁，
  HANDOVER 面板把「交接恢复演练」作为一项；只认 `ready === true && status === 'ready'`
  为 READY，`null` 显示「未开始」，blocked / corrupt 显示原因且绝不显示为通过；
- **未接真实 L3**：gates 只依据本地版本化文件派生，不代表已在 L3 环境实际演练。

## 6. JSON 示例（占位，无敏感数据）

```json
{
  "engagement_id": "demo-e1",
  "next_action": "补齐岗位能力验收",
  "readiness": {"published": true, "ac_ready": true, "go_live_state": "approved",
                "emergency_overdue": false, "ready": true},
  "gates": {
    "discovery": {"present": true, "latest_version": 2, "status": "ready", "ready": true,
                  "blocked_reasons": [], "missing_required_roles": [],
                  "outcome_metrics_count": 1},
    "capability": {"present": true, "latest_version": 1, "status": "blocked", "ready": false,
                   "blocked_reasons": ["role_without_passing:builder"],
                   "role_count": 2, "capability_count": 4, "passed_count": 1,
                   "roles_without_passing": ["builder"]},
    "handover": {"present": true, "latest_version": 1, "status": "blocked", "ready": false,
                 "blocked_reasons": ["missing_action:restore", "restore_not_verified"],
                 "missing_actions": ["restore"], "evidence_count": 2}
  }
}
```

损坏时的完整形状（该块**只含**这五个键，不带任何计数）：

```json
{
  "discovery": {"present": true, "latest_version": null, "status": "corrupt",
                "ready": false, "blocked_reasons": ["gate_file_corrupt"]},
  "capability": null,
  "handover": null
}
```

## 7. 测试覆盖

`tests/unit/test_fde_gate_api.py`（22 项）：

- 无 gate 文件：三块 `null`、旧字段 / `next_action` 不变、只读不建文件；
- Discovery：blocked / ready / 版本推进 / `next_action` 优先级 / 不压过 emergency overdue；
- Capability & Handover：摘要形状、计数、blocker；`_next_action` 顺序与 `gates=None` 兼容；
- 损坏：三类坏文件 → `corrupt` 形状、不崩列表、不误当 ready、互不影响、不泄露路径正文、
  未知文件忽略、多版本取最大、最大版本损坏不回退；
- 卫生：JSON 可序列化、摘要无正文、`detail["engagement"]` 键集不变。

反向验证（手侧亲跑）：把 `v2/fde/api.py` 回退到基线 `2dad028` 后，
本文件 **20 failed / 2 passed**；恢复后 **22 passed**。

内部工作台侧（TASK-103）：`tests/unit/test_fde_gates_ui.py`（13 项）做静态守护 ——
types 的 `Gates` / 三块类型 / 三状态 / 可选计数、App 的 READY 唯一口径
（`ready === true && status === 'ready'`）、`null` 显示未开始、blocked / corrupt 必显示原因、
`present` / `latest_version` 不得作为通过依据、列表页门禁提示不改栅格、样式四态齐全。
