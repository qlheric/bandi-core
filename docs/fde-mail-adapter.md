# FDE Portal 真实 SMTP 发信适配器（TASK-106 交付，TASK-109 接入 Portal）

> 状态：**SMTP 适配器已接入 Portal Go-Live OTP 流程（TASK-109）**；本地假 SMTP 真收发测试通过。
> Portal `v2/portal/http_api.py` 的 `smtp_ready()` 改由 `PORTAL_SMTP_*` 合法配置派生；
> 旧开关 `PORTAL_SMTP_READY` **已废弃、不再读取**（只开旧开关不再就绪）。
> 未配置/配置非法时完全关闭（fail-closed）；发送失败会作废刚签发的 challenge 并返回 503 `smtp_send_failed`。
> **真实外部 SMTP 已验收（2026-12-21，历史记录）**：阿里云 DirectMail 发信域名 `mail.qinlihang.com` 验证通过，
> 发信地址 `no-reply@mail.qinlihang.com` 经 `smtpdm.aliyun.com:465`（`ssl`）真实外发成功，账号持有人确认收到；
> 临时隔离 Portal HTTP 的 `/api/portal/otp/go-live` 返回 200、`smtp_ready=true`、响应只含 `challenge_id`。
> 凭据只保存在本机 gitignored 密钥文件（`var\secrets\aliyun-directmail.json`），不入库、不写进文档/日志/回执。自动测试仍只连 `127.0.0.1` 本地假 SMTP（不联网）。

## 1. 模块位置

| 文件 | 作用 |
|---|---|
| `v2/portal/mailer.py` | TASK-106：独立 SMTP 适配器（纯标准库 `smtplib` / `ssl` / `email`）；TASK-109 未改其安全语义 |
| `v2/portal/http_api.py` | TASK-109：`smtp_ready()` 配置派生；`_route_otp` 签发后真实发信；失败作废 + 503；engagement 视图顶层 `smtp_ready` |
| `v2/portal/otp.py` | TASK-109：新增 `invalidate_otp_challenge(...)`（锁内写 `superseded_at` + `otp_delivery_failed` 审计） |
| `tests/unit/test_portal_mailer.py` | TASK-106：配置校验、参数校验、本地假 SMTP 真收发、错误路径、静态卫生 |
| `tests/unit/test_portal_otp_delivery.py` | TASK-109：旧开关失效、配置派生、假 SMTP 端到端、发送失败作废/审计、路由顺序、静态卫生 |
| `docs/fde-mail-adapter.md` | 本文档 |

适配器导出（`__all__`）：

- `SmtpConfig`：frozen dataclass，字段 `host / port / security / username / password（repr=False）/ sender / timeout / reply_to`；
  - `SmtpConfig.from_env(env=None)`：默认读 `os.environ`；缺失必填或非法值 → `MailerError("invalid_config")`；
  - `is_configured() -> bool`：配置是否完整合法（`plain` 额外要求 loopback 主机）；
  - `public_summary() -> dict`：只含布尔/非敏感字段。
- `MailerError(Exception)`：`code` 为稳定错误码；`str(exc)` 为安全消息；`repr(exc)` 只显示 code。
- `send_go_live_otp(config, *, to_email, code, expires_minutes=10) -> dict`：发送 Go-Live OTP 邮件；
  成功返回 `{"sent": True, "security": config.security}`。
- `safe_config_status(env=None) -> dict` / `configured_from_env(env=None) -> bool`：安全诊断（不抛异常、不泄露值）。

## 2. 环境变量表（只列变量名/含义/默认值；不写真实值）

| 变量名 | 必填 | 默认 | 含义与校验 |
|---|---|---|---|
| `PORTAL_SMTP_HOST` | 是 | 无 | SMTP 主机；非空、长度 ≤253、不含空白/CR/LF/控制字符 |
| `PORTAL_SMTP_PORT` | 否 | `587` | 十进制整数 `1..65535` |
| `PORTAL_SMTP_SECURITY` | 否 | `starttls` | 仅 `starttls` / `ssl` / `plain`（大小写敏感；两侧空白会 strip） |
| `PORTAL_SMTP_USERNAME` | 否 | 空 | 与 `PASSWORD` 必须同时非空或同时为空（strip 后判空）；空=不登录（允许本地 relay） |
| `PORTAL_SMTP_PASSWORD` | 否 | 空 | 仅空白视为空；非空时**原样保留（不 strip）**；不进 repr / 日志 / 返回 |
| `PORTAL_SMTP_FROM` | 是 | 无 | 简单地址 `x@y`（单 `@`、无空白/CR/LF/逗号/分号/尖括号/引号）；原始值含 CR/LF 直接拒 |
| `PORTAL_SMTP_TIMEOUT_SECONDS` | 否 | `10` | 数值且 `0 < timeout <= 120`（拒绝 NaN/Inf/非数字） |
| `PORTAL_SMTP_REPLY_TO` | 否 | 空 | 非空时须为简单地址 `x@y`，且原始值不含 CR/LF |
| `PORTAL_SMTP_READY` | **已废弃 / 不读取** | — | 旧开关；`mailer.py` 与 Portal（`http_api.py`）均不再读取；空配置 + `PORTAL_SMTP_READY=1` 仍是 `invalid_config` / 未就绪 |

