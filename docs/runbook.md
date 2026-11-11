# 班底 Runbook（触发条件 / 回滚步骤 / 验证方式 / 负责人）

> 本文件是第⑦步「监控可回滚」的确定性产物：每条步骤一行、可执行、有负责人。
> 适用：M1 控制面（18085）、控制台（18086）、飞书网关、日报/简报调度。

## 触发条件

1. `GET http://127.0.0.1:18085/healthz` 返回 `degraded:true` 或 HTTP 非 200 —— 负责人 DSH
2. 控制台 `GET /api/health` 中 m1.ok=false 或 gateway.running=false —— 负责人 DSH
3. 日报/简报在 09:00/08:30 后 10 分钟仍无当日产物 —— 负责人 DSH
4. 飞书网关长连接连续重连超过 5 次 —— 负责人 DSH

## 回滚步骤

1. 停止受影响服务进程（M1：结束 18085 监听进程；控制台：结束 18086 监听进程）—— 负责人 DSH
2. 运行 `scripts\rollback.ps1 -Execute` 恢复到最近一次通过八步门的提交（默认 dry-run）—— 负责人 DSH
3. 重启 M1/控制台（`Startup` 自启或 `scripts/dev_up.ps1`）—— 负责人 DSH
4. 验证 `healthz` 为 `degraded:false` 且 `verify.py --level all` 通过 —— 负责人 DSH
5. 在 `.handoff/outbox/` 记录事故与回滚证据 —— 负责人 DSH

## 验证方式

1. `curl http://127.0.0.1:18085/healthz` ⇒ `ok=true, degraded=false`
2. `curl http://127.0.0.1:18086/api/health` ⇒ m1 正常
3. `python scripts\verify.py --level all` ⇒ 制度层与运行层全过
4. `python scripts\dev_gate.py --scope tracked` ⇒ 八步门无红或全部有记录

## 负责人

- 一线处置：DSH（脑）
- 升级：老大（涉数据/资金/发布时一票否决）
