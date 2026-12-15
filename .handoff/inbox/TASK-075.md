# TASK-075　Portal HTTP 边界、CSRF 恢复与退出确认（P1/P2）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：HTTP+静态 61 passed；Portal 全量 354 passed；fde-portal 构建成功） |
| **_Boundary:**（只许动） | `v2/portal/http_api.py`、`fde-portal/src/api.ts`、`fde-portal/src/App.tsx`、`tests/unit/test_portal_http.py`、`tests/unit/test_portal_static.py`、`tests/unit/test_portal_only.py`、`.handoff/outbox/RESULT-075.md`；另允许忽略的 `fde-portal/dist/**` 构建产物 |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-portal` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-069/070/071 已验收（当前 HEAD `5be6ded`） |
| **_Commit:_**（对应提交） | 3dd357c |

## 1. 目标

关闭 Portal HTTP 层的四个已知缺口：未认证先读 32MB body、25MiB 上传在 HTTP 实际被 413 拒、无条件信任 `X-Forwarded-Proto`、CSRF 丢失后无法恢复且退出假成功。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `5be6ded`；既有未跟踪 `fde-portal/review-receipts/` 与工具生成 `fde-ui/review-receipts/` 都**不读不改不提交**。基线 FDE+Portal 相关全绿（最近：readiness 12/Portal 101、HTTP 等见前单）。

## 2. 契约

只改 Boundary；不改内核 approvals/otp/snapshots/change_requests/uploads，不改 Console。

### A. 先认证/CSRF，再读 body（`v2/portal/http_api.py`）

1. `_dispatch_write` 对除 `auth/redeem` 外的所有写路由（logout/change-requests/decide/approvals ac/go-live/otp/uploads）顺序改为：
   - **先** `session = _authenticate(handler)`；失败 401 `unauthenticated`；
   - **再** `_require_csrf(handler, session)`；失败 403 `csrf_failed`；
   - 然后才按该路由上限调用 `_read_json_body(handler, limit)`；再 `_check_engagement(session, body.get("engagement_id"))` 并分派。
   - 在认证或 CSRF 失败路径上，**不得读取请求体**；必须 `handler.close_connection = True` 且错误响应带 `Connection: close`（`_error(..., close=True)`）。401/403 必须立即返回，不能等 32MB body。
   - 成功路径的 body 读取/JSON 校验/`_check_engagement` 语义保持不变。
2. `_read_json_body`：若请求带 `Transfer-Encoding`（尤其 `chunked`）→ 返回 411 `length_required`（并 close），不得把它当空 body 继续处理；Content-Length 缺失/非法仍按非法或 0 的既有安全口径。`handle_write` 捕获 `HttpError` 时对 411 同样 `close=True`。新增 `Transfer-Encoding` 与未认证大 body 的测试。
3. review：不要破坏 `test_oversized_json_body_is_413`、无 CSRF 403、Portal 不碰内部 token、跨 Engagement 403 等既有断言。

### B. 25MiB 上传的 HTTP base64 边界

4. 提高 `MAX_UPLOAD_BODY_BYTES` 使内核允许的 `MAX_UPLOAD_BYTES = 25*1024*1024` 经 base64 + JSON 包装后能通过 HTTP。至少 `>= 4*ceil(25MiB/3) + 4096`（建议 36MiB 或 40MiB）；`MAX_UPLOAD_DECODED_BYTES` 仍为 25MiB；`receive_upload` 仍精确拒绝多 1 字节（413 `too_large`）。
5. 解码前长度估算可保留，但最终以 `b64decode` + 内核字节长度为准；不得放宽内核 25MiB。
6. 测试真 HTTP：monkeypatch `http_api.UPLOAD_SCANNER` 为 clean；用合法 .txt 内容 `b"a" * 25MiB` 的 base64 JSON POST `/api/portal/uploads` → **201**（不 413），返回 `upload.status=="clean"`；`25MiB+1` → 413 `too_large`。内存/时间可接受；若担心 CI，可把 +1 测试用解码后超限路径仍要求 413。另加常数不等式守护：`MAX_UPLOAD_BODY_BYTES > 4*ceil(MAX_UPLOAD_BYTES/3)+1024`。

### C. `X-Forwarded-Proto` 信任开关

7. `_is_https`：TLS socket 仍直接 true；`X-Forwarded-Proto: https` **仅当** 环境变量 `PORTAL_TRUST_PROXY=1` 时才被信任；默认忽略。`PORTAL_COOKIE_SECURE=1` 行为保持（仍强制 Secure）。
8. 测试：本地 HTTP + `X-Forwarded-Proto: https` 且未设 `PORTAL_TRUST_PROXY` → Set-Cookie 不带 `Secure`；设 `PORTAL_TRUST_PROXY=1` 后再请求（新 invite）→ Cookie 带 `Secure`；`PORTAL_COOKIE_SECURE=1` 仍 Secure（保留旧测试）。

### D. CSRF 恢复 + 真实退出确认

9. 服务端 `GET /api/portal/session`（有效会话）：轮换该会话 CSRF token——用 CSPRNG 生成新 raw token（`secrets.token_urlsafe(32)` 或现有 `portal_auth._new_token()`），保存 `hash_token(new)` 到 session（`store.LOCK` 内、save_session），响应在既有字段外增加 `"csrf_token": new`。旧 CSRF 立即失效；`GET /api/portal/session` 无有效会话仍 401 且不创建会话、不写 token。不得把 raw CSRF 写日志/审计/磁盘。
10. 前端 `fde-portal/src/api.ts` 的 `getSession` 已有读取响应可选 `csrf_token` 并 `setCsrf` 的逻辑，确认保留；`logout()` 改为**只有服务端 200 确认撤销后才** `clearCsrf()`；失败时抛出错误不要清空（或保留可用 CSRF 以便重试）。
11. 前端 `App.tsx`：退出按钮不再吞掉所有错误后无条件显示“已安全退出”；只有 `api.logout()` 成功 resolve 才进入 `logged_out`；失败时保持已登录界面并显示真实错误（例如侧栏/提示中显示 `errorText(err)`，不得假成功）。可给 `Portal` 传 async onLogout 并由 `Portal` 维护 logoutError 状态；不引入依赖、不改整体页面。
12. 测试：
    - 新 HTTP 测试：登录得 CSRF1 → GET `/api/portal/session` 返回 `authenticated=true` + 新 `csrf_token`（与 CSRF1 不同、长度合理）→ 用 CSRF1 POST change-requests 403 `csrf_failed` → 用 CSRF2 POST 201；原会话仍有效。响应体不含 raw token 之外的内部数据。
    - 退出失败语义：用错 CSRF POST `/auth/logout` → 403，随后用正确 CSRF 再退出 → 200；或静态断言 `api.ts` 不在 `finally` 清 CSRF、App 不在 catch 后 `setBoot(logged_out)`。两处都要有守护（新测试名列入回执）。
13. 保留无外链、无 localStorage、无 console 的前端静态断言；`npm run build` 成功。
14. `tests/unit/test_portal_only.py` 中若先 GET `/api/portal/session` 再写：按新契约使用该响应返回的新 `csrf_token` 做后续写请求（在原有安全断言不变前提下更新这一处）；不得撤销 CSRF 轮换。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并回执说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | Portal HTTP + 静态测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 全量定向回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py tests/unit/test_portal_auth.py tests/unit/test_portal_change_requests.py tests/unit/test_portal_http.py tests/unit/test_portal_only.py tests/unit/test_portal_releases.py tests/unit/test_portal_static.py tests/unit/test_portal_uploads.py -q -p no:cacheprovider` | 全绿 |
| 3 | 前端构建 | `Set-Location 'G:\Agentwork_v2\fde-portal'; npm run build` | exit 0 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary + 既有未跟踪 receipts（含工具生成 fde-ui one） |

## 4. 禁区

- 不 commit/push；不联网装包；不调其它 agent；不改 settings；不读/改/提交任何 review-receipts。
- 不改 OTP 频控/加盐、AC 幂等/改票、CR 评估入口、审计 outbox（后续单）；不主动启用 GoLive 按钮；不降低任何既有安全断言。
- 不把 raw CSRF/session/token/OTP/key 写日志、测试失败输出或回执。

## 5. 回滚

回退 Boundary 到 `5be6ded` 并删新测试/回执；不涉及数据迁移。

## 6. 回执要求

写 `.handoff/outbox/RESULT-075.md`：探针/基线、改动文件+关键 diff、§3 三条命令真实完整输出、新测试名与修复前会红理由（可临时回退/单点变异）、遗留项、下次第一件事。禁止写 raw token/OTP/key。
