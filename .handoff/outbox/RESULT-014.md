# RESULT-014　对应 TASK-014（T6b-2 · 治理接进 chain：起跑闸 + 墙钟 + 用量记账）

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-05 |
| 结论 | 完成 |

---

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/chain.py` | **修改**：新增 `GovernanceBlocked` 异常、`run_dispatch_guarded` 加两个可选参数（`governor` / `governance_dir`）、起跑闸 + 墙钟结算 + 用量记账；抽出共享核心 `_run_dispatch_core`（`run_dispatch` 与 `run_dispatch_guarded` 共用，治理逻辑只写一份） | 267 增 / 33 删（原 548 行 → 782 行） |
| `tests/integration/test_governance_chain.py` | **新建**：11 条集成用例（真起 M1、真 HTTP，worker 用假函数不烧 token） | 约 400 行 |
| `.handoff/outbox/RESULT-014.md` | **新建**：本回执 | — |

**边界核对**：`git status --porcelain -uall` 全程只显示上述 2 个业务文件 + 本回执，**无越界**：

```
 M v2/chain.py
?? tests/integration/test_governance_chain.py
```

`git diff --name-only vendor/` **输出为空** ⇒ **vendor 零改动**。
未改动 M1（只读）/ 既有测试 / `v2/governance/**` / `v2/worker/**` / `v2/approval/**` /
`scripts/**` / `tests/conformance/**`。

**未 commit / 未 push / 未改 TASK 状态**（按交接契约，这三件归脑）。

**豁免清单里的副产品（据实申报）**：`var/` 下本单临时脚本与产物 ——
`t6b2_scan.py` / `t6b2_scan2.py` / `t6b2_scan3.py`（读 M1 源码用）、
`t6b2_negative.py`（阴性对照脚本）+ `t6b2_negative.out`（对照输出）、
`t6b2_probe.py`（探针脚本）+ `t6b2_probe.out`（探针输出）、
`t6b2_lf.py`（换行归一）、`t6b2_patch_receipt.py` / `t6b2_patch_receipt2.py`（补回执）、
`t6b2_java_check.py` + `.out` / `t6b2_java_args.py` + `.out`（查残留 JVM）、
`m1_api_scan.txt` / `m1_data_scan.txt` / `m1_idem_store.txt` / `m1_save_scan.txt`（M1 源码扫描）、
`t6b2-probe-data/` / `t6b2-probe-build/` / `t6b2-probe-gov/`（探针的 M1 数据目录与账本）、
`chain.py.bak`（第一版阴性对照脚本留下的备份；已核对**与当前 `v2/chain.py` 逐字节相同**）。
`var/` 在 `.gitignore` 里（`.gitignore:41: var/`）⇒ **全部不入库**（`git check-ignore` 已核）。

---

## 2. 关键 diff 摘要

### 2.1 新异常 `GovernanceBlocked`（放在 `v2/chain.py`，不新建模块）

```python
class GovernanceBlocked(RuntimeError):
    def __init__(self, message, *, switch=None, deadman_ok=None):
        super().__init__(message)
        self.switch = switch
        self.deadman_ok = deadman_ok
```

带 `switch`（当时的总开关值）与 `deadman_ok`（死人开关是否通过）两个属性 ——
事后一眼看出「为什么没跑起来」。

### 2.2 起跑闸（**在建 run 之前**抛）

```python
# 0. 起跑闸：**先问能不能跑** —— 不许先建 run 再拦。
if governor is not None and not governor.can_start_run():
    reason = _governance_block_reason(governor)
    raise GovernanceBlocked(
        f"治理闸门拦下了这条派单（{dispatch_id}）：{reason}。不许开跑。",
        switch=_switch_value(governor),
        deadman_ok=bool(governor.deadman_ok()),
    )
```

`_governance_block_reason` 分三种情形说清（人话）：

* 总开关不是 `on` ⇒ `总开关是 'off'（只有 'on' 才许开跑）`；
* 开关是 `on` 但死人开关没过 ⇒ `死人开关没通过（没有心跳，或心跳已超时）`；
* 其它 ⇒ `治理状态不明（fail-closed：一律不放行）`。

**位置关键**：这一段在 `run_dispatch_guarded` 的**最开头**，早于 `_resolve_prompt`
与 `client.start_run` ⇒ **M1 里不会有孤儿 run**（探针 A/B 实测 `runs.jsonl` 行数 0 ⇒ 0）。

### 2.3 墙钟（`time.monotonic()` 计时 + `tick_run`，超限原样透出）

```python
started = time.monotonic()
worker_result = worker(text)
elapsed_s = time.monotonic() - started
...
_record_usage_if_any(governance_dir, run_id, worker_result, at=_now_iso_utc())
if governor is not None:
    # 超限 ⇒ WallclockExceeded **原样透出**（不许吞、不许改成别的异常）。
    governor.tick_run(run_id, elapsed_s)
```

**顺序有讲究**（为什么先记账后结算墙钟）：

* worker 的事实行**先落**（worker 确实跑了 ⇒ 这是事实，不因后面报错就抹掉）；
* **用量先记**（token 已经花掉了 —— 墙钟超限不让账本少记这一笔）；
* **墙钟后结算**（超限 ⇒ `WallclockExceeded`；按 `Governor` 的规矩该次 tick **不落账**，只记事件日志）。

### 2.4 用量记账（**缺键不补 0 / 空 usage 不记 / 无价格源写 null**）

```python
def _normalize_usage(raw):
    out = {}
    for key, value in raw.items():
        target = USAGE_KEY_ALIASES.get(key)
        if target is not None:
            out.setdefault(target, value)
    for key, value in raw.items():
        if key in metrics.USAGE_KEYS:
            out[key] = value
    return out
```

**为什么要改名**：dsh headless 报的是 `inputTokens / outputTokens / cacheReadTokens /
cacheWriteTokens / totalTokens`（RESULT-004 §3 实测），而治理账目的口径是
`input / output / cacheRead / cacheWrite / total`（`metrics.USAGE_KEYS`）。
**不改名的后果**：`parse_usage` 会把 5 个键全当「未知键」丢掉 ⇒ 账本里只剩空壳
（阴性对照 CASE-4 实测：`assert {} == {...5 键...}` 变红）。

`_record_usage_if_any` 的三层防护：

| 情形 | 行为 |
|---|---|
| `governance_dir` 没给 / 空串 | **不记**（没给账本目录就不记账） |
| worker 没报 usage（`None` / `{}`） | **不记**（不造假数） |
| 改名后一个键都不剩（只报了 5 键之外的键） | **不记**（不写空壳记录） |
| usage 不合法（浮点 / 负数 / `bool`） | `metrics.record_usage` 抛 `ValueError`，**原样透出**（坏数据不许静默吞） |

落盘格式（探针 C 实测，**一字不改** `metrics` 的口径）：

```json
{"at": "2026-11-05T04:23:17Z", "cost_micro_usd": null, "pricing": "absent",
 "run_id": "run_efa00830-...", "usage": {"cacheRead": 17920, "cacheWrite": 0,
 "input": 2538, "output": 2, "total": 20460}}
```

`at` 用 **UTC + `Z`**（`_now_iso_utc`）—— 用量账是跨机器对账的，
本地时区会随机器变 ⇒ 账就对不上。

### 2.5 向后兼容（**旧签名不变，键集不变**）

* `run_dispatch` 的签名与行为**一个字都没改**（`governor` / `governance_dir` 只加在
  `run_dispatch_guarded` 上）；
* 两条路**共用** `_run_dispatch_core`（治理逻辑只写一份，不会走偏）；
* 治理**不加任何返回键**（`run_dispatch_guarded` 返回的键集与 T4b-2a 一字不差）；
* `governor=None` 且 `governance_dir=None` ⇒ 治理三步**全跳过**，返回值键集、
  事实日志行数与字段、异常类型全都不变。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 本单用例全绿（11 条）

```
$ .venv/Scripts/python.exe -m pytest tests/integration/test_governance_chain.py -q
...........                                                              [100%]
11 passed in 3.35s
```

### 3.2 全量测试（判据 1：306 不许红）

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 22%]
........................................................................ [ 45%]
........................................................................ [ 68%]
........................................................................ [ 90%]
.............................                                            [100%]
317 passed in 200.51s (0:03:20)
```

**基线核对**：改动前是 **306 passed**（RESULT-013 §3.2 的实录），
本单新增 **11 条** ⇒ **317** ⇒ 既有 306 条**一条没红**。

> 换行归一（CRLF ⇒ LF，与 HEAD 一致）**之后**又跑了一遍全量，结果同样 `317 passed`，
> 见 §3.8。

### 3.3 契约漂移（判据 2）

```
$ .venv/Scripts/python.exe -c "import subprocess,sys; p=subprocess.run([sys.executable,'scripts/check_contract_drift.py'],capture_output=True); print('DRIFT_EXIT=%d'%p.returncode)"
DRIFT_EXIT=0
```

### 3.4 vendor 零改动（判据 2）

```
$ git diff --name-only vendor/
（无输出 ⇒ vendor 零改动）
```

### 3.5 探针脚本：「M1 里没有新 run」的**实证**（不是只靠断言）

脚本 `var/t6b2_probe.py`（放 `var/` ⇒ 不入库）：真起一个 M1（随机端口 60935），
把闸门拦下前后的 `runs.jsonl` 行数**打出来**。输出 `var/t6b2_probe.out`：

```
M1 起来：http://127.0.0.1:60935
M1 数据目录：G:\Agentwork_v2\var\t6b2-probe-data

=== A) fail-closed（governor 无心跳） ===
  抛出：GovernanceBlocked
  消息：治理闸门拦下了这条派单（probe-deadman-1）：死人开关没通过（没有心跳，或心跳已超时）。不许开跑。
  switch='on' deadman_ok=False
  M1 runs.jsonl 行数：0 => 0（无新 run）
  worker 调用次数：0
  事实日志行数：0

=== B) switch=off ===
  抛出：GovernanceBlocked
  消息：治理闸门拦下了这条派单（probe-off-1）：总开关是 'off'（只有 'on' 才许开跑）。不许开跑。
  switch='off' deadman_ok=True
  M1 runs.jsonl 行数：0 => 0（无新 run）
  worker 调用次数：0

=== C) 心跳 + on => 放行 + 记账 ===
  放行：run_id=run_efa00830-093c-479a-a7f0-b2ffd3dbe4a5 created=True
  返回键集：['created', 'dispatch_id', 'event_id', 'needs_approval', 'run_id', 'worker']
  M1 runs.jsonl 行数：0 => 1（放行 => 应 +1）
  用量账 G:\Agentwork_v2\var\t6b2-probe-gov\c\usage.jsonl：
    {"at": "2026-11-05T04:23:17Z", "cost_micro_usd": null, "pricing": "absent", "run_id": "run_efa00830-093c-479a-a7f0-b2ffd3dbe4a5", "usage": {"cacheRead": 17920, "cacheWrite": 0, "input": 2538, "output": 2, "total": 20460}}

=== D) 墙钟超限（wallclock_limit_s=0） ===
  抛出：WallclockExceeded
  消息：run run_d7a2c0dc-7ffd-49d9-919a-38dd987dad03 墙钟超限：已用 1.49e-05s > 上限 0s
  run_id=run_d7a2c0dc-7ffd-49d9-919a-38dd987dad03 used=1.4899997040629387e-05 limit=0.0

=== E) 向后兼容（不传 governor / governance_dir） ===
  返回键集：['created', 'dispatch_id', 'event_id', 'needs_approval', 'run_id', 'worker']
  worker 段：{'success': True, 'reason_kind': 'completed', 'session_id': 's-probe', 'text_len': 8, 'events': 1}
  用量账存在？False（应为 False）

M1 数据目录最终行数：3
M1 进程已杀（pid 36460）
```

**证据要点**：

* **A / B**：拦下前后 `runs.jsonl` 行数 **0 ⇒ 0** ⇒ **M1 里没有新 run**；
  worker 调用次数 **0**；事实日志 **0 行**；
* **C**：放行 ⇒ 行数 **0 ⇒ 1**（对照：闸门开着才建 run）+ 用量账一行，
  `cost_micro_usd` 为 **null**、`pricing` 为 `absent`、5 键已改名到位；
* **D**：`WallclockExceeded` **原样透出**，消息含 `run_id`；
* **E**：不传治理 ⇒ 键集与传治理时**完全一样**，且**不生成**用量账文件。

> M1 进程**已杀**（探针与集成测试的 `m1` 夹具都在 `finally` 里 `stop()`）。

### 3.6 阴性对照（放松治理逻辑 ⇒ 必须变红；恢复 ⇒ 必须变绿）

脚本 `var/t6b2_negative.py`（备份 → 注入放松 → 跑目标用例 → 恢复），
完整输出 `var/t6b2_negative.out`：

```
$ .venv/Scripts/python.exe var/t6b2_negative.py
negative-control written to: G:\Agentwork_v2\var\t6b2_negative.out
cases: 5 failures: 0
```

```
CASE: CASE-1 起跑闸不生效（can_start_run 检查被关掉）
  目标用例: test_no_heartbeat_blocks_before_any_run_is_created
  pytest exit=1  (0=绿 / 非0=红)
  1 failed in 2.48s
  => RED (符合预期：放松校验后用例变红)

CASE: CASE-2 墙钟结算被跳过（tick_run 不调用）
  目标用例: test_wallclock_exceeded_is_raised_unchanged
  pytest exit=1  (0=绿 / 非0=红)
  1 failed in 2.54s
  => RED (符合预期：放松校验后用例变红)

CASE: CASE-3 空 usage 也记账（两层空值防护都拆掉）
  目标用例: test_empty_usage_is_not_recorded
  pytest exit=1  (0=绿 / 非0=红)
  1 failed in 2.46s
  => RED (符合预期：放松校验后用例变红）

CASE: CASE-4 usage 键名不改名（原样透传）
  目标用例: test_heartbeat_and_on_lets_run_through_and_records_usage
  pytest exit=1  (0=绿 / 非0=红)
  1 failed in 2.49s
  => RED (符合预期：放松校验后用例变红)

CASE: CASE-5 治理目录给了也不记账（record_usage 不调用）
  目标用例: test_heartbeat_and_on_lets_run_through_and_records_usage
  pytest exit=1  (0=绿 / 非0=红)
  1 failed in 2.41s
  => RED (符合预期：放松校验后用例变红)

CASE: 恢复原文件
  pytest exit=0  (0=绿)
  11 passed in 2.77s
  => GREEN (恢复后变绿)
  还原后与备份一致：True
  还原后 LEN=25859
```

**还原完整性已单独核对**（`还原后与备份一致：True`），
且恢复后重跑本模块 11 条 ⇒ 全绿。

**一处需说明（非缺陷）**：CASE-3 第一版只拆了 `_record_usage_if_any` 里的**第一层**
空值防护（`if not raw`），第二层（`if not usage`）仍挡住了空 dict ⇒ 用例**仍绿**
⇒ 对照**无效**。已把 CASE-3 改成**同时拆两层**（`if raw is None` + `if False`），
重跑后如期变红。**这正是阴性对照的意义**：一条"放松了却没变红"的对照，
说明放松得不够深，不是用例没测到。

### 3.7 11 条用例逐条贴名与结果（判据 3）

`pytest tests/integration/test_governance_chain.py -v` 的真实输出：

| # | 用例名 | 结果 | 对应 TASK §3 |
|---|---|---|---|
| 1 | `test_no_heartbeat_blocks_before_any_run_is_created` | PASSED | ① fail-closed 拦截 + **无新 run** |
| 2 | `test_switch_off_blocks_before_any_run_is_created` | PASSED | ② switch=off 拦截 + **无新 run** |
| 3 | `test_read_only_switch_also_blocks` | PASSED | ② 补：`read_only` 也拦（T6a 口径） |
| 4 | `test_heartbeat_and_on_lets_run_through_and_records_usage` | PASSED | ③ 放行 + 记账 + `cost_micro_usd is None` |
| 5 | `test_usage_record_uses_canonical_key_names_too` | PASSED | ③ 补：worker 直接报规范键名也照记 |
| 6 | `test_empty_usage_is_not_recorded` | PASSED | ③ 补：空 usage **不记**（不造假数） |
| 7 | `test_wallclock_exceeded_is_raised_unchanged` | PASSED | ④ 墙钟超限透出（消息含 run_id） |
| 8 | `test_no_governor_keeps_existing_behavior` | PASSED | ⑤ 向后兼容（键集对照 + 事实日志对照） |
| 9 | `test_no_governor_no_usage_dir_leaves_no_trace` | PASSED | ⑤ 补：不生成用量账文件 |
| 10 | `test_governance_does_not_change_return_keys` | PASSED | ⑤ 补：给了治理也不加返回键 |
| 11 | `test_wallclock_accumulates_across_runs` | PASSED | 补：墙钟**逐 run 累加**（不串账） |

```
$ .venv/Scripts/python.exe -m pytest tests/integration/test_governance_chain.py -v --no-header -p no:cacheprovider
collected 11 items

tests/integration/test_governance_chain.py::test_no_heartbeat_blocks_before_any_run_is_created PASSED [  9%]
tests/integration/test_governance_chain.py::test_switch_off_blocks_before_any_run_is_created PASSED [ 18%]
tests/integration/test_governance_chain.py::test_read_only_switch_also_blocks PASSED [ 27%]
tests/integration/test_governance_chain.py::test_heartbeat_and_on_lets_run_through_and_records_usage PASSED [ 36%]
tests/integration/test_governance_chain.py::test_usage_record_uses_canonical_key_names_too PASSED [ 45%]
tests/integration/test_governance_chain.py::test_empty_usage_is_not_recorded PASSED [ 54%]
tests/integration/test_governance_chain.py::test_wallclock_exceeded_is_raised_unchanged PASSED [ 63%]
tests/integration/test_governance_chain.py::test_no_governor_keeps_existing_behavior PASSED [ 72%]
tests/integration/test_governance_chain.py::test_no_governor_no_usage_dir_leaves_no_trace PASSED [ 81%]
tests/integration/test_governance_chain.py::test_governance_does_not_change_return_keys PASSED [ 90%]
tests/integration/test_governance_chain.py::test_wallclock_accumulates_across_runs PASSED [100%]

============================= 11 passed in 2.75s ==============================
```

### 3.8 换行归一后的复跑

工作区里的 `v2/chain.py` 被写成 CRLF（782 处），仓库 HEAD 是 LF ⇒ 归一：

```
$ .venv/Scripts/python.exe var/t6b2_lf.py
CRLF: 782 ->  0
LF: 782

$ git diff --stat
 v2/chain.py | 300 +++++++++++++++++++++++++++++++++++++++++++++++++++++-------
 1 file changed, 267 insertions(+), 33 deletions(-)

$ .venv/Scripts/python.exe -m pytest tests/integration/test_governance_chain.py -q
11 passed in 2.79s
```

**归一后的全量复跑**（判据 1 的最终一次亲跑）：

```
$ .venv/Scripts/python.exe -m pytest tests -q
........................................................................ [ 22%]
........................................................................ [ 45%]
........................................................................ [ 68%]
........................................................................ [ 90%]
.............................                                            [100%]
317 passed in 195.77s (0:03:15)
```

（**未**对 `vendor/**` 做任何格式化 —— `vendor` 是 `-text`，契约 bytes 敏感。）

---

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（306 不许红） | ✅ **317 passed**（基线 306 + 新增 11）⇒ 既有 306 条零红 | §3.1 / §3.2 / §3.8 |
| 2 | drift exit 0；vendor 零改动 | ✅ `DRIFT_EXIT=0`；`git diff --name-only vendor/` 空 | §3.3 / §3.4 |
| 3 | ≥5 条用例逐条贴名与结果（含「无新 run」的证据） | ✅ **11 条逐条列出**（§3.7）+ **探针实证** `runs.jsonl` 0⇒0（§3.5）+ **5 条阴性对照**（§3.6） | §3.5 / §3.6 / §3.7 |
| 4 | 回执七节 + 真实输出 | ✅ 本文件 | — |

**TASK §2 的 4 条要求逐条落地**：

| TASK §2 要求 | 落在哪 |
|---|---|
| ① 起跑闸：`governor` 非空且 `can_start_run()` 假 ⇒ 抛 `GovernanceBlocked`，消息说清 switch 值 / deadman 未心跳；**必须在建 run 之前抛** | `v2/chain.py` 的 `run_dispatch_guarded` 开头；用例 1/2/3；探针 A/B（`runs.jsonl` 0⇒0） |
| ② 墙钟：worker 前后 `time.monotonic()` 计时 ⇒ `governor.tick_run(run_id, elapsed_s)`；`WallclockExceeded` **原样透出** | 用例 7/11；探针 D；阴性对照 CASE-2 |
| ③ 用量：`governance_dir` 非空且 worker 结果有 usage ⇒ `record_usage(governance_dir, run_id, usage, at=ISO8601)`；空/None ⇒ **不记** | 用例 4/5/6；探针 C/E；阴性对照 CASE-3/4/5 |
| ④ `governor=None` 且 `governance_dir=None` ⇒ 逐键一致（现有 5 条集成用例不许红） | 用例 8/9/10；全量 317 绿（T4b-2a 的 5 条集成用例在 `tests/integration/test_approval_chain.py`，全绿） |

**TASK §3 的 5 条要求逐条落地**：

| TASK §3 用例 | 落在哪 |
|---|---|
| ① fail-closed：无心跳 ⇒ `GovernanceBlocked`，M1 无新 run | 用例 1（+ 探针 A 的行数实证） |
| ② switch=off ⇒ 同样抛，无新 run | 用例 2/3（+ 探针 B 的行数实证） |
| ③ 放行 + 记账：`usage.jsonl` 有该 run 记录，`cost_micro_usd is None` | 用例 4（+ 探针 C 的账本原文） |
| ④ 墙钟超限透出，消息含 run_id | 用例 7（+ 探针 D 的异常原文） |
| ⑤ 向后兼容：键集与 `run_dispatch` 一致 | 用例 8（与 `run_dispatch` 同幂等键对照，**同 run_id**） |

---

## 5. 遗留 / 不确定 / 需要拍板

1. **「M1 里没有新 run」的证据口径** —— M1 **没有**「列出所有 run」的端点
   （`GET /runs` 是 405），所以本单用它的 **append-only 幂等日志 `runs.jsonl` 的行数**
   作证据（数据目录从 **M1 进程的命令行**里取，不猜路径）。
   **口径请脑确认**：若脑要求别的口径（例如数 `audit.jsonl`），改用例里那一个函数即可。
2. **只接了 `run_dispatch_guarded`，没接 `resolve_approval`** ——
   TASK §2 只点名 `run_dispatch_guarded`（且 Boundary 只许改 `v2/chain.py`，
   本单**没扩范围**）。**审批放行后跑的那次 worker（`resolve_approval` 里的
   `worker(str(prompt))`）目前不记账、不计墙钟**。
   **要不要接？** 若要，`resolve_approval` 也得加 `governor` / `governance_dir` 两个参数
   ⇒ 请脑拍板（可能要开 TASK-014b）。
3. **审批命中那条路（`needs_approval=True`）不记 usage** ——
   那条路**不跑 worker** ⇒ 没有 usage 可记。**符合预期**，但若脑觉得
   「建了 run 就该记一笔 0 用量」，需要另说（本单**没记**，因为「缺键不补 0 / 不造假数」）。
4. **`at` 用 UTC（`Z` 结尾），而事实日志的 `ts` 用本地时区**（`_now_iso()`，T3a 的既有行为，
   一个字没改）—— 两种时区口径并存是**有意的**（事实日志是本机流水，账本要跨机对账）。
   若脑要求统一，**改事实日志会影响 T3a/T3c 的既有断言** ⇒ 请脑拍板。
5. **`v2/governance/__init__.py` 仍未导出 `metrics`** ——
   本单在 `v2/chain.py` 里直接 `from .governance import metrics`（绕过顶层导出），
   **没有改 `__init__.py`**（Boundary 里没有它 ⇒ 手不动）。
   RESULT-013 §5 第 7 条的同一个问题，**仍未拍板**。
6. **`USAGE_KEY_ALIASES` 是链上的一次显式改名** ——
   dsh 报的键名与治理口径不同。若 dsh 以后改键名，这里要跟着改
   （**改名表集中在一处**，好改）。**不改名的后果已实测**（阴性对照 CASE-4：
   账本里 5 键全丢）。
7. **墙钟只覆盖 worker 那段** —— 起 M1 run（HTTP）的耗时**不计入**墙钟
   （任务书只点名「worker 前后采墙钟」）。若脑要求覆盖整个链（起 run + worker），
   需要扩 `_run_dispatch_core` 的计时范围。
8. **`usage.jsonl` 无轮转/上限**（同 RESULT-012 §6 第 5 条 / RESULT-013 §5 第 5 条）——
   只追加，长时间运行会无限增长。生产化要加轮转。

---

## 6. 建议下一步（**不在本单范围，手未执行**）

1. **TASK-014b（建议）**：把 `resolve_approval` 也接上治理
   （审批放行后的那次 worker 也要记账 + 计墙钟）。
2. **给 `v2/governance/__init__.py` 补 `metrics` 导出**（下一单 Boundary 里点名即可）。
3. **价格快照源**（`price_snapshot_id` 从 `stub` 变成真表）⇒ 才能把
   `cost_micro_usd` 从 `null` 变成真数。
4. **把治理闸接到真正的派单入口**（现在只有 `run_dispatch_guarded` 认 `governor`，
   谁来构造 `Governor`、谁来定期发心跳 —— **还没接线**）。
   这是 T6a 结论「`read_only` 只是闸门，真正拦写路径要消费方查 `can_start_run()`」的
   **消费方**落地的最后一环。
5. **`usage.jsonl` 轮转**（按大小或条数截断）。

---

## 7. 下次接着做什么（**写给下一轮的你**）

- **做到哪了**：T6b-2 已交付并全绿 —— `v2/chain.py`（治理接进链）
  + `tests/integration/test_governance_chain.py`（11 条）。
  全量 **317 passed**（既有 306 零红），drift exit 0，vendor 零改动，**未 commit**（提交归脑）。
- **下一步第一件事**：读本回执 §5 第 2、3、4、5 条 ——
  ① `resolve_approval` 侧的治理（建议 TASK-014b）；
  ② `v2/governance/__init__.py` 的 `metrics` 导出；
  ③ 用量账的 `at` 时区口径是否要与事实日志统一；
  ④ `USAGE_KEY_ALIASES` 的键名口径是否要跟 dsh 侧再对一次。
- **要绕开的坑**：
  * 本机 `Edit` 工具**不在权限白名单**（只有 `Read`/`Write`）⇒ 改已存在的文件必须
    **整份 `Write` 重写**（本单的 `v2/chain.py` 就是整份重写的）。
  * 写文件时**默认落 CRLF** ⇒ 与仓库 HEAD（LF）不一致 ⇒ **提交前要归一**
    （`var/t6b2_lf.py` 那套做法；**绝不对 `vendor/**` 做**）。
  * 复合命令（`cmd && echo`）会被权限拦 ⇒ 判据命令要**单独跑**；要拿退出码就用
    `python -c "import subprocess,sys; ..."` 包一层。
  * 本机控制台是 **GBK**，直接 print 中文会 `UnicodeEncodeError` ⇒
    **中文输出写进 UTF-8 文件**再读（`var/t6b2_probe.out` / `var/t6b2_negative.out`），
    控制台只打 ASCII 摘要。
  * `pytest tests -q` 要 **约 3 分 20 秒** ⇒ 会超过 Bash 工具的 120s 默认超时
    ⇒ 用 `run_in_background: true` 跑，再读输出文件。
  * 阴性对照脚本**必须先备份再改、且 `finally` 里还原**，还原后要核对内容一致
    （本单已做，见 §3.6 末两段）。
  * **阴性对照「放松了却没变红」是常态**，不是用例的错 —— 说明放松得不够深，
    要继续放松到行为真的变了（CASE-3 就是这么修的）。
  * 集成测试**真起 M1 JVM**（约 2.5 秒起一次）⇒ 本单 11 条共用模块级夹具，
    整模块约 3 秒。

---

*V2 · T6b-2 · 2026-11-05 · 手：Claude Code*
