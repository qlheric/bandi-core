# RESULT-115　对应 TASK-115

| 项 | 值 |
|---|---|
| 任务 | TASK-115　FDE 管理台（第二片）：Change Request 列表/FDE 评估/紧急 Lead 首签/复盘 |
| 基线 HEAD | `649e8f9` |
| 执行（手） | Claude Code |
| 日期 | 2026-12-22 |
| 状态 | 待大脑验收 |

> 安全：本回执不含任何 raw token / OTP / 密码 / 真实凭据（token 只经请求头 / Node stdin，不打印）。

## 1. 改了哪些文件

| 文件 | 变更 | 说明 |
|---|---|---|
| `v2/console/server.py` | 改（+35 行） | GET 分派新增 `GET /api/fde/engagements/{eid}/change-requests` → `_serve_fde_change_requests_list`（只读，调用 `v2.portal.admin.list_change_requests`）；未改任何 POST action 路由 / 内核 |
| `fde-ui/src/types.ts` | 改（+83 行） | 追加 TASK-115 CR 类型（`ChangeRequest` / `ChangeRequestsResponse` / `ChangeRequestApproval` / `ChangeRequestPostReview` / `AssessChangeRequestInput` / `EmergencyLeadInput` / `PostReviewInput` / `ChangeRequestResponse`） |
| `fde-ui/src/api.ts` | 改（+66 行） | 追加 `listChangeRequests`（GET）、`assessChangeRequest` / `emergencyLeadChangeRequest` / `recordChangeRequestPostReview`（POST 既有路径，复用 `requestJson` / `postJson` / `ApiError`；不传 `actor_role`） |
| `fde-ui/src/App.tsx` | 改（+337 行） | AdminView 追加 CHANGE REQUESTS 面板（只读列表 + FDE 评估 + 紧急 Lead 首签 + 紧急复盘登记）；`loadCrs()` 随 `[engagementId]` 只读加载；TASK-114 release/invite/evidence 逻辑完整保留；CR 面板用 `div.panel.admin-cr`（不新增 `section.panel`，保持既有 TASK-114 E2E 的 3 块面板断言） |
| `fde-ui/src/styles.css` | 改（+12 行） | CR 面板样式 `.admin-cr*`、`.admin-form textarea` |
| `tests/unit/test_console_fde_cr.py` | 新增 | 16 个测试：GET 列表鉴权/shape/只读/404/portal-only/非法方法 + 三类既有 POST action（assess standard/high/emergency、emergency-lead approved/rejected/拒、post-review） + 写流水不记 token/正文 + 错误安全 + 静态守护 |
| `tests/unit/test_fde_ui_admin.py` | 改（+130 行，只增不删） | 追加 TASK-115 源码守护：API 路径/方法、不传 actor_role、不提供客户身份、Lead confirm、错误安全显示、token 不写 URL/log；保留 TASK-114 全部旧断言 |
| `tests/unit/test_console_read_auth.py` | 改（+1 行） | `PROTECTED_GETS` 只新增 `"/api/fde/engagements/e1/change-requests"` |
| `tests/e2e/test_fde_cr_admin_browser.py` | 新增 | 真实 Chrome E2E 编排（合成数据 + ConsoleApp + `fde-ui/dist` + CDP 脚本，不打印 raw token） |
| `tests/e2e/test_fde_cr_admin_browser.mjs` | 新增 | 零依赖 CDP 脚本：CR 面板加载、assess high、assess emergency + Lead 首签（confirm）、复盘登记、无 JS/console 错误 |
| `docs/fde-portal-runbook.md` | 改 | §3.3 增补 GET CR 列表路由；§3.4 增补 CHANGE REQUESTS 面板与权限提醒；§4 验证命令；§5.1/5.2 状态；§6 说明 |
| `docs/release-v0.1.0.md` | 改 | v0.1.x 增补（TASK-115）、验收证据表行、能力表行；known limitations 第 7 条更新为两片已完成（保留事件账 / Template Catalog / 真实 L3 限制）；§4 下一步 |
| `.handoff/outbox/RESULT-115.md` | 新增 | 本回执 |

> 构建产物 `fde-ui/dist/**` 为 gitignored（已确认 `git status` 不出现）；`.handoff/inbox/TASK-115.md` 与两个既有 `review-receipts/receipts.jsonl` 未读、未改、未提交。未动 `v2/portal/*`、`v2/fde/*`、`fde-portal/*`、`v2/console/console.js`。

