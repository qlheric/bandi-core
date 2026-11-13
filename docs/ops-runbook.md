# 运维手册（T7）

## 启动/单实例

- 控制台：`python scripts\console.py`；启动时拿 `var/console/console.lock`，
  **已有实例 ⇒ 直接退出**（不再叠进程）。
- 飞书网关：`python scripts\feishu_gateway.py start --worker`；只保留 1 个 supervisor + worker。
- 端口：M1 `18085`、控制台 `18086`；不要占用 `18080`。

## 每天看什么

| 入口 | 用途 |
|---|---|
| `GET /api/health` | M1/网关/调度/待审批/brief |
| `GET /api/metrics` | 验收率、一次通过率、返工率、死信率、人工介入率、四权冲突数 |
| `GET /api/ops/doctor` | git 仓、任务账、合并队列、数据目录可写 |
| `GET /api/board` | 7 列业务看板 |
| `GET /api/merge-queue` | 待合并分支 |
| `GET /api/events` | SSE 状态流（任务/流水变化推送；断线回落 15s 轮询） |
| `var/console/tasks.jsonl` | 任务事件账（只追加） |
| `var/console/audit.jsonl` | 写操作审计 |

## 每周复算

```powershell
# 指标
Invoke-RestMethod http://127.0.0.1:18086/api/metrics | ConvertTo-Json -Depth 5
# 自检
Invoke-RestMethod http://127.0.0.1:18086/api/ops/doctor | ConvertTo-Json -Depth 5
# 合并队列
Invoke-RestMethod http://127.0.0.1:18086/api/merge-queue | ConvertTo-Json -Depth 5
```

判读：
- `four_way_conflicts > 0` ⇒ 有角色同权尝试，查任务事件/审计；
- `dead_letter_rate` 上升 ⇒ 重试/能力不足，先看 dead-letter 卡；
- `unverified_done > 0` ⇒ 有“没验证就完成”的漏网，按 T1 四权规则追。

## 工作区/合并

- worktree：`var/console/workspaces/job_<id>/`；分支 `task/job_<id>`。
- 成功 job 自动入合并队列；「合并下一条」顺序合并，冲突 `merge --abort` 停下问人。
- 清理：确认已合并/放弃后，用 `WorktreeManager.remove(...)` 回收；不要手删主仓分支。

## 故障处置

1. 控制台起不来：看 lock 文件/端口；确认没有旧进程。
2. 飞书无响应：看 `var/feishu-gateway.log` 长连接；重启后只留一个 supervisor。
3. 任务卡住：`GET /api/tasks/{id}` 看事件；检查 lease/worktree；不要直接改账本。
4. 合并冲突：不要强推；在 `merge-queue` 里看 conflict，人工裁决。
