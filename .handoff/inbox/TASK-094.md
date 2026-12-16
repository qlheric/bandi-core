# TASK-094　事件账投影接入 FDE API 只读 lifecycle（旧数据回退兼容）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：lifecycle/api/events 133 passed；Portal 112 passed） |
| **_Boundary:**（只许动） | `v2/fde/lifecycle.py`、`v2/fde/api.py`、`tests/unit/test_fde_lifecycle.py`、`tests/unit/test_fde_api.py`、`tests/unit/test_fde_events.py`、`.handoff/outbox/RESULT-094.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `579b758`；TASK-089 lifecycle 投影 + TASK-093 事件账内核已验收 |
| **_Commit:_**（对应提交） | 7591e20 |

## 1. 目标

让 D-002/D-039 的事件账开始被真正消费（只读）：FDE API 的 `lifecycle` 对该 Engagement **存在非空合法事件账时优先使用 `events.project_engagement` 的 event_log 投影**；无事件账（或空账）继续走 TASK-089 的 legacy stage 映射（旧数据零迁移、旧测试零变化）。不改 Portal 客户快照/白名单/旧 stage 字段/审批；FDE UI 已消费 `lifecycle`，自动显示事件推导结果。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `579b758`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改事件内核规则（除非发现真 bug 回执说明）；不改 Portal/前端/旧 `models.py`/`store.py`；纯标准库。

### A. `v2/fde/lifecycle.py`

1. 新增 `lifecycle_for_phase(phase_key: str, *, source: str = "event_log") -> dict`（名称可等价）：
   - 输入 phase key（`phase0`..`phase4`）返回与 `lifecycle_for(stage)` **同形状**投影：
     `legacy_stage` 置空 `""`（或按清晰约定）、`source` 为传入值（默认 `"event_log"`）、`internal_phase`/`customer_step` 当前对象、`internal_phases` 五项、`customer_steps` 四项、`internal_index` 0..4、`customer_index` 0..3；
     phase→customer step 映射与 TASK-093 一致：phase0/phase1→requirements、phase2→poc、phase3→privatization、phase4→handover；
   - 未知 phase key：不崩溃，current None、index -1、source 可 `"unknown"`（或保持传入 source? 测试固定；建议未知 source="unknown"）；返回 copies 不泄漏常量引用；`lifecycle_for(stage)` 旧行为完全不变（同 7 个 stage 映射、source="legacy_stage_mapping"）。
2. 导出 `lifecycle_for_phase`（`__all__`）；保持常量/tuple。

### B. `v2/fde/api.py`

3. 新增内部 helper（可 `_engagement_lifecycle(data_dir, engagement)`）：
   - 对给定 raw engagement dict：`eid = engagement.get("engagement_id")`；
   - 用 `v2.fde.events.load_events(data_dir, eid)`（或等价）读取事件账；
   - 若 `events` 非空：`proj = events.project_events(eid, events)`（或 project_engagement）→ `lifecycle_for_phase(proj["internal_phase"]["key"], source="event_log")`；
   - 若 `events` 为空/无日志文件：`lifecycle_for(engagement.get("stage"))`（legacy 映射，source 仍 legacy_stage_mapping）；**不得**因为新建空账/没有事件而改变旧行为；
   - 若日志损坏/校验失败：不静默回退 legacy、不吞异常（让 API 失败，保持 fail-closed；测试可验证抛 `EventLogError`/对应异常？至少在 helper 可直接测或 API 上抛）。若 `load_events` 对不存在 Engagement 抛错但 list/detail 已先加载合法 engagement；保持。
   - `list_engagements(data_dir, ...)` 每项 `lifecycle` 改用 helper；`engagement_detail(data_dir, eid)` 顶层 `lifecycle` 改用 helper；其余字段/排序/权限/查询参数/`engagement` raw dict 键集合不变。
4. 注意 `v2/fde/api.py` 现有 list/detail 的 `data_dir` 是 `Path`（确认转换）；避免循环 import（events 不 import api；api 可顶层/局部 import）。不改 `v2/fde/events.py` 语义。
5. Portal `v2/portal/http_api.py` 不改（客户仍看发布快照的 legacy 映射；事件账未迁移/未进快照，不把内部事件状态暴露给客户）。可在回执/说明注明。

### C. 测试

6. `tests/unit/test_fde_lifecycle.py` 增补：
   - `lifecycle_for_phase` 5 个 phase 的 current/index/customer step 映射、完整列表、source、未知不崩、返回 copies；旧 `lifecycle_for(stage)` 7 stage 不变。
7. `tests/unit/test_fde_api.py` 或 `test_fde_events.py` 增补（不弱化旧断言）：
   - 用 tmp_path/data_dir seed Engagement e1（legacy stage 如 `discovery`/`design`）并调用 `list_engagements`/`engagement_detail`：无事件文件 → `lifecycle.source=="legacy_stage_mapping"` 且旧 stage 映射不变；仅有空/空白文件按损坏?（内核 0 字节视为损坏，请按 TASK-093 真实行为测试：空文件会 EventLogError，不误当无事件；可用不存在文件验证无事件；若手想新增测试空文件抛错也可）。
   - 通过 `events.append_event` 追加合法 phase signoff（如 phase0→phase1 approved，或连续推进到 phase2）→ API `lifecycle.source=="event_log"`、`internal_phase.key=="phase1"/"phase2"`、`customer_index`/`customer_step` 对应、`internal_index` 正确；旧 `engagement.stage` 字段仍原值（不自动改旧字段）；
   - 事件非法/篡改日志：API 调用抛 `EventLogError`（或 helper raise），不得静默 fallback 旧投影/不得返回伪装成功；若损坏时 `list_engagements` 行为清楚（整个请求失败或按既有 API 错误；在回执写明，测试固定）；
   - 事件推进只影响 FDE API，不影响 Portal 客户视图（可用现有 test_portal 或简单确认 `http_api` 未改；如跨模块测试不必要可只静态/回执说明）；旧 API 精确键断言补新字段不破。
8. 旧测试全部绿；不得删除旧 lifecycle/api/events 断言。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 生命周期/事件账/API 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_events.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 生命周期回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `events.py` 规则/哈希/锁；不改 Portal/前端/客户快照/旧 `models.py`/`store.py`；不把事件账为客户可见/不加入客户快照哈希；不迁移旧数据、不改旧 `engagement.stage`；不静默吞掉损坏事件账；不改旧测试断言。
- 不写 raw token/OTP/key 到代码/日志/回执/测试输出。

## 5. 回滚

回退 Boundary 到 `579b758` 并删回执；无数据/旧行为变化。

## 6. 回执要求

写 `.handoff/outbox/RESULT-094.md`：探针/基线、改动文件+关键 diff（helper 选择事件账 vs legacy、API 接入点）、§3 命令真实完整输出、新测试与修复前会红理由、遗留（旧数据迁移/事件账未接 Portal 审批）、下次第一件事。禁止写 raw token/OTP/key。
