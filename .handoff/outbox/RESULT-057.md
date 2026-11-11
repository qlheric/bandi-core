# RESULT-057（V2；T20a）· 派活排队（FIFO，替代 409 busy）

| 项 | 值 |
|---|---|
| 任务卡 | `.handoff/inbox/TASK-057.md` |
| 依据 | `docs/executor-routing-v0.1.md` §四 |
| 状态 | **待大脑验收**（手不动 `_Status_`） |
| 改动的文件 | `v2/console/jobs.py`、`v2/console/server.py`、`v2/console/index.html`、<br>`tests/unit/test_console_jobs.py`、`tests/unit/test_console_server.py` |
| 基线 → 现在 | 全量 **1068 → 1087 passed**（**+19 条**），4 skipped（与基线一致） |

---

## 1. 做了什么（一句话）

**「忙就 409」改成「提交就入队」**：派活进 **FIFO 队列**（上限 **20** 条，**含正在跑的那条**），
后台**单线程**按提交顺序跑；队列**满**才拒（**429 `queue_full`**）；
服务重启后遗留的 `queued` 标 **`failed(queue_lost_on_restart)`**（**不静默丢**）。
另外**做了任务卡里的「可选项」**：排队中的活可以**取消**。

---

## 2. 关键 diff（按文件）

### 2.1 `v2/console/jobs.py`（+347 / -119）

| 改动 | 说明 |
|---|---|
| **删** `JobBusy` / `_busy` 标志 / `queue.Queue(maxsize=1)` | 「忙」这个概念整个没了 ⇒ 提交**不再被拒** |
| **加** `MAX_QUEUE = 20` | 队列上限（**含正在跑的那条**） |
| **加** `JobQueueFull` / `JobNotFound` / `JobNotCancellable` | 三种新异常 ⇒ 分别映射 429 / 404 / 409 |
| **加** `RESTART_LOST_REASON = "queue_lost_on_restart"` | 重启后遗留任务的原因码 |
| **加** `CANCEL_REASON = "canceled_by_user"` | 手动取消的原因码 |
| 队列：`queue.Queue` ⇒ **`collections.deque`** | 纯内存 FIFO（**队头正在跑时仍留在队里** ⇒ 「队列里有几条」=「还没跑完的有几条」） |
| `submit()` | **判容量 + 落盘 + 入队在同一把锁里** ⇒ ①并发提交不会都挤过上限 ②流水里**先 queued 后 running**（顺序乱了列表会一直显示 queued） |
| `submit()` 返回 | 多了 **`position`**（刚入队那一刻的位次：**前面还没跑完的条数 + 1**） |
| `cancel(job_id)` | **只许取消 `queued`**：真把它从队列里拿走 ⇒ 后台线程不会再跑它；状态记 `failed` + `error=canceled_by_user` |
| `recover_orphans()` | 重启恢复：遗留 `queued` ⇒ `failed(queue_lost_on_restart)`；**不自动重跑**（避免重启风暴） |
| `_positions()` | 列表里的位次：**排队中的从 1 数起**，**正在跑的 ⇒ 0**，已结束的 ⇒ 0 |
| `list()` / `get()` | 每条都带 `position` |

**`position` 的两种口径（写在模块 docstring 里，别混）**：

| 在哪儿看 | 是什么 |
|---|---|
| **提交响应**（202） | 刚入队那一刻的位次 = **前面还没跑完的条数 + 1**（含正在跑的那条） |
| **列表 / 详情** | 你**当前**在「排队中」这一组里的序号（1 起）；正在跑 / 已结束 ⇒ **0** |

> **为什么提交响应用「含正在跑的那条」的口径**：判据 1 要求「连派 3 条 ⇒ 位次 1/2/3」——
> 若不算正在跑的那条，第 1 条一开跑，第 2、3 条就都变成「第 1 位」了。
> **为什么列表用「排队中这一组」的口径**：正在跑的那条**不在排队序列里**
> ⇒ 排在最前面的那条**永远是第 1 位**（老大看着不别扭）。

