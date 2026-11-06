# TASK-037（V2；T13-2b）· M1 自启 + watchdog（重启后三条常驻自动恢复）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-07 02:35 脑验收：真机 install 三项启动项；真杀真愈约 4 秒；619+4skip；手进程 exit=1 未留回执，脑侧补录 RESULT-037） |
| _Boundary:_ | 新建：`scripts\m1_serve.ps1`、`scripts\m1_watchdog.cmd`；改：`scripts\install_autostart.ps1`；新建测试：`tests\unit\test_m1_watchdog.py`；`.handoff\outbox\RESULT-037.md` |
| _Depends:_ | T12b（网关+日报已由 Startup 自愈）；**事故 2026-11-07 00:31 重启：网关/日报自动回来了，M1 没有**（18085 拒绝连接） |
| 依据 | 交接件 2026-11-07 00:35 行；本轮恢复只能手工 `java -cp … RunApiServer --port=18085 --data-dir=var/m1-r2` |

## 1. 目标
机器重启后，**网关 + 日报 + M1** 三条常驻全部自动恢复；M1 挂了 15 秒内自愈。

## 2. 要改什么
### 2.1 `scripts\m1_serve.ps1`（前台启动器，watchdog 的子进程）
- 参数：`-Port 18085`、`-DataDir var\m1-r2`、`-RepoRoot`（默认本仓上两级）、`-M1Repo`；
- classpath 缓存：`var\m1-classpath.txt`；若不存在或 `pom.xml` 更新 ⇒ 用 `mvn -q dependency:build-classpath -Dmdep.outputFile=…` 重算；
- 编译：`mvn -q -o -DskipTests compile`（失败直接 exit 1，让 watchdog 重试并留日志）；
- 前台执行 `java -cp <classes>;<deps> agentrun.controlplane.http.RunApiServer --port=<Port> --data-dir=<DataDir>`；
- 日志：追加 `var\m1-server.log`（java stdout/stderr 都进）。
### 2.2 `scripts\m1_watchdog.cmd`（模板，ASCII 注释）
```
:loop
"__PWSH__" -NoProfile -File "__SERVE__" >> "__LOG__" 2>&1
echo %date% %time% m1-watchdog: serve exited, restart in 5s >> "__LOG__"
"%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
goto loop
```
- 占位符 `__PWSH__ / __SERVE__ / __LOG__`，由安装脚本渲染到 `var\m1_watchdog.cmd`；
- **不许出现 `timeout /t`**（本机坑）。
### 2.3 `scripts\install_autostart.ps1`
- 渲染 `var\m1_watchdog.cmd`；写 Startup `bandi-m1.vbs`（隐藏窗口）；
- `status` 打印三链路（网关 / 日报 / M1）：vbs 存在、watchdog 存在、进程数、日志大小、**M1 healthz 探测结果**；
- `uninstall` 同时删三项 vbs；
- `dryrun` 只打印计划。
### 2.4 测试（≥6 条）
1. 渲染后的 `m1_watchdog.cmd` 无占位符残留、含 pwsh/serve/日志路径；
2. 模板与渲染文件都不含 `timeout /t`；
3. `m1_serve.ps1` 含 `--port=`、`--data-dir=`、`RunApiServer`、classpath 缓存路径；
4. status 在沙箱 APPDATA 未安装时非 0、安装后 0 且报三项；
5. dryrun 输出三项 vbs 路径；
6. `-DataDir` 缺省为 `var\m1-r2`（不许改成 `%TEMP%`）。

## 3. 判据（脑侧真机）
1. `pytest tests -q` 全绿（基线 604+3skip 不许红）。
2. 真机 install ⇒ Startup 出现 **3 个** `bandi-*.vbs`（网关/日报/M1）。
3. **真杀真愈**：`taskkill /T` 杀 M1 ⇒ **15 秒内** `/healthz` 回 200（贴日志两行：退出 + 新启动）。
4. 契约零改动。

## 4. 纪律
先写代码再跑测试；不碰真 Startup 做测试（沙箱/干跑）；真机安装由脑侧执行；不 commit/push/改 TASK 状态；回执贴"渲染文件关键行 + 测试结果 + 杀进程自愈证据（若你真跑了）"。
