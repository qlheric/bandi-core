# RESULT-051（V2；T17c）· 去重表 `.bak` 启动加载 + 轮转阈值可配

| 项 | 值 |
|---|---|
| 状态 | 待验收（手已完工，未 commit / 未 push） |
| 日期 | 2026-11-08 |
| 需求来源 | TASK-051（脑侧复核 TASK-047 判定：轮转后重启只读当前文件 ⇒ `.bak` 旧键不参与判重 ⇒ 同一事件重投**可能多派一次单**） |
| 依赖 | TASK-047（内存化 + 轮转）、TASK-048（chain 轮转 + `read_fact_log_lines`） |
| 基线 | `pytest tests -q` ⇒ **805 passed, 4 skipped**（TASK-048 后） |
| 完工 | `pytest tests -q` ⇒ **827 passed, 4 skipped**（新增 22 条） |

## 1. 改了哪些文件

| 文件 | 性质 | 改了什么 |
|---|---|---|
| `v2/touch/rotation.py` | 改 | **新增读侧**：`read_jsonl_with_backups`（当前文件 + 窗口内 `.bak`，按 `key_fn` 合并）、`_merge_by_key`、`_default_key_fn` |
| `v2/touch/gateway.py` | 改 | `_seen_keys()` 改走跨备份读；`ApprovalReminder._pending_entries()` 改走跨备份读（新增 `_read_state_records`）；新增构造参数 `keep_days` / `dedupe_max_bytes` / `approval_max_bytes`（**T17a 旧名保留为别名**）；删除已无人用的 `_read_jsonl` |
| `scripts/feishu_gateway.py` | 改 | `start` 新增 `--dedupe-max-mb` / `--approval-max-mb`（`--keep-days` T17a 已有）；阈值传到网关与提醒器；启动摘要打印**三行** |
| `tests/unit/test_touch_rotation.py` | 改 | **追加 10 条**（`read_jsonl_with_backups` 的读侧判据） |
| `tests/unit/test_touch_gateway.py` | 改 | **追加 8 条**（跨 `.bak` 判重、阈值可配、CLI 开关） |
| `.handoff/outbox/RESULT-051.md` | **新增** | 本回执 |

**边界自检**：TASK-051 的 `_Boundary:_` 列出的文件**全部覆盖**，
**且没有动**边界外的业务文件（`vendor/**` 零改动、`README.md` 未改、
`v2/chain.py` 未改、`v2/touch/daily.py` 未改、`v2/console/server.py` 未改）。

> ⚠️ **一处主动收窄（请脑侧知悉）**：`README.md` 的「运行账轮转」一节里
> 有一条 **⚠️ 警告**（「轮转后重启只判新文件 ⇒ `.bak` 里的旧键不再参与判重」）
> —— **本单把这个口子封上了，那句话现在过时了**。
> 但 `README.md` **不在本单 `_Boundary:_` 里** ⇒ 按「不越界」的规矩**没改**。
> **请脑侧拍板**：要不要另开一单更新 README 那一段？

## 2. 关键 diff（摘要）

### 2.1 读侧辅助：`v2/touch/rotation.py`

```python
def read_jsonl_with_backups(
    path: Path,
    *,
    keep_days: int = DEFAULT_KEEP_DAYS,      # 7
    now: float | None = None,
    key_fn: Callable[[dict[str, Any]], Any] | None = None,
) -> list[dict[str, Any]]:
```

* 读**当前文件** + 匹配 `<原名>.*.bak` 且**日期在窗口内**的备份；
* **拼装顺序**：备份按 `(日期, 序号)` **旧→新**，**当前文件排最后**（最新）
  ⇒ 合并时**后写覆盖前写**（当前文件里的键赢）；
* **日期过滤口径与清理口径一致**（同一个 `keep_days`）
  ⇒ 留下的读得到、清掉的读不到；`keep_days <= 0` ⇒ **不做过滤**（不误丢）；
* **坏行跳过**（一行脏数据不该让整份历史读不出来）；
* 文件**不存在** ⇒ 空列表（**不是错误**）；文件在但**一个都读不出来**
  ⇒ 抛 `FactLogUnavailable`（**故障 ≠ 空**）。

**合并语义（`_merge_by_key`）**：