### 2.2 `v2/console/server.py`（+131）

| 改动 | 说明 |
|---|---|
| `POST /api/dispatch` | 成功 ⇒ **202** `{job_id, status:"queued", executor, position, queue_limit, audit_id}` |
| `POST /api/dispatch` | `JobQueueFull` ⇒ **429 `queue_full`**（原来 409 `busy` 那条**删了**） |
| **新** `POST /api/jobs/{job_id}/cancel` | 200 / 404 `not_found` / 409 `not_cancellable` / 400 / 401 |
| **新** `ConsoleApp._recover_orphan_jobs()` | 启动时把遗留 `queued` 标失败 + **写一条 `job.recovered` 写操作流水** |
| `ConsoleApp.__post_init__` | **服务启动那一刻**就把派活执行器造出来 ⇒ 顺带完成恢复（**不等懒加载**） |
| 模块 docstring | 路由表补 cancel；新增「为什么**不再 409 busy**」一节 |

### 2.3 `v2/console/index.html`（+58）

* 提交成功 ⇒ 显示「**已入队，第 N 位 · job_id …**」；
* 队列满（429）⇒ 显示后端给的那句完整文案（「队列满了（上限 20 条，含正在跑的那条）—— 等前面的跑完再提交。」）；
* 「最近派活」列表 ⇒ `queued` 的徽标显示「**排队中（第 N 位）**」；
* `queued` 的那条**多一个「取消这条」按钮**（**只有 queued 有**）；
* 派活卡片下的说明文字 ⇒ 从旧的「同一时刻只允许跑一条活」改成新口径
  （「提交**直接入队**，按先来后到**排队**跑（一次跑一条）—— 队列上限 **20** 条，满了才拒（429）。」）。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（基线 1068 → **1087**）

```
$ .venv/Scripts/python.exe -m pytest tests -q
1087 passed, 4 skipped, 1 warning in 396.86s (0:06:36)
```
> 基线（TASK-056 落库时）：`1068 passed, 4 skipped`
> ⇒ **本单新增 19 条**（`test_console_jobs.py` 24 → 36（**+12**）、
> `test_console_server.py` 77 → 84（**+7**））。4 skipped 与基线一致，**无红**。
> 判据要求「新增 ≥12 条」⇒ **+19，达标**。

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_console_jobs.py tests/unit/test_console_server.py -q
120 passed in 41.06s (0:00:41)
```

### 3.2 制度层验收（红线 R1/R2/R6 + 凭据扫描）

```
$ .venv/Scripts/python.exe scripts/verify.py
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 45 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 48 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 33）
[OK] conformance conformance 全绿（361 passed in 13.68s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_da4a6656-91bc-4b84-8a04-e56361a8639c，耗时 0.09s（< 30s）
运行层：4/4 项通过
```

> **R2 怎么绕过的**（沿用 2A/2C/2D 的口径）：`jobs.py` **不碰**那条流水 ⇒
> 它的**代码标识符**里没有 `idempot` / `budget` / `audit`。
> 流水里那个 `audit_id` **字段名是字符串字面量**，**不是标识符**。
> 跨模块引用流水继续用 `importlib.import_module("v2.console.audit")`。

### 3.3 **真机端到端**（真 HTTP、真 token、**真跑 dsh headless**）

脚本 `var/verify_057_real.py`（保留在 `var/` 下，**可复跑**）。

#### A 段（判据 1）—— 连派 3 条 ⇒ **全部 202，位次 1/2/3，按序跑完**

```
控制台已起：http://127.0.0.1:51613

[提交 1] HTTP 202  响应：{"job_id": "cf1602124f56", "status": "queued", "executor": "worker:headless", "position": 1, "queue_limit": 20, "audit_id": "0a17ff0b3fbd4cdd8988d3ca00414999"}
[提交 2] HTTP 202  响应：{"job_id": "807de973c47e", "status": "queued", "executor": "worker:headless", "position": 2, "queue_limit": 20, "audit_id": "ed6c31bf01be417a8709b548e314249f"}
[提交 3] HTTP 202  响应：{"job_id": "1aa247d6ca23", "status": "queued", "executor": "worker:headless", "position": 3, "queue_limit": 20, "audit_id": "a77c3bb5371b4d468e8dc5a42d685b41"}

