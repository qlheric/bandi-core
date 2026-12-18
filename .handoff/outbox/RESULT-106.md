# RESULT-106　对应 TASK-106

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-18（按 TASK-106 卡片日期） |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/mailer.py` | 新增：独立真实 SMTP 发信适配器（纯标准库；`SmtpConfig` / `MailerError` / `send_go_live_otp` / `safe_config_status` / `configured_from_env`） | 473 行 |
| `tests/unit/test_portal_mailer.py` | 新增：配置/参数/真实 loopback 假 SMTP 收发/错误路径/静态测试，共 140 条（参数化展开后） | 986 行 |
| `docs/fde-mail-adapter.md` | 新增：适配器现状、环境变量表、TLS/SSL/plain 规则、安全错误语义、fake SMTP 测试说明、接线计划、未做项 | 131 行 |
| `.handoff/outbox/RESULT-106.md` | 新增：本回执 | — |

未改动 Portal 路由 / `smtp_ready` / 旧 tests / models / store / events / 前端 / 配置；未引入依赖；
未读、未改 review-receipts；未 commit / push；未联网；未改 settings；未调其它 agent；未打印任何 env 值。
未使用 TASK Capability 里允许的内联替换脚本，未新建仓外临时文件。

## 2. 关键 diff 摘要（新文件要点）

### `v2/portal/mailer.py`

- 常量：
  - `SMTP_SECURITY_MODES = ("starttls", "ssl", "plain")`
  - `LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")`
  - `MAILER_ERROR_CODES = ("invalid_config", "invalid_recipient", "invalid_code", "connect_failed", "tls_failed", "auth_failed", "send_failed")`
  - 默认值：`DEFAULT_PORT=587`、`DEFAULT_SECURITY="starttls"`、`DEFAULT_TIMEOUT=10.0`、`MAX_TIMEOUT_SECONDS=120.0`、`OTP_EXPIRES_MIN=1`、`OTP_EXPIRES_MAX=24`
- `MailerError(Exception)`：`code` + 安全 `message`；`__repr__` 只返回 `MailerError(code='...')`；所有内部抛出统一 `raise ... from None`。
- `SmtpConfig`（frozen dataclass）：`host / port / security / username / password(field(repr=False)) / sender / timeout / reply_to=""`；
  - `from_env(env=None)`（默认 `os.environ`）：
    - `PORTAL_SMTP_HOST` 必填；原始值含 CR/LF 直接拒，且须无空白/控制字符；
    - `PORTAL_SMTP_PORT` 默认 587，十进制 `1..65535`；
    - `PORTAL_SMTP_SECURITY` 默认 `starttls`，仅 `starttls|ssl|plain`（大小写敏感，两侧空白 strip）；
    - `PORTAL_SMTP_USERNAME` strip 后判空；`PORTAL_SMTP_PASSWORD` 仅空白视为空、非空原样保留（不 strip）；二者必须同时非空或同时为空；
    - `PORTAL_SMTP_FROM` 必填，简单地址 `x@y`（单 `@`、无 CR/LF/空白/逗号/分号/尖括号/引号）；原始值含 CR/LF 直接拒；
    - `PORTAL_SMTP_TIMEOUT_SECONDS` 默认 10，有限数值且 `0 < timeout <= 120`（拒 NaN/Inf/非数字）；
    - `PORTAL_SMTP_REPLY_TO` 可选，非空须合法且原始值无 CR/LF；
    - `security=plain` 且主机不在 loopback 白名单 → `invalid_config`；
    - **不读取** `PORTAL_SMTP_READY`（源码中无此字符串，测试静态断言）。
  - `is_configured()`：完整性与 plain-loopback 兜底校验；`public_summary()`：只返回 `configured/host_set/port/security/username_set/password_set/sender_set/reply_to_set/timeout`。