## 2. 关键 diff / 新路由 / 前端交互 / 安全语义

### 2.1 后端只加 CR 列表只读 GET（`v2/console/server.py`）

- `GET /api/fde/engagements/{eid}/change-requests`（分派在 GET `parts == ["fde","engagements",eid,"change-requests"]`）：
  - 调用 `portal_admin_mod.list_change_requests(Path(self.app.data_dir), engagement_id)`；
  - 200 `{"engagement_id": ..., "change_requests": rows}`（与 `admin.list_change_requests` / CLI `cr list --json` 同 shape）；
  - `SnapshotError` / `ChangeRequestError(invalid|not_found)` / `ValueError|TypeError` → 404 `not_found`；
  - `ChangeRequestError(corrupt)` → 500 `cr_corrupt`；其它 `OSError` → 500 `io_error`（均不吐 traceback / 内部路径）；
  - 只读：不写业务文件、不写审计、不写 console 写流水；
  - 内部读 token 闸走现有 GET 统一校验（无/错 token 401）；portal-only 监听在更前面已 404。
- **未新增任何 action 路由**：`assess` / `emergency-lead` / `post-review` 沿用既有 `_serve_fde_cr_action`（actor_role 固定 fde / fde_lead / fde；不读 body 的 actor_role）。

### 2.2 前端（`fde-ui/src/{types,api,App}.tsx/styles.css`）

- `api.ts`：`listChangeRequests(id)` → `GET .../change-requests`；`assessChangeRequest(id, crId, input)` → `POST .../assess`（body 仅 `risk_tier`、`impact_analysis`、可选 trim 后非空的 `catalog_ref` / `catalog_version`）；`emergencyLeadChangeRequest(id, crId, input)` → `POST .../emergency-lead`（`decision`、可选 `comment`）；`recordChangeRequestPostReview(id, crId, input)` → `POST .../post-review`（`summary`、`evidence_refs: string[]`）。**三类 action 的 body 均无 `actor_role`**，全部复用既有 `requestJson` / `postJson` 与 `errorFromResponse`（安全 `ApiError`），token 仍只走 `X-Console-Token` header + 既有 `bandi.console.token` localStorage key。
- `App.tsx` AdminView：
  - 进入管理页 `useEffect([engagementId])` 只读加载 `loadPreview()` / `loadInvites()` / `loadCrs()`；**不自动提交任何 CR 动作**；
  - CHANGE REQUESTS 面板列出 `title` / `cr_id` / `status` / `risk_tier` / `assessed_by` / `impact_analysis` / `post_review_due_at`（显示 未复盘 / 已复盘 / 复盘逾期）/ 复盘内容与 `evidence_refs` / `catalog_ref@catalog_version` / 签批步骤；行内「选择操作」选中后显示操作区；
  - **FDE 评估**表单：`RISK_TIER` select（standard / normal / high / emergency）、`IMPACT_ANALYSIS` textarea（前端必填提示）、standard 时显示 `CATALOG_REF` / `CATALOG_VERSION`；仅 `selectedCr.status === 'requested'` 可提交（按钮禁用 + 后端校验）；成功后提示 `…（FDE 评估不自动批准客户 CR）`，并刷新 CR 列表 + `onChanged()` + `loadPreview()`（readiness/blockers 同步更新）；失败显示 `errorText`（安全 `code: message`）；
  - **紧急 Lead 首签**：仅 `risk_tier === 'emergency'` 显示；`DECISION` select 仅 approved / rejected（无客户身份选项）+ `COMMENT`；提交前 `window.confirm('确认以 FDE Lead 身份记录该紧急 CR 的首次签批？该操作由后端固定 actor_role=fde_lead，不代表客户决定。')`；仅 `pending_approval` 且尚无 `fde_lead` 步骤可提交；成功提示含「后续步骤由客户在 Portal 自行决定」；
  - **紧急复盘登记**：仅 `risk_tier === 'emergency'` 显示；`SUMMARY` textarea（必填）、`EVIDENCE_REFS` textarea 经 `parseEvidenceRefs`（按换行/逗号 `,，` 拆分、trim、去空、去重）→ `string[]`（留空传 `[]` 由内核拒绝）；仅 `approved` + 有 `post_review_due_at` + 未 `reviewed_at` 可提交；已登记/后台拒绝重复覆盖时显示后端错误；成功提示含「不可重复覆盖；仅内部记录，不替代客户审批」；
  - 三类动作提交中防重复（`assessBusy` / `leadBusy` / `reviewBusy`）；切换选中 CR 清空上次提示；错误只经 `errorText(ApiError)` 显示，不吞错、不自动重试；
  - 面板顶部权限文案：「仅内部 Console … FDE 评估不自动批准客户 CR … FDE Lead 首签仅对 emergency 档，由后端固定 actor_role=fde_lead；紧急复盘为紧急变更批准后的内部记录，不替代客户审批。客户决定仍在客户 Portal 完成。」
  - 无 `localStorage` / `sessionStorage` / cookie / URL / console 写入；无 `innerHTML` / `dangerouslySetInnerHTML`。