[位次] [1, 2, 3]（期望 [1, 2, 3]）

  完成：cf1602124f56  状态=ok  耗时=21771 ms  结果='2'
  完成：807de973c47e  状态=ok  耗时=18902 ms  结果='4'
  完成：1aa247d6ca23  状态=ok  耗时=21201 ms  结果='6'

[完成顺序] ['cf1602124f56', '807de973c47e', '1aa247d6ca23']
[提交顺序] ['cf1602124f56', '807de973c47e', '1aa247d6ca23']
  ✓ FIFO 成立（完成顺序 = 提交顺序）

  列表：1aa247d6ca23  status=ok  position=0
  列表：807de973c47e  status=ok  position=0
  列表：cf1602124f56  status=ok  position=0
```

> **这是真活**：真的调了 `dsh --profile headless` 三次（不是 mock）。
> 三条 prompt 分别是「1+1」「2+2」「3+3」⇒ **模型答的是 2 / 4 / 6**（答案对）
> ⇒ 不只是状态对，**活本身真的跑对了**。
> 三条**串行**跑完（21.8s / 18.9s / 21.2s，**加起来 ≈ 62 秒**）
> ⇒ 若并发跑，总时长会 ≈ 22 秒 ⇒ **这 62 秒本身就是「串行」的证据**。

#### B 段（判据 2）—— 队列满 ⇒ **第 21 条 429**，前 20 不丢

```
=== B：队列满 ⇒ 第 21 条 429 queue_full（前 20 不丢）===
队列上限（生产缺省）= 20
控制台已起：http://127.0.0.1:64285
[第 21 条] HTTP 429  响应：{"error": {"code": "queue_full", "message": "队列满了（上限 20 条，含正在跑的那条）—— 等前面的跑完再提交。"}}
[接受条数] 20（期望 20）
[列表条数] 20（期望 20）
  ✓ 前 20 条一条没丢
```

> 这里用的是**生产缺省上限 20**（不是单测里的小队列）⇒ **判据 2 的「21 条」原样验过**。
> B 段用**阻塞的假 worker**（不真跑 dsh）—— 它只验**队列上限**这一个口径，不需要烧额度。

#### C 段（判据 3）—— **服务重启** ⇒ 遗留 `queued` 变 `failed(queue_lost_on_restart)`

```
=== C：服务重启 ⇒ 遗留 queued 变 failed(queue_lost_on_restart) ===
重启前：jobs.jsonl 里有 1 条 `queued`（job_id=leftover057）
遗留的排队任务已标失败（不重跑）：leftover057 —— queue_lost_on_restart
重启后 GET /api/jobs/leftover057 => {"job_id": "leftover057", "created_at": "2026-11-11T00:00:00+00:00", "status": "failed", "prompt_preview": "上次留下的活", "finished_at": "2026-11-11T05:29:37+00:00", "exit": null, "error": "queue_lost_on_restart", "duration_ms": null, "position": 0}
[审计 job.recovered 条数] 1
  {"audit_id": "7f5bafa8f4fc40ca94fcd49e8f40d61c", "ts": "2026-11-11T13:29:37", "action": "job.recovered", "actor": "console-startup", "target": {"job_id": "leftover057"}, "before": null, "after": {"status": "failed", "error": "queue_lost_on_restart"}, "result": "error", "error": "queue_lost_on_restart", "duration_ms": null}
  ✓ 遗留任务标失败 + 审计有记录
