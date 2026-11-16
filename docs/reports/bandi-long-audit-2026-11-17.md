# 班底 · 只读长程体检报告（2026-11-17）

> 审计对象：`G:\Agentwork_v2`（`bandi-core`）
> 基线：`master` / `ca69709`（2026-11-17 00:57:45 +0800）
> 采集时刻：2026-11-17 03:31–03:40 +08:00
> 方式：只读体检；唯一写入是本报告。测试与探针产物落在 `var/audit/`（已被 `.gitignore` 排除）。
> 口径：凡是「实测」都附命令；没跑的部分在 §5 明写「零验证」，不用推测冒充实测。

**一句话结论：班底的契约、M1 健康与主链仍在，但当前不能判为可交付 —— 制度层门禁 3 项红、全量测试 1 条真失败，且飞书任务账存在「一单两账」的数据完整性缺陷，应先修 P0/P1 再复验。**

---

## 0. 发现总表

| id | 级别 | 发现 | 关键证据 |
|---|---|---|---|
| P0-1 | P0 | 制度层门禁 `verify.py --level policy` 为红（R1/R2/R6） | 2/5 通过，exit 2；R1 1 处、R2 57 处、R6 5 文件 |
| P0-2 | P0 | 全量测试 1 条真失败，套件不绿 | `1 failed, 1364 passed, 4 skipped in 457.28s` |
| P1-1 | P1 | 飞书每单重复建任务：同一 run 两条任务账 | 实盘 `task_4747…`（todo）+ `task_8dc2…`（doing）；隔离复现输出 `2` |
| P1-2 | P1 | 服务健康是「进程在」而非「长连接在」，会假绿 | `probe_processes()` 只匹配命令行；日志有 WS 断连/DNS 失败，`/api/health` 仍 `gateway.running=true` |
| P1-3 | P1 | headless profile 跳过不兼容插件 `dsh-mnemon` | 网关日志明确写 “may cause crashes or data loss” |
| P1-4 | P1 | 本地 Agent 适配器仍按 `returncode/is_error` 判成败，R6 边界未收口 | `agent_adapters.py:356`；`executors_adapters.py:666-676` |
| P1-5 | P1 | Python 依赖无锁文件，审计过的版本不可复现 | `pyproject.toml:15` 只有下限；无 `uv.lock`/`requirements.lock` |
| P2-1 | P2 | `TASK-010` 已完成且已提交，状态仍写「待执行」 | 卡 `:5`；回执 223 绿；提交 `7011a61` |
| P2-2 | P2 | `TASK-061` 仍是「待脑验收」，测试数三处口径不一致 | 卡 `:5`；回执 1211；README 937；实收 1369 |
| P2-3 | P2 | jobs 账有「timeout 但 finished_at=null」的终态记录 | `jobs.jsonl:10-11`；`jobs.py:1204-1212` 只改显示不落账 |
| P2-4 | P2 | `check_contract_drift.py` 直跑中文乱码 | `OK: 48 ???`；`check_contract_drift.py:126` 无 UTF-8 强转 |
| P2-5 | P2 | `v2/store/db.py` 仍只有 `schema_version` 骨架 | `initialize()` 仅建一张表，且无调用方 |
| P2-6 | P2 | `npm audit` 默认镜像不支持审计接口 | npmmirror 返回 404 `/-/npm/v1/security/*`；换官方 registry 为 0 漏洞 |
| P2-7 | P2 | `cron_never_comes` 过宽 `except` + UTC 午夜锚点 | `rules.py:185-188`、`:193`；未做跨时区行为验证 |

---

## 1. 审计范围、命令与覆盖率

### 1.1 已亲验（命令可直接复跑）

