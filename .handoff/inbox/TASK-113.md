# TASK-113　v0.1.x 可选功能：Portal Go-Live OTP 前端入口 + Console SSE fetch 鉴权流

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-22 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-22 脑验收：OTP UI 49 passed；SSE/Console 180 passed；Portal 回归 103 passed；真实 Chrome E2E 2 passed；构建/语法通过） |
| **_Boundary:**（只许动） | `fde-portal/src/App.tsx`、`fde-portal/src/api.ts`、`fde-portal/src/types.ts`、`fde-portal/src/styles.css`、`v2/console/console.js`、`tests/unit/test_portal_static.py`、`tests/unit/test_portal_otp_ui.py`（新增）、`tests/unit/test_console_sse_client.py`（新增）、`tests/e2e/test_portal_browser.py`（如需）、`tests/e2e/test_portal_otp_browser.py`/对应 `.mjs`（可选新增）、`docs/fde-portal-runbook.md`、`docs/release-v0.1.0.md`、`.handoff/outbox/RESULT-113.md`；另允许 `.gitignore` 的 `fde-portal/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-portal` 下 `npm run build`、Node/Chrome 本地 E2E（不联网）、`node --check`；不得 commit/push/tag、不得联网、不得改 settings、不得调其它 agent、不得改后端 API/OTP 规则/v2/portal/*、不得改 `fde-ui` |
| **_Depends:_**（依赖） | 当前 HEAD `157b896`（tag `v0.1.0`）；TASK-109/110/112 已验收；后端 `/api/portal/engagement` 已有 `smtp_ready`；`api.ts` 已有 `requestGoLiveOtp`/`decideGoLive`；Console 内部读默认要求 `X-Console-Token` |
| **_Commit:_**（对应提交） | c532af3 |

## 1. 目标

补掉 release notes 中两个可选小闭环（无需真实业务数据，纯本地可验证）：
1. **Portal Go-Live OTP 前端入口**：`fde-portal` 目前硬编码 `OTP_CHANNEL_READY = false`、按钮永远禁用；改为根据后端 `engagement_view.smtp_ready` 启用真实流程：申请验证码 → 用户输入邮件 OTP → 调用现有 `decideGoLive` 完成当前签批。**绝不把 OTP code/challenge 写 localStorage/sessionStorage/URL/console/log，不自动代替用户输入或伪造 OTP**；SMTP 未配置或发送失败仍 fail-closed 显示明确错误；后端规则/接口不改。
2. **Console SSE 实时流在内部读认证下可用**：`v2/console/console.js` 的 `new EventSource("/api/events")` 无法带 `X-Console-Token`，默认 `require_read_auth=True` 下 401 导致 15s 轮询。改为 `fetch` 读取 SSE 流并带 token header；保留未登录/取消 token 时 15s 轮询兜底；token 不进 URL/日志；不降低后端 read-auth 安全。两者均为可选增强，不改变任何安全契约/后端路径/数据库/OTP 规则。

## 2. 契约

### A. Portal Go-Live OTP UI（只改 `fde-portal` 前端与对应测试）
- `types.ts`：`EngagementView` 增加 `smtp_ready: boolean`（后端 TASK-109 已返回顶层 `smtp_ready`；缺失时前端应视 false 安全降级，可 `Boolean(view.smtp_ready)`）。
- `api.ts`：保留/更新现有 `requestGoLiveOtp(snapshotSha)` 与 `decideGoLive(snapshotSha, decision, comment, otpChallengeId, otpCode)`；移除“本单界面不启用/OTP_CHANNEL_READY=false”的过时注释；不改变请求路径/字段；可在模块内保留纯 helper（如 `isOtpCode`）便于单测或由 App 内联。
- `App.tsx` `GoLiveZone`：
  * 删除 `const OTP_CHANNEL_READY = false` 及“OTP 通道未配置：暂不能在线完成…”的恒提示；改为由 `view.smtp_ready` 与 `myTurn` 驱动。
  * 当 `smtp_ready === false`：保留禁用/说明“OTP 通道未配置，暂不能在线完成 Go-Live 批准，请联系 FDE”（或等价）。`!myTurn` 保持“当前不是你的批准步骤”。
  * `myTurn && smtp_ready`：显示“发送邮箱验证码”按钮（可带发送中状态防重复点击）；点击调用 `requestGoLiveOtp(view.snapshot_sha256)`，成功后只在组件内存保存 `challenge_id`，显示“验证码已发送，请查收邮箱（10 分钟内有效）”；错误时显示安全错误消息/错误码（不泄漏 token/code/原始邮件），且无有效 challenge 时不能批准。若 SMTP 返回 503 `smtp_send_failed`，显示失败并保持禁用/允许重试，按钮文案/错误符合后端语义。
  * 显示 OTP 输入框（`inputMode="numeric"`、6 位数字、仅数字过滤/限制长度、`autoComplete="one-time-code"` 可使用），用户手动输入；未发送 challenge / 码不足 6 位时“以…身份批准 Go-Live”禁用。点击批准调用 `decideGoLive(view.snapshot_sha256, 'approved', '', challengeId, otpCode)`；成功后刷新 engagement 数据（沿用现有 load 机制）并清除内存 OTP/challenge 与输入；失败显示后端错误（如 otp_invalid_code / otp_expired / otp_superseded / otp_locked / smtp_send_failed 等由现有 request 错误机制呈现）；**不自动重试/不自动跳步/不代替用户完成批准**。
  * 清零：当 `view.snapshot_sha256`、`session.email`、`session.approval_role` 或 `view.smtp_ready` 改变时（`useEffect` 依赖）清除本地 challenge/code/status，避免旧快照/旧步骤的 OTP 被带过去；关闭/切换页面组件重挂载时状态自然清除。
  * 保持现有 Reviewer 无权、审批角色说明、法律签名提示、已有 AC/CR 等逻辑不变；不得显示 raw OTP 到 DOM（用户输入框属于用户输入，类型可用 password 或 text 由你定，但不要写日志/存储/URL；`autoComplete=one-time-code` 可）。不得向 `localStorage`/`sessionStorage`/`document.cookie`/URL query/hash 写 code/challenge/token。
- OTP 前端静态测试：新增 `tests/unit/test_portal_otp_ui.py`（或扩展 `test_portal_static.py`）至少覆盖：
  * 源码不再含 `const OTP_CHANNEL_READY = false` / `OTP_CHANNEL_READY = false`；不再恒禁用批准；同时保留未配置 smtp_ready=false 的提示。
  * 源码使用 `view.smtp_ready`/`smtp_ready` 判断、调用 `requestGoLiveOtp`、`decideGoLive` 且带 `snapshot_sha256`、challenge id、OTP code；OTP 输入 6 位数字限制；不写入 storage/console/log/URL（源码检查，别只注释）。
  * 现有 `tests/unit/test_portal_static.py` 的精确断言更新（不删安全断言；只更新为新的行为口径），全部旧 Portal 静态/HTTP/OTP 测试绿。
  * 若可做真实 Chrome E2E（推荐但非强求）：用本地假 SMTP（只 loopback）从 UI 点击发送验证码→读取假 SMTP 邮件 code→输入→完成批准；不打印/断言失败输出 raw OTP；若做需通过 `-q -p no:cacheprovider` 独立验收命令并在回执写出。
- `npm run build` 成功（dist ignored）。

### B. Console SSE fetch 鉴权（只改 `v2/console/console.js` 与新增静态测试）
- 现状：`startLiveStream()` 直接 `new EventSource("/api/events")`；内部读认证开启时 `/api/events` 401，fallback 15s 轮询。后端 `_serve_events` 已支持 SSE（`event: state` + 2s `: ping`，约 90s 结束）和 `X-Console-Token` 统一内部读鉴权；**不改后端/不新增认证绕过**。
- 改写 `startLiveStream()`（以及其重连/abort 清理）：
  * 用 `fetch("/api/events", { headers: {...Accept:"text/event-stream", ...(consoleToken?{"X-Console-Token":consoleToken}:{})}, cache:"no-store", signal: controller.signal })` 读取流，使用 `AbortController`（或等价）保存 `liveSource`/live connection handle；**不使用 `new EventSource("/api/events")`**。
  * 处理 401：只重试一次（请求 token 弹框用现有 `requestToken()` 机制，避免和 getJSON 的 tokenPromise 竞争/重复弹框；用户取消则进入轮询兜底并 10s 后/或手动重连时重试）——不得无限弹框/无限循环；`X-Console-Token` 只放请求头，**不放 URL/query/hash/localStorage 以外位置/console.log**。
  * 解析 SSE 文本块（`event: state` / `data: {...}`；`: ping` 心跳忽略；兼容 CRLF/LF、跨 chunk 行拼装、多个 event 同块、90s 服务端结束），触发 `refreshCurrent()` 时沿用现有 `autoOn`/`document.hidden`/`liveRefreshAt` 400ms 节流。连接成功时 `btn-auto` 显示实时/标题 SSE 已连接；断开/401/非 2xx 等关闭后回退为 `自动 15s`，保持现有 15s 兜底定时器不被破坏。
  * 页面非主动 stop/关闭时连接需 abort（不泄漏 fetch reader/复连定时器）；不把 token/code 写入 console/log；保留原公开函数/变量名（`startLiveStream`/`liveSource` 可改语义）不被其它代码引用破坏——先搜索所有调用点/测试。
  * 新增 `tests/unit/test_console_sse_client.py` 静态/纯逻辑测试：source 不含 `new EventSource("/api/events")`；包含 `fetch("/api/events"` 或等价、`X-Console-Token` 头、AbortController/signal、解析 `event: state`/data/`: ping`、401 限次/取消兜底、不将 token 放 URL/log；旧的 console 相关测试全部绿。跨 chunk CRLF 解析可抽取纯函数便于 Python/Node 校验；不必强行浏览器 E2E（若可做真实 Chrome 断言更好）。
- 不改 `v2/console/server.py`/`v2/portal/*`/`v2/fde/*`/其它 JS/CSS/后端文件；不改旧测试的安全断言（仅更新因行为变化而过时的精确断言）。

### C. 文档与遗留
- 更新 `docs/fde-portal-runbook.md`：把“SSE 退化轮询”从已知限制改列为已修复（fetch + X-Console-Token；未认证仍15s兜底）；把 Go-Live OTP 前端入口写为已接入（`smtp_ready=true` 时可发码/输码/批准；未配置 fail-closed）；保留其它未完成项（事件账未接 Portal/Template Catalog 仅契约/真实 L3/DBA 未做/FDE 重型管理台未做/真实部署前轮换密钥）。
- `docs/release-v0.1.0.md` 的 known limitations 如涉及这两项，改为“v0.1.x 已补：...”；不要改写历史验收数据或 v0.1.0 tag 事实（这是 tag 后的 v0.1.x 工作，可在文首/§4 加一行“tag 后 v0.1.x 增补”）。
- 不声称真实 L3/DBA/生产验收；不写密钥/OTP/个人数据。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | Portal OTP UI 测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_otp_ui.py tests/unit/test_portal_static.py -q -p no:cacheprovider` | 全绿 |
| 2 | Console SSE 客户端测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_sse_client.py tests/unit/test_console_server.py tests/unit/test_console_read_auth.py -q -p no:cacheprovider` | 全绿 |
| 3 | Portal 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_otp_delivery.py tests/unit/test_portal_otp_ui.py tests/unit/test_portal_static.py tests/unit/test_portal_only.py -q -p no:cacheprovider` | 全绿 |
| 4 | 前端构建 | `Set-Location 'G:\Agentwork_v2\fde-portal'; npm run build` | 成功；dist 被 gitignore（不提交） |
| 5 | JS 语法/静态 | `Set-Location 'G:\Agentwork_v2'; node --check v2/console/console.js`（若 node 可用） | exit 0 |
| 6 | 浏览器 E2E（如做则贴；至少 Portal 既有 E2E 回归） | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s`（如新增 OTP E2E 一并跑） | 通过；不输出 raw OTP |
| 7 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall; git diff --check` | 仅 Boundary + 既有 receipts；无 diff 空白错误 |

## 4. 禁区

- 不 commit/push/tag；不联网（npm build 只用本地 node_modules；不安装包）；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改后端接口/OTP 规则/权限/认证绕过；不改 `v2/portal/*`、`v2/console/server.py`、`v2/fde/*`、`fde-ui`；不削弱任何旧安全断言；不把 OTP/challenge/token 写 storage/URL/日志/console；不打印 raw OTP/password/token；不改 release tag/v0.1.0 历史提交（只写后续文档）。
## 5. 回滚

回退 Boundary 前端/JS/测试/文档到 `157b896` 并删新测试/回执；构建产物 dist 可删；后端未改，无数据迁移。
## 6. 回执要求

写 `.handoff/outbox/RESULT-113.md`：改了哪些文件、Portal OTP 流程/错误/安全语义、SSE fetch 实现/401限次/兜底、§3 真实完整输出、修复前会红理由、是否做真实 Chrome E2E、遗留与下次第一件事。禁止写 raw OTP/密码/token。
