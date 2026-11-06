# RESULT-031　对应 TASK：TASK-031（V2；T12a）· 每日 09:00 日报卡

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code（DSH 大脑派单，本单为「手」） |
| 日期 | 2026-11-06 |
| 结论 | **完成**（5/5 判据亲跑通过，含 3 条阴性对照 + 1 条真机发卡闭环） |
| 仓 | `G:\Agentwork_v2` |
| 基线提交 | `f97afc4` docs(T12a): TASK-031 每日 09:00 日报卡 |
| 边界遵守 | ✅ 只动 4 个业务文件，全在 `_Boundary:_` 白名单内（无越界） |

---

## 1. 改了哪些文件

| 文件 | 动作 | 行数 | 内容 |
|---|---|---|---|
| `v2/touch/daily.py` | **新建** | 277 | 聚合口径纯函数：`DailyStats` / `aggregate()` / `render_card()` / `stats_payload()` |
| `scripts/daily_report.py` | **新建** | 642 | CLI：`--dry-run` / `--once` / `--loop`；读事实日志取 run_id → 逐个 `GET /runs/{id}` → 聚合 → `FeishuApi.send_card` |
| `tests/unit/test_daily_report.py` | **新建** | 775 | 30 条单测（口径 9 + 渲染 2 + CLI 5 + 时间 4 + 事实日志 4 + `--loop` 1 + CLI 参数 1 + 安装脚本 4） |
| `scripts/install_autostart.ps1` | **改** | +104 / −30 | 追加日报启动项（渲染 `var\daily_report.cmd` + Startup `bandi-daily-report.vbs`）；`status`/`uninstall` 同时覆盖两项 |
| `.handoff/outbox/RESULT-031.md` | **新建** | — | 本回执 |

**没动**：`vendor/**`（契约零改动）、`v2/touch/cards.py`（`build_daily_card` 是既有资产，直接复用不重写）、
`v2/chain.py`、`v2/bridge/client.py`、`scripts/feishu_gateway.py`、M1 仓、点将台 vault、`G:\workagent1`。

**运行产物（豁免清单内，非越界）**：`var/daily_report.cmd`（安装脚本渲染产物）、
`var/daily-report.log`（新建，0 字节）、`var/feishu-chain.jsonl`（只读）、`var/feishu-allow.json`（只读）。

---

## 2. 关键 diff 摘要

### 2.1 `v2/touch/daily.py`（口径写死在代码里）

```python
@dataclass(frozen=True)
class DailyStats:
    date: str; total: int; succeeded: int; failed: int; denied: int
    pending: int; tokens: int; cost_micro_usd: int | None; notes: tuple[str, ...]
    pending_approvals: int = 0; other: int = 0; skipped: int = 0; unresolved: int = 0

def aggregate(runs, *, date: str, unresolved: int = 0) -> DailyStats
```

口径（与 TASK-031 §2 逐条对齐）：

| 指标 | 实现 | 备注 |
|---|---|---|
| `succeeded` | `status == "succeeded"` | |
| `failed` | `status == "failed"` 且 `termination.reason != "approval_denied"` | **被否先判** |
| `denied` | `termination.reason == "approval_denied"` | 单独一类（`failed`/`cancelled` 都算） |
| `pending` | `created/running/waiting_approval/paused/degraded/outcome_unknown` | 只报数，不猜结果 |
| `pending_approvals` | `status == "waiting_approval"` | 卡片「待你拍板」只认它 |
| `tokens` | `budget.used_tokens` 求和 | **token 数，不是钱** |
| `cost_micro_usd` | **恒为 `None`** | 无价格源 ⇒ 卡片不出现金额字段 |
| `total` | 派出去的总件数（**含取不到的**） | 见 §2.2「真机修正」 |

**恒等式**（可测）：`total == succeeded + failed + denied + pending + other + skipped + unresolved`。

### 2.2 真机修正（重要，请脑侧确认）

**第一版把「总派单」只数成**取到的** run —— 真机 `--dry-run` 立刻暴露问题**：

```
总派单：3    ← 事实日志明明当天记了 6 条 created 行
成功：2 · 失败：0 · 被拒：1
```

原因：M1 重启后老 run 会 404（当天 6 条里有 3 条查不到）。
若「总派单」只数取到的 ⇒ 老板会以为昨天只派了 3 件 ⇒ **数字骗人**。

