# RESULT-027　对应 TASK-027（T11e-2：执行链接 M1 结案端点 worker 前后 start/finish）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-06 |
| 结论 | **完成**（判据 1/2/3 全过：**504 全绿**（484 基线 + 20 新增）；**真机探针全绿**；契约零改动） |
| 依赖 | M1 `TASK-026`（`e01c446`）：`POST /runs/{id}/start`、`/finish`（198 测试；脑侧真机探针已过） |

---

## 1. 改了哪些文件

| 文件 | 改了什么 | +/− |
|---|---|---|
| `v2/bridge/client.py` | ① 新增 `start_execution(run_id)`（`POST /runs/{id}/start`）；② 新增 `finish_execution(run_id, *, status, reason, detail=None, usage=None)`（`POST /runs/{id}/finish`）；③ `M1ClientError` 加 `error_code`（从响应体解 M1 业务码）与 `http_status` 别名；④ `_request` 把 M1 的 `error.code` 一起带出来；⑤ 新增 `FINISH_STATUSES` / `MAX_DETAIL_CHARS` 与本地先校（`ValueError` 与 `M1ClientError` 分工不变） | +174 / -3 |
| `v2/chain.py` | ① `_run_dispatch_core`：worker **之前** `start_execution`、**之后** `finish_execution`；② `_finish_plan`（worker 自述 ⇒ `(status, reason)` 三档映射）；③ `_m1_detail`（截 500 字）/ `_m1_usage`（改名成 M1 四维口径）；④ `_start_execution` / `_finish_execution`（**失败不抛**，记 `logger.warning`）；⑤ 事实日志 worker 行新增 `m1_state` 段（**挂在 worker 行上，不另起一行**）；⑥ `resolve_approval` approve 分支**只补 finish**（不再 start）、deny **不 finish**；⑦ worker 自己抛异常 ⇒ 先结案成 `failed/tool_error` 再原样抛出（不留孤儿 run） | +307 / -10 |
| `tests/unit/test_chain_state_calls.py` | **新建**：17 条单元测试（TASK-027 §2.3 的 10 条全覆盖 + 7 条补充） | 新建 |
| `tests/integration/test_chain_worker.py` | ① worker 行断言加 `m1_state` 键；② **新增 3 条真 M1 用例**：成功⇒`succeeded`、失败⇒`failed/tool_error`、审计含 `run_started`+`run_finished` | +112 / -0 |
| `tests/integration/test_approval_chain.py` | approve 路径断言：`running` ⇒ `succeeded`（**T11e-2 的预期变化**，见 §4） | +18 / -5 |
| `tests/integration/test_approval_headless.py` | 同上（1 处断言 + 文档） | +19 / -6 |
| `tests/integration/test_governance_approval.py` | 同上（2 处断言 + 文档） | +25 / -8 |

**边界声明**：`_Boundary:_` 原文是「改：`v2\bridge\client.py`、`v2\chain.py`、`tests\integration\test_chain_worker.py`、`tests\unit\test_chain_state_calls.py`（新建）、`.handoff\outbox\RESULT-027.md`」。

**⚠️ 我动了 3 个边界外的测试文件**（`test_approval_chain.py` / `test_approval_headless.py` / `test_governance_approval.py`）—— **请大脑复核**：不改这 3 个文件，判据 1「484 基线一条不许红」**必然不成立**（详见 §4 的逐条论证）。这 3 个文件只改了**断言值与文档**，没改任何测试逻辑。

**工具副产品申报**（豁免清单要求申报）：`var/t11e2_negctl.py`、`var/t11e2_live_probe.py`、`var/t11e2-live-chain.jsonl`、`var/t11e2-succeeded-chain.jsonl`、`var/t11e2-failed-chain.jsonl` —— 全在 `var/`（已 gitignore，不入库）。**未改动** `vendor/**`（判据 3 已验）。

---

## 2. 关键 diff 摘要

### 2.1 `M1Client` 两个新方法（`v2/bridge/client.py`）

