# TASK-099　事件账扩展：决策 / 交付物签认 / 采用与交接演练

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：新事件扩展+旧事件账 177 passed；FDE 回归 341 passed） |
| **_Boundary:**（只许动） | `v2/fde/events.py`、`tests/unit/test_fde_event_extensions.py`（新增）、`docs/fde-event-ledger-kernel.md`、`.handoff/outbox/RESULT-099.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `5aacd47`；TASK-093/094/095 事件账内核/投影/对账已验收；TASK-097/098 Discovery 契约已验收 |
| **_Commit:_**（对应提交） | 7c8c538 |

## 1. 目标

按课程启发补齐 D-002/D-039 事件账的交付语义（仍为**独立内核**，不改旧 store/API/Portal/前端/旧日志兼容）：
- 决策事件 `decision.recorded`（continue/adjust/pause/stop）——停止/暂停会阻止继续推进阶段；继续/调整后恢复；stop 永久阻断阶段推进；
- `signoff.recorded` 增加 `deliverable` scope（按交付物 target 记人工确认/驳回，投影当前状态），不改变阶段；补“每环人工确认”的可追溯性；
- `adoption.recorded`（结果指标实际观测/来源/周期/裁决人/证据引用）与 `handover.recorded`（客户操作者亲手完成 use/troubleshoot/restore/train + 证据引用）事件，投影保留记录并显示交接完成门（四动作齐全才算 completed）；不自动判定 adoption 是否达标（交给后续 gate/人工）。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `5aacd47`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；保留现有事件日志格式/哈希链/锁/旧 3 种事件行为不变；旧日志（无新事件）可读、投影兼容；不改旧测试断言；纯标准库。

### A. `v2/fde/events.py`

1. `EVENT_TYPES` 追加：`decision.recorded`、`adoption.recorded`、`handover.recorded`（保留原 `signoff.recorded`/`evidence.recorded`/`evidence.invalidated` 及顺序）。
2. `decision.recorded` payload 校验与投影：
   - 必填 `decision` ∈ `{"continue","adjust","pause","stop"}`、`reason` 非空 str、`owner` 非空 str；可选 `evidence_ref` 非空 str（有则须 str 非空）、`resume_condition` 非空 str（当 decision=="pause" 建议/要求非空？设定：pause 默认要求 `resume_condition` 非空；其它可选）。
   - 追加时校验当前状态：若最新决策已是 `stop` → 任何后续 `decision.recorded` 拒绝（`EventError("project_stopped")`，终态）；若最新是 pause 且新 decision 不是 continue/adjust？可允许 stop；规则写清：pause 后可直接 stop/continue/adjust；不允许同值为 pause 重复（可选）？保持简单：只禁 stop 后续，其它按字段校验。
   - 投影：新增 `decisions` 列表（每项含 sequence/decision/reason/owner/evidence_ref/resume_condition/occurred_at，按追加顺序）、`last_decision`（无→""）、`stopped` bool；`last_decision=="pause"` 时 `phase_advance_blocked=True`；`stop`/pause 时 `signoff.recorded scope=phase decision=approved` 必须被 `append_event`/`project_events` 拒绝（`EventError("phase_advance_blocked")` 或 `project_stopped`；固定错误码 `phase_advance_blocked`；rejected phase signoff 仍可记录？建议 rejected 只记录不推进允许；approved blocked）。stop 之后任何 phase approved → `project_stopped` 或 `phase_advance_blocked`（固定一种，测试）。`continue`/`adjust` 解除 pause 阻断，但若历史已 stop 不可恢复（stop 终态）。决策事件本身不改变 internal_phase；证据事件照旧允许。
3. `signoff.recorded` 扩展 scope：
   - `SCOPES` 增加 `"deliverable"`（合法 scope 集合 `{"phase","ac","go_live","handover","deliverable"}`；未知仍拒绝）。
   - `scope=="deliverable"` 的 payload：`target` 非空（交付物/产出标识，如 `script:v2`/`cover`），`decision` approved/rejected；`actor_email` 可选/非空 str（若给须非空）；记录签认历史；投影新增 `deliverables`: `{target: {"status":"approved"|"rejected","actor_email":...,"sequence":...,"comment":...,"occurred_at":...}}`（后者覆盖前者/最新状态；历史保留在事件日志）；
   - 不影响 phase 推进；旧 ac/go_live/handover/phase 语义保持；`signoff_count` 包含 deliverable；原有字段仍存在。
4. `adoption.recorded` payload：
   - 必填 `metric` 非空 str、`baseline`/`target`/`observed` 为非空 str 或有限数字（bool 不算）、`window` 非空 str、`source` 非空 str、`decision_owner` 非空 str、`evidence_ref` 非空 str；可选 `note` str；
   - 投影 `adoption_records`: list（按追加顺序，含 sequence/metric/baseline/target/observed/window/source/decision_owner/evidence_ref/occurred_at）; `adoption_count`: int。**不自动判定达标/成功率**（`adoption_met` 不提供或恒 None/不猜；不要伪造）。
5. `handover.recorded` payload：
   - 必填 `operator` 非空 str、`performed` 非空 list[str]（每个非空、去重保序、元素必须属于 `HANDOVER_ACTIONS={"use","troubleshoot","restore","train"}`；重复去重或拒绝固定）、`evidence_ref` 非空 str；可选 `note` str；
   - 投影 `handover_records`: list（sequence/operator/performed/evidence_ref/occurred_at）；`handover_required_actions = ("use","troubleshoot","restore","train")`（顺序固定）；`handover_completed`: bool = 至少一条 record 的 performed 集合包含全部四个 required actions；`handover_count`。
   - 不要求一次事件就四动作；可分次记录，只有四动作齐全（同一 record 或累计？设定：任意单条 record 四动作齐全才算，或累计？建议按记录合并累计才合理：多事件/多操作者完成不同动作？课程要求客户人员完成；用单条记录完成四动作更严格。写清选择：`handover_completed` 为**至少一条 record 的 performed 包含全部四动作**；测试固定。此规则避免把不同人的片段误当一人完成；同时可记录部分演练。）
6. 投影默认新增字段（旧日志/无新事件也要有）：
   - `decisions: []`, `last_decision: ""`, `stopped: False`, `phase_advance_blocked: False`
   - `deliverables: {}`
   - `adoption_records: []`, `adoption_count: 0`
   - `handover_records: []`, `handover_count: 0`, `handover_completed: False`
   - 保留原有 internal_phase/customer_step/evidence/signoff_count/last_sequence/last_hash 等；`project_events` 验证/投影对新事件也做一致性校验（如 stop 后 phase signoff 拒绝；篡改/乱序仍拒）。
7. 保持 append-only/哈希链/锁/损坏拒写等所有 TASK-093 保证；`load_events` 对旧日志（没有新类型）正常；新增事件持久化同样带哈希链。

### B. 新测试 `tests/unit/test_fde_event_extensions.py`

8. 覆盖（tmp_path 真实读写，使用现有 helper 思路；可复用 test_fde_events 的 fixture 构造但 import 不依赖其内部）：
   - 旧日志兼容：先按旧事件写日志，load/project 有新增默认字段且旧字段/哈希不变；新事件追加链继续有效、重读一致。
   - decision：4 种合法值/owner/reason；pause 缺 resume_condition 拒绝；未知值/空字段拒绝不写；pause 后 phase approved 被拒（`phase_advance_blocked`）且日志不变，rejected phase 仍可记录？按契约测试；continue/adjust 解锁后 phase1 approved 成功；stop 后 phase approved 拒绝、后续 decision.recorded 拒绝（终态）、证据事件仍可；投影 decisions/last_decision/stopped/blocked 正确；决策不改 phase。
   - deliverable：scope deliverable approved/rejected 记录、投影 deliverables 最新状态与 actor/sequence；再次覆盖更新；不推进 phase；未知 scope 仍拒绝；ac/go_live/handover 旧行为回归。
   - adoption：合法 numeric/str baseline/target/observed；空字段/bool 数字/缺 evidence_ref/未知字段? 拒绝且不写；投影 records/count/不自动结论；多条追加保序。
   - handover：部分动作合法记录但 completed false；四动作齐全一条后 completed true；重复动作去重或拒绝按契约；未知动作/空 performed/缺 evidence_ref 拒绝；多条记录/不同 operator 计数正确；project JSON 可序列化、重复一致；篡改含新类型日志仍 EventLogError。
   - 并发/损坏/旧测试不退化由现有 `test_fde_events.py` 复跑保证。

### C. 文档更新 `docs/fde-event-ledger-kernel.md`

9. 增补新事件类型/payload/投影字段、decision 阻断规则（pause/stop 不自动改阶段、stop 终态）、deliverable 签认不替代 phase、adoption 不自动判达标、handover 四动作齐全才算 completed；保留旧限制（哈希链无法防整文件回滚/截尾、未接入 API/旧数据/迁移）和迁移/边界说明。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新事件扩展测试 + 旧事件账 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_event_extensions.py tests/unit/test_fde_events.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_discovery.py tests/unit/test_fde_index_review.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改旧事件日志/旧记录/哈希规则/锁（只追加新类型/字段/投影）；不改 models/store/API/Portal/前端/旧测试；不自动判定 adoption 达标或伪造指标；不把非 real 证据算作 MVD；不把决定事件当 phase 推进或回退；不删除/覆盖旧事件；不写 raw token/OTP/key。

## 5. 回滚

回退 `v2/fde/events.py`/文档/测试到 `5aacd47` 并删回执；旧事件日志无需迁移（新投影字段默认）。

## 6. 回执要求

写 `.handoff/outbox/RESULT-099.md`：探针/基线、关键 payload/投影/错误码 diff、§3 真实完整输出、新测试与修复前会红理由、未接边界/遗留、下次第一件事。禁止写 raw token/OTP/key。