| 项 | 命令 | 结果 |
|---|---|---|
| 全量测试 | `.\.venv\Scripts\python.exe -m pytest tests -q -ra` | **1 failed / 1364 passed / 4 skipped / 457.28s / exit 1** |
| 测试收集 | `.\.venv\Scripts\python.exe -m pytest tests --collect-only -q` | **1369 tests collected** |
| 制度层 | `.\.venv\Scripts\python.exe scripts\verify.py --level policy` | **2/5 通过 / exit 2**（R1、R2、R6 红） |
| M1 健康 | `.\.venv\Scripts\python.exe scripts\verify.py --level runtime --checks m1` | **1/1 通过 / exit 0** |
| 契约漂移 | `.\.venv\Scripts\python.exe scripts\check_contract_drift.py` | **exit 0**，48 文件一致 |
| 凭据扫描 | `.\.venv\Scripts\python.exe scripts\touchstone.py` | **0 命中 / exit 0** |
| Python 依赖一致性 | `.\.venv\Scripts\python.exe -m pip check` | **No broken requirements / exit 0** |
| Python 漏洞 | OSV batch query（31 个已装包） | **0 个受影响包 / exit 0** |
| Tauri 漏洞 | `npm audit --package-lock-only --registry=https://registry.npmjs.org --json` | **0 low/moderate/high/critical / exit 0** |
| 服务健康 | M1 `/healthz`、控制台 `/api/health`、进程树、日志 | 见 §4 |
| 任务账 | `/api/tasks`、`/api/metrics`、`/api/jobs`、`tasks.jsonl` | 见 §5 |

### 1.2 未覆盖（零验证，不要当成已验）

- 真实飞书长单 >900 秒的端到端复验（需要一条真实业务单；本次只做了健康与账本读取）。
- 真实飞书卡片点击（继续/取消）、结果卡/审批卡真机一跳。
- M1 故障切换、预算耗尽、`outcome_unknown` 人工对账的真机演练。
- 浏览器 UI 的全量交互回归（本次未起 Playwright）。
- 全仓每一行的逐行代码审查；本次是「关键路径 + 静态扫描 + 实盘探针」，不是形式化证明。

---

## 2. 全量单测：真实结果

### 2.1 结果

```text
$ .\.venv\Scripts\python.exe -m pytest tests -q -ra
...
1 failed, 1364 passed, 4 skipped, 2 warnings in 457.28s (0:07:37)
EXIT=1
```

- 收集：**1369** 条（`pytest --collect-only -q`）。
- 通过：**1364**；失败：**1**；跳过：**4**（4 条均为 `BANDI_RUN_SLOW=1` 才跑的真杀进程看门狗慢测）。
- 日志：`var/audit/pytest-full-20261117-033159.log`（运行产物，未入库）。
- 本次全量确实启动了真 M1 JVM 与真 `dsh` headless 用例；不是 mock 算数。

### 2.2 唯一失败：P0-2

**位置**

- `tests/unit/test_memory_cli_mcp.py:26`（子进程以 `encoding="utf-8"` 抓 stdout）
- `tests/unit/test_memory_cli_mcp.py:28`（`json.loads(out.stdout)`）
- `scripts/memory.py:32-33`（`_print()` 直接 `print(json.dumps(...))`）
- `scripts/memory.py:152`（CLI 入口，未做 stdout 编码归一）

**依据**

```text
FAILED tests/unit/test_memory_cli_mcp.py::test_cli_remember_and_search
TypeError: the JSON object must be str, bytes or bytearray, not NoneType
...
UnicodeDecodeError: 'utf-8' codec can't decode byte 0xbc in position 202: invalid start byte
```

单测隔离复现：

```text
$ .\.venv\Scripts\python.exe -m pytest tests/unit/test_memory_cli_mcp.py::test_cli_remember_and_search -q
1 failed in 0.27s

$ $env:PYTHONIOENCODING='utf-8'; .\.venv\Scripts\python.exe -m pytest tests/unit/test_memory_cli_mcp.py::test_cli_remember_and_search -q
1 passed in 1.29s
```

