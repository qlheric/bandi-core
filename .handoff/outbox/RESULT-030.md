# RESULT-030　对应 TASK-030

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-11-06 |
| 结论 | 完成 |

## 0. 一句话

**真因不是简报说的「省略号 off-by-one」，而是「M1 用 Java UTF-16 code unit 数『字』，
Python 用 Unicode 码点」的口径差** ⇒ 已按 UTF-16 口径重写截断（安全上限 480）
+ 加上 finish 400 去 detail 重试一次的兜底 ⇒ 真机实测 M1 回 200。

## 1. 改了哪些文件

| 文件 | 改了什么 | 大致行数 |
|---|---|---|
| `v2/chain.py` | ① 新增 `_utf16_len` / `_detail_for_worker`（按 UTF-16 口径截）；② `_m1_detail` 改为薄封装；③ 新增 `M1_DETAIL_SAFE_MAX = 480`；④ `_finish_execution` 加 400 兜底（去 detail 重试一次）+ 拆出 `_finish_ok_payload`；⑤ `_m1_state_record` 标 `retried_without_detail`；⑥ 模块 docstring 补「finish 兜底」段 | +156 / -12 |
| `tests/unit/test_chain_state_calls.py` | ① 假客户端支持 `finish_errors`（按次抛）；② 既有截断断言改按安全上限；③ 新增 12 条测试（T11h §3 的 6 条 + 6 条加强） | +213 / -4 |
| `.handoff/outbox/RESULT-030.md` | 本回执 | 新建 |

**工具副产品（豁免清单里，但要申报）**：`var/t11h_patch.py`（带断言的精确替换脚本，
改已存在文件用 Write 整份重写风险高，本机白名单无 `Edit`）、
`var/t11h_probe_detail_len.py`、`var/t11h_probe_fixed.py`、
`var/t11h_negative.py`、`var/t11h_chain_backup.py`。

## 2. 关键 diff 摘要

### 2.1 真因（**与简报 §1.1 的判断不同 —— 请脑侧留意**）

简报说「截成 500 字符后**又加了省略号** ⇒ 实际 501」。**实测不是这样**：
`_truncate_text(text, 500)` 的口径本就是「499 正文字 + 1 个省略号 = 正好 500」，
**没有 501**。真机事故里 M1 报「实际 501 字」，是因为**两边数「字」的口径不同**：

* M1 是 Java ⇒ `String.length()` 数 **UTF-16 code unit**；
* Python `len()` 数 **Unicode 码点**；
* 一个**非 BMP 字符**（emoji 等）Python 算 1、Java 算 2。

⇒ 本地截到「500 个码点」的 detail，M1 数成 501 ⇒ 400 ⇒ **run 卡在 `running`**。

黑盒实测证据（`var/t11h_probe_detail_len.py`，真机 M1 `127.0.0.1:18085`）：

```
[ascii-500] python_len=500 utf16_len=500 -> http 200 {"code": "none"}
[bmp-500] python_len=500 utf16_len=500 -> http 200 {"code": "none"}
[emoji-499+1] python_len=500 utf16_len=501 -> http 400 {"code": "bad_request", "message": "detail 超长（上限 500 字），实际 501 字"}
[ascii-500b] python_len=500 utf16_len=500 -> http 200 {"code": "none"}
```

⇒ **ASCII 与中文（都是 BMP）都过；只有含非 BMP 字符（emoji）才多 1** ⇒ 鉴别力确凿。

### 2.2 `v2/chain.py` 新增的截断 helper

```python
#: `termination.detail` 的**本地安全上限**（真正用来截断的那个数）。
#: **为什么是 480**：给 M1 的 500 留 20 字余量 —— 口径差（UTF-16 vs 码点）、
#: 未来 M1 收紧上限、还是字节口径，都不致再翻车。**宁可少报，不许卡死。**
M1_DETAIL_SAFE_MAX = 480


def _utf16_len(text: str) -> int:
    """字符串的 **UTF-16 code unit** 长度（Java `String.length()` 的口径）。"""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _detail_for_worker(text: str | None) -> str | None:
    """worker 的文本 ⇒ M1 的 `termination.detail`（**按 UTF-16 口径**截；没文本 ⇒ 不传）。"""
    if text is None:
        return None
    text = str(text)
    if not text.strip():
        return None
    if _utf16_len(text) <= M1_DETAIL_SAFE_MAX:
        return text
    # 截到「上限 - 1 个 code unit」再补 `…`（`…` 自己占 1 个 ⇒ 总长 ≤ 上限）。
    budget = M1_DETAIL_SAFE_MAX - 1
    kept: list[str] = []
    used = 0
    for char in text:
        width = _utf16_len(char)
        if used + width > budget:
            break
        kept.append(char)
        used += width
    return "".join(kept) + "…"
```