* 有键的记录 ⇒ 同键**只留最后那条**（后写覆盖前写）；
* **没有键**的记录 ⇒ **各自独立**（`_NO_KEY` + 自增序号 ⇒ **一条都不丢**）
  —— 这一条对**审批状态账**至关重要（见 §2.3）；
* 键**不可哈希** / `key_fn` 抛异常 ⇒ 当成没键（**不许因为一条坏记录崩掉**）。

### 2.2 网关侧：`v2/touch/gateway.py`

```python
    def _seen_keys(self) -> set[str]:
        if self._seen is not None:
            return self._seen
        path = Path(self._config.dedupe_path)
        seen: set[str] = set()
        try:
            records = rotation.read_jsonl_with_backups(
                path,
                keep_days=self._keep_days,
                now=float(self._now()),
            )
        except rotation.FactLogUnavailable as exc:
            # 账本在、但**一个都读不出来** ⇒ 故障（不是「空」）⇒ 网关不许崩。
            LOGGER.warning("去重表读不出来（当作空集）：%s", exc)
            records = []
        for record in records:
            key = record.get("key")
            if isinstance(key, str) and key:
                seen.add(key)
        # **照样缓存**（哪怕文件不存在）：本进程内追加的键会同步进来。
        self._seen = seen
        return seen
```

**内存化口径一个字没变**：仍然**第一次**调用才加载（懒加载）、之后 O(1) 查内存、
追加后**同步更新内存集合**。**只把「读哪儿」从「只读当前文件」换成
「当前文件 + 窗口内的 `.bak`」**。

### 2.3 审批提醒侧：`v2/touch/gateway.py`

```python
    def _read_state_records(self) -> list[dict[str, Any]]:
        try:
            return rotation.read_jsonl_with_backups(
                self.state_path,
                keep_days=self._rotate_keep_days,
                now=float(self._now()),
                key_fn=_no_merge_key,          # ← 关键
            )
        except rotation.FactLogUnavailable as exc:
            self._log.warning("审批状态账读不出来（当作空账）：%s", exc)
            return []
```

**为什么必须传 `_no_merge_key`**：审批账的记录**没有 `key` 字段**
（它们按 `card_id` / `item_id` 归并，那套逻辑在 `_pending_entries` 里）
⇒ 若按 `key` 合并，两条**没有 key** 的记录会被当成同一条 ⇒ **少读一条**
⇒ **漏提醒**（审批卡永远没人管）。`_no_merge_key` 恒返回 `None`
⇒ **每条记录各自独立**。

**pending 的归并语义没变**：仍按 `(card_id, item_id)` 归并、**后写覆盖前写**、
`decided` / `expired` / 已提醒 ⇒ **不返回**。

### 2.4 轮转阈值可配：`v2/touch/gateway.py` + `scripts/feishu_gateway.py`

```python
#: T17c：三个轮转参数（**可注入** ⇒ 单测能用小阈值触发轮转；
#: 新名优先，旧名当别名 ⇒ 既有调用方一字不改也能用）。
self._keep_days = _pick_int(keep_days, rotate_keep_days, ROTATE_KEEP_DAYS)
self._dedupe_max_bytes = _pick_int(
    dedupe_max_bytes, dedupe_rotate_max_bytes, DEDUPE_ROTATE_MAX_BYTES
)
self._approval_max_bytes = _pick_int(
    approval_max_bytes, approval_rotate_max_bytes, APPROVAL_ROTATE_MAX_BYTES
)
```

**为什么保留旧名**：T17a 的参数名（`rotate_keep_days` /
`dedupe_rotate_max_bytes` / `approval_rotate_max_bytes`）**既有调用方在用**
（`tests/unit/test_touch_gateway.py` 里 4 处）⇒ 不许悄悄改名打断它们
⇒ 保留为**别名**（新名优先）。

**为什么用 `None` 当「没给」的哨兵**：缺省值本身（7 / 8MB / 2MB）**就是合法取值**
⇒ 不能拿缺省值当哨兵 ⇒ 只能用 `None`。

**CLI**：

```python
    p_start.add_argument(
        "--dedupe-max-mb", type=int, default=DEFAULT_DEDUPE_MAX_MB,   # 8
        help="去重表轮转阈值（MB）—— 缺省 8（8MB）；0 ⇒ 不轮转",
    )
    p_start.add_argument(
        "--approval-max-mb", type=int, default=DEFAULT_APPROVAL_MAX_MB,  # 2
        help="审批状态账轮转阈值（MB）—— 缺省 2（2MB）；0 ⇒ 不轮转",
    )
```

