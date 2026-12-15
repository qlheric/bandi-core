# RESULT-080　CSRF 恢复绑定会话/Engagement，写请求携带预期归属

- 对应任务：`.handoff/inbox/TASK-080.md`
- 执行（手）：Claude Code
- 日期：2026-12-16
- 状态：待大脑验收（未 commit，未改 TASK 状态）

## 1. 探针与基线

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall
?? .handoff/inbox/TASK-080.md
?? .handoff/outbox/REVIEW-BRIEF-ROUND2-20261216.md
?? .handoff/outbox/REVIEW-CODEX-ROUND2-20261216.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl

$ git log --oneline -3
1d5f018 docs(handoff): 验收 TASK-079
7878adc fix: TASK-079 修复独立复审 1 高 4 中
9613ad2 docs(handoff): 验收 TASK-078
```

HEAD = `1d5f018`，与 TASK §1.5 一致；既有未跟踪 review-receipts 未读、未改、未提交。

## 2. 改动文件

| 文件 | 改动 |
|---|---|
| `fde-portal/src/api.ts` | 新增 `activeSession`、`withExpectedEngagement`；`recoverCsrf` 先核对身份再给 token；`request` 注入预期归属 |
| `tests/unit/test_portal_static.py` | 新增 2 个静态守护测试（TASK-080） |
| `tests/unit/test_portal_http.py` | 新增 1 个服务端归属防御契约测试（TASK-080） |
| `.handoff/outbox/RESULT-080.md` | 本回执 |

`git diff --stat`：

```
 fde-portal/src/api.ts            | 62 ++++++++++++++++++++++++++++++++------
 tests/unit/test_portal_http.py   | 53 +++++++++++++++++++++++++++++++++
 tests/unit/test_portal_static.py | 64 ++++++++++++++++++++++++++++++++++++++++
 3 files changed, 170 insertions(+), 9 deletions(-)
```

> 说明：`npm run build` 重新生成 `fde-portal/dist/**`，该目录被 git 忽略，不在 `git status` 中（按 TASK Boundary 允许的构建产物处理）。

### 关键 diff 1：`activeSession` 绑定（仅模块内存）

```diff
+/** 本页面启动 / 兑换时绑定的会话身份；仅模块内存，刷新即重建。 */
+let activeSession: SessionView | null = null
...
 export async function redeem(token: string): Promise<RedeemResponse> {
   const res = await request<RedeemResponse>('POST', '/auth/redeem', { token }, { csrf: false })
   setCsrf(res.csrf_token)
+  activeSession = res.session
   return res
 }
...
 export async function getSession(): Promise<SessionResponse> {
   const res = await request<SessionResponse & { csrf_token?: string }>('GET', '/session')
   if (res && typeof res.csrf_token === 'string' && res.csrf_token) setCsrf(res.csrf_token)
+  if (res && res.session) activeSession = res.session
   return res
 }
```

### 关键 diff 2：`recoverCsrf` 核对顺序（身份不一致 → clearCsrf + `session_changed`，不 setCsrf、不返回 token）

```diff
 async function recoverCsrf(): Promise<string> {
+  let res: { csrf_token?: string; session?: SessionView } | null = null
   try {
-    const res = await request<{ csrf_token?: string }>('GET', '/session')
-    const token = res && typeof res.csrf_token === 'string' ? res.csrf_token : ''
-    if (token) setCsrf(token)
-    return token
+    res = await request<{ csrf_token?: string; session?: SessionView }>('GET', '/session')
   } catch {
     return ''
   }
+  const current = res && res.session ? res.session : null
+  const token = res && typeof res.csrf_token === 'string' ? res.csrf_token : ''
+  const sameIdentity = !!activeSession && !!current
+    && current.session_id === activeSession.session_id
+    && current.engagement_id === activeSession.engagement_id
+    && current.email === activeSession.email
+    && current.role === activeSession.role
+  if (!sameIdentity) {
+    clearCsrf()
+    throw new PortalApiError(401, 'session_changed', '当前登录会话已切换，请重新打开本项目邀请链接')
+  }
+  activeSession = current
+  if (!token) return ''
+  setCsrf(token)
+  return token
 }
