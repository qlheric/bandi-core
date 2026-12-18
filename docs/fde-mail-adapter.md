# FDE Portal 真实 SMTP 发信适配器（TASK-106）

> 状态：**独立模块已交付、本地假 SMTP 真收发测试通过；尚未接入 Portal 生产路由**。
> 当前 Portal（`v2/portal/http_api.py` 的 `smtp_ready()` / `_route_otp` / Go-Live 批准）
> **保持原行为不变**（仍只看旧开关 `PORTAL_SMTP_READY`），本单未改任何 Portal 路由、测试或配置。
> **未做真实外部 SMTP smoke**（本机未配置 SMTP 环境变量；测试只连 `127.0.0.1`）。

## 1. 现状与模块位置

| 文件 | 作用 |
|---|---|
| `v2/portal/mailer.py` | 新增：独立 SMTP 适配器（纯标准库 `smtplib` / `ssl` / `email`） |
| `tests/unit/test_portal_mailer.py` | 新增：配置校验、参数校验、本地假 SMTP 真收发、错误路径、静态卫生 |
| `docs/fde-mail-adapter.md` | 本文档 |

模块导出（`__all__`）：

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
| `PORTAL_SMTP_READY` | **不读取** | — | 旧开关；本适配器完全不读它，空配置 + `PORTAL_SMTP_READY=1` 仍是 `invalid_config` |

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

## 5. 本地 fake SMTP 测试说明

`tests/unit/test_portal_mailer.py` 内用纯标准库（`socket` / `socketserver` / `threading`）实现最小 SMTP sink：

- 只绑定 `127.0.0.1:0`（动态端口），不联网、不依赖第三方库；测试 teardown 关闭；
- 支持 `EHLO`（声明 `SIZE` / `8BITMIME` / `AUTH PLAIN LOGIN`）、`HELO`、`AUTH`（PLAIN/LOGIN，可配 235 或 535）、
  `MAIL FROM`、`RCPT TO`（可配 550）、`DATA`（反转 dot-stuffing 并收集原文）、`RSET`、`NOOP`、`QUIT`；
- 真实 `smtplib` 经 `127.0.0.1` plain 发信成功，解析收到的 `EmailMessage` 校验 From / To / Subject /
  Reply-To / 正文含验证码、有效期与勿转发提示；断言命令序列（`EHLO → MAIL → RCPT → DATA → QUIT`）与
  `AUTH` 出现，证明是真实协议收发而非 mock；
- 错误路径：未监听 loopback 端口 → `connect_failed`；只连不说话的 loopback 端口 + 极小 timeout → `connect_failed`；
  假服务返回 535 → `auth_failed`；假服务不声明 STARTTLS → `tls_failed`；monkeypatch `SMTP_SSL` 抛 `ssl.SSLError` →
  `tls_failed`；假服务 RCPT 550 → `send_failed`；并验证 `str/repr/traceback` 与返回值均不含 code / 密码哨兵；
- 配置/参数覆盖：缺 HOST/FROM、坏 PORT（0/65536/非数字/负数/小数）、坏 SECURITY（含未知/大小写不符）、
  用户名密码不成对、坏 timeout（0/负/非数字/NaN/Inf/>120）、坏 from/reply_to（含 CRLF）、
  plain 非 loopback 拒 / loopback 白名单允许、starttls/ssl 允许外部主机配置（不实际连接）、
  旧 `PORTAL_SMTP_READY=1` 不使空配置就绪、`safe_config_status` 不含任何密码/地址原文；
- 静态：AST 检查纯标准库导入、无 `print`/`logging`、源码不含 `PORTAL_SMTP_READY`。

运行：

```
.venv/Scripts/python.exe -m pytest tests/unit/test_portal_mailer.py -q -p no:cacheprovider
```

## 6. 接线计划（需下一步单；本单不做）

1. **就绪判定改为配置派生**：Portal `smtp_ready()` 改为基于 `SmtpConfig.from_env()` / `configured_from_env()`
   的配置派生结果，替换旧 `PORTAL_SMTP_READY` 开关；未配置时仍返回 503 `smtp_not_configured`。
2. **接入 OTP 发送**：在 `_route_otp`（及 Go-Live 批准需发信路径）签发 OTP 后调用 `send_go_live_otp`；
   **发送失败必须作废该 challenge**（写 `superseded_at` 或等价失效），HTTP 响应绝不回传 code；
   审计只记成功/失败与安全错误码，不记 code / 密码 / 邮件正文。
3. **配置与文档**：部署环境注入第 2 节变量；补充运维文档（变量表、轮换密码、证书校验依赖系统 CA）。
4. **真实外部 smoke**（有真实中继账号后单独执行）：验证真实 TLS 证书、AUTH、收件箱到达；
   本地 fake SMTP 测试继续保留作回归。

## 7. 明确未做

- 未接 Portal `_route_otp` / `smtp_ready`，Portal 现有行为与测试未改；
- 未做真实外部 SMTP smoke（无账号、本单不联网）；
- 未新增依赖、未改 `PORTAL_SMTP_READY` 旧开关、未落盘任何 OTP 或凭据。