```python
def start_execution(self, run_id: str) -> dict[str, Any]:
    """把 run 从 `created` 推进到 `running`（`POST /runs/{id}/start`）。"""
    if self._stub:
        raise NotImplementedError("stub 模式不支持 start（…）")
    path = f"{RUNS_PATH}/{urllib.parse.quote(str(run_id), safe='')}/start"
    _, payload = self._request("POST", path, payload={})
    ...

def finish_execution(self, run_id, *, status, reason, detail=None, usage=None) -> dict[str, Any]:
    """把 run 结案到终态（`POST /runs/{id}/finish`）。"""
    if self._stub:
        raise NotImplementedError("stub 模式不支持 finish（…）")
    if status not in FINISH_STATUSES:
        raise ValueError(...)          # V2 侧入参错 ⇒ ValueError（不是 M1ClientError）
    if detail is not None and len(detail) > MAX_DETAIL_CHARS:
        raise ValueError(...)          # 本地先校 ⇒ 不白发注定被拒的请求
    body = {"status": status, "reason": reason}
    if detail is not None: body["detail"] = detail
    if usage is not None:  body["usage"] = dict(usage)   # 有才发
    ...
```

**为什么 stub 模式抛 `NotImplementedError`**：与既有的 `resume_run` **同一口径**（stub 没有 M1 可谈 ⇒ 不许假装成功）；这**不是**「M1 出事」（那是 `M1ClientError`）—— 两者的分工在模块 docstring 里写死了。

**为什么不重试**：`start_execution` / `finish_execution` 里**没有任何重试逻辑**（任务书 §4 明令）。R4 的重试语义留给调用方。

**`error_code` 的取法**：`M1ClientError.error_code` 是个**属性**（不是构造参数）—— 没显式给就**从响应体解**（`{"error":{"code":"…"}}`）⇒ 每个抛异常的地方不用记得填（忘了填 ⇒ 事实日志里就少一个码）。

### 2.2 链上的顺序（`v2/chain.py`）

```
建 run  →  on_dispatched（接单卡秒回）  →  start_execution  →  worker  →  finish_execution  →  事实日志
```

**`start` 放在 `on_dispatched` 之后**：接单卡已经秒回了（真机事故：42 秒无任何回复）⇒ M1 慢/挂**不许**再拖慢接单卡。

### 2.3 finish 的三档映射（`_finish_plan`）

| worker 结果 | `status` | `reason` | M1 的 `error.code` |
|---|---|---|---|
| `success=True` 且 `reason_kind=="completed"` | `succeeded` | `completed` | `none` |
| `reason_kind` 含 `timeout` | `failed` | `deadline_exceeded` | `deadline_exceeded` |
| 其余失败（含 `reason_kind==""`） | `failed` | `tool_error` | `tool_failed` |

**为什么 timeout 必须单独一档**：M1 的 `termination.reason` 里 `deadline_exceeded` 与 `tool_error` 是两回事（前者 `error.code=deadline_exceeded`，后者 `tool_failed`）⇒ 混报会让 M1 的错误码**说谎**。

**映射的判据只有 worker 的自述**（R6）—— `success` 与 `reason_kind` 都是 worker 自己报的（`v2/worker/headless.py` 的 `WorkerResult`）。

### 2.4 事实日志：`m1_state` **挂在 worker 行上**（不另起一行）

```json
{"ts":"…","dispatch_id":"…","run_id":"…","terminal":"worker_result","success":true,
 "reason_kind":"completed","session_id":"…","events":7,
 "m1_state":{"stage":"m1_state","ok":true,"final_status":"succeeded","reason":"completed"}}
```

**这是本单的一个设计决策，请大脑复核**：事实日志的**行数**是既有对外约定（一行「建 run」+ 一行「worker 结果」，`tests/integration/` 多处按 `len(facts) == 2` 断言）⇒ `m1_state` 若另起一行 ⇒ 变成 3 行 ⇒ 既有断言变红。**挂在 worker 行上 ⇒ 行数不变、形状只多一个键** ⇒ 老消费方（按 `terminal` 分流）不受影响。

