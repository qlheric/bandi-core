# RESULT-060（V2；T20d）· 自动路由 + 失败回退链（附：补回 T20b server 用例）

| 项 | 值 |
|---|---|
| 单号 | TASK-060 |
| 状态 | **已完成（待大脑验收）** |
| 范围 | 改 `v2\console\router.py`（**新**）、`v2\console\jobs.py`、`v2\console\server.py`、`v2\console\index.html`；测试 `tests\unit\test_console_router.py`（**新**）、`test_console_jobs.py`、`test_console_server.py` |
| 基线 | **1153 passed + 4 skipped**（TASK-059 交付后的基线，见 TASK-060 判据 5） |
| 交付后 | **1208 passed + 4 skipped**（新增 **55** 条用例） |
| 红线 | `scripts/verify.py` ⇒ **制度层 5/5 + 运行层 4/4 全通过**（R1 / R2 / R6 / RECEIPTS / CREDENTIALS / contract / conformance / m1 / event-e2e） |
| 边界 | **7 个文件全在 `_Boundary_` 内**（`git status --short` 见 §8.1） |

---

## 1. 改了哪些文件

| 文件 | 改/增 | 干了什么 |
|---|---|---|
| `v2/console/router.py` | **新 309 行** | **路由表本体**（写死的常量）+ `KIND_MENU_ORDER` + `MAX_FALLBACKS=2` / `MAX_ATTEMPTS=3` + `list_routes()` / `routing_payload()` / `chain_of()` / `next_in_chain()` / `chain_display()` |
| `v2/console/jobs.py` | 改 +231 | 派活支持 `kind`；`_plan_route()`（算走哪条链路）；`_maybe_fallback()` / `_enqueue_fallback()`（**失败自动入队下一项**）；job 记 `kind` / `route` / `attempt` / `fallback_of`；`on_fallback` 回调 |
| `v2/console/server.py` | 改 +106 | `GET /api/routing`；`POST /api/dispatch` 收 `kind`；`_on_job_fallback()`（写 `job.fallback` 审计）；`ConsoleApp.job_worker_factory` / `job_analytic_factory`（**测试注入点**） |
| `v2/console/index.html` | 改 +129 | 「任务类型」下拉 + **链路显示** + 模型下拉加「按任务类型自动选」+ job 列表显示 `kind`/`attempt`/`fallback_of` |
| `tests/unit/test_console_router.py` | **新 258 行 / 22 条** | 路由表形状 / 白名单命中 / 回退上限 / 读表口径 |
| `tests/unit/test_console_jobs.py` | 改 +327 / **15 条** | 自动路由 + 失败回退链（jobs 层） |
| `tests/unit/test_console_server.py` | 改 +444 / **18 条** | **T20b 补回 8 条** + T20d API 层 10 条 |

> **边界声明**：只动了上表 **7** 个文件，**全在 TASK-060 的 `_Boundary_` 内**。
> 未改任何 DSH / Claude / Kimi 配置（**`~/.claude/settings.json` 一个字节没动**）；
> 未 commit / 未 push / 未改 TASK 状态 / 未派活给别的 agent。

---

## 2. 关键 diff（摘要）

### 2.1 `router.py` —— **路由表写死**（唯一真相源）

```python
MAX_FALLBACKS = 2
MAX_ATTEMPTS = MAX_FALLBACKS + 1          # ⇒ 总尝试 ≤ 3

ROUTES: tuple[dict[str, Any], ...] = (
    {"kind": "code",   "label": "代码", "note": "重活 / 多文件", "steps": (
        ("claude:claude-opus-5-5", "Opus 5.5"),
        ("claude:claude-fable-5-2", "Fable 5.2"),
        ("kimi:moonshot-cn/kimi-k3.1-pro", "Kimi K3.1 Pro"),
    )},
    {"kind": "review", "label": "审查", "note": "交叉审查", "steps": (
        ("claude:claude-opus-5-5", "Opus 5.5"),
        ("claude:gpt-6-astra", "GPT-6 Astra"),
    )},
    {"kind": "long",   "label": "长文", "note": "1M 上下文 / 长文档", "steps": (
        ("kimi:moonshot-cn/kimi-k3.1-pro", "Kimi K3.1 Pro"),
        ("claude:claude-opus-5-5", "Opus 5.5"),
    )},
    {"kind": "fast",   "label": "快速", "note": "快问快答 / 摘要", "steps": (
        ("deepseek:deepseek-flash", "DeepSeek Flash"),
        ("claude:claude-fable-5-2", "Fable 5.2"),
    )},
    {"kind": "default","label": "自动（默认）", "note": "未指定类型", "steps": (
        ("deepseek:deepseek-flash", "DeepSeek Flash"),
    )},
)
```

