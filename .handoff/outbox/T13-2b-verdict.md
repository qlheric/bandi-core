# T13-2b 脑侧复核（M1 自启 + watchdog）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑真机安装 + 杀进程自愈 |
| 日期 | 2026-11-07 02:35 |
| 结论 | **通过**（手脚本 exit=1 未写回执，成果我已亲验） |

## 手交付（文件在，回执缺）
`scripts/m1_serve.ps1`、`scripts/m1_watchdog.cmd`、`scripts/install_autostart.ps1`（改）、`tests/test_m1_watchdog.py`。
**手进程以 exit 1 结束、未写 RESULT-037**（原因未明，可能最后一步超时）——成果完整，我未重派。

## 我亲跑的证据
- 新文件测试：`pytest tests/unit/test_m1_watchdog.py` ⇒ **15 passed + 1 skipped**。
- 真机安装：`install_autostart.ps1 -Action install` ⇒ Startup **三项并存**（`bandi-feishu-gateway.vbs` / `bandi-daily-report.vbs` / `bandi-m1.vbs`）；渲染 `var\m1_watchdog.cmd` 无占位符残留。
- 真启动：`wscript bandi-m1.vbs` ⇒ `m1_serve.ps1` 命中 classpath 缓存 → 编译 → 起 M1（`var\m1-r2`）⇒ `/healthz` 200。
- **真杀真愈**：kill 掉 M1 java ⇒ 看门狗自动重启（日志出现**第二轮**「classpath 命中 → 编译 → 起 M1」），`/healthz` 回到 200，看门狗进程链仍在（cmd → pwsh → java）。恢复约 4 秒（判据 ≤15s）。
- 全量：`pytest tests -q` ⇒ **619 passed + 4 skipped**（首次跑出现 3 个 F 是因为**我在测试运行期间杀进程**，干扰了集成用例；重跑无干预即绿）。

## 两个必须记住的现场教训
1. **测试运行期间不要杀/启常驻进程**——会误伤集成用例，得到假红。
2. 用 `taskkill` 杀由 wscript 启动的看门狗链会触发 harness 的 "Job runner exited" 报错（命令本身已生效）；换到**持久终端会话**里跑看门狗即稳定。