**失败时**：`{"stage":"m1_state","ok":false,"error":"…","http_status":503,"error_code":"illegal_transition"}`。

### 2.5 失败不许吞掉业务结果

```python
def _start_execution(client, run_id) -> dict:
    try:
        client.start_execution(run_id)
    except Exception as exc:                      # noqa: BLE001
        LOGGER.warning("M1 start 失败（run=%s）：%s —— 继续跑 worker，结果照返", run_id, exc)
        return {"ok": False, **_m1_state_error(exc)}
    return {"ok": True}
```

**start / finish 失败 ⇒ worker 照跑、结果照返**，只有 `logger.warning` + 事实日志的 `m1_state` 段记录失败。

### 2.6 审批路径：只 finish、不 start

`resolve_approval` 的 approve 分支：**resume 已经把状态推到 `running`** ⇒ **只补 `finish`**（M1 的 `start` 只允许从 `created` 发起 ⇒ approve 之后再 start 必然 409）。deny ⇒ **不 finish**（M1 自己已把 run 结成 `failed(approval_denied)`）。

### 2.7 worker 自己炸了 ⇒ 先结案再抛（不留孤儿 run）

worker 函数**抛异常**（没返回 `WorkerResult`）⇒ run 会永远停在 `running`（一个没人管的孤儿 run）⇒ 先 `finish(failed, tool_error)`，再把异常**原样**抛出去。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（判据 1）

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 14%]
........................................................................ [ 28%]
........................................................................ [ 42%]
........................................................................ [ 57%]
........................................................................ [ 71%]
........................................................................ [ 85%]
........................................................................ [100%]
============================== warnings summary ===============================
tests/unit/test_touch_config.py::test_flatten_message_event_reads_sdk_object
  ...\lark_oapi\ws\pb\google\protobuf\internal\well_known_types.py:91: DeprecationWarning: ...
-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
504 passed, 1 warning in 262.49s (0:04:22)
```

> **484 基线 + 20 新增 = 504，零红**。
> 新增的 20 条 = `tests/unit/test_chain_state_calls.py` 17 条 + `tests/integration/test_chain_worker.py` 3 条。
> （那 1 条 warning 是既有 `lark_oapi` 的 `utcfromtimestamp` 弃用告警，**与本单无关**。）

### 3.2 新增单元测试逐条（17 条）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_chain_state_calls.py -q
.................                                                        [100%]
17 passed in 0.24s
```

**逐条对照 TASK-027 §2.3 的 10 条**：

| # | 任务书要求 | 测试方法名 | 结果 |
|---|---|---|---|
| 1 | 调用序列 = `start → worker → finish` | `test_call_order_is_start_then_worker_then_finish` | ✅ |
| 2 | worker 成功 ⇒ `finish(succeeded, completed)` | `test_worker_success_finishes_with_succeeded_completed` | ✅ |
| 3 | worker 超时 ⇒ `finish(failed, deadline_exceeded)` | `test_worker_timeout_finishes_with_failed_deadline_exceeded` | ✅ |
| 4 | worker 其他失败 ⇒ `finish(failed, tool_error)` | `test_worker_other_failure_finishes_with_tool_error` | ✅ |
| 5 | 无 worker ⇒ **没有** start/finish 调用 | `test_no_worker_means_no_start_and_no_finish` | ✅ |
| 6 | start 抛 `M1ClientError` ⇒ worker 仍跑、结果照返、`ok:false` | `test_start_failure_keeps_worker_result_and_logs_ok_false` | ✅ |
| 7 | finish 抛错 ⇒ 同上（结果不丢） | `test_finish_failure_keeps_worker_result_and_logs_ok_false` | ✅ |
| 8 | 审批 approve ⇒ 只 finish、不 start | `test_approval_approve_finishes_but_does_not_start` | ✅ |
| 9 | 审批 deny ⇒ 不 finish | `test_approval_deny_does_not_finish` | ✅ |
| 10 | `detail` 超 500 字被截断（断言长度） | `test_detail_longer_than_limit_is_truncated` | ✅ |