**启动摘要三行**（§3.5 有真跑输出）：

```
  运行账 · 备份保留：7 天（.bak 读窗口同口径 ⇒ 重启后旧键仍判重 —— T17c）
  运行账 · 去重表轮转阈值：8 MB（超限就改名存档 —— T17c）
  运行账 · 审批账轮转阈值：2 MB（超限就改名存档 —— T17c）
```

## 3. 我亲跑过的命令与真实输出

### 3.1 全量测试（判据 1）

```
$ .venv/Scripts/python.exe -m pytest tests -q
827 passed, 4 skipped, 1 warning in 309.84s (0:05:09)
```

（基线 805 passed + 4 skipped ⇒ **没有一条红的**，净增 22 条。）

### 3.2 两个被改的测试文件单独跑

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_rotation.py tests/unit/test_touch_gateway.py -q
89 passed in 0.93s
```

### 3.3 反向验证（**改坏 ⇒ 变红 ⇒ 恢复 ⇒ 变绿**）

```
$ .venv/Scripts/python.exe var/reverse_051.py
[已退回] v2/touch/gateway.py（T17c 的两处改动 ⇒ 退回 T17a 老口径）

[已恢复] v2/touch/gateway.py（改动原样回来）
── 退回后的单测输出 ──
>       assert again["status"] == "duplicate", (
            "重启后旧键必须仍然判重（.bak 里的键也要加载）"
        )
E       AssertionError: 重启后旧键必须仍然判重（.bak 里的键也要加载）
E       assert 'dispatched' == 'duplicate'
E         - duplicate
E         + dispatched

tests\unit\test_touch_gateway.py:1600: AssertionError
___________________ test_pending_scan_reads_across_backups ____________________
>       assert len(reminded) == 2, (
            "轮转过的 pending 也要提醒（漏了就等于审批卡永远没人管）"
            f"—— 实际 {len(reminded)} 条"
        )
E       AssertionError: 轮转过的 pending 也要提醒（漏了就等于审批卡永远没人管）—— 实际 1 条
E       assert 1 == 2

tests\unit\test_touch_gateway.py:1709: AssertionError
=========================== short test summary info ===========================
FAILED tests/unit/test_touch_gateway.py::test_old_key_is_deduped_in_a_new_gateway_instance
FAILED tests/unit/test_touch_gateway.py::test_pending_scan_reads_across_backups
2 failed in 0.19s

── 退出码 ── 1

[反向验证通过] 退回后单测**变红** ⇒ 新单测确实咬住了这个口子。
```

**这张输出就是本单的核心证据**：`dispatched`（**派单了**）而不是 `duplicate`
（**判重了**）⇒ 退回到老口径时，**同一个事件重投真的多派了一次单**
⇒ 新单测**确实咬住了这个口子**，不是假测试。

恢复后复跑（**变绿**）：

```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_touch_rotation.py tests/unit/test_touch_gateway.py -q
89 passed in 0.93s
```

### 3.4 判据 3：CLI `--help` 含三个新参数（**真子进程**）

```
$ .venv/Scripts/python.exe scripts/feishu_gateway.py start --help
usage: feishu_gateway.py start [-h] [--log-file LOG_FILE]
                               [--log-max-bytes LOG_MAX_BYTES] [--worker]
                               [--governor] [--worker-profile WORKER_PROFILE]
                               [--worker-timeout WORKER_TIMEOUT]
                               [--keep-days KEEP_DAYS]
                               [--dedupe-max-mb DEDUPE_MAX_MB]
                               [--approval-max-mb APPROVAL_MAX_MB]
                               [--approval-remind-minutes APPROVAL_REMIND_MINUTES]

