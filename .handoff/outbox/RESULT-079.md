# RESULT-079　复审发现修复（执行时密级复核 / 跨进程审计 / 半行恢复 / 多标签 CSRF / 错误方法不读 body）

| 项 | 值 |
|---|---|
| 对应任务 | `.handoff/inbox/TASK-079.md`（状态未动，归大脑） |
| 执行（手） | Claude Code |
| 基线 HEAD | `9613ad2` |
| 结论 | 五项全部完成；§3 四条判据全绿；全量 `tests/unit` 1533 passed / 4 skipped |

## 0. 探针 / 基线

```text
$ git rev-parse --show-toplevel
G:/Agentwork_v2
$ .venv/Scripts/python.exe -V
Python 3.14.7
$ git status --porcelain -uall（开工时，receipts 两行只列名、不读）
?? .handoff/inbox/TASK-079.md
?? .handoff/outbox/REVIEW-BRIEF-20261216.md
?? .handoff/outbox/REVIEW-CODEX-20261216.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

## 1. 改动文件（全部在 Boundary 内）

| 文件 | 对应项 | 关键改动 |
|---|---|---|
| `v2/console/server.py` | A | 新增 `ConsoleApp._execution_data_level_blocker(job)`；`get_job_runner()` 传 `execution_gate=self._execution_data_level_blocker`；`/api/dispatch` 提交的 `fields` 在存在 `engagement_id` 时携带 `"engagement_id"` |
| `v2/console/jobs.py` | A | `JobRunner.__init__` 新增 `execution_gate=None`；`_run_one` 在 `workspace_fn` / `_make_worker` / worker **之前**调 `_execution_blocker(job)`；非空或闸异常 ⇒ fail-closed：`status=failed`、`exit=policy_blocked`（新常量 `POLICY_BLOCKED_EXIT`）、`error=原因`，写 store、`_notify_state`、`_on_finish`，不建工作区/不跑 worker/不回退 |
| `v2/portal/store.py` | B、C | 新增 `audit_lock_path` / `audit_process_lock`（`<portal>/audit.lock`；Windows `msvcrt.locking` 阻塞 1 字节、循环重试；其它平台 `fcntl.flock`；进程内按锁文件归一路径计深度可重入，`finally` 解锁关闭）；`append_audit_line` 在锁内见末字节非 `\n` 先补 `\n` 再追加完整行（append-only，不截断） |
| `v2/portal/auth.py` | B、C | `_flush_locked` 整体在 `store.LOCK` + `audit_process_lock` 内；每次 append 后重新 `read_event_ids` 确认可见才删 pending/计数；`append_audit` 同锁序包住“flush 旧 pending + 写 outbox + append + 验可见 + 删 pending”；`flush_pending_audits` 无 pending 时快速返回 0（不创建锁文件，保持只读场景不落文件） |
| `v2/portal/http_api.py` | E | `_dispatch_write` 的 `not _is_write_route(parts)` 与 `method != "POST"` 两分支删除 `_drain_body`，直接 `close_connection = True` 并抛 `HttpError(…, close=True)`（404/405，消息不变） |
| `fde-portal/src/api.ts` | D | `RequestOptions` 加内部 `csrfRetried?`；新增 `recoverCsrf()`（调一次 `GET /session` 取 `csrf_token` → `setCsrf`，失败/无 token 返回空串）；`request()` 对 `403 csrf_failed`、非 GET、`opts.csrf !== false`、未重试过 ⇒ 恢复后**只重试一次** |
| `tests/unit/test_execution_data_level.py` | A | 新增（15 条） |
| `tests/unit/test_data_level_authority.py` | A | 3 处字段断言：`fields["engagement_id"]` 携带；无 eid 旧任务不出现该字段 |
| `tests/unit/test_portal_audit_recovery.py` | B、C | 新增半行恢复 3 条 + 跨进程 2 条（真子进程）+ 锁文件不入审计 1 条 |
| `tests/unit/test_portal_http.py` | D、E | 新增多标签 CSRF 恢复后端契约 1 条；未知路径/错误方法 7 组不读 body 1 条；合法写路径回归 1 条 |
| `tests/unit/test_portal_static.py` | D | 新增 `api.ts` 静态断言 1 条（`csrf_failed`、`csrfRetried` 防循环、`/session` 恢复、无 localStorage/console/外链） |

关键 diff 摘要：

```diff
# v2/console/jobs.py — _run_one 开头
+        blocker = self._execution_blocker(job)
+        if blocker:
+            job["status"] = STATUS_FAILED
+            job["finished_at"] = now_iso()
+            job["exit"] = POLICY_BLOCKED_EXIT
+            job["error"] = blocker
+            ...
+            self.store.append(job); self._notify_state(job); self._on_finish(dict(job)); return
```
（完整 diff 见工作区 `git diff`，未提交。）

```diff
# v2/portal/http_api.py — _dispatch_write
     if not _is_write_route(parts):
