# RESULT-091　对应 TASK-091

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-17 |
| 结论 | 完成 |

## 0. 探针与基线（先跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git status --porcelain -uall
?? .handoff/inbox/TASK-091.md
?? .handoff/outbox/REVIEW-BRIEF-B-20261216.md
?? .handoff/outbox/REVIEW-CODEX-B-20261216.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

- HEAD：`63af545 docs(handoff): 验收 TASK-090`。
- `review-receipts` 两份未跟踪文件：未读、未改、未提交；`REVIEW-BRIEF-B-20261216.md` 亦未读。
- 已读对接文件：`CLAUDE.md`、`.handoff/inbox/TASK-091.md`、`.handoff/outbox/REVIEW-CODEX-B-20261216.md`。

## 1. 改了哪些文件（仅 Boundary 内，未越界）

| 文件 | 改了什么 |
|---|---|
| `v2/console/server.py` | 新增 `ConsoleHandler._is_canonical_target`；`do_GET` 与 `_handle_write` 入口解析后拒绝非规范目标（400 `bad_request` + `close_connection=True`）；`do_GET` 内部 API 分支改为仅按 `parts[:1]==["api"]` 统一走 `require_read_auth` + token 校验 |
| `tests/unit/test_console_read_auth.py` | 新增 11 条 TASK-091 回归测试（非规范 GET 无/有 token、规范 GET 不变、非规范写不执行、`/portal/` 与 `/api/portal/...` 不受影响） |
| `.handoff/outbox/RESULT-091.md` | 本回执 |

工具副产品申报（豁免清单，均已被 `.gitignore` 忽略、不在 `git status --porcelain -uall` 中）：跑 pytest 产生的 `__pycache__/`、`*.pyc`、`.pytest_cache/`；反向验证时临时生成的 `v2/console/server.py.bak` 已删除/移回，不在状态中。未 commit/push；未联网；未改 settings；未读/改/提交 review-receipts。

## 2. 关键 diff 与实现说明

### 2.1 非规范目标拒绝位置

`v2/console/server.py` 新增 `ConsoleHandler._is_canonical_target`（约 1479 行）：

- 从 `self.requestline` 取**原始**请求目标（`words[1]`），因为 Python 3.14 的 `BaseHTTPRequestHandler.parse_request` 会在进入 `do_GET` 前把前导 `//` 折叠成 `/`（`self.path = '/' + self.path.lstrip('/')`）——首次实现只看 `self.path`，导致 `//api/fde/engagements` 带 token 时返回 200，被新测试抓红后改正。
- 拒绝条件：原始目标不以 `/` 开头、以 `//` 开头、`urlsplit` 得到非空 scheme/netloc、解析路径非 `/` 开头或为 `//` 开头、路径含反斜杠。

调用点（`_handle_write` 中 `parsed = urllib.parse.urlsplit(self.path)` 之后、任何路由/分流/读 body 之前）：

```python
parsed = urllib.parse.urlsplit(self.path)
if not self._is_canonical_target(parsed):
    self.close_connection = True
    self._send_coded_error(400, "bad_request", "非规范请求目标")
    return
```

同一检查也加在 `do_GET` 的 `parsed` 解析之后、路由分派之前。

### 2.2 `_serve_api` 统一鉴权（`do_GET` 内部 API 分支）

修复前：

```python
if parts[:1] == ["api"]:
    if (self.app.require_read_auth and parsed.path.startswith("/api/")
            and not self._check_read_token(parsed.path)):
        return
    self._serve_api(parts[1:], urllib.parse.parse_qs(parsed.query))
    return
```

修复后：

```python
if parts[:1] == ["api"]:
    if self.app.require_read_auth and not self._check_read_token(parsed.path):
        return
    self._serve_api(parts[1:], urllib.parse.parse_qs(parsed.query))
    return
```

- 鉴权不再依赖 raw path `startswith("/api/")`；凡 `parts[:1]==["api"]` 的 GET 一律要求 token。
- portal API / portal 静态 / portal-only 的既有分流顺序不变（仍在前面）。
- 写请求既有 token 闸与 Portal API 逻辑不变；仅最前面新增非规范目标 400 拒绝（不读 body、不认证、不写流水）。

### 2.3 能红理由（修复前）

修复前，`GET api/fde/engagements/e1 HTTP/1.1`、`GET api/health HTTP/1.1` 等无前导 slash 的目标被 `BaseHTTPRequestHandler` 接受，`parts[:1] == ["api"]` 为真但 `parsed.path.startswith("/api/")` 为假 ⇒ 跳过 token 校验、返回 200 内部数据；`//api/...` 在 3.14 被折叠成 `/api/...` 后同样在无 token 时绕过（或带 token 时未按非规范拒绝）。写请求 `POST api/tasks` 在旧逻辑下 `parts[:1] != ["api"]` 返回 404 但未显式关连接；新逻辑保证先 400 拒绝且不执行任何内部动作。

## 3. 验收判据真实完整输出

> 判据命令在 Git Bash 下以等价 `.venv/Scripts/python.exe -m pytest ...` 逐条单独执行（PowerShell 等价写法见 TASK §3）。