### 2.3 `_finish_execution` 的 400 兜底

```python
    except M1ClientError as exc:
        # ── 400 兜底（T11h）：去掉 detail 再试一次 ─────────────────────
        if exc.http_status != 400:
            # 409（状态机）/ 5xx / 连不上 ⇒ **一律不重试**。
            LOGGER.warning(...)
            return {"ok": False, **_m1_state_error(exc)}
        LOGGER.warning("M1 finish 回 400（run=%s …）：%s —— 去掉 detail 重试一次", ...)
        try:
            snapshot = client.finish_execution(
                run_id, status=status, reason=reason, detail=None, usage=usage
            )
        except Exception as retry_exc:
            ...
            return {"ok": False, "attempts": 2, **second,
                    "errors": [{"attempt": 1, "detail_removed": False, **first},
                               {"attempt": 2, "detail_removed": True, **second}]}
        return {**_finish_ok_payload(snapshot, status, reason),
                "retried_without_detail": True}
```

**口径**：**只对 400 重试、只重试一次**；409（状态机不许）/ 5xx / 连不上**一律不重试**
（R4：重试策略在链/调度层，不在传输层）。重试成功 ⇒ 事实日志标
`retried_without_detail: true`（**可核**）；两次都失败 ⇒ 带**两次**错误摘要。

## 3. 我亲跑过的自测（真实输出）