```

- `request()` 中 403 `csrf_failed` 分支的 `await recoverCsrf()` 未加 catch ⇒ `session_changed` 直接向上抛给调用方，**不重试**原请求。
- 身份一致且 token 非空才 `setCsrf(token)` 并重试一次；重试沿用已附加预期归属的 `outgoing`。

### 关键 diff 3：`engagement_id` 注入（非 GET、非 csrf:false、普通 JSON 对象、浅拷贝）

```diff
+function withExpectedEngagement(body: unknown, opts: RequestOptions): unknown {
+  if (opts.csrf === false) return body
+  if (typeof body !== 'object' || body === null || Array.isArray(body)) return body
+  if (Object.prototype.hasOwnProperty.call(body, 'engagement_id')) return body
+  if (!activeSession || !activeSession.engagement_id) return body
+  return { ...(body as Record<string, unknown>), engagement_id: activeSession.engagement_id }
+}
...
+  // TASK-080：非 GET 写请求统一注入页面预期归属；重试沿用同一已附加的 outgoing
+  const outgoing = method !== 'GET' ? withExpectedEngagement(body, opts) : body
...
-      body: body === undefined ? undefined : JSON.stringify(body),
+      body: outgoing === undefined ? undefined : JSON.stringify(outgoing),
...
-      if (fresh) return request<T>(method, path, body, { ...opts, csrfRetried: true })
+      if (fresh) return request<T>(method, path, outgoing, { ...opts, csrfRetried: true })
```

- `auth/redeem` 仍是 `{ csrf: false }` ⇒ 不附加、不触发恢复。
- 调用方原对象不被修改（浅拷贝）；body 已显式带 `engagement_id` 则不改，交给服务端校验（不一致仍 403）。
- `logout()` 逻辑未变（成功后才 `clearCsrf()`）；403 `csrf_failed` 时走上述恢复，身份已变则抛 `session_changed`。

## 3. 验收判据真实输出

### 判据 1：Portal HTTP/静态/门面回归（等价 `.venv/Scripts/python.exe -m pytest`；PowerShell 单条被权限闸拦时使用）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_only.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider
........................................................................ [ 43%]
........................................................................ [ 87%]
....................                                                     [100%]
164 passed in 65.48s (0:01:05)
```

### 判据 2：前端构建

```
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
dist/assets/index-CocghinV.js   250.56 kB │ gzip: 78.67 kB
✓ built in 669ms
```

exit 0。

### 判据 3：边界与卫生

