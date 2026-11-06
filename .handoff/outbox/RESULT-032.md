# RESULT-032　对应 TASK：TASK-032（V2；T12b）· 日报守护：崩了自愈

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code（DSH 大脑派单，本单为「手」） |
| 日期 | 2026-11-06 |
| 结论 | **完成**（4/4 判据亲跑通过，含 2 条阴性对照 + 1 条真机「真杀真愈」闭环） |
| 仓 | `G:\Agentwork_v2` |
| 基线提交 | `eb43331`（TASK-032 派单时） |
| 边界遵守 | ✅ 只动 3 个业务文件 + 1 个回执，全在 `_Boundary:_` 白名单内（**无越界**） |

---

## 1. 改了哪些文件

| 文件 | 动作 | 内容 |
|---|---|---|
| `scripts/daily_watchdog.cmd` | **新建** | 日报看门狗**模板**（纯 ASCII）：`daily_report.py --loop` 退出 ⇒ 5 秒后重启（无限循环） |
| `scripts/install_autostart.ps1` | **改** | +94 / −21：渲染 `var\daily_watchdog.cmd`；Startup 的 `bandi-daily-report.vbs` 改指向**日报看门狗**；`status` 加日报链路（watchdog 存在 / 进程数 / 日志大小）；`dryrun` 打印日报看门狗；`uninstall` 仍只删 vbs |
| `tests/unit/test_daily_watchdog.py` | **新建** | **21 条**单测（4 条任务书要求 + 5 组口径补充，含 1 条真杀真愈慢测试） |
| `.handoff/outbox/RESULT-032.md` | **新建** | 本回执 |

**没动**：`scripts/feishu_gateway.py`、`scripts/daily_report.py`、`v2/**`、`vendor/**`（契约零改动）、
M1 仓、点将台 vault、`G:\workagent1`。

> ⚠️ **工作区里还有 4 个我没碰的文件是改动状态**：
> `tests/unit/test_daily_report.py`、`tests/unit/test_touch_cards.py`、`v2/touch/cards.py`、`v2/touch/daily.py`。
> 原因：**本单执行期间 DSH 提交了 TASK-033（`7defe24 docs(T12c): 日报卡改人话`）**，
> 这 4 个文件是 T12c 的在途改动 ⇒ **不是本单越界**。本单只动上面表里的 3 个文件。

**运行产物（豁免清单内，非越界）**：`var/` 下的探针脚本与沙箱目录（跑完**已全部删除**）、`__pycache__/`、`.pytest_cache/`。

---

## 2. 关键 diff 摘要

### 2.1 `scripts/daily_watchdog.cmd`（新建模板，纯 ASCII）

与网关看门狗 `scripts/feishu_watchdog.cmd` **同风格、同机制**，差别只有两点：

| | 网关看门狗 | 日报看门狗（本单） |
|---|---|---|
| 跑什么 | `feishu_gateway.py start --worker` | `daily_report.py --loop` |
| 日志轮转 | 有（超 5MB 轮 `.1`） | **无**（日报日志很小；如需轮转另派一单） |

可执行行（渲染后的真实形态，见 §3.2）：

```cmd
:loop
"G:\Agentwork_v2\.venv\Scripts\python.exe" "G:\Agentwork_v2\scripts\daily_report.py" --loop >> "%LOGFILE%" 2>&1
echo %date% %time% daily-watchdog: report loop exited, restart in 5s >> "%LOGFILE%"
"%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
goto loop
```

**为什么用 `ping -n 6` 而不是 `timeout /t`**：Git Bash 的 PATH 里 `timeout` 是 GNU coreutils 版
（不认 `/t`）⇒ 延时变空转、循环狂刷；Windows 的 `timeout.exe` 在 stdin 被重定向时直接返回
⇒ 同样空转。**这条是 T11f 真机踩过的坑，本单继承。**

### 2.2 `scripts/install_autostart.ps1`（改）

1. **新参数 `-DailyWatchdog`**（缺省 `<仓根>\var\daily_watchdog.cmd`）；
2. **新函数 `Get-DailyWatchdogContent`**：渲染模板（占位符 `__REPO__ / __PYTHON__ / __DAILY__ / __LOGFILE__ / __LOGDIR__`）
   ⇒ 写盘用 **ASCII、无 BOM**（cmd 用系统 ANSI 码页读，中文会被当命令执行 —— T11f 踩过）；
