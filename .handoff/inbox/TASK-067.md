# TASK-067　Portal HTTP API 与独立 Cookie/CSRF/静态入口

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-15 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-15 脑验收：Portal HTTP 23 passed；回归 360 passed） |
| **_Boundary:**（只许动） | 新增 `v2/portal/http_api.py`、`tests/unit/test_portal_http.py`、`.handoff/outbox/RESULT-067.md`；改 `v2/console/server.py`（仅接入 `/api/portal/*` 与 `/portal/` 路由） |
| **_Capability:**（只许用） | 读文件、写 Boundary 文件、跑本地 pytest；不得 commit/push、不得联网、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-062~066 已验收（`02751a3`） |
| **_Commit:_**（对应提交） | 03b372c |

## 1. 目标
把 Portal 内核接成 HTTP：独立 `/api/portal/*` 命名空间、独立 Cookie/CSRF、独立 `/portal/` 静态入口；客户请求永不经过内部 token。

## 1.5 基线
`G:\Agentwork_v2` 跑 `git status --porcelain -uall` 贴回执（预期干净）。

## 2. 范围（只许动这些）
- 新增 `v2/portal/http_api.py`、`tests/unit/test_portal_http.py`
- 改 `v2/console/server.py`：只新增 `/api/portal/*`、`/portal/` 路由调用 `v2.portal.http_api`；不改旧路由行为
- 新增 `.handoff/outbox/RESULT-067.md`
- 不改 `v2/portal/auth.py`、`models.py`、`snapshots.py`、`approvals.py`、`otp.py`、`change_requests.py`、`uploads.py`、`v2/fde/**`、`fde-ui/**`、`docs/**`。

## 2.5 契约

### Cookie / 认证
- 会话 Cookie 名 `bandi_portal_session`：`HttpOnly; SameSite=Lax; Path=/api/portal`；`Secure` 仅在 `PORTAL_COOKIE_SECURE=1` 或 HTTPS 请求时加（本地 http 默认不带，文档说明）。
- CSRF Cookie 名 `bandi_portal_csrf`：非 HttpOnly、`SameSite=Lax; Path=/api/portal`；写请求必须带 `X-Portal-CSRF` 头，且 `verify_csrf(session, header)` 为真；缺/错 403 `csrf_failed`。
- 所有 POST（除 `auth/redeem`）先认证会话再校验 CSRF；**不使用内部 token**；永不读写 `/api/*` 内部鉴权。
- 401 返回 `{"error":{"code":"unauthenticated","message":"..."}}`；错误统一带 code。

### 路由（都返回 JSON；body 上限 1MB，除 uploads 32MB）
- `POST /api/portal/auth/redeem`：body `{"token":"..."}`；调 `auth.redeem_invite`；Set-Cookie 两会话/CSRF；200 `{"ok":true,"session":{session_id,email,name,role,engagement_id,approval_role}}`；无效 401/400。
- `POST /api/portal/auth/logout`：认证+CSRF；撤销当前会话（可写 `revoke_session` 或标记）；清 Cookie；200 `{"ok":true}`。
- `GET /api/portal/session`：认证；200 `{"authenticated":true,"session":{...}}`；无效 401。
- `GET /api/portal/engagement`：认证；返回当前 engagement 的**客户可见**视图：`{engagement, ard, acceptance, evidence, packet, approvals:{ac_statuses:{}, go_live:{...}}, change_requests:[...], uploads:[...]}`。
  - evidence 只来自快照 payload（client）；packet 只 client 证据；不含内部任务/模型/成本/原始日志；不得把内部 `approval` 文件原样泄露（只给状态/批准人显示名/时间/decision）。
  - `approvals.ac_statuses` 可用已验收 approvals 记录计算；`go_live` 用 `go_live_status` 当前快照。
  - `change_requests` 用 `list_change_requests`；`uploads` 只元数据，不返回 bytes。
