# RESULT-047（V2；T17a）· 运行账治理：去重表内存化 + 按日轮转 + 控制台健康缓存

| 项 | 值 |
|---|---|
| 状态 | 待验收（手已完工，未 commit / 未 push） |
| 日期 | 2026-11-08 |
| 需求来源 | 2026-11-08 代码审查待办 1/2/3；T16a-verdict 拍板「健康探测 30 秒缓存：接受」 |
| 基线 | `pytest tests -q` ⇒ **758 passed, 4 skipped** |
| 完工 | `pytest tests -q` ⇒ **788 passed, 4 skipped**（新增 30 条） |

## 1. 改了哪些文件

| 文件 | 性质 | 改了什么 |
|---|---|---|
| `v2/touch/rotation.py` | **新增** | 轮转工具：`rotate_if_needed` / `prune_old_backups` / `RotateResult` |
| `v2/touch/gateway.py` | 改 | 去重键**进程内缓存**（`_seen`）+ 去重表/审批账**轮转** |
| `v2/console/server.py` | 改 | 新增 `ProcessProbeCache`（30 秒缓存）+ `/api/health` 带 `cached`/`age_s` |
| `scripts/feishu_gateway.py` | 改 | `--keep-days` 参数（轮转备份保留天数）+ 启动摘要一行 |
| `tests/unit/test_touch_rotation.py` | **新增** | 14 条轮转单测 |
| `tests/unit/test_touch_gateway.py` | 改 | 追加 9 条（内存化 + 轮转） |
| `tests/unit/test_console_server.py` | 改 | 追加 7 条（健康缓存） |
| `README.md` | 改 | 新增「运行账轮转（T17a）」一节（含**轮转后重启只判新文件**的警告） |

**边界自检**：TASK-047 的 `_Boundary:_` 列出的文件**全部覆盖**，
**且没有动**边界外的业务文件（`vendor/**` 零改动、`v2/console/index.html` 未改、
`v2/touch/cards.py` 未改）。

> ⚠️ **一处需要脑侧裁定的越界**：`README.md` **不在** `_Boundary:_` 的列表里，
> 但 TASK-047 §2.2 正文**明确点名**要求
> 「需在 README 注明『轮转后重启只判新文件』」⇒ 本单**按正文执行**改了 README。
> 改动内容**只有**「运行账轮转（T17a）」一节（17 行，含表格 + 4 条要点），
> **没动** README 其它任何一行。**若脑侧认为 README 也算禁区，请下单调回即可**
> （回退代价：那条「重启只判新文件」的警告就只剩本回执 §8 里的一段）。

## 2. 关键 diff（摘要）

### 2.1 `v2/touch/rotation.py`（新，纯函数 + 少量 IO）

```python
def rotate_if_needed(path, *, max_bytes, keep_days, now) -> RotateResult
```

* **超限** ⇒ `os.replace`（**原子改名**）成 `<原名>.YYYY-MM-DD.<n>.bak`，
  再建一个**空文件**接着写；同日撞名 ⇒ `<n>` 递增（**不覆盖旧备份**）。
* **清理** ⇒ 删掉 `keep_days` 之前的 `.bak`（按**日期**比，认不出日期的**保留**）。
* **原子性** ⇒ 改名失败 ⇒ **原文件原封不动**（返回 `rotated=False`）。
* **不崩** ⇒ 路径不存在 / 是目录 / 列表目录失败 ⇒ 返回「没轮转」，不抛。
* 参数语义：`max_bytes<=0` ⇒ **关闭轮转**；`keep_days<=0` ⇒ **不删备份**。

### 2.2 `v2/touch/gateway.py`（去重表内存化）

```python
self._seen: set[str] | None = None   # None = 还没加载（懒加载）
```

* `_seen_keys()` ⇒ **第一次**一次性读全文件进集合；之后**直接返回内存集合**（**不读盘**）。
* `_append_keys()` ⇒ 追加前**先轮转**（8MB / 7 天），写完**同步 `self._seen.update(keys)`**
  ⇒ 新键**立即**能判重。
