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

## 控制台 API / UI / watcher（已连接）

### API

- `GET /api/tasks/{id}/orca`：只读 Orca 状态，不写任务账。
- `POST /api/tasks/{id}/orca`：派到 Orca chat worktree，写 `assigned/started`；返回 `workspace`。
- `POST /api/tasks/{id}/orca/sync`：读 Orca；只有 `write_result=true` 才回写 `/result`。
- 三个端点都走控制台统一 token 闸；写操作写 `audit.jsonl`。

### UI

任务抽屉里新增「派到 Orca」按钮（仅无 `run_id` 且可派状态显示），调用 `POST /api/tasks/{id}/orca` 并提示 workspace；不再需要手工跑 CLI。

### watcher

```powershell
python scripts/orca_bridge.py watch --once
python scripts/orca_bridge.py watch --interval 15
```

- 只处理 `agent=orca:*`、`status=doing`、有 `run_id` 的任务。
- worker 完成后写 `submitted` 事件，任务进 **review**（不自动 done），保留人工验收。
- 失败写 `failed`；同一 workspace 用幂等键，不重复写。
- 当前是**显式运行的 watcher**，尚未注册为 Windows 计划任务；这样不会在没人看时自动验收。

### 端到端验证

- 任务 `task_ab1a793705`：API `start` → Orca workspace `bandi-task_ab1a793705-chat` → Claude 完成 → watcher 写 `submitted`（`review`）→ `sync write_result=true` → `done`（report PASS 自动验收）。
- 回归：`tests/unit/test_console_server.py` + `tests/unit/test_orca_bridge.py` = **148 passed**。

## P0 加固（2026-11-17 晚）

1. **审批门**：`policy.orca_dispatch_blocker` 在 `POST /api/tasks/{id}/orca` 调 bridge 前拦高风险未批准任务；写入 `needs_human`，返回 409 `approval_required`。真实验证：`task_99fd58abe4` 被 409 拦下，未建 workspace，随后标 `superseded`。
2. **watcher 常驻**：`scripts/orca_watch.py` 作为控制台进程内后台线程启动；每轮写 `var/orca-watch-heartbeat.json`；`/api/health` 暴露 `orca_watch`（present/ok/age_s/stale/last_error）。控制台 watchdog 自愈时自动重建；`BANDI_ORCA_WATCH=0` 可关闭。
3. **证据门**：`sync --write-result --verdict PASS` 必须给 `--tests-detail`；同时核 worktree `git status`：report/test 必须干净，implement/fix 必须有改动。无证据不能写 PASS。

验证：`test_console_server.py + test_orca_bridge.py + test_orca_watch.py + test_policy.py` = **161 passed**；`scripts/verify.py` 制度 5/5、运行 4/4。

## P1 加固（2026-11-17 晚）

- **agent doctor**：`python scripts/agent_doctor.py` 列出 CLI、版本、路径、登录入口；`--json` / `--strict` 可用。当前 11 个已装、核心无缺失。
- **并发上限**：`BANDI_ORCA_MAX_ACTIVE` 缺省 2；`start_task` 在派发前数 `agent=orca:*` 且 `status=doing` 的任务，满了直接拒绝，避免绕开班底队列无限开 worker。
- **取消/同步**：任务抽屉在已有 `run_id` 的 Orca 任务上显示「同步 Orca」「取消 Orca」；取消走 `POST /api/tasks/{id}/orca/cancel`，成功会 `worktree rm --force` 并把任务退回 `human`。
- **Agent 选择**：任务「交给谁」新增 Orca Claude/Cursor/Codex/Kimi/OpenCode/Grok/Hermes/Qoder；新建或重试时自动走 `/orca`，不再误走 `/api/dispatch`。
  - 若 workspace 被 Hindsight/indexer 等程序占用，Orca 会拒绝删除；接口返回 **409 orca_workspace_busy**，需先在 Orca 面板关闭该 workspace，不会谎报取消。
- 预算仍不能由 Bandi 硬扣：Orca 的 token/成本在其模型侧，Bandi 只做并发/任务状态；下一步要按 provider usage 补对账。

### 模块位置

- 桥实现已下沉到 `v2/console/orca.py`；`scripts/orca_bridge.py` 只保留 CLI 兼容入口。
- watcher 实现在 `v2/console/orca_watch.py`；`scripts/orca_watch.py` 只保留兼容导出。
- `v2/console/server.py` 不再 import `scripts`，健康接口读 v2 watcher 心跳。

## P2 控制面闭环（2026-11-18）

- **失败/超时**：watcher 新增
  - `BANDI_ORCA_START_GRACE_MIN`（缺省 5）：workspace 丢失超过 grace ⇒ 写 `failed`；
  - `BANDI_ORCA_TASK_TIMEOUT_MIN`（缺省 1440）：超过运行阈值 ⇒ 写 `needs_human`，不假装完成；
  - 所有失败/超时事件带幂等键，重复轮询不重复落账。
- **活跃视图**：新增 `GET /api/orca/active`；控制台业务看板顶部显示「Orca 活跃」，列出 agent/状态/运行时长。
- JS 语法检查：`node --check` 通过；此前任务表单多余引号的阻断已修。

## 下一步

1. 观察 watcher 30s 轮询对 Orca 的开销；已随控制台常驻，不再单独注册计划任务。
2. 自动验收仍只对 report/test PASS；代码类保持人工验收。
3. 把 Orca 失败分类映射到 Bandi `blocked/needs_human` 的细分码。
4. 预算对账仍待做；bridge/watcher 已下沉到 `v2`。