- `safe_config_status(env=None)`：在 `public_summary()` 的 9 个安全字段外增加 `error`（`""` 或错误码）；非法项 `port=None` / `security=""` / `timeout=None`，不抛异常、不回显原值。`configured_from_env(env=None)`：安全返回 bool。
- `send_go_live_otp(config, *, to_email, code, expires_minutes=10)`：
  - 校验顺序：config（`isinstance` + `is_configured()`）→ `to_email` → `code`（严格 6 位 ASCII 数字）→ `expires_minutes`（`1..24` 整数，bool 不算），全部在联网之前；
  - `EmailMessage`：From=config.sender、To=to_email、可选 Reply-To；Subject 固定 `【Bandi】Go-Live 验证码`（不含验证码）；纯文本 UTF-8 正文含验证码、有效期（分钟）与勿转发提示；
  - `ssl`：`SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())` → `ehlo()`；
  - `starttls`：`SMTP(...)` → `ehlo()` → `starttls(context=ssl.create_default_context())` → `ehlo()`；
  - `plain`：`SMTP(...)` → `ehlo()`（仅 loopback，config 与 `_open_connection` 双重兜底）；
  - 有 username 才 `login(username, password)`；随后 `send_message(msg)`；成功 `quit()`（quit 异常不影响结果，改安全 `close()`）；
  - 失败 `close()` 安全关闭（关闭异常吞掉，不掩盖原错误）；
  - 错误映射：`SMTPAuthenticationError` → `auth_failed`；`SMTPConnectError/OSError/TimeoutError`（连接阶段）→ `connect_failed`；SSL/STARTTLS 相关 → `tls_failed`；发送阶段 `SMTPException/OSError` → `send_failed`；
  - 返回 `{"sent": True, "security": config.security}`，不含 code / 邮件正文 / 原始服务器响应；无 `print`、无 `logging`、不落盘。
- `__all__` 导出上述 API 与常量。

### `tests/unit/test_portal_mailer.py`

- 测试内 `_FakeSmtpServer`（纯标准库 `socket/socketserver/threading`，绑 `127.0.0.1:0` 动态端口）：
  支持 `EHLO`（`SIZE`/`8BITMIME`/`AUTH PLAIN LOGIN`）、`HELO`、`AUTH`（235 或 535）、`MAIL FROM`、`RCPT TO`（可配 550）、
  `DATA`（反转 dot-stuffing 收集原文）、`RSET`、`NOOP`、`QUIT`；teardown 关闭；可配 `greeting_delay` 做超时用例。
- 真实 `smtplib` 经 `127.0.0.1` plain 发信，解析收到的 `EmailMessage` 校验 From/To/Subject/Reply-To/正文/命令序列。
- 配置、参数校验、错误路径、静态与导出断言见 §5。

## 3. 探针 / 基线（§1.5，开工时真实输出）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git log --oneline -5
9a96ef3 docs(handoff): 记录门禁浏览器验收与模板回流契约交付
12dc9a6 docs(handoff): 验收 TASK-105
f103dc3 docs(handoff): 验收 TASK-104
6002e73 feat(fde): TASK-105 模板目录复用证据与产品回流契约
1c79e50 test(fde-ui): TASK-104 真实 Chrome 门禁四态 E2E
$ git status --porcelain -uall
?? .handoff/inbox/TASK-106.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
$ git rev-parse HEAD
9a96ef3f6bd4cd11c64d403235c7dcd8e1116a10
```

- 基线 HEAD `9a96ef3` 与 `_Depends:_` 一致；未跟踪 review-receipts 未读未改。
- 本机当前未配置 SMTP 环境变量；本单未打印任何 env 值。

## 4. 我亲跑过的自测（真实输出）

### 4.1 红：模块未实现时（先落测试、后写模块）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_mailer.py -q -p no:cacheprovider
=================================== ERRORS ====================================
______________ ERROR collecting tests/unit/test_portal_mailer.py ______________
ImportError while importing test module 'G:\Agentwork_v2\tests\unit\test_portal_mailer.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
G:\develop\Python\Lib\importlib\__init__.py:88: in import_module
    return _bootstrap._gcd_import(name[level:], package, level)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
tests\unit\test_portal_mailer.py:40: in <module>
    from v2.portal import mailer  # noqa: E402
    ^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E   ImportError: cannot import name 'mailer' from 'v2.portal' (G:\Agentwork_v2\v2\portal\__init__.py)
=========================== short test summary info ============================
ERROR tests/unit/test_portal_mailer.py
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 0.41s
```

