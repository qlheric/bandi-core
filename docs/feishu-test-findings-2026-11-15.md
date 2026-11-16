# 飞书真实测试问题清单（2026-11-15）

> 范围：本次从界面重设计到飞书真实下单发现的问题。
> 状态：已修 / 待补，均有提交或运行证据。

## 1. 团队页卡片挤压、右侧裁切

- 现象：4 列卡片，名字+能力+已验不换行，右侧被裁。
- 修复：改两列、头部允许换行、窄屏一列。
- 证据：Playwright 2065px 宽无横向溢出；提交 `b092423`。

## 2. 首页看不到业务流转

- 现象：只有系统状态和 run，缺「接单→推进→验收→完成」。
- 修复：新增业务流转轨道、下一步动作、新建业务入口。
- 证据：提交 `12e8b86`；截图 `var/console-flow.png`。

## 3. 新建业务没有验收标准/指派/一键派单

- 修复：业务表单补验收标准、项目、指派员工、建完直接派单；派单失败任务保留。
- 证据：提交 `eda496f`。

## 4. 任务详情没有验收/打回/重试

- 修复：按状态显示快捷动作；验收写 `signed`，打回写 `rejected`，重试重新派单。
- 证据：真实飞书单 `task_a512380bc6` 从 review 验收为 done；提交 `4e9352a`。

## 5. 同一 run 生成两条任务，事件写错占位单

- 现象：M1 占位单 + 飞书单重复；飞书单停在 todo，结果写到占位单。
- 修复：任务按 run 去重（优先飞书）；事件优先写飞书任务；网关事件带 task_id。
- 证据：提交 `f3081f4`、`56b2fa9`、`7be6a1c`。

## 6. M1 失败被标成完成

- 现象：复杂单 `tool_error`，任务仍是 done，老板看不到失败。
- 修复：按 worker `success` 判断，失败写 blocked。
- 证据：提交 `0dd17cb`。

## 7. 长报告被塞进飞书卡片，截断且无文件

- 修复：长文落 `docs/reports/feishu-*.md`；卡片只放短摘要+路径；识别 M1 自己写出的报告文件并回发。
- 证据：提交 `6c50276`、`7be6a1c`；真实报告 `docs/reports/bandi-full-report-20261116.md` 已发飞书。

## 8. 飞书文件上传权限缺失

- 现象：上传附件返回 400，缺 `im:resource:upload` / `im:resource`。
- 修复：老大开通权限后亲验发送成功（`om_x100b60a9…`）。
- 证据：提交 `680f7c6`。

## 9. M1 worker 在 G:\Agentwork_v2 上 ACL 失败

- 现象：复杂单 5 分钟后 `tool_error`；worker 自述 pwsh ACL grantWrite 失败。
- 修复：ACL 诊断补 WRITE_OWNER；M1 复跑成功并生成 8705 字节报告。
- 证据：`var/acl-recovery-20261116/`；任务 `task_e827e8418c` done。

## 10. 终态任务被迟到的失败事件改回异常

- 现象：人工已打回的任务，又被 M1 同步的 failed 事件改成 blocked。
- 修复：done / rejected / dead_letter 为终态，迟到事件只记账不改状态；新增单测。
- 证据：`tests/unit/test_task_sync_fixes.py`。

## 11. 网关重复进程

- 现象：看门狗与管理脚本各起一套网关，存在抢消息风险。
- 修复：停掉重复一套，仅保留看门狗链；健康检查 gateway=True。
- 证据：进程只剩一对 `31712/81412`。


## 12. metrics 与看板口径不一致

- 现象：metrics 按任务账，board counts 还混入 run/job 卡。
- 修复：`/api/board` 新增 `task_counts`/`task_total`，前端徽标改用任务计数；全卡 `counts` 保留。
- 证据：`tests/unit/test_console_board.py`；线上 `task_total=13`、`metrics.total=13`。

## 13. README 文档漂移

- 修复：状态更新到 2026-11-16，测试 913，飞书与控制台已落地，补控制台启动命令。
- 证据：`README.md`；提交 `5e9a667`。