**根因**：Windows 下 `scripts/memory.py` 的 stdout 被管道捕获时按本地代码页（cp936/GBK）写出中文；测试按 UTF-8 解码，`subprocess` 的 reader 线程抛 `UnicodeDecodeError`，`out.stdout` 变成 `None`。这不是业务逻辑错，但会让全量套件在中文内容上必红，且任何 Agent 以管道调用 `memory.py` 都会拿到坏 JSON。

**修复方向**：在 `scripts/memory.py` 入口加与 `scripts/verify.py:194-208` 同款的 `_force_utf8_stdio()`（`sys.stdout/sys.stderr.reconfigure(encoding="utf-8", errors="replace")`）；补一条「中文经管道往返」的回归。不要把测试改成 `errors="replace"`，那会把坏 JSON 洗成假绿。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit/test_memory_cli_mcp.py::test_cli_remember_and_search -q
```

期望 `1 passed`；再跑全量期望 `1365 passed / 4 skipped`（1369 收集 = 1365 通过 + 4 跳过）。

---

## 3. 制度层门禁（P0-1）

### 3.1 实测

```text
$ .\.venv\Scripts\python.exe scripts\verify.py --level policy
[FAIL] R1 发现 1 处疑似第二个 run 状态机：v2/console/approvals.py:523 [run-status-assign]
[FAIL] R2 发现 57 处实现级关键字：...（首 20 条）
[FAIL] R6 5 个文件同时出现 stderr 与 returncode/success：v2/console/agent_adapters.py、v2/console/merge_queue.py、v2/console/ops.py、v2/console/server.py、v2/console/worktrees.py
[OK] RECEIPTS 50 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：2/5 项通过
未通过：R1、R2、R6
EXIT=2
```

`README.md:109` 把这套命令写成「机器可核」的制度层验收入口；现在它本身是红的。这是本次体检的最高优先级。

### 3.2 R1：1 处，读起来像误报，但门禁确实红

**位置**：`v2/console/approvals.py:523`

```python
run_status = snapshot.get("status") if isinstance(snapshot, Mapping) else None
```

**依据**：这是从 M1 快照只读回传 `status`，不是第二个状态机；但 `scripts/verify.py:277-296` 的 `_is_snapshot_read()` 只识别直接的 `X.get("status")` / `X["status"]`，没有递归 `IfExp`，于是把 `A if cond else B` 判成违规（`scripts/verify.py:342-344`）。

**修复方向**：让 `_is_snapshot_read()` 递归检查 `ast.IfExp` 的两个分支，或把赋值改成先由 helper 返回 `snapshot.get("status")` 再赋值；保留「只读快照回传」语义。补一条 R1 阴性对照：真正的 `run_status = "running"` 必须仍然红。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe scripts\verify.py --level policy
```

期望 R1 `[OK]`，且人为写 `run_status = "running"` 的探针仍能红。

### 3.3 R2：57 处，包含本地账本的必要记账，当前没有边界口径

**位置**（按文件计数，完整命中见 `var/audit/scan_r2_counts.py` 运行结果）：

| 文件 | 命中数 | 例子 |
|---|---:|---|
| `v2/console/server.py` | 18 | `idempotency_key`（任务/事件本地去重） |
| `v2/console/tasks.py` | 15 | `idempotency_key`（任务账事件去重） |
| `v2/memory/store.py` | 9 | `_audit`、`token_budget`（记忆审计/摘要预算） |
| `v2/console/metrics.py` | 6 | `_read_audit`（控制台审计流水） |
| `v2/console/agent_contract.py` | 5 | `budget` 字段（透传） |
| `v2/console/run_sync.py` | 2 | `idempotency_key`（run→task 同步） |
| `v2/console/policy.py` | 1 | `run_budget()`（生成 M1 请求预算） |
| `v2/touch/gateway.py` | 1 | `run_budget()`（透传给 dispatch） |

**判断**：这些命中里，**没有发现 M1 run 级幂等/预算扣减/审计链的重复实现**；多数是控制台自己的任务账去重、写入审计、记忆摘要预算，以及把 500k/5USD 预算**透传**给 M1。但 R2 的原文是「不得自己实现幂等 / 预算 / 审计链 —— 只在 bridge/ 里调 M1」，按字面这些本地账本确实没有豁免。当前状态是：**门禁红 + 边界未文档化**，不是单纯误报。