- `POST /api/portal/change-requests`：认证+CSRF；body `{title,description,rationale,expected_date,affected_ac_ids}`；actor 从 session 取（不可信 body 冒充）；调 `submit_change_request`；201/200 返回 CR。
- `POST /api/portal/change-requests/{id}/decide`：认证+CSRF；body `{decision,approval_role,comment}`；调 `decide_change_request`；actor 从 session 取；返回 CR；错误码映射 403/409/400。
- `POST /api/portal/approvals/ac`：认证+CSRF；body `{ac_id,decision,comment}`；先 `seal_snapshot` 得当前快照；调 `approve_ac`；actor 从 session；返回 `{approval: ..., status: ...}`。
- `POST /api/portal/otp/go-live`：认证+CSRF；仅当环境 `PORTAL_SMTP_READY=1` 时调用 `request_otp` 并返回 `{challenge_id}`（不返回 code；本单不实现发信）；未配置返回 503 `smtp_not_configured`。
- `POST /api/portal/approvals/go-live`：认证+CSRF；body `{decision,comment,otp_challenge_id,otp_code}`；接收派单：先 seal 当前快照；`decision=="approved"` 且 SMTP 未就绪时 503 `smtp_not_configured`；调 `approve_go_live`（传 session.email/role/approval_role）；返回 `{approval,status}`。
- `POST /api/portal/uploads`：认证+CSRF；body `{filename,content_type,content_base64}`（base64 解码；声明大小上限 25MB；非法 base64 400）；scanner 从环境/配置传入（未配置传 None，内核会 fail-closed）；调 `receive_upload`；返回 upload 元数据（201）。
- `GET /api/portal/uploads/{id}`：认证；返回元数据；`GET /api/portal/uploads/{id}/download`：仅 clean 才发 bytes（Content-Disposition 用安全文件名，禁止原始名头注入）；否则 409/404。
- 静态：`GET /portal/`、`/portal/<path>` 从 `fde-portal/dist` 提供（SPA fallback 到 index.html；若目录不存在返回 404 文本提示先 build）；`/portal/` 不能读内部文件。
- 所有客户可见 route 必须要求 session，且 session.engagement_id 与请求对象匹配（不能跨 Engagement 读/写）。

### server 接入
- `v2/console/server.py` 的 `do_GET` 与 `_handle_write`（或等价写分派）在内部鉴权之前识别 `/api/portal/*`、`/portal/`，交给 `http_api`；不得改变内部 `/api/*` 行为。
- `http_api` 应可直接用现有 handler 的 `_send`/`_send_json`/读取 body 或自己构建响应；保持现有 148+ 服务器测试通过。

## 3. 验收判据
| # | 判据 | 怎么验 | 期望 |
|---|---|---|---|
| 1 | Portal HTTP 单测 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py -q` | 全部 passed |
| 2 | 旧服务器回归 | `& 'G:\Agentwork_v2\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_server.py tests/unit/test_portal_auth.py tests/unit/test_portal_approvals.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_uploads.py -q` | 全部 passed |
| 3 | 鉴权边界 | 测试：无/坏 session 401；写请求无/错 CSRF 403；redeem 后 cookie 可访问；跨 engagement 访问拒绝；portal 不走内部 token | 通过 |
| 4 | 状态/错误 | 测试：未配 SMTP GoLive approve 503；AC/CR 正常；错误 JSON code 一致 | 通过 |
| 5 | 边界 | `git status --porcelain -uall` | 仅 Boundary 文件 |

## 4. 禁区
- 不改旧 API 鉴权/行为；不改 `v2/fde/**`、`docs/**`、前端源码、`.gitignore`、`vendor/**`。
- 不联网、不 commit/push、不写 raw token/OTP、不调其它 agent。

## 5. 回滚
删除 `v2/portal/http_api.py`、`tests/unit/test_portal_http.py`、`RESULT-067.md`；恢复 `v2/console/server.py` 至基线 `02751a3`。

## 6. 回执
写 `RESULT-067.md`：边界/真实输出/已知问题/回滚；不写 raw token/OTP。