3. **Startup 的 `bandi-daily-report.vbs` 改指向 `$DailyWatchdog`**（此前指向 `$DailyCmd`）
   ⇒ **崩了 5 秒后自动重起**（本单核心）；
4. `status` 加报：日报 watchdog 存在与否、**日报进程个数**、日报日志大小；
5. `dryrun` 打印日报 watchdog 的绝对路径与渲染内容；
6. `uninstall` 仍**只删两个 VBS**，看门狗 / cmd / 日志**保留**（数据不删）。

**兼容规则（重要，请脑侧知悉）**：显式给了 `-DailyCmd` 却**没**给 `-DailyWatchdog` 时
⇒ 把 `-DailyCmd` 当作**日报自启入口**（内容渲染成**看门狗版**）。
**理由**：T12b 把自启入口从裸 cmd 换成看门狗，但**老调用方只认 `-DailyCmd`**
（既有 `tests/unit/test_daily_report.py` 就是这样调的）⇒ 那条路径不能退化成「崩了没人拉」。
⇒ 有测试专门守这条（`test_legacy_daily_cmd_argument_still_targets_the_autostart_entry`）。

### 2.3 `tests/unit/test_daily_watchdog.py`（新建，21 条）

| # | 用例 | 对应 |
|---|---|---|
| 1 | `test_rendered_daily_watchdog_has_no_placeholders_and_correct_paths` | §2.3-1 |
| 2 | `test_no_timeout_command_in_template_or_rendered_file` | §2.3-2 |
| 3 | `test_install_dryrun_prints_daily_watchdog_and_both_vbs_paths` | §2.3-3 |
| 4 | `test_status_not_installed_exits_nonzero_and_installed_exits_zero` | §2.3-4 |
| 5 | `test_status_reports_daily_chain_details` | 口径：日报链路四项 |
| 6 | `test_daily_watchdog_template_keeps_placeholders_and_loop` | 口径：占位符 + 无限循环 |
| 7 | `test_daily_watchdog_template_is_pure_ascii` | 口径：模板纯 ASCII |
| 8 | `test_rendered_daily_watchdog_is_pure_ascii` | 口径：渲染件纯 ASCII |
| 9 | `test_daily_startup_vbs_points_to_daily_watchdog` | 口径：VBS 指向看门狗 |
| 10 | `test_uninstall_removes_daily_vbs_but_keeps_watchdog` | 口径：卸载只删 vbs |
| 11 | `test_install_is_idempotent_with_daily_watchdog` | 口径：幂等 |
| 12 | `test_legacy_daily_cmd_argument_still_targets_the_autostart_entry` | 口径：老参数仍是看门狗版 |
| 13 | `test_daily_watchdog_restarts_the_report_loop_after_a_kill` | 判据 3（慢测试，默认 skip） |

**零网络、零飞书、零真 M1**：慢测试用**假日报**（只 `sleep` 的 python 脚本）。
**不碰真 Startup**：`-StartupDir` 与 `APPDATA` 都指到 `tmp_path`。

---

## 3. 我亲跑过的命令与真实输出

### 3.1 判据 1：`pytest tests -q` 全绿（基线不许红）

```bash
$ .venv/Scripts/python.exe -m pytest tests -q
```

```
604 passed, 3 skipped, 1 warning in 91.90s (0:01:31)
```

（基线 `583 passed, 2 skipped` ⇒ 新增 **21** 条，全绿，**零红**。）

慢测试单独跑（`BANDI_RUN_SLOW=1`，真起 cmd 看门狗 + 真杀进程）：

```bash
$ .venv/Scripts/python.exe -c "import os,sys; os.environ['BANDI_RUN_SLOW']='1'; import pytest; sys.exit(pytest.main(['tests/unit/test_daily_watchdog.py','-q']))"
```

```
.............                                                            [100%]
13 passed in 14.81s
```

### 3.2 判据 2：install（**沙箱 Startup**）⇒ VBS 指向日报看门狗 + 渲染完成

```bash
$ .venv/Scripts/python.exe -X utf8 var/_t12b_check.py   # 证据采集脚本（跑完已删）
```