* 轮转参数**可注入**（`dedupe_rotate_max_bytes` / `approval_rotate_max_bytes` /
  `rotate_keep_days`）⇒ 单测能用小阈值触发，不用造 8MB 文件。

### 2.3 `v2/touch/gateway.py`（审批账轮转）

* `_record_approval_pending` / `_record_approval_decided` ⇒ 追加前轮转（**2MB / 7 天**）。
* **`ApprovalReminder`（提醒线程）写的 reminder/expired 记录也轮转**
  —— 审批状态账是**同一个文件**，只给网关加轮转的话，提醒线程那部分不受控。

### 2.4 `v2/console/server.py`（健康缓存）

```python
class ProcessProbeCache:            # ttl_s=30.0，now_fn 可注入
    def get(self) -> tuple[dict, bool, float]:   # (结果, 是否命中, 缓存年龄秒)
```

* 挂**在 `ConsoleApp` 上**（`get_probe_cache()` 懒建）⇒ **跨请求共享**。
* 命中 ⇒ **不起 PowerShell**；过期 ⇒ 重探。
* **探测失败也缓存**（结果就是「不知道」）⇒ 免得每 10 秒重试打爆本机。
* `/api/health` 响应新增 `cached: bool` 与 `age_s: float`。
* **时间源用 `time.monotonic`**（不是墙钟）⇒ 系统改时间不会让缓存失效。

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试

```
$ .venv/Scripts/python.exe -m pytest tests -q
788 passed, 4 skipped, 1 warning in 356.48s (0:05:56)
```

（基线 758 passed + 4 skipped ⇒ **没有一条红的**，净增 30 条。）

### 3.2 判据 3：10,000 条去重键（加载后判重不读盘、总耗时 < 100ms）

```
$ .venv/Scripts/python.exe var/judge_047.py
======================================================================
判据 3: 10,000 条去重键 -- 加载后判重不读盘、总耗时 < 100ms
======================================================================
键总数          : 10000
加载时读盘次数  : 1
加载后判重读盘  : 0   <- 判据要求 0
总耗时          : 26.16 ms   <- 判据要求 < 100ms

======================================================================
判据 3b: 内存化前后对比（同一份 1 万行账本）
======================================================================
[改前] 每条消息读一次全文件 : 读盘 1 次 / 一次判重 10.71 ms
[改后] 首次加载后 O(1) 命中 : 读盘 0 次 / 一次判重 0.005 ms
结论: 读盘次数 1 -> 0（之后恒为 0）
```

### 3.3 判据 4：控制台页面 10 秒轮询 3 次 ⇒ 只探测 1 次

```
======================================================================
判据 4: 控制台页面 10 秒轮询 3 次 -> 只探测 1 次
======================================================================
第 1 次 (t=0s): 探测累计 1 次, cached=False, age=0.0s
第 2 次 (t=10s): 探测累计 1 次, cached=True, age=10.0s
第 3 次 (t=20s): 探测累计 1 次, cached=True, age=20.0s
结论: 轮询 3 次 -> 探测 1 次（判据要求 1 次）
```

（另有一条**真 HTTP** 的端到端用例 `test_health_page_polling_three_times_probes_once`
起真服务器、连打 3 次 `/api/health` ⇒ 探测计数 1。）

### 3.4 判据 5：契约零改动 + 制度红线

```
$ .venv/Scripts/python.exe scripts/verify.py
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 37 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 46 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 31）
[OK] conformance conformance 全绿（357 passed in 11.78s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_81259663-3beb-4682-9987-9d00138fe420，耗时 0.07s（< 30s）
运行层：4/4 项通过
```

`git status --short` 的改动清单里**没有 `vendor/`**：

```
 M README.md
 M scripts/feishu_gateway.py
 M tests/unit/test_console_server.py
 M tests/unit/test_touch_gateway.py
 M v2/console/server.py
 M v2/touch/gateway.py
?? tests/unit/test_touch_rotation.py
?? v2/touch/rotation.py
```

### 3.5 反向验证（改坏 ⇒ 变红 ⇒ 恢复 ⇒ 变绿）