`from_env` 解析规则补充：

- 缺必填（`HOST` / `FROM`）或任何非法值一律抛 `MailerError("invalid_config", 安全消息)`（fail-closed）；
- 安全消息只说明变量名与规则，不回显变量值（尤其密码）；
- `security=plain` 且主机不在 loopback 白名单 → `MailerError("invalid_config")`。

## 3. TLS / SSL / 仅 loopback plain 规则

| `security` | 连接流程 | 允许主机 |
|---|---|---|
| `ssl` | `smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())` → `ehlo()` | 任意合法主机 |
| `starttls` | `smtplib.SMTP(host, port, timeout=timeout)` → `ehlo()` → `starttls(context=ssl.create_default_context())` → `ehlo()` | 任意合法主机 |
| `plain` | `smtplib.SMTP(host, port, timeout=timeout)` → `ehlo()` | **仅** `127.0.0.1` / `localhost` / `::1`；其他主机配置即 `invalid_config`，禁止明文外发 |

发送阶段统一：

- 仅当 `username` 非空时执行 `login(username, password)`；
- `send_message(msg)`（`email.message.EmailMessage`：From / To / Subject / 可选 Reply-To；纯文本 UTF-8 正文）；
- 成功：`quit()`；`quit()` 异常不影响已成功结果，只做安全 `close()`；
- 失败：`close()` 安全关闭（吞掉关闭异常，不掩盖原始错误）；不调用 `quit()`。

邮件内容约定：

- 主题固定 `【Bandi】Go-Live 验证码`（**不含验证码**）；
- 正文含验证码、有效期（分钟）与「请勿转发」提示；不含密码或其他环境秘密；
- 返回值只含 `sent` 与 `security`，不返回 code / 邮件原文 / 原始服务器响应。

## 4. 安全错误语义

稳定错误码（`MAILER_ERROR_CODES`）：

| code | 触发场景 |
|---|---|
| `invalid_config` | 配置缺失/非法、plain 非 loopback、未配置 config、`expires_minutes` 非法、非 `SmtpConfig` |
| `invalid_recipient` | `to_email` 非法（空、无 `@`、多 `@`、含 CR/LF/空白/逗号/分号/尖括号等） |
| `invalid_code` | `code` 非 6 位 ASCII 数字（空、换行、空白、非 6 位、全角数字等） |
| `connect_failed` | 连接阶段 `SMTPConnectError` / `OSError` / `TimeoutError`（含连接超时、握手 ehlo 失败） |
| `tls_failed` | SSL 握手/证书校验失败、STARTTLS 不受支持或失败、STARTTLS 后握手失败 |
| `auth_failed` | `SMTPAuthenticationError`（如 535）或登录阶段其它 `SMTPException`/`OSError` |
| `send_failed` | 发送阶段 `SMTPException` / `OSError`（如 RCPT 550、DATA 451、服务器断连） |

安全语义：

- 异常消息为固定安全短语，**不含 OTP code、SMTP 密码、完整邮件正文、原始服务器响应**；
- 异常链统一 `raise ... from None`（格式化 traceback 也不回显原始异常）；
- `MailerError.__repr__` 只输出 `MailerError(code='...')`；
- 模块内**不调用 `print`、不导入 `logging`、不落盘**任何内容；
- `SmtpConfig` 的 `password` 字段 `repr=False`；`public_summary()` / `safe_config_status()` 只返回布尔与
  端口/模式/超时等非敏感值，不返回密码、地址原文或完整 env。

## 5. 与 Portal 的接线（TASK-109）

### 5.1 就绪判定

- `http_api.smtp_ready()` 改为 `portal_mailer.configured_from_env()`：缺/坏配置返回 `False` 不抛；
  **不再读取**旧 `PORTAL_SMTP_READY`（`http_api.py` 源码内已无该字面量）。
- `/api/portal/engagement` 响应顶层新增 `smtp_ready`（布尔，随当前 `PORTAL_SMTP_*` 配置实时反映；未配置 `false`）。
- 未配置时：`/api/portal/otp/go-live` → 503 `smtp_not_configured`（不发信、不签发）；
  `/api/portal/approvals/go-live`（approved）→ 503 `smtp_not_configured`。

### 5.2 `_route_otp` 流程与失败语义

顺序保持不变：

1. `_require_current_snapshot` → 409 `snapshot_stale`；
2. `if not smtp_ready()` → 503 `smtp_not_configured`；
3. 角色非 `client_approver` → 403 `forbidden`；
4. `approval_role` 不在 `business / risk` → 403 `approval_role_invalid`；
5. `request_go_live_otp` 内核绑定签发（原 OTP 规则/加盐/频控/绑定不变）；
6. 取当前配置并调 `portal_mailer.send_go_live_otp(config, to_email=session.email, code=issued.code, expires_minutes=10)`。