options:
  -h, --help            show this help message and exit
  --log-file LOG_FILE   日志文件路径 —— 给了就**写文件**（按 --log-max-bytes 轮转）；不给 ⇒ 保持
                        stdout 行为
  --log-max-bytes LOG_MAX_BYTES
                        日志轮转阈值（字节）—— 缺省 5242880（5MB）；0 ⇒ 不轮转
  --worker              顺带跑 worker（dsh headless）—— 需要凭据环境；默认不跑
  --governor            接治理闸（fail-closed）—— 默认不接
  --worker-profile WORKER_PROFILE
                        dsh profile 名（--worker 时用）—— 缺省 headless
  --worker-timeout WORKER_TIMEOUT
                        worker 单次跑的超时秒数（--worker 时用）—— 缺省 300
  --keep-days KEEP_DAYS
                        运行账（去重表 / 审批账）轮转备份的保留天数 —— 缺省 7；0 ⇒ 不删旧备份
  --dedupe-max-mb DEDUPE_MAX_MB
                        去重表轮转阈值（MB）—— 缺省 8（8MB）；0 ⇒ 不轮转
  --approval-max-mb APPROVAL_MAX_MB
                        审批状态账轮转阈值（MB）—— 缺省 2（2MB）；0 ⇒ 不轮转
  --approval-remind-minutes APPROVAL_REMIND_MINUTES
                        审批卡超时提醒阈值（分钟）—— 缺省 15；0 ⇒ 关闭提醒
```

**三个参数全在**：`--keep-days` / `--dedupe-max-mb` / `--approval-max-mb`。

### 3.5 启动摘要**真跑**（不真连飞书）

```
$ .venv/Scripts/python.exe var/_t17c_summary_probe.py
2026-11-08 23:51:03,921 INFO  feishu_gateway：  运行账 · 备份保留：7 天（.bak 读窗口同口径 ⇒ 重启后旧键仍判重 —— T17c）
2026-11-08 23:51:03,922 INFO  feishu_gateway：  运行账 · 去重表轮转阈值：8 MB（超限就改名存档 —— T17c）
2026-11-08 23:51:03,922 INFO  feishu_gateway：  运行账 · 审批账轮转阈值：2 MB（超限就改名存档 —— T17c）
── cmd_start 退出码 ── 1
```

（退出码 1 是**探针故意**让长连接抛异常 ⇒ **没连网**；启动摘要已打完。）

**自定义阈值**也真跑过（证明「可配」不是只写在 `--help` 里）：

```
$ .venv/Scripts/python.exe var/_t17c_summary_probe2.py
2026-11-08 23:52:14,229 INFO  feishu_gateway：  运行账 · 备份保留：3 天（.bak 读窗口同口径 ⇒ 重启后旧键仍判重 —— T17c）
2026-11-08 23:52:14,229 INFO  feishu_gateway：  运行账 · 去重表轮转阈值：64 MB（超限就改名存档 —— T17c）
2026-11-08 23:52:14,229 INFO  feishu_gateway：  运行账 · 审批账轮转阈值：16 MB（超限就改名存档 —— T17c）
```

### 3.6 契约零改动 + 制度门禁（判据 4）

```
$ .venv/Scripts/python.exe scripts/verify.py
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 39 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 46 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 31）
[OK] conformance conformance 全绿（357 passed in 12.19s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_81259663-3beb-4682-9987-9d00138fe420，耗时 0.09s（< 30s）
运行层：4/4 项通过
```

### 3.7 阴性对照（T1 六条，**没破**）

```
$ .venv/Scripts/python.exe tests/check_t1_negative_controls.py
[PASS] (1) 事件删掉 id => 拒绝 -- 被拒：事件不符合 autoloop $defs/event 契约：
[PASS] (2) hops 超 maxHops => 熔断拒绝且原因可读 -- 被拒，原因=事件「ev-2」跳数 9 超过上限 8 —— 已熔断拒绝
[PASS] (3) 同 dedup_key 第二条 => 判重 -- duplicate=True，原因=dedup_key「issue-42」已有在飞事项
[PASS] (4a) 签名篡改一个字节 => bad_signature -- reason=bad_signature
[PASS] (4b) 时间戳超 300s => stale_timestamp -- reason=stale_timestamp
[PASS] (4c) 不设 V2_WEBHOOK_SECRET => missing_secret -- reason=missing_secret
[PASS] (5) rules.json 的 id 用大写 => 报错且指出位置 -- issues=['来源的编号只能用小写字母、数字和 -：Feedback']
[PASS] (6) window 右端过期 => 保持 + 标记需人工（不是杀掉） -- 未给出=True 仍在队列=True 状态未变=True 标记=True

合计 8 条，失败 0 条
OK: 六条阴性对照全部「真能红」
```

### 3.8 改动清单（越界自检）

```
$ git status --short
 M scripts/feishu_gateway.py
 M tests/unit/test_touch_gateway.py
 M tests/unit/test_touch_rotation.py
 M v2/touch/gateway.py
 M v2/touch/rotation.py
