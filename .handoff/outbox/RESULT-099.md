# RESULT-099　事件账扩展：决策 / 交付物签认 / 采用与交接演练

## 1. 探针 / 基线（亲跑输出）

命令（Git Bash 等价）：
```bash
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
git log --oneline -1
```

真实输出（开工时）：
```
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-099.md
?? fde-portal/review-receipts/
?? fde-ui/review-receipts/
5aacd47 docs(handoff): 验收 TASK-098
```

基线符合：工作目录 `G:/Agentwork_v2`，HEAD `5aacd47`；未跟踪仅 TASK-099 与既有 review-receipts（未读未改未提交）。

## 2. 改动文件（仅 Boundary）

| 文件 | 变更 |
|---|---|
| `v2/fde/events.py` | 修改：追加 3 种事件类型 + `signoff` 新增 `scope=deliverable` + 投影新增决策/交付物/采用/交接字段；旧 3 种事件行为/哈希/锁/格式未变 |
| `tests/unit/test_fde_event_extensions.py` | 新增：84 条测试（含 parametrize 展开） |
| `docs/fde-event-ledger-kernel.md` | 修改：新增 §10 扩展事件说明与 §5/§6/§7 增补；保留原 §1–§9 旧限制与迁移/边界说明 |
| `.handoff/outbox/RESULT-099.md` | 本回执 |

未改旧测试 `tests/unit/test_fde_events.py`；未改 models/store/api/Portal/前端/旧事件日志；未读/改/提交 review-receipts；未 commit/push。工具副产品：`__pycache__/`（被 .gitignore 忽略，豁免清单允许）。

### 关键 diff 摘要（`v2/fde/events.py`）

**常量**
- `EVENT_TYPES` 保留原 3 种及顺序，追加 `decision.recorded`、`adoption.recorded`、`handover.recorded`。
- `SIGNOFF_SCOPES` = `("phase", "ac", "go_live", "handover", "deliverable")`。
- 新增 `DECISION_VALUES = ("continue", "adjust", "pause", "stop")`、`HANDOVER_ACTIONS = ("use", "troubleshoot", "restore", "train")`；`__all__` 增导出 `SIGNOFF_SCOPES` / `DECISION_VALUES` / `HANDOVER_ACTIONS`。

**`decision.recorded`**（`_apply_decision`）
- payload 必填 `decision ∈ DECISION_VALUES`、`reason` 非空 str、`owner` 非空 str；可选 `evidence_ref` 非空 str、`resume_condition` 非空 str（`decision=="pause"` 时必填非空）；未知字段拒绝。
- 状态校验：最新决策为 `stop` → 任何后续 `decision.recorded` 拒绝 `EventError("project_stopped")`（终态）；否则按字段校验，pause 后可 stop/continue/adjust，不特禁重复 pause。
- 阻断：`scope=phase decision=approved` 时最新决策 `stop` → `project_stopped`；最新 `pause` → `phase_advance_blocked`；`rejected` phase 任何状态仍可记录（只记历史）。continue/adjust 解除 pause 阻断；stop 不可恢复。
- 决策不改 `internal_phase`/`customer_step`/`phase_index`；不改 `engagement.json`；证据事件照旧允许。
- 投影新增：`decisions`（list，含 sequence/decision/reason/owner/evidence_ref/resume_condition/occurred_at，按追加顺序）、`last_decision`（无→""）、`stopped`（bool）、`phase_advance_blocked`（bool，pause/stop 为 True）。

**`signoff.recorded` scope=deliverable**（`_apply_signoff`）
- 新增 `deliverable` 合法 scope；`target` 非空作为交付物标识；`actor_email` 可选非空；`comment`/`evidence_ref` 仍按旧规则；未知 scope/未知字段仍拒。
- 投影新增 `deliverables: {target: {"status","actor_email","sequence","comment","occurred_at"}}`，同 target 后覆盖前（最新状态）；历史留在事件日志；`signoff_count` 计入 deliverable；不推进 phase；ac/go_live/handover/phase 旧语义不变。

**`adoption.recorded`**（`_apply_adoption`）
- 必填 `metric`/`window`/`source`/`decision_owner`/`evidence_ref` 非空 str；`baseline`/`target`/`observed` 为非空 str 或有限数字（int/float，非 bool，拒 NaN/±inf，手写判断未引入 `math` 导入）；可选 `note` str；未知字段拒绝。
- 投影新增 `adoption_records`（含 sequence/metric/baseline/target/observed/window/source/decision_owner/evidence_ref/note/occurred_at）与 `adoption_count`；**不提供 `adoption_met` 或任何达标结论**。

**`handover.recorded`**（`_apply_handover`）
- 必填 `operator` 非空 str、`performed` 非空 list[str]（元素非空、须 ∈ `HANDOVER_ACTIONS`，**重复去重保序**）、`evidence_ref` 非空 str；可选 `note` str；未知字段拒绝。
- 投影新增 `handover_records`（含 sequence/operator/performed/evidence_ref/note/occurred_at）、`handover_required_actions`（`["use","troubleshoot","restore","train"]`）、`handover_count`、`handover_completed`（bool）。
- **完成门固定口径**：`handover_completed = 任何一条 record 的 performed 集合包含全部四动作`；不跨记录/跨操作者累计（测试固定）。