### 2.3 安全语义（未弱化）

- `actor_role` 固定（assess=fde、emergency-lead=fde_lead、post-review=fde）；UI 与 body 均不传 `actor_role`，后端口径不变；
- standard 必须命中预授权目录（`catalog_ref` + `catalog_version`），否则 409 `standard_not_preauthorized`；
- 紧急 Lead 首签仅 emergency 且按步骤（先 fde_lead 再 client）；self-approval / wrong_step / already_decided / same_email 由内核拒绝；
- 紧急复盘只对已批准且带 24h 复盘期限的 emergency CR 且不可重复覆盖；
- 写流水 `fde.cr.assess` / `fde.cr.emergency_lead` / `fde.cr.post_review` 成对 started/ok/error，不记 token / 正文 / summary / evidence 正文 / 邮箱；GET 列表不写流水。

## 3. 我亲跑过的命令与真实输出

> 以下均在 `G:\Agentwork_v2`（或 `fde-ui`）亲跑；输出为终端原文（中文在部分终端显示乱码，属控制台编码，非文件内容）。

### 3.0 基线（开工时）

```
$ git rev-parse --short HEAD
649e8f9
$ git status --porcelain -uall
?? .handoff/inbox/TASK-115.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_fde_admin.py tests/unit/test_fde_ui_admin.py tests/unit/test_fde_gates_ui.py -q -p no:cacheprovider
44 passed in 9.18s
```

### 判据 1：新 CR API 测试

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_fde_cr.py -q -p no:cacheprovider
................                                                         [100%]
16 passed in 11.58s
```

### 判据 2：UI / 既有管理台 / 回归

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_ui_admin.py tests/unit/test_console_fde_admin.py tests/unit/test_fde_gates_ui.py tests/unit/test_fde_portal_admin.py tests/unit/test_console_read_auth.py -q -p no:cacheprovider
........................................................................ [ 69%]
...............................                                          [100%]
103 passed in 26.97s
```

附加（未在判据 2 清单但属 CR 既有路由回归，单独跑）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_cr_internal_routes.py -q -p no:cacheprovider
.............................................                            [100%]
45 passed in 29.64s
```

（与判据 2 清单合并跑时共 148 passed，见开工后合并复跑输出。）

### 判据 3：控制台 / Portal 回归

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_api.py tests/unit/test_portal_http.py tests/unit/test_console_hygiene.py -q -p no:cacheprovider
........................................................................ [ 98%]
.                                                                        [100%]
73 passed in 39.68s
```

### 判据 4：FDE UI 构建（dist ignored）

```
$ cd fde-ui && npm run build
> bandi-fde-workspace@0.1.0 build
> tsc --noEmit && vite build
vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
dist/index.html                   0.47 kB │ gzip:  0.31 kB
dist/assets/index-1eQi-iG2.css   27.37 kB │ gzip:  6.24 kB
dist/assets/index-BqHukPKr.js   266.16 kB │ gzip: 82.65 kB
✓ built in 987ms
```

### 判据 5：浏览器 E2E（既有 admin + gates + 新增 CR）

