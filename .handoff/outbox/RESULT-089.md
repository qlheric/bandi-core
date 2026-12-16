# RESULT-089　对应 TASK-089

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成（验收判据 1–4 全绿；未 commit/push、未改状态） |

## 0. 探针 / 基线

```bash
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall
?? .handoff/inbox/TASK-089.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
$ git log --oneline -1
daf9022 docs(handoff): 验收 TASK-088
```

（HEAD `daf9022`；未读未改 `review-receipts`。）
基线全量单测：`1709 passed, 4 skipped, 2 warnings in 366.80s`。

## 1. 改了哪些文件

| 文件 | 改了什么 | 行数 |
|---|---|---|
| `v2/fde/lifecycle.py`（新增） | 唯一映射源：`CUSTOMER_STEPS`(4) / `INTERNAL_PHASES`(5) / `LEGACY_STAGE_MAP`(7) / `lifecycle_for(stage)` 纯函数；常量 tuple、输出 list[dict] 副本；`source="legacy_stage_mapping"`，未知/None → `source="unknown"`、current=None、index=-1；导出 `__all__`；不读写盘、不依赖 Portal | 新文件 108 行 |
| `v2/fde/api.py` | `list_engagements` 每个 item 新增 `"lifecycle"`；`engagement_detail` 顶层新增 `"lifecycle"`；内部 `engagement` raw dict 键集合未动 | +8 |
| `v2/portal/http_api.py` | `engagement_view` 顶层新增 `"lifecycle"`，stage 取客户已发布 payload 的 `engagement.stage`（无发布时取安全壳）；未知/缺失不崩；不进 `build_snapshot_payload` / 快照哈希 | +7 |
| `fde-ui/src/types.ts` | 新增 `LifecycleStep` / `LifecycleProjection`；`EngagementSummary`、`EngagementDetail` 增 `lifecycle: LifecycleProjection`；`Stage` 原始类型保留不显示 | +23 |
| `fde-ui/src/App.tsx` | 移除旧七段 `STAGES` 与 `stageIndex`；`StageTrack` 改消费 `lifecycle.internal_phases` / `internal_index`（内联五列 grid）；头部显示 `internalShort · internalLabel` + 客户步骤辅助；列表行显示内部 phase 标签与 `dot--phaseN`，空态 `dot--unknown`；`active` 筛选改 `internal_phase?.key !== 'phase4'` | +27/-22 |
| `fde-portal/src/types.ts` | 新增 `LifecycleStep` / `LifecycleProjection`；`EngagementView` 增 `lifecycle: LifecycleProjection` | +21 |
| `fde-portal/src/App.tsx` | 移除旧七段 `STAGES`；Overview「交付阶段」改用 `view.lifecycle?.customer_steps ?? []` + `customer_index ?? -1`（内联四列 grid，完成/当前按 index，`-1` 显示“交付阶段未知：当前步骤未映射”不崩）；其它页面/readiness/审阅逻辑未动 | +18/-23 |
| `tests/unit/test_fde_lifecycle.py`（新增） | 常量顺序/label/short；7 stage 逐项映射；副本隔离；未知/None；纯函数（AST 查 import 仅 `__future__`/`typing`）；`models.STAGES` 与校验未改；FDE API list/detail 干净；Portal `engagement_view`（已发布/跟随发布不跟 live/安全壳/未知+缺失）；lifecycle 不进 payload、canonical sha/snapshot_sha 前后不变 | 新文件 297 行 |
| `tests/unit/test_fde_api.py` | 新增 `test_list_and_detail_include_lifecycle_projection`、`test_fde_ui_consumes_lifecycle_static_guard`；原安全断言全部保留 | +31 |
| `tests/unit/test_portal_http.py` | `test_engagement_view_is_client_only` 精确键集合增 `"lifecycle"` 并断言投影内容，其它断言未删 | +6/-1 |
| `tests/unit/test_portal_releases.py` | 安全壳用例增 `lifecycle` 断言（prove→phase2/poc），其余未动 | +4 |
| `tests/unit/test_portal_static.py` | 新增 `test_frontend_lifecycle_projection_four_customer_steps`：types 有类型且 `EngagementView` 带 `lifecycle`；App 用 `customer_steps`/`customer_index`；无 `const STAGES`；旧七段标签/字面量不再出现（`go_live` 仅允许作为 approvals 键路径） | +25 |