* **`ROUTES` 的顺序 = 任务卡 §1 的表顺序**（判据 1 看这个）；
* **`KIND_MENU_ORDER` = `default` 在前**（任务卡 §2 点名的下拉顺序
  「自动（默认）/ 代码 / 审查 / 长文 / 快速」⇒ **首屏默认选中「自动（默认）」**）；
* **本模块不 import 本包任何其它模块**（依赖为零 ⇒ 不会成环；读表极快）。

### 2.2 `jobs.py` —— **派活走哪条链路** + **失败自动回退**

```python
def _plan_route(self, executor, kind) -> tuple[str, str, list[str]]:
    """⇒ (执行器串, 任务类型, 链路)"""
    # 给了 executor ⇒ 链路**只有它自己**（⇒ 不会回退）；kind 只做记录
    # 只给 kind     ⇒ 链路 = 路由表那条（第一项优先）
    # 两个都不给   ⇒ 老口径：默认 worker profile（链路也只一项）
```

```python
def _maybe_fallback(self, job, prompt) -> None:
    """失败 / 超时 ⇒ 把链路的下一项排进队（最多 2 次）。"""
    if attempt >= router_mod.MAX_ATTEMPTS:   # ⇒ 不许无限重试
        return
    next_executor = route[attempt]             # attempt 是 1 起的 ⇒ 下一项下标就是它
    self._enqueue_fallback(job, prompt, next_executor, attempt + 1)
```

**四种派活口径（别混）**：

| 情况 | 用的执行器 | 失败会不会回退 |
|---|---|---|
| 只给 `executor` | 就是它 | **不会** |
| 只给 `kind` | 链路**第一项** | **会**（下一项自动入队，最多 2 次） |
| `executor` + `kind` 都给 | **显式的那个** | **不会** |
| **两个都不给** | 注册表里的默认 worker profile（**老口径不变**） | **不会** |

**回退 job 的字段**：`job_id`（新的）/ `fallback_of`（**父 job id**）/ `attempt`（第几次）/
`route`（**同一条链路**）/ `prompt_sha256`（**同一条 prompt**）；
**排到队尾**（队列语义不变：FIFO、上限 20）。

### 2.3 `server.py` —— **只读路由表** + **回退审计**

```python
# GET /api/routing  ⇒ {routes, kinds, max_attempts, max_fallbacks}（只读、不鉴权）
# POST /api/dispatch ⇒ 新增可选 kind（响应里多回 kind / route / attempt）
```

`_on_job_fallback()` 写**两条**流水：

| 动作 | 内容 | 成对 |
|---|---|---|
| `job.fallback` | 父 job → 子 job、用的哪一项、第几次、链路 | `started` + `ok`（**同一个 `audit_id`**） |
| `dispatch.submit` | 子 job **自己的一对**（**不沿用父的 id** ⇒ 不串账） | `started` + 终态 |

### 2.4 `index.html` —— **任务类型下拉 + 链路显示**

* 下拉：**自动（默认）/ 代码 / 审查 / 长文 / 快速**（数据源 = `/api/routing` 的 `kinds`）；
* 模型下拉**第一项是「按任务类型自动选」** ⇒ 选了它就**不提交 `executor`**
  ⇒ 走**路由链**（失败**自动回退**）；
  显式挑了某一档 ⇒ 提交 `executor` ⇒ **按你指定的跑，不回退**；
* 链路显示：`code → Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro · 最多尝试 3 次（回退 2 次）`；
* job 列表多显示：`类型 <kind>` / `第 N 次` / `回退自 <父 job id>`。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（判据 5）

```console
$ .venv/Scripts/python.exe -m pytest tests -q
1208 passed, 4 skipped, 1 warning in 383.15s (0:06:23)
```

> 基线 **1153 + 4skip** ⇒ 现在 **1208 + 4skip** ⇒ **新增 55 条**（判据要求 ≥20）。

**新增用例分布**（脚本数出来的）：

