# RESULT-086　对应 TASK-086（Console 收尾卫生与 Portal 运维 Runbook）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成（三条验收判据均通过） |

## 0. 探针 / 基线（原样输出）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall
?? .handoff/inbox/TASK-086.md
?? fde-portal/review-receipts/
?? fde-ui/review-receipts/
$ git log -1 --oneline
553c32b docs(handoff): 验收 TASK-085
```

改动前基线 E2E（复现断连噪音源；以下为节选，中间堆栈行用 `...` 标注截断；原始终端为 GBK 编码故中文显示为乱码，异常类型与文件行号原样保留）：
```
$ .venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s
----------------------------------------
Exception occurred during processing of request from ('127.0.0.1', 62507)
Traceback (most recent call last):
  File "G:\develop\Python\Lib\socketserver.py", line 697, in process_request_thread
    self.finish_request(request, client_address)
  ...
  File "G:\develop\Python\Lib\http\server.py", line 468, in handle_one_request
    self.raw_requestline = self.rfile.readline(65537)
  File "G:\develop\Python\Lib\socket.py", line 729, in readinto
    return self._sock.recv_into(b)
           ~~~~~~~~~~~~~~~~~~~~^^
ConnectionResetError: [WinError 10054] <GBK 乱码："远程主机强迫关闭了一个现有的连接。">
----------------------------------------
...
1 passed in 9.55s
```
关键证据：修复前 stderr 出现过 `ConnectionResetError: [WinError 10054]` 堆栈。

## 1. 改了哪些文件

| 文件 | 改了什么 | 行数 |
|---|---|---|
| `scripts/console.py` | 在标准库 import 区补 `import logging`（按字母序放在 `io` 与 `os` 之间） | +1 |
| `v2/console/server.py` | 补标准库 `import sys`；`ConsoleHTTPServer` 增加 `CLIENT_DISCONNECT_ERRORS` 常量与 `handle_error` 覆写 | +17 |
| `tests/unit/test_console_hygiene.py` | 新增（7 个用例） | 新增 174 行 |
| `docs/fde-portal-runbook.md` | 新增 FDE/Portal 运维 Runbook | 新增 142 行 |
| `.handoff/outbox/RESULT-086.md` | 本回执 | 新增 |

未 commit / 未 push / 未改 settings / 未读改 review-receipts / 未调其它 agent / 未联网装包 / 未改旧测试断言。
**申报**：`__pycache__` / `.pytest_cache` 等工具副产品按豁免清单不计越界；为核对 UTF-8 终端输出曾在仓外临时目录
`C:/Users/38628/AppData/Local/Temp/task086-ca3xye5p/` 写过一个输出文本文件，用完已删除并确认不存在（不在仓内）。
其余一切替换均用内联 `python -` 执行并即时用 `git diff` 核对。

## 2. 关键 diff

### A. `scripts/console.py`
```diff
@@ -32,6 +32,7 @@ from __future__ import annotations
 import argparse
 import atexit
 import io
+import logging
 import os
 import sys
 import webbrowser
```
`main()` 中已有分支（本次未改逻辑，仅使其不再 NameError）：
```python
        except Exception as exc:  # noqa: BLE001 - 建不出 worker 也不许起不来
            logging.getLogger("v2.console").warning("建审批 worker 失败（审批只推进状态）：%s", exc)
            approval_worker = None
```

### B. `v2/console/server.py`
```diff
@@ -194,6 +194,7 @@ import json
 import re
 import shutil
 import subprocess
+import sys
 import threading
 import time
 import urllib.error
@@ -4183,6 +4184,15 @@ class ConsoleHTTPServer(ThreadingHTTPServer):
 
     daemon_threads = True
 