**修复方向**（二选一，不要静默 suppress）：

1. 把 R2 判据改成结构化：只禁 `run_idempotency` / `run_budget` / `run_audit` 这类 run 级实现；对 `v2/console` 的 task-ledger 本地去重、控制台 audit.jsonl、memory audit 给出**路径 + 理由**白名单，并补 R2 阴性对照；
2. 或者坚持字面红线，把这些本地账本移到 M1/独立服务；这工作量大，需要单独拍板。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe scripts\verify.py --level policy
```

期望 R2 `[OK]`；同时用一条 `run_budget = 1` 的合成探针证明仍会红。

### 3.4 R6：5 个文件，4 个是 git/运维，1 个是真正的 Agent 判定路径

**位置**

- `v2/console/agent_adapters.py:347`（`error = result.stderr...`）
- `v2/console/agent_adapters.py:356`（`ok=result.returncode == 0`）
- `v2/console/executors_adapters.py:666-676`（Claude 走 `is_error`/`subtype`，不是 `turn_end.reason.kind`）
- `v2/console/merge_queue.py:112`、`v2/console/ops.py:31`、`v2/console/server.py:1220`、`v2/console/worktrees.py:64`（都是 git 子进程，不是 Agent 成败）

**判断**：后 4 个文件是 `git` 命令的 `returncode`/`stderr`，把它们算成 R6 违规是门禁的路径粒度问题；但 `agent_adapters._run_cli` 是**真的本地 Agent 执行路径**，用 `returncode == 0` 判 ok，和 R6「只看 `turn_end.reason.kind`」冲突（除非明确声明本地非 DSH 适配器不在 R6 范围）。

**修复方向**：对本地 CLI Agent 做结构化终态归一（优先解析 CLI 的 JSON 终态，映射成 `completed/tool_error/...`），或在 R6 判据里**显式**按路径豁免 `merge_queue/ops/server/worktrees`，并保留 `agent_adapters` 的红线。无论选哪条，都要补一条「`stderr` + `success=` 的合成文件」能红的阴性对照。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe scripts\verify.py --level policy
```

期望 R6 `[OK]`；合成探针仍红。

---

## 4. 服务健康

### 4.1 实测读数

| 服务 | 探针 | 结果 |
|---|---|---|
| M1 | `GET http://127.0.0.1:18085/healthz` | `200 {"ok":true,"degraded":false,"reconciled":0,"side_effect_unknowns":0}` |
| 控制台 | `GET http://127.0.0.1:18086/api/health` | `200`；`m1.ok=true`；网关/日报/DSH 均 `running=true`；待审批 `count=0` |
| 飞书网关 | 进程 + 日志 | PID 15468/68300；00:43:15 连上 WS；03:29:28 收到最后一条消息 |
| 日报 | 进程 + 日志 | PID 11816/20972；最后一次发送 2026-11-16 09:00；下一次 2026-11-17 09:00 |
| 控制台 | 端口 | `127.0.0.1:18086` 监听，首页 200 |
| M1 | 进程 | PID 14368，2026-11-13 起；`/healthz` 正常 |

### 4.2 P1-2：健康检查会假绿

**位置**：`v2/console/server.py:336-408`（`probe_processes()` 只按命令行标记 `feishu_gateway.py` 判定）、`:1740-1757`（`/api/health` 直接拼进程探测结果）。

**依据**：`var/feishu-gateway.log:1119-1126` 有 WS `receive message loop exit` 与 `getaddrinfo failed` 的断连记录（2026-11-16 21:23），但进程一直在；现在 `/api/health` 仍返回 `gateway: {"running": true, "detail": "在跑"}`。健康响应里没有 `ws_connected`、`last_message_at` 或心跳字段。