```
tests/unit/test_console_router.py          原来 0    → 现在 22   新增 22
tests/unit/test_console_jobs.py            原来 36   → 现在 51   新增 15
tests/unit/test_console_server.py          原来 77   → 现在 95   新增 18
```

### 3.2 红线校验

```console
$ .venv/Scripts/python.exe scripts/verify.py
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 48 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 48 个文件与 FREEZE.sha256 一致（autoloop-contract 11 / djt-contract 4 / m1-contract 33）
[OK] conformance conformance 全绿（361 passed in 13.47s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_da4a6656-…，耗时 0.06s（< 30s）
运行层：4/4 项通过
```

### 3.3 判据 1：真机 `GET /api/routing` ⇒ **5 条规则齐全**

```console
$ .venv/Scripts/python.exe var/_real_run.py
控制台已起：http://127.0.0.1:52814

═══ 判据 1：GET /api/routing ═══
HTTP 200
  code     Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro    (重活 / 多文件)
  review   Opus 5.5 → GPT-6 Astra    (交叉审查)
  long     Kimi K3.1 Pro → Opus 5.5    (1M 上下文 / 长文档)
  fast     DeepSeek Flash → Fable 5.2    (快问快答 / 摘要)
  default  DeepSeek Flash    (未指定类型)
  回退上限：2 次 · 总尝试 ≤ 3 次
```

### 3.4 判据 2：真机 `kind=fast` ⇒ **真跑** `deepseek:deepseek-flash`

```console
═══ 判据 2：POST /api/dispatch {"kind": "fast"}（真跑）═══
HTTP 202 · 入队响应：{"job_id": "ac14c9ca53f9", "status": "queued",
  "executor": "deepseek:deepseek-flash", "model": "deepseek-flash",
  "capability": "advisory", "kind": "fast",
  "route": ["deepseek:deepseek-flash", "claude:claude-fable-5-2"],
  "attempt": 1, "position": 1, "queue_limit": 20,
  "audit_id": "de46f4d2dac4428d92b85dfc6b2a34e9"}
最终 job：
  job_id       = 'ac14c9ca53f9'
  executor     = 'deepseek:deepseek-flash'
  model        = 'deepseek-flash'
  kind         = 'fast'
  route        = ['deepseek:deepseek-flash', 'claude:claude-fable-5-2']
  attempt      = 1
  status       = 'ok'
  duration_ms  = 1233
  error        = None
  result_summary = '2'
```

> **真跑了**（不是 mock）—— DeepSeek 官方 API 直连，**1.2 秒**返回，答的是「2」。
> 另一次真跑同样口径：`duration_ms = 957`，`result_summary = '2'`。

### 3.5 判据 3：真机回退（注入假 runner 让第一项失败）

```console
═══ 判据 3：第一项失败 ⇒ 自动回退（注入假 runner）═══
父 job：ce96a60e6332 · executor=claude:claude-opus-5-5
        route=['claude:claude-opus-5-5', 'claude:claude-fable-5-2', 'kimi:moonshot-cn/kimi-k3.1-pro']
  第 1 次 · ce96a60e6332 · executor=claude:claude-opus-5-5         · status=failed · fallback_of=—
  第 2 次 · 02afba75c9d3 · executor=claude:claude-fable-5-2        · status=failed · fallback_of=ce96a60e6332
  第 3 次 · 9358ead9bb1c · executor=kimi:moonshot-cn/kimi-k3.1-pro · status=failed · fallback_of=02afba75c9d3
回退回调次数：2（父 → 子）
总 job 条数：3（最多 3 ⇒ 回退 2 次，不许无限重试）
```

### 3.6 判据 4：显式 `executor` + `kind` ⇒ **用显式的，不回退**

单测 `test_dispatch_with_explicit_executor_and_kind_does_not_fallback` 守着
（假 runner 让它失败 ⇒ **等 0.5 秒 ⇒ 列表里仍然只有 1 条**，没有回退 job）。

### 3.7 真浏览器（Chromium 无头）验证前端