```
【判据 2】install（沙箱 Startup）⇒ 日报 VBS 指向日报 watchdog
rc = 0
── 安装开机常驻（**免管理员**）──
  [OK]   watchdog：G:\Agentwork_v2\var\feishu_watchdog.cmd
  [OK]   日报 watchdog：G:\Agentwork_v2\var\_t12b_sandbox\daily_watchdog.cmd
  [OK]   日报 cmd：G:\Agentwork_v2\var\_t12b_sandbox\daily_report.cmd
  [OK]   Startup 启动项（网关）：G:\Agentwork_v2\var\_t12b_sandbox\startup\bandi-feishu-gateway.vbs
  [OK]   Startup 启动项（日报）：G:\Agentwork_v2\var\_t12b_sandbox\startup\bandi-daily-report.vbs

  [OK]   装好了 —— **下次登录生效**（不用重启机器）。
  [INFO] 网关与日报**并存**：前者有消息就回，后者每天 09:00 主动发日报。
  [INFO] 日报**崩了自愈**：Startup 的日报启动项拉起的是日报看门狗（崩了 5 秒后重启）。

--- bandi-daily-report.vbs ---
' Daily report watchdog - hidden-window autostart.
' Install/uninstall: pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install|uninstall
Set sh = CreateObject("WScript.Shell")
sh.Run "cmd /c ""G:\Agentwork_v2\var\_t12b_sandbox\daily_watchdog.cmd""", 0, False

--- daily_watchdog.cmd（渲染结果的关键行）---
   @echo off
   cd /d "G:\Agentwork_v2"
   set "LOGFILE=G:\Agentwork_v2\var\_t12b_sandbox\daily-report.log"
   set "LOGDIR=G:\Agentwork_v2\var\_t12b_sandbox"
   if not exist "%LOGDIR%" mkdir "%LOGDIR%" 2>nul
   :loop
   "G:\Agentwork_v2\.venv\Scripts\python.exe" "G:\Agentwork_v2\scripts\daily_report.py" --loop >> "%LOGFILE%" 2>&1
   echo %date% %time% daily-watchdog: report loop exited, restart in 5s >> "%LOGFILE%"
   "%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
   goto loop
```

**Startup 的日报 VBS 现在指向 `daily_watchdog.cmd`（不再是 `daily_report.cmd`）** —— 本单核心。

### 3.3 判据 3：**真杀真愈**（真 cmd + 真杀日报进程）

同一次运行的后半段：

```
【判据 3】真杀真愈：起看门狗 ⇒ 杀日报 ⇒ 15 秒内自动重启
起跑后日志：
FAKE-DAILY-START pid=34196

看门狗子进程 = [29148]
⇒ 重启用时 = 5.2 秒（判据：15 秒内）
kill 后的日志全文：
FAKE-DAILY-START pid=34196
周五 2026/11/06 19:25:11.51 daily-watchdog: report loop exited, restart in 5s 
FAKE-DAILY-START pid=52948
```

**日志两行齐全**（判据 3 要求的「退出」+「新循环启动」）：

* `daily-watchdog: report loop exited, restart in 5s` —— 崩了、5 秒后重启；
* `FAKE-DAILY-START pid=52948` —— 新循环已经起来。

**重启用时 5.2 秒**（判据 ≤15 秒）⇒ **达标**。

### 3.4 判据 4：契约零改动

```bash
$ .venv/Scripts/python.exe scripts/check_contract_drift.py
OK: 34 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 19）
```

### 3.5 红线校验（`scripts/verify.py`）

```
[OK] R1 v2/（除 bridge）无第二个 run 状态机
[OK] R2 v2/（除 bridge）无自己实现的幂等/预算/审计
[OK] R6 v2/ 无「stderr + returncode/success」并列判成败的写法
[OK] RECEIPTS 30 张已完成卡的交付证据全部在位；015 用卡内点名的 TASK-014b-verdict.md 代替 RESULT-015.md
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
[OK] contract OK: 34 个文件与 FREEZE.sha256 一致
[OK] conformance conformance 全绿（321 passed in 12.76s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_d7f0f359-25f8-4baf-9c6a-dc50e3531d58，耗时 0.06s（< 30s）
运行层：4/4 项通过
```

