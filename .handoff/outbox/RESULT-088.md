# RESULT-088　对应 TASK-088

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成 |

## 0. 探针 / 基线

```
$ git rev-parse --show-toplevel && .venv/Scripts/python.exe -V && git status --porcelain -uall
G:/Agentwork_v2
Python 3.14.7
?? .handoff/inbox/TASK-088.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```
（HEAD `77cb373`；未读未改 review-receipts。）

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/admin.py` | `assess_change_request_as_fde` 增 `catalog_ref`/`catalog_version`（非字符串显式 `invalid`）并透传内核；新增 `record_emergency_post_review`（仅 fde/fde_lead，其余 `forbidden`）；`release_preview` 增 `publish_blockers`（`emergency_post_review_overdue:<cr_id>`）与可选 `now` | +75/-10 |
| `scripts/fde_portal_admin.py` | `cr assess` 增 `--catalog-ref/--catalog-version`；新增 `cr post-review`（`--summary`、`--evidence-ref` 可重复且必填、`--actor-email`、`--actor-role {fde,fde_lead}`）；`release preview` human 显示 publish_blockers（无则“无”）；`release publish` 遇 `emergency_post_review_overdue` 给清晰错误+exit 2 无 traceback；`cr list` human 摘要显示 emergency due/是否已复盘（不回显正文）；`status` 显示逾期；`--help` 更新 | +93/-22 |
| `v2/console/server.py` | 路由加 `post-review`；`assess` 支持 `catalog_ref`/`catalog_version` 可选字符串（非字符串 400 invalid）；`post-review` 校验 `summary`/`evidence_refs`（list[str] 或单 str，其余 400 invalid）、`actor_role` 固定 `fde`、写流水 `fde.cr.post_review` 成对 started/ok/error（不记 summary/evidence/邮箱/token）；`_FDE_CR_HTTP_STATUS` 增 `standard_not_preauthorized: 409`；`_serve_fde_portal_publish` 捕获 `emergency_post_review_overdue` → 409 不写快照/指针 | +52/-14 |
| `fde-ui/src/types.ts` | `Readiness` 增 `emergency_post_review_pending: string[]`、`emergency_post_review_overdue: string[]`、`emergency_overdue: boolean` | +6 |
| `fde-ui/src/App.tsx` | 签认展示（GATE SIGN-OFF、HANDOVER、Evidence 的 HANDOVER TRIAD、`effectivePacketStatus`）改用 `client_approved`；`emergency_overdue` 时在 GATE/SHADOW 面板显示“紧急变更复盘逾期”警告（含 cr_id 列表与“不撤销/阻止进入 Operate 与下一次 release publish”说明）；保留 `readiness.ready` 的“可进入运营”说明行 | +18/-4 |
| `docs/fde-portal-runbook.md` | 增 §3.1 标准 CR 预授权目录 schema/示例/拒绝与 fail-closed；§3.2 紧急 24h 复盘/`cr post-review`/逾期后果/不撤销/`publish_blockers`；§3.3 内部 HTTP 路由（post-review + assess catalog 字段，token 保护）；移除“仍待后续实现”旧条目 | +42/-2 |
| `tests/unit/test_fde_portal_admin.py` | 扩展 TASK-088 场景（standard 无目录/错 ref/错 version/disabled 被拒且不写盘，合法目录 approved 落盘；non-string catalog；emergency 批准后 due；`cr post-review` 成功清 overdue、重复失败；`release preview` blockers（now 注入）；`release publish` 逾期失败并清晰错误；`cr list` JSON 新字段 + human 不回显正文）；旧断言 `set(out)` 加 `publish_blockers` | +215/-2 |
| `tests/unit/test_cr_internal_routes.py` | 原 `test_assess_standard_preauthorized` 改为带 catalog 字段成功 200 + 无目录/缺字段 409；新增 post-review 无 token 401（含仅 Portal Cookie 401）、成功 200/审计/字段、重复 409 invalid_state、非列表 refs 400、单字符串 refs 允许、默认邮箱、portal-only 404、`_FDE_CR_HTTP_STATUS` 409 映射、publish 逾期 409 不写盘及补复盘后 200；参数化 verb 加 `post-review` | +230/-13 |
| `tests/unit/test_portal_only.py` | `INTERNAL_WRITES` 加 post-review 路由 | +3 |
| `tests/unit/test_cr_policy_surface.py`（新增） | 静态守护：真 CLI `--help` 含 `--catalog-ref/--catalog-version/post-review`；runbook 含目录 schema/`post_review_due_at`/`cr post-review`/`emergency_overdue`/“补紧急变更复盘（逾期）”/“不撤销”/“阻止进入 Operate”/`publish_blockers`；types.ts 3 新字段；App.tsx 用 `client_approved`/`emergency_overdue` 且不再仅以 `readiness.ready` 判签；portal-only 列表含新路径 | 新文件 116 行 |

豁免/产物申报：
- `fde-ui/dist/**`（构建产物，已被 `fde-ui/.gitignore` 的 `dist/` 忽略，不在 `git status` 中）。
- 无其它越界文件；未 commit/push、未改 settings.json、未联网装包、未读/改 review-receipts。
- 仓外临时补丁脚本 `C:\Users\38628\AppData\Local\Temp\task088_patch_admin_tests.py`、`task088_patch_routes_tests.py` 已删除（已核实 `temp cleaned`）。

## 2. 关键 diff 摘要

```python
# v2/portal/admin.py
def release_preview(data_dir, engagement_id, *, now=None) -> dict[str, Any]:
    ...
    post_state = crm.emergency_post_review_state(data_dir, engagement_id, now=now)
    publish_blockers = [f"emergency_post_review_overdue:{cr_id}"
                        for cr_id in (post_state.get("overdue") or [])]
    return {..., "publish_blockers": publish_blockers}

def record_emergency_post_review(data_dir, *, engagement_id, cr_id, summary, evidence_refs,
                                 actor_email="fde@local", actor_role=FDE_ROLE, now=None):
    if actor_role not in (FDE_ROLE, FDE_LEAD_ROLE):
        raise crm.ChangeRequestError("forbidden", "只有 fde / fde_lead 可以登记紧急变更复盘")
    return crm.record_post_review(...)
```

```python
# v2/console/server.py
if (len(parts) == 7 and parts[1:3] == ["fde", "engagements"]
        and parts[4] == "change-requests"
        and parts[6] in ("assess", "emergency-lead", "post-review")
        and method == "POST"): ...
...
"standard_not_preauthorized": 409,   # _FDE_CR_HTTP_STATUS
...
elif exc.code == "emergency_post_review_overdue":   # _serve_fde_portal_publish
    self._send_coded_error(409, "emergency_post_review_overdue", str(exc))
...
# post-review 分支
raw_refs = body.get("evidence_refs") if isinstance(body, Mapping) else None
if raw_refs is None: evidence_refs = []
elif isinstance(raw_refs, str): evidence_refs = [raw_refs]
elif isinstance(raw_refs, list) and all(isinstance(x, str) for x in raw_refs): evidence_refs = raw_refs
else: raise portal_cr_mod.ChangeRequestError("invalid", "evidence_refs 必须是字符串列表或单个字符串")
cr = portal_cr_mod.record_post_review(..., actor_role="fde", ...)
```

```tsx
// fde-ui/src/App.tsx
<div><span>SIGN-OFF</span><b>{detail.readiness.client_approved ? 'SIGNED' : 'WAITING'}</b></div>
...
{detail.readiness.emergency_overdue && (
  <p className="warning">
    紧急变更复盘逾期（涉及 {overdueIds.length ? overdueIds.join('、') : '—'}）：
    客户已签认且已放行不撤销；阻止进入 Operate 与下一次 release publish，
    请先用 cr post-review 登记复盘后恢复。
  </p>
)}
```

## 3. 我亲跑过的自测（真实输出）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_portal_admin.py -q -p no:cacheprovider
..................                                                       [100%]
18 passed in 1.32s
```
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_cr_internal_routes.py -q -p no:cacheprovider
.............................................                            [100%]
45 passed in 29.26s
```
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_cr_policy_surface.py tests/unit/test_portal_only.py -q -p no:cacheprovider
.................................................                        [100%]
49 passed in 20.89s
```
```
$ cd /g/Agentwork_v2/fde-ui && npm run build
> bandi-fde-workspace@0.1.0 build
> tsc --noEmit && vite build

vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.47 kB │ gzip:  0.31 kB
dist/assets/index-DL61dtr4.css   22.17 kB │ gzip:  5.42 kB
dist/assets/index-Bq-t2x1p.js   242.00 kB │ gzip: 75.81 kB
✓ built in 624ms
```
（构建进程 exit 0；无错误输出。）

阴性对照（删 `fde-ui/src/types.ts` 的 `emergency_overdue: boolean` → 静态守护变红；恢复后转绿）：
```
exit: 1
tests\unit\test_cr_policy_surface.py:95: AssertionError
=========================== short test summary info ============================
FAILED tests/unit/test_cr_policy_surface.py::test_fde_ui_types_have_emergency_fields
1 failed in 0.07s
restored: True

$ .venv/Scripts/python.exe -m pytest tests/unit/test_cr_policy_surface.py::test_fde_ui_types_have_emergency_fields -q -p no:cacheprovider
.                                                                        [100%]
1 passed in 0.03s
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 新操作面 + CLI/路由/portal-only | 全绿 | `$ .venv/Scripts/python.exe -m pytest tests/unit/test_cr_policy_surface.py tests/unit/test_fde_portal_admin.py tests/unit/test_cr_internal_routes.py tests/unit/test_portal_only.py -q -p no:cacheprovider` → `112 passed in 51.03s` |
| 2 | CR/Portal/FDE 回归 | 全绿 | `$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_cr_policy.py tests/unit/test_portal_change_requests.py tests/unit/test_fde_api.py tests/unit/test_portal_http.py tests/unit/test_portal_readiness.py -q -p no:cacheprovider` → `150 passed in 43.53s` |
| 3 | FDE UI 构建 | exit 0 | `cd /g/Agentwork_v2/fde-ui && npm run build` → `✓ built in 624ms`（见 §3） |
| 4 | 边界与卫生 | 仅 Boundary + 既有未跟踪 | `$ git status --porcelain -uall` → 见 §5（9 个已改 Boundary 文件 + 新增 `tests/unit/test_cr_policy_surface.py` + `.handoff/inbox/TASK-088.md` + 既有两个 receipts） |

契约逐项核对（§2 A–F）：
- A1–A4：admin 已按契约实现；`record_emergency_post_review` 返回 `ChangeRequest`，角色守卫在内核之前显式 `forbidden`；`release_preview` 返回新增 `publish_blockers`，原有键保持。
- B5–B9：CLI 新选项/子命令/输出/错误处理均已实现；`cr assess` 的 human 输出保留原有行，新增 catalog/due 行；`cr list` human 摘要只显示 due 与是否已复盘，不回显正文。
- C10–C12：路由与错误映射齐全；`fde.cr.post_review` 流水成对（测试断言 9 started / 1 ok / 8 error）；`test_portal_only.py` 已加路径。
- D13–D14：types.ts 3 字段、App.tsx 签认改用 `client_approved` + 逾期警告；`npm run build` 成功。
- E15：runbook 增补 §3.1–§3.3，删除失效的未启用项条目。
- F16–F19：测试已更新/新增，旧测试未弱化（仅 `set(out)` 增新键断言、原 standard 测试改为新契约）。

### 收尾 `git status --porcelain -uall`（判据 4）

```
 M docs/fde-portal-runbook.md
 M fde-ui/src/App.tsx
 M fde-ui/src/types.ts
 M scripts/fde_portal_admin.py
 M tests/unit/test_cr_internal_routes.py
 M tests/unit/test_fde_portal_admin.py
 M tests/unit/test_portal_only.py
 M v2/console/server.py
 M v2/portal/admin.py
?? .handoff/inbox/TASK-088.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_cr_policy_surface.py
```
（`?? tests/unit/test_cr_policy_surface.py` 为 Boundary 内新增测试；`.handoff/inbox/TASK-088.md` 与两个 receipts 为既有未跟踪，不读不改。）

## 5. 遗留 / 不确定 / 需要拍板

- 无阻塞项。
- 说明：`test_cr_internal_routes.py` 中 `test_post_review_flow_and_validation` 的写流水数量断言按“5 个非法类型 + 空 summary + 空 refs + 成功 + 重复 = 9 请求”写死（9 started / 1 ok / 8 error）；若后续路由增加前置校验可能需同步。
- 说明：`release publish` 逾期测试用内核 `now` 注入（`approve_at = PAST`）构造已过期 CR，CLI 本身走真实 now，未改生产时钟。
- 说明：现有 `tests/unit/test_fde_api.py::test_fde_ui_consumes_readiness_static_guard` 仍断言 `"readiness.ready" in app`（App.tsx 保留“可进入运营（readiness.ready）”说明行满足），未弱化。

## 6. 建议下一步

- 大脑验收 TASK-088 后，可按流程提交本单（9 个修改文件 + 1 个新测试）。
- 后续可考虑为 FDE UI 增加组件级测试（当前仅有静态文本守护与 `npm run build` 类型检查）。

## 7. 下次接着做什么

- 做到哪了：TASK-088 全部契约已实现并通过验收判据 1–4，回执已落盘 `.handoff/outbox/RESULT-088.md`。
- 下一步第一件事：等大脑验收（置状态/提交），无需手再改动。
- 要绕开的坑：本机改已存在文件用 `Write` 整份重写，不用 `Edit`；`server.py` 等大文件改动用 `.venv/Scripts/python.exe` 内联精确替换并核对 `git diff --numstat`（确认换行未整体转换）；`--evidence-ref` 为 `action="append"` 且必填。
