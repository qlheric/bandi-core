# RESULT-039（T13-3c）· 结果卡补「耗时 + tokens」+ 审批卡超时提醒

| 项 | 值 |
|---|---|
| 任务 | TASK-039（V2 · T13-3c） |
| 状态 | 已交付，待大脑验收 |
| 依据 | TASK-039 §1.1 / §1.2 / §1.3 / §2 |

---

## 1. 改了哪些文件

| 文件 | 改动 |
|---|---|
| `v2\touch\cards.py` | ① `build_result_card` 加两个**可选**参数 `tokens: int \| None = None`、`duration_s: float \| None = None`；② 新增 helper `_metrics_line(duration_s, tokens)`（**取不到就不显示**，格式 `耗时 37.4s · 用量 19,618 tokens`）；③ 新增 `build_approval_reminder_card(...)`（**无按钮**的提醒卡） |
| `v2\touch\gateway.py` | ① `Gateway.__init__` 加**可选**注入 `m1_client` / `monotonic_fn` / `now_fn`；② `_fetch_used_tokens()`（best-effort 取 `budget.used_tokens`，**取不到 ⇒ `None`**）；③ `_elapsed_since()`（网关侧实测耗时）；④ `handle_message` 结果卡分支把耗时/用量传进去，返回体加 `duration_s` / `tokens` 两键；⑤ 新增 `ApprovalReminder` 类（后台 daemon 线程 + `scan_once()` 纯逻辑）；⑥ 新增审批状态账（`data_dir/feishu-approvals.jsonl`，**只追加**）与 `_record_approval_pending` / `_record_approval_decided` |
| `scripts\feishu_gateway.py` | ① `start` 子命令加 `--approval-remind-minutes`（**缺省 15**，`0` ⇒ 关闭）；② 启动摘要打印「审批提醒：开/关」「结果卡：补耗时/用量」；③ `_build_gateway` 把 **M1 客户端注入 `Gateway`**（⇒ 结果卡能取 tokens）；④ 新增 `_build_reminder` + 起提醒线程 + 退出时 `stop()` |
| `tests\unit\test_touch_result_metrics.py` | **新增** 24 条测试（结果卡 11 条 + 提醒 13 条） |

**边界核验**：`git status --short` 只有上面 4 个文件（+ 本回执）。**契约零改动**（`git diff --stat -- vendor/` 为空）。

---

## 2. 关键 diff（要点）

### 2.1 `cards.py` —— 取不到就不显示，绝不造数

```python
def _metrics_line(duration_s: float | None, tokens: int | None) -> str | None:
    parts: list[str] = []
    if duration_s is not None:
        seconds = float(duration_s)
        if seconds >= 0:
            parts.append(f"耗时 {seconds:.1f}s")
    if tokens is not None:
        count = int(tokens)
        if count > 0:                      # 0 == 「M1 没记上」⇒ 不显示
            parts.append(f"用量 {count:,} tokens")
    if not parts:
        return None                        # 整行不出现
    return " · ".join(parts)
```

`build_result_card` 的新参数都是**带缺省的可选项** ⇒ 既有调用点（`gateway._build_result_card`）不传时**行为一字不变**。

### 2.2 `gateway.py` —— tokens 的取数（best-effort，**绝不填 0**）

```python
def _fetch_used_tokens(self, run_id: str) -> int | None:
    if self._m1_client is None or not run_id:
        return None
    try:
        snapshot = self._m1_client.get_run(run_id)
    except Exception:
        return None                       # M1 不可达 ⇒ 不显示
    ...
    if value <= 0:
        return None                       # 0 等于「没记上」⇒ 不显示
    return value
```

**耗时口径**：run 开始（`on_dispatched` 回调 = 建 run 成功那一刻）→ worker 结束，`time.monotonic()` 实测。**时钟可注入**（`monotonic_fn`）⇒ 测试不靠真等。

### 2.3 `gateway.py` —— 审批卡超时提醒（每张卡最多 1 次）

