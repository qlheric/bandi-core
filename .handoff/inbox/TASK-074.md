# TASK-074　Engagement 数据分级成为派单权威（P1）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-16 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-16 脑验收：数据分级权威+policy 37 passed；Console 237 passed；Portal/只读 52 passed） |
| **_Boundary:**（只许动） | `v2/console/policy.py`、`v2/console/server.py`、`tests/unit/test_policy.py`、`tests/unit/test_data_level_authority.py`（新增）、`.handoff/outbox/RESULT-074.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`；允许 `.venv/Scripts/python.exe` 一次性内联脚本对 Boundary 已存在文件做每处唯一命中的精确替换并核对 diff（长脚本可放仓外临时目录、跑完自删并在回执申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | TASK-072（`8c99d21`）、TASK-073（`cacecc5`）已验收 |
| **_Commit:_**（对应提交） | 4515f8f |

## 1. 目标

修补“请求体把 L3 任务降成 L1 就放行”和“Orca 派单没走数据分级闸”：Engagement 的 `data_level`（`v2.fde.store.load_engagement`）是唯一权威；任务自身等级只能更严不能降级；派发 `/api/dispatch` 与 `/api/tasks/{id}/orca` 都过同一 `cloud_dispatch_blocker`。L2/L3/未知一律阻断云派单，L1 才放行。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `a2e7490`；既有未跟踪 `fde-portal/review-receipts/` 与工具生成的 `fde-ui/review-receipts/` **都不读、不改、不提交**。基线 FDE/Portal 与 Console 回归见上一单回执。

## 2. 契约

只改 Boundary，不动任务模型/Portal/FDE/前端。

### A. `v2/console/policy.py`

1. 新增纯函数 `effective_data_level(engagement_level: Any, task_level: Any = "") -> str`：
   - `DATA_LEVELS = {"L1","L2","L3"}`，严格度序 `L1 < L2 < L3`；
   - Engagement 等级必须有效，否则返回 `"L3"`（fail-closed）；
   - 任务自身等级为空 → 返回 Engagement 等级；有效 → 返回两者中更严的（L3 压 L2 压 L1）；非空但未知 → `"L3"`；
   - 大小写/首尾空白按现有口径规整；不改变 `cloud_dispatch_blocker` 现有旧内部任务（无 engagement_id）兼容语义。
2. `cloud_dispatch_blocker` 可保持签名不变（或新增可选参数但旧调用/旧测试继续通过）。

### B. `v2/console/server.py`：`/api/dispatch`

3. 在 `_serve_dispatch` 构造 `gate_task` 时：
   - 若绑定任务已有 `engagement_id`：以此为准；若请求体同时给了不同的非空 `engagement_id` → 拒绝 403（`engagement_mismatch` 或 `data_level_blocked` 均可，需写错误日志/不提交 job）；请求体不得覆盖绑定任务的 `engagement_id`。
   - 若无绑定任务，`engagement_id` 取请求体（现有行为）。
   - 只要最终 `engagement_id` 非空：用 `v2.fde.store.load_engagement(Path(self.app.data_dir), eid)` 读 Engagement 权威等级；读不到/非法（包括路径穿越）→ 按 L3 拒绝：403 `data_level_blocked`，不得派活。
   - `effective = policy_mod.effective_data_level(eng.data_level, (bound_task or {}).get("data_level") or body.get("data_level"))`；只用于闸门评估（不得改绑定的任务原始存储/不覆盖任务记录）；用 `effective` 构造 `gate_task["data_level"]` 过 `cloud_dispatch_blocker`。
   - **完全忽略请求体的 `data_level` 用于放宽**：即使绑定任务或 body 写 L1，只要 Engagement 是 L3，必须 403 `data_level_blocked`。body 写 L3 只能让 L1 Engagement 任务更严。
   - 无 `engagement_id` 的旧内部任务路径保持现行为（兼容）。
   - 拒绝时沿用写流水的 error 闭环，不 `runner.submit`。

### C. `v2/console/server.py`：`/api/tasks/{id}/orca`