+    #: TASK-086：客户端连接断开类异常（E2E / 浏览器关标签、keep-alive 被重置）——
+    #: Windows 上通常表现为 `ConnectionResetError [WinError 10054/10053]`；
+    #: 它们是正常的客户端行为，**静默**，不往 stderr 打堆栈。
+    CLIENT_DISCONNECT_ERRORS: tuple[type[BaseException], ...] = (
+        ConnectionResetError,
+        BrokenPipeError,
+        ConnectionAbortedError,
+    )
+
     def __init__(
         self,
         server_address: tuple[str, int],
@@ -4195,6 +4205,13 @@ class ConsoleHTTPServer(ThreadingHTTPServer):
         #: TASK-070：True ⇒ 只暴露 `/portal`、`/portal/...` 与 `/api/portal/*`，其余 404。
         self.portal_only: bool = bool(portal_only)
 
+    def handle_error(self, request: Any, client_address: Any) -> None:
+        """TASK-086：只吞客户端断连类异常；其它异常/Error 仍按基类原样打堆栈。"""
+        exc = sys.exc_info()[1]
+        if isinstance(exc, self.CLIENT_DISCONNECT_ERRORS):
+            return
+        super().handle_error(request, client_address)
+
 
 def make_server(
     app: ConsoleApp,
```
未改 `ConsoleApp` / 路由 / 认证 / portal-only 行为。
（注：`server.py` 原文件为 LF 换行，已核对并保持 LF，无整文件换行符改写。）

## 3. 新测试与「修复前会红」理由

`tests/unit/test_console_hygiene.py`（7 passed）：
- `test_console_cli_imports_logging_ast`：AST 断言模块顶层存在 `import logging`，且 `cli.logging is logging`。
- `test_cli_main_worker_failure_logs_warning_and_starts`：受控 fake 环境（替换 `ConsoleApp`/`make_server`/`make_approval_worker` 抛 `RuntimeError`/`start_watcher`/`atexit`，不真起服务不联网）执行 `main(["--port","18999","--no-open"])` 的 worker 创建失败分支；断言返回 0、`caplog` 记录 `v2.console` 的 warning 含「建审批 worker 失败」与异常原因、`approval_worker is None`、控制台照常启动。
- `test_handle_error_silences_client_disconnect`（参数化 3 个）：在 `try: raise ... except: server.handle_error(None, ("127.0.0.1", 0))` 下 `capsys` 的 stderr 为空（ConnectionResetError / BrokenPipeError / ConnectionAbortedError）。
- `test_handle_error_delegates_other_exceptions_to_super`：monkeypatch `ThreadingHTTPServer.handle_error` 记录调用，`RuntimeError` 时确认委托 super 且参数为 `(None, ("127.0.0.1", 0))`。
- `test_handle_error_other_exception_still_prints_traceback`：不 monkeypatch，`RuntimeError` 仍输出 `Traceback (most recent call last)` 与 `RuntimeError: business error`。

反向验证（修复前会红）：

1) 临时删掉 `scripts/console.py` 的 `import logging`：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_hygiene.py -q -p no:cacheprovider
FAILED tests/unit/test_console_hygiene.py::test_console_cli_imports_logging_ast
FAILED tests/unit/test_console_hygiene.py::test_cli_main_worker_failure_logs_warning_and_starts
2 failed, 5 passed in 0.32s
```
（失败断言：`assert "logging" in imported` 与 `assert getattr(cli, "logging", None) is logging`）
恢复 `import logging` 后：`7 passed in 0.32s`。

2) 临时移除 `ConsoleHTTPServer.handle_error` 覆写：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_hygiene.py -q -p no:cacheprovider
FAILED tests/unit/test_console_hygiene.py::test_handle_error_silences_client_disconnect[ConnectionResetError]
FAILED tests/unit/test_console_hygiene.py::test_handle_error_silences_client_disconnect[BrokenPipeError]
FAILED tests/unit/test_console_hygiene.py::test_handle_error_silences_client_disconnect[ConnectionAbortedError]
3 failed, 4 passed in 0.33s
```
（失败输出中 stderr 出现 `ConnectionResetError` / `ConnectionAbortedError` 的基类 traceback）
恢复覆写后：`7 passed in 0.32s`。

## 4. §3 验收判据真实输出

### 判据 1：新 Console 卫生测试 + 读认证/portal-only
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_hygiene.py tests/unit/test_console_read_auth.py tests/unit/test_portal_only.py -q -p no:cacheprovider
....................................................................     [100%]
68 passed in 28.23s
```

### 判据 2：真浏览器 E2E（stderr 无断连堆栈）
```
$ .venv/Scripts/python.exe -m pytest tests/e2e/test_portal_browser.py -q -p no:cacheprovider -s
[portal-browser-e2e] 用时 8.7s；summary={"ok": true, "browser": "Chrome", "checks": {"token_stripped_from_url": true, "token_absent_from_storage": true, "overview_shows_customer": true, "requirements_readonly_reviewer": true, "evidence_hides_internal": true, "requests_reviewer_no_golive_approve": true, "upload_failed_fail_closed": true, "cr_submit_ok": true, "cross_tab_isolated": true, "cross_submit_rejected_session_changed": true, "no_js_or_console_errors": true}, "upload": {"filename": "e2e-upload.txt", "status_text": "扫描失败 · 未放行", "result_class": "upload-result is-failed", "no_clean_text": true}, "cross": {"error_text": "当前登录会话已切换，请重新打开本项目邀请链接（session_changed）", "tab_b_customer": "E2E客户-e2", "tab_a_customer_after_b": "E2E客户-e1", "tab_a_customer_after_cross": "E2E客户-e1", "tab_a_cr_titles": ["E2E-OK-E1"], "success_flash_seen": false, "flash_log_entries": 1}, "errors": [], "network_log_count": 3, "evidence": {"cr_ok_title": "E2E-OK-E1", "flash_ok_text": "变更请求已提交，等待 FDE 评估"}}
.
1 passed in 9.05s
```
说明：
- 直接终端运行该命令时，中文因 GBK 显示为乱码（原样字符如上为 UTF-8 转写，由同命令子进程捕获 `PYTHONUTF8=1` 的 stdout 核对得到）。
- 另做一次子进程 UTF-8 捕获复跑，结果 `EXIT 0`、`STDERR_LEN 0`、`1 passed in 9.05s`，**stderr 中不再出现 `ConnectionResetError` traceback**（对比 §0 修复前基线）。
- 与判据期望一致：`1 passed`。

### 判据 3：边界与卫生
```
$ git status --porcelain -uall
 M scripts/console.py
 M v2/console/server.py
?? .handoff/inbox/TASK-086.md
?? docs/fde-portal-runbook.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_console_hygiene.py
```
仅 Boundary 内文件（`scripts/console.py`、`v2/console/server.py`、`tests/unit/test_console_hygiene.py`、`docs/fde-portal-runbook.md`）+ 本回执 + 既有未跟踪 `.handoff/inbox/TASK-086.md` 与两份 `review-receipts/receipts.jsonl`（未读未改未提交）。

## 5. Runbook 内容核对

`docs/fde-portal-runbook.md` 中每条说法均对照当前源码核实：
- 端口/回环/端口禁令见 `v2/console/server.py`（`DEFAULT_PORT=18086`、`BIND_HOST=127.0.0.1`、18080/18085 校验）与 `scripts/console.py`；
- token 共用 key `bandi.console.token` 见 `v2/console/console.js` 与 `fde-ui/src/api.ts`；
- SSE 退化 15s 轮询见 `v2/console/console.js`（`EventSource("/api/events")` 与 15000ms `setInterval`）；
- portal-only 独立 `portal.lock`、不启 worker/watcher 见 `scripts/console.py`；
- `PORTAL_COOKIE_SECURE` / `PORTAL_TRUST_PROXY` 见 `v2/portal/http_api.py`；
- SMTP 未就绪 503 `smtp_not_configured` 见 `v2/portal/http_api.py`；前端 `OTP_CHANNEL_READY = false` 与「OTP 通道未配置」见 `fde-portal/src/App.tsx`；
- 上传 `scanner is None` ⇒ `failed` 且 `read_upload_bytes` 非 `clean` 拒绝（`not_clean`）见 `v2/portal/uploads.py`；
- 发布指针/快照/审批/审计/outbox 路径见 `v2/portal/snapshots.py`、`v2/portal/approvals.py`、`v2/portal/store.py`、`v2/portal/auth.py`；
- CLI 子命令与参数见 `scripts/fde_portal_admin.py`；存量不自动迁移口径见 `v2/portal/admin.py` 文档头。
- 文档中无任何真实 token / OTP / key / 客户数据，全部用 `<...>` 占位。

## 6. 遗留项 / 注意

- 本回执实际在 Git Bash 下用 `.venv/Scripts/python.exe -m pytest ...`（等价形式）执行；TASK 的 PowerShell 命令在本机等价。
- 两个改动文件均已核对为 LF 换行，与 HEAD 一致（无整文件换行符改写）；diff 只有上述行数。
- `ConnectionResetError` 只静默三种客户端断连异常；其它业务异常仍原样打印（有测试锁定）。
- 判据命令若被权限闸拦，已用等价 `.venv/Scripts/python.exe -m pytest` 形式完成（见 §4）。

## 7. 下次第一件事

- 大脑按 §3 判据复跑验收（`git diff --name-only` 查边界），验收后由大脑更新 TASK-086 的状态与 `_Commit:_`。
- 后续如需给客户反代启用 TLS，按 Runbook §1.2 设置 `PORTAL_COOKIE_SECURE=1` 或 `PORTAL_TRUST_PROXY=1` 并核对代理剥离伪造 `X-Forwarded-Proto`。