### 4.2 中间一轮（首次实现后）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_mailer.py -q -p no:cacheprovider
...
3 failed, 135 passed in 8.04s
```

> 失败详情已截断，只保留摘要行。三处失败及处理（均已修复后重跑全绿）：
> ① `FROM` 尾随 `\n` 被 `strip()` 掩盖成合法 → **改实现**：`HOST/FROM/REPLY_TO` 原始值含 CR/LF 直接拒；
> ② 测试把 `security="ssl "` 当非法（实现 strip 后合法）→ 测试改用真正非法值 `sslv3`；
> ③ 发送失败用例的假 SMTP 桩缺 `login` 方法 → 补桩。另把校验类测试端口改为动态空闲端口，避免依赖 2525 未占用。

### 4.3 判据 1：SMTP 适配器 + 本地假服务测试（最终）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_mailer.py -q -p no:cacheprovider
........................................................................ [ 51%]
....................................................................     [100%]
140 passed in 8.01s
```

真实 loopback 收发两条单独展示（其余 138 条被 `-k` 反选）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_mailer.py -q -p no:cacheprovider -k "real_loopback" -v
============================= test session starts ==============================
platform win32 -- Python 3.14.7, pytest-9.2.0, pluggy-1.7.0
rootdir: G:\Agentwork_v2
configfile: pyproject.toml
plugins: anyio-4.16.0
collected 140 items / 138 deselected / 2 selected

tests\unit\test_portal_mailer.py ..                                      [100%]

====================== 2 passed, 138 deselected in 0.20s ======================
```

**fake SMTP 收到邮件验证摘要（不贴验证码值）**：

- 未鉴权 plain 用例：sink 收到 1 封；命令序列 `EHLO → MAIL → RCPT → DATA → QUIT`；
  `MAIL FROM:<no-reply@bandi.test>`、`RCPT TO:<client@example.test>`；
  解析 `EmailMessage`：From=`no-reply@bandi.test`、To=`client@example.test`、
  Subject=`【Bandi】Go-Live 验证码`、无 Reply-To、`Content-Type: text/plain`；
  正文含 6 位验证码（值不贴）、`15` 与 `分钟`、`转发` 提示；Subject 不含验证码；原文不含密码哨兵；
  返回值 `{"sent": True, "security": "plain"}` 的 repr 不含验证码。
- 带鉴权 + Reply-To 用例：命令序列含 `AUTH`；`Reply-To: support@bandi.test`；
  正文含验证码（值不贴）与 `10 分钟`；返回值 repr 不含验证码 / 密码哨兵。
- 错误路径：未监听 loopback 端口 → `connect_failed`；只连不说话端口（timeout 0.15s）→ `connect_failed`；
  假服务 535 → `auth_failed`（`str/repr/traceback` 无验证码与密码哨兵，`__cause__ is None`、`__suppress_context__ is True`）；
  假服务不声明 STARTTLS → `tls_failed`；`SMTP_SSL` 抛 `ssl.SSLError` → `tls_failed`；
  RCPT 550 → `send_failed`；DATA 451 → `send_failed`；close 抛异常不掩盖原错误；quit 抛异常不影响已成功结果。

### 4.4 判据 2：Portal 现有回归

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_audit_recovery.py -q -p no:cacheprovider
........................................................................ [ 49%]
........................................................................ [ 98%]
..                                                                       [100%]
146 passed in 56.74s
```

### 4.5 判据 3：边界与卫生（写本回执前）

```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-106.md
?? docs/fde-mail-adapter.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_mailer.py
?? v2/portal/mailer.py
$ git diff --name-only
（空输出）
```

- 仅 Boundary 新增 3 个业务文件 + 既有未跟踪项；`git diff --name-only` 为空（无已跟踪文件改动）。
- 写完本回执后，`git status` 只会额外多出 `.handoff/outbox/RESULT-106.md`（Boundary 第 4 个文件），其余不变。
- 说明：本会话 shell 为 Git Bash；判据的 PowerShell 命令等价改写为 `.venv/Scripts/python.exe -m pytest ...`
  （正斜杠、无 `./` 前缀、单条命令、无多层 shell 嵌套）；输出为完整输出，无截断（4.2 摘要行已标注）。
- 副产品申报：pytest / Python 运行时生成的 `__pycache__/`、`*.pyc`（已被仓库忽略，未出现在 `git status`）；
  本单使用 `-p no:cacheprovider`，未生成 `.pytest_cache/`；未新建仓外临时脚本或文件。