4. `_serve_task_orca_start` 在 `orca_dispatch_blocker`/`orca_bridge.start_task` 之前增加同一数据分级闸：
   - task 有 `engagement_id` → 读 Engagement 权威等级；读不到 → 403 `data_level_blocked`；
   - `effective = effective_data_level(eng.data_level, task.data_level)`；`cloud_dispatch_blocker({**task, "data_level": effective})` 非空 → 写流水 error 并 403 `code=data_level_blocked`（不能只走 orca gate 放过去）；
   - 无 engagement_id 的旧内部任务保持现行为；随后仍保留原 `orca_dispatch_blocker`（高风险未批准/终态/已有 run_id 等）。

### D. 测试

5. 扩展 `tests/unit/test_policy.py`：`effective_data_level` 的 L3/L1、L1/L3、L2/L1、空任务、非法任务等级、缺失/非法 Engagement 等级均返回预期（严格只紧不松）。
6. 新增 `tests/unit/test_data_level_authority.py`（真起 ConsoleApp 本地服务器，类似现有 `test_console_server.py` 的 `serve` 夹具/写 token 方式，不真派云模型）：
   a. seed Engagement `e1` data_level `L3`，创建绑定任务（请求体/存储故意写 `data_level:"L1"`）→ `POST /api/dispatch {prompt,task_id}` 无论不传 data_level 还是 body 声称 `L1`/`L2` → 403 `data_level_blocked`，队列/任务无新 run/job。修复前 body L1 会放行 → 会红。
   b. 绑定任务写 L2、Engagement L3，body 写 L1 → 403；body 写 L3 → 也 403（权威 L3 更严/不变）。
   c. Engagement L1、任务写 L1 → 可过分级闸（用假 runner 验证返回 202/200，不真跑）；任务写 L3/L2 → 被分别按更严等级阻断（L2/L3 都不允许云）。
   d. 绑定任务 `engagement_id=e1`，body 试图给另一个 `engagement_id=e2`（e2 为 L1）→ 403，不派活（不能换项目降级）。
   e. 不存在的 Engagement → 403 `data_level_blocked`（fail-closed）。
   f. Orca：task L1 但 Engagement L3（或不存在）→ `POST /api/tasks/{id}/orca` 必须 403 `data_level_blocked`，且 monkeypatch/spy `orca_bridge.start_task` 确认**未被调用**；旧的无 engagement_id 任务保持原 orca gate 行为（可保留/引用现有测试）。
   g. 旧内部任务无 engagement_id + L1 的 `/api/dispatch` 仍放行（回归，假 runner）。
7. 不得弱化现有 `test_console_server.py`/`test_console_tasks.py` 断言；若旧测试创建了 `engagement_id` 但未 seed Engagement 且期待成功，按新约定应改 seed 成 L1 或断言改为 fail-closed（在回执说明原因，不得删用例）。

## 3. 验收判据（PowerShell 单条可复制；若权限闸拦 PowerShell 形式可用等价 `.venv/Scripts/python.exe -m pytest ...` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新数据分级权威测试 + policy | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_data_level_authority.py tests/unit/test_policy.py -q -p no:cacheprovider` | 全绿 |
| 2 | Console 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_console_server.py tests/unit/test_console_tasks.py tests/unit/test_console_jobs.py tests/unit/test_console_router.py -q -p no:cacheprovider` | 全绿 |
| 3 | Portal/只读守护快速回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_portal_only.py tests/unit/test_reviewer_readonly.py -q -p no:cacheprovider` | 全绿 |
| 4 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts（含工具生成的 fde-ui one，不提交） |

## 4. 禁区

- 不 commit/push；不联网；不调其它 agent；不改 settings；不读/改/提交任何 review-receipts 文件。
- 不改 task schema、Portal 配置、FDE store/policy 之外的模块；不把 L2/L3 云阻断放宽成允许；不删旧内部任务兼容分支（但旧内部任务不声称已全量 fail-closed）。
- 不顺手做 OTP/CSRF/CR/审计（后续单）；不把 raw token 写入测试失败输出/回执。

## 5. 回滚

回退 Boundary 源码到 `a2e7490` 并删除新测试/回执；无数据迁移。

## 6. 回执要求

写 `.handoff/outbox/RESULT-074.md`：探针/基线、改动文件+关键 diff（权威等级合成、dispatch 与 orca 两闸）、§3 三条命令真实完整输出、§D6 各用例与修复前会红理由（可临时回退/单点变异输出，不留临时改动）、遗留项、下次第一件事。禁止写 raw token/OTP/key。