豁免/产物申报：
- `fde-ui/dist/**`、`fde-portal/dist/**` 为 `npm run build` 产物（已被 `.gitignore` 忽略，不在 `git status` 中）。
- 仓外临时脚本 `C:\Users\38628\AppData\Local\Temp\t089_patch_http_api.py`、`t089_patch_frontend.py` 已用 `.venv/Scripts/python.exe` 删除并核实 `removed`。
- 无其它越界文件；未改 `v2/fde/models.py`、未改 settings、未联网装包、未调别的 agent、未读/改/提交 review-receipts、未 commit/push。

## 2. 关键 diff 摘要

```python
# v2/fde/lifecycle.py（新增，唯一映射源）
CUSTOMER_STEPS = (
    {"key": "requirements", "label": "需求拆解与边界", "short": "S1"},
    {"key": "poc", "label": "2 周真实 POC", "short": "S2"},
    {"key": "privatization", "label": "私有化与灰度", "short": "S3"},
    {"key": "handover", "label": "移交与周会运营", "short": "S4"},
)
INTERNAL_PHASES = (
    {"key": "phase0", "label": "Phase 0 准入清障", "short": "P0"},
    {"key": "phase1", "label": "Phase 1 需求/边界", "short": "P1"},
    {"key": "phase2", "label": "Phase 2 真实 POC", "short": "P2"},
    {"key": "phase3", "label": "Phase 3 私有化+灰度", "short": "P3"},
    {"key": "phase4", "label": "Phase 4 移交+运营", "short": "P4"},
)
LEGACY_STAGE_MAP = {
    "draft": ("phase0", "requirements"),
    "discovery": ("phase1", "requirements"),
    "design": ("phase1", "requirements"),
    "build": ("phase2", "poc"),
    "prove": ("phase2", "poc"),
    "go_live": ("phase3", "privatization"),
    "operate": ("phase4", "handover"),
}
```

```python
# v2/fde/api.py
items.append({**engagement, ..., "readiness": readiness,
              "lifecycle": lifecycle_for(engagement.get("stage"))})
return {"engagement": engagement, ..., "readiness": client_readiness(...),
        "lifecycle": lifecycle_for(engagement.get("stage"))}

# v2/portal/http_api.py::engagement_view
eng_view = payload.get("engagement")
eng_stage = eng_view.get("stage") if isinstance(eng_view, dict) else None
return {..., "lifecycle": lifecycle_for(eng_stage if isinstance(eng_stage, str) else None)}
```

```tsx
// fde-ui/src/App.tsx
function StageTrack({ lifecycle }: { lifecycle: LifecycleProjection }) {
  const active = lifecycle.internal_index
  <div className="stage-track stage-track--internal"
       style={{ gridTemplateColumns: `repeat(${lifecycle.internal_phases.length}, minmax(0, 1fr))` }}>
    {lifecycle.internal_phases.map((item, index) => ... key={item.key} ...)}
// 头部：{internalShort(detail.lifecycle)} · {internalLabel(detail.lifecycle)}
//      客户步骤 {detail.lifecycle.customer_step?.short ?? '—'} · {detail.lifecycle.customer_step?.label ?? '未知'}
// 列表：dot--{item.lifecycle.internal_phase?.key ?? 'unknown'} + internalLabel(item.lifecycle)

// fde-portal/src/App.tsx
const steps = view.lifecycle?.customer_steps ?? []
const stepIdx = view.lifecycle?.customer_index ?? -1
<ol className="stagebar" style={{ gridTemplateColumns: `repeat(${steps.length}, minmax(0, 1fr))` }}>
  {steps.map((s, i) => <li className={i < stepIdx ? 'is-done' : i === stepIdx ? 'is-current' : ''}>...)}
{stepIdx < 0 && <Empty text="交付阶段未知：当前步骤未映射" />}
```