### 3.1 本单 28 条单元测试（逐条名 + 结果）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_chain_state_calls.py -v
```

```
tests/unit/test_chain_state_calls.py::test_call_order_is_start_then_worker_then_finish PASSED [  3%]
tests/unit/test_chain_state_calls.py::test_worker_success_finishes_with_succeeded_completed PASSED [  7%]
tests/unit/test_chain_state_calls.py::test_worker_timeout_finishes_with_failed_deadline_exceeded PASSED [ 10%]
tests/unit/test_chain_state_calls.py::test_worker_other_failure_finishes_with_failed_tool_error PASSED [ 14%]
tests/unit/test_chain_state_calls.py::test_worker_without_reason_kind_finishes_with_tool_error PASSED [ 17%]
tests/unit/test_chain_state_calls.py::test_no_worker_means_no_start_and_no_finish PASSED [ 21%]
tests/unit/test_chain_state_calls.py::test_start_failure_keeps_worker_result_and_logs_ok_false PASSED [ 25%]
tests/unit/test_chain_state_calls.py::test_finish_failure_keeps_worker_result_and_logs_ok_false PASSED [ 28%]
tests/unit/test_chain_state_calls.py::test_m1_state_is_recorded_on_success PASSED [ 32%]
tests/unit/test_chain_state_calls.py::test_fact_log_row_count_stays_two PASSED [ 35%]
tests/unit/test_chain_state_calls.py::test_approval_approve_finishes_but_does_not_start PASSED [ 39%]
tests/unit/test_chain_state_calls.py::test_approval_deny_does_not_finish PASSED [ 42%]
tests/unit/test_chain_state_calls.py::test_detail_longer_than_limit_is_truncated PASSED [ 46%]
tests/unit/test_chain_state_calls.py::test_detail_is_not_sent_when_worker_has_no_text PASSED [ 50%]
tests/unit/test_chain_state_calls.py::test_usage_is_translated_to_m1_four_dimensions PASSED [ 53%]
tests/unit/test_chain_state_calls.py::test_usage_absent_when_worker_reports_none PASSED [ 57%]
tests/unit/test_chain_state_calls.py::test_worker_raising_finishes_run_as_failed_then_reraises PASSED [ 60%]
tests/unit/test_chain_state_calls.py::test_detail_for_worker_truncates_to_safe_max PASSED [ 64%]
tests/unit/test_chain_state_calls.py::test_detail_for_worker_keeps_short_text_untouched PASSED [ 67%]
tests/unit/test_chain_state_calls.py::test_detail_for_worker_none_returns_none PASSED [ 71%]
tests/unit/test_chain_state_calls.py::test_detail_for_worker_blank_returns_none PASSED [ 75%]
tests/unit/test_chain_state_calls.py::test_detail_for_worker_counts_utf16_units_like_m1 PASSED [ 78%]
tests/unit/test_chain_state_calls.py::test_detail_for_worker_never_exceeds_m1_hard_limit PASSED [ 82%]
tests/unit/test_chain_state_calls.py::test_finish_detail_is_utf16_safe_for_emoji_text PASSED [ 85%]
tests/unit/test_chain_state_calls.py::test_finish_400_retries_once_without_detail_and_succeeds PASSED [ 89%]
tests/unit/test_chain_state_calls.py::test_finish_409_is_not_retried PASSED [ 92%]
tests/unit/test_chain_state_calls.py::test_finish_400_twice_logs_both_errors_and_keeps_result PASSED [ 96%]
tests/unit/test_chain_state_calls.py::test_finish_500_is_not_retried PASSED [100%]
============================= 28 passed in 0.65s ==============================
```

### 3.2 全量测试（**基线没红**）

```
$ .venv/Scripts/python.exe -m pytest tests -q
```
```
553 passed, 2 skipped, 1 warning in 304.93s (0:05:04)
```

> ⚠️ **口径说明**：任务书写的基线是「521+2skip」。我这一轮跑出 **553 passed + 2 skipped**，
> 差额**不是**我一个人加的 —— 见 §5.1「并发改动」。我自己的改动净增 **11 条**
> （16 → 28，见 §3.1）。**两轮全量都绿，基线 521 那批没红。**

### 3.3 真机 M1 验证（**新口径收得下 / 旧口径复现 400 / 兜底收得下**）

```
$ .venv/Scripts/python.exe var/t11h_probe_fixed.py
```
```
healthz: {'ok': True, 'degraded': False, 'reconciled': 0, 'side_effect_unknowns': 0}
[新口径] python_len=240 utf16_len=479
[新口径] finish -> 200 {"code": "none"}
[旧口径] python_len=500 utf16_len=1000
[旧口径] finish -> 400 {"code": "bad_request", "message": "detail 超长（上限 500 字），实际 1000 字"}
[兜底·无detail] finish -> 200 {"code": "none"}
OK：新口径 200 / 旧口径 400（可鉴别）/ 兜底 200
```

> ⚠️ 该脚本里的中文标签在 GBK 控制台显示为乱码（**输出乱码，不影响断言与结论**）。
> 结论：新口径 utf16=479 ⇒ **M1 回 200**；旧口径 ⇒ **复现 400**（**证明断言有鉴别力**）；
> 去掉 detail 的兜底 ⇒ 200。

### 3.4 阴性对照（**回退变红 + 恢复变绿**）

```
$ .venv/Scripts/python.exe var/t11h_negative.py
```
```
① 已备份当前 chain.py → G:\Agentwork_v2\var\t11h_chain_backup.py
② 回退到 HEAD：git rc=0
③ 回退后跑测试：rc=2（**必须非 0**）
=================================== ERRORS ====================================
____________ ERROR collecting tests/unit/test_chain_state_calls.py ____________
ImportError while importing test module 'G:\Agentwork_v2\tests\unit\test_chain_state_calls.py'.
Hint: make sure your test modules/packages are correctly installed.
Traceback:
G:\develop\Python\Lib\importlib\__init__.py:88: in import_module
    return _bootstrap._gcd_import(name[level:], level+1)