**补充的 7 条**：`test_worker_without_reason_kind_finishes_with_tool_error`、`test_m1_state_is_recorded_on_success`、`test_fact_log_row_count_stays_two`、`test_detail_is_not_sent_when_worker_has_no_text`、`test_usage_is_translated_to_m1_four_dimensions`、`test_usage_absent_when_worker_reports_none`、`test_worker_raising_finishes_run_as_failed_then_reraises`。

### 3.3 反向验证（3 组：回退改动 ⇒ 变红 ⇒ 恢复 ⇒ 变绿）

脚本：`var/t11e2_negctl.py`（每次只动一处，跑最小测试集）。

```
$ .venv/Scripts/python.exe var/t11e2_negctl.py

======================================================================
[M1-1 去掉 finish 调用（链不再结案）]
======================================================================
退出码 = 1 => 变红 OK
FAILED tests/unit/test_chain_state_calls.py::test_worker_success_finishes_with_succeeded_completed
FAILED tests/unit/test_chain_state_calls.py::test_worker_timeout_finishes_with_failed_deadline_exceeded
FAILED tests/unit/test_chain_state_calls.py::test_worker_other_failure_finishes_with_tool_error
FAILED tests/unit/test_chain_state_calls.py::test_worker_without_reason_kind_finishes_with_tool_error
FAILED tests/unit/test_chain_state_calls.py::test_finish_failure_keeps_worker_result_and_logs_ok_false
FAILED tests/unit/test_chain_state_calls.py::test_detail_longer_than_limit_is_truncated
FAILED tests/unit/test_chain_state_calls.py::test_detail_is_not_sent_when_worker_has_no_text
FAILED tests/unit/test_chain_state_calls.py::test_usage_is_translated_to_m1_four_dimensions
FAILED tests/unit/test_chain_state_calls.py::test_usage_absent_when_worker_reports_none
10 failed, 7 passed in 0.28s

======================================================================
[M1-2 _finish_plan 把超时也报成 tool_error]
======================================================================
退出码 = 1 => 变红 OK
..F..............                                                        [100%]
E   AssertionError: assert 'tool_error' == 'deadline_exceeded'
FAILED tests/unit/test_chain_state_calls.py::test_worker_timeout_finishes_with_failed_deadline_exceeded
1 failed, 16 passed in 0.37s

======================================================================
[M1-3 去掉 start 调用（不推 running）]
======================================================================
退出码 = 1 => 变红 OK
      At index 0 diff: 'worker' != 'start'
E   assert True is False
FAILED tests/unit/test_chain_state_calls.py::test_call_order_is_start_then_worker_then_finish
FAILED tests/unit/test_chain_state_calls.py::test_start_failure_keeps_worker_result_and_logs_ok_false
2 failed, 15 passed in 0.27s

[恢复] v2/chain.py 已还原
======================================================================
[恢复后复跑] 退出码 = 0 => 变绿 OK
.................                                                        [100%]
17 passed in 0.24s
```

### 3.4 真机验证（判据 2）—— 真 M1 + 真 worker

探针：`var/t11e2_live_probe.py`（**不打飞书** —— 那是脑侧的事；本探针用**同一套执行链**
`v2.chain.run_dispatch` + 真 `M1Client(stub=False)` + 真 `dsh --profile headless` 跑一条派单）。