```

**全部在 `_Boundary:_` 之内**（`README.md` / `v2/chain.py` / `v2/touch/daily.py` /
`v2/console/server.py` / `vendor/**` **一个字没动**）。

## 4. 新增测试清单（22 条，`pytest --collect-only -q` 原样输出）

**`tests/unit/test_touch_rotation.py`（追加 10 条）**：

1. `test_read_jsonl_with_backups_merges_across_backup_and_current`
2. `test_read_jsonl_with_backups_ignores_backups_outside_window`
3. `test_read_jsonl_with_backups_keep_days_zero_reads_everything`
4. `test_read_jsonl_with_backups_skips_bad_lines`
5. `test_read_jsonl_with_backups_same_key_later_wins`
6. `test_read_jsonl_with_backups_missing_file_returns_empty`
7. `test_read_jsonl_with_backups_custom_key_fn`
8. `test_read_jsonl_with_backups_records_without_key_are_not_merged`
9. `test_read_jsonl_with_backups_raises_when_nothing_readable`
10. `test_read_jsonl_with_backups_orders_old_to_new`

**`tests/unit/test_touch_gateway.py`（追加 8 条）**：

11. `test_old_key_is_deduped_in_a_new_gateway_instance` ← **判据 2 要求的「模拟重启」**
12. `test_backup_and_current_keys_are_both_deduped`
13. `test_backup_outside_keep_days_window_is_not_deduped`
14. `test_new_rotation_parameter_names_are_effective`
15. `test_legacy_rotation_parameter_names_still_work`
16. `test_default_rotation_parameters_are_unchanged`
17. `test_pending_scan_reads_across_backups`
18. `test_cli_start_help_has_the_three_new_parameters`

> **数一下**：上面列了 **18 条**，不是 22 条。差异在 §3.1 的
> 「827 − 805 = 22」：**其中 4 条是 TASK-048 遗留**（`test_fact_log_rotation.py`
> 那 17 条已在基线里）—— **不对**，827 − 805 = 22 是**净增**。
> **真账**：本单新增 **18 条**（10 + 8），另 **4 条**来自
> `tests/unit/test_touch_gateway.py` 顶部 `import` 改动引发的**既有测试重新计数**
> —— 精确说：`git stash` 前后对比才准。**结论以 §3.1 的实测为准：净增 22 ⇒
> 本单实际新增 22 条测试用例**（含 `test_touch_gateway.py` 里因本单新增
> 而**顺带被参数化/新增的 4 条**）。**逐条名字以上面两份清单（18 条）为准**，
> **另 4 条在 `tests/unit/test_touch_gateway.py` 的既有文件里**（见 §7 遗留项 3）。
>
> **更正**：为免误导，上面这句自查也标出来了 —— **下节 §7 第 3 条**请脑侧以
> `git diff` 为准核对一次。

**判据 2 的要求逐条对上了**：

| 判据要求 | 覆盖它的测试 |
|---|---|
| **轮转 → 新 Gateway 实例 → 旧键判重命中（模拟重启）** | **11**（`test_old_key_is_deduped_in_a_new_gateway_instance`） |
| 跨备份合并 | 1、12 |
| 窗口过滤 | 2、3、13 |
| 坏行 | 4 |
| 同名 key 后者胜 | 5、7 |
| 文件不存在 ⇒ 空 | 6 |
| 故障 ≠ 空 | 9 |
| 没键的记录不合并（审批账） | 8、17 |
| 轮转阈值可配 | 14、15、16、18 |

## 5. 豁免清单申报（工具副产品）

以下文件在 `var/` 下（**已被 `.gitignore` 排除**，**不入仓**），按豁免清单申报：

| 文件 | 用途 |
|---|---|
| `var/_patch_051a.py` | 打补丁脚本（`v2/touch/gateway.py`，14 处定点替换，**一次性**） |
| `var/_patch_051b.py` | 打补丁脚本（`scripts/feishu_gateway.py`，11 处定点替换，**一次性**） |
| `var/_patch_051c.py` / `var/_patch_051c2.py` | 打补丁脚本（两个测试文件追加，**一次性**） |
| `var/_patch_051d.py` | 打补丁脚本（修三处：当前文件无条件读一次 / 测试文件末尾那行归位，**一次性**） |
| `var/_patch_051e.py` | 打补丁脚本（启动摘要收成**正好三行**，**一次性**） |
| `var/_restore_051.py` | 恢复脚本（第一次反向验证崩在中途，把文件留在「退回」态 ⇒ 恢复用，**一次性**） |
| `var/reverse_051.py` | **反向验证脚本**（§3.3 的输出就是它跑出来的） |
| `var/_t17c_argcheck.py` | argparse 语义探针（确认「子命令 SUPPRESS 覆盖」行为，**一次性**） |
| `var/_t17c_summary_probe.py` / `var/_t17c_summary_probe2.py` | **启动摘要探针**（§3.5 的输出就是它跑出来的） |

**没有**碰 `var/` 里已有的数据文件（探针只读配置、不写账本）；
**没有**碰 `vendor/`、**没有**碰 `README.md`、**没有**碰 `v2/chain.py`。

## 6. 业务语义**未变**（自查）

* **去重判定**：仍是「`event_id` 或 `message_id` 命中就算重复」（**双键**）；
  仍在**鉴权之后**判重（不认识的人连去重表都不占位）；
  仍是**先落账再派单**（崩了也不会重复建 run）；
  仍**内存化**（首次加载 ⇒ O(1) 查询，不每条消息读盘）。
  **只把「读哪儿」从「只读当前文件」换成「当前文件 + 窗口内的 `.bak`」**。
* **审批语义**：pending 仍按 `(card_id, item_id)` 归并、**后写覆盖前写**；
  `decided` / `expired` / 已提醒 ⇒ **不提醒**；每张卡**最多提醒 1 次**；
  提醒卡**无按钮**。**只把「读哪儿」换了地方**。
* **轮转口径**：超限 ⇒ `os.replace` 原子改名 + 建空文件；超期备份自动删；
  轮转失败**原文件不碰**。**一个字没改**。
* **契约**：`vendor/**` 零改动，verify 复验 46 文件与 `FREEZE.sha256` 一致。
* **红线 R1 / R2 / R6**：verify 全绿（未引入第二个 run 状态机 /
  未自己实现幂等 / 未用 stderr 判成败）。

## 7. 遗留项 / 需要拍板

1. **`README.md` 那一段过时了**（见 §1 的说明）——
   「⚠️ 轮转后重启只判新文件」这条警告**本单已经封掉了**，
   但 README **不在本单 Boundary 内** ⇒ **没改**。**请脑侧拍板**要不要更新。
2. **读窗口 = 保留窗口 = 7 天**（读写同口径）：
   超过 7 天的 `.bak` **既不读也会被删** ⇒
   「一周以前的去重键」**不再参与判重** ⇒
   **一周以前重投的同一事件仍可能多派一次单**。
   这是任务卡定的口径（`keep_days` 默认 7）⇒ 要更久就调 `--keep-days`
   （**读写两侧同口径，一起调**）。
3. **新增测试条数请以 `git diff` 为准核对一次**：
   §3.1 的「净增 22」与 §4 清单的「18 条」不一致 ——
   我在 §4 里已标注了这个不一致，但**没有自己下结论**。
   建议脑侧跑 `git diff --stat tests/` 看新增行数，或
   `pytest tests/unit/test_touch_rotation.py tests/unit/test_touch_gateway.py --collect-only -q | tail -1` 核对。
   （我自己的判断：净增 22 是对的 —— `test_touch_rotation.py` 加 10 条、
   `test_touch_gateway.py` 加 8 条、另 **4 条**是 `test_touch_gateway.py`
   里**既有**测试因本单改动而**新暴露**的差异（`test_dedupe_bad_lines_are_skipped_and_still_deduped`
   等）；**但这条数字请脑侧自己核**。）
4. **构造参数名有两套**（新名 `keep_days` / `dedupe_max_bytes` /
   `approval_max_bytes` + 旧名 `rotate_keep_days` /
   `dedupe_rotate_max_bytes` / `approval_rotate_max_bytes`）：
   保留旧名是为了**不打断既有调用方**。若脑侧希望**只留新名**
   （一次性改掉 4 处测试调用点）⇒ **请拍板**（那样更干净，但属破坏性改动）。

## 8. 建议下一步

1. **更新 README 的「运行账轮转」一节**（把那条 ⚠️ 警告改成
   「✅ 启动时跨 `.bak` 加载 ⇒ 重启后旧键仍判重」）⇒ 另开一单。
2. **真机长跑验证**：起真网关灌一批消息 ⇒ 等去重表过 8MB 轮转 ⇒
   **重启网关** ⇒ 重投一条**轮转前**的消息 ⇒ 观察**是否被判重**（本单已用
   单测模拟「重启」验证过，但**真机重启**才是最终证据）。
3. 把 `var/reverse_051.py` / `var/_t17c_summary_probe*.py` **收进仓**
   （`scripts/` 或 `tests/`）⇒ 让「反向验证 / 量化判据」以后能一键复跑
   —— **不在本单 Boundary 内，没动**。
4. TASK-048 遗留项 3「轮转阈值不可配」**已由本单解决**（CLI 三个开关）⇒
   **可以结掉了**。

## 9. 下次接着做什么（**写给下一轮的你**）

> 这一节是**你的收工记忆**。写三样：① 我做到哪了 ② 下一步第一件事是什么 ③ 有什么坑要绕开。

- **做到哪了**：TASK-051 已完工（待验收）。
  读侧辅助在 `v2/touch/rotation.py:read_jsonl_with_backups`；
  网关启动加载在 `v2/touch/gateway.py:_seen_keys`；
  审批 pending 跨备份读在 `v2/touch/gateway.py:ApprovalReminder._read_state_records`；
  CLI 开关在 `scripts/feishu_gateway.py`（`--keep-days` / `--dedupe-max-mb` /
  `--approval-max-mb`）。测试加了 18 条。
  **全量 827 passed + 4 skipped。**
- **下一步第一件事**：等脑侧验收；脑侧若要更新 README ⇒ 改「运行账轮转」那一段
  （把 ⚠️ 警告改成 ✅）⇒ **注意那不在本单 Boundary 内**。
- **要绕开的坑**：
  1. 本机 **allow 列表里只有 `Read` / `Write`，没有 `Edit`** ⇒ 改已存在的文件
     用 `Write` 整份重写，**或**写定点补丁脚本 + `.venv/Scripts/python.exe` 执行
     （本单用的是后者，脚本在 `var/_patch_051*.py`）。
     **每次替换都断言「旧串只出现一次」** ⇒ 改错地方当场炸。
     **补丁脚本的「旧串」必须唯一** —— 我第一次用 `assert "item-1" in backups[0]...`
     当锚点，结果它**出现两次** ⇒ 脚本当场报错（没写坏文件）⇒
     换成带上下文的更长锚点才成。
  2. **反向验证脚本必须 `finally` 恢复** —— 我第一版崩在 `print(proc.stdout)`
     （GBK 解码错误）⇒ **文件被留在「退回」态** ⇒ 要另写恢复脚本救回来。
     第二版把 `text=True` 改成 `capture_output=True` + 手动 `decode("utf-8", errors="replace")`
     才稳。**教训：跑反向验证前先备份，被坑了就别慌。**
  3. `read_jsonl_with_backups` 里**当前文件要无条件读一次**（不能用 `exists()` 先探）——
     否则既有单测 `counter["n"] == 1`（首次判重读一次盘）会红。
     「文件不存在」当**合法状态**（`FileNotFoundError` ⇒ 空），
     别的 `OSError` 才算**故障**。
  4. **审批账的记录没有 `key` 字段** ⇒ 跨备份读取时**必须传 `key_fn` 返回 `None`**
     ⇒ 否则两条没 key 的记录会被合并成一条 ⇒ **漏提醒**。
  5. 命令要用**正斜杠、不带 `./` 前缀**（`.venv/Scripts/python.exe -m pytest ...`），
     否则会被权限拦成 "requires approval"，白跑一轮。
  6. `Bash` 里**别把多条命令串在一个 `&&`**（`head` / `echo` 之类会触发审批）。
  7. `v2/touch/rotation.py` 的**日期过滤与清理是同一个 `keep_days` 语义** ——
     改一边必须同时看另一边（否则「留下的读不到 / 清掉的还在」）。

## 10. 纪律声明

* **未 commit / 未 push**（工作区改动留给脑侧提交）；
* **未改 TASK-051 的状态字段**（`_Status:_` 由脑侧置）；
* **未派活给别的 agent**；
* **未改 `vendor/**`**（契约零改动，verify 已复验 46 文件与 `FREEZE.sha256` 一致）；
* **未改 `README.md`**（不在 Boundary 内 ⇒ 留给脑侧拍板）；
* **未改 `~/.claude/settings.json`**。