**影响**：飞书长连接断了，控制台仍显示绿；没有告警，老板会以为消息能进来。

**修复方向**：网关写 `var/feishu-heartbeat.json`（`last_ws_connected_at` / `last_message_at` / `conn_id`），`/api/health` 读取并在超过阈值时返回 `running=false` 或 `degraded=true`；补一条「心跳过期 ⇒ 健康降级」的测试。

**复跑验收**

```powershell
(Invoke-RestMethod http://127.0.0.1:18086/api/health).gateway | ConvertTo-Json
```

修复后断开 WS/注入过期心跳，期望 `running=false` 或 `degraded=true`；当前恒为 `true`。

### 4.3 P1-3：headless profile 跳过不兼容插件

**位置**：`var/feishu-gateway.log:1190`（启动 worker 时）；`v2/worker/headless.py:220`（真正拉起 `dsh` 的位置）。

**依据**：

```text
dsh: skipping profile bundle "dsh-mnemon":
Plugin dsh-mnemon@0.5.8 is incompatible with dsh 0.2.2-rc.3 ...
Running it may cause crashes or data loss. ... Exact-version exemption: not active.
```

worker 仍继续启动，说明这是「静默降级」而非 fail-closed。

**修复方向**：把 `dsh-mnemon` 钉到与 `dsh 0.2.2-rc.3` 兼容的版本；或在评估后显式授予 exact-version exemption；网关/worker 启动前做 profile 预检，发现关键插件被跳过就标 `degraded` 或拒绝启动，不能只打一行警告。

**复跑验收**

```powershell
# 发一条最小 worker 任务后检查新日志
Select-String -Path var\feishu-gateway.log -Pattern 'skipping profile bundle' | Select-Object -Last 1
```

修复后新日志不应再出现该行；`dsh plugin list` 应显示兼容。

---

## 5. 任务账异常

### 5.1 P1-1：飞书一单两账（可复现）

**位置**

- `v2/touch/gateway.py:611-620`：收单时先建 `source=feishu` 任务，`run_id: ""`。
- `v2/touch/gateway.py:790`：`assigned` 事件只带 `run_id`，**不带 `task_id`**。
- `scripts/feishu_gateway.py:588-596`：`_task_recorder` 在 `event` 分支里用 `find_task_by_run(run_id)` 找任务；原任务的 `run_id` 还是空串，找不到。
- `v2/console/run_sync.py:71-98`：看板同步只按 `run_id` 匹配；活动 run 没有匹配任务 ⇒ 新建 `source=m1` 任务。
- 实盘：`var/console/tasks.jsonl:30`（`task_4747beb8c4`，feishu，todo，run_id 空）与 `:31-32`（`task_8dc26c37fd`，m1，doing，run_id `run_b81…`）。

**依据**：当前 `/api/tasks` 同时返回这两条；`/api/metrics` `total=8` 已把它们都算进去。隔离复现（临时目录，不碰生产账）输出：

```text
gateway_task task_... run_id= ''
sync {'created': 1, 'updated': 1, 'errors': []}
tasks 2
DUPLICATE
```

**影响**：每一条飞书消息在第一次看板同步后都可能多出一条 M1 占位任务；原任务停在 `todo`，M1 任务在 `doing`，指标/验收面被重复计数；若两条都走验收，可能重复签收。执行本身仍只有一条 run，但**任务账这个「统一事实」被污染**。