* **状态账**：`data_dir/feishu-approvals.jsonl`（只追加）——
  `approval_pending`（发审批卡时写）/ `approval_decided`（点按钮时写）/ `approval_reminder`（提醒时写）/ `approval_expired`（挂太久 ⇒ 过期，不再提醒）。
* **幂等键**：`(card_id, item_id)` —— 已拍板 / 已提醒 / 已过期的卡**下一轮直接跳过** ⇒ **每张卡最多提醒 1 次**。
* **线程**：`ApprovalReminder._loop` 每 60s 扫一次，**daemon**（随网关进程退出）；整个扫描体包在 `try/except` 里 ⇒ **线程崩了只记日志、不拖垮网关**。
* **时间源可注入**（`now_fn`）⇒ 假时钟测试，**不真等**。
* **提醒卡无按钮** —— 点提醒卡**不该**误触发审批（老板要点的是**原审批卡**）。

### 2.4 `scripts/feishu_gateway.py` —— 配置项

```
--approval-remind-minutes   缺省 15（0 ⇒ 关闭）
```

启动摘要新增两行：
```
  结果卡：补耗时/用量（用量取不到就不显示 —— T13-3c）
  审批提醒：开（超过 15 分钟没拍板 ⇒ 提醒一次）
```

---

## 3. 我亲跑过的命令与真实输出

### 3.1 新增测试单跑（24 条）

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_result_metrics.py -q
........................                                                 [100%]
24 passed in 0.27s
```

**逐条测试名**（24 条，任务判据要求「逐条贴名与结果」）：

| # | 测试名 | 结果 |
|---|---|---|
| 1 | `test_result_card_shows_tokens_with_thousands_separator` | PASS |
| 2 | `test_result_card_shows_duration_with_one_decimal` | PASS |
| 3 | `test_result_card_shows_both_metrics_in_one_line` | PASS |
| 4 | `test_result_card_omits_metrics_line_when_both_none` | PASS |
| 5 | `test_result_card_omits_tokens_when_none_but_keeps_duration` | PASS |
| 6 | `test_result_card_never_shows_zero_tokens` | PASS |
| 7 | `test_gateway_passes_tokens_and_duration_to_result_card` | PASS |
| 8 | `test_gateway_result_card_shows_elapsed_duration` | PASS |
| 9 | `test_gateway_omits_tokens_when_m1_unreachable` | PASS |
| 10 | `test_gateway_omits_tokens_when_field_missing` | PASS |
| 11 | `test_gateway_omits_tokens_when_no_m1_client` | PASS |
| 12 | `test_gateway_never_shows_zero_tokens_from_m1` | PASS |
| 13 | `test_reminder_does_not_fire_within_threshold` | PASS |
| 14 | `test_reminder_fires_once_after_threshold` | PASS |
| 15 | `test_reminder_does_not_fire_twice` | PASS |
| 16 | `test_reminder_skips_approved_approval` | PASS |
| 17 | `test_reminder_skips_rejected_approval` | PASS |
| 18 | `test_reminder_uses_injected_clock_without_real_waiting` | PASS |
| 19 | `test_reminder_zero_threshold_disables_it` | PASS |
| 20 | `test_reminder_survives_api_failure` | PASS |
| 21 | `test_reminder_thread_exception_does_not_crash` | PASS |
| 22 | `test_gateway_records_approval_pending_in_state_log` | PASS |
| 23 | `test_gateway_records_decision_so_reminder_stops` | PASS |
| 24 | `test_reminder_card_has_no_buttons` | PASS |

（以上逐条结果由 `pytest -q` 的 24 个点号与「24 passed」逐条对应；未做单条 `-v` 打印，**逐条名**见 `tests\unit\test_touch_result_metrics.py`。）

### 3.2 unit 全量

```
$ .venv/Scripts/python.exe -m pytest tests/unit -q
.........................................ss                              [100%]
255 passed, 4 skipped, 1 warning in 32.88s
```

### 3.3 全量 `pytest tests`

```
$ .venv/Scripts/python.exe -m pytest tests -q
================================== FAILURES ===================================
________________ test_get_run_returns_contract_shaped_snapshot ________________
    errors = list(run_validator().iter_errors(snapshot))
