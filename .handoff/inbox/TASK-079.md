# TASK-079　复审发现修复：执行时密级复核、跨进程审计、半行恢复、多标签 CSRF、错误方法不读 body

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：执行密级+数据分级+审计+console jobs 124 passed；Portal 定向 197 passed；前端构建成功；手报全量 1533 passed/4 skipped） |
| **_Boundary:**（只许动） | `v2/console/server.py`、`v2/console/jobs.py`、`v2/portal/store.py`、`v2/portal/auth.py`、`v2/portal/http_api.py`、`fde-portal/src/api.ts`、`tests/unit/test_execution_data_level.py`（新增）、`tests/unit/test_data_level_authority.py`、`tests/unit/test_portal_audit_recovery.py`、`tests/unit/test_portal_http.py`、`tests/unit/test_portal_static.py`、`tests/unit/test_console_jobs.py`、`.handoff/outbox/RESULT-079.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、`fde-portal` 下 `npm run build`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网装包、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-069～078 已验收（当前 HEAD `9613ad2`）与 Codex 只读复审记录 `.handoff/outbox/REVIEW-CODEX-20261216.md` |
| **_Commit:_**（对应提交） | 7878adc |

## 1. 目标

修 Codex 独立只读复审确认的 1 高 4 中：执行时/回退前必须复核对 Engagement 权威密级；审计补写跨进程串行且半行尾可恢复不丢事件；多标签页 CSRF 失败自动恢复一次重试；未知/错误方法写请求不再在认证前 `_drain_body`。不扩大功能。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `9613ad2`；既有未跟踪 `fde-portal/review-receipts/`、`fde-ui/review-receipts/` 不读不改不提交。

## 2. 契约

只改 Boundary；不影响既有审批/发布/CR/OTP 业务结果与错误码；不改其它前端/Console 行为。

### A. [高] 执行时与回退前复核权威密级（`server.py`、`jobs.py`）

1. `/api/dispatch` 提交给 JobRunner 的 `fields` 在已有 `engagement_id` 时携带 `"engagement_id": engagement_id`（确保 job 记录自身保留绑定，不只依赖可变 task）。
2. `ConsoleApp` 新增方法（如 `_execution_data_level_blocker(job: Mapping) -> str`）：
   - `engagement_id` 取 `job.get("engagement_id")`；若空但有 `job.get("task_id")`，从 `tasks_mod.get_task` 重读任务取其 `engagement_id` 和任务等级（任务不存在且无 eid → 兼容旧任务，返回空串；任务有 eid 则继续）；
   - 无 engagement_id → 返回空串（旧内部任务兼容技术债保留，但新 FDE job 一定带 eid）；
   - 有 eid：`fde_store.load_engagement(Path(data_dir), eid)` **此刻重新读取**权威等级；读取失败 → 返回非空拒绝原因（按 L3 fail-closed）；
   - 用 `policy.effective_data_level(eng.data_level, job.get("data_level"), task 等级)` 取最严，再 `policy.cloud_dispatch_blocker({"engagement_id": eid, "data_level": effective})` 返回；L2/L3/未知一律非空。
3. `JobRunner.__init__` 新增可选 `execution_gate: Callable[[Mapping[str, Any]], str] | None = None`（默认 None，旧调用/测试不受影响）；`ConsoleApp.get_job_runner()` 传入 `execution_gate=self._execution_data_level_blocker`。
4. `JobRunner._run_one`：在调用 `workspace_fn` 与 `_make_worker`/worker **之前**调用 `execution_gate(dict(job))`：
   - 返回非空或 gate 抛异常 → 必须 **fail-closed**：不准备工作区、不运行 worker、不创建子任务、不触发自动回退；把 job 记 `failed`、`error=拒绝原因`（可加 `exit="policy_blocked"`），写 store、通知状态/回调收尾；保留 job 审计闭环。
   - 通过才继续原流程；**回退子 job 也走同一 `_run_one`/gate**（由于 child 继承 job 字段，重新入队后再被复核）。
5. 新测试 `tests/unit/test_execution_data_level.py`（并可在 `test_data_level_authority.py` 加字段断言）：
   - 直接调用 `ConsoleApp._execution_data_level_blocker`：seed e1=L1，job{engagement_id:e1} 空；`fde_store.save_engagement` 改为 L3 后同一 job 返回非空；仅带 task_id（task.engagement_id=e1）也能解析并在改级后阻断；Engagement 不存在 → 非空；无 engagement_id 的旧 job 空串。
   - 真 JobRunner 集成：用 fake `worker_factory`（记录调用）+ `execution_gate` 可变状态（模拟入队后密级升级）提交 job → 当 gate 阻断时 worker **0 次调用**、job 状态 failed、无 fallback 子 job；gate 放行后 worker 被调。若可，用真实 `ConsoleApp._execution_data_level_blocker` 配合已 seed/改级的数据验证一遍。
   - 验证 `/api/dispatch` 提交的 job/fields 含 `engagement_id`（可检查假 runner 捕获的字段或 runner 记录）。

### B. [中] 审计跨进程互斥（`store.py`、`auth.py`）

6. `store.py` 提供跨进程文件锁（如 `audit_process_lock(data_dir)` contextmanager，锁文件 `<portal>/audit.lock`）：Windows 用 `msvcrt.locking`（阻塞锁整文件 1 字节，`finally` 解锁关闭），其它平台用 `fcntl.flock`。`append_audit` 的“flush 旧 pending + 写 pending + append + 删 pending”与 `flush_pending_audits` 的整个“读 pending/known → append → verify → 删 pending”都必须在 `store.LOCK` + 跨进程锁内（锁顺序统一：先 `store.LOCK` 后文件锁）；避免跨进程同 event_id 重复追加/双删。
7. 保持 `append_audit` 的 outbox 先写、append OSError 保留 pending 语义；不得因跨进程锁改变既有单进程测试行为。`audit.lock` 不进入 audit.jsonl 读取。
8. 测试（`test_portal_audit_recovery.py`）：
   - 跨进程：用 `multiprocessing`（Windows spawn 安全）或两个子进程对同一 data_dir 的同一 pending event 并发 `flush_pending_audits`，结果 audit 中该 event_id 恰 1 行、pending 清空；或用父进程持锁 + 子进程尝试获取锁证明会等待，直到释放才继续（需断言顺序，不能只测无竞争）。禁止依赖只是碰巧不竞争。

### C. [中] 半行尾恢复不丢 pending（`store.py`、`auth.py`）

9. `store.append_audit_line`：在锁内，若已有 audit.jsonl 非空且末字节不是 `\n`，先追加一个 `\n`（保留原有半行，不重写/截断历史），再追加完整新行。这样半行成为独立坏行，新事件为合法可读行。
10. `auth._flush_locked`（及直接 append 成功路径）：追加成功后应确认该 `event_id` 已能被 `read_event_ids` 读到，才删除 pending；若仍读不到则保留 pending、不谎报成功。`read_audit` 仍跳过坏行；旧半行不影响后续有效行读取。
11. 测试：
   - 预置 `audit.jsonl` 为半行 JSON（无换行，如 `{"event_id":"aud_bad"`），再 put pending event E；`flush_pending_audits` 后：原半行字节仍是新文件前缀（append-only）、E 的完整行可读、`read_audit` 含 E、pending 已删；再 flush 返回 0 无重复；
   - `append_audit` 直接写新事件遇到半行尾时同样可读且 event_id 唯一；
   - 追加失败仍保留 pending 的旧测试继续通过。

### D. [中] 多标签 CSRF 自动恢复一次重试（`fde-portal/src/api.ts`）

12. `request()` 收到 HTTP 403 且错误码 `csrf_failed`、请求为非 GET、`opts.csrf !== false` 且本次尚未重试时：
    - 调一次 `GET /session`（不要求 CSRF，使用同源 credentials）取返回的新 `csrf_token` 并 `setCsrf`（若响应无 token 或失败则放弃，抛原错误）；
    - 用新 token **只重试原请求一次**（内部标记防无限循环）；重试仍失败按正常错误抛出；其它 401/403/5xx/网络错误不自动重试。
    - 原请求因 CSRF 在业务逻辑前已被拒绝，故重试一次 POST 不会重复创建业务对象。`redeem`（csrf:false）不触发；`logout` 失败若 403 也走恢复重试，成功后清 CSRF。
13. 测试：
    - `test_portal_static.py` 静态断言 `api.ts` 处理 `csrf_failed`、有只重试一次的防循环逻辑、调用 `/session` 恢复、保留无 localStorage/console/外链；
    - `test_portal_http.py` 后端契约测试：旧 token 403 → GET session 取新 token → 同请求重试 201，会话仍有效；
    - `npm run build` 成功。

### E. [中] 未知路径/错误方法不预读 body（`http_api.py`）

14. `_dispatch_write` 中 `not _is_write_route(parts)` 与合法路由 `method != "POST"` 两分支**删除 `_drain_body` 调用**：直接 `handler.close_connection = True` 并抛带 `close=True` 的 HttpError（404/405，消息保持）。不读任何字节、不等 body；响应带 `Connection: close`。`_read_json_body` 的 411/413 等已有 close 语义保持。
15. 测试（`test_portal_http.py`）：用原始 socket/带超时 http.client 向 `PUT /api/portal/uploads`、`POST /api/portal/nope` 等发送声明合法 Content-Length（如 1MB）但**不发送 body** 的未认证请求 → 在 1-2 秒内收到 405/404 且连接关闭，不能超时/阻塞；合法已认证写路径行为不变。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新执行密级 + 数据分级 + 审计测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_execution_data_level.py tests/unit/test_data_level_authority.py tests/unit/test_portal_audit_recovery.py tests/unit/test_console_jobs.py -q -p no:cacheprovider` | 全绿 |
| 2 | Portal 定向 + 静态 + 前端构建 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_http.py tests/unit/test_portal_static.py tests/unit/test_portal_only.py tests/unit/test_portal_approvals.py -q -p no:cacheprovider` | 全绿 |
| 3 | 前端构建 | `Set-Location 'G:\Agentwork_v2\fde-portal'; npm run build` | exit 0 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不调其它 agent；不改 settings；不读/改/提交任何 review-receipts。
- 不放宽数据分级/L2/L3 云阻断或旧测试；不让 gate 异常默认放行；不在阻断时创建 fallback/子任务。
- 不将审计改回丢事件或重复写；不用截断/重写 audit.jsonl 历史来修半行（只能补换行，保持 append-only 前缀）。
- 不引入新依赖（跨进程锁用标准库）；不改其它前端页面/外部接口；不写 raw token/OTP/key 到代码、日志、测试失败输出或回执。

## 5. 回滚

回退 Boundary 到 `9613ad2` 并删新测试/回执；无数据迁移。

## 6. 回执要求

写 `.handoff/outbox/RESULT-079.md`：逐条对应复审 5 项；探针/基线、改动文件+关键 diff、§3 三条命令真实完整输出、新测试与修复前会红理由（可临时回退/单点变异）、遗留项、下次第一件事。禁止写 raw token/OTP/key。