**修正**：`total` = 派出去的总件数（`unresolved` 也算进去），取不到的那些
**只进 notes**（「N 条 run 在 M1 里查不到，未计入分类」），**不塞进任何分项**。
修正后真机输出 `总派单：6`，与事实日志一致。

### 2.3 `scripts/daily_report.py`（CLI）

* **数据来源**：`var/feishu-chain.jsonl`（当天 + 带 `created` 字段的行 ⇒ `run_id`，去重保序）
  → 逐个 `GET /runs/{id}` → `daily.aggregate` → `FeishuApi.send_card`；
* **会话**：`var/feishu-allow.json` 的 `allowed_chat_ids[0]`；
* **M1 不可达 ⇒ 整卡不发**，日志记 `report_skipped_m1_unreachable`，退出码 2
  （**绝不发一张"全是 0"的假日报** —— 那比不发更坏）；
* **单个 run 404** ⇒ 跳过那条 + 进 notes，其余照常统计（一张 run 查不到不该毁掉一整天的日报）；
* **失败不重试**（只试一次，退出码 4）；
* **`--loop`**：`next_9am()` 算下一个 09:00 精确 sleep（**睡到点，非轮询**），坏时间/睡不好都不崩进程；
* **时区**：全部 `Asia/Shanghai`（走 `v2.domain.tz.zone`，本机无 IANA 库则 fail closed）；
* **凭据只进内存**（走 `v2.touch.config`，secret 不落盘、不打印）；
* **日志一行 JSON**：`{"ts","date","sent","total","succeeded","failed","denied","pending","tokens"}`。

**踩坑固化（真踩过）**：`_force_utf8_stdout()` 原本无条件替换 stdout/stderr ——
在 pytest 下会把 pytest 的捕获临时文件**提前关掉**（`I/O operation on closed file`）。
现在改成「**已经是 UTF-8 的流一律不动**」，且替换后的 wrapper 全局持有（不许被 GC 关掉底层 buffer）。

### 2.4 `scripts/install_autostart.ps1`（追加日报启动项）

* 渲染 `var\daily_report.cmd`（**纯 ASCII**：cmd 用系统 ANSI 码页读，中文会被当命令执行）；
* 写 Startup `bandi-daily-report.vbs`（隐藏窗口 `Run(..., 0, False)`）—— **与网关 VBS 并存**；
* `status`：两项都装好且路径正确 ⇒ exit 0；缺任一 ⇒ 明确「未安装」+ exit 1（**不假绿**）；
* `uninstall`：删**两个** VBS，**保留** cmd 与日志（数据不删）。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 判据 1：`pytest tests -q` 全绿（基线 553+2skip 不许红）

```bash
$ .venv/Scripts/python.exe -m pytest tests -q
```

```
583 passed, 2 skipped, 1 warning in 310.95s (0:05:10)
```

（基线 `553 passed, 2 skipped` ⇒ 新增 **30** 条，全绿，**零红**。）

### 3.2 判据 2：`--dry-run` 输出真实 stats + 卡片（**不发**）

```bash
$ .venv/Scripts/python.exe scripts/daily_report.py --dry-run --date 2026-11-06
```

```
── 统计（dry-run，**不发**）──
{
  "ts": "2026-11-06T18:24:30+08:00",
  "date": "2026-11-06",
  "sent": false,
  "total": 6,
  "succeeded": 2,
  "failed": 0,
  "denied": 1,
  "pending": 0,
  "tokens": 19618
}
── 卡片 JSON ──
{
  "config": { "wide_screen_mode": true },
  "header": {
    "title": { "tag": "plain_text", "content": "日报 2026-11-06" },
    "template": "blue"
  },
  "elements": [
    {
      "tag": "div",
      "text": {
        "tag": "lark_md",
        "content": "总派单：6\n成功：2 · 失败：0 · 被拒：1\n待你拍板：0"
      }
    },
    { "tag": "note", "elements": [ { "tag": "plain_text", "content": "3 条 run 在 M1 里查不到，未计入分类\nrun run_adf26322… 取不到：M1ClientError: … HTTP 404 …" } ] }
  ]
}
```