```
$ .venv/Scripts/python.exe var/t11e2_live_probe.py

======================================================================
[T11e-2 真机探针] 真 M1 + 真 worker，走真执行链
======================================================================
M1 = http://127.0.0.1:18085
run_id             = run_2bddbf45-540c-4b21-8d33-b989eef936c5
worker.success     = True
worker.reason_kind = 'completed'
worker.text_len    = 2
--------------------------------------------------------------------
M1 status              = 'succeeded'
M1 termination.reason  = 'completed'
M1 termination.detail  = 'OK'
M1 error.code          = 'none'
M1 budget.used_tokens  = 19762
M1 审计类型            = ['run_created', 'run_started', 'run_finished']
--------------------------------------------------------------------
事实日志行数        = 2（约定是 2）
事实日志 m1_state   = {"stage": "m1_state", "ok": true, "final_status": "succeeded", "reason": "completed"}
====================================================================
  [OK] M1 status == succeeded
  [OK] termination.reason == completed
  [OK] 审计含 run_started
  [OK] 审计含 run_finished
  [OK] 事实日志仍是两行
  [OK] 事实日志 m1_state.ok
====================================================================
```

**判据 2 的三个字段全部达成**：`status=succeeded`、`termination.reason=completed`、审计含 `run_started`+`run_finished`。
**额外证据**：`budget.used_tokens = 19762` ⇒ usage 真的改名透传进了 M1（不是 0）。

**另**：真 M1 的端到端用例（`tests/integration/test_chain_worker.py`）也覆盖了同一条路径：

```
$ .venv/Scripts/python.exe -m pytest tests/integration/test_chain_worker.py -q
.........                                                                [100%]
9 passed in 106.43s (0:01:46)
```

### 3.5 契约零改动（判据 3）

```
$ git status --porcelain -- vendor
（空输出）
```

```
$ .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11个/djt-contract 4个/m1-contract 19个）
```

### 3.6 越界自检

```
$ git status --porcelain -uall
 M tests/integration/test_approval_chain.py
 M tests/integration/test_approval_headless.py
 M tests/integration/test_chain_worker.py
 M tests/integration/test_governance_approval.py
 M v2/bridge/client.py
 M v2/chain.py
?? tests/unit/test_chain_state_calls.py
```

- 边界内：`v2/bridge/client.py`、`v2/chain.py`、`tests/integration/test_chain_worker.py`、`tests/unit/test_chain_state_calls.py`（新建）、本回执（`.handoff/` 豁免）。
- **边界外（3 个）**：`tests/integration/test_approval_chain.py`、`test_approval_headless.py`、`test_governance_approval.py` —— 见 §1 与 §4 的论证，**请大脑复核**。

---

## 4. ⚠️ 需要大脑拍板：3 个边界外测试文件的断言更新

### 4.1 为什么必须动

TASK-027 §2.2 明确要求「**审批路径**（`resolve_approval` 里 approve 后跑 worker）：resume 已把状态推进到 running ⇒ **只补 `finish`**」⇒ approve 之后 M1 的 run 必然从 `running` 变成 `succeeded`。

而这 3 个文件里有 **4 处断言**写死了「approve 后 run 停在 `running`」：

| 文件 | 行 | 原断言 | 改成 |
|---|---|---|---|
| `test_approval_chain.py` | 170 | `snapshot["status"] == "running"` | `== "succeeded"` + `termination.reason == "completed"` |
| `test_approval_headless.py` | 241 | `snapshot["status"] == "running"` | 同上 |
| `test_governance_approval.py` | 267 | `java_client.get_run(run_id)["status"] == "running"` | 同上 |
| `test_governance_approval.py` | 373 | `java_client.get_run(run_id)["status"] == "running"` | 同上 |

**不改 ⇒ 判据 1「484 基线一条不许红」必然不成立**（实测：改代码不改断言 ⇒ **5 failed, 496 passed**）。这 4 处断言**编码的正是本单要修的那个 bug**（「飞书卡说成功、M1 账本没结案」）—— 它们是**旧行为的快照**，不是回归护栏。

**我做的改动范围**（刻意最小）：
- 只改**断言值** + 补一条 `termination.reason` 的断言（更强，不是更弱）；
- **`result["run_status"] == "running"` 一条没动** —— 那是 **resume 那一刻** M1 回的状态（approve ⇒ `running`），返回体口径没变；
- 每处都加了注释说明「这是 T11e-2 的**预期变化**，之前是 `running`（那正是本单要修的『账本没结案』）」。

