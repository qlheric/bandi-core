# TASK-028（V2；T11f）· 开机常驻：Startup + 看门狗 + 日志轮转（免管理员）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 15:40 脑验收：521 passed + 2 skipped；真机安装 Startup vbs；真杀真愈 3s 起进程/10s 重连；轮转真验；两处测试脆弱已修） |
| _Boundary:_ | 改：`scripts\feishu_gateway.py`（加 `--log-file`/轮转 helper，仅此）；新建：`scripts\install_autostart.ps1`、`scripts\feishu_watchdog.cmd`（模板，由安装脚本生成到 Startup 文件夹）、`tests\unit\test_gateway_log_rotate.py`、`.handoff\outbox\RESULT-028.md` |
| _Depends:_ | T11e-2（504 绿；gateway 14:02:54 带新链在跑） |
| 依据 | 真机：网关现在挂在 DSH 终端会话，DSH 重启就掉；`schtasks /Create ONLOGON` 需要管理员（实测 Access denied） |

## 1. 目标（一句话）

**不需要管理员权限**地让网关"开机自启、挂了自愈、日志不爆盘"：装一次，之后老板不用管。

## 2. 要交付什么

### 2.1 `scripts/install_autostart.ps1`（安装/卸载/状态）
```powershell
pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install   # 默认
pwsh -NoProfile -File scripts\install_autostart.ps1 -Action status
pwsh -NoProfile -File scripts\install_autostart.ps1 -Action uninstall
```
- **install**：在 `$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\` 写 `bandi-feishu-gateway.vbs`（**用 VBS 隐藏窗口**调 watchdog，避免开机弹黑窗）；
  - 内容只做一件事：`WScript.Shell.Run "cmd /c ""<repo>\var\feishu_watchdog.cmd""", 0, False`；
  - 同时写 `var\feishu_watchdog.cmd`（见 2.2）；
  - 打印安装路径与「下次登录生效；现在可手动跑一次」提示；
- **status**：打印安装文件是否存在、是否指向正确路径、当前是否运行（有无 gateway 进程）、日志大小；
- **uninstall**：删 Startup 的 vbs（保留 watchdog 与日志，不删数据）；
- 幂等；全程**不需要**管理员（只写用户 Startup 目录）。

### 2.2 `var\feishu_watchdog.cmd`（由 install 生成；循环自愈 + 启动前轮转）
```bat
@echo off
cd /d <repo>
:loop
if exist var\feishu-gateway.log ( (call :rotate) )
<venv>\Scripts\python.exe scripts\feishu_gateway.py start --worker >> var\feishu-gateway.log 2>&1
echo %date% %time% watchdog: gateway exited, restart in 5s >> var\feishu-gateway.log
timeout /t 5 /nobreak >nul
goto loop
:rotate
rem 超过 5 MB ⇒ 轮转为 .1（只保留一份 .1）
```
- 关键：**进程退出后 5 秒自动重启**，无限循环；日志 >5MB 时轮转一次（`feishu-gateway.log.1`）。

### 2.3 `scripts/feishu_gateway.py`
- 加 `--log-file PATH`（缺省无 ⇒ 保持现在 stdout 行为，**不许改既有日志内容**）；
- 加 `--log-max-bytes`（缺省 5MB）+ 简单轮转（`RotatingFileHandler` 或启动前检查）；
- 仅接线，不改业务逻辑。

### 2.4 测试（≥5 条，纯函数/文件级）
1. `_rotate_if_needed(path, max_bytes)`：小于阈值不动；超过 ⇒ 生成 `.1` 且原文件清空；
2. `.1` 已存在时再轮转 ⇒ 覆盖 `.1`（只保一份）；
3. `--log-file` 给了 ⇒ 日志写文件而非 stdout（用 tmp 路径跑 `build_logger`);
4. install 脚本生成 vbs 内容含正确 repo 路径（用 `-WhatIf`/`-Action dryrun` 输出，不真写 Startup）；
5. `-Action status` 在未安装时输出"未安装"且 exit code 非 0。

## 3. 判据（脑侧真机执行）
1. `pytest tests -q` 全绿（504 基线不许红）。
2. 装：`-Action install` ⇒ Startup 出现 vbs（贴路径）。
3. **自愈真验**：手动 `Stop-Process` 网关 ⇒ **15 秒内**自动重启并重新 `connected to wss://`（贴日志两行：退出 + 重连）。
4. **轮转真验**：把日志造到 >5MB（或临时调低 `--log-max-bytes` 验证）⇒ 出现 `.1`，新日志继续写。
5. `-Action uninstall` ⇒ vbs 消失。
6. 契约零改动。

## 4. 纪律
先写代码再跑测试；**不要真写 Startup 目录做测试**（用干跑）；真机安装由脑侧执行；不 commit/push/改 TASK 状态。