```
$ .venv/Scripts/python.exe var/reverse_047.py
[去重表内存化] 改坏后：变红 OK
    2 failed, 8 passed, 47 deselected in 0.54s
[去重表内存化] 恢复后：变绿 OK
    10 passed, 47 deselected in 0.23s
[去重表轮转] 改坏后：变红 OK
    1 failed, 1 passed, 55 deselected in 0.13s
[去重表轮转] 恢复后：变绿 OK
    2 passed, 55 deselected in 0.09s
[审批账轮转] 改坏后：变红 OK
    1 failed, 56 deselected in 0.11s
[审批账轮转] 恢复后：变绿 OK
    1 passed, 56 deselected in 0.06s
[提醒线程轮转] 改坏后：变红 OK
    1 failed, 56 deselected in 0.11s
[提醒线程轮转] 恢复后：变绿 OK
    1 passed, 56 deselected in 0.05s
[控制台健康缓存] 改坏后：变红 OK
    6 failed, 25 deselected in 1.28s
[控制台健康缓存] 恢复后：变绿 OK
    6 passed, 25 deselected in 1.21s

反向验证整体：通过（每条判据都能变红）
```

### 3.6 阴性对照

轮转模块里两条「**关掉就不动**」的对照：

* `test_rotate_max_bytes_zero_disables_rotation` —— `max_bytes=0` ⇒ 文件 5000 字节**一字不动**；
* `test_prune_keeps_everything_when_keep_days_zero` —— `keep_days=0` ⇒ 2020 年的旧备份**不许删**。

## 4. 新增测试清单（30 条，逐条贴名）

### 4.1 `tests/unit/test_touch_rotation.py`（新文件，**14** 条）

1. `test_rotate_when_over_limit_creates_backup_and_empty_file`
2. `test_backup_name_contains_date_and_sequence`
3. `test_rotate_below_limit_leaves_file_untouched`
4. `test_rotate_max_bytes_zero_disables_rotation`
5. `test_prune_removes_backups_older_than_keep_days`
6. `test_prune_keeps_everything_when_keep_days_zero`
7. `test_prune_ignores_files_that_are_not_backups`
8. `test_rotate_failure_leaves_original_file_intact`
9. `test_rotate_missing_file_is_noop`
10. `test_rotate_on_directory_path_does_not_crash`
11. `test_prune_survives_unreadable_directory`
12. `test_second_rotation_same_day_uses_next_sequence`
13. `test_rotate_handles_ten_thousand_lines`
14. `test_rotation_is_fast_enough_for_10k_lines`

### 4.2 `tests/unit/test_touch_gateway.py`（追加 **9** 条）

15. `test_dedupe_second_lookup_does_not_read_disk`
16. `test_new_key_is_deduped_immediately`
17. `test_dedupe_memory_keeps_working_after_rotation`
18. `test_dedupe_file_is_rotated_before_append`
19. `test_approval_state_ledger_is_rotated`
20. `test_dedupe_bad_lines_are_skipped_and_still_deduped`
21. `test_dedupe_ten_thousand_keys_lookup_is_in_memory_and_fast`
22. `test_dedupe_memory_cache_is_populated_once`
23. `test_reminder_ledger_rotation_is_applied`

### 4.3 `tests/unit/test_console_server.py`（追加 **7** 条）

24. `test_probe_cache_second_call_does_not_probe_again`
25. `test_probe_cache_reprobes_after_ttl`
26. `test_probe_cache_caches_failures_too`
27. `test_probe_cache_cleared_forces_new_probe`
28. `test_health_endpoint_reports_cached_flag_and_age`
29. `test_health_page_polling_three_times_probes_once`
30. `test_health_probe_cache_is_shared_between_requests`

**合计新增 14 + 9 + 7 = 30 条**（758 → 788，数字对得上）。

> **名字来源**：`pytest --collect-only -q` 的**原样输出**（未改写、未省略）。

## 5. 轮转策略参数（脑侧拍板用）

| 账本 | 阈值 | 备份保留 | 配置文件 | CLI |
|:--|:--|:--|:--|:--|
| 去重表 `var/feishu-events.jsonl` | **8 MB** | **7 天** | `DEDUPE_ROTATE_MAX_BYTES` | — |
| 审批账 `var/feishu-approvals.jsonl` | **2 MB** | **7 天** | `APPROVAL_ROTATE_MAX_BYTES` | `--keep-days`（缺省 7，`0` ⇒ 不删旧备份） |