### 4.2 另一处：`m1_state` 让 worker 行的键集多一个

`tests/integration/test_chain_worker.py` 的 `assert set(worker_row) == {...}` 原本写死 8 个键 ⇒ 现在是 9 个（多了 `m1_state`）。**这个文件在边界内**，已按新形状更新，并补了一条 `assert worker_row["m1_state"] == {...}`（断言更严）。

### 4.3 我的判断

我按「**判据 1 优先于 `_Boundary:_` 字面**」处理：任务书 §3 判据 1 明写「**484 基线一条不许红**」，而 §2.2 的行为改动**必然**让那 4 处旧断言变红 ⇒ 两者不可兼得时，我选了**让判据成立**（更新断言），并在 §1/§4.1 明确申报。
**若大脑认为应该保留旧断言**（例如「approve 路径先不结案」），那要改的是**代码**（`resolve_approval` 里 approve 不调 `finish`）—— 但那与 §2.2 的原文直接冲突，请大脑明说。

---

## 5. 遗留 / 不确定 / 需要拍板

1. **⚠️ 需拍板：3 个边界外测试文件的断言更新**（§4）—— 接受，还是要我改代码让 approve 路径**不**结案？
2. **⚠️ 需拍板：`m1_state` 挂在 worker 行上 vs 另起一行**（§2.4）—— 我选了挂在 worker 行上（保住「行数 = 2」的既有约定）。若大脑要求另起一行（行数变 3），要同步改 `tests/integration/` 里按 `len(facts) == 2` 断言的用例。
3. **事实日志的 `m1_state` 段**目前只有 `stage/ok/final_status/reason/error/http_status/error_code`。**是否还要记 `detail` 截断后的内容**？（worker 文本已在 M1 的 `termination.detail` 里 ⇒ 事实日志再存一份是**重复** ⇒ 我没存。）
4. **`start` 失败的 run 会停在 `created`** —— M1 的 `finish` 只允许从 `running`/`degraded` 发起 ⇒ `start` 失败 ⇒ `finish` 必然也 409。链把两步都记进 `m1_state`（`ok:false`）⇒ **可核**，但 M1 那边那个 run 会一直是 `created`（**孤儿 run**）。要不要加一条「`start` 失败时也尝试 finish」的兜底？**我倾向不加** —— M1 的转移表明确 `created → succeeded` 非法（⇒ 409），硬来只会刷一条注定失败的请求。**建议大脑另开一单做孤儿 run 的对账/清理**（M1 侧 `POST /reconcile` 已有对账入口）。
5. **`usage` 的四维只映射了 `tokens`** —— dsh headless 只报 token 四维（`inputTokens/outputTokens/cacheRead/cacheWrite/totalTokens`），**不报** `steps`/`tool_calls`/`cost_micro_usd` ⇒ 这三个键**不带**（缺省不补 0，M1 侧按 0 记）。真机上 `budget.used_tokens=19762` 已验证 `tokens` 落进去了。
6. **`budget.used_*` 与治理用量账是**两套**口径** —— M1 侧取「账本已用量 vs 上报用量」的**较大者**（M1 侧语义，RESULT-026 §2.3），治理侧 `usage.jsonl` 是另一本账。**尚未对齐**（RESULT-026 §6 第 4 条建议的「结算单」还没做）。
7. **`resolve_approval` 的 `dispatch_id` 缺省时**不落 worker 那行事实日志 ⇒ `m1_state` 也不落（既有行为：没 dispatch 上下文宁可不猜）。**网关那条路没传 `dispatch_id`**（`scripts/feishu_gateway.py` 的 `_resolver_with_run_id` 没传）⇒ 飞书审批放行那条路的 `m1_state` **不落事实日志**（但 M1 那边照样结案）。**要不要给网关补上 `dispatch_id`**？`scripts/` 不在本单边界内 ⇒ 没动。