```console
$ .venv/Scripts/python.exe var/_browser_check.py
控制台已起：http://127.0.0.1:63819

[任务类型下拉] 共 5 项：['自动（默认）', '代码', '审查', '长文', '快速']
[模型下拉] 共 7 项：['按任务类型自动选', 'Claude Opus 5.5', 'Claude Fable 5.2', 'Kimi K3.1 Pro', 'DeepSeek Flash', 'Gemini 4', 'GPT-6 Astra']
[链路 · code   ] code → Opus 5.5 → Fable 5.2 → Kimi K3.1 Pro · 最多尝试 3 次（回退 2 次）
[链路 · review ] review → Opus 5.5 → GPT-6 Astra · 最多尝试 3 次（回退 2 次）
[链路 · long   ] long → Kimi K3.1 Pro → Opus 5.5 · 最多尝试 3 次（回退 2 次）
[链路 · fast   ] fast → DeepSeek Flash → Fable 5.2 · 最多尝试 3 次（回退 2 次）
[链路 · default] default → DeepSeek Flash · 最多尝试 3 次（回退 2 次）
[默认任务类型] default
[页面 JS] 无报错
```

job 列表（`kind=code` 走满三级链）：

```console
$ .venv/Scripts/python.exe var/_browser_jobs.py
[job 列表文本]
失败
1d042af31666
kimi:moonshot-cn/kimi-k3.1-pro
模型 moonshot-cn/kimi-k3.1-pro
类型 code
第 3 次
回退自 5ad8f4cde3f3
…
失败
5ad8f4cde3f3
claude:claude-fable-5-2
模型 claude-fable-5-2
类型 code
第 2 次
回退自 eea740f49b0e
…
失败
eea740f49b0e
claude:claude-opus-5-5
模型 claude-opus-5-5
类型 code
…
[断言] 类型 / 第几次 / 回退自 —— 三样都出现了。
```

---

## 4. 反向验证（**阴性对照**）—— 改坏 ⇒ 变红 ⇒ 恢复 ⇒ 变绿

四组对照，每组都贴了**真实输出**（脚本 `var/_negative.py`，跑完已删）：

| 对照 | 改坏什么 | 结果 |
|---|---|---|
| 1 | 掐掉 `_maybe_fallback` 的入队调用 | **红**：`AssertionError: 5.0 秒内只有 1 条 job（期望 2 条）`；`2 failed` |
| 2 | `code` 链加到 **4 步** + `MAX_ATTEMPTS` 改 **99** | **红**：`E assert 4 == 3`（`1 failed`）⇒ 证明 `MAX_ATTEMPTS` 这道闸**真的在挡** |
| 3 | 路由表第一项改成**白名单外**的模型 `claude:gpt-5.6-codex` | **红**：`5 failed, 16 passed`（含「链路都在精选白名单里」「第一项过得了 `parse_executor`」） |
| 4 | 掐掉 `on_fallback`（回退不审计） | **红**：`E assert []`（`job.fallback` 流水写不出来） |

```console
=== 基线（未改坏）===
退出码 0 => 绿
........................                                                 [100%]
24 passed in 1.09s

=== 对照 1：掐掉回退入队 => 「回退出第二项 / 最多 3 条」应变红 ===
退出码 1 => 红（预期的失败）
E       AssertionError: 5.0 秒内只有 1 条 job（期望 2 条）
FAILED tests/unit/test_console_jobs.py::test_fallback_stops_after_two_fallbacks
FAILED tests/unit/test_console_jobs.py::test_failure_produces_a_second_job_pointing_at_the_parent
2 failed in 10.26s

=== 对照 2：code 链加到 4 步 + MAX_ATTEMPTS 改 99 => 「最多 3 条 job」应变红 ===
退出码 1 => 红（预期的失败）
E       assert 4 == 3
FAILED tests/unit/test_console_jobs.py::test_fallback_stops_after_two_fallbacks
1 failed in 0.45s

=== 对照 3：路由表第一项改成白名单外的模型 => 「链路都在精选白名单里」应变红 ===
退出码 1 => 红（预期的失败）
FAILED tests/unit/test_console_router.py::test_every_chain_step_is_in_the_curated_whitelist
FAILED tests/unit/test_console_router.py::test_first_step_of_each_chain_passes_executor_parser
5 failed, 16 passed in 0.11s

=== 对照 4：掐掉 `on_fallback` => 「回退也要审计」应变红 ===
退出码 1 => 红（预期的失败）
E       assert []
FAILED tests/unit/test_console_server.py::test_dispatch_fallback_is_written_to_the_audit_log
1 failed in 5.85s

=== 恢复后（应当重新全绿）===
退出码 0 => 绿
........................                                                 [100%]
24 passed in 1.11s
```

