# TASK-103　FDE 内部工作台展示 Discovery / 能力矩阵 / 交接演练门禁

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：UI 静态+API/CR 回归 56 passed；fde-ui 构建成功） |
| **_Boundary:**（只许动） | `fde-ui/src/types.ts`、`fde-ui/src/App.tsx`、`fde-ui/src/styles.css`（可选小样式）、`tests/unit/test_fde_gates_ui.py`（新增）、`docs/fde-gates-api.md`（可选说明）、`.handoff/outbox/RESULT-103.md`；另允许忽略的 `fde-ui/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-ui` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `1745f48`；TASK-102 API gates 已验收；TASK-101 存储/CLI 已验收 |
| **_Commit:_**（对应提交） | f96d5c2 |

## 1. 目标

让内部 FDE Workspace 真正看见 TASK-102 的派生门禁状态：Overview/Gate 与 Handover 面板展示 Discovery Brief、岗位能力矩阵、交接恢复演练三项的最新版本、ready/blocked/corrupt/未开始状态与阻塞原因；不把“有文件”“阻塞”或“损坏”显示为通过；不修改客户 Portal。合成数据可用 CLI 生成后人工看界面。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
node --version
git status --porcelain -uall
```

HEAD `1745f48`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改后端/API 契约/旧 readiness/CR 逻辑/客户 `fde-portal`；复用现有视觉结构，不引入新依赖；`npm run build` 必须通过。

### A. `fde-ui/src/types.ts`

1. 新增门禁摘要类型并与 TASK-102 `gates` 响应一致：
   - `GateStatus = 'ready' | 'blocked' | 'corrupt'`；共同字段 `present: true`、`latest_version: number | null`、`status: GateStatus`、`ready: boolean`、`blocked_reasons: string[]`。
   - `DiscoveryGate`: 共同字段 + `missing_required_roles?: string[]`、`outcome_metrics_count?: number`（corrupt 可能缺省）。
   - `CapabilityGate`: 共同字段 + `role_count?: number`、`capability_count?: number`、`passed_count?: number`、`roles_without_passing?: string[]`。
   - `HandoverGate`: 共同字段 + `missing_actions?: string[]`、`evidence_count?: number`。
   - `Gates`: `{discovery: DiscoveryGate | null; capability: CapabilityGate | null; handover: HandoverGate | null}`。
   - `EngagementSummary` 与 `EngagementDetail` 各增 `gates: Gates`。旧字段保留。
### B. `fde-ui/src/App.tsx`

2. 读取 `gates`（允许 `detail.gates ?? { discovery:null, capability:null, handover:null }` 容错，旧响应也不崩）。
3. 在 Overview 的 `GATE / SHADOW` 面板内（或紧邻新增一块，但保持布局紧凑）显示三项门禁：
   - 名称：`Discovery` / `岗位能力` / `交接演练`；
   - `null` → 文案 `未开始` / `未生成`（明确未通过、不能显示 READY/is-ok）；
   - `ready === true && status === 'ready'` → `READY`（绿色/既有 is-ok 样式），可显示 `v<latest_version>`；
   - `status === 'blocked'` → `BLOCKED`（警示色），显示 `blocked_reasons`（可截前 2-3 条或全部紧凑列出，不能隐藏）；
   - `status === 'corrupt'` → `CORRUPT` / 中文“门禁文件损坏”，显示 blocker `gate_file_corrupt`；**绝不算 ready**；
   - 能力可显示 `passed/capability` 计数（若有），交接可显示 `missing_actions`（若有）；Discovery 可显示缺失角色（若有）。
   - 不要凭文件存在、`present`、`latest_version` 判 READY，只认 `ready`+`status` 明确口径。
4. Handover 面板（或现有 HANDOVER 列表）：把“交接恢复演练”作为一项或新增门禁块，按上面相同语义标 `READY`/`未开始`/`BLOCKED`/`CORRUPT`，仅 `ready===true && status==='ready'` 可 is-ok；可显示缺失动作/证据数。现有 GoLivePacket/客户 owner 签字项及 readiness.emergency_overdue 警告保持。
5. 列表页（可选但推荐）：可在每个 row 的 next_action 已由 API 给出“补齐…”反映门禁；不需要大改列表布局。**不改 Portal 客户前端**。
6. 样式：若新增类可加 `styles.css` 小量样式；不能破坏旧布局/移动宽度；不引入依赖。
### C. 新测试 `tests/unit/test_fde_gates_ui.py`

7. 静态守护（读 `fde-ui/src/types.ts`/`App.tsx`）：
   - types 含 `Gates`、`DiscoveryGate`、`CapabilityGate`、`HandoverGate`、三状态、三字段可选 count；`EngagementSummary`/`EngagementDetail` 有 `gates`；
   - App.tsx 引用了三块 `gates.discovery`/`gates.capability`/`gates.handover`（或等价访问）、处理 `null` 未开始、`status === 'blocked'`/`corrupt`、`ready` 与 `blocked_reasons`/`missing_actions` 等；
   - 不得出现把 gate 的 `present` 当 READY / 仅凭 `latest_version` is-ok 的写法（检查关键片段语义，而非脆弱整文件）；
   - 保留旧 `test_cr_policy_surface.py` 等静态契约与构建。
8. 旧 Python 测试全绿；`fde-ui npm run build` exit0。
### D. 文档更新（可选）

9. 可更新 `docs/fde-gates-api.md` 加一行“内部工作台已展示 gates 三块状态（TASK-103）”；不改其它文档。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 UI 静态测试 + CR 静态守护 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_gates_ui.py tests/unit/test_cr_policy_surface.py -q -p no:cacheprovider` | 全绿 |
| 2 | FDE API 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_gate_api.py tests/unit/test_fde_api.py -q -p no:cacheprovider` | 全绿 |
| 3 | FDE UI 构建 | `Set-Location 'G:\Agentwork_v2\fde-ui'; npm run build` | exit 0 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改后端/API/旧 readiness/CR/客户 Portal；不把 NULL/blocked/corrupt 显示成 READY；不隐藏阻塞原因；不引入依赖；不改旧测试断言；不把门禁当真实客户签认；不写 raw token/OTP/key；不改真实数据。
## 5. 回滚

回退 Boundary 到 `1745f48` 并删新测试/回执；构建产物忽略可重建。
## 6. 回执要求

写 `.handoff/outbox/RESULT-103.md`：探针/基线、新增类型/展示位置/三态实现、§3 真实完整输出（含 build）、新测试与修复前会红理由、遗留（未接真实 L3/未接 API 以外）、下次第一件事。禁止写 raw token/OTP/key。