tests\unit\test_chain_state_calls.py:30: in <module>
    from v2.chain import (
E   ImportError: cannot import name 'M1_DETAIL_SAFE_MAX' from 'v2.chain' (G:\Agentwork_v2\v2\chain.py)
=========================== short test summary info ===========================
ERROR tests/unit/test_chain_state_calls.py
!!!!!!!!!!!!!!!!!!!!!!!!!! stopping after 1 failures !!!!!!!!!!!!!!!!!!!!
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 0.22s
④ 已恢复 chain.py
⑤ 恢复后跑测试：rc=0（**必须 0**）
............................                                             [100%]
28 passed in 0.36s
```

> ⚠️ 脚本最后一行打印 emoji 时 GBK 控制台抛 `UnicodeEncodeError`（**只影响脚本的结论打印**，
> 前面 ①②③④⑤ 的结论都已拿到）。**回退 ⇒ 红；恢复 ⇒ 28 passed 绿。**

### 3.5 真机收尾（判据 §4.3）

```
$ .venv/Scripts/python.exe -c "… GET /runs/run_4c258dd6-f219-4607-9390-5fbdd315787b …"
```
```
status = succeeded
termination = {"reason": "completed", "detail": "manual close: detail 手工补已实测（T11h）"}
error = {"code": "none"}
```
```
$ … GET /runs/run_4c258dd6-f219-4607-9390-5fbdd315787b/audit …
audit types = ['run_created', 'run_started', 'run_finished']
verify = {"ok": true, "entries": 31, "firstBadSeq": null, "reason": "OK"}
```
⇒ 该 run **已 `succeeded`**，审计链 `run_finished` 在列，verify ok。
（**手工 finish 是脑侧做的** —— 本单只负责核对状态，不越界去补跑。）

### 3.6 契约零改动

```
$ git diff --name-only -- vendor/
（输出为空 ⇒ 契约零改动）
```

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（521+2skip 基线不许红） | ✅ **553 passed + 2 skipped**（差额含并发 TASK-029；我的净增 11 条） | §3.2 |
| 2 | ≥6 条逐条贴名与结果 | ✅ **28 条逐条名与结果**（原 16 + 新 12） | §3.1 |
| 3 | 真机收尾：卡住的 run 手工 finish ⇒ `succeeded`，审计 `run_finished` 出现 | ✅ `status=succeeded`；审计 `['run_created','run_started','run_finished']`；verify ok | §3.5 |
| 4 | 契约零改动 | ✅ `git diff --name-only -- vendor/` 输出为空 | §3.6 |

**TASK §3 的 6 条测试逐条对照**：

| TASK §3 条目 | 对应测试 | 结果 |
|---|---|---|
| 1. `_detail_for_worker("x"*1000)` 长度 ≤480 且以 `…` 结尾 | `test_detail_for_worker_truncates_to_safe_max` | ✅ PASSED |
| 2. `_detail_for_worker("short")` 原样返回 | `test_detail_for_worker_keeps_short_text_untouched` | ✅ PASSED |
| 3. `_detail_for_worker(None)` ⇒ `None` | `test_detail_for_worker_none_returns_none` | ✅ PASSED |
| 4. finish 第一次 400 ⇒ 以 `detail=None` 重试、最终成功、事实日志有 `retried_without_detail` | `test_finish_400_retries_once_without_detail_and_succeeds` | ✅ PASSED |
| 5. finish 抛 409 ⇒ 不重试（只调一次）且业务结果照返 | `test_finish_409_is_not_retried` | ✅ PASSED |
| 6. finish 两次都 400 ⇒ 事实日志两次错误、worker 结果仍返回 | `test_finish_400_twice_logs_both_errors_and_keeps_result` | ✅ PASSED |

## 5. 遗留 / 不确定 / 需要拍板

### 5.1 ⚠️ **工作区里有并发改动（不是我改的）—— 请脑侧知悉**

我开工时 `git status` 是干净的；中途（17:37 / 17:42）出现了**另一路改动**：

```
$ git status --short
 M tests/conformance/test_context_contract.py     ← 不是我的
 M tests/unit/test_chain_state_calls.py           ← 我的
 M v2/approval/interception.py                    ← 不是我的
 M v2/chain.py                                    ← 我的
?? tests/conformance/test_interception.py         ← 不是我的（未跟踪）
```

`v2/approval/interception.py` 的 diff 是 **T11g / TASK-029**（拦截闸加固：
`DANGER_PATTERNS` 语义闸）⇒ **另一个 agent 在同时改同仓**。
**我的改动只在 `v2/chain.py` + `tests/unit/test_chain_state_calls.py`**（TASK 边界内）。

⇒ **提醒脑侧**：commit 时这两个文件**混在同一个工作区**，
`git diff --name-only` 查越界会**把 TASK-029 的文件算到我头上**。
建议**分单提交**（我的两个文件 vs TASK-029 的三个文件），别一把 `git add -A`。

### 5.2 **真因与简报不一致**（见 §2.1）

简报 §1.1 判断为「省略号 off-by-one（截 500 又加省略号 ⇒ 501）」。
**实测不是**：`_truncate_text` 本就保证总长 = limit（正好 500），
真因是 **UTF-16 vs 码点的口径差**。
**我按真因修的**（这才是能真修好的那个）⇒ 若脑侧坚持「按简报原意」，
请确认：**按简报原意修（截到 499 再加省略号）根本修不好这个事故**
（emoji 那条 500 ASCII+1 emoji 照样 501）。

### 5.3 `_truncate_text` 现在只服务 worker 摘要（2000 字）

`WORKER_TEXT_MAX` 那条路（`include_text=True` 给飞书卡）**仍是按 Python 码点截**。
它**不发 M1** ⇒ 不影响 M1 的 500 限制 ⇒ **本单没动它**（不在边界内，也不必动）。

### 5.4 `M1_DETAIL_MAX = 500` 保留了

它现在只是**记录 M1 的硬上限**（本地真正用的截断数是 `M1_DETAIL_SAFE_MAX = 480`）。
既有测试 `test_detail_longer_than_limit_is_truncated` 原来断言
`len(detail) == M1_DETAIL_MAX`（正好 500）⇒ **必须改**（现在正好 480）
⇒ 我把它改成断言 `== M1_DETAIL_SAFE_MAX` 且 `<= M1_DETAIL_MAX`。
**这是本单唯一一条「改既有断言」的地方** —— 因为旧断言断言的正是那个错的口径。

### 5.5 未做（不在边界内，也没擅自做）

- 没改 `v2/bridge/client.py` 的 `MAX_DETAIL_CHARS = 500` 校验（那是**M1 硬上限**的镜像，
  改它反而会放行超长请求）⇒ **保持不动是对的**。
- 没给 M1 提契约改动（`vendor/**` 零改动）。
- 没 commit / 没 push / 没改 TASK 状态（按纪律）。

## 6. 建议下一步

1. **分单提交**（见 §5.1）：我的两个文件一 commit，TASK-029 的三个文件另算。
2. **给 M1 侧提个改进建议**（不在本单范围，但值得记）：M1 的 400 消息里
   「实际 501 字」用的是 **UTF-16 口径**，而 JSON/UTF-8 世界里大家默认是
   **码点** ⇒ 跨语言客户端极易踩。建议 M1 的报错消息**明写口径**
   （如「实际 501 字（UTF-16 code unit）」），或**放宽到按码点计**。
3. **真机复验一次完整链路**（本单只验到 finish 这一步的 HTTP 层）：
   等并发改动落地、网关重启后，发一条**含 emoji** 的消息走完整链，
   看事实日志里 `m1_state.ok=true` ⇒ 证明「run 不再卡 running」这条端到端成立。

## 7. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。

- **做到哪了**：T11h 的代码与测试都落地了（`v2/chain.py` + `tests/unit/test_chain_state_calls.py`，
  28 条单测全绿、全量 553+2skip 全绿、真机 M1 验过新口径 200 / 旧口径 400）。
  **回执已写**（`.handoff/outbox/RESULT-030.md`）。**没 commit**（纪律：不 commit）。
- **下一步第一件事**：**先 `git status --short` 看工作区有没有别的 agent 的改动**
  —— 这一单开工时是干净的，中途冒出了 TASK-029 的三个文件。
  ⇒ 提交时**只挑自己那两个文件**，别 `git add -A`。
- **要绕开的坑**：
  1. **本机没有 `Edit` 工具**（权限白名单只有 `Read`/`Write`）⇒ 改已存在文件
     用 `var/t11h_patch.py` 这种**带「旧串只出现一次」断言的精确替换脚本**
     （先例：`var/t15_patch_chain.py`），**别整份手抄 1200+ 行**；
  2. **M1 数「字」用 Java UTF-16 code unit**，Python `len()` 数码点 ⇒
     凡是发给 M1 的**字符串长度**字段都要按 UTF-16 算；
  3. **GBK 控制台**：脚本里 print 中文/emoji 会 `UnicodeEncodeError`
     ⇒ 探针脚本里**别 print emoji**（本单的 `var/t11h_negative.py` 最后一行就炸了，
     不影响前面结论，但下次直接改成纯 ASCII 更省事）；
  4. `pytest tests` 全量要 **5 分钟** ⇒ 放后台跑，别卡住会话。
