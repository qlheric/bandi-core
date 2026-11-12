# L2-3 · `/code-review` 执行报告（run_review_command + 工作流）

> 命令 ID：`cmd-a631e3ff-5`（已执行；`/code-review` 的 handler 把工作流 prompt followup 回会话，本报告由执行代理按该 prompt 跑完）
> 说明：本机 delegation depth=0，执行代理无法再派子代理，五个透镜顺序执行；报告未按工作流第 11 步落 `doc/`（只读约束），由父代理落盘于此。
> 审查对象：TASK-061 / 提交 `8877d9c` 的三个文件；工作树另有修复改动，逐条标注。

## Code review

**Found 9 issues**（1 major、4 minor、4 nit）：

1. **待审批数在 M1 探不到时静默变成「下界」，页面当确定值显示且不进异常区**（major, 88）
   - `server.py:572-577` / `index.html:1674-1682`；`error` 单数与 `errors` 列表命名不一致。
   - 工作树状态：前端部分已修；`error vs errors` 现已统一为 `errors` 列表 + `partial=true`。

2. **新测试是弱断言，阴性对照不可能变红**（minor, 95）
   - `test_console_server.py:2364` 只断言 `"count" in`；已修为 `FakeM1(listed=[...]) + count == 1`。

3. **`stale` 每天固定误报一次「已过期」**（minor, 92）
   - `server.py:558-560` 零宽限；`loop.ps1` 跑完才写下一条并再等 60s ⇒ 08:30–08:31 假告警。
   - 工作树状态：已修，宽限 900s。

4. **新增 30s 缓存没有锁，且绕过本类可注入 TTL/时钟**（minor, 88）
   - `server.py:656-663`；已加 `threading.Lock`（时钟注入仍未接，记为后续）。

5. **同一份 M1 run 列表每轮刷新被拉两次**（minor, 85）
   - `index.html:2124-2132`；`/api/health` 与 `/api/approvals` 各拉一次，15 秒一轮。
   - 工作树状态：未修（需要合并缓存/响应，排下一单）。

6. **新注释插进原有注释块中间，切断 job_runner 解释**（nit, 95）
   - `server.py:650-651`；已把缓存注释移到 `get_job_runner()` 之后。

7. **brief 卡「未知」时把文件路径当副标题，兜底文案不可达，且不进异常区**（nit, 90）
   - `index.html:1671`；未修（服务端补 `reason` 需小改，排下一单）。

8. **注释说「本机时区」，实现硬编码 `Asia/Shanghai`，且绕过本仓 tz 兜底**（nit, 85）
   - 工作树状态：已修（`tz.zone` + `ZoneUnavailable`），并已验证系统 python 不再 500。

9. **`count_pending_approvals` 的 `data_dir` 默认值依赖 CWD**（nit, 82）
   - 工作树状态：已修（参数改必填）。

## 已检查、判定无问题

- XSS / 注入：新增卡片均经 `esc()` 出口，无用户可控文本。
- 硬编码凭据 / 路径穿越 / 反序列化：无。
- 只读性：两个新 helper 不写文件，健康探针无写入副作用。
- 鉴权：`/api/health`、`/api/approvals` 原本只读不鉴权，新增字段无 secret。
- AGENTS.md 边界：13 个文件均在声明范围内（`.handoff/` 已申报，`docs/reviews/` 属 L2 留痕要求）。

## 总体结论

需求主体已落地、方向正确，无 blocker；但「不伪装」只做了一半（major #1 + 弱测试 #2）。工作树已修 #1（口径与命名）、#2、#3、#4、#6、#8、#9；#5、#7 留待下一单。