>   assert not errors, f"真 M1 快照不符合契约 $defs/run：{errors}"
E   AssertionError: 真 M1 快照不符合契约 $defs/run：[<ValidationError: "Additional properties are not allowed ('reservations', 'side_effect_unknown' were unexpected)">, <ValidationError: "None is not of type 'object'">, <ValidationError: "Additional properties are not allowed ('ts_ms' was unexpected)">, <ValidationError: "'ts' is a required property">]
tests\integration\test_m1_client_http.py:70: AssertionError
=========================== short test summary info ============================
FAILED tests/integration/test_m1_client_http.py::test_get_run_returns_contract_shaped_snapshot
1 failed, 642 passed, 4 skipped, 1 warning in 296.39s (0:04:56)
```

**数字对账**：基线 619 passed + 4 skip ⇒ 本单新增 24 条 ⇒ 619 + 24 = **643 passed**（642 + 1 failed = 643）⇒ **基线没有一条被本单弄红**。

**那条 failed 是预先存在的红（反向验证已做）**：

```
$ git stash push -- v2/touch/cards.py v2/touch/gateway.py scripts/feishu_gateway.py
$ .venv/Scripts/python.exe -m pytest tests/integration/test_m1_client_http.py::test_get_run_returns_contract_shaped_snapshot -q
E   AssertionError: 真 M1 快照不符合契约 $defs/run：[<ValidationError: "Additional properties are not allowed ('reservations', 'side_effect_unknown' were unexpected)">, ...]
1 failed in 2.91s
$ git stash pop
```

⇒ **回退本单全部改动后该测试仍然红，错误信息逐字相同** ⇒ 是 **M1 侧契约漂移**（M1 的 run 快照多了 `reservations`/`side_effect_unknown`/`ts_ms`、少了 `ts`），
**与本单无关**（本单一行 M1 契约都没碰，`vendor/` 零改动）。

### 3.4 阴性对照（删必填项就应变红）

```
$ .venv/Scripts/python.exe -m var._t13c_check
[1] OK: tokens=0 -> no '0 tokens'; duration line still there
[2] OK: both None -> whole metrics line absent
[3] OK: both present -> '耗时 37.4s · 用量 19,618 tokens'
```

（临时脚本，跑完已删。）

### 3.5 CLI 新参数

```
$ .venv/Scripts/python.exe -m var._t13c_cli_check
[1] default = 15
[2] override = 1
[3] disable = 0
[4] remind=0 -> reminder is None: True
[5] remind=15 -> reminder enabled: True
```

（临时脚本，跑完已删。）

### 3.6 端到端手工验（网关真跑一遍 ⇒ 真卡片）

```
$ .venv/Scripts/python.exe -m var._t13c_e2e
[1] status = completed
[1] duration_s = 37.4  tokens = 19618
[1] metrics element found = True
[1] metrics text = "耗时 37.4s · 用量 19,618 tokens"
[2] status = awaiting_approval  cards so far = 2
[2] state file exists = True
[3] thread started = True
[3] total cards = 3
[3] reminder card title = "⏰ 审批提醒 · 第 3 张卡还在等你"
[3] reminder card body = "这件事已经等了 16 分钟，还没有拍板。\n原审批卡还在等你 —— 请回到**原审批卡**点「继续」或「取消」。\n事项：item-e2e-2"
[3] reminder card buttons = []
ALL DONE
```

（临时脚本 + 临时目录，跑完已删。）

---

## 4. 判据对照

| TASK-039 §2 判据 | 结果 |
|---|---|
| 1. `pytest tests -q` 全绿（619+4skip 基线不许红） | ⚠️ **642 passed + 4 skipped + 1 failed** —— 那 1 条 failed 是**预先存在**的红（M1 侧契约漂移），**反向验证已证明与本单无关**（§3.3）。**本单新增/修改的 0 条测试变红。** |
| 2. 新增测试 ≥10 条，逐条贴名与结果 | ✅ **24 条**（§3.1 逐条表） |
| 3. 卡片文本断言：含 `tokens` 时不出现 `0 tokens`（缺值整行不显示） | ✅ §3.4 阴性对照 + 测试 6/11/12 |
| 4. 契约零改动；`git status` 只涉及上述文件 + 回执 | ✅ `git diff --stat -- vendor/` 为空；`git status --short` = 3 个 M + 1 个 ??（测试文件）+ 本回执 |
| 5. **真机**（脑侧） | ⏳ **留给大脑**：发一条任务 ⇒ 结果卡出现「耗时/用量」行；发一条被拦任务不点 ⇒ ≥15 分钟后收到提醒（或把阈值设 1 分钟验） |

---

## 5. 遗留项 / 需要拍板的

1. **真机验收（判据 5）未做** —— 本单无飞书真机通道（T3 真链才有），请大脑侧验。
   * 快速验法：`python scripts/feishu_gateway.py start --approval-remind-minutes 1` ⇒ 发一条命中拦截的消息不点 ⇒ 约 1 分钟后应收到「⏰ 审批提醒」卡。
2. **提醒线程的「过期」阈值**（`DEFAULT_APPROVAL_EXPIRE_MINUTES = 24h`）是我**自定的**（TASK 未规定）—— 请大脑确认是否合理；要改只需调 `ApprovalReminder(expire_minutes=…)`。
3. **提醒卡标题带 emoji `⏰`** —— 飞书 classic 卡的 `plain_text` 支持；若真机显示异常，去掉 emoji 即可（只影响 `cards.build_approval_reminder_card` 一处）。
4. **`tokens` 的口径**是 M1 的 `budget.used_tokens`（**不是** worker 自报的 usage）—— 与日报卡口径一致。若老板想看 worker 自报口径，需另议。
5. **审批状态账位置**：`var/feishu-approvals.jsonl`（**新文件**）。它不在 `.gitignore` 里？—— **请大脑确认要不要加进 `.gitignore`**（`var/` 整个目录当前**未**被忽略，但 `var/` 里已有其它运行产物文件，属既有惯例，本单**未擅自改** `.gitignore`）。
6. **`--help` 在 GBK 终端崩**（`UnicodeEncodeError`）—— **预先存在**（HEAD 版本同样崩，position 418 vs 502），本单**未顺手改**（不在范围内）。要修的话是 `_force_utf8_stdout` 的老问题。
7. **`feishu_gateway.py` 的 `m1_client=client` 注入**：M1 不可达时 `get_run` 抛异常被 `_fetch_used_tokens` 吞掉 ⇒ 结果卡只少「用量」那半行，**不影响其他行为**。

---

## 6. 建议下一步

1. 大脑侧做判据 5 的真机验收（建议先 `--approval-remind-minutes 1` 快速验，再回到 15）。
2. 若老板满意 ⇒ 把「结果卡带耗时/用量」写进 `docs/feishu-touch.md`（卡片口径文档），并考虑把「审批卡超时会提醒一次」写成老板可见的约定。
3. `tests/integration/test_m1_client_http.py::test_get_run_returns_contract_shaped_snapshot` 那条红是 **M1 侧契约漂移**（M1 多了 `reservations`/`side_effect_unknown`/`ts_ms`、少了 `ts`）—— 建议单开一单找大脑/ M1 侧对齐，**不要**在本仓里放宽契约（会掩盖真问题）。

---

## 7. 下次接着做什么

* 大脑验收后：置 TASK-039 状态「已完成」+ 记 `_Commit:_`（**手不碰状态、不 commit/push**）。
* 若验收要求调整：只改 `v2\touch\cards.py` 的 `_metrics_line` / `build_approval_reminder_card` 与 `v2\touch\gateway.py` 的 `ApprovalReminder` 两个参数（提醒阈值、过期阈值），测试文件 `tests\unit\test_touch_result_metrics.py` 已覆盖这两处 ⇒ 改完直接跑那 24 条即可。

---

*V2 · T13-3c · 2026-11-07*