成功：

- 响应**只含** `{"challenge_id": "..."}`；绝不回传 OTP code / 邮件正文 / SMTP 密码；
- 不打印、不落盘 raw code。

发送失败（`portal_mailer.MailerError` 的**任何** code，含签发后配置变坏的 `invalid_config`）：

- 调 `otp.invalidate_otp_challenge(data_dir, engagement_id=..., challenge_id=issued.challenge_id, reason=<MailerError.code>)`：
  - 在 `store.LOCK` 内原子写该 challenge 的 `superseded_at`（不可再用）；
  - **不删除** OTP 文件；不回滚此前已被新申请作废的旧 challenge；不改变原有 OTP 规则；
  - 写审计 `otp_delivery_failed`：`result=failed`，含 `engagement_id / actor_email / actor_role / object_type=otp /
    object_id=challenge_id / version=snapshot_sha256`，`detail` 仅含 `purpose / step / challenge_id / reason`（安全错误码）；
    绝不写 OTP code、SMTP 密码、原始邮件内容或服务器响应；
- 返回固定安全 `HttpError(503, "smtp_send_failed", "验证码邮件发送失败，请稍后重试")`（不泄漏 provider 原文/密码/code）；
- **不创建**批准记录；该 challenge 之后用于批准时由 `verify_otp` 判 `superseded` → HTTP 400 `otp_superseded`。

`invalidate_otp_challenge(data_dir, *, engagement_id, challenge_id, reason="smtp_send_failed", now=None) -> bool`：

- `challenge_id` 非安全 id / engagement 目录非法 / 文件不存在 → 返回 `False`（不抛）；
- 重复调用不会改写已写入的 `superseded_at`；
- `reason` 仅接受 `^[a-z0-9_]{1,64}$`，其余折叠为 `unknown`（防注入/泄漏）。

## 6. 本地 fake SMTP 测试说明

- `tests/unit/test_portal_mailer.py`：纯标准库（`socket` / `socketserver` / `threading`）最小 SMTP sink，
  只绑定 `127.0.0.1:0`；覆盖 EHLO/HELO/AUTH/MAIL/RCPT/DATA（反转 dot-stuffing）/RSET/NOOP/QUIT 与错误路径；
- `tests/unit/test_portal_http.py` / `test_portal_audit_recovery.py` / `test_portal_releases.py`：
  TASK-109 起，原来只设 `PORTAL_SMTP_READY=1` 的用例改为**受控真实配置 + 本地 loopback 假 SMTP 真收发**
  （`PORTAL_SMTP_HOST=127.0.0.1`、`PORTAL_SMTP_PORT=<假服务端口>`、`PORTAL_SMTP_SECURITY=plain`、
  `PORTAL_SMTP_FROM=...`）；仍用固定测试码完成批准，并断言假 SMTP 实际收到邮件；
- `tests/unit/test_portal_otp_delivery.py`（TASK-109 新增）：旧开关不放行、`smtp_ready()` 配置派生、
  假 SMTP 端到端（From/To/Subject/正文/有效期 → 从邮件取码 → 双签 approved）、连接失败 / DATA 拒收 /
  签发后配置变坏三种失败语义（challenge 作废 + 审计 + 无批准 + 无 raw code / 假密码泄漏）、
  路由顺序/角色错误、作废 helper 边界、静态卫生（`http_api.py` 源码不含 `PORTAL_SMTP_READY`、无 print/logging）；
- 所有假 SMTP 仅监听 `127.0.0.1` 动态端口，不联网、不连真实 SMTP；测试 teardown 关闭。

运行：

```
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_otp_delivery.py -q -p no:cacheprovider
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_audit_recovery.py tests/unit/test_portal_releases.py tests/unit/test_portal_mailer.py -q -p no:cacheprovider
.venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s
```

## 7. 遗留 / 未做

- **真实外部 SMTP smoke：已完成（2026-12-21，历史记录）**：阿里云 DirectMail `mail.qinlihang.com` 验证、`no-reply@mail.qinlihang.com` 发信地址、经 `smtpdm.aliyun.com:465` 真实外发已收到；临时隔离 Portal HTTP 的 `/api/portal/otp/go-live` 返回 200、`smtp_ready=true`、响应只含 `challenge_id`。详见 [`docs/fde-aliyun-directmail-setup.md`](fde-aliyun-directmail-setup.md)。凭据只在本地 gitignored 密钥文件；真实部署前需按安全操作要求重设/轮换本地生成的 SMTP 密码。
- `v2/portal/mailer.py` 本单未改（安全语义保持不变）；
- 前端 OTP 入口仍保持原状（本单未改前端）；
- 部署环境需按第 2 节变量注入真实配置；未注入时 Portal 保持 fail-closed（503 `smtp_not_configured`）。