```
$ .venv/Scripts/python.exe -m pytest tests/e2e/test_fde_admin_browser.py tests/e2e/test_fde_gates_browser.py tests/e2e/test_fde_cr_admin_browser.py -q -p no:cacheprovider -s
[fde-admin-browser-e2e] {"exit": 0, "elapsed_s": 3.0, "browser": "Chrome", "ok": true, "checks": {"admin_view_loads": true, "preview_initial_unpublished": true, "evidence_rows_initial": true, "evidence_hint_present": true, "evidence_toggle_updates_candidate_only": true, "publish_first_release": true, "visibility_after_publish_not_auto_published": true, "publish_second_release": true, "invite_issue_shows_one_time_link": true, "invite_link_not_persisted": true, "invite_link_cleared_on_refresh": true, "invite_link_gone_after_reload": true, "revoke_invite_marks_row_revoked": true, "token_absent_from_url": true, "no_js_or_console_errors": true}, "dialog_count": 3, "errors": [], "unexpected_network_log_count": 0, "expected_network_log_count": 1, "invite_token_sha256_12": "9fe27b332892"}
.[fde-gates-browser-e2e] {"exit": 0, "elapsed_s": 2.4, "browser": "Chrome", "ok": true, "checks": {"list_four_engagements": true, "list_blocked_corrupt_show_gate_hint": true, "list_ready_none_no_gate_hint": true, "ready_all_gates_ready": true, "ready_handover_is_ok": true, "blocked_all_blocked_with_reasons": true, "blocked_handover_not_ok": true, "blocked_overview_intact": true, "corrupt_all_corrupt_no_ready": true, "corrupt_handover_not_ok": true, "corrupt_not_blank": true, "none_not_started_no_ready": true, "none_handover_not_ok": true, "token_absent_from_url": true, "no_js_or_console_errors": true}, "errors": [], "unexpected_network_log_count": 0, "expected_network_log_count": 1, "view_gate_status": {...}}
.[fde-cr-admin-browser-e2e] {"exit": 0, "elapsed_s": 2.4, "browser": "Chrome", "ok": true, "checks": {"cr_panel_loads": true, "assess_high_ok": true, "emergency_lead_ok": true, "post_review_ok": true, "token_absent_from_url": true, "no_js_or_console_errors": true}, "dialog_count": 1, "errors": [], "unexpected_network_log_count": 0, "expected_network_log_count": 1}
.
3 passed in 8.85s
```

（`view_gate_status.none` 的中文在终端显示乱码，属控制台编码；断言走 JSON 真值。）

### 判据 6：边界与卫生

```
$ git status --porcelain -uall
 M docs/fde-portal-runbook.md
 M docs/release-v0.1.0.md
 M fde-ui/src/App.tsx
 M fde-ui/src/api.ts
 M fde-ui/src/styles.css
 M fde-ui/src/types.ts
 M tests/unit/test_console_read_auth.py
 M tests/unit/test_fde_ui_admin.py
 M v2/console/server.py
?? .handoff/inbox/TASK-115.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/e2e/test_fde_cr_admin_browser.mjs
?? tests/e2e/test_fde_cr_admin_browser.py
?? tests/unit/test_console_fde_cr.py
$ git diff --check
（无输出；exit 0）
```

> `tests/e2e/test_fde_cr_admin_browser.{py,mjs}` 与 `tests/unit/test_console_fde_cr.py` 为 Boundary 允许的新增文件；`.handoff/outbox/RESULT-115.md` 为本回执（落盘后出现在未跟踪列表）。

## 4. 反向对照 / 阴性对照（修复前会红的理由）

### 4.1 反向对照：删掉新 GET 路由 dispatch（回到 HEAD 口径）⇒ 新测试应红

做法：临时把 `v2/console/server.py` 中 GET 分派新增的 `change-requests` 分支删除，运行 `tests/unit/test_console_fde_cr.py`，`finally` 恢复原文件。

```
exit 1
FAILED tests/unit/test_console_fde_cr.py::test_list_shape_matches_admin_and_is_read_only
FAILED tests/unit/test_console_fde_cr.py::test_list_empty_engagement_returns_empty_list
FAILED tests/unit/test_console_fde_cr.py::test_list_missing_engagement_404 - ...
FAILED tests/unit/test_console_fde_cr.py::test_write_log_never_records_token_or_body_text
FAILED tests/unit/test_console_fde_cr.py::test_post_review_overdue_state_visible_in_list
5 failed, 11 passed in 11.42s
```

（说明：`test_list_requires_internal_token` 与 `test_list_portal_only_404_even_with_token` 在无路由时仍分别因上层 token 闸 401 / portal-only 404 而通过，故未变红；其余 5 项依赖新路由返回 200 列表而变红。`finally` 恢复原文件后复跑 `16 passed in 11.55s`。）

### 4.2 阴性对照：破坏「不存在 engagement → 404」映射 ⇒ 对应测试应变红

做法：临时把 `_serve_fde_change_requests_list` 中 `SnapshotError` → 404 改为 500 `oops_missing`，运行 `-k list_missing_engagement_404`，`finally` 恢复。