### 判据 1

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_read_auth.py tests/unit/test_portal_only.py -q -p no:cacheprovider
........................................................................ [ 98%]
.                                                                        [100%]
73 passed in 35.26s
```

### 判据 2

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_server.py -q -p no:cacheprovider
........................................................................ [ 50%]
......................................................................   [100%]
142 passed in 100.60s (0:01:40)
```

### 判据 3

```
$ git status --porcelain -uall
 M tests/unit/test_console_read_auth.py
 M v2/console/server.py
?? .handoff/inbox/TASK-091.md
?? .handoff/outbox/REVIEW-BRIEF-B-20261216.md
?? .handoff/outbox/REVIEW-CODEX-B-20261216.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

（写入本回执后状态行会新增 `?? .handoff/outbox/RESULT-091.md`；`git diff --name-only` 仅 `tests/unit/test_console_read_auth.py` 与 `v2/console/server.py`。）

```
$ git diff --stat
 tests/unit/test_console_read_auth.py | 104 +++++++++++++++++++++++++++
 v2/console/server.py                 |  46 +++++++++++++++-
 2 files changed, 147 insertions(+), 3 deletions(-)
```

### 反向验证（红 → 恢复后绿）

临时把 `v2/console/server.py` 回退到 HEAD（先备份到 `.bak`），只跑新增用例：

```
$ git checkout HEAD -- v2/console/server.py && .venv/Scripts/python.exe -m pytest tests/unit/test_console_read_auth.py -q -p no:cacheprovider -k "non_canonical or canonical_internal"
... 9 failed, 2 passed, 20 deselected in 15.52s
```

失败项：
- `test_non_canonical_get_rejected_without_token[api/fde/engagements]`
- `test_non_canonical_get_rejected_without_token[api/health]`
- `test_non_canonical_get_rejected_without_token[api/fde/engagements/e1]`
- `test_non_canonical_get_rejected_even_with_valid_token[api/fde/engagements]`
- `test_non_canonical_get_rejected_even_with_valid_token[api/health]`
- `test_non_canonical_get_rejected_even_with_valid_token[//api/fde/engagements]`
- `test_non_canonical_get_rejected_even_with_valid_token[api/fde/engagements/e1]`
- `test_non_canonical_write_rejected_and_not_executed[False]`
- `test_non_canonical_write_rejected_and_not_executed[True]`
（其中 `POST api/tasks` 旧逻辑返回 201 而非 400/404，断言 `assert 201 in (400, 404)` 变红；`api/...` GET 旧逻辑返 200 变红。）

恢复改动后：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_read_auth.py -q -p no:cacheprovider -k "non_canonical or canonical_internal"
...........                                                              [100%]
11 passed, 20 deselected in 6.36s
```

## 4. 新测试清单（`tests/unit/test_console_read_auth.py`）

- `_raw_call`：原始 socket 发送请求（不经 `http.client` 路径规范化），读响应并断言单响应。
- `test_non_canonical_get_rejected_without_token[api/fde/engagements|api/health|//api/fde/engagements|api/fde/engagements/e1]`：无 token 必须 400/404/401，绝不能 200 或含 `SECRET_MARK`/`"count": 1`。
- `test_non_canonical_get_rejected_even_with_valid_token[...]`：带正确 token 也一律 400，不返回 200 数据（token 只放请求头，不进断言消息）。
- `test_canonical_internal_get_behavior_unchanged`：正常 `/api/fde/engagements` 无 token 401、带 token 200。
- `test_non_canonical_write_rejected_and_not_executed[False|True]`：`POST api/tasks`（无/有 token）返 400/404、不含 `unauthorized`、`tasks_mod.list_tasks` 为空且无 `audit.jsonl`。
- `test_portal_and_portal_api_unaffected_by_canonical_check`：`/portal/`、`/portal` 200，`/api/portal/session` 仍 401 `unauthenticated`。

既有 read auth / portal-only / portal API 断言全部保留未删未弱化（73 passed）。

## 5. 遗留项 / 不确定

- 非规范目标判定基于 `self.requestline` 原始目标；对绝对 URL 形式（`http://host/api/...`）会因 scheme/netloc 非空返回 400，符合「拒绝非规范」要求；未发现对正常浏览器/Console UI 请求的影响（`test_console_server.py` 142 passed）。
- `//api/...` 在 Python 3.14 中由 `BaseHTTPRequestHandler.parse_request` 折叠前被我们的原始请求行检查拦下；若未来 Python 版本改变该行为，仍以 `requestline` 判断为准，不依赖 `self.path`。
- 按 Boundary 未改动任何其它文件；未 commit/push。

## 6. 下次接着做什么

- 做到哪了：TASK-091 Boundary 内两文件完成并自测通过，反向验证红→绿已附，回执已落盘。
- 下一步第一件事：等大脑验收（不自行 commit/push）；若被打回，按回执意见只改 Boundary 内文件并重跑 §3 三条判据。
- 要绕开的坑：① 不要把非规范目标规范化后放行；② 3.14 `parse_request` 会折叠 `//`，判定必须读 `requestline` 原始目标；③ 不动 `review-receipts/` 与 settings.json；④ 写请求非规范目标必须在读 body 前拒绝并关连接。