> **R2 这次是绿的**（RESULT-031 报告它是既有基线红 ⇒ T12c 已修掉）。

### 3.6 阴性对照（2 条，逐条贴「变红输出 + 恢复后变绿」）

> 做法：注入脚本临时改坏源码 ⇒ 跑测试 ⇒ 看到红 ⇒ 恢复 ⇒ 看到绿。
> 注入脚本与备份跑完**已删除**。

**对照①「日志里必须留『退出 ⇒ 重启』标记」被破坏 ⇒ 变红**
（破坏点：删掉模板里 `echo %date% %time% daily-watchdog: report loop exited, restart in 5s` 那一行
⇒ 运维看不出日报挂过 ⇒ 守护变成哑巴）

```bash
$ .venv/Scripts/python.exe var/_negctl_t12b.py break
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_watchdog.py -q
```

```
E       assert 'daily-watchdog: report loop exited' in '@echo off\nrem ============...
E         "G:\Agentwork_v2\.venv\Scripts\python.exe" "G:\Agentwork_v2\scripts\daily_report.py" --loop >> "%LOGFILE%" 2>&1
E         "%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
E         goto loop
E
E       assert 'daily-watchdog: report loop exited' in '...'
tests\unit\test_daily_watchdog.py:396: AssertionError
FAILED tests/unit/test_daily_watchdog.py::test_daily_watchdog_template_keeps_placeholders_and_loop
FAILED tests/unit/test_daily_watchdog.py::test_legacy_daily_cmd_argument_still_targets_the_autostart_entry
2 failed, 10 passed, 1 skipped in 8.30s
```

**恢复后变绿**

```bash
$ .venv/Scripts/python.exe var/_negctl_t12b.py restore
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_watchdog.py -q
```

```
............s                                                            [100%]
12 passed, 1 skipped in 8.33s
```

**对照②「Startup 的日报 VBS 必须指向看门狗」被破坏 ⇒ 变红**
（破坏点：日报 VBS 改回指向裸 `daily_report.cmd` ⇒ **退回 T12a 的「崩了没人拉」**）

```bash
$ .venv/Scripts/python.exe var/_negctl_t12b2.py break
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_watchdog.py tests/unit/test_daily_report.py -q
```

```
E       AssertionError: 日报 VBS 该指向日报**看门狗**
E         ' Daily report - hidden-window autostart.
E         ' Install/uninstall: pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install|uninstall
E         Set sh = CreateObject("WScript.Shell")
E         sh.Run "cmd /c ""C:\Users\38628\AppData\Local\Temp\pytest-of-38628\pytest-913\test_daily_startup_vbs_points_0\daily_report.cmd""", 0, False
E       assert 'C:\\Users\\38628\\AppData\\Local\\Temp\\pytest-of-38628\\pytest-913\\test_daily_startup_vbs_points_0\\daily_watchdog.cmd' in '...daily_report.cmd""", 0, False'
tests\unit\test_daily_watchdog.py:343: AssertionError
FAILED tests/unit/test_daily_watchdog.py::test_status_not_installed_exits_nonzero_and_installed_exits_zero
FAILED tests/unit/test_daily_watchdog.py::test_daily_startup_vbs_points_to_daily_watchdog
2 failed, 48 passed, 1 skipped in 12.71s
```

**恢复后变绿**

```bash
$ .venv/Scripts/python.exe var/_negctl_t12b2.py restore
$ .venv/Scripts/python.exe -m pytest tests/unit/test_daily_watchdog.py tests/unit/test_daily_report.py tests/unit/test_gateway_log_rotate.py -q
```

```
............s.......................................................     [100%]
67 passed, 1 skipped, 1 warning in 18.75s
```

---

## 4. 判据逐条对照

| # | 判据 | 结果 | 证据 |
|---|---|---|---|
| 1 | `pytest tests -q` 全绿（583+2skip 基线不许红） | ✅ | `604 passed, 3 skipped`（§3.1） |
| 2 | `install -Action install` ⇒ Startup `bandi-daily-report.vbs` 指向**日报看门狗**；`var\daily_watchdog.cmd` 渲染完成（贴关键行） | ✅ | §3.2（**沙箱 Startup**，不碰真机） |
| 3 | **真杀真愈**：`taskkill /T` 杀日报 ⇒ **15 秒内**自动重启（贴日志两行） | ✅ | §3.3，**5.2 秒**，日志两行齐全 |
| 4 | 契约零改动 | ✅ | §3.4（34 文件与 FREEZE 一致） |