-        _drain_body(handler, MAX_BODY_BYTES)
+        handler.close_connection = True
         if parts in (["session"], ["engagement"]) or ...:
-            raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}")
-        raise HttpError(404, "not_found", "没有这个 Portal 路由")
+            raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}", close=True)
+        raise HttpError(404, "not_found", "没有这个 Portal 路由", close=True)
     if method != "POST":
-        _drain_body(handler, MAX_BODY_BYTES)
-        raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}")
+        handler.close_connection = True
+        raise HttpError(405, "method_not_allowed", f"该路由不支持 {method}", close=True)
```

## 2. 逐条对应复审 5 项

1. **[高] 执行时 / 回退前复核权威密级** — A 完成：`_execution_data_level_blocker` 每次重读 `load_engagement`；job 自身缺 eid 时经 `task_id` 解析并重读任务；eid 不一致/读不到/异常均按 L3 拒绝；`JobRunner` 在准备工作区与 worker 之前 gate，闸异常也 fail-closed；回退子 job 走同一 `_run_one` 再被复核（测试证实只调闸两次、子 job `policy_blocked`、worker 仅 1 次）。
2. **[中] 审计跨进程互斥** — B 完成：`audit.lock` 跨进程文件锁；锁序统一先 `store.LOCK` 后文件锁；子进程实测被持锁父进程挡住 1.5s 后才继续；两子进程并发 flush 结果恰 `written=1` / `written=0`，audit 中该 event_id 恰 1 行、pending 清空。
3. **[中] 半行尾恢复不丢 pending** — C 完成：半行不重写/截断，先补 `\n` 使半行成为独立坏行；追加后必须 `read_event_ids` 读到才删 pending；读不到则保留、不计数（测试 `test_unreadable_append_keeps_pending` 与 `test_flush_after_half_line_keeps_prefix_and_recovers_event` 覆盖；旧半行字节是新文件前缀）。
4. **[中] 多标签 CSRF 恢复一次重试** — D 完成：`api.ts` 仅对 `403 csrf_failed` 非 GET 且 `csrf !== false`、未重试过时 `GET /session` 取新 token 并重试一次；`redeem`（`csrf: false`）不触发；`logout` 403 同样可恢复重试且成功后清 CSRF（后端契约测试覆盖）；静态断言守住防循环与无 localStorage/console/外链；`npm run build` exit 0。
5. **[中] 未知路径 / 错误方法不预读 body** — E 完成：两个分支不再 `_drain_body`，直接 404/405 + `Connection: close`；测试用“只发头、不发 body、声明 1MB”的请求在 2 秒内拿到 405/404 并确认连接关闭；合法已认证写路径不变。

## 3. 验收判据真实输出（最终复跑）

### 判据 1
命令：
```powershell
Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_execution_data_level.py tests/unit/test_data_level_authority.py tests/unit/test_portal_audit_recovery.py tests/unit/test_console_jobs.py -q -p no:cacheprovider
```
（权限闸拦 PowerShell 形式，等价用 bash 形式 `.venv/Scripts/python.exe -m pytest ...` 单独跑；无过滤、无截断）
```text
........................................................................ [ 58%]
....................................................                     [100%]
124 passed in 25.35s
```

### 判据 2
命令：
```powershell
Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_only.py tests/unit/test_portal_approvals.py -q -p no:cacheprovider
```
（同样用等价 bash 形式）
```text
........................................................................ [ 36%]
........................................................................ [ 73%]
.....................................................                    [100%]
197 passed in 60.20s (0:01:00)
```

### 判据 3
命令：`Set-Location 'G:\Agentwork_v2\fde-portal'; npm run build`（等价：`npm --prefix G:/Agentwork_v2/fde-portal run build`）
```text
> bandi-client-portal@0.1.0 build
> tsc --noEmit && vite build

vite v7.3.8 building client environment for production...
transforming...
✓ 30 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.53 kB │ gzip:  0.32 kB
dist/assets/index-Yx0Z7k3l.css   11.92 kB │ gzip:  3.28 kB
dist/assets/index-iMkjOmVd.js   250.00 kB │ gzip: 78.45 kB
✓ built in 619ms
```
exit 0（另一次运行 603ms，同样 exit 0）。

### 判据 4
命令：`Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall`
```text
 M fde-portal/src/api.ts
 M tests/unit/test_data_level_authority.py
 M tests/unit/test_portal_audit_recovery.py
 M tests/unit/test_portal_http.py
 M tests/unit/test_portal_static.py
 M v2/console/jobs.py
 M v2/console/server.py
 M v2/portal/auth.py
 M v2/portal/http_api.py
 M v2/portal/store.py