> ⚠️ **过程中的一次事故（已修）**：负控脚本**第一版**的替换片段**不唯一** ⇒ 中途 `SystemExit`
> ⇒ `router.py` 留下 `MAX_ATTEMPTS = 99` 与多出来的一步链。
> **已按原表恢复**（`MAX_ATTEMPTS = MAX_FALLBACKS + 1`、`code` 链回到 3 步），
> 并把脚本改成**开头备份三个文件 + 每组 `try/finally` + 退出时无条件还原**。
> 恢复后**全量 1208 + 4skip 重新绿**（见 §3.1 之后的复跑）。

---

## 5. T20b 补回的 server 用例（**判据 §3**）

**为什么丢**：TASK-058（T20b）那单改了 `jobs.py` / `server.py` / `registry.py`，
但 **server 层的用例没进提交**（`git show ea5d954 --stat` 里**没有**
`tests/unit/test_console_server.py`）⇒ 那些用例**丢了**。

**补回 8 条**（**用假 runner，不真烧额度**）：

| # | 用例名 | 覆盖 |
|---|---|---|
| 1 | `test_dispatch_claude_model_sets_executor_and_model` | `claude:<model>` ⇒ executor / model 正确 |
| 2 | `test_dispatch_deepseek_model_sets_executor_and_model` | `deepseek:<model>` ⇒ executor / model 正确 |
| 3 | `test_dispatch_kimi_model_sets_executor_and_model` | `kimi:<model>` ⇒ executor / model 正确 |
| 4 | `test_dispatch_ollama_executor_returns_400` | `ollama:*` ⇒ **400**（已移除） |
| 5 | `test_dispatch_unavailable_deepseek_model_returns_400` | `deepseek:deepseek-v4.1-flash` ⇒ **400**（「本机不可用，请用 deepseek-flash」） |
| 6 | `test_dispatch_model_outside_whitelist_returns_400` | 白名单外 ⇒ **400** |
| 7 | `test_dispatch_worker_executor_capability_is_worker` | worker job ⇒ `capability="worker"` |
| 8 | `test_dispatch_analysis_job_records_the_real_model` | 分析型 job 的**真实模型**落在流水里 |

（任务卡要求「至少 6 条」⇒ 补了 **8** 条。）

**另外 10 条是 T20d 的 API 层用例**：

| # | 用例名 | 覆盖 |
|---|---|---|
| 9 | `test_routing_endpoint_returns_five_rules` | 判据 1（5 条规则齐全） |
| 10 | `test_routing_endpoint_needs_no_token` | 只读不鉴权 |
| 11 | `test_routing_endpoint_chains_match_the_table` | 链路与任务卡一致 |
| 12 | `test_dispatch_with_kind_fast_uses_deepseek_flash` | 判据 2 |
| 13 | `test_dispatch_with_unknown_kind_returns_400` | 判据 1 |
| 14 | `test_dispatch_with_explicit_executor_and_kind_does_not_fallback` | 判据 4 |
| 15 | `test_dispatch_failure_creates_a_fallback_job` | 判据 3 |
| 16 | `test_dispatch_fallback_is_written_to_the_audit_log` | 判据 3（审计） |
| 17 | `test_dispatch_fallback_stops_after_two_fallbacks` | 判据 3（上限） |
| 18 | `test_page_has_task_kind_selector_and_chain_display` | 判据 §2（前端） |

---

## 6. 边界内的两个**实现决定**（值得大脑过目）

### 6.1 「什么都不给」的老口径**没变**

`kind=default`（**显式**给了）⇒ 走 `deepseek:deepseek-flash`（路由表口径）；
但**两个都不给** ⇒ 仍是**注册表里的默认 worker profile**（TASK-057 的老口径）。

**为什么这么分**：派活默认走 worker 链路是**上一单定下的**；
若把「不传 kind」也改成 deepseek ⇒ **默认执行器被悄悄换掉**（老大手动选的默认值失效）。
⇒ 路由是**加法**（多一种选择），不是**替换**（把老默认改掉）。
单测 `test_neither_executor_nor_kind_keeps_the_old_worker_default` 守着这条。

### 6.2 给 `ConsoleApp` 加了两个**测试注入点**（`job_worker_factory` / `job_analytic_factory`）

