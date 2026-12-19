# RESULT-109　对应 TASK-109

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-19 |
| 结论 | 完成 |

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/portal/http_api.py` | 导入 `portal_mailer`；`smtp_ready()` 改 `configured_from_env()`（源码不再含旧开关字面量）；`engagement_view` 顶层新增 `smtp_ready`；`_route_otp` 签发后调 `SmtpConfig.from_env()` + `send_go_live_otp(..., expires_minutes=10)`，`MailerError` 时 `invalidate_otp_challenge` + 503 `smtp_send_failed`；成功只回 `challenge_id` | +26 / -4 |
| `v2/portal/otp.py` | 新增 `_REASON_RE` 与 `invalidate_otp_challenge(...)`（锁内写 `superseded_at`、不删文件、写 `otp_delivery_failed` 审计）；`__all__`/docstring 更新 | +48 / -1 |
| `tests/unit/test_portal_http.py` | 新增本地 loopback 假 SMTP、`_clear_smtp_env`/`_point_smtp_env`/`_smtp_env`/`fake_smtp`；原只设 `PORTAL_SMTP_READY=1` 的用例改为受控真实配置 + 假 SMTP 真收发（保留原断言并加收信断言）；`engagement` 视图精确键集合加 `smtp_ready` | +173 / -38 |
| `tests/unit/test_portal_audit_recovery.py` | 新增本地假 SMTP + `fake_smtp`；`test_http_otp_rejections_are_recorded_without_code` 改用配置 + 假 SMTP，断言收到邮件且原拒录断言保留 | +111 / -2 |
| `tests/unit/test_portal_releases.py` | 新增本地假 SMTP + `fake_smtp`；`test_d_explicit_publish_semantics_end_to_end` 改用配置 + 假 SMTP，断言双签两封邮件且原断言保留 | +111 / -2 |
| `tests/unit/test_portal_otp_delivery.py` | **新增**：9 个测试（旧开关失效、配置派生、假 SMTP 端到端、三种发送失败作废/审计、路由顺序、作废 helper 边界、静态卫生） | 新增 708 行 |
| `docs/fde-mail-adapter.md` | 更新为 TASK-109 已接入：旧 `PORTAL_SMTP_READY` 废弃不读、配置派生、失败作废/503/审计、成功只回 `challenge_id`、本地假 SMTP 验证方式、仍无真实阿里云 smoke | +78 / -44 |
| `.handoff/outbox/RESULT-109.md` | 本回执（新增） | 新增 |

**豁免申报 / 卫生说明**：
- 运行副产物：`__pycache__/`、`*.pyc`（被 `.gitignore` 忽略，未出现在 `git status`）；`.pytest_cache/` 未生成（所有 pytest 均带 `-p no:cacheprovider`）。
- 未读/未改/未提交 `fde-portal/review-receipts/`、`fde-ui/review-receipts/`（开工前已存在的未跟踪目录，原样保留）。
- 未改 `.handoff/inbox/TASK-109.md`、未改 `v2/portal/mailer.py`。
- 未 commit / push / 改 TASK 状态 / 调其它 agent / 联网。
- 落盘方式说明：Capability 允许的内联精确替换，首条合并脚本因命令超长被环境中止（未落盘任何改动），随后按文件拆成多次 `.venv/Scripts/python.exe` 内联脚本完成，每次替换前对全部 old 片段断言 `count == 1` 才写盘；新增测试用 Write 写入；未使用 Edit。

## 2. 关键 diff 摘要

`v2/portal/http_api.py`：

```python
from . import mailer as portal_mailer
...
def smtp_ready() -> bool:
    """SMTP 是否就绪（TASK-109）：由 PORTAL_SMTP_* 合法配置派生，缺/坏配置返回 False 不抛。

    旧的就绪开关已废弃且不再读取：只开旧开关不代表能发信，必须配置完整可用。
    """
    return portal_mailer.configured_from_env()
...
# engagement_view 顶层新增
"smtp_ready": smtp_ready(),
...
    issued = portal_approvals.request_go_live_otp(...)
    try:
        config = portal_mailer.SmtpConfig.from_env()
        portal_mailer.send_go_live_otp(config, to_email=session.email, code=issued.code,
                                       expires_minutes=10)
    except portal_mailer.MailerError as exc:
        portal_otp.invalidate_otp_challenge(
            data_dir, engagement_id=session.engagement_id,
            challenge_id=issued.challenge_id, reason=str(getattr(exc, "code", "") or "send_failed"),
        )
        raise HttpError(503, "smtp_send_failed", "验证码邮件发送失败，请稍后重试") from None
    _json(handler, 200, {"challenge_id": issued.challenge_id})
```

`v2/portal/otp.py`：

```python
_REASON_RE = re.compile(r"^[a-z0-9_]{1,64}$")

def invalidate_otp_challenge(data_dir, *, engagement_id, challenge_id,
                             reason="smtp_send_failed", now=None) -> bool:
    # store.LOCK 内：_read_json；superseded_at 为空则写 _iso(ts) + _write_json（原子写）
    # 不删 OTP 文件；不回滚旧 challenge 已 superseded；随后 append_audit(
    #   action="otp_delivery_failed", result="failed",
    #   engagement_id/actor_email/actor_role/object_type="otp"/object_id/version,
    #   detail={"purpose", "step", "challenge_id", "reason": safe_reason})  # 无 code/密码/邮件正文