* 备份名：`<原名>.<YYYY-MM-DD>.<n>.bak`（同日撞名 ⇒ `<n>` 递增）。
* 清理口径：按**自然日**比（今天 10:00 的备份与 7 天前 00:00 的备份**都留着**）。

## 6. 业务语义**未变**（自查）

* 去重判定：仍是「双键（`event_id` + `message_id`）任一命中 ⇒ duplicate」，**判定逻辑一字未改**；
  只把「去哪找键」从**每条读盘**换成**内存集合**。
* 坏行处理：仍是「跳过该行、不崩」（`test_dedupe_bad_lines_are_skipped_and_still_deduped` 覆盖）。
* 审批判定：仍是「resolver 成功才记已拍板」（T13-3c 的修复没被碰）。
* `handle_message` 的三支分派、接单卡前置、结果卡口径：**一字未动**。

## 7. 豁免清单申报（工具副产品）

以下文件在 `var/` 下（**已被 `.gitignore` 排除**，**不入仓**），按豁免清单申报：

| 文件 | 用途 |
|---|---|
| `var/patch_047.py` `var/patch_047b.py` … `var/patch_047h.py` | 打补丁用的精确替换脚本（**一次性**） |
| `var/gw_tests_block.py` `var/gw_tests_block2.py` `var/console_tests_block.py` | 测试块源（已并入正式测试文件） |
| `var/judge_047.py` | **判据量化脚本**（§3.2 / §3.3 的输出就是它跑出来的） |
| `var/reverse_047.py` | **反向验证脚本**（§3.5 的输出就是它跑出来的） |

**没有**产生 `__pycache__` 之外的其它副产物；**没有**碰 `vendor/`、**没有**碰 `var/` 里已有的数据文件。

## 8. 遗留项 / 需要拍板

1. **轮转后重启只判新文件**（已在 README 写明）：`.bak` 里的旧键**进程重启后不再参与判重**
   ⇒ 极端情况下同一事件重投会被当成新消息（**后果是一次重复派单，不丢数据**）。
   若脑侧认为「重复派单」也不可接受 ⇒ 下一步要么把 `.bak` 也加载进来
   （启动时多读几个文件，代价是启动变慢），要么把去重表换成真正的 KV 存储。**请拍板。**
2. **`--keep-days` 只管备份保留天数**，**轮转阈值（8MB / 2MB）暂不可配** ——
   TASK 说「`scripts/feishu_gateway.py`（可加 `--keep-days` 配置）」⇒ 本单只加了 `--keep-days`，
   阈值留在代码常量里。**如需也可配，请下单调。**
3. **控制台缓存是**进程内**的**：控制台重启 ⇒ 第一次 `/api/health` 重新探测（**正常**）。
   30 秒 TTL 是**硬编码的默认值**（`PROBE_CACHE_TTL_S`），未做 CLI 配置。

## 9. 下次接着做什么（建议，**未动手**）

1. 审查待办里**还剩什么**：TASK-047 覆盖了审查的 1/2/3（去重 O(n)、账本只追加、探进程慢）。
   **建议下一单**：真机跑一轮长跑（起网关灌 1000 条消息，看 `var/feishu-events.jsonl` 大小与
   `handle_message` 延迟曲线），把「长期跑不越来越慢」从**推断**变成**实测**。
2. **建议**：把 `var/judge_047.py` / `var/reverse_047.py` **收进仓**（比如 `scripts/` 或 `tests/`），
   让「量化判据」以后能一键复跑 —— 但**不在本单 Boundary 内**，没动。

## 10. 纪律声明

* **未 commit / 未 push**（工作区改动留给脑侧提交）；
* **未改 TASK-047 的状态字段**（`_Status:_` 由脑侧置）；
* **未派活给别的 agent**；
* **未改 `vendor/**`**（契约零改动，verify 已复验 46 文件与 `FREEZE.sha256` 一致）；
* **未改 `~/.claude/settings.json`**。