## 5. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | SMTP 适配器+本地假服务测试 全绿，含真实 loopback SMTP 收发 | 通过 | §4.3：`140 passed in 8.01s`；真实 loopback 2 条通过 |
| 2 | Portal 现有回归 全绿（本单未接线，无行为变化） | 通过 | §4.4：`146 passed in 56.74s` |
| 3 | 仅 Boundary 文件 + 既有未跟踪 receipts | 通过 | §4.5：仅 3 个 Boundary 新增 + 既有 3 个未跟踪；`git diff --name-only` 为空 |

### 对照 TASK §2 契约覆盖

- A.1 配置：`SmtpConfig` 字段 / `from_env` / `is_configured` / `public_summary` 全覆盖（`test_from_env_defaults_and_valid_starttls`、`test_from_env_reads_all_fields`、`test_from_env_uses_os_environ_when_env_is_none`、`test_config_is_frozen_and_password_hidden_from_repr`、`test_public_summary_has_only_safe_fields`、`test_manual_config_is_configured_checks`）。
- A.1 校验：缺 HOST/FROM（`test_from_env_missing_or_bad_required_fields`）；坏 PORT 0/65536/非数字/负数/小数（`test_from_env_rejects_bad_port`、边界 `test_from_env_accepts_port_boundaries`）；坏 SECURITY/未知/大小写（`test_from_env_rejects_bad_security`）；用户名密码配对与空白（`test_from_env_rejects_unpaired_credentials`、`test_from_env_accepts_empty_or_paired_credentials`）；坏 timeout 0/负/非数字/NaN/Inf/>120（`test_from_env_rejects_bad_timeout`、边界 `test_from_env_accepts_timeout_boundaries`）；坏 from/reply_to 含 CRLF（`test_from_env_rejects_bad_from`、`test_from_env_rejects_bad_reply_to`、`test_from_env_accepts_simple_sender_and_reply_to`）；plain 非 loopback 拒（`test_plain_rejects_non_loopback_hosts`）；plain loopback 白名单允许（`test_plain_allows_loopback_hosts`）；starttls/ssl 外部配置允许不连接（`test_starttls_and_ssl_allow_external_host_config_without_connecting`）；旧 `PORTAL_SMTP_READY=1` 不使空配置 ready（`test_legacy_ready_flag_does_not_make_empty_config_ready`、`test_legacy_ready_flag_is_ignored_for_valid_config`）；`safe_config_status` 无密码/无原文（`test_safe_config_status_matches_public_summary_and_hides_values`、`test_safe_config_status_invalid_values_are_safe`、`test_invalid_config_error_never_echoes_password_sentinel`）。
- A.2 `MailerError`：错误码集合与 repr/str（`test_mailer_error_repr_only_shows_code`、`test_mailer_exports_required_api_and_constants`）。
- A.3 `send_go_live_otp`：参数校验（`test_send_rejects_invalid_recipient`、`test_send_rejects_invalid_code_without_echo`、`test_send_rejects_invalid_expires_minutes`、`test_send_accepts_expires_minutes_boundaries_in_validation`、`test_send_rejects_unconfigured_config`、`test_send_rejects_non_config_object`、`test_validation_happens_before_network`）；邮件构造与协议流程（§4.3 两个真实用例 + `test_ssl_uses_default_context_and_expected_constructor_args`、`test_starttls_sequence_ehlo_starttls_ehlo_login_send_quit`）；错误映射（§4.3 错误路径各用例）。
- A.4 导出：`test_mailer_exports_required_api_and_constants`。
- B.5 本地假 SMTP 服务：测试内 `_FakeSmtpServer`（纯标准库、`127.0.0.1:0`、teardown 关闭）；真实 smtplib 收发与解析验证见 §4.3；错误路径与静态断言见 §4.3、§5。
- C.6 文档：`docs/fde-mail-adapter.md`（现状/未接 Portal、环境变量表、TLS/SSL/plain 规则、安全错误语义、fake SMTP 测试说明、接线计划、未做外部 smoke）。

### 新测试「修复前会红」理由