**默认字段 / 兼容**：旧日志/无新事件投影同样输出 `decisions: []`、`last_decision: ""`、`stopped: false`、`phase_advance_blocked: false`、`deliverables: {}`、`adoption_records: []`、`adoption_count: 0`、`handover_records: []`、`handover_count: 0`、`handover_completed: false`、`handover_required_actions: [...]`；原 internal_phase/customer_step/evidence/signoff_count/last_sequence/last_hash 等不变。`_validate_events`/`_apply_event` 对新事件同样做哈希链/语义校验，`project_events` 对合成链中的语义违规（pause 后 phase approved、stop 后 decision/phase approved）也拒绝。

## 3. 验收判据真实输出（Git Bash，权限白名单形式 `.venv/Scripts/python.exe -m pytest`）

### 判据 1：新事件扩展测试 + 旧事件账
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_event_extensions.py tests/unit/test_fde_events.py -q -p no:cacheprovider
```
输出：
```
........................................................................ [ 40%]
........................................................................ [ 81%]
.................................                                        [100%]
177 passed in 4.20s
```
（旧 `test_fde_events.py` 93 passed + 新 `test_fde_event_extensions.py` 84 passed）

### 判据 2：FDE 回归
```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_discovery.py tests/unit/test_fde_index_review.py -q -p no:cacheprovider
```
输出：
```
........................................................................ [ 21%]
........................................................................ [ 42%]
........................................................................ [ 63%]
........................................................................ [ 84%]
.....................................................                    [100%]
341 passed in 1.62s
```
附加（不在判据表但被新字段影响面覆盖）：`test_fde_event_reconcile.py` 36 passed（in 1.03s）。

### 判据 3：边界与卫生
```bash
git status --porcelain -uall
```
输出：
```
 M docs/fde-event-ledger-kernel.md
 M v2/fde/events.py
?? .handoff/inbox/TASK-099.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_event_extensions.py
```
仅 Boundary 文件（`v2/fde/events.py`、`tests/unit/test_fde_event_extensions.py`、`docs/fde-event-ledger-kernel.md`、本回执）+ 既有未跟踪 TASK-099 与 review-receipts（未读未改）。未 commit/push。

## 4. 新测试与「修复前会红」理由（反向对照）

- 修复前（`5aacd47` 的 `events.py`）：没有 `DECISION_VALUES`/`HANDOVER_ACTIONS`，`SIGNOFF_SCOPES` 无 `deliverable`，`EVENT_TYPES` 无 3 种新类型（追加即 `unknown_event_type`），投影无新增字段（`KeyError`），`_apply_signoff` 不接受 pause/stop 阻断与 deliverable。新测试必然大面积变红。
- 反向对照真跑（仓外临时目录 `fde099_neg_*`，复制 `v2/` + 用 `git show 5aacd47:v2/fde/events.py` 替换基线 + 复制新测试，跑完 `shutil.rmtree` 自删，输出 `tmp removed: True`）：
```
returncode= 1
PASSED tests/unit/test_fde_event_extensions.py::test_deliverable_signoff_validation
83 failed, 1 passed in 2.19s
```
（唯一通过的 `test_deliverable_signoff_validation` 只断言一批非法 deliverable payload 被拒绝 → 基线把 `deliverable` 当非法 scope 拒绝，恰好满足否定断言；非肯定性行为，不算漏测。）
- 实现后：新测试 84 passed，旧 `test_fde_events.py` 93 passed 无回归；`test_fde_event_reconcile.py` 36 passed。首次写测试后曾用一次内联 Python 精确替换修掉测试文件里两处笔误（一行无效断言、一处条件表达式嵌套），已核对替换命中且仅改该两处；无其它修复轮次。

## 5. 遗留项 / 未接边界

- 新事件类型与投影字段仅在事件账内核生效；**未接入** API / Portal / 前端 / 旧 store；未迁移旧数据（与既有独立内核边界一致）。
- 哈希链无法防整文件回滚/截尾的边界不变（见文档 §7）；新事件同样带链但同受此限。
- 决策不自动改阶段、adoption 不自动判达标、handover 完成门单条记录口径（不跨记录累计）均按契约写死并有测试。
- 未 commit/push（按契约）。

## 6. 下次接着做什么（建议下一步）

1. 下单一可把 `events` 新投影（`deliverables`/`decisions`/`handover_completed`）接入只读 API/Portal 视图（仍不写旧 stage），先在 `event_reconcile` 报告里补充这些新字段的对账项。
2. 或在 API 层为 `decision.recorded`/`signoff deliverable`/`handover.recorded` 提供写入路由（需新任务单明确权限/审计边界）。