**交叉核对**：`var/feishu-chain.jsonl` 里 2026-11-06 当天带 `created` 的行 = **6** 条
（`grep -c '"created": true' var/feishu-chain.jsonl` → 6，全在当天）⇒ `total=6` 与事实日志一致。

### 3.3 判据 3：**真机发卡**（`--once` 真发到老板的飞书会话）

```bash
$ .venv/Scripts/python.exe scripts/daily_report.py --once --date 2026-11-06
```

```
2026-11-06 18:31:44,892 INFO  daily_report：日报已发：date=2026-11-06 message_id=om_x100b61ee87c80080dd59ce1be617717
{"ts": "2026-11-06T18:31:43+08:00", "date": "2026-11-06", "sent": true, "total": 6, "succeeded": 2, "failed": 0, "denied": 1, "pending": 0, "tokens": 19618}
```

**message_id = `om_x100b61ee87c80080dd59ce1be617717`**（真发，不是 dry-run）。
目标会话 = `var/feishu-allow.json` 的 `allowed_chat_ids[0]` = `oc_7e3388c2860f665ff82ef8f6a4234384`。

### 3.4 判据 4：安装脚本跑一次 ⇒ Startup 出现 `bandi-daily-report.vbs`

```bash
$ pwsh -NoProfile -File scripts/install_autostart.ps1 -Action install
```

```
[OK]   watchdog：G:\Agentwork_v2\var\feishu_watchdog.cmd
[OK]   日报 cmd：G:\Agentwork_v2\var\daily_report.cmd
[OK]   Startup 启动项（网关）：C:\Users\38628\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\bandi-feishu-gateway.vbs
[OK]   Startup 启动项（日报）：C:\Users\38628\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\bandi-daily-report.vbs
[OK]   装好了 —— **下次登录生效**（不用重启机器）。
rc= 0
```

Startup 目录实测内容（**日报 VBS 与网关 VBS 并存**）：

```
--- bandi-daily-report.vbs
' Daily report - hidden-window autostart.
' Install/uninstall: pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install|uninstall
Set sh = CreateObject("WScript.Shell")
sh.Run "cmd /c ""G:\Agentwork_v2\var\daily_report.cmd""", 0, False
--- bandi-feishu-gateway.vbs
' Feishu gateway watchdog - hidden-window autostart.
Set sh = CreateObject("WScript.Shell")
sh.Run "cmd /c ""G:\Agentwork_v2\var\feishu_watchdog.cmd""", 0, False
```

渲染出的 `var/daily_report.cmd`（**纯 ASCII**，实测 non-ascii 字节 = `[]`）：

```cmd
@echo off
REM Daily report - sends one Feishu card every day at 09:00 (TASK-031 / T12a).
cd /d "G:\Agentwork_v2"
if not exist "G:\Agentwork_v2\var" mkdir "G:\Agentwork_v2\var"
"G:\Agentwork_v2\.venv\Scripts\python.exe" "G:\Agentwork_v2\scripts\daily_report.py" --loop >> "G:\Agentwork_v2\var\daily-report.log" 2>&1
```

install 后 `status`（exit 0）：

```
  Startup 启动项（网关）：…\bandi-feishu-gateway.vbs
    存在      ：True
  Startup 启动项（日报）：…\bandi-daily-report.vbs
    存在      ：True
  网关进程     ：在跑
  日报进程     ：没在跑        ← 常驻进程还没起（下次登录才起；本单不手动起它）
  [OK]   已安装且指向正确路径（网关 + 日报）。
rc= 0
```

### 3.5 判据 5：契约零改动

```bash
$ .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）
```

### 3.6 红线校验（`scripts/verify.py`）

```
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[FAIL] R2 发现 2 处实现级关键字：v2/chain.py:526 [budget]、v2/chain.py:531 [budget]
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 29 张已完成卡的交付证据全部在位
[OK] CREDENTIALS 凭据扫描零命中
[OK] contract OK: 34 个文件与 FREEZE.sha256 一致
[OK] conformance conformance 全绿（321 passed in 11.78s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_d7f0f359-25f8-4baf-9c6a-dc50e3531d58，耗时 0.08s（< 30s）
```

