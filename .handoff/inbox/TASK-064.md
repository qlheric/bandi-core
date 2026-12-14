# TASK-064　修复 Go-Live approved_emails 非确定顺序（TASK-063 打回项）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-15 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-15 脑验收：76 passed；approved_emails 顺序稳定） |
| **_Boundary:**（只许动） | 改 `v2/portal/approvals.py`、`tests/unit/test_portal_approvals.py`；新增 `.handoff/outbox/RESULT-064.md`；不改其它文件 |
| **_Capability:**（只许用） | 读文件、改 Boundary 文件、跑本地 pytest；不得 commit/push、不得联网、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-063（未验收；当前工作区改动） |
| **_Commit:_**（对应提交） | b83a5b5 |

## 1. 目标（一句话）
`approvals.go_live_status(...)` 返回的 `approved_emails` 必须稳定按 **business → risk** 的步骤顺序，不受 `approvals/` 目录遍历或文件创建顺序影响；修复 TASK-063 亲跑发现的 flaky failure。

## 2. 复现（必须亲跑并贴回执）
```powershell
Set-Location 'G:\Agentwork_v2'
& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py::test_go_live_business_then_risk_approved -q
```
当前失败：`assert ['risk@client.com', 'biz@client.com'] == ['biz@client.com', 'risk@client.com']`（实际受目录顺序影响；手跑可能碰巧通过）。

## 3. 修复要求
- 修改 `v2/portal/approvals.py`：`approved_emails` 按批准步骤排序（business 在前、risk 在后），并只包含唯一邮箱；若实现用字典/集合，显式排序。
- 在 `tests/unit/test_portal_approvals.py` 增加测试，确保不论 approval 文件创建/遍历顺序，`approved_emails == [BIZ, RISK]`；至少重复运行 3 次不受随机顺序影响。
- 不得改变其它语义（错误码、快照哈希、OTP、审计、认证行为）。

## 4. 验收判据（必须可执行）
| # | 判据 | 怎么验 | 期望 |
|---|---|---|---|
| 1 | 修复后新单测 | `& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_approvals.py -q` | 全部 passed（原 30 个 + 新增顺序测试） |
| 2 | 旧认证不破 | `& '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_auth.py -q` | 31 passed |
| 3 | 边界 | `git status --porcelain -uall` | 只有 Boundary 文件（外加 TASK/决策文档） |

## 5. 禁区
- 不改 `v2/console/server.py`、`fde-ui/**`、`docs/**`、`v2/fde/**`、`v2/portal/auth.py`、`models.py`、`snapshots.py`、`otp.py`、`.gitignore`。
- 不联网、不 commit/push、不写 raw OTP/token、不调其它 agent。

## 6. 回滚
恢复 `v2/portal/approvals.py`、`tests/unit/test_portal_approvals.py` 到 TASK-063 交付前状态（脑提交前），删除 `RESULT-064.md`。

## 7. 回执
写 `.handoff/outbox/RESULT-064.md`：复现失败输出、修复 diff 摘要、三条验收真实输出、边界核对、回滚。