**修复方向**：在建 run 成功的 `on_dispatched` 回调里立刻把 `run_id` 写回原飞书任务（并带上 `task_id`）；`assigned` 事件显式带 `task_id: feishu_task_id`；`run_sync` 先按 `run_id`，再按 `event_id`/幂等键匹配，已关联的 run 不再建占位。补一条「飞书任务先建 + run_sync 后到 ⇒ 仅 1 条任务」的回归。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe -c "import tempfile; from pathlib import Path; from v2.console import tasks,run_sync; d=Path(tempfile.mkdtemp()); tasks.create_task(d,title='x',source='feishu',idempotency_key='feishu:e'); run_sync.sync_runs(d,[{'run_id':'r','status':'running'}]); print(len(tasks.list_tasks(d)[0]))"
```

当前输出 `2`（缺陷）；修复后应为 `1`。

### 5.2 P2-1：`TASK-010` 状态未收尾

**位置**：`.handoff/inbox/TASK-010.md:5`（`| 状态 | 待执行 |`）；`.handoff/outbox/RESULT-010.md:6`（回执自称待脑验收）、`:8`（223 绿、阴性对照 0）。

**依据**：`git log --oneline -- scripts/delivery_gate.py` 有 `7011a61`（T5b 门禁收口），说明实现已入库；卡状态仍是「待执行」。这违反 `AGENTS.md`「状态字段没人改 = 收尾没做完」。

**修复方向**：脑侧把状态改为 `已完成（2026-11-05 脑验收：223 绿 / 阴性对照 3 轮全红）`，并记 `_Commit:_ 7011a61`；不要只改回执。

**复跑验收**

```powershell
Select-String -Path .handoff\inbox\TASK-010.md -Pattern '^\|\s*状态'
git log --oneline -- scripts/delivery_gate.py
```

期望状态含「已完成」，提交行含 `7011a61`。

### 5.3 P2-2：`TASK-061` 待脑验收 + 测试数三处不一致

**位置**：`.handoff/inbox/TASK-061.md:5`（`已完成（待脑验收）`）；`.handoff/outbox/RESULT-061.md:8`（1211 passed + 4 skipped）；`README.md:17`（937 passed / 4 skipped）；`docs/status-2026-11-17.md:37`（937）。

**依据**：本次实测 `pytest --collect-only` 为 **1369** 条，全量为 **1364 passed / 1 failed / 4 skipped**。三处历史数字（1211 / 937）都不是当前真实值；且「已完成（待脑验收）」被 `verify.py` 当成「已完成」计入回执，存在未验收先过的口子。

**修复方向**：脑侧对 TASK-061 做真正验收并置终态；把 README/状态页的数字改为「以 `pytest --collect-only` 与全量摘要为准」，并在每次基线提交时更新；不要把「待脑验收」写成含「已完成」的字符串。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe -m pytest tests --collect-only -q
.\.venv\Scripts\python.exe -m pytest tests -q
Select-String -Path .handoff\inbox\TASK-061.md -Pattern '^\|\s*状态'
```

期望卡状态为终态，README 数字与两条 pytest 输出一致。

### 5.4 P2-3：jobs 终态记录缺 `finished_at`

**位置**：`v2/console/jobs.py:1204-1212`（`_effective()` 的惰性超时只改返回值，不回写流水）；`var/console/jobs.jsonl:10-11`（`051aebd7f5e9`：先 `queued`，后 `running`，`finished_at: null`）。

**依据**：`GET /api/jobs` 当前把 `051a…` 显示成 `timeout`，但 `finished_at` 仍是 `null`；流水里最后一条是 `running`，不是终态。重启或换读法会看到「一直在跑」。

**修复方向**：惰性超时或看门狗判定时补一条真正的终态记录（`status=timeout`、`finished_at`、`duration_ms`），并加测试；或者把 `_effective()` 改成带持久化的 `reconcile()`。

**复跑验收**

```powershell
(Invoke-RestMethod http://127.0.0.1:18086/api/jobs).items |
  Where-Object { $_.status -in @('timeout','failed','ok') -and -not $_.finished_at }
```

当前返回 `051a…`；修复后应为空。

---

## 6. 依赖锁与漏洞

### 6.1 已装 Python 包：0 个已知漏洞，但没有锁

- OSV batch（31 个已装包）：**0 vulnerable packages**。
- `pip check`：**No broken requirements**。
- `pyproject.toml:15` 只有 `jsonschema>=4.20`、`tzdata>=2024.1`、`lark-oapi>=1.7.5`；没有 `uv.lock` / `requirements.lock` / hash。
- 本次审计的是 `.venv` 实际版本（如 `jsonschema==4.26.0`、`lark-oapi==1.7.5`），但**无法保证下一次安装得到同一组版本**。

