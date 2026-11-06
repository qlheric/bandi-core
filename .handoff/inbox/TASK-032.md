# TASK-032（V2；T12b）· 日报守护：崩了自愈（与网关同款 watchdog）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 19:40 脑验收：604+3skip；真杀真愈 5.2s；兼容规则接受） |
| _Boundary:_ | 改：`scripts\install_autostart.ps1`、`scripts\feishu_gateway.py`（**不许改**，仅当需要复用 logger 时）；新建：`scripts\daily_watchdog.cmd`（模板）；改测试：`tests\unit\test_gateway_log_rotate.py`（或新建 `tests\unit\test_daily_watchdog.py`）、`.handoff\outbox\RESULT-032.md` |
| _Depends:_ | T12a（583+2skip；日报 loop 已真跑：下一次 2026-11-07T09:00） |
| 依据 | 现状缺陷：Startup 的 `bandi-daily-report.vbs` 直接跑 `daily_report.py --loop`，**崩了没人拉**；网关有 watchdog，日报没有 ⇒ 明天 09:00 可能静默缺席 |

## 1. 目标（一句话）

日报进程**崩了 5 秒后自动重起**，与网关同等可靠——老板可以永远不知道"它挂过"。

## 2. 要改什么

### 2.1 新建 `scripts\daily_watchdog.cmd`（模板，ASCII 注释，与网关同风格）
```bat
@echo off
cd /d "__REPO__"
set "LOGFILE=__DAILY_LOG__"
if not exist "%LOGDIR%" mkdir "%LOGDIR%" 2>nul
:loop
"__PYTHON__" "__DAILY__" --loop >> "%LOGFILE%" 2>&1
echo %date% %time% daily-watchdog: report loop exited, restart in 5s >> "%LOGFILE%"
"%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
goto loop
```
- 占位符 `__REPO__ / __PYTHON__ / __DAILY__ / __LOGFILE__ / __LOGDIR__`，由安装脚本渲染到 `var\daily_watchdog.cmd`；
- **不轮转日志**（日报日志很小；如需轮转另单）。

### 2.2 `scripts\install_autostart.ps1`
- 渲染 `var\daily_watchdog.cmd`；
- Startup 的 `bandi-daily-report.vbs` 改成指向 **daily watchdog**（此前指向 `daily_report.cmd`）；
- `-Action status` 打印日报链路：vbs 存在、watchdog 存在、当前日报进程数、日志大小；
- `-Action uninstall` 同时删除两项 vbs；
- **幂等**，不碰数据、不需要管理员。

### 2.3 测试（≥4 条）
1. 渲染出的 `var\daily_watchdog.cmd` **无占位符残留**、含仓根/venv python/`--loop`；
2. 模板与渲染文件里**都不出现** `timeout /t`（本机坑，见 T11f）；
3. install dryrun 输出含 `daily_watchdog.cmd` 与两项 vbs 路径；
4. status 在未安装时非 0、安装后 0（沙箱 APPDATA，仿 T11f 已有写法）。

## 3. 判据（脑侧真机）
1. `pytest tests -q` 全绿（583+2skip 基线不许红）。
2. `install -Action install` ⇒ Startup `bandi-daily-report.vbs` 指向 **daily watchdog**；`var\daily_watchdog.cmd` 渲染完成（贴关键行）。
3. **真杀真愈**：`taskkill /T` 杀日报进程 ⇒ **15 秒内**自动重启（贴日志两行：退出 + 新循环日志「下一次日报：…」）。
4. 契约零改动。

## 4. 纪律
先写代码再跑测试；不碰真 Startup 做测试（用干跑/沙箱）；真机安装由脑侧执行；不 commit/push/改 TASK 状态。