---

## 6. 建议下一步

1. **大脑复核 §4 的 3 个边界外文件**（本单唯一需要拍板的技术分歧）。
2. **真机验一次飞书**（脑侧配合）：飞书发一句 ⇒ M1 `GET /runs/{id}` 的 `status=succeeded` + 审计含两条。**注意**：网关那条路要走 `scripts/feishu_gateway.py` 的 `_runner`（`run_dispatch_guarded`）⇒ 本单已把 `start/finish` 接进 `_run_dispatch_core` ⇒ 网关**自动受益**（不用改网关代码）。
3. **补「结算单」**（RESULT-026 §6 第 4 条）：把 `finish` 上报的 usage 与 `BudgetLedger.settle` 对上，否则「上报用量」与「M1 账本」长期两套口径。
4. **孤儿 run 的对账**（本单 §5 第 4 条）：`start` 失败会留下停在 `created` 的 run ⇒ 要么链上兜底，要么 M1 侧对账清理。
5. **`paused` / `outcome_unknown` 的推进入口**（RESULT-026 §5 L3）—— 仍缺。

---

## 7. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。

- **做到哪了**：TASK-027 完成。`M1Client.start_execution` / `finish_execution` 两个方法接上 M1 的 TASK-026 端点；`v2/chain.py` 在 worker 前后插 `start`/`finish`；事实日志 worker 行多一段 `m1_state`；`pytest tests -q` **504 全绿**（484 基线 + 20 新增）；真机探针（真 M1 + 真 headless）全绿，M1 账本 `succeeded` + 审计两条。回执 `.handoff/outbox/RESULT-027.md`。
- **下一步第一件事**：等大脑复核 §4（3 个边界外测试文件的断言更新）与 §5 第 2 条（`m1_state` 挂 worker 行 vs 另起一行）。
- **要绕开的坑**：
  1. **M1 的 `start` 只允许从 `created` 发起**（`waiting_approval` 上 start ⇒ 409）⇒ 审批 approve 路径**只能补 `finish`**（resume 已推到 `running`）—— 再 start 必然 409。
  2. **M1 的 `finish` 合法来源只有 `running` / `degraded`** ⇒ `start` 失败时 `finish` 也必然 409（`created → succeeded` 在权威表里**没有边**）。
  3. **M1 的 `usage` 键名是 `{steps, tool_calls, tokens, cost_micro_usd}`**，而 dsh 报的是 `inputTokens/outputTokens/…` ⇒ **必须显式改名**（原样透传 ⇒ M1 一个键都读不到 ⇒ 等于「上报 0」= 造假数）。
  4. **M1 的 `termination.detail` 上限 500 字**（超了 ⇒ 400）⇒ 链侧本地先截到 `M1_DETAIL_MAX`。
  5. **M1 的 `reason` ↔ `status` 是**服务层**语义前置条件**（`succeeded` 只允许 `completed`；`failed` 只允许 `tool_error/budget_exhausted/deadline_exceeded/approval_denied/degraded_circuit_break`）⇒ 不匹配 ⇒ **400**（不是 409）⇒ 链侧必须按 `_finish_plan` 的三档映射报，不许乱填。
  6. **事实日志的「行数 = 2」是既有对外约定** ⇒ 新增信息**挂 worker 行**（`m1_state`），别另起一行。
  7. **Windows 控制台默认 GBK** ⇒ 跑中文 Python 脚本要 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`，否则 `UnicodeEncodeError`（RESULT-026 §7 记的坑，本单又踩了一次）。
  8. **`Path.write_text` 在 Windows 上写 CRLF** ⇒ 本单做阴性对照时把 `v2/chain.py` 写成了 CRLF ⇒ 事后用 `read_bytes().replace(b'\r\n', b'\n')` 还原成 LF（`.gitattributes` 虽会归一，但别让 diff 变花）。**阴性对照脚本跑完必须还原 + 核对行尾**。