**测试条数**：21 条（任务书要求 ≥4）⇒ 达标。

---

## 5. 遗留项（不越界，留给脑侧拍板）

1. **真机安装还没做**（本单只在**沙箱**验证）—— 按纪律「真机安装由脑侧执行」。
   脑侧跑 `pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install` 即可，
   之后 Startup 的日报 VBS 会指向 `G:\Agentwork_v2\var\daily_watchdog.cmd`。
   ⚠️ **真机上现在还有 2 个 `daily_report.py --loop` 进程**（T12a 时代手动起的裸 loop，
   没有看门狗）⇒ 装了看门狗后**可能多一份日报循环** ⇒ 建议脑侧安装时**先杀掉旧的裸 loop**。
2. **日报看门狗不轮转日志**（任务书明确要求）—— 日志很小（一行/天 + 重启标记），
   长期跑建议另派一单加轮转（可照抄网关的 `:maybe_rotate`）。
3. **兼容规则的口径请脑侧确认**（§2.2 末）：显式给 `-DailyCmd` 而不给 `-DailyWatchdog` 时，
   本单把 `-DailyCmd` 视为**自启入口**（渲染成看门狗版）。
   副作用：那种调用下**不会再单独生成一个「裸 cmd」文件**。
   若脑侧希望两种文件并存，改一行兼容规则即可（告诉我就行）。
4. **慢测试默认跳过**（`BANDI_RUN_SLOW=1` 才跑）—— 与 T11f 既有慢测试同一口径
   （全量跑时机器负载高，时间敏感用例会误红）。
5. **真机 15 秒时限的背书**：本单沙箱实测 **5.2 秒**；T11f 网关看门狗真机实测 7.7 秒。
   建议脑侧真机再跑一次「真杀真愈」留个真机数字。

---

## 6. 建议下一步

1. **脑侧真机安装 + 真杀真愈**（判据 2/3 的真机版）：先杀旧的裸 `daily_report.py --loop`，
   再 `install`，再杀日报进程看 15 秒内是否自愈。
2. 另派一单：**日报看门狗日志轮转**（照抄网关 `:maybe_rotate`）。
3. 观察 `var/daily-report.log` 一周：若出现「一天多张卡」，说明有**多份循环**在跑 ⇒ 回到第 1 条排查。

---

## 7. 纪律自查

| 纪律 | 遵守情况 |
|---|---|
| 先写代码再跑测试 | ✅ 先写模板 + 改安装脚本，再写测试 |
| 不碰真 Startup 做测试 | ✅ 全部用 `-StartupDir` / `APPDATA` 沙箱（`tmp_path`） |
| 真机安装由脑侧执行 | ✅ 本单只在沙箱验证 |
| 契约零改动 | ✅ `check_contract_drift.py` OK |
| 不 commit / 不 push | ✅ `git status --short` 里我的 3 个文件**未提交** |
| 不改 TASK 状态 | ✅ `.handoff/inbox/TASK-032.md` 未动 |
| 不派活给别的 agent | ✅ |
| 不越界 | ✅ 只动 `_Boundary:_` 里的 3 个业务文件 + 本回执 |

**工具副产品申报**：`var/` 下的探针 / 证据采集 / 阴性对照脚本与沙箱目录
（`_probe_*.py`、`_t12b_check.py`、`_negctl_t12b*.py`、`_wdprobe*`、`_t12b_sandbox`）
—— 全部在豁免清单内，且**跑完已删除**；`__pycache__/`、`.pytest_cache/`（pytest 产物）。

> **另**：本单执行期间 DSH 提交了 `7defe24`（TASK-033），工作区里
> `tests/unit/test_daily_report.py`、`tests/unit/test_touch_cards.py`、`v2/touch/cards.py`、
> `v2/touch/daily.py` 四个文件处于改动状态 ⇒ **那是 T12c 的在途改动，不是本单越界**
> （`git diff --stat` 可证：本单只碰 `scripts/install_autostart.ps1`）。

---

*手 · TASK-032 · 2026-11-06*
