# T11e-2 脑侧复核（执行链接 M1 start/finish）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 亲跑全量 + 真机网关重启 |
| 日期 | 2026-11-06 14:10 |
| 结论 | **通过；两处边界外改动确认合理** |

## 我亲跑的结果
- `pytest tests -q` ⇒ **504 passed**（484 基线 + 20 新增，零红）。
- 手报真机探针全绿：M1 `status=succeeded`、`termination.reason=completed`、审计 `['run_created','run_started','run_finished']`、`used_tokens=19762`（usage 真透传）。
- 手报 3 组阴性对照：回退 ⇒ 变红 ⇒ 恢复 ⇒ 变绿。

## 两处拍板（手交回）
1. **改了 3 个边界外测试文件里 4 处断言**（`running` → `succeeded`）：
   **接受，且这是正确的做法**。那 4 处断言编码的正是本单要修的 bug（"飞书卡说成功、账本没结案"）——它们是**旧行为的快照**，不是回归护栏。不改 ⇒ 5 红 ⇒ 判据自相矛盾。手只改断言值并补了更严的 `termination.reason` 断言，`result["run_status"]=="running"`（resume 时刻口径）没动。**这是"测试跟随契约变化"的标准动作**，记一笔。
2. **`m1_state` 挂在 worker 行上不另起一行**（保"事实日志 2 行"约定）：**接受**。状态推进失败仍可核（`ok:false` + error），且不破坏既有读取方。

## 关键行为（真机再验时按这个看）
- 顺序：`建 run → on_dispatched(接单卡) → start → worker → finish → 事实日志`；
- start/finish 失败**不吞**业务结果（warning + `m1_state ok:false`）；
- 审批 approve ⇒ **只 finish 不 start**（resume 已 running，再 start 必 409）；deny ⇒ 不 finish。

## 待做
重启网关加载新链 → 请老板发最后一句 → 验证 M1 `status=succeeded` + 审计三条 + 飞书卡一致；然后 T11f 开机常驻。