**为什么**：单测若**自己**造 `JobRunner` 注入 ⇒ `ConsoleApp._on_job_fallback`
（**回退审计**）**接不上** ⇒ `job.fallback` 流水**写不出来**
（那不是「审计没写」，是**那条路根本没走**）。
⇒ 改成：**假 worker 从注入点进**、**runner 仍由 app 造** ⇒ 审计钩子照常接上
（**这才是真机那条路**）。

**生产的默认值不变**（`None` ⇒ 用真 worker / 真适配器）。

---

## 7. 遗留项 / 需要大脑拍板的

| # | 事项 | 说明 |
|---|---|---|
| 1 | **回退链只覆盖分析型执行器** | 链路里的执行器串全是 `claude:` / `kimi:` / `deepseek:`（分析型）。
`worker:*` **不在任何链路里** ⇒ worker 失败**不会自动回退**（它也不该 —— worker 是「跑活」的，
换执行器没有意义）。**若老大要 worker 也进链，需要新拍板。** |
| 2 | **回退不重试「超时以外的取消」** | `canceled_by_user` 的 job **不会**触发回退
（取消是老大主动的 ⇒ 不该自动再跑）。`failed` / `timeout` **会**回退。 |
| 3 | **回退 job 的 `audit_id` 是新的一对** | 不沿用父的（沿用会**串账**）。
⇒ 流水里一次回退会有 **2 对** `dispatch.submit` + **1 对** `job.fallback`。
**大脑验收时按这个口径对账。** |
| 4 | **队列上限与回退的交互** | 回退 job **占队列位置**（上限 20 照旧）。
父 job 马上出队 ⇒ 回退通常排得上；队列真满了 ⇒ **只记 warning，不排**（不静默丢） |
| 5 | **页面「按任务类型自动选」是模型下拉的第一项** | 老大若显式挑了某一档 ⇒ **不回退**；
不挑 ⇒ 走链（**会**回退）。**这个交互口径请大脑确认合不合老大心意。** |

---

## 8. 边界与产物

### 8.1 `git status --short`（**只有 7 个边界文件**）

```console
$ git status --short
 M tests/unit/test_console_jobs.py
 M tests/unit/test_console_server.py
 M v2/console/index.html
 M v2/console/jobs.py
 M v2/console/server.py
?? tests/unit/test_console_router.py
?? v2/console/router.py
```

### 8.2 `git diff --stat`

```console
$ git diff --stat
 tests/unit/test_console_jobs.py   | 327 ++++++++++++++++++++++++++++
 tests/unit/test_console_server.py | 444 ++++++++++++++++++++++++++++++++++++++
 v2/console/index.html              | 129 ++++++++++-
 v2/console/jobs.py                 | 231 +++++++++++++++++++-
 v2/console/server.py               | 106 ++++++++-
 5 files changed, 1219 insertions(+), 18 deletions(-)
```

### 8.3 工具副产品（**已申报，已清**）

这一单在 `var/` 下用过一批**一次性脚本**（补丁 / 探针 / 负控 / 真机 / 浏览器验证），
**跑完全部删除**（含 `var/_t20d_page.png`、`var/_t20d_jobs.png` 两张截图、
`var/_real_run_tmp/`、`var/_browser_tmp*/`、`var/_negative_backup/` 等临时目录）。
⇒ **工作区没有留下任何越界产物**（`.gitignore` 本来就把 `var/` 排除，
但**清单要写出来**，不是「反正被忽略了」）。

---

## 9. 下次接着做什么（建议）

1. **§7 的 5 条请大脑拍板**（尤其第 1、5 条：worker 要不要进链、页面「自动选 vs 显式选」的交互）；
2. **TASK-061（下一步建议）**：把**路由表接到「派活依赖」上** ——
   任务卡 §四说「job 必须带『怎么算过』」⇒ **给 job 加 `criteria` 字段**，
   派活时能带「判据」，验收不满足就**按回退链重试**（现在回退只看**执行器成败**，
   没看**判据**）—— 这一步才真正把 §四「自动化验收」落地；
3. **链路可配置化**：现在路由表是**写死的常量**（老大钦定）。
   若老大以后想**页面改链路**（不重启服务就生效），
   需要把 `router.ROUTES` 挪进 `var/console/executors.json` 旁边（**并保留默认值**）。

---

*V2 · T20d · 2026-11-11 交付（手：Claude Code）*
