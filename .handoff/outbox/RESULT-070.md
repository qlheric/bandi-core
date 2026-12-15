# RESULT-070　对应 TASK-070（Client Portal portal-only 监听）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-16 |
| 结论 | 完成（§3 四条判据全绿；附反向验证） |

## 0. 探针 / 基线（续做轮开工即跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall
 M scripts/console.py
?? .handoff/inbox/TASK-070.md
?? fde-portal/review-receipts/receipts.jsonl
?? tests/unit/test_portal_only.py
$ git log --oneline -1
137daf5 docs(handoff): 验收 TASK-069
```
（`scripts/console.py`、`tests/unit/test_portal_only.py` 为上一轮留下的未提交改动；`receipts.jsonl` 为既有文件，未读未改。）

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/console/server.py` | `ConsoleHTTPServer.portal_only`；`make_server(..., portal_only=False)`；`do_GET` / `_handle_write` 两处 portal-only 闸 | +17 / -1 |
| `scripts/console.py` | `--portal-only` 参数；独立 `portal.lock`；portal-only 不建审批 worker、不起 Orca watcher；URL/启动提示分流 | +55 / -18 |
| `tests/unit/test_portal_only.py` | 新增，42 个用例（含参数化），覆盖 5 类断言 | 新文件 |
| `.handoff/outbox/RESULT-070.md` | 本回执 | 新文件 |

`server.py` 修改方式：按任务卡放行的「`.venv/Scripts/python.exe` 内联脚本，每处 `count == 1` 精确替换、不落临时文件」，替换后用 `git diff` 核对。测试文件因 Edit 被拦，按 CLAUDE.md 用 Write 整份重写。

本轮相对上一轮遗留的修正：
- `scripts/console.py`：上一轮把默认模式退出提示改成了「已停。」并删掉了文件末尾的空行 ⇒ **已恢复**：默认模式仍打印原文「控制台停了。」（portal-only 打印「门户监听停了。」），文件末尾字节与 HEAD 一致（`git diff` 尾部已无 `-` 空行）。
- 测试：上一轮断言了 `Connection: close` 响应头，与 §A.6 冲突 ⇒ **已删**，改成用原始 socket 读到 EOF 来证明连接已关。

## 2. 关键 diff 摘要（`v2/console/server.py`）

```diff
@@ do_GET
             if portal_http_mod.is_portal_static(parsed.path):
                 portal_http_mod.serve_static(self, parsed.path)
                 return
+            if getattr(self.server, "portal_only", False):
+                # TASK-070：portal-only 监听只暴露 /portal 与 /api/portal/* ⇒ 其余一律 404
+                self._send_coded_error(404, "not_found", "没有这个路由")
+                return
@@ _handle_write
         if portal_http_mod.is_portal_api(parsed.path):
             portal_http_mod.handle_write(self, method)
             return
+        if getattr(self.server, "portal_only", False):
+            # TASK-070：portal-only 下非门户写一律 404；不读 body、不进 token 闸、不写流水。
+            self.close_connection = True
+            self._send_coded_error(404, "not_found", "没有这个路由")
+            return
         body = self._read_body()
@@ ConsoleHTTPServer.__init__
+        portal_only: bool = False,
 ...
+        self.portal_only: bool = bool(portal_only)
@@ make_server
+    portal_only: bool = False,
 ...
-    return ConsoleHTTPServer((host, checked), ConsoleHandler, app)
+    return ConsoleHTTPServer((host, checked), ConsoleHandler, app, portal_only=portal_only)
```
回环校验、端口校验没有改动；默认 `portal_only=False` ⇒ 既有调用方（含 `serve()`）行为不变。

