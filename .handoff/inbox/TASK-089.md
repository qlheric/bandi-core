# TASK-089　生命周期口径统一：客户四步 / 内部五段投影（D-043）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：生命周期+FDE API 26 passed；Portal 回归 184 passed；两前端构建成功） |
| **_Boundary:**（只许动） | `v2/fde/lifecycle.py`（新增）、`v2/fde/api.py`、`v2/portal/http_api.py`、`fde-ui/src/types.ts`、`fde-ui/src/App.tsx`、`fde-portal/src/types.ts`、`fde-portal/src/App.tsx`、`tests/unit/test_fde_lifecycle.py`（新增）、`tests/unit/test_fde_api.py`、`tests/unit/test_portal_http.py`、`tests/unit/test_portal_releases.py`、`tests/unit/test_portal_static.py`、`.handoff/outbox/RESULT-089.md`；另允许忽略的 `fde-ui/dist/**`、`fde-portal/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui`/`fde-portal` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `daf9022`；用户明确开发阶段自行做测试实验、无外部输入可保留关闭继续 |
| **_Commit:_**（对应提交） | 88d1194 |

## 1. 目标

按 D-043 把两个前端仍显示的旧“七段”交付阶段统一成：**客户 4 步（需求拆解与边界 → 2 周真实 POC → 私有化与灰度 → 移交与周会运营）** + **内部 5 段（Phase 0 准入清障 → Phase 1 需求/边界 → Phase 2 真实 POC → Phase 3 私有化+灰度 → Phase 4 移交+运营）**。
本单只做兼容投影：保留存储中旧 `Engagement.stage` 值与校验（不改数据/governance/旧测试 fixture），新增唯一投影模块并由 FDE API / Portal API 下发给两端；明确 `source="legacy_stage_mapping"`，**不声称已由签认事件推导**（D-002/D-039 的事件账仍为后续技术债）。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `daf9022`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改 `v2/fde/models.py` 的 STAGES/Engagement 校验（保持旧数据可读）。不改审批/Portal 权限/发布字段白名单（lifecycle 是 API 响应派生字段，不进快照 payload 哈希）。

### A. 新模块 `v2/fde/lifecycle.py`（唯一映射源）

1. 定义 D-043 常量（顺序固定）：
   - `CUSTOMER_STEPS` 4 项，key 建议 `requirements`, `poc`, `privatization`, `handover`，label 分别为 `需求拆解与边界`、`2 周真实 POC`、`私有化与灰度`、`移交与周会运营`，short `S1..S4`。
   - `INTERNAL_PHASES` 5 项，key 建议 `phase0`..`phase4`，label 分别为 `Phase 0 准入清障`、`Phase 1 需求/边界`、`Phase 2 真实 POC`、`Phase 3 私有化+灰度`、`Phase 4 移交+运营`，short `P0..P4`。
2. 旧 `stage` → 投影映射（确定性）：
   - `draft` → phase0 + requirements
   - `discovery` → phase1 + requirements
   - `design` → phase1 + requirements
   - `build` → phase2 + poc
   - `prove` → phase2 + poc
   - `go_live` → phase3 + privatization
   - `operate` → phase4 + handover
3. `lifecycle_for(stage: str | None) -> dict`（名称可等价）返回 JSON 可序列化：
   `{"legacy_stage": stage or "", "source": "legacy_stage_mapping", "internal_phase": {...}|None, "customer_step": {...}|None, "internal_phases": [...全部5项...], "customer_steps": [...全部4项...], "internal_index": int(-1未知), "customer_index": int(-1未知)}`；
   每个 phase/step 对象 `{key,label,short}`；未知/None stage 不崩、两个 current 为 None、index -1、source 可 `"unknown"` 或仍 legacy 标注但不得抛错。列表返回副本/不可变结构防止调用方改常量（tuple 常量 + 输出 list[dict]）。
4. 不写盘/不读文件；纯函数；不依赖 Portal。导出 `__all__`。

### B. API 投影

5. `v2/fde/api.py`：
   - `list_engagements` 每个 item 新增 `"lifecycle": lifecycle_for(engagement.get("stage"))`；
   - `engagement_detail` 顶层新增 `"lifecycle": lifecycle_for(engagement.get("stage"))`（不改内部 `engagement` raw dict 键集合，避免破坏旧测试/契约）。
