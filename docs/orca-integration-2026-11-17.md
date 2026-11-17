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

## 桥接器（已实现）

`scripts/orca_bridge.py`：

```powershell
python scripts/orca_bridge.py start --task-id <id> [--activate]
python scripts/orca_bridge.py sync --task-id <id>
python scripts/orca_bridge.py sync --task-id <id> --write-result --verdict PASS --summary "..."
```

- `start`：读班底任务 → 找/注册 Orca repo → `worktree create --surface chat` → 写 `assigned/started`；返回 worktree id。
- `sync`：读 Orca `worktree ps`，默认只读；只有 `--write-result` 才写回 `/api/tasks/{id}/result`，并把 Orca workspace 标为 `in-review`。
- 安全：`--surface chat` 硬编码；`parse_worktree_launch` 拒绝 terminal，不提供 bypass 开关；token 只读本地文件/环境，不打印。
- 单测：`tests/unit/test_orca_bridge.py`（10 passed）。

自动验证任务：`task_c01fcb4037`，Orca workspace `bandi-task_c01fcb4037-chat`；`start` 后状态 `doing`，`sync --write-result --verdict PASS` 后班底 `done`。

## 下一步

1. 把 `start` 接入 Bandi `POST /api/dispatch` 的 `orca:<agent>` 分支。
2. `sync` 挂后台 watcher 或在 worker 完成回调时触发；失败只写 `blocked`，不自动 done。
3. 增加 UI 入口/按钮，避免每次手工跑 CLI。