**P1-5 修复方向**：用 `uv lock` 或 `pip-compile --generate-hashes` 生成锁；CI 用 `uv sync --locked` / `pip install --require-hashes`；把 OSV/npm audit 作为可复跑门禁。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe -m pip check
# 锁文件存在性（当前应输出为空；修复后应有 uv.lock 或 requirements.lock）
git ls-files | Select-String 'uv.lock|requirements.lock|poetry.lock'
```

### 6.2 Tauri/npm：官方 registry 0 漏洞，默认镜像审计接口不可用（P2-6）

```text
$ npm audit --package-lock-only
npm error audit endpoint returned an error
404 Not Found - POST https://registry.npmmirror.com/-/npm/v1/security/advisories/bulk
[NOT_IMPLEMENTED] /-/npm/v1/security/* not implemented yet

$ npm audit --package-lock-only --registry=https://registry.npmjs.org --json
{"metadata":{"vulnerabilities":{"info":0,"low":0,"moderate":0,"high":0,"critical":0,"total":0}}}
```

- `console/tauri/package-lock.json`：`lockfileVersion 3`，13 个包，`@tauri-apps/cli 2.12.4`（devDependency）。
- 默认 `npm audit` 在当前镜像下不可用，不是「有漏洞」，但会让依赖审计假失败/被跳过。

**修复方向**：在 CI/文档中固定 `--registry=https://registry.npmjs.org`，或把 lock 的 `resolved` 切到支持 audit 的 registry；加一条可复跑的依赖审计命令。

**复跑验收**

```powershell
Push-Location console\tauri
npm audit --package-lock-only --registry=https://registry.npmjs.org --json
Pop-Location
```

期望 `total: 0` 且 exit 0。

---

## 7. TODO / FIXME / 未实现扫描

### 7.1 结果：源码没有真 TODO/FIXME

```text
$ git grep -n -E 'TODO|FIXME|XXX|HACK' -- ':!vendor'
... 只命中 LANE_TODO / STATUS_TODO 常量、模板 XXX、文档里的状态词 ...
```

- `v2/console/board.py:21`、`v2/console/tasks.py:48` 的 `TODO` 是**看板列名/状态常量**，不是待办标记。
- 没有在 `v2/**`、`scripts/**` 找到真正的 `TODO:` / `FIXME:` 注释。

### 7.2 `NotImplementedError` 是 stub 的显式失败，不是漏接线

`v2/bridge/client.py:405,410,446,498` 的 `NotImplementedError` 只在 `stub=True`（或没给 decision）时抛；生产入口均显式 `stub=False`：

- `scripts/feishu_gateway.py:327`
- `scripts/daily_report.py:652`
- `scripts/verify.py:718`
- `v2/console/approvals.py:519,577`

结论：**不算未实现缺陷**，但需要一个「生产路径不得用默认 stub」的静态/启动断言，防止以后有人漏传 `stub=False`。

### 7.3 真实的技术债：`v2/store/db.py` 只有骨架（P2-5）

**位置**：`v2/store/db.py:32-46`。`initialize()` 只建 `schema_version`，没有业务投影表；全仓没有 `initialize()` 调用方。

**修复方向**：要么按文档补齐投影 schema 并加「从事实日志重建投影」的测试；要么在模块 docstring 明写「预留、未接线」，不要让读者以为已有业务表。

**复跑验收**

```powershell
git grep -n 'initialize(' -- v2 tests scripts
.\.venv\Scripts\python.exe -m pytest tests/conformance -q
```

### 7.4 `cron_never_comes` 的 P2 风险（未做跨时区行为验证）

**位置**：`v2/domain/rules.py:185-188`（`except Exception:` 吞掉时区错误）、`:193`（用「本地日期 + UTC 午夜」做锚点）。

**判断**：过宽 `except` 至少会掩盖 `ZoneInfoNotFoundError` / `ZoneUnavailable`；UTC 午夜锚点在负偏移时区/DST 下可能偏一天。本次没有取上游 `rules.ts` 的时区契约，也**没有**做跨时区运行验证，因此只登记为 P2 代码风险，不判线上真伪。

**修复方向**：收窄为 `(ZoneUnavailable, ZoneInfoNotFoundError, ValueError)`；锚点改为本地墙钟午夜再转 UTC；补 `Asia/Shanghai` 与 `America/New_York` 的边界测试。

---

## 8. 契约与凭据

- `scripts/check_contract_drift.py`：**exit 0**，`OK: 48 个文件与 FREEZE.sha256 一致`（autoloop 11、djt 4、m1 33）。`vendor/**` 零改动。
- 但直跑输出在 GBK 控制台是乱码（`OK: 48 ???`）；`check_contract_drift.py:126` 没有 `_force_utf8_stdio()`。这是 P2-4，不影响 exit code，但影响可读性与排障。
- `scripts/touchstone.py`：**0 命中 / exit 0**；`verify.py` 的 CREDENTIALS 也是 `[OK]`。
- `RECEIPTS`：50 张已完成卡的证据全部在位；TASK-015 用卡内点名的 `TASK-014b-verdict.md` 代替，显示为 OK。

**P2-4 修复方向**：给 `check_contract_drift.py` 加与 `verify.py` 相同的 stdout/stderr UTF-8 强转。

**复跑验收**

```powershell
.\.venv\Scripts\python.exe scripts\check_contract_drift.py
```

期望中文正常、`OK: 48 ...`、exit 0。

---

## 9. 结论与优先级

### 9.1 建议修复顺序

1. **P0-2**：`scripts/memory.py` 强制 UTF-8，先让全量套件真绿（1 条失败，改动最小）。
2. **P0-1**：修 `verify.py` 的 R1 `IfExp` 误报；对 R2/R6 做路径/语义收口，补能红阴性对照。
3. **P1-1**：飞书任务在建 run 后立即回填 `run_id/task_id`，`run_sync` 不再建重复占位。
4. **P1-2/P1-3**：网关心跳 + 插件兼容/预检，消除服务健康假绿和 headless 静默降级。
5. **P1-4/P1-5**：本地 Agent 终态归一 + Python 锁文件。
6. **P2**：TASK-010/061 状态、jobs 终态、契约脚本编码、store 骨架、npm audit 镜像、cron 收窄。

### 9.2 验收基线（修完后应同时成立）

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
# 期望 1365 passed / 4 skipped（1369 收集），exit 0

.\.venv\Scripts\python.exe scripts\verify.py --level policy
# 期望 5/5，exit 0

.\.venv\Scripts\python.exe scripts\check_contract_drift.py
# 期望 exit 0，48 文件一致

.\.venv\Scripts\python.exe scripts\touchstone.py
# 期望 0 命中，exit 0

(Invoke-RestMethod http://127.0.0.1:18085/healthz).ok
# 期望 True
```

### 9.3 本次审计的边界与预算

- 本次没有改业务文件；测试/探针产物只在 `var/audit/`（已忽略）。
- 测试前的 `git status --short` 为空；报告落盘后预期只多一条 `?? docs/reports/bandi-long-audit-2026-11-17.md`，不是业务改动。
- 本会话没有额外付费批处理；OSV/npm 查询免费。全量测试内的 live `dsh` 用例会调用 DeepSeek，但都是短 prompt；未接 DSH 账单读数，按会话体量估算 < 100k tokens，**远低于 500k tokens / 5 USD**，且没有单笔 5 USD 级调用。精确美元数以 DSH 账单为准，本报告不伪造读数。

**最终一句话：契约与主链仍健康，但「全量测试 1 红 + 制度层 3 红 + 飞书一单两账」三项未收口，当前只能判「可运行、不可交付」，先修 P0/P1 再复验。**
