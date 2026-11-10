# TASK-056（V2；T19c）· Phase 2D：控制台派活（异步 job，先只接 worker）

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-11 02:50 脑验收：真机派活 37.2s 得“7”；浏览器回归通过；1068+4skip） |
| _Boundary:_ | 改：`v2\console\server.py`、`v2\console\index.html`；新增 `v2\console\jobs.py`；测试 `tests\unit\test_console_jobs.py`（新）、`test_console_server.py`；`.handoff\outbox\RESULT-056.md` |
| _Depends:_ | 2A（token/审计）、2C（注册表）；设计见 `docs/console-ui-plan-v0.2-phase2.md` §六 |
| 依据 | 老大 2026-11-10 批准 Phase 2；2A/2B 上线（`3897557`）、2C 上线（待本卡后提交） |

## 1. 目标（2D MVP）

在控制台提交一条任务 → 用**注册表里的 worker 执行器**（当前只有 `headless`）异步跑 → 可查状态/结果。
**手（Claude Code）派单不在本卡**：对 `hand:*` 执行器返回 400 并说明"手派单走脑侧 TASK 卡"。

## 2. 数据与执行

- `var\console\jobs.jsonl`（追加式）：
  `{job_id, created_at, started_at, finished_at, executor, prompt_sha256, prompt_preview, status, exit, error, duration_ms, audit_id}`；
  **不落完整 prompt**（prompt 只存预览前 200 字 + sha256；避免把长文写进流水）。
- 线程：单后台线程（`threading.Thread`，同一时刻只允许 1 个 job；忙 ⇒ 409 `busy`）。
- 执行器：`worker:<profile>` ⇒ `make_approval_worker(profile=...)` 同款 `run_headless`（读注册表默认 worker profile；显式给 profile 也可，但必须在可选项里）。
- 超时：worker 自带 300s；job 状态 `running` 超过 360s ⇒ 标 `timeout`（看门狗线程或查询时惰性判定）。

## 3. 接口（写接口全部过 token）

| 方法 | 路径 | 行为 |
|---|---|---|
| POST | `/api/dispatch` | body `{prompt, executor?}`；prompt 1–4000 字；executor 缺省 `worker:<注册表默认>`；非法/ `hand:*` ⇒ 400；成功 ⇒ 202 `{job_id, status:"queued"}`；忙 ⇒ 409 |
| GET | `/api/jobs?limit=20` | 最近 job 列表（不含完整 prompt） |
| GET | `/api/jobs/{job_id}` | 单个 job 详情 |

- 审计：`dispatch.submit`（started+ok/error，target=job_id/executor）。

## 4. 前端（产物中心或新「派活」区）

在驾驶舱底部加「派活」卡片：textarea（占位符"一句话说清要做什么"）+ 执行器下拉（只列 `worker:*`）+ 提交按钮；
提交后显示 `job_id`，下方列出最近 job（状态徽标：queued/running/ok/failed/timeout、耗时、结果摘要 200 字）；
失败显示真实错误；401 复用 token 输入。

## 5. 判据（贴真实输出）

1. 无 token POST ⇒ 401 + 审计 denied；`hand:allow-14` ⇒ 400（文案说明走脑侧）；提示词超 4000 字 ⇒ 400。
2. 正常提交 ⇒ 202 + job 出现；后台线程真跑（可用 `monkeypatch` 注入假 worker 验证状态流转 queued→running→ok；真机跑一条短 prompt 验证端到端）。
3. 并发：busy 时第二个 ⇒ 409。
4. `jobs.jsonl` 不含完整 prompt（贴一行，确认只有 preview/sha256）。
5. 全量 `pytest tests -q` 全绿（基线 1033+4skip）；新增测试 ≥15 条。

## 6. 纪律
只做 worker 派活；不派手；不改 DSH/Claude 配置；不 commit/push/改 TASK 状态；回执贴证据。