6. `v2/portal/http_api.py::engagement_view` 顶层新增 `"lifecycle": lifecycle_for(engagement_stage)`（stage 取客户已发布 payload 的 `engagement.stage`；无发布安全壳时取安全壳 engagement stage；未知/缺失也不崩）。**不得把 lifecycle 加进 `build_snapshot_payload` 或快照哈希**（旧快照 sha/批准绑定不变；测试守护发布快照 canonical sha 不因 lifecycle 改变）。其它客户响应字段不变。

### C. 两前端只消费新投影，不再显示旧七段

7. `fde-ui/src/types.ts`：新增 `LifecycleStep`/`LifecycleProjection` 类型（字段同 API）；`EngagementSummary`/`EngagementDetail` 增 `lifecycle: LifecycleProjection`。`Stage` 原始类型保留兼容可不显示。
8. `fde-ui/src/App.tsx`：
   - 删除/停用旧 `STAGES` 七段标签（draft/discovery/design/build/prove/go_live/operate）在列表/阶段条/头部的展示；改用 `item.lifecycle.internal_phases` / `internal_index` 渲染内部五段阶段条与当前短码/标签；列表行显示当前内部 phase 标签（或 customer step 作副标签可选），Overview 可展示当前客户步骤（`lifecycle.customer_step.label`）作为辅助，但旧七段不得再出现于 UI 文案。
   - 保持现有视觉结构/布局/其它 TASK-073/088 readiness 逻辑不变；不新增依赖。
9. `fde-portal/src/types.ts`：`EngagementView` 增 `lifecycle: LifecycleProjection`（同样类型）。
   `fde-portal/src/App.tsx`：Overview 的“交付阶段”条改用客户四步 `view.lifecycle.customer_steps` + `customer_index`（移除旧七段 `STAGES` 数组/展示），当前步高亮与已完成态按 index；未知 index=-1 给空/未知提示不崩；其它页面/readiness/审阅批准逻辑不动。
10. 静态测试中如断言旧阶段标签/常量，更新为新四步/五段，不能留旧七段 UI 兜底。

### D. 测试

11. 新 `tests/unit/test_fde_lifecycle.py`：
    - 7 个旧 stage 的映射逐项断言（D-043 客户步+内部段+index）；常量顺序/label/short；返回 copies（改返回列表不改常量）；未知/None 不崩；`source=="legacy_stage_mapping"`；
    - API：seed 若干不同 stage 的 Engagement，`fde_api.list_engagements/detail` 含正确 `lifecycle` 且旧 `engagement` 字段未变；`engagement_view`（seed 发布快照）顶层含 `lifecycle`；**构建快照前后 canonical sha/current_snapshot_sha 不受 lifecycle 影响**（发布快照 payload 中不含 lifecycle 键）。
12. 更新 `test_fde_api.py`、`test_portal_http.py`/`test_portal_releases.py`/`test_portal_static.py` 中因新增字段的精确键断言（只增字段，不删安全断言）；静态断言两端前端使用 `internal_phases`/`customer_steps`/`internal_index`/`customer_index` 且 `fde-portal` 不再出现旧七段 `STAGES` 文案列表（draft/discovery/design/build/prove/go_live/operate 作为阶段 UI 数组）；保留无外链/localStorage/console 等旧断言。
13. 两前端构建成功；旧测试全绿。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新生命周期 + FDE API 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 回归 + 静态 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py tests/unit/test_portal_approvals.py tests/unit/test_portal_readiness.py -q -p no:cacheprovider` | 全绿 |
| 3 | 两前端构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build`；`Set-Location 'G:\Agentwork_v2\fde-portal'; npm run build` | 均 exit 0 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `v2/fde/models.py` STAGES/Engagement schema、不迁移旧数据、不破坏旧快照/批准 SHA；不把 lifecycle 写进客户快照 payload/白名单；不删除/弱化既有测试断言。
- 不声称阶段已由签认事件推导（source 必须明确 legacy 映射）；不改审批/权限/审计/CR；不改 `docs`（除回执）。
- 不写 raw token/OTP/key 到代码/日志/回执/测试失败输出。

## 5. 回滚

回退 Boundary 到 `daf9022` 并删除新模块/测试/回执；无数据迁移。

## 6. 回执要求

写 `.handoff/outbox/RESULT-089.md`：探针/基线、改动文件+关键 diff（映射表/API 字段/两前端替换位置）、§3 命令真实完整输出（两前端 build）、新测试与修复前会红理由、遗留项（事件账推导仍后续）、下次第一件事。禁止写 raw token/OTP/key。
