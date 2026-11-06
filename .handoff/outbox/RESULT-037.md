# RESULT-037（补录 · 脑侧代写）

> 手进程以 exit 1 结束、未留回执；本文件由脑侧按亲验证据补录，避免"交付无账"。

## 交付文件
- `scripts\m1_serve.ps1`（前台启动器：classpath 缓存 `var\m1-classpath.txt`、`mvn -q -o -DskipTests compile`、`java -cp … RunApiServer --port=18085 --data-dir=var\m1-r2`、日志追加 `var\m1-server.log`）
- `scripts\m1_watchdog.cmd`（模板：`ping -n 6` 延时、无 `timeout /t`、退出即 5 秒重起）
- `scripts\install_autostart.ps1`（渲染 `var\m1_watchdog.cmd`、Startup `bandi-m1.vbs`、status 三链路含 healthz 探测、uninstall 三项）
- `tests\unit\test_m1_watchdog.py`（15 passed + 1 skipped）

## 判据证据（脑侧亲跑）
1. 单文件测试 15 passed / 1 skipped；
2. install ⇒ Startup 三项并存；渲染文件无占位符；
3. `wscript bandi-m1.vbs` ⇒ M1 起来，`/healthz` 200；
4. kill M1 ⇒ 看门狗自动重启（日志第二轮启动序列），恢复约 4 秒；
5. 全量 `pytest tests` ⇒ 619 passed + 4 skipped（无干预重跑）。