## 3. 验收判据真实输出

判据 1（PowerShell 等价命令，权限闸下用 `.venv/Scripts/python.exe -m pytest`）：

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py -q -p no:cacheprovider
..........................                                               [100%]
26 passed in 0.97s
```

判据 2：

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py tests/unit/test_portal_approvals.py tests/unit/test_portal_readiness.py -q -p no:cacheprovider
........................................................................ [ 39%]
........................................................................ [ 78%]
........................................                                 [100%]
184 passed in 52.81s
```

判据 3（两前端构建，均 exit 0）：

```text
$ cd fde-ui && npm run build
> bandi-fde-workspace@0.1.0 build
> tsc --noEmit && vite build
vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.47 kB │ gzip:  0.31 kB
dist/assets/index-DL61dtr4.css   22.17 kB │ gzip:  5.42 kB
dist/assets/index-DKDoU0KG.js   242.10 kB │ gzip: 75.81 kB
✓ built in 636ms
```

```text
$ cd fde-portal && npm run build
> bandi-client-portal@0.1.0 build
> tsc --noEmit && vite build
vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.53 kB │ gzip:  0.32 kB
dist/assets/index-Yx0Z7k3l.css   11.92 kB │ gzip:  3.28 kB
dist/assets/index-D3irTHJN.js   250.49 kB │ gzip: 78.65 kB
✓ built in 658ms
```

判据 4（边界与卫生）：

```text
$ git status --porcelain -uall
 M fde-portal/src/App.tsx
 M fde-portal/src/types.ts
 M fde-ui/src/App.tsx
 M fde-ui/src/types.ts
 M tests/unit/test_fde_api.py
 M tests/unit/test_portal_http.py
 M tests/unit/test_portal_releases.py
 M tests/unit/test_portal_static.py
 M v2/fde/api.py
 M v2/portal/http_api.py
?? .handoff/inbox/TASK-089.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_lifecycle.py
?? v2/fde/lifecycle.py
```

（另跑相邻回归防漏：`test_cr_policy_surface.py test_portal_cr_policy.py test_fde_models.py test_fde_portal_admin.py` → `67 passed in 5.06s`。）

## 4. 新测试与修复前会红理由

- `test_fde_lifecycle.py` 在 `daf9022` 上全红：`v2/fde/lifecycle.py` 不存在（ImportError）；`test_engagement_view_*` 中 `view["lifecycle"]` 为 KeyError。这就是“修复前会红”的依据（本单为新增功能，未另做回退复现）。
- `test_portal_http.py::test_engagement_view_is_client_only` 在新增字段后若不更新精确键集合会因多出 `lifecycle` 变红；已更新为包含 `lifecycle` 且验证内容（只增不删）。
- `test_portal_static.py::test_frontend_lifecycle_projection_four_customer_steps` 修复前会红：`fde-portal/src/App.tsx` 有 `const STAGES` 七段数组且不含 `customer_steps` / `customer_index`；`fde-ui/src/App.tsx` 有 `const STAGES` 与旧中文标签。现均通过。
- 阴性对照思路：`test_lifecycle_not_in_snapshot_payload_or_sha` 若有人把 lifecycle 写进 `build_snapshot_payload`，`sha_before != snap.sha256` 且 `"lifecycle" not in payload` 断言变红。

## 5. 遗留项 / 建议下一步

- 事件账推导（D-002/D-039）：`source` 目前固定 `legacy_stage_mapping`，未来需要由签认事件推导真实阶段并替换 `lifecycle_for` 输入来源（本单不做）。
- `fde-ui/src/styles.css` 仍有 `.dot--discovery` 等旧配色类（Boundary 外，未改）；当前 `dot--phase0..phase4` 未配色、落到 `.dot` 默认灰，如需配色可另开单改 CSS。
- 测试中 `dot--unknown` 同样走默认灰。

## 6. 下次第一件事

大脑验收后记 `_Status:_` / `_Commit:_`；如需继续，先给 `styles.css` 补 `dot--phase0..phase4` 配色（另单），或推进 D-002/D-039 事件账推导。