```
$ git status --porcelain -uall
 M fde-portal/src/api.ts
 M tests/unit/test_portal_http.py
 M tests/unit/test_portal_static.py
?? .handoff/inbox/TASK-080.md
?? .handoff/outbox/REVIEW-BRIEF-ROUND2-20261216.md
?? .handoff/outbox/REVIEW-CODEX-ROUND2-20261216.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

仅 Boundary 文件（api.ts + 两个测试 + 本回执，回执写入前上行为未含 RESULT-080 的状态；写入后新增 `?? .handoff/outbox/RESULT-080.md`）+ 既有未跟踪 receipts；无越界。

## 4. 新增测试与「修复前会红」理由

### 新增测试

1. `test_portal_static.py::test_frontend_active_session_and_recover_verifies_identity_before_token`
   - 断言 `let activeSession: SessionView | null = null`；redeem / getSession 写入 `activeSession = res.session`；
   - `recoverCsrf` 内比较 `session_id` + `engagement_id`（及 email / role），`!sameIdentity` 分支 `clearCsrf()` + 抛 `PortalApiError(401, 'session_changed', ...)`，分支内无 `setCsrf` / `return token`；`if (!sameIdentity)` 位置早于 `setCsrf(token)` 早于 `return token`。
2. `test_portal_static.py::test_frontend_request_injects_expected_engagement_id_for_writes`
   - 断言 `withExpectedEngagement` 有 `opts.csrf === false`、`engagement_id: activeSession.engagement_id`、`hasOwnProperty.call(body, 'engagement_id')`、浅拷贝展开；
   - `request()` 中 `method !== 'GET' ? withExpectedEngagement(body, opts) : body`、`JSON.stringify(outgoing)`、重试 `request<T>(method, path, outgoing, ...)`；redeem 仍 `{ csrf: false }`。
3. `test_portal_http.py::test_expected_engagement_mismatch_rejected_and_correct_one_accepted`
   - e2 会话 Cookie+CSRF，提交 CR / 上传 body 带 `engagement_id="e1"` → 403 `engagement_forbidden`，e1/e2 均无新增 CR/上传；
   - 反向 e1 会话 body 带 `e2` → 403 `engagement_forbidden`，e2/e1 均无对象；
   - 同项目 body 带正确 `engagement_id` → CR 201、上传 201、AC 批准 200（自动附加字段不破坏正常写入）。

既有 `test_cross_engagement_access_is_denied`、`test_multi_tab_csrf_recovery_contract` 等保留未删未放宽。

### 修复前会红（临时变异实测）

临时把 `api.ts` 变异为修复前形态（`sameIdentity` 恒 `true` 不核身份；`outgoing = body` 不注入归属），跑新增静态测试：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_static.py -q -p no:cacheprovider -k "active_session or injects_expected"
FF                                                                       [100%]
...
FAILED tests/unit/test_portal_static.py::test_frontend_active_session_and_recover_verifies_identity_before_token
FAILED tests/unit/test_portal_static.py::test_frontend_request_injects_expected_engagement_id_for_writes
2 failed, 39 deselected in 0.08s
```

恢复修复态后重跑：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_only.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider
164 passed in 65.07s (0:01:05)   # 变异前首跑
164 passed in 65.48s (0:01:05)   # 恢复后复跑，见 §3
```

> 说明：HTTP 新增测试 `test_expected_engagement_mismatch_rejected_and_correct_one_accepted` 验证服务端既有 `_check_engagement` 拒绝跨项目归属；该契约在后端原本已存在（本单不改后端），此测试为正向+反向+正常写入回归守护。

## 5. 豁免 / 申报

- 仓外临时脚本 2 个（放 `C:\Users\38628\AppData\Local\Temp\`）：`task080_patch.py` 用于唯一命中精确替换追加测试；`task080_mutate.py` 用于临时变异与恢复。两者跑完均用 `.venv/Scripts/python.exe` 删除并确认 `removed`。仓库目录内未生成临时文件。
- `fde-portal/dist/**`：`npm run build` 重新生成（git 忽略的构建产物）。
- pytest 使用 `-p no:cacheprovider`，未生成 `.pytest_cache`。
- 未读、未改、未提交任何 `review-receipts/`；未 commit/push；未改 settings；未联网装包；未调其它 agent。
- 未写 raw CSRF / session token / OTP / key 到日志、测试输出或本回执。

## 6. 遗留项

- 无（按 TASK-080 Boundary 内全部完成）。前端无真实浏览器端到端测试，前端行为由静态守护 + 服务端 HTTP 契约覆盖（与既有测试体系一致）。
- 服务端既有 `_check_engagement` 未改动，仅被新测试覆盖。

## 7. 下次接着做什么

1. 大脑验收本单（判据见 §3），并检查 `git diff --name-only` 是否仅 Boundary 文件。
2. 若验收通过，由大脑记 `_Status:_` 与 `_Commit:_`；如需第 3 轮独立复审，重点看 `recoverCsrf` 是否在所有调用路径上先核身份（本单只有 `request()` csrf_failed 分支调用）。
3. 后续可选增强：`getSession()` 后续若用于切换项目场景，需同步刷新 `activeSession`（当前已在成功时更新 `activeSession = res.session`）。