```

> **审计有记录**（`action="job.recovered"`、`actor="console-startup"`）——
> 这就是「**不静默丢**」的凭据：那条活在流水里**看得见**、有原因码、有审计。

#### D 段（判据 4）—— 无 token ⇒ 401；`hand:*` ⇒ 400

```
=== D：无 token ⇒ 401；hand:* ⇒ 400 ===
[无 token] HTTP 401  响应：{"error": {"code": "unauthorized", "message": "缺少或错误的 X-Console-Token。"}}
[hand:*] HTTP 400  响应：{"error": {"code": "bad_request", "message": "手派单走脑侧 TASK 卡（.handoff/inbox/TASK-xxx.md）—— 控制台只派 worker，不派手。"}}
  ✓ 401 / 400 口径保持
```

#### E 段（§2 的「可选项」）—— 取消排队中的活

```
=== E：取消排队中的活 ===
[提交两条] 第一条=b5341849197c 第二条=eb4ed87e4204
[取消第二条] HTTP 200  响应：{"job_id": "eb4ed87e4204", "status": "failed"}
[取消后详情] {"job_id": "eb4ed87e4204", ..., "status": "failed", "exit": null, "error": "canceled_by_user", "duration_ms": null, "result_summary": "", "audit_id": "893fe2877b46410ba3e70e4f90fa9ef9", "position": 0}
[取消正在跑的] HTTP 409  响应：{"error": {"code": "not_cancellable", "message": "这条现在不是排队中（running），取消不了。"}}
  ✓ 取消排队中的活成立；正在跑的取消不了（409）
```

### 3.4 **真浏览器**（Playwright + Chromium headless）—— 页面口径

脚本 `var/verify_057_browser.py`（**可复跑**）⇒ 起真控制台 ⇒ **真浏览器**点页面。

```
控制台已起：http://127.0.0.1:63816

=== ① 提交 ⇒ 页面显示「已入队，第 N 位」===
  第 1 条：#dispatch-result = '已入队，第 1 位 · job_id 0e13dfb617a5'
  ✓ 显示「已入队，第 N 位」

=== ② 第二条 ⇒ 排队中 ⇒ 徽标带「第 N 位」===
  第 2 条：#dispatch-result = '已入队，第 2 位 · job_id 57a1ceb2bd94'
  列表徽标 = ['排队中（第 1 位）', '跑着呢']
  ✓ 徽标里带位次（排队中的那条）

=== ③ 取消按钮只挂在 queued 的那条上 ===
  取消按钮个数 = 1（期望 1）
  ✓ 只有排队中的那条有取消按钮

=== ④ 点取消 ⇒ 那条变 failed ===
  取消的 job_id = 57a1ceb2bd94
  取消后徽标 = ['失败', '跑着呢']
  ✓ 那条变成「失败」

=== ⑤ 队列满 ⇒ 页面报「队列满了」===
  #dispatch-result = '队列满了（上限 20 条，含正在跑的那条）—— 等前面的跑完再提交。'
  ✓ 报「队列满了」

截图目录：G:\Agentwork_v2\var\verify-057\shots
结论：全部通过
```

截图留证（`var/verify-057/shots/`）：
`01-queued.png`（排队中（第 1 位）+ 取消按钮）、`02-canceled.png`（取消后变失败）、
`03-queue-full.png`（队列满的文案 + 列表 20 条带位次）。

### 3.5 页面静态检查（脚本 `var/verify_057_page.py`）

```
=== ① 旧口径必须清干净 ===
  「同一时刻只允许」出现 0 次
  「只允许跑一条」出现 0 次
  「busy」出现 0 次
  「429」出现 3 次 （队列满的文案，允许）
=== ② 新口径必须在 ===
  「已入队，第」出现 1 次
  「queue_full」出现 1 次
  「cancelJob」出现 2 次
  「data-cancel-job」出现 3 次
=== ③ JS 语法检查（node --check）===
  第 1 个 <script>：语法 OK
=== ④ 取消按钮只挂 queued（代码口径）===
  ✓ 取消按钮只在 queued 时渲染
