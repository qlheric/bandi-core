# TASK-080　CSRF 恢复必须绑定会话/Engagement，写请求携带预期归属（修复审新高风险）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：Portal 回归 164 passed；fde-portal 构建成功；修 Codex 第2轮高） |
| **_Boundary:**（只许动） | `fde-portal/src/api.ts`、`tests/unit/test_portal_static.py`、`tests/unit/test_portal_http.py`、`.handoff/outbox/RESULT-080.md`；另允许忽略的 `fde-portal/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-portal` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-079 已验收（`7878adc`／`1d5f018`）与第 2 轮 Codex 复审记录 `.handoff/outbox/REVIEW-CODEX-ROUND2-20261216.md` |
| **_Commit:_**（对应提交） | c731b89 |

## 1. 目标

修第 2 轮独立复审发现的高风险：CSRF 自动恢复取得新 token 后，可能把旧标签页（项目甲）的写请求正文用另一个项目乙的新会话 Cookie+CSRF 重放到乙。修复：
1. 前端恢复 CSRF 前核对恢复响应里的会话身份（`session_id`、`engagement_id` 等）与本页面启动时绑定的一致；不一致立即停止重放、清掉 CSRF 并明确报 `session_changed`。
2. 所有非 redeem 的 Portal 写请求都携带本页面预期归属 `engagement_id`（由当前页面会话绑定自动加入 body），服务端既有 `_check_engagement` 会拒绝与当前 Cookie 会话不一致的请求——即使发生任意 Cookie 切换，也不会把甲的正文写进乙。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `1d5f018`；既有未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只改 Boundary；不改后端业务/状态机（`http_api` 已有的 `_check_engagement(session, body.engagement_id)` 保持并依赖它）；不改 App/样式。

### A. `fde-portal/src/api.ts`

1. 模块内保存本页面当前身份 `let activeSession: SessionView | null = null`（或等价）：
   - `redeem()` 成功后 `setCsrf(res.csrf_token)` 并 `activeSession = res.session`；
   - `getSession()` 成功后（页面启动/刷新路径）保存 `activeSession = res.session`；
   - 不要用 `localStorage`/console 保存；仅模块内存。
2. `request()` 自动附带页面预期归属：
   - 对所有非 GET 且 `opts.csrf !== false` 且 body 是普通 JSON 对象（包括 `{}`）的写请求，若 body 未带 `engagement_id` 且 `activeSession` 存在，构造新对象加 `engagement_id: activeSession.engagement_id` 后再 JSON.stringify；若 body 已显式带 `engagement_id` 则不改（服务端会校验，不一致 403）。`auth/redeem`（csrf:false）不附加。不能修改调用方原对象（浅拷贝即可）。
   - 效果：CR 提交/决定、AC/Go-Live、OTP、上传、退出等所有写请求都携带页面期望 engagement_id；即使 Cookie 被换成别的项目，服务端返回 403 `engagement_forbidden`，不会写入错误项目。
3. `recoverCsrf()` 改为**核对身份后再给 token**：
   - 调一次 `GET /session`（不要求 CSRF）；响应必须有有效 `session` 和 `csrf_token`；
   - 若 `activeSession` 为空，或返回的 `session.session_id != activeSession.session_id` 或 `session.engagement_id != activeSession.engagement_id` 或 `session.email`/`role` 与 activeSession 不一致（至少比较 session_id+engagement_id）：**不 setCsrf、不重试**，`clearCsrf()`，抛出 `PortalApiError(401, "session_changed", "当前登录会话已切换，请重新打开本项目邀请链接")`（或等价明确错误）；`request()` 必须把该错误抛给调用方，不能吞掉继续原错误或重试。
   - 仅身份一致且 token 非空时 `setCsrf(token)` 并返回 token；更新 activeSession 为返回 session（同身份）。
   - `request()` 原逻辑：403 `csrf_failed` 且非 GET、`opts.csrf!==false`、未重试过 → 调 recoverCsrf；若 recover 抛错（身份变化）直接向上抛，不重试原请求；若返回新 token → 用同一已附加预期 `engagement_id` 的原请求只重试一次。不重试其它状态/错误。`redeem` 的 csrf:false 不触发。
4. `logout()` 保持成功后才清 CSRF；若 403 csrf_failed，走上述恢复（若身份一致才重试；若身份已变则抛 session_changed，App 侧已有退出错误展示不变）。

### B. 测试

5. `tests/unit/test_portal_static.py` 增加静态守护（源码/行为约定）：
   - `api.ts` 保存 `activeSession`；`recoverCsrf` 在 setCsrf/返回 token **之前**比较 `session_id` 与 `engagement_id`，不一致走 `session_changed` 且不返回 token；
   - `request()` 对非 GET 写 body 注入 `engagement_id`（且对 `csrf:false`/redeem 不注入）；
   - 仍无 localStorage/console/外链；重新 `npm run build` 成功。
6. `tests/unit/test_portal_http.py` 增加/确认服务端防御契约：
   - 用项目 e2 会话 Cookie+CSRF，提交 CR 时 body 带 `engagement_id="e1"`（或上传 body 带 e1）→ 403 `engagement_forbidden`，e1/e2 均未新增该 CR/上传；
   - 反向：e1 会话 body e2 → 403 且 e2 无对象（已有 cross_engagement 测试可保留/加强上传也带 mismatch）；
   - 同项目 body 带正确 engagement_id 正常 201/200（证明自动附加字段不会破坏正常写入）。
7. 旧 `test_portal_http.py`/`test_portal_static.py` 不删不放宽；`test_portal_only.py` 等不受影响。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | Portal HTTP/静态/门面回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_only.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider` | 全绿 |
| 2 | 前端构建 | `Set-Location 'G:\Agentwork_v2\fde-portal'; npm run build` | exit 0 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网装包；不改 settings；不调其它 agent；不读/改/提交任何 review-receipts。
- 不得撤销 CSRF 轮换/失败重试本身；不得把身份核对放成警告后继续重放；不得丢失 `session_changed` 错误。
- 不给写请求加 localStorage/console 持久化；不改变后端错误码；不把页面预期归属做成可选覆盖（body 已有不同 engagement_id 必须仍由服务端拒绝）。
- 不写 raw CSRF/session/token/OTP/key 到日志、测试失败输出或回执。

## 5. 回滚

回退 Boundary 到 `1d5f018` 并删新测试/回执；无数据迁移。

## 6. 回执要求

写 `.handoff/outbox/RESULT-080.md`：探针/基线、改动文件+关键 diff（activeSession 绑定、recover 核对顺序、engagement_id 注入）、§3 两条命令真实完整输出、新测试与修复前会红理由（可临时变异）、遗留项、下次第一件事。禁止写 raw token/OTP/key。