`scripts/console.py` 要点：`lock_name = PORTAL_LOCK_NAME if portal_only else CONSOLE_LOCK_NAME`；`if not portal_only:` 时才建审批 worker；Orca watcher 的条件改为 `not portal_only and BANDI_ORCA_WATCH != "0"`；portal-only 打开 `http://<host>:<port>/portal/`，并打印「仅暴露 /portal/ 与 /api/portal/*；其余路径（含内部 API）一律 404。」；`--no-open` 语义不变。

## 3. 我亲跑过的自测（真实输出）

### 判据 1
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_only.py -q -p no:cacheprovider
..........................................                               [100%]
42 passed in 20.43s
```

### 判据 2
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_approvals.py tests/unit/test_console_server.py tests/unit/test_console_auth.py -q -p no:cacheprovider
........................................................................ [ 27%]
........................................................................ [ 55%]
........................................................................ [ 83%]
............................................                             [100%]
260 passed in 119.18s (0:01:59)
```

### 判据 3
```
$ .venv/Scripts/python.exe scripts/console.py --help
usage: console.py [-h] [--port PORT] [--host HOST] [--m1-base-url M1_BASE_URL]
                  [--no-open] [--portal-only]

本地控制台（浏览器版，零安装）：run 列表 → 详情 → 账链校验

options:
  -h, --help            show this help message and exit
  --port PORT           监听端口（缺省 18086；**18080 / 18085 是 M1 的，不许用**）
  --host HOST           监听地址（**只允许回环**；缺省 127.0.0.1）
  --m1-base-url M1_BASE_URL
                        M1 地址（缺省取环境变量 M1_BASE_URL，再缺省 http://127.0.0.1:18085）
  --no-open             **不自动打开浏览器**
  --portal-only         客户门户专用监听：只暴露 /portal/ 与 /api/portal/*，其余路径一律
                        404（客户反向代理只许指向它）；缺省仍是内部控制台
```
退出码核对（终端为 GBK，中文显示乱码，已按原意转写）：
```
$ .venv/Scripts/python.exe -c "import subprocess,sys; r=subprocess.run([sys.executable,'scripts/console.py','--help'],capture_output=True,text=True,encoding='utf-8'); print('exit', r.returncode, '| 含 --portal-only:', '--portal-only' in r.stdout)"
exit 0 | 含 --portal-only: True
```

### 判据 4
```
$ git status --porcelain -uall
 M scripts/console.py
 M v2/console/server.py
?? .handoff/inbox/TASK-070.md
?? fde-portal/review-receipts/receipts.jsonl
?? tests/unit/test_portal_only.py
```
（这次快照在写本回执之前取；写完后会多一行 `?? .handoff/outbox/RESULT-070.md`。`.handoff/inbox/TASK-070.md` 是大脑的任务卡，本轮没改。没有 `__pycache__` 或其它副产物出现在 status 里，因为测试全程带 `-p no:cacheprovider`；`__pycache__` 已被 gitignore，属于豁免项，在此申报。）

### 反向验证（回退闸 ⇒ 红；恢复 ⇒ 绿）
1. 用内联 Python 临时删掉 `server.py` 里 `do_GET` 和 `_handle_write` 的两处 portal-only 闸（各唯一命中，`make_server` 参数保留，确保测试能跑起来）：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_only.py -q -p no:cacheprovider    （输出用 grep 过滤，只留 FAILED 行和汇总行）
FAILED tests/unit/test_portal_only.py::test_portal_only_blocks_internal_get[/]
FAILED ...（[/index.html] [/console.js] [/console.css] [/vendor/three.min.js] [/fde] [/fde/] [/fde/index.html]
           [/api/health] [/api/runs] [/api/runs/r1] [/api/tasks] [/api/tasks/t1] [/api/fde/engagements]
           [/api/fde/engagements/e1] [/api/artifacts] [/api/artifacts/content?path=x] [/api/agents] [/api/audit]
           [/api/approvals] [/api/jobs] [/api/board] [/api/executors] [/api/memory/entries] [/api/events]
           [/api/nope] [/portalx] [/api/portalx]，共 28 条参数化全部 FAILED；此处为折叠转写）
FAILED tests/unit/test_portal_only.py::test_portal_only_blocks_internal_get_even_with_token
FAILED tests/unit/test_portal_only.py::test_portal_only_blocks_internal_writes_with_valid_token
FAILED tests/unit/test_portal_only.py::test_portal_only_blocks_internal_writes_without_token
FAILED tests/unit/test_portal_only.py::test_portal_only_write_with_pipelined_body_not_parsed_as_next_request
32 failed, 10 passed in 122.11s (0:02:02)
```
2. 用内联 Python 把两处闸原样恢复（各唯一命中），`git diff --stat` 回到 `v2/console/server.py | 18 ++++++++++++++++-`：
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_portal_only.py -q -p no:cacheprovider
..........................................                               [100%]
42 passed in 20.09s
```
回退时仍然通过的 10 个用例：默认模式回归 2 个、HEAD/OPTIONS/TRACE 3 个、门户工作面 1 个、CLI 4 个。这些用例不依赖那两处闸，回退时本来就该是绿的。

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 新 portal-only 测试全绿且含 5 类断言 | 42 passed | §3 判据 1；5 类见下表 |
| 2 | Portal + Console 回归全绿 | 260 passed | §3 判据 2 |
| 3 | `--help` 含 `--portal-only`，exit 0 | 是 | §3 判据 3 |
| 4 | status 只有 Boundary 文件和既有 receipts | 是（另有大脑任务卡 inbox/TASK-070.md） | §3 判据 4 |

5 类断言对应的用例，以及修复前为什么会红：

| 类 | 用例 | 修复前为什么会红 |
|---|---|---|
| 1 默认回归 | `test_default_mode_unchanged`、`test_make_server_flag_and_loopback_only` | 修复前没有 `portal_only` 属性/参数 ⇒ AttributeError/TypeError。这一类也是对照组：默认模式下 `/api/fde/engagements/e1` 返回 200 且**含** SECRET 标记，说明阴性断言测的确实是内部数据 |
| 2 阻断内部 GET | `test_portal_only_blocks_internal_get[28 路径]`、`..._even_with_token`、`..._unimplemented_methods_leak_nothing` | 回退实测 28 + 1 红：内部 GET 返回 200/HTML/含 SECRET |
| 3 阻断内部写 | `..._writes_with_valid_token`、`..._writes_without_token`、`..._pipelined_body_...` | 回退实测 3 红：带 token 会进路由或 auth/check 返回 200，不带 token 返回 401 并写 write.denied 流水；声明了 body 的请求会卡在读 body 上（超时） |
| 4 工作面 | `test_portal_only_serves_portal_workspace` | 证明门户没被误伤：/portal、/portal/、SPA 子路由、assets 返回 200；redeem 200 → session 200 → engagement 200 且无 SECRET → change-requests 201；门户自己的 404/401 口径不变 |
| 5 CLI | `test_cli_parser_portal_only_flag`、`test_cli_main_portal_only_routing`、`test_cli_main_default_mode_unchanged`、`test_cli_main_default_mode_respects_console_lock` | 修复前没有 `--portal-only` ⇒ argparse 退出码 2；main 分流（portal.lock 与 console.lock 共存、worker/watcher 都是 0 次、URL 为 /portal/、默认模式打印「控制台停了。」）都没有实现 |

关于 token：测试只把 `app.get_token()` 放进请求头，断言消息里只出现 `(method, path)`，不含 token 值。本回执里也没有任何 token、OTP 或 key。

## 5. 遗留 / 不确定 / 需要拍板

- **Windows 上关连接时未读的 body 会触发 RST（需要大脑知悉）**：卡里要求 portal-only 写请求「不得读取 body」。服务端关闭时 socket 接收缓冲里还剩未读字节，Windows 会发 RST 而不是 FIN，用 `http.client` 发**带 body** 的请求时，客户端偶尔连 404 都收不到，直接报 `ConnectionAbortedError [WinError 10053]`。本轮首跑就踩到一次。拦截本身仍然成立：请求没被处理，也没写盘。处理方式：测试改成 (a) 空 body 请求严格断言 404，(b) 原始 socket 只发请求头、声明 Content-Length 但不发 body，严格断言「单个 404 响应 + EOF」，这条确定、不抖，还顺带证明了服务端不读 body；(c) pipelined 用例容忍 RST，只断言不出现第二个响应。后果是真实反代或客户端对内部写路径发带 body 的请求时，可能看到「连接被重置」而不是 404 JSON。如果希望始终拿到干净的 404，需要大脑拍板是否允许「限长丢弃 body（不解析、不路由）」，这和卡里「不得读取 body」的字面要求冲突，所以本轮没做。
- **默认内部端口的只读 GET 仍未鉴权**：本单没改，也不声称已解决。内部端口绝不能交给客户反代。
- `scripts/console.py` 里 `logging` 未导入的既有问题，按卡要求没修（建 worker 失败那条 except 分支会触发 NameError）。
- 客户发布白名单不在本单范围（下一单）。

## 6. 建议下一步

- 拍板上面 RST 那一条：维持现状，或者允许 portal-only 写分支对 body 做限长丢弃（`rfile.read(min(len, 1MB))` 后丢掉，不解析）。
- 另开一单修 `scripts/console.py` 缺 `import logging`。
- 下一单：客户发布白名单；内部 GET 鉴权另立一单。
- 部署文档补一句：反代只指向 `--portal-only` 监听（例如 `--portal-only --port 18087`），并且与内部控制台用不同端口。

## 7. 下次接着做什么

- 做到哪了：TASK-070 四条判据全绿。改动在 `v2/console/server.py`、`scripts/console.py`、`tests/unit/test_portal_only.py`，没有 commit。
- 下一步第一件事：等大脑验收或拍板 RST 问题；如果被打回，先读 `.handoff/inbox/` 最新一单。
- 要绕开的坑：① 本机 Edit 被拦，已有文件用 Write 整份重写，或者在卡放行时用内联 Python 精确替换；② Bash 里别用 `for … done`、`; echo $?` 这类复合写法，会被拦成需审批；heredoc 里出现「花括号加引号」组合也会被拦；③ Windows 上服务端不读 body 就关连接会触发 RST，测试别用 `http.client` 发带 body 的写请求来做严格断言。