```
exit 1
FAILED tests/unit/test_console_fde_cr.py::test_list_missing_engagement_404 - ...
1 failed, 15 deselected in 1.10s
```

恢复后复跑：`16 passed in 11.55s`。

### 4.3 修复前会红理由

- 旧 HEAD（`649e8f9`）`v2/console/server.py` 无 `GET /api/fde/engagements/{eid}/change-requests`：`test_console_fde_cr.py` 的列表类测试会 404 而红；`test_console_read_auth.py` 新增的 `PROTECTED_GETS` 路径无路由，不会返回 401（红）；`test_fde_ui_admin.py` 新增的 CR 静态守护（api 函数 / types / 面板 / 文案）会因源码缺失而红；三份文档也缺 TASK-115 内容。
- 真实 Chrome E2E（CR）在旧构建上会因面板不存在 / 行数不足在 `cr_panel_loads` 处失败。
- 旧 HEAD 的 `test_fde_admin_browser.py` 在本改动后仍 3 块 `section.panel` 不变（CR 面板使用 `div.panel`），故回归保持绿。

## 5. 是否做了真实 Chrome E2E

**做了**：新增 `tests/e2e/test_fde_cr_admin_browser.py` + `tests/e2e/test_fde_cr_admin_browser.mjs`（真实构建 `fde-ui/dist` + 真 ConsoleApp + 合成 seed + 本机 headless Chrome/CDP），覆盖：
1. CR 面板加载（3 条 CR，权限/语义提示文案）；
2. 选中 `cr_assess` → FDE 评估 `high` → 成功、行 `pending_approval`、`评估人 fde@local`、评估后按钮禁用；
3. 选中 `cr_lead` → FDE 评估 `emergency` → 显示 Lead 首签（无 client 身份选项、提示 `actor_role=fde_lead`）→ `window.confirm` 接受 → 成功、行含 `fde_lead:approved`、按钮禁用；
4. 选中 `cr_review`（预置已批准 emergency + 24h 期限）→ 复盘登记（summary + 两行 evidence_refs，逗号/换行拆分）→ 成功、行显示已复盘与引用、按钮禁用；
5. URL 不含 console token；无 JS exception / unhandled rejection / console error（`errors: []`，`unexpected_network_log_count: 0`）。

数据层断言（真实写盘）：CR 文件状态 / risk_tier / assessed_by / approvals[0] step=fde_lead role=fde_lead email=fde-lead@local / post_review（summary、evidence_refs 两条、reviewed_by、reviewed_at）/ `emergency_post_review_state` completed / console 写流水含 `fde.cr.assess`、`fde.cr.emergency_lead`、`fde.cr.post_review` 且 data_dir 内不含 console token 与正文文本（`E2E 评估：…`、`E2E 同意热修`、`E2E 复盘结论`、`incident-e2e-1`）。

既有 `test_fde_admin_browser.py` 与 `test_fde_gates_browser.py` 同时回归通过（见判据 5）。

## 6. 遗留 / 已知限制

- 事件账内核仍未接 Portal 写入 / 快照；客户生命周期仍 `legacy_stage_mapping`（D-002 / D-039）。
- Template Catalog 仍只到契约（未接 API / UI / CLI / 持久化）。
- 真实 L3 / 独立 DBA 未做；模拟 PostgreSQL 产物仍 `source=synthetic`、`l3_acceptance=false`。
- 本片不含客户 Portal 的 CR 决策 / 上传 / 截图（客户决定仍在客户 Portal）；不新增 CR 单条 GET 路由、不新增任何 action 路由。
- 紧急复盘逾期判断在 UI 用本地时钟对 `post_review_due_at` 展示（只读展示）；最终是否阻止发布仍由后端 readiness / `publish_blockers` 决定。
- 未改 `v2/portal/*`、`v2/fde/*`、`fde-portal/*`、`v2/console/console.js`、旧测试安全断言；未 commit/push/tag（按禁区，留给大脑）。

## 7. 建议下一步 / 下次接着做什么

- 大脑验收本单：复跑 §3 判据 1–6，核对 `git diff --name-only` 与 Boundary。
- 下一单候选：CR 列表中按状态筛选 / 长列表分页（现在全量展示，CR 数量大时可加）；或把事件账接入 Portal 写入 / Template Catalog 持久化等已知遗留项。
- 如要在 UI 显示「逾期」的权威判定，可由后端在列表响应增加派生字段（需另开 TASK；本单按契约复用 `admin.list_change_requests` 的真实 shape，未改内核/形状）。