- 已实测红：测试先于模块落盘运行，采集阶段 `ImportError: cannot import name 'mailer' from 'v2.portal'`（§4.1）。
- 模块存在但契约缺失时对应断言会红（构造性说明，非逐条实测）：删 HOST/FROM 必填校验 → `test_from_env_missing_or_bad_required_fields` 红；plain 不拒非 loopback → `test_plain_rejects_non_loopback_hosts` 红；旧开关被当真 → `test_legacy_ready_flag_does_not_make_empty_config_ready` 红；535 不映射 `auth_failed` → `test_auth_failed_535_maps_to_auth_failed_without_leaking` 红；异常链或返回值带出 code/password → 各 traceback/repr 断言红；正文缺验证码/有效期/勿转发 → 真实收发用例红。
- 反向验证（回退改动 → 变红 → 恢复 → 变绿）未执行：本单为纯新增模块 + 新测试，无旧行为可回退；Capability 也未用于回退实验。

## 6. 遗留 / 不确定 / 需要拍板

- 未接 Portal（按 TASK）：`v2/portal/http_api.py` 的 `smtp_ready()` / `_route_otp` / Go-Live 批准路径未改，仍读旧 `PORTAL_SMTP_READY` 开关；Portal 现有行为与回归测试不变。
- 未做真实外部 SMTP smoke：本机未配置 SMTP 环境变量，本单不联网；等有真实中继账号后单独 smoke。
- 口径确认（已按 TASK 固定实现并在文档/测试写明，如需调整请拍板）：
  - `expires_minutes` 非法归为 `invalid_config`（落在 TASK 给出的稳定错误码集合内）；
  - `code` 严格 6 位 ASCII 数字（全角数字、空白、换行、非 6 位均 `invalid_code`）；
  - `USERNAME` strip 后判空；`PASSWORD` 仅空白视为空、非空原样保留（不 strip）；
  - `HOST/FROM/REPLY_TO` 原始值含 CR/LF 直接拒（不靠 strip 掩盖）；
  - `SECURITY` 大小写敏感，两侧空白 strip；
  - plain 白名单为精确 `127.0.0.1` / `localhost` / `::1`；
  - `send_go_live_otp` 返回 `{"sent": True, "security": config.security}`；`safe_config_status` 额外含 `error` 字段。

## 7. 建议下一步

- 下一步单（接线）：Portal `smtp_ready()` 改为由 `SmtpConfig.from_env()` / `configured_from_env()` 派生（替换 `PORTAL_SMTP_READY` 开关，未配置仍 503 `smtp_not_configured`）。
- 在 `_route_otp`（及 Go-Live 批准发信路径）签发 OTP 后调用 `send_go_live_otp`；**发送失败必须作废 challenge**（写 `superseded_at` 或等价失效），HTTP 响应绝不回传 code。
- 审计只记成功/失败与安全错误码，不记 code / 密码 / 邮件正文。
- 有真实中继账号后做外部 smoke（真实 TLS 证书、AUTH、收件到达），并保留本地 fake SMTP 回归。
- 部署侧按 `docs/fde-mail-adapter.md` 第 2 节注入环境变量并轮换密码。

## 8. 下次接着做什么

- 做到哪了：TASK-106 独立 SMTP 适配器完成，已新增 `v2/portal/mailer.py`、`tests/unit/test_portal_mailer.py`、`docs/fde-mail-adapter.md` 与本回执；新测试 140 绿、Portal 回归 146 绿、`git diff --name-only` 为空、git status 仅 Boundary 新增 + 既有未跟踪。
- 下一步第一件事：等大脑验收 TASK-106；若接下一单（Portal 接线），先读 `.handoff/inbox/` 最新 TASK 再按 Boundary 执行，先改 `http_api.smtp_ready()` 为配置派生并补接线测试。
- 要绕开的坑：① 判据命令单独跑 `.venv/Scripts/python.exe -m pytest ...`，别和 `;`/`tail`/`echo` 串联（Git Bash 下会被权限闸拦）；② 旧 `PORTAL_SMTP_READY` 不得被新适配器读取（静态测试已锁死源码不含该字符串），接线时只在 Portal 侧替换；③ 发信失败必须作废 challenge，且任何错误路径不得把 OTP code / 密码写进响应、日志、异常或审计；④ 测试里只用 loopback（`127.0.0.1:0`），别让新测试连真实外部 SMTP。
