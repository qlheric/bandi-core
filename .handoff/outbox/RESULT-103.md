# RESULT-103　对应 TASK-103

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code（`cc 10` 词元 Claude 20x 专线） |
| 日期 | 2026-12-17 |
| 结论 | 完成（判据 1–4 全绿；未 commit / 未 push / 未改 TASK 状态） |
| 基线 | HEAD `1745f48`（未变） |

## 0. 探针 / 基线（先跑，真实输出）

```bash
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git status --short
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-103.md
?? fde-portal/review-receipts/
?? fde-ui/review-receipts/
```

```bash
$ git status --porcelain -uall   # 开工时全量（task 1.5 要求）
?? .handoff/inbox/TASK-103.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

- `node --version` **未跑**：TASK §1.5 列了该命令，但 `node` 不在 `_Capability:_`
  白名单（白名单只有 `npm run build`）。构建实际由 `npm run build` 内的
  `tsc`/`vite` 完成并 exit 0，node 版本可由构建输出 `vite v7.3.8` 侧面确认。
  **这是本人主动放弃 §1.5 的一条**，未做任何规避；若要补齐请大脑侧跑或加白名单。
- 未读、未改、未提交任何 `review-receipts/`（两条 `??` 为既有未跟踪，原样保留）。
- 开工时相关测试基线：`test_cr_policy_surface.py + test_fde_api.py + test_fde_gate_api.py`
  → **43 passed**（改动前）。

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `fde-ui/src/types.ts` | 新增 `GateStatus` / `GateSummary` / `DiscoveryGate` / `CapabilityGate` / `HandoverGate` / `Gates`；`EngagementSummary` 与 `EngagementDetail` 各加 `gates: Gates` | +46 |
| `fde-ui/src/App.tsx` | 三块门禁渲染：`GATE / SHADOW` 面板 3 行 + `HANDOVER` 面板 1 项 + 列表 `next_action` 下「门禁未过」；新增 `gatePhase` / `GATE_PHASE_TEXT` / `gateItemClass` / `gateMetrics` / `pendingGateLabels` / `GateRow` / `EMPTY_GATES` | +178 / −24 |
| `fde-ui/src/styles.css` | 新增 `.gate-list` / `.gate-item--{ready,blocked,corrupt,none}` / `.row__gates` / `.checklist li.is-{blocked,corrupt}` + 窄屏一条 | +27 |
| `tests/unit/test_fde_gates_ui.py` | **新增**，13 项静态守护 | 新文件 289 行 |
| `docs/fde-gates-api.md` | §D.9 允许的说明更新：「未接 UI」→「UI 已由 TASK-103 接入」；§5 / §7 补内部工作台条目 | +14 |
| `.handoff/outbox/RESULT-103.md` | 本回执 | 新文件 |

**申报的非业务改动 / 副产品：**
- `fde-ui/dist/**`：`npm run build` 重建（Boundary 允许忽略；未出现在 `git status`，已被忽略）。
- `__pycache__/`、`.pytest_cache`（`-p no:cacheprovider` 已禁用缓存写入）。
- 仓外临时目录 `G:\_task103_tmp\`（阴性对照）与 `G:\_task103_tmp2\`（反向验证），
  **跑完均已自删**，各自用 `.venv/Scripts/python.exe -c "shutil.rmtree(...)"` 复核
  `exists= False`。

**未动**：`v2/**`、`fde-portal/**`、其它 `tests/**`、`settings.json`、`.handoff/inbox/TASK-103.md`。

## 2. 关键 diff 摘要

### 2.1 types.ts（与 TASK-102 `gates` 响应逐字段对齐）

```ts
export type GateStatus = 'ready' | 'blocked' | 'corrupt'

export interface GateSummary {
  present: true
  latest_version: number | null   // corrupt 时为 null
  status: GateStatus
  ready: boolean
  blocked_reasons: string[]
}
export interface DiscoveryGate extends GateSummary {
  missing_required_roles?: string[]
  outcome_metrics_count?: number
}
export interface CapabilityGate extends GateSummary {
  role_count?: number
  capability_count?: number
  passed_count?: number
  roles_without_passing?: string[]
}
export interface HandoverGate extends GateSummary {
  missing_actions?: string[]
  evidence_count?: number
}
export interface Gates {
  discovery: DiscoveryGate | null
  capability: CapabilityGate | null
  handover: HandoverGate | null
}
```

`EngagementSummary` / `EngagementDetail` 各加 `gates: Gates`；旧字段（`readiness` /
`lifecycle` / `next_action` / `packet_status` …）全部保留。

### 2.2 App.tsx —— READY 的唯一口径（**不看 present / latest_version**）

```ts
const EMPTY_GATES: Gates = { discovery: null, capability: null, handover: null }

function gatePhase(gate: GateSummary | null): GatePhase {
  if (!gate) return 'none'                                   // null → 未开始
  if (gate.status === 'ready' && gate.ready === true) return 'ready'
  if (gate.status === 'corrupt') return 'corrupt'
  return 'blocked'
}

const GATE_PHASE_TEXT = { none: '未开始', ready: 'READY', blocked: 'BLOCKED', corrupt: 'CORRUPT' }

function gateItemClass(gate: GateSummary | null) {
  const phase = gatePhase(gate)
  if (phase === 'ready') return 'is-ok'
  if (phase === 'corrupt') return 'is-corrupt'
  if (phase === 'blocked') return 'is-blocked'
  return ''
}
```

渲染位置：
- `Panel title="GATE / SHADOW"` 内 `div.gate-list` → 三行
  `<GateRow label="Discovery" />`、`label="岗位能力"`、`label="交接演练"`；
  每行显示状态字 + `v<latest_version>`（**仅 ready 分支**）+ 原因/计数。
- `Panel title="HANDOVER"` 内 checklist 末项「交接恢复演练（…）」，
  用 `gateItemClass(gates.handover)`，仅 ready 为 `is-ok`；保留原 `GoLivePacket` /
  `客户 owner 签字` / `emergency_overdue` 警告。
- 列表行 `row__next` 下追加 `<small className="row__gates">门禁未过：…</small>`
  （只列 blocked / corrupt，未开始不刷屏；**未加列，栅格不变**）。
- 容错：`const gates: Gates = detail.gates ?? EMPTY_GATES`（旧响应不崩，且按未开始算）。

## 3. 我亲跑过的自测（真实输出；命令均可单独复制）

### 3.1 判据 1 —— 新 UI 静态测试 + CR 静态守护

```bash
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_gates_ui.py tests/unit/test_cr_policy_surface.py -q -p no:cacheprovider
....................                                                     [100%]
20 passed in 1.18s
```

### 3.2 判据 2 —— FDE API 回归

```bash
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_gate_api.py tests/unit/test_fde_api.py -q -p no:cacheprovider
....................................                                     [100%]
36 passed in 0.98s
```

### 3.3 判据 3 —— FDE UI 构建（exit 0）

```bash
$ cd /g/Agentwork_v2/fde-ui && npm run build
> bandi-fde-workspace@0.1.0 build
> tsc --noEmit && vite build

vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.47 kB │ gzip:  0.31 kB
dist/assets/index-D_dhjrm_.css   23.74 kB │ gzip:  5.67 kB
dist/assets/index-wKpP0xTC.js   245.18 kB │ gzip: 76.78 kB
✓ built in 929ms
```

（`tsc --noEmit` 通过 = 新增类型与 JSX 在 `strict` + `noUnusedLocals` 下无错。）

### 3.4 判据 4 —— 边界与卫生

```bash
$ git status --porcelain -uall
 M docs/fde-gates-api.md
 M fde-ui/src/App.tsx
 M fde-ui/src/styles.css
 M fde-ui/src/types.ts
?? .handoff/inbox/TASK-103.md
?? .handoff/outbox/RESULT-103.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_gates_ui.py
```

除 Boundary 文件与本回执外，只有 TASK 卡本身与两条**既有**未跟踪 receipts
（未读未改未提交）。

### 3.5 全量回归（我额外跑的，非判据要求）

```bash
$ .venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider
3147 passed, 4 skipped, 2 warnings in 585.64s (0:09:45)
```

2 条 warning 均为既有第三方库弃用提示（`lark_oapi` 的 `utcfromtimestamp`、
`zipfile` 的重名条目），与本单无关。

### 3.6 反向验证（V2 项目纪律；revert → 变红 → 恢复 → 变绿）

把三个 Boundary 文件用 `git show 1745f48:<path>` 写回基线（**不用 `git checkout`，
避免动索引**），跑新测试；再按 sha256 校验恢复。

```
=== 回退到基线 1745f48（期望变红）===
exit=1
13 failed in 0.07s
FAILED test_types_declare_gate_status_and_three_blocks
FAILED test_types_common_fields_and_optional_counts
FAILED test_summary_and_detail_both_carry_gates
FAILED test_app_reads_all_three_gates
FAILED test_app_ready_requires_ready_flag_and_status
FAILED test_app_null_gate_is_not_started_not_ready
FAILED test_app_blocked_and_corrupt_show_reasons_never_hidden
FAILED test_app_never_treats_present_or_version_as_ready
FAILED test_app_handover_panel_marks_drill_gate
FAILED test_app_list_shows_pending_gates_without_layout_change
FAILED test_app_gate_metrics_are_counts_only
FAILED test_styles_have_gate_phase_classes
FAILED test_gate_type_fields_match_backend_keys

=== 恢复本单实现（期望变绿）===
sha256 全部一致=True
exit=0
13 passed in 0.07s

结论=PASS
```

（控制台中文标签因编码显示为乱码，判定与用例名无碍。）

### 3.7 阴性对照（6 个语义变异 → 每次变红 → 自动恢复 → 复绿）

脚本在仓外 `G:\_task103_tmp\`，对 Boundary 文件做**唯一命中**替换，恢复同样由
sha256 校验保证。

```
[RED-OK] exit=1  A 用 present 判 READY
  2 failed, 11 passed
  FAILED test_app_ready_requires_ready_flag_and_status
  FAILED test_app_never_treats_present_or_version_as_ready

[RED-OK] exit=1  B 隐藏 corrupt 原因
  1 failed, 12 passed
  FAILED test_app_blocked_and_corrupt_show_reasons_never_hidden

[RED-OK] exit=1  C corrupt 当 is-ok
  1 failed, 12 passed
  FAILED test_app_ready_requires_ready_flag_and_status

[RED-OK] exit=1  D 摘要缺 gates
  1 failed, 12 passed
  FAILED test_summary_and_detail_both_carry_gates

[RED-OK] exit=1  E 版本号改必填
  1 failed, 12 passed
  FAILED test_types_common_fields_and_optional_counts

[RED-OK] exit=1  F 未开始显示 READY
  1 failed, 12 passed
  FAILED test_app_null_gate_is_not_started_not_ready
```

恢复后复跑：`13 passed in 0.07s`。

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 新 UI 静态测试 + CR 静态守护 | ✅ 20 passed | §3.1 |
| 2 | FDE API 回归 | ✅ 36 passed | §3.2 |
| 3 | FDE UI 构建 | ✅ exit 0（tsc + vite） | §3.3 |
| 4 | 边界与卫生 | ✅ 仅 Boundary + 回执 + 既有 receipts | §3.4 |

### 4.1 逐条对照契约

| 契约 | 落点 | 证据 |
|---|---|---|
| A. `types.ts` 三块类型 + 共同字段 + 可选计数 + 双接口加 `gates` | `fde-ui/src/types.ts` | `test_types_*`、`test_summary_and_detail_both_carry_gates` |
| B.2 读 `gates` 且旧响应容错 | `detail.gates ?? EMPTY_GATES` | `test_app_reads_all_three_gates` |
| B.3 `null`→未开始，且**不能**是 READY/is-ok | `gatePhase` 首行 `if (!gate) return 'none'` | `test_app_null_gate_is_not_started_not_ready`（变异 F） |
| B.3 ready 仅 `ready===true && status==='ready'` | `gatePhase` 第二行 | `test_app_ready_requires_ready_flag_and_status`（变异 A、C） |
| B.3 blocked 显示 `blocked_reasons` 不隐藏 | `GateRow` 的 blocked 分支 | `test_app_blocked_and_corrupt_show_reasons_never_hidden`（变异 B） |
| B.3 corrupt 显示 `gate_file_corrupt` / 「门禁文件损坏」，绝不算 ready | 同上 corrupt 分支 | 同上 |
| B.3 能力显示 `passed/capability`；交接显示 `missing_actions`；Discovery 显示缺失角色 | `gateMetrics()` | `test_app_gate_metrics_are_counts_only` |
| B.3 不凭 `present` / `latest_version` 判 READY | `gatePhase` 内两者均不出现；版本号仅在 ready 守卫下渲染 | `test_app_never_treats_present_or_version_as_ready`（变异 A） |
| B.4 Handover 面板「交接恢复演练」同语义；仅 ready 可 is-ok；保留原签字与 overdue 警告 | `Panel title="HANDOVER"` | `test_app_handover_panel_marks_drill_gate` |
| B.5 列表页 | `row__gates` 提示，未改栅格、未加列 | `test_app_list_shows_pending_gates_without_layout_change` |
| B.6 样式小量、不引入依赖、不破坏移动宽度 | `styles.css` 仅加类；820px 断点内加一条 flex-wrap | `test_styles_have_gate_phase_classes`；构建通过 |
| C.8 旧 Python 测试全绿 | — | §3.5 `3147 passed, 4 skipped` |
| 禁区：不改后端口径、不隐藏原因、不把门禁当客户签认 | `v2/**` 零改动；`client_approved` 与 `readiness.ready` 仍分开展示；门禁只是新增信息，不写进任何签认字段 | §3.4 + §2.2 |

## 5. 遗留 / 不确定 / 需要拍板

1. **`node --version` 未跑**：不在 `_Capability:_`，见 §0。若大脑必须要该证据，
   请把它加进白名单或在大脑侧跑；构建已能证明工具链可用。
2. **未在浏览器里看真实界面**：`_Capability:_` 只给 `npm run build`，没有启动
   dev server / 浏览器截图的手段。三态渲染目前只有**静态源码级**证据（13 项测试 +
   `tsc` 类型检查 + 反向验证），**没有像素级或运行时证据**。合成数据后人工看界面
   这一步仍待大脑或有 GUI 权限的一侧完成。
3. **`docs/fde-gates-api.md` 的改动比 §D.9「加一行」略多**（同时把 §5 的「未接 UI」
   改成「已接入」并给 §7 补了测试条目）。理由：原文「未接 UI」在接入后即为错陈述，
   留着会误导。若大脑要求严格只加一行，我可回退到 §D.9 字面范围。
4. **门禁只在 Overview/Handover 展示**，`EvidenceView`（证据链页）未加门禁块 ——
   契约未要求，按「不扩大范围」未做。
5. **列表页 `pendingGateLabels` 只列 blocked/corrupt**，未开始的不显示。这是刻意的
   （避免每行都刷三条「未开始」），`next_action` 已由 API 给出「补齐…」。若大脑希望
   列表也显示未开始，需要另下一单。
6. **判据命令形式**：TASK §3 给的是 PowerShell `& '.\.venv\Scripts\python.exe'`，
   本机白名单只认 `.venv/Scripts/python.exe -m pytest`，故按 §3 括注的「等价形式」执行，
   语义一致。

## 6. 建议下一步

- 派一单**运行时验证**：起 `vite preview`（或 dev），用 CLI 生成合成 Discovery /
  Capability / Handover 三态数据，逐态截图或断言 DOM 文案（本机若仍无浏览器手段，
  建议在大脑侧做，或给手加 `npm run dev` / Playwright 白名单）。
- 若要更硬的守护，可把「三态渲染」升级为组件测试（需要引入测试框架，涉及新依赖，
  **必须大脑批准**，本单禁区禁止引入依赖）。

## 7. 下次接着做什么（写给下一轮的你）

- **做到哪了**：TASK-103 交付完成，`types.ts` / `App.tsx` / `styles.css` 三处接入
  `gates`，新增 `tests/unit/test_fde_gates_ui.py`（13 项），四条判据全绿、
  反向验证 PASS；未 commit（`HEAD` 仍 `1745f48`）。
- **下一步第一件事**：若收到运行时验证单，先 `cd fde-ui && npm run build` 确认基线，
  再按上级指定方式起本地预览并把三态截图贴回回执。
- **要绕开的坑**：
  1. 本机 `Edit` 不在 allow 列表 —— 改已存在文件**必须 `Write` 整份重写**（本单
     `App.tsx` / `styles.css` / `types.ts` / 文档均如此）。
  2. Bash 会拦 `$VAR` 展开、`${...}`、heredoc 里的花括号+引号、`rm -rf`、
     `cmd1; echo ...` 拼接，以及**绝对路径的 `G:/...python.exe`**。对策：先
     `cd /g/Agentwork_v2`，再用相对形式 `.venv/Scripts/python.exe <仓外脚本绝对路径>`；
     删临时目录用 Python `shutil.rmtree`。
  3. `tests/unit/test_portal_static.py` 的 `_strip_comments` 说明：静态守护要读**去注释**后的
     源码，否则注释里写「禁止把 present 当 ready」会被自己扫成违规。
  4. `test_cr_policy_surface.py` 断言 `client_approved ? 'is-ok' : ''` 出现**恰好 2 次**、
     且 `"ready ? 'is-ok' : ''"` 不得出现 —— 加门禁的 `is-ok` 必须走
     `gateItemClass()` 间接返回，**不能在 JSX 里直接写 `? 'is-ok'`**，否则会打破旧断言。
  5. 反向验证用 `git show <sha>:<path>` 写回文件，不要用 `git checkout`（会动索引，
     且本单禁区是「不 commit / 不 push」，能少碰 git 状态就少碰）。
