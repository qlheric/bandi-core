# TASK-109　接入真实 SMTP 适配器到 Portal OTP 流程（默认关闭；本地假 SMTP 真收发）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-19 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-19 脑验收：OTP 发信 9 passed；Portal 回归 304 passed；Chrome E2E 1 passed） |
| **_Boundary:**（只许动） | `v2/portal/http_api.py`、`v2/portal/approvals.py`、`v2/portal/otp.py`（如需作废 helper）、`tests/unit/test_portal_http.py`、`tests/unit/test_portal_audit_recovery.py`、`tests/unit/test_portal_releases.py`、`tests/unit/test_portal_otp_delivery.py`（新增）、`docs/fde-mail-adapter.md`、`.handoff/outbox/RESULT-109.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得连非 loopback SMTP |
| **_Depends:_**（依赖） | 当前 HEAD `f2622f6`；TASK-106 SMTP 适配器已验收（`32681d6`）；用户已同意继续推进；**真实阿里云账号/凭据尚未提供** |
| **_Commit:_**（对应提交） | d43e9b6 |

## 1. 目标

把 TASK-106 的独立 SMTP 适配器真正接入 Portal 的 Go-Live OTP 申请流程，同时保持默认未配置时完全关闭/fail-closed：
- `http_api.smtp_ready()` 改由 `portal_mailer.SmtpConfig.from_env()` 合法配置派生；**不再把旧 `PORTAL_SMTP_READY=1` 当就绪**（防止只开开关却收不到验证码）。
- `_route_otp` 在完成快照/身份/步骤校验、内核签发 challenge 后，用真实 `portal_mailer.send_go_live_otp(cfg, to_email=session.email, code=issued.code, expires_minutes=10)` 发信；响应仍只含 `challenge_id`，绝不回传 OTP/邮件原文/密码。
- **发送失败必须作废刚签发的 challenge**（不能留下可用 OTP），返回明确 503 `smtp_send_failed`，**不得**创建批准记录；审计只记安全错误码/已有 metadata，不写 code/密码/原始邮件内容。
- 通过本地假 SMTP server 在真实 HTTP Portal 流程中验证：申请 OTP → 假 SMTP 收到邮件 → 从邮件中取得 code → 批准成功（或至少验证邮件已发且仅响应 challenge_id）；未配置/旧开关/发送失败 fail-closed。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `f2622f6`；未跟踪 review-receipts 不读不改不提交。本机真实 SMTP 未配置。

## 2. 契约

只改 Boundary；不改 `mailer.py`/`scanner.py`/前端/其它模块/旧数据；保留 Portal 既有 HTTP 安全顺序（snapshot→smtp→角色/步骤→issuance）与旧错误码语义（除旧环境开关按本单要求移除）。
- `v2/portal/http_api.py`：
  1. `smtp_ready()`：使用 `SmtpConfig.from_env()`/`configured_from_env()`（缺/坏配置返回 False 不抛）；不再读取 `PORTAL_SMTP_READY`。`/api/portal/engagement` 等响应里的 `smtp_ready` 随之反映配置（未配置 false）。
  2. `_route_otp`：
     - 保持先 `_require_current_snapshot`（409）→ `if not smtp_ready(): 503 smtp_not_configured` → 角色 403 → approval_role 403 → `request_go_live_otp` 顺序；
     - 签发成功后取当前 config 调 `portal_mailer.send_go_live_otp(..., expires_minutes=10)`；成功响应**只含 challenge_id**（现有 set 断言保持）；不得输出/记录 code/password/邮件正文；
     - 发送抛 `portal_mailer.MailerError`（任何 code）时：作废该 challenge，记录安全审计（见下面），返回 `HttpError(503, "smtp_send_failed", "验证码邮件发送失败，请稍后重试")` 或等价固定安全消息（不泄漏 provider 原文/密码/code）；**不得**回滚/删除旧 OTP 之前被 superseded 的行为为外泄；不创建 approval 记录。
  3. 发送失败作废方案：可在 `otp.py` 新增公共函数（如 `invalidate_otp_challenge(data_dir, engagement_id, challenge_id, ...)`）或 `approvals.py` helper，必须在锁/原子写内设置该 challenge `superseded_at`（不可再用），写审计 `otp_delivery_failed`（或清楚固定 action，包含 engagement/email/step/challenge_id 等非敏感元数据、不写 code）；已有 `verify_otp` 应将其判为 `superseded`/不可用。不得删除 OTP 文件/破坏旧挑战机制。
  4. 若发送前 config 恰好变坏，也应安全处理（抛 MailerError invalid_config → 503 smtp_send_failed 并作废 challenge/或不签发；固定测试）。
- `v2/portal/approvals.py`/`otp.py` 只允许为上述作废/审计加最小公共 helper 或调整，不改变 OTP 加盐/频控/绑定/一次性/批准规则。
- 测试：
  5. 更新现有 test_portal_http.py/test_portal_audit_recovery.py/test_portal_releases.py 中仅设置 `PORTAL_SMTP_READY=1` 的用例：改为**受控真实配置 + 假 SMTP**（可用本地 loopback 假 SMTP server，或 monkeypatch 发送器但需明确保留对真实 mailer 的调用/参数断言；首选 loopback fake SMTP 真收发）和测试 env `PORTAL_SMTP_HOST=127.0.0.1`/`PORTAL_SMTP_PORT=<fake>`/`PORTAL_SMTP_SECURITY=plain`/`PORTAL_SMTP_FROM=...`；不得弱化断言/删除安全测试。注意这些用例原来拿到 `otp._generate_code` fixed code；现在真实发送后仍可用同一 fixed code 完成批准（读取 fake 邮件确认）。
  6. 新增 `tests/unit/test_portal_otp_delivery.py`：
     - 未配置 + 只设旧 `PORTAL_SMTP_READY=1` → `/api/portal/otp/go-live` 503 `smtp_not_configured`，不签发/不发信/无批准；`smtp_ready()` False；
     - 本地 fake SMTP 配置（plain 127.0.0.1）→ 真实 HTTP `/api/portal/otp/go-live` 200 仅 `challenge_id`；假 SMTP 实际收到邮件（From/To/Subject/正文含 code/有效期）；用邮件中固定测试 code 调 `/api/portal/approvals/go-live` 成功进入下一步；审计无 raw code/password；响应/记录不泄；
     - 发送失败：配置指向未监听 loopback 端口（或 fake SMTP 对 DATA 拒收）→ `/otp/go-live` 503 `smtp_send_failed`，响应无 code；刚签发 challenge 已作废（OTP 文件 `superseded_at` 非空或后续用该 code 批准失败 400/409），无批准记录；审计含失败结果且无 code；
     - 原有 order 优先/角色错误等回归使用更新后的 test_portal_http；补旧 flag 不再放行断言；
     - 静态：http_api 不再引用 `PORTAL_SMTP_READY`/不会 print/log OTP；无外网/真实 SMTP。
  7. 运行本单全部 Portal HTTP/approvals/audit/release/e2e 相关测试，确保无回归（Portal e2e 默认无 SMTP 仍应启动且 `/api/portal/engagement.smtp_ready=false`；如果 `test_portal_browser.py` 依赖而需更新环境/断言，可只在必要时小改并说明）。
- 文档更新 `docs/fde-mail-adapter.md`：说明已接入 Portal（TASK-109）、旧 `PORTAL_SMTP_READY` 已废弃/不读、配置环境变量、发送失败作废 challenge/503/审计、成功只回 challenge_id、本地 fake SMTP 验证方式、仍无真实阿里云 smoke。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新 OTP 发信/失败/旧开关测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_otp_delivery.py -q -p no:cacheprovider` | 全绿，含本地 fake SMTP 真收发 |
| 2 | Portal HTTP/审批/审计/发布回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_audit_recovery.py tests/unit/test_portal_releases.py tests/unit/test_portal_mailer.py -q -p no:cacheprovider` | 全绿 |
| 3 | Portal 浏览器 E2E（无 SMTP 默认） | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s` | 1 passed，0 skip |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 `mailer.py` 安全语义/密码 OTP 保护；不改既有 OTP 规则/批准顺序/错误码除指定新增 `smtp_send_failed`；不删除旧安全测试；不把旧 `PORTAL_SMTP_READY` 当就绪；不真实外发/不连真实 SMTP/不要密码；不打印/落盘 raw code/密码/原始邮件；不写 raw token/OTP/key。
## 5. 回滚

回退 Boundary 到 `f2622f6` 并删新测试/回执；Portal 回到未接 SMTP（旧 flag 行为仅回退态）；无旧数据迁移。
## 6. 回执要求

写 `.handoff/outbox/RESULT-109.md`：探针/基线、关键 diff（smtp_ready/发送/作废/审计/测试 env 更新）、§3 真实完整输出（不贴 OTP/password）、新测试与修复前会红理由、遗留（真实阿里云 smoke 待账号）、下次第一件事。禁止写 raw token/OTP/key。