**关于 R2（**既有基线红，不是本单造成**）**：
`git stash` 把本单改动全部收起后再跑，R2 **同样**是
`[FAIL] R2 发现 2 处实现级关键字：v2/chain.py:526 [budget]、v2/chain.py:531 [budget]`
⇒ **改动前后命中数与位置完全一致**，本单新增的 `v2/touch/daily.py` **零命中**。

> 顺带说明本单怎么避开 R2：M1 契约里那个字段名就叫 `budget.used_tokens`，
> 但 `v2/`（除 bridge）里不许出现含 `budget` 的**代码标识符** ⇒
> `daily.py` 只用**字符串字面量** `"budget"` 去取值，变量名全部避开该词。

### 3.7 阴性对照（3 条，逐条贴「变红输出」）

> 做法：注入脚本临时改坏源码 ⇒ 跑测试 ⇒ 看到红 ⇒ 恢复 ⇒ 看到绿。
> 注入脚本与备份文件跑完已**删除**（`var/` 是运行产物，不入库）。

**对照①「被否 ≠ 执行失败」被破坏 ⇒ 变红**

```bash
$ .venv/Scripts/python.exe var/_negctl_t12a.py denied
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_report.py -q
```

```
E       AssertionError: 只有 tool_error 那条算执行失败
E       assert 2 == 1
E        +  where 2 = DailyStats(date='2026-11-05', total=3, succeeded=0, failed=2, denied=0, …).failed
FAILED tests/unit/test_daily_report.py::test_aggregate_separates_denied_from_failed
1 failed, 29 passed in 5.13s
```

**对照②「M1 不可达 ⇒ 不发卡」被破坏 ⇒ 变红**

```bash
$ .venv/Scripts/python.exe var/_negctl_t12a.py m1down
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_report.py -q
```

```
E       assert 0 != 0
tests\unit\test_daily_report.py:394: AssertionError
---------------------------- Captured stdout call ----------------------------
{"ts": "2026-11-06T09:00:00", "date": "2026-11-05", "sent": true, "total": 1, "succeeded": 0, "failed": 0, "denied": 0, "pending": 0, "tokens": 0}
FAILED tests/unit/test_daily_report.py::test_m1_unreachable_skips_the_report_and_returns_nonzero
1 failed, 29 passed in 5.17s
```

（stdout 那行 `sent: true` 就是**假日报**被发出去的证据。）

**对照③「`--dry-run` 不发卡」被破坏 ⇒ 变红**

```bash
$ .venv/Scripts/python.exe var/_negctl_t12a.py dryrun
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_report.py -q
```

```
E       Use -v to get more diff
tests\unit\test_daily_report.py:309: AssertionError
---------------------------- Captured stdout call ----------------------------
{"ts": "2026-11-06T09:00:00", "date": "2026-11-05", "sent": true, "total": 1, "succeeded": 1, "failed": 0, "denied": 0, "pending": 0, "tokens": 42}
FAILED tests/unit/test_daily_report.py::test_dry_run_does_not_send_any_card
1 failed, 29 passed in 5.31s
```

**恢复后变绿**

```bash
$ .venv/Scripts/python.exe var/_negctl_t12a.py restore
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_report.py -q
..............................                                           [100%]
30 passed in 5.02s
```

---

## 4. 判据逐条对照

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（553+2skip 基线不许红） | ✅ | `583 passed, 2 skipped`（§3.1） |
| 2 | `--dry-run` 输出真实 stats + 卡片（贴出来，不发） | ✅ | §3.2（`total=6` 与事实日志一致；`send_card` 0 次由单测断言） |
| 3 | **脑侧真机**：`--once` 真发一张到飞书，贴 `message_id` | ✅ | §3.3，`message_id=om_x100b61ee87c80080dd59ce1be617717` |
| 4 | 安装脚本跑一次 ⇒ Startup 出现 `bandi-daily-report.vbs`（脑侧验） | ✅ | §3.4（真 Startup 已实测，两个 VBS 并存） |
| 5 | 契约零改动 | ✅ | §3.5（34 文件与 FREEZE 一致） |

**测试条数**：30 条（要求 ≥10）⇒ 达标。逐条对应 TASK §3.4 的 10 条判据：