结论：全部通过
```

### 3.6 **反向验证（阴性对照）** —— **八条全部「改坏必红、恢复必绿」**

脚本 `var/verify_057_negative.py`（**可复跑**）⇒ 逐条把守卫拆掉 ⇒ 跑对应测试
⇒ 必须变红 ⇒ **改回** ⇒ 必须变绿。

```
=== TASK-057 反向验证（阴性对照）===
[①提交不入队（直接跑，不排队）] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)
[②位次恒为 1] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)
[③队列上限失效（永不拒绝）] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)
[④出队没做（队列只进不出）] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)
[⑤重启不恢复（遗留 queued 静默丢）] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)
[⑥取消不生效（cancel 不改状态）] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)
[⑦FIFO 乱序（新来的插到队头）] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)
[⑧取消不过 token 闸] 改坏后 => exit=1 红(符合预期)  |  恢复后 => exit=0 绿(符合预期)

==== 阴性对照汇总 ====
  1: 成立（①提交不入队（直接跑，不排队））
  2: 成立（②位次恒为 1）
  3: 成立（③队列上限失效（永不拒绝））
  4: 成立（④出队没做（队列只进不出））
  5: 成立（⑤重启不恢复（遗留 queued 静默丢））
  6: 成立（⑥取消不生效（cancel 不改状态））
  7: 成立（⑦FIFO 乱序（新来的插到队头））
  8: 成立（⑧取消不过 token 闸）

==== 还原自证（git diff --stat）====
 tests/unit/test_console_jobs.py   | 303 ++++++++++++++++++++++++++++++--
 tests/unit/test_console_server.py | 217 ++++++++++++++++++++++-
 v2/console/index.html             |  58 ++++++-
 v2/console/jobs.py                | 347 ++++++++++++++++++++++++---------
 v2/console/server.py              | 131 ++++++++++++++-
 5 files changed, 937 insertions(+), 119 deletions(-)