```
- `invalidate_otp_challenge` 已加入 `__all__`；`reason` 非安全机器码折叠为 `unknown`；非法 id/不存在文件返回 `False` 不抛。
- `verify_otp` 原有 `superseded_at` 检查命中 → `OtpError("superseded")` → HTTP 400 `otp_superseded`（未改 OTP 规则）。

测试更新要点：
- 三份既有测试文件：新增 `_FakeSmtp`（只绑 `127.0.0.1:0`，支持 EHLO/HELO/MAIL/RCPT/DATA 反转 dot-stuffing/RSET/NOOP/QUIT，可配 DATA 拒收）、`_clear_smtp_env`、`fake_smtp`；原 `PORTAL_SMTP_READY=1` 全部替换为 `PORTAL_SMTP_HOST=127.0.0.1` + 假端口 + `PORTAL_SMTP_SECURITY=plain` + `PORTAL_SMTP_FROM`，并断言假 SMTP 实际收到邮件、原安全断言不删不弱化。
- `tests/unit/test_portal_otp_delivery.py` 新增 9 个测试：
  1. `test_old_flag_alone_is_not_ready_and_blocks_otp`
  2. `test_smtp_ready_derives_from_valid_config_only`
  3. `test_http_otp_flow_via_fake_smtp_real_send_and_approve`
  4. `test_send_failure_unlistened_port_invalidates_challenge`
  5. `test_send_failure_data_rejected_invalidates_challenge`
  6. `test_config_invalid_before_send_invalidates_challenge`
  7. `test_route_order_and_role_errors_with_config`
  8. `test_invalidate_otp_challenge_helper_is_safe`
  9. `test_http_api_static_no_old_flag_no_print_no_logging`

### 新测试「修复前会红」理由

- 旧 `smtp_ready()` 为 `_env_flag("PORTAL_SMTP_READY")`：只设旧开关即返回 True ⇒ 测试 1 的首个断言（应为 False）红；只给合法 `PORTAL_SMTP_*`（不设旧开关）返回 False ⇒ 测试 2/3/4/5/7 的「就绪/200/发信」断言红。
- 旧 `_route_otp` 签发后不发信直接 200：测试 3 假 SMTP 收到 0 封（预期 1 封）红；无 `MailerError` 捕获与 `smtp_send_failed` 路径 ⇒ 测试 4/5/6 预期 503 红（旧代码会 200 且 challenge 未作废、无 `otp_delivery_failed` 审计）；测试 8 调不存在的 `invalidate_otp_challenge` ⇒ `AttributeError` 红。
- 旧 `engagement_view` 无 `smtp_ready` 键：`test_portal_http.py::test_engagement_view_is_client_only` 精确键集合断言不等 / `v["smtp_ready"]` KeyError；测试 1 中 `json["smtp_ready"]` 同红。
- 旧 `http_api.py` 源码含 `PORTAL_SMTP_READY` 字面量且无 `send_go_live_otp(` / `expires_minutes=10` / `smtp_send_failed` / `invalidate_otp_challenge`，`otp.py` 无 `otp_delivery_failed` ⇒ 测试 9 静态断言红。
- 既有三份测试文件原「只设旧开关」用例在新实现下会 503；已改为真实配置 + 假 SMTP 真收发，未删任何旧安全断言。

## 3. 我亲跑过的自测（真实输出）

### 3.0 开工基线（改动前）

```text
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git log --oneline -5
f2622f6 docs(handoff): 记录 SMTP/扫描器适配器与 L3 回放入口交付
f77ede6 docs(handoff): 验收 TASK-108
40c77c8 feat(fde): TASK-108 L3 脱敏回放入场包校验与导入器
6ddb33d docs(handoff): 验收 TASK-107
50cac32 feat(portal): TASK-107 ClamAV 扫描器适配器与本地假扫描器测试

$ git status --short
?? .handoff/inbox/TASK-109.md
?? fde-portal/review-receipts/
?? fde-ui/review-receipts/
```

### 3.1 判据 1（新 OTP 发信/失败/旧开关测试）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_otp_delivery.py -q -p no:cacheprovider
.........                                                                [100%]
9 passed in 13.67s
```

### 3.2 判据 2（Portal HTTP/审批/审计/发布/适配器回归）

```text
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_approvals.py tests/unit/test_portal_audit_recovery.py tests/unit/test_portal_releases.py tests/unit/test_portal_mailer.py -q -p no:cacheprovider
........................................................................ [ 23%]
........................................................................ [ 47%]
........................................................................ [ 71%]
........................................................................ [ 94%]
................                                                         [100%]
304 passed in 68.55s (0:01:08)
```

### 3.3 判据 3（Portal 浏览器 E2E，默认无 SMTP）

```text
$ .venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s
[portal-browser-e2e] ��ʱ 9.0s��summary={"ok": true, "browser": "Chrome", "checks": {"token_stripped_from_url": true, "token_absent_from_storage": true, "overview_shows_customer": true, "requirements_readonly_reviewer": true, "evidence_hides_internal": true, "requests_reviewer_no_golive_approve": true, "upload_failed_fail_closed": true, "cr_submit_ok": true, "cross_tab_isolated": true, "cross_submit_rejected_session_changed": true, "no_js_or_console_errors": true}, "upload": {"filename": "e2e-upload.txt", "status_text": "ɨ��ʧ�� �� δ����", "result_class": "upload-result is-failed", "no_clean_text": true}, "cross": {"error_text": "��ǰ��¼�Ự���л��������´򿪱���Ŀ�������ӣ�session_changed��", "tab_b_customer": "E2E�ͻ�-e2", "tab_a_customer_after_b": "E2E�ͻ�-e1", "tab_a_customer_after_cross": "E2E�ͻ�-e1", "tab_a_cr_titles": ["E2E-OK-E1"], "success_flash_seen": false, "flash_log_entries": 1}, "errors": [], "network_log_count": 3, "evidence": {"cr_ok_title": "E2E-OK-E1", "flash_ok_text": "����������ύ���ȴ� FDE ����"}}
.
1 passed in 9.56s
```

> 标注：原始输出中的中文乱码来自子进程控制台编码（Git Bash 下 GBK/UTF-8 显示差异），未做任何过滤或改写；JSON 关键字段 `ok: true`、`errors: []`、`checks` 全 `true`。

### 3.4 判据 4（边界与卫生）

```text
$ git status --porcelain -uall
 M docs/fde-mail-adapter.md
 M tests/unit/test_portal_audit_recovery.py
 M tests/unit/test_portal_http.py
 M tests/unit/test_portal_releases.py
 M v2/portal/http_api.py
 M v2/portal/otp.py
?? .handoff/inbox/TASK-109.md
?? .handoff/outbox/RESULT-109.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_portal_otp_delivery.py
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据（命令/输出） |
|---|---|---|---|
| 1 | 新 OTP 发信/失败/旧开关测试 | 通过：9 passed，含本地假 SMTP 真收发 | §3.1 |
| 2 | Portal HTTP/审批/审计/发布/适配器回归 | 通过：304 passed | §3.2 |
| 3 | Portal 浏览器 E2E（默认无 SMTP） | 通过：1 passed，0 skip | §3.3 |
| 4 | 边界与卫生 | 通过：仅 Boundary 文件 + 既有未跟踪 receipts（+ 本回执） | §3.4 |

## 5. 遗留 / 不确定 / 需要拍板

- **真实阿里云 SMTP smoke 仍未做**：无真实账号/凭据、本单不联网；目前只有 `127.0.0.1` 本地假 SMTP 真收发验证。
- **需大脑知晓/确认（视图字段）**：契约写明 `/api/portal/engagement` 响应里的 `smtp_ready`，但改前 `engagement_view` 实际**没有**该字段；本单按契约在顶层新增 `"smtp_ready": smtp_ready()`，并同步更新 `test_portal_http.py::test_engagement_view_is_client_only` 的精确键集合断言（10 键 → 11 键）。若大脑不希望视图新增该键，需要拍板（回退该字段及对应断言即可）。
- `invalidate_otp_challenge` 重复调用会重复写 `otp_delivery_failed` 审计（不改已写 `superseded_at`）；当前仅发送失败路径调用一次，不影响本单语义。
- 前端（`fde-portal` / `fde-ui`）未改（不在 Boundary），前端 OTP 入口保持原状。
- `v2/portal/mailer.py` 本单未改（禁区）。

## 6. 建议下一步

- 大脑验收本单（pus/commit 由大脑处理）。
- 待真实阿里云 SMTP 账号/凭据就绪后另开单做真实外部 smoke（TLS 证书、AUTH、收件箱到达）；本地假 SMTP 回归保留。
- 若接受 `engagement_view.smtp_ready` 新字段，可另单同步前端类型/展示与其它文档。

## 7. 下次接着做什么（写给下一轮的你）

- 做到哪了：TASK-109 已把 `portal_mailer` 接入 `_route_otp`（`v2/portal/http_api.py`），新增 `otp.invalidate_otp_challenge`（`v2/portal/otp.py`）与 `tests/unit/test_portal_otp_delivery.py`，三条测试判据全绿，回执已落盘。
- 下一步第一件事：先读 `.handoff/inbox/` 最新单；若为真实 SMTP smoke 单，按单注入真实 `PORTAL_SMTP_*`（不打印/不落盘），先跑 `tests/unit/test_portal_otp_delivery.py` 与 `tests/unit/test_portal_mailer.py` 回归。
- 要绕开的坑：① `v2/portal/http_api.py` 不能出现旧开关字面量 `PORTAL_SMTP_READY`（含注释/docstring；静态测试会红）；② `engagement_view` 新增顶层 `smtp_ready` 已影响精确键集合断言；③ 测试假 SMTP 只许绑 `127.0.0.1`，不连真实 SMTP；④ 不读/不改 review-receipts，不 commit/push。
