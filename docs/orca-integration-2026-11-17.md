# Orca 接入班底：A 闭环验证（2026-11-17）

## 结论

Orca 可以作为班底的**执行/监控层**：班底任务下达后，在 Orca 生成以任务号命名的可见 worktree，人在 Orca 面板看 running/done；结果回写班底任务账。

本次已跑通一条真实只读任务，**未做自动派单桥接**，是人工触发验证。

## 闭环证据

- 班底任务：`task_0e33b036fa`（report，低风险，只读）
- Orca repo：`Agentwork_v2`，repo id `f1efd210-94ee-4004-a939-b68d5f4d8602`
- Orca worktree：`bandi-task_0e33b036fa-chat`
  - id：`f1efd210-94ee-4004-a939-b68d5f4d8602::C:/Users/38628/orca/workspaces/Agentwork_v2/bandi-task_0e33b036fa-chat`
- 启动命令（安全 surface）：
  `orca worktree create --repo id:<repo> --name bandi-<task_id>-chat --no-parent --agent claude --surface chat --prompt "<任务全文>" --activate --json`
- 班底事件：`assigned` → `started`（`agent=orca:claude`，`run_id` 记录 worktree id）
- 结果：Claude 输出只读报告；`git status --short` 为空；结果以 `verdict=PASS` 写回 `/api/tasks/{id}/result`，`policy:auto` 自动签收为 `done`。
- 证据截图：`G:\Agentwork_v2\var\orca-chat.png`、`G:\Agentwork_v2\var\orca-worktree2.png`

## 安全发现（必须先修）

Orca 对 **Claude terminal agent** 硬编码 `--dangerously-skip-permissions`。第一次 `--agent claude`（默认 terminal）停在了 Bypass Permissions 确认页；未接受，已关闭并移除该 worktree。

**规则**：Bandi→Orca 的 Claude 任务一律用 `--surface chat`；禁止用默认 terminal 启动 Claude，除非 Orca 提供可验证的非 bypass 权限模式。其他 agent（Codex 等）同样要先核对启动参数。

## 下一步

1. 写 `scripts/orca_bridge.py`：建班底任务 → 调 Orca CLI `worktree create --surface chat` → 记录 assigned/started。
2. 结果回收：轮询 `orca worktree ps` 或读取 Orca 结果，写回 `/api/tasks/{id}/result`；失败写 `blocked`。
3. 桥接器禁止把 token 写进 prompt/日志；只通过本地 token 文件访问控制台。