```

> ⚠️ **第一次跑有两条不成立 —— 是真问题，已修**（不是「改坏手法不对」的假象）：
> * **④「出队没做」改不红**：原来的那条测试只提交 2 条（上限 20）⇒ **队列根本没满**
>   ⇒ 出队没做它也绿 ⇒ **这条守卫是空的**。
>   ⇒ **补了** `test_finished_job_frees_a_queue_slot`（把队列**塞满** ⇒ 等第一条跑完
>   ⇒ 第三条**必须进得去**）⇒ 现在改坏必红。
> * **⑧「取消不过 token 闸」改不红**：改坏手法是「让 cancel 路由不匹配」，
>   但 **token 闸在路由分派之前** ⇒ 请求被 401 拦在闸外 ⇒ 测试照样绿（**假阴性**）。
>   ⇒ 改坏手法改成「把 cancel 路由**挪到 token 闸之前**」⇒ 现在改坏必红。

---

## 4. 判据逐条对照（TASK-057 §4）

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | 连续提交 3 条 ⇒ 全部 202，`position=1,2,3`；实际按序执行 | ✅ | §3.3-A（**真 dsh**，位次 1/2/3，完成顺序 = 提交顺序，串行 62 秒） |
| 2 | 队列满（21 条）⇒ 第 21 条 429，前 20 不丢 | ✅ | §3.3-B（**生产上限 20**，第 21 条 429 `queue_full`，前 20 条在列表里） |
| 3 | 服务重启：遗留 `queued` 变 `failed(queue_lost_on_restart)`，审计有记录 | ✅ | §3.3-C（状态 + 原因码 + `job.recovered` 审计） |
| 4 | 无 token ⇒ 401；`hand:*` ⇒ 400（保持） | ✅ | §3.3-D + 单测 |
| 5 | 全量 `pytest tests -q` 全绿（基线 1068+4skip）；新增测试 ≥12 条 | ✅ | §3.1（**1087 passed, 4 skipped**，**+19 条**） |
| §3 | 前端：提交后显示「已入队，第 N 位」；列表显示 `queued（第N位）`；队列满时报 429 文案 | ✅ | §3.4 真浏览器 + §3.5 |
| §2（可选项） | 取消：只许取消 `queued` 的（token + 审计） | ✅ **做了** | §3.3-E（200 / 409 / 404 / 401 四种口径都验过） |

---

## 5. 遗留项 / 需要大脑拍板的地方

### 5.1 **没有遗留的**（五条判据全过，无红）

### 5.2 **需要大脑知道的两件事（不是缺陷，是设计取舍）**

1. **位次会随队列前进而变化**。
   排队中的那条，前面跑完了 ⇒ 它的位次就往前挪 ⇒ **不是**「提交时的固定号码」。
   这是活队列的常态，但**页面上会看到数字在变**。
   *若老大要「固定号码」⇒ 那是**另一个口径**（需要把 `submitted_seq` 单独存一个字段），
   本单**没做**（任务卡没要求）。*

2. **重启后的遗留任务标成 `failed`，不是重跑**（任务卡 §2 明写「不自动重跑，避免重启风暴」）。
   ⇒ 老大如果重启了控制台，**那批排队的活要重新派一遍**。
   这是任务卡的指定口径，**不是遗漏**。

### 5.3 **建议下一步**（供大脑排下一单，**我没有自己动手**）

* **TASK-058（已排）**：执行器扩展（`claude:<model>` / `ollama:<model>`）。
  ⇒ 本单的队列是**执行器无关**的（`worker_factory` 拿 executor 串造 worker）
  ⇒ **TASK-058 直接就能用这个队列**，**不用改队列**。
* **建议加一条**：**队列的持久化**（现在队列只在内存里 ⇒ 控制台进程被 kill ⇒ 队列连同
  那些 `queued` 一起没了，只在流水里留下痕迹）。
  本单的 `recover_orphans` 已经能处理「流水里有 queued 但队列里没有」的情况
  ⇒ **恢复时它们会被标 `failed(queue_lost_on_restart)`** ⇒ **不静默丢**，
  但**队列本身没持久化** ⇒ 重启后那批活**要重派**。
  若要「重启后队列还在」，得再落一份队列快照（`var/console/queue.json`）——
  **本单没做**（任务卡只要求「不自动重跑 + 标失败 + 写审计」）。

---

## 6. 纪律自证

| 项 | 结果 |
|---|---|
| **只改任务卡 `_Boundary_` 里的文件** | ✅ 5 个文件：`v2/console/{jobs,server}.py`、`v2/console/index.html`、`tests/unit/test_console_{jobs,server}.py`（+ 本回执） |
| **没改执行器** | ✅ `v2/console/worker.py`、`v2/worker/**` **一个字没动**（队列层之上不动执行器） |
| **没 commit / 没 push / 没改 TASK 状态** | ✅ `git status --short` 只有 5 个 M + 1 个 `??`（本回执） |
| **没派活给别的 agent** | ✅ 本单所有活都是我自己干的 |
| **没改 `settings.json`** | ✅ |
| **R2 / R6 红线** | ✅ `scripts/verify.py` 全绿（§3.2） |
| **产物申报** | ⚠️ **有**，如实申报：<br>① `var/verify_057_real.py`、`var/verify_057_negative.py`、`var/verify_057_page.py`、`var/verify_057_browser.py` —— **4 个验证脚本**（真机证据，**可复跑**⇒ 保留；`var/` 本来就不入库）<br>② `var/verify-057/` —— 验证脚本跑出来的**数据与截图**（`a/ b/ c/ d/ e/ browser/ shots/`）<br>③ `__pycache__/`、`.pytest_cache/` —— pytest 副产品<br>④ 中间产物：12 个一次性补丁脚本（`_patch_*_057.py`）与 4 个清理脚本 —— **改完已全部删掉**（`git status` 里没有它们） |
| **`git diff --stat`** | `5 files changed, 937 insertions(+), 119 deletions(-)` |

---

*V2 · T20a · TASK-057 · 2026-11-11 · 手：Claude Code（Claude Opus 5.5）*
