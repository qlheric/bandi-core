# TASK-102　FDE API 派生 gates 摘要与 next_action 门禁

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：API gate+旧 API 36 passed；FDE/Portal 503 passed） |
| **_Boundary:**（只许动） | `v2/fde/api.py`、`tests/unit/test_fde_api.py`、`tests/unit/test_fde_gate_api.py`（新增）、`docs/fde-gates-api.md`（新增）、`.handoff/outbox/RESULT-102.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `2dad028`；TASK-097～101 已验收；用户“按你推荐继续” |
| **_Commit:_**（对应提交） | 3a56514 |

## 1. 目标

把已落盘的 Discovery Brief、岗位能力矩阵、交接演练通过 **FDE API 的派生摘要** 暴露给内部工作台，并让 `next_action` 依据门禁状态给出下一步；**没有对应文件时保持旧行为**，损坏门禁文件中 fail-closed 显示 blocked/corrupt，不崩整个列表；不改旧 ARD/stage/审批/Portal/客户快照/数据。
本单只改后端 API + 测试/文档；UI 由下一单接入。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `2dad028`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改 discovery/capability/handover 内核校验/存储；不改 store/events/Portal/前端/旧测试断言；纯标准库。

### A. `v2/fde/api.py`

1. 新增内部 helper（或等价）为每个 Engagement 生成派生 `gates` dict（对 list 每项和 detail 顶层都加）：
```
"gates": {
  "discovery": None | {
    "present": true, "latest_version": <int>, "status": "ready"|"blocked"|"corrupt",
    "ready": <bool>, "blocked_reasons": [...固定顺序...],
    "missing_required_roles": [...], "outcome_metrics_count": <int>
  },
  "capability": None | {
    "present": true, "latest_version": <int>|null,
    "status": "ready"|"blocked"|"corrupt", "ready": <bool>, "blocked_reasons": [...],
    "role_count": <int>, "capability_count": <int>, "passed_count": <int>, "roles_without_passing": [...]
  },
  "handover": None | {
    "present": true, "latest_version": <int>|null,
    "status": "ready"|"blocked"|"corrupt", "ready": <bool>, "blocked_reasons": [...],
    "missing_actions": [...], "evidence_count": <int>
  }
}
```
- 无文件/没有任何版本：对应值 `None`（旧 API 行为/下一步不变）。
- 有版本：读取**最新版本**（discovery.latest_brief / capability.latest_capability_matrix / handover.latest_handover_drill），调用相应 `evaluate_*`；ready 用 `ready_for_ard`/`evaluate_matrix()["ready"]`/`ready_for_handover` 映射成共同 `ready`；`status = "ready" if ready else "blocked"`；`blocked_reasons` 来自对应 gate；附上述 counts/lists（`missing_required_roles`、`roles_without_passing`、`missing_actions` 等；无则空 list）。
- 文件存在但磁盘内容损坏/形状非法（DiscoveryError/CapabilityError/HandoverError 的 `corrupt`/`invalid` 等读取/校验失败）：**不得抛穿整个列表/详情**；返回 `{"present": True, "latest_version": None, "status":"corrupt", "ready": False, "blocked_reasons": ["gate_file_corrupt"]}`（该三类统一；不包含内部文件名/路径/正文；不得当 ready）；其它未预期异常不要吞（继续上抛，保持代码 bug 可见）。
- 版本只有最新有效；不要包含整份 Brief/matrix/drill 正文/证据内容；摘要仅列引用计数/ID 列表；JSON 可序列化。
- `list_engagements(data_dir)` 每项新增 `"gates"`；`engagement_detail` 顶层新增 `"gates"`；`engagement` raw dict/其它字段/排序不变。
- 性能：每个 engagement 读取文件可接受；不要写入锁/事件账/文件（只读；`latest_*` 只读）。
### B. `next_action` 门禁

2. `_next_action` 增加可选参数 `gates: dict[str, Any] | None = None`（放最后，旧调用无 gates 行为完全不变）：
   - 若 `gates` 的 discovery 非空且 `not ready`（包括 blocked/corrupt）→ 返回 `"补齐 Discovery 门禁"`（优先于旧的 ard None 等）；
   - 否则旧逻辑按原顺序：ard None→`"补 ARD 与 AC"`；not locked→`"锁定 AC/DoD"`；covered<total→`"补证据（x/y AC）"`；packet None→生成；未发布→发布；未双签→等待；
   - emergency overdue 仍优先：如果 readiness.emergency_overdue → `"补紧急变更复盘（逾期）"`（在等待客户签字通过后才到分支；保持原来的优先于 capability/handover）；
   - 然后若 `gates.capability` 非空且 not ready → `"补齐岗位能力验收"`；
   - 再若 `gates.handover` 非空且 not ready → `"补齐交接恢复演练"`；
   - 否则 ready→`"进入运营复查"` / 兜底原样。
   - `gates=None`/空 dict 或三项均 None/ready 时，旧测试的 next_action 结果不变。
   - 注意顺序：只有到了原 readiness.ready 分支（发布/ac_ready/go_live approved/emergency 已过）才检查 capability/handover；即使现有 readiness.ready True，如果有未通过能力/交接门也返回补齐动作。若 capability 和 handover 都不 ready，capability 先提示；补齐后 handover 再提示。
3. list/detail 调用 `_next_action(..., gates=gates)`；其余调用点（如 tests）保持默认。
### C. 测试

4. 新 `tests/unit/test_fde_gate_api.py`（seed Engagement e1，使用 TASK-097～101 的保存函数写临时 data_dir；需要 ARD/packet/readiness 的旧 helper 可参考 test_fde_api/test_portal_readiness）：
   - 无 gate 文件：list/detail `gates == {"discovery":None,"capability":None,"handover":None}`，所有旧 next_action/字段不变；无锁/文件创建（只读）。
   - Discovery：保存 blocked brief（缺真实用户/psf false/缺 metrics 等）→ detail.gates.discovery present/latest_version/status blocked/ready false/blocked_reasons/missing_required_roles/outcome_metrics_count 正确；next_action（无 ARD）为 `"补齐 Discovery 门禁"`；保存 version2 ready→summary ready true/status ready/blockers[]；next_action 回旧 `"补 ARD 与 AC"`；list 同样反映最新。
   - Capability：保存 blocked matrix（某能力 failed / 某 role 无通过）→ summary blocked/false/counts/failed?（按 schema 输出 roles_without_passing 等）/blocked_reasons；保存 ready 版本→ready true；`_next_action` 直接传构造 readiness（ready True, emergency_overdue False）与 gates：capability blocked→`补齐岗位能力验收`；capability ready + handover blocked→`补齐交接恢复演练`；两者 ready→`进入运营复查`；capability blocked 且 emergency_overdue→仍`补紧急变更复盘（逾期）`；gates=None→旧结果。
   - Handover：保存部分动作/缺 refs/false bool 的 drill→blocked summary/missing_actions/evidence_count；完整 drill→ready true；损坏文件（写 `brief-1.json` 坏 JSON / `matrix-1.json` 坏形状 / `drill-1.json` 坏形状）→对应 summary `status="corrupt"`/ready False/blocked_reasons `["gate_file_corrupt"]`/latest_version None，其它 gates 不受影响，列表/详情不崩、不把损坏当 ready、next_action 对应补齐/D discovery；未知/多余文件忽略；多个版本取最大。
   - API 返回 JSON 可序列化；gates 摘要不含 Brief/Matrix/Drill 正文/敏感字段；`engagement_detail` raw `engagement` 键集不变；现有旧测试保持。
5. 现有 `tests/unit/test_fde_api.py` 如精确键断言/gates 字段需更新（只增字段/必要适配，不弱化旧断言）；其它旧测试全绿。
### D. 文档 `docs/fde-gates-api.md`

6. 说明 `gates` 三块响应形状/null/blocked/corrupt 语义、next_action 顺序、只读派生不改数据、Portal 客户面不受影响、未接 UI（下一单）、未接真实 L3；给 JSON 示例（占位无敏感数据）。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 API gate 测试 + 旧 FDE API | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_gate_api.py tests/unit/test_fde_api.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE/Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_discovery.py tests/unit/test_fde_discovery_store.py tests/unit/test_fde_gate_store.py tests/unit/test_fde_events.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_models.py tests/unit/test_portal_http.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 discovery/capability/handover 内核/存储语义；不改旧 models/store/events/Portal/前端/旧测试断言（必要新增字段除外）；不改旧 stage/ARD/审批/快照；不把损坏/未过门禁显示 ready；不吞未预期异常；不写任何文件；不写 raw token/OTP/key；不泄露正文/路径在 gates。
## 5. 回滚

回退 Boundary 到 `2dad028` 并删新测试/文档/回执；API 回到无 gates 行为；数据未变。
## 6. 回执要求

写 `.handoff/outbox/RESULT-102.md`：探针/基线、key diff（gates helper/next_action 顺序/损坏处理）、§3 真实完整输出、新测试与修复前会红理由、遗留（UI 未接）、下次第一件事。禁止写 raw token/OTP/key。