## 14. 失败任务没有换本地 Agent 的出口

- 修复：任务详情 blocked/rejected/dead 状态新增「换本地 Agent」，用 Cursor 只读重派。
- 证据：Playwright 实测按钮渲染；提交待补。


## 15. 失败任务没有自动重试

- 修复：网关 runner 层对 worker 失败自动重试一次；只重试一次，审批路径不重试，第二次不发接单卡。
- 证据：`scripts/feishu_gateway.py` 的 `_runner_with_retry`；`retry-events.jsonl` 观测账；metrics 暴露 `retry_attempts/retry_succeeded/retry_rate`。


## 16. 历史 superseded 任务物理归档

- 处理：把 5 个历史 M1 占位任务 / 22 条事件移出当前 `var/console/tasks.jsonl`，写入 `var/console/archive/tasks-superseded-*.jsonl`。
- 保留：原账备份 `var/console/tasks.jsonl.*.bak`；审计账未改。
- 证据：归档后任务 8 条，`board.task_total=8`、`metrics.total=8`；脚本 `scripts/archive_superseded_tasks.py` + 单测 2 条。


## 17. ZCode 登录决策（2026-11-16）

- 桌面端已登录，但 CLI 登录返回 `System credential storage is unavailable`，与桌面凭据不共享。
- 老板决定：不阻塞主线；Bandi 继续用 Z.AI 直连，ZCode 从模型目录隐藏。
- 证据：`zai` health=ok；`zcode` degraded；`model_catalog` 不再输出 zcode。



## 18. 收单即落任务账（2026-11-17）

- 问题：网关收到消息、建了 run，但在 worker 前退出；任务账没有该消息，老板只看到一个没有正文的 M1 占位单。
- 修复：`Gateway.handle_message` 在产品闸门之后、派单之前先 `_record_task("created", ...)`，写入 event_id / 原文预览 / 标题 / source=feishu；后续 assigned/result 事件复用同一 `feishu_task_id`，不再重复建。
- 效果：网关再退出，任务仍在看板，可以从任务重试；不再出现“消息丢了、账上只有 run”的隐形丢单。
- 证据：全量 **932 passed / 4 skipped**；新增回归 `test_task_written_before_runner_failure`。
- 边界：这是“不丢任务”，不是自动重放；自动重放仍需从任务账取正文重派。



## 19. 入站自动重放 + 控制台看门狗（2026-11-17）

- 入站全文落 `var/feishu-inbox.jsonl`；正常返回才标 done，网关崩溃留下的 pending 由启动扫描重派（默认超过 600 秒）。
- 重放使用新 event_id（`:replay`），不会命中旧去重键；任务账仍可追溯。
- 控制台看门狗进仓：`scripts/console_watchdog.cmd` + `scripts/install_console_autostart.ps1`；Startup VBS 指向仓内脚本，日志 10MB 轮转。
- 已归档 5 条 superseded 任务/17 条事件到 `var/console/archive/tasks-superseded-20261117-003859.jsonl`。
- 证据：全量 **935 passed / 4 skipped**；`replay_pending` 回归、inbox 单测通过。



## 20. 未验收 done 清理（2026-11-17）

- 8 条 `done` 无 `verified_by`：4 条有真实产物，已由 lead 亲验（插件报告、桌面宠物、两份完整报告）；4 条是历史测试/首跑/控制台摘要。
- 历史测试 4 类（含 5 条任务）标 `superseded` 并物理归档；不冒充业务交付。
- 归档后 `metrics.total=6`、`unverified_done=0`，归档文件 `var/console/archive/tasks-superseded-20261117-004402.jsonl`。
- 证据：任务事件时间线 + `GET /api/metrics`。

## 剩余

- 自动重试只做了一次，且只覆盖 worker 失败；审批/工具权限类失败仍需人工处置。
- 新飞书任务创建时已自动把同 run 的 M1 占位单打回收口；历史 superseded 单已物理归档到 `var/console/archive/`。
- 建议下一轮补：真实业务单复盘、自动重试的可观测指标。
