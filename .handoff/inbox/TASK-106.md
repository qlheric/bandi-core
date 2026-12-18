# TASK-106　真实 SMTP 适配器（独立模块 + 本地假 SMTP 实收发测试）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-18 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-18 脑验收：SMTP 适配器+假服务 140 passed；Portal 回归 146 passed） |
| **_Boundary:**（只许动） | `v2/portal/mailer.py`（新增）、`tests/unit/test_portal_mailer.py`（新增）、`docs/fde-mail-adapter.md`（新增）、`.handoff/outbox/RESULT-106.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent、不得连任何非 loopback 服务 |
| **_Depends:_**（依赖） | 当前 HEAD `9a96ef3`；用户同意先做本地适配器+假服务测试；真实账号后再 smoke |
| **_Commit:_**（对应提交） | 32681d6 |

## 1. 目标

先交付一个**独立、可本地验证**的真实 SMTP 发信适配器（不先接 Portal 生产路由）：从环境变量读取配置，用标准库 `smtplib` 支持 STARTTLS / SMTPS / 仅 loopback 的 plaintext 测试模式，发送 Go-Live OTP 邮件；错误一律归一为安全 `MailerError`，**不返回/记录 OTP code、密码、完整邮件原文**。用本机 loopback 假 SMTP 服务真跑收发（不联网），确保等有真实中继后只差配置/接线与外部 smoke。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `9a96ef3`；未跟踪 review-receipts 不读不改不提交。**本机当前未配置 SMTP 环境变量**；不要打印任何 env 值。

## 2. 契约

只新增 Boundary；纯标准库；不改 Portal 任何现有路由/`smtp_ready`/测试/配置；默认无配置即不可用；不联网（测试仅 127.0.0.1/::1）。

### A. 新模块 `v2/portal/mailer.py`

1. `SmtpConfig`（frozen dataclass 或等价）：
   - 字段：`host: str`、`port: int`、`security: str`（`"starttls"|"ssl"|"plain"`）、`username: str`、`password: str`（`repr=False`，不可进 repr/日志/返回）、`sender: str`、`timeout: float`、可选 `reply_to: str = ""`；`is_configured() -> bool`。
   - `SmtpConfig.from_env(env: Mapping[str,str] | None = None)`（默认 `os.environ`）读取：
     * `PORTAL_SMTP_HOST`（必填非空）；
     * `PORTAL_SMTP_PORT`（默认 587；必须 int 1..65535）；
     * `PORTAL_SMTP_SECURITY`（缺省 `starttls`；仅允许 `starttls|ssl|plain`）；
     * `PORTAL_SMTP_USERNAME` / `PORTAL_SMTP_PASSWORD`（要么都非空、要么都空；空=不登录，允许本地 relay；密码不能留空白？strip 处理写清）；
     * `PORTAL_SMTP_FROM`（必填非空，简单合法 `x@y` 且不含 CR/LF）；
     * `PORTAL_SMTP_TIMEOUT_SECONDS`（缺省 10；数值 0<timeout<=120；非法失败）；
     * `PORTAL_SMTP_REPLY_TO`（可选；非空时须合法且无 CR/LF）；
     * `PORTAL_SMTP_READY` **不读取**（防止旧开关被误当真实能力）；缺配置时返回 `is_configured False` 的安全配置对象或抛 `MailerError("invalid_config")`？固定： `from_env` 对缺失必填/非法值抛 `MailerError("invalid_config", 安全消息)`；`is_configured()` 可对结果 True；可另提供 `from_env_optional` 或允许 `configured_from_env(env)` 安全诊断；测试固定。
     * **plain 只允许 loopback host**：`127.0.0.1`、`localhost`、`::1`（或等价）；非 loopback + plain → `MailerError("invalid_config")`，禁止明文外发。
   - `public_summary()` 或 `safe_config_status(env)`：仅返回 `configured/host_set/port/security/username_set/password_set/sender_set/reply_to_set/timeout` 等布尔/非敏感值，绝不返回 password/完整 env；供未来诊断用。
2. `MailerError(Exception)`：`code` ∈ `invalid_config|invalid_recipient|invalid_code|connect_failed|tls_failed|auth_failed|send_failed`（或等价稳定集合）；`str(exc)` 不包含 OTP code/password/原始邮件正文；不要 `repr` 泄露。
3. `send_go_live_otp(config, *, to_email, code, expires_minutes=10) -> dict` 或等价：
   - 校验 config/is_configured；`to_email` 简单合法（单地址、含 `@`、不含 CR/LF/空白/逗号分号等；不引入 `email_validator`）；`code` 非空、建议 6 位数字（与 OTP 内核一致；拒 CR/LF/空白，限长度）；`expires_minutes` 1..24 整数；
   - 用 `email.message.EmailMessage` 构造：From=config.sender（有 reply_to 可设 Reply-To），To=to_email，Subject 中文/英文清晰（例如 `【Bandi】Go-Live 验证码`）；纯文本正文必须含验证码、有效期、提示不要转发；不得含 `config.password`/环境其他秘密；
   - 连接：
     * `security=="ssl"` → `smtplib.SMTP_SSL(config.host, config.port, timeout=config.timeout, context=ssl.create_default_context())`；可选 ehlo；
     * `security=="starttls"` → `smtplib.SMTP(host, port, timeout)`，`ehlo()`，`starttls(context=ssl.create_default_context())`，再 `ehlo()`；
     * `security=="plain"` → `smtplib.SMTP(host, port, timeout)`（仅 loopback 由 config 保证）；ehlo；
     * 若 username 非空：`login(username, password)`；
     * `send_message(msg)`；正常结束 `quit()`；异常时 `close()` 安全关闭（不要让 quit 异常掩盖原错误）；
     * 不把 OTP code 放入 Subject/日志/异常消息/返回值；返回 `{"sent": True}` 或含非敏感 metadata（如 `"security": config.security`），**不返回 code/message/raw server response**；
     * 捕获 `SMTPAuthenticationError` → auth_failed；`SMTPConnectError/OSError/TimeoutError` 连接阶段 → connect_failed；STARTTLS/SSL 相关 → tls_failed；发送阶段 `SMTPException/OSError` → send_failed；异常链/消息不得回显 password/code；不调用外部网络（由 config 决定；测试用 loopback）。
4. 导出 `SmtpConfig`, `MailerError`, `send_go_live_otp`, `safe_config_status`（或等价）`__all__`。
### B. 新测试 `tests/unit/test_portal_mailer.py`

5. **本地假 SMTP 服务**：测试内用标准库（socket/socketserver/threading）实现最小 SMTP sink（声明 `EHLO` 支持能力、接收 `MAIL FROM`/`RCPT TO`/`DATA`、收集邮件原文、`QUIT`；不需要第三方库、不用非 loopback）；端口 0 动态、测试 teardown 关闭。至少一条真实 `smtplib` 经 127.0.0.1 plain 发信成功，解析收到的 EmailMessage 验证 From/To/Subject/正文含验证码与有效期；返回值/异常不输出 code/password；该测试证明真实协议收发（不是 mock）。
   - 覆盖 config：缺 HOST/FROM、坏 PORT（0/65536/非数字）、坏 SECURITY、未知 security、缺少成对 username/password、坏 timeout（0/负/非数字/>120）、坏 from/reply_to（含 CRLF）、plain 非 loopback 拒、plain localhost/127.0.0.1/::1 允许、starttls/ssl 允许外部配置（不实际连接）、旧 `PORTAL_SMTP_READY=1` 不使空配置变 ready、safe_config_status 不包含任何密码/code。
   - 错误路径：unused port connect_failed（loopback 临时端口，无服务）、坏收件人（含 CRLF/逗号/空）、坏 code（空/换行/非 6 位？按契约）、auth_failed（可用 monkeypatch smtplib 对象/服务返回 535 或等价，不联网；验证异常消息/ repr 不含 password/code）、发送失败 send_failed、超时（可通过极小 timeout 或 monkeypatch）至少覆盖主要路径；不要发真实外网。
   - 静态：不调用 `print`/logger 打印敏感内容、不含硬编码真实密码/OTP；文件纯标准库；旧测试全绿。
### C. 文档 `docs/fde-mail-adapter.md`

6. 说明真实 SMTP 适配器现状（独立模块，**尚未接 Portal `_route_otp`/`smtp_ready`**，当前 Portal 仍保持原行为）、环境变量表（只写变量名/含义/默认值，不写真实值）、TLS/SSL/仅 loopback plain 规则、安全错误语义（不记录/返回 code/password）、本地 fake SMTP 测试说明、等有中继后的接线计划（替换 `PORTAL_SMTP_READY` 开关为配置派生，OTP 发送失败作废 challenge，绝不回传 code；需下一步单）。明确未做真实外部 smoke。
## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | SMTP 适配器+本地假服务测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_mailer.py -q -p no:cacheprovider` | 全绿，含真实 loopback SMTP 收发 |
| 2 | Portal 现有回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider` | 全绿（本单未接线，应无行为变化） |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不改 Portal 路由/smtp_ready/旧 tests/models/store/events/前端；不发送任何真实外网邮件；不硬编码/打印密码或 OTP code 到 stdout/stderr/日志/异常/回执/测试失败；不落盘 raw OTP；不把旧 `PORTAL_SMTP_READY` 当真实适配器就绪；不引入依赖。
## 5. 回滚

删除新增 mailer/测试/文档/回执；Portal 行为未变。
## 6. 回执要求

写 `.handoff/outbox/RESULT-106.md`：探针/基线、模块 API/错误码/安全语义、§3 真实完整输出（含 fake SMTP 收到邮件验证摘要但**不贴 code**）、新测试与修复前会红理由、未接 Portal/真实 smoke 遗留、下次第一件事。禁止写 raw token/OTP/key。