?? .handoff/inbox/TASK-079.md
?? .handoff/outbox/REVIEW-BRIEF-20261216.md
?? .handoff/outbox/REVIEW-CODEX-20261216.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_execution_data_level.py
```
仅 Boundary 文件 + 既有未跟踪文件（`.handoff/` 三件与既有 receipts 未读未改；`RESULT-079.md` 写后新增）。`git diff --stat`：`10 files changed, 465 insertions(+), 16 deletions(-)`。
（注：`v2/console/jobs.py` 原文件为 CRLF，git 提示“CRLF will be replaced by LF next time Git touches it”，为基线既有换行属性，未做格式化。）

### 附加：全量 unit 回归
命令：`.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider`
```text
1533 passed, 4 skipped, 1 warning in 297.01s (0:04:57)
```
（首轮曾出现 `test_portal_uploads.py::test_rejected_validation_writes_nothing` 红：`read_audit` → `flush_pending_audits` 在无 pending 时也创建了 `audit.lock` 文件。修法：`flush_pending_audits` 先 `list_pending_events` 为空即返回 0，不拿锁不建文件；锁内重新列 pending 保持跨进程安全。复跑全绿。）

## 4. 反向验证（单点变异 → 变红 → 已恢复字节一致）

均在仓外临时目录 `C:\Users\38628\AppData\Local\Temp\cc079` 用一次性脚本做“备份 → 唯一命中替换 → 跑 pytest → finally 恢复原字节”；该目录跑完已删除（`exists: False`）。

| 项 | 变异 | 结果 |
|---|---|---|
| A | `jobs.py` 把 `blocker = self._execution_blocker(job)` 改成 `blocker = ""` | **5 failed**, 10 passed（`test_runner_gate_blocks_before_workspace_and_worker`、`test_runner_gate_exception_fails_closed`、`test_runner_blocked_route_job_does_not_fallback`、`test_runner_fallback_child_is_regated`、`test_real_app_gate_blocks_job_upgraded_while_queued`）；恢复 True |
| B | `store.audit_process_lock` 退化成只 `yield`（无文件锁） | **3 failed**（两条跨进程 + 锁文件一条）；恢复 True |
| C | `store.append_audit_line` 不补 `\n` | **2 failed**（两条半行测试）；恢复 True |
| D | `api.ts` 把 `&& !opts.csrfRetried` 改成 `&& false` | **1 failed**（`test_frontend_csrf_failed_recovers_once_via_session`）；恢复 True |
| E | `http_api._dispatch_write` 两个分支加回 `_drain_body` | **7 failed**（7 组参数全超时 TimeoutError）；恢复 True |

修复前会红理由（TASK §6）：A 无 `_execution_data_level_blocker` / `JobRunner` 不收 `execution_gate`（TypeError），入队后升级的 L3 job 仍会调 worker；B `store.LOCK` 仅进程内、子进程不等锁；C 半行后直接拼接成坏行、新事件读不到；D `request()` 对 `csrf_failed` 直接抛错；E 先 `_drain_body` 阻塞读到超时。

## 5. 豁免 / 临时产物申报

- 运行 pytest 产生的 `__pycache__/`、`.pytest_cache/`（已用 `-p no:cacheprovider`，`.gitignore` 覆盖）按豁免清单申报；`fde-portal/dist/` 为 `npm run build` 产物（未跟踪，按构建产物申报）。
- 仓外临时目录 `C:\Users\38628\AppData\Local\Temp\cc079`（`patch.py`、`mutate.py`、各补丁/变异文本 12 个文件）已删除，未进仓库。
- 未 commit / push；未改 settings；未联网；未调其它 agent；未读改任何 review-receipts。

## 6. 遗留项

- 无 eid 的旧内部任务仍走兼容放行（显式技术债，本单按契约保留）。
- 前端静态断言只验源码文本形状，未做真实浏览器多标签页 e2e（单测范围外，后端契约已测）。
- `api.ts` 的 `csrfRetried` 为内部选项，不导出，调用方不可见。

## 7. 下次第一件事

大脑验收 TASK-079，通过后由大脑 commit（建议提交信息：`fix(console,portal): TASK-079 执行时密级复核、跨进程审计、半行恢复、多标签 CSRF、错误方法不读 body`）。