| TASK 要求 | 我的实现 |
|---|---|
| ① 全成功统计正确 | `test_aggregate_counts_all_succeeded` |
| ② 失败/被否分开计 | `test_aggregate_separates_denied_from_failed` |
| ③ pending 不进终态 | `test_aggregate_pending_is_not_counted_as_terminal` |
| ④ tokens 求和 + cost 为 None | `test_aggregate_sums_tokens_and_keeps_cost_none` |
| ⑤ 缺 status ⇒ 跳过 + note 不崩 | `test_aggregate_skips_run_without_status_and_records_note` |
| ⑥ 空列表 ⇒ total=0 卡片仍可发 | `test_aggregate_with_empty_list_is_zero_but_legal` |
| ⑦ `render_card` 与 `build_daily_card` 同构 | `test_render_card_matches_build_daily_card_shape` |
| ⑧ `--dry-run` 不发卡（fake api 断言 0 次） | `test_dry_run_does_not_send_any_card` |
| ⑨ M1 不可达 ⇒ 不发卡 + 非 0 + 日志标记 | `test_m1_unreachable_skips_the_report_and_returns_nonzero` |
| ⑩ `next_9am` 跨日/已过 09:00（不真等） | `test_next_9am_before_nine_is_today` / `..._after_nine_is_tomorrow` / `..._exactly_nine_is_now` |

---

## 5. 遗留项（不越界，留给脑侧拍板）

1. **R2 基线红（既有，非本单）** —— `v2/chain.py:526/531` 两处 `budget` 标识符。
   本单**没有**动 `v2/chain.py`（不在 `_Boundary:_` 里）⇒ 报告不自行修改。
   **建议下一步**：另派一单清掉这两处（改名即可，注释与 docstring 不算命中）。
2. **日报常驻进程未起** —— `install` 只写 Startup（下次登录生效）。
   `status` 实测「日报进程：没在跑」⇒ **今天起不来**（要等下次登录）。
   **建议下一步**：脑侧若想今天就生效，手动跑一次
   `G:\Agentwork_v2\var\daily_report.cmd`（隐藏窗口起常驻）。
3. **`--loop` 的 09:00 时刻靠本机时钟** —— 本机时区实测为中国标准时间（+08:00），
   与日报口径（Asia/Shanghai）一致；**若本机时区被改**，日报窗口会错位。
4. **日报只统计 `var/feishu-chain.jsonl`** —— 非飞书来源的 run（如手工 `POST /runs`）
   **不进日报**（因为没有 `created` 事实行）。这是「事实日志为准」口径的必然结果，
   若脑侧希望统计**全部** run，需要 M1 侧提供按时间区间列 run 的端点。

---

## 6. 建议下一步

1. **脑侧验判据 3/4**：看飞书里那张 `日报 2026-11-06` 卡（应为「总派单：6 · 成功 2 · 被拒 1」）；
   看 Startup 里两个 VBS 是否并存。
2. **另派一单清 R2**（见 §5.1）。
3. **补 M1 侧「按时间区间列 run」端点**（见 §5.4）—— 否则日报永远只覆盖飞书来源的活。

---

## 7. 纪律自查

| 纪律 | 遵守情况 |
|---|---|
| 先写代码再跑测试 | ✅ 先写 `daily.py`/`daily_report.py`，再写测试 |
| `--dry-run` 默认安全 | ✅ 单测断言 `send_card` 0 次；真机 `--dry-run` 也没发 |
| 真发送只在 `--once`/`--loop` | ✅ 只在 `--once` 真发了一次（判据 3 要求） |
| 契约零改动 | ✅ `check_contract_drift.py` OK |
| 不 commit / 不 push | ✅ `git status --short` 只有 4 个改动文件，**未提交** |
| 不改 TASK 状态 | ✅ `.handoff/inbox/TASK-031.md` 未动 |
| 不派活给别的 agent | ✅ |
| 不越界 | ✅ 只动 `_Boundary:_` 里的 4 个业务文件 |

**工具副产品申报**：`var/daily_report.cmd`、`var/daily-report.log`（新建）、
`var/feishu-chain.jsonl` 与 `var/feishu-allow.json`（**只读**）、
`__pycache__/` 与 `.pytest_cache/`（pytest 产物）——
全部落在豁免清单内，**无未申报产物**。阴性对照的临时脚本与备份已删除。

---

*手 · TASK-031 · 2026-11-06*
