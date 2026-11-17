# 班底长单 · 只读深度审计报告（2026-11-18）

> 审计对象：`G:\Agentwork_v2`（`bandi-core`）
> 基线：`master` / `19d6deb`（2026-11-18 03:19:26 +0800）
> 采集时刻：2026-11-18 03:34–04:10 +08:00
> 方式：只读审计；唯一新增文件是本报告。测试/探针产物落在 `var/`（已由 `.gitignore` 排除）。
> 口径：每条结论尽量给 `file:line` 或命令输出；没跑到的部分在第 10 节明写「未验证」，不编造。

**一句话结论：契约、制度层门禁和 1405 条测试都能过，但「飞书崩溃重放」「超时/未知结果的重试边界」「R6 制度层真实性」三处仍是 blocker —— 其中飞书重放在真实链路上会被自己的去重键吃掉，属静默丢单。**

---

## 0. 发现总表

| id | 级别 | 发现 | 关键证据 |
|---|---|---|---|
| P0-1 | P0 | 飞书 `replay_pending()` 用原 `message_id` 重放，必然命中网关双键去重 ⇒ 重放不派单、却把 pending 标 done，消息静默丢失 | `v2/touch/gateway.py:591-593`、`:607-608`、`:531-542`、`:1220-1226`；实测 `runner_calls=[]` |
| P0-2 | P0 | 真超时 `reason_kind=""`，链把它判成 `tool_error` 并允许飞书/控制台自动重试或回退 ⇒ 可能重复执行 | `v2/worker/headless.py:245-252`、`v2/chain.py:527-533`、`scripts/feishu_gateway.py:459-469`、`v2/console/jobs.py:939-970` |
| P0-3 | P0 | R6 制度层靠白名单变绿，但被豁免的 `agent_adapters.py` 仍用 `returncode/stderr` 判 Agent 成败 | `scripts/verify.py:159-167`、`v2/console/agent_adapters.py:355-360`、`README.md:107` |
| P1-1 | P1 | 任务账 `verified` 不在终态锁里，迟到 `completed` 可把任务直接推到 `done`，绕过签署 | `v2/console/tasks.py:140-141`、`:323-328`；实测 `verified → done` |
| P1-2 | P1 | Orca CLI `start` 不检查高风险审批门；只有控制台 HTTP 路径检查 | `v2/console/orca.py:443-449` vs `v2/console/server.py:2779-2793`、`v2/console/policy.py:41-55` |
| P1-3 | P1 | `run_sync` 把 `degraded` / `outcome_unknown` 映射成 `failed`，与 R4/日报的非终态口径冲突 | `v2/console/run_sync.py:26-36`、`v2/touch/daily.py:124-132`、`v2/bridge/mapping.py:114-126` |
| P1-4 | P1 | 心跳文件缺失/损坏时健康检查保持进程探测的绿，不降级 | `v2/console/server.py:647-656`、`v2/touch/ws.py:365-383` |
| P1-5 | P1 | `uv.lock` 钉 `lark-oapi 1.8.0`，本地 `.venv` 实装 1.7.5；测试不是跑在锁文件版本上 | `uv.lock:287-288`、`pyproject.toml:13-15`、`pip list` 输出 |
| P2-1 | P2 | README 仍写「重启只判新文件、`.bak` 不参与判重」，与 T17c 代码相反 | `README.md:94-96` vs `v2/touch/gateway.py:1239-1246` |
| P2-2 | P2 | README/状态页测试数字过期且自相矛盾（938/1372/937/1369 并存） | `README.md:17`、`:78`；`docs/status-2026-11-17.md:37,54,60,70,80,97` |
| P2-3 | P2 | 审批卡模块 docstring 仍说 `value` 必须是 JSON 字符串，实现已改为 dict | `v2/touch/cards.py:16-17` vs `:205-207`、`:216-229` |
| P2-4 | P2 | 控制台 worker 注释说「与网关一致」，实际 300s vs 网关 900s | `v2/console/worker.py:23-25` vs `scripts/feishu_gateway.py:661` |
| P2-5 | P2 | 飞书响应缺 `code` 时被当成成功；空 `message_id` 仍返回「已发送」 | `v2/touch/feishu_api.py:229-237`、`:187-193` |
| P2-6 | P2 | 交付门禁在 TASK 卡没有 `_Boundary:_` 时**跳过了范围判定**，不是 fail-closed | `scripts/delivery_gate.py:348-358` |
| P2-7 | P2 | `freeze_stage` 用字符串前缀判越界，`base-evil` 可绕过 | `v2/console/agent_contract.py:163-166` |
| P2-8 | P2 | Orca watcher 只捕 `BridgeError`；CLI `watch` 遇到 OSError 会整进程退出 | `v2/console/orca.py:796-818`、`:848-871` |
| P2-9 | P2 | Orca `start` 先建 worktree 再写事件；事件写失败会留下孤儿 workspace | `v2/console/orca.py:474-500` |
| P2-10 | P2 | 审批提醒遇到一条坏 `card_id` 会让整轮扫描抛错，可能永久停摆 | `v2/touch/gateway.py:1548`、`:1460-1467` |

---

## 1. 执行摘要

### 1.1 结论

- **能跑**：全量 1405 条测试中 **1401 passed / 4 skipped / 0 failed**；制度层 `verify.py --level policy` 5/5；契约 48 文件零漂移；凭据扫描 0 命中。
- **不能判「可交付」**：飞书「崩溃后重放」这条 P0 修复在真实链路上不成立（P0-1）；超时/未知结果仍会自动重试或回退（P0-2）；R6 门禁是用白名单变绿的，真实本地 Agent 路径没有按 `turn_end.reason.kind` 判成败（P0-3）。
- **任务账**：追加式账本、跨进程锁、幂等键、四权分离做得比较扎实；但状态折叠没有转移白名单，`verified` 可被迟到事件绕过签署（P1-1）。
- **Orca**：chat-only 强制、terminal/bypass 拒绝、PASS 证据门都有；但审批门只在 HTTP 入口，CLI 入口可绕过（P1-2），且 Orca 路径没有预算硬扣（文档已承认）。

### 1.2 是否修改业务代码

**未修改。**

- 审计开始前 `git status --short` 为空；报告落盘前仍为空。
- 本次唯一新增文件：`docs/reports/bandi-long-audit-20261118.md`。
- 测试与复现脚本只写 `var/` 与系统临时目录；`var/` 在 `.gitignore:47`，不属于业务代码。
- 没有改配置、没有提交、没有推送、没有访问外部系统、没有发送消息。

### 1.3 交付物

- 本报告：`G:\Agentwork_v2\docs\reports\bandi-long-audit-20261118.md`
- 未新增其他仓内文件；运行产物（pytest 日志、临时 repo）在 `var/` 或系统临时目录，未入库。

---

## 2. 测试结果

### 2.1 测试计数（准确数字）

| 口径 | passed | skipped | failed | 耗时 | 命令 |
|---|---:|---:|---:|---:|---|
| 收集 | — | — | — | 0.38s | `.\.venv\Scripts\python.exe -m pytest tests --collect-only -q` |
| unit + conformance | **1334** | **4** | **0** | 174.85s | `.\.venv\Scripts\python.exe -m pytest tests\unit tests\conformance -q` |
| integration | **67** | **0** | **0** | 288.00s | `.\.venv\Scripts\python.exe -m pytest tests\integration -v` |
| 合计（等价全量） | **1401** | **4** | **0** | 462.85s | 两段相加 = 1405 收集 |

关键输出（原文）：

```text
1405 tests collected in 0.38s
1334 passed, 4 skipped, 1 warning in 174.85s (0:02:54)
67 passed in 288.00s (0:04:48)
```

说明：4 条 skipped 均为需要 `BANDI_RUN_SLOW=1` 才跑的真杀进程看门狗慢测；不是失败。集成测试里真实启动了 M1 JVM 和 `dsh --profile headless`（日志可见 `java ... RunApiServer` 与 `DeepSeek Harness.exe`），不是 mock 算数。

### 2.2 单条命令复跑

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
# 期望：1401 passed, 4 skipped（1405 collected），exit 0
```

### 2.3 制度层 / 契约 / 凭据

```text
$ .\.venv\Scripts\python.exe scripts\verify.py --level policy
[OK] R1 ...
[OK] R2 ... 63 处本地账本/透传已显式白名单（非 run 级）
[OK] R6 ... 6 个本地子进程路径已显式白名单（非 Agent turn_end）
[OK] RECEIPTS 51 张已完成卡的交付证据全部在位
[OK] CREDENTIALS 凭据扫描零命中
制度层：5/5 项通过
EXIT=0

$ .\.venv\Scripts\python.exe scripts\check_contract_drift.py
OK: 48 个文件与 FREEZE.sha256 一致（autoloop-contract 11、djt-contract 4、m1-contract 33）
EXIT=0

$ .\.venv\Scripts\python.exe scripts\touchstone.py
命中 0 处
EXIT=0
```

---

## 3. 任务账与状态机

### 3.1 做得好的地方

- **追加式账本 + 跨进程事务锁**：`v2/console/tasks.py:201-260` 对 Windows/POSIX 分别用 `msvcrt/flock`，`create_task` / `append_event` 的读-验-写全程持锁。
- **幂等键**：`create_task` 命中已有键返回 `created=False`（`tasks.py:422-427`），`append_event` 同键只生效一次（`:504-509`）。
- **四权分离**：`verified` 不能是执行者/发起者，`signed` 不能是执行者/验证者/发起者（`tasks.py:527-538`）；开工证据必填（`:518-522`）。
- **终态防迟到覆盖**：`done/rejected/dead_letter/superseded` 不会被普通事件改状态（`tasks.py:140-141`、`:323-328`）。

这些是任务账的真实优点，应保留。

### 3.2 P1-1：`verified` 可被迟到 `completed` 推到 `done`，绕过签署

**证据**

- `v2/console/tasks.py:140-141`：`_TERMINAL_LOCKED = {done, rejected, dead_letter, superseded}` —— **`verified` 不在里面**。
- `v2/console/tasks.py:323-328`：只要事件状态不在 `_TERMINAL_LOCKED`，就直接覆盖。
- `v2/console/run_sync.py:31`：M1 `succeeded` 会写 `completed` 事件。
- 实测（临时目录）：

```text
after_verified verified
after_late_completed done
```

复现命令要点：建任务 → `result` → `verified(actor=reviewer)` → `completed`；第二次状态直接变 `done`，**没有 signed 事件**。

**影响**

- 四权分离要求「验证」与「签署」分开；迟到 M1 同步或任意 `POST /api/tasks/{id}/events` 都能跳过签署，把 `verified` 变 `done`。
- 同一把锁不保护 `result/artifacts`：`tasks.py:348-357` 在 `done` 之后仍可被 `result` / `artifact` 事件改写，历史结论可被追溯篡改。

**建议**

1. 给 `_fold` 加**显式转移白名单**（不是只锁几个终态）：`verified → signed|rejected`、`done → superseded` 等；其它转移忽略并记 warning。
2. `verified` / `done` 后拒绝 `result` / `artifact` / `approved` 字段改写（或只允许 `superseded` 归档）。
3. 补回归：`verified + completed` 必须仍是 `verified`；`done + result` 不得改结果。

### 3.3 P1-3：`run_sync` 把非终态映射成失败

**证据**

- `v2/console/run_sync.py:26-36`：`degraded → failed`、`outcome_unknown → failed`。
- `v2/touch/daily.py:124-132`：`degraded` / `outcome_unknown` 被明确列为**非终态**（还没结论）。
- `v2/bridge/mapping.py:114-126`：R4 要求 `outcome_unknown` → `acknowledged`，不是 rejected/failed。
- `v2/console/tasks.py:120-121`：`failed` 事件折叠成 `blocked`。

**影响**：M1 的 run 还在跑/等对账，任务账已经 `blocked`，看板、指标、人工告警会误判；`outcome_unknown` 被当成失败，违反 R4 的「不许判成功也不许自动重试」语义。

**建议**：`run_sync` 为 `degraded` / `outcome_unknown` 增加独立映射：`degraded → note`（不改变状态）或 `needs_human`；`outcome_unknown → note/needs_human` 并写明「等待对账」，不要写 `failed`。补两条表驱动测试。

---

## 4. 飞书网关与重放

### 4.1 P0-1：重放被自己的去重键吃掉（静默丢单）

**真实调用顺序**

1. `v2/touch/gateway.py:581-593`：先算双键、查去重、**先把键写进 `feishu-events.jsonl`**。
2. `v2/touch/gateway.py:607-608`：**之后**才把全文写进 `feishu-inbox.jsonl`。
3. `v2/touch/gateway.py:531-542`：`replay_pending()` 重放时保留原 `message_id`，只把 `event_id` 改成 `evt:replay`。
4. `v2/touch/gateway.py:1220-1226`：去重键是 `event:<event_id>` + `message:<message_id>` 两把。
5. `v2/touch/gateway.py:582-589`：**任意一把命中**就返回 `duplicate`。

因此：只要原消息进过第 1 步，重放时 `message:<原 message_id>` 必中 ⇒ 返回 `duplicate`；`replay_pending()` 随后仍然 `mark_done(record.event_id)`（`gateway.py:543-546`）⇒ **pending 被清掉，消息永久丢失**。若崩溃发生在第 1 步与第 2 步之间，inbox 里根本没有这条记录，连重放机会都没有。

**实测**（临时目录，模拟「已过鉴权/去重、已落 inbox、runner 前崩溃」）：

```text
pending_before ['evt-1']
replayed 1
runner_calls []
pending_after []
```

`replay_pending()` 返回 1，但 runner 一次都没被调用，pending 还被清空 —— 这就是静默丢单。

**文档与测试的反证**

- `v2/touch/inbox.py:10` 写「重放会产生新 `event_id`，任务账/去重键因此不会把原事件误判重复」——**与双键实现相反**。
- `tests/unit/test_touch_gateway.py:1782-1794` 的 `test_replay_pending_message` 直接 `gw._inbox.record(_msg(), ts=0.0)`，**绕过了 `handle_message()` 里写去重键的那一步**，所以测试永远看不到这个冲突。
- `docs/status-2026-11-17.md:9` 把「重放一次」列为已完成，属**证据不足**。

**建议（可直接执行）**

1. 调整顺序：先 `inbox.record(msg)`，再写去重键；保证「只要可能丢，就一定有 inbox 记录」。
2. 重放不要复用 `message_id` 去撞双键：给重放单独命名空间（如 `replay:<原 event_id>`），但**派单仍用原 `event_id` 派生 `dedup_key`**，靠 M1 幂等（`mapping.provisional_run_request`）合并，避免重复 run。
3. `mark_done` 只在 runner 明确返回成功/已完成之后调用；`duplicate` 不能当成功。
4. 补一条走完整 `handle_message()` 的重放测试：写去重键 → 落 inbox → 不调 runner → 进程「重启」→ `replay_pending()` 必须真的派一次，且只派一次。

### 4.2 P1-4：心跳缺失仍显示绿

**证据**

- `v2/console/server.py:647-656`：读不到 `feishu-heartbeat.json` 或 JSON 坏了 ⇒ 只补 `ws_connected=None` / `heartbeat_age_s=None`，**原样返回进程探测的 `running`**。
- `v2/touch/ws.py:365-383`：心跳线程只有传了 `heartbeat_path` 才启动。
- `scripts/feishu_gateway.py:904`：当前生产入口确实传了路径。
- `docs/status-2026-11-17.md:67` 声称「断连或 >30s 过期即 `running=false/degraded=true`」——**缺文件这一档没覆盖**。

**影响**：心跳线程在首次写盘前挂掉、或网关用不同 `data_dir` 启动，`/api/health` 仍显示 `gateway.running=true`，属于「假绿」。

**建议**：心跳文件缺失/损坏时，只要进程探测为真也返回 `degraded=true` + `detail="进程在，但心跳缺失"`；补「删掉心跳文件 ⇒ 健康降级」的测试。

### 4.3 其他边界

- **P2-10**：`ApprovalReminder._pending_entries()` 的 `int(record.get("card_id") or 0)`（`gateway.py:1548`）没有 per-record try；一条坏记录会让整个 `scan_once()` 抛错，被 `_loop` 吞掉后**每轮都失败**（`:1460-1467`）。建议坏记录跳过并计数。
- **P2-11**：`_seen_keys()` 在 `FactLogUnavailable` 时把空集合缓存下来（`gateway.py:1251-1271`）；一次瞬时读故障会让本进程**永久**忘记旧键，后续重启前都可能重复派单。建议「读失败不缓存空集」。
- **P2-5**：`feishu_api.py:229-237` 缺 `code` 时按 0 处理，`_send()` 拿到空 `message_id` 也返回 `""`（`:187-193`）；`Gateway._safe_send_card` 只看有没有抛异常（`gateway.py:1364-1370`），所以「响应是空壳」会被记成发送成功。建议要求 `code` 字段存在且 `message_id` 非空。
- **P2-1**：README `:94-96` 说重启只读当前文件、`.bak` 不参与判重；实际 T17c 已改为跨 `.bak` 加载（`gateway.py:1239-1246`、`rotation.py:46-53`）。文档需要更新，否则运维会误判恢复行为。

---

## 5. M1 派单与预算

### 5.1 预算透传本身是对的

- `v2/console/policy.py:18-27`：`max_steps=100`、`max_tool_calls=100`、`max_tokens=500000`、`max_cost_usd=5000000`（整数 micro-USD = 5 USD）、`currency=USD`、`price_snapshot_id=default`。
- 契约要求金额为整数 micro-USD：`vendor/m1-contract/README.md:111`、`run_semantics.schema.json:267-287`。
- `v2/bridge/client.py:300-305` 只把 `idempotency_key` / `budget` / `require_approval` 三个字段发给 M1，没有夹带 V2 元数据；`client.py:125`、`:441`、`:489` 明确不做重试。

### 5.2 P0-2：真超时被判成 `tool_error`，还会自动重试

**证据链**

1. `v2/worker/headless.py:245-252`：超时只把 `success=False`，**不写 `reason_kind`**；`reason_kind` 仍来自事件流，没有 `turn_end` 就是 `""`。
2. 实测（用临时 `slow.cmd` + `timeout_s=1`）：

```text
success= False reason_kind= '' events= 0
```

3. `v2/chain.py:527-533`：`_finish_plan` 只有 `"timeout" in reason_kind` 才映射 `deadline_exceeded`；`""` 落入 `tool_error`。
4. `tests/unit/test_chain_state_calls.py:227-246` 用**假的** `RecordingWorker(success=False, reason_kind="timeout")` 断言 `deadline_exceeded` —— 它没有覆盖真实 `run_headless` 的超时形状，属于**证据不足**。
5. `scripts/feishu_gateway.py:459-469`：worker 只要 `success is False` 就重试一次，**不看 `reason_kind`**；`retry1` 建新 run、跑同一 prompt。
6. `v2/console/jobs.py:939-945`：跑完之后才用 `duration_ms > timeout_s` 判 `timeout`；`:968-970` 对 `failed/timeout` 都触发回退；`:1007-1067` 把同一 prompt 排给下一个执行器。

**影响**：超时意味着「副作用可能已经发生」，此时重试或换执行器再跑，正是 R4 `outcome_unknown` 禁止的场景。真机表现可能是：第一个 Agent 已改了文件/发了消息，第二个 Agent 再改一遍；M1 的 `termination.reason` 还会从 `deadline_exceeded` 说成 `tool_error`。

**建议**

1. `run_headless` 在 `timed_out` 且没有 `turn_end` 时显式设 `reason_kind="timeout"`（或新增 `outcome="timeout"`），别留空串。
2. `_finish_plan` 对 `reason_kind == ""` 且超时/杀进程的情况映射 `deadline_exceeded`；对真正的 `outcome_unknown` 不自动重试。
3. `scripts/feishu_gateway.py` 的重试改成**白名单**：只重试 `tool_error`、`error` 等可安全重试的 kind；`timeout` / `""` / `outcome_unknown` 一律不重试。
4. `jobs._maybe_fallback` 不要对 `STATUS_TIMEOUT` 回退，或先把父 job 标 `needs_human` 等对账。
5. 补一条**真实超时**测试：用假 CLI 睡过 timeout，断言 M1 收到 `failed/deadline_exceeded` 且没有第二个 job。

### 5.3 预算在两个入口的覆盖差异

- M1 路径：预算四项 + 审批 `require_approval` 都在建 run 时送给 M1（`v2/chain.py:1185-1191`）。
- 本地 Agent 路径：Claude 接 `--max-budget-usd 5`、Hermes 接 `--max-turns 100`（`v2/console/server.py:982-988`），但 Codex/Cursor/OpenCode 等不返回 usage，也没有成本参数；`docs/status-2026-11-17.md:27` 已承认这一点。
- Orca 路径：`docs/orca-integration-2026-11-17.md:89` 明确写「预算仍不能由 Bandi 硬扣」。这是**已披露的能力缺口**，不是静默造假，但交付验收时要按「无硬预算」风险记账。

---

## 6. Orca 接入与安全边界

### 6.1 做得好的地方

- **chat-only 强制**：`v2/console/orca.py:343-362` 只接受 `launch.outcome.kind=="structured"`，terminal 一律抛 `BridgeError`；命令构造固定 `--surface chat`（`:306-340`）。
- **PASS 证据门**：`orca.py:510-534` 对 `report/test` 要求 worktree 干净、对 `implement/fix/integrate` 要求有改动；`sync_task` 还要求 `--tests-detail`（`:616-629`）。
- **审批与完成分离**：watcher 只把完成写成 `submitted`（review），不自动 done（`:760-845`）。
- **token 不打印**：`resolve_token()` 只返回请求头用值（`:130-145`）；`_http_json` 不回显 token。

### 6.2 P1-2：CLI `start` 绕过高风险审批门

**证据**

- `v2/console/policy.py:41-55` 定义统一门 `orca_dispatch_blocker(task)`：终态/已有 run_id/高风险未批准都拒绝。
- `v2/console/server.py:2779-2793`：HTTP `POST /api/tasks/{id}/orca` 确实调了它。
- `v2/console/orca.py:443-449`：`start_task()` 自己只检查 `status in _TERMINAL_STATUSES` 和 `run_id`，**没有 risk/approved 检查**。
- `scripts/orca_bridge.py:15`：CLI 直接 `from v2.console.orca import main`，所以 `python scripts/orca_bridge.py start --task-id ...` 走的是没有审批门的路径。

**影响**：高风险任务可以绕过「先批准再派 Orca」的策略门；控制台 UI 的按钮门禁不构成安全边界。

**建议**：把 `policy.orca_dispatch_blocker` 下沉到 `start_task()` 内部（HTTP 与 CLI 共用），HTTP 层只负责把 blocker 翻成 409；补一条 CLI 级测试：高风险未批准必须 `BridgeError`，批准后才允许。

### 6.3 其他边界

- **P2-8**：`watch_once` 的 per-task try 只捕 `BridgeError`（`orca.py:796-818`）；`_http_json` 只把 `HTTPError/URLError` 包成 BridgeError，`TimeoutError`/`OSError` 可能直接冒出；`watch_loop`（`:848-871`）没有外层 try，CLI `watch` 会整进程退出。建议 per-task `except Exception` 继续下一项，并把错误写进返回。
- **P2-9**：`start_task` 先 `orca worktree create`（`:474-480`），再 `append_event` 两次（`:483-500`）；第二次写失败会留下 workspace 但任务没有 `run_id`，重跑会再建一个。建议事件写失败时回滚 `worktree rm --force`，或先写「派发中」占位再建 workspace。
- **并发上限**：`start_task` 先用 `list_tasks(limit=100)` 数 `doing` 的 `orca:*`（`orca.py:451-456`、`:686-689`）。任务超过 100 条时可能漏数，且检查与创建之间没有锁（TOCTOU）。建议用专门的活动查询 + 控制台侧原子占位。
- **PASS 门对 `general` 任务偏松**：`check_workspace_evidence` 只对 `report/test/implement/fix/integrate` 有约束（`orca.py:529-534`）；`general` 只靠 `--tests-detail` 文本，不核对 workspace。建议给 `general` 也要求至少一条可核证据，或明确 `general` 不允许 PASS 回写。

---

## 7. 依赖与供应链

### 7.1 已核验

```text
$ .\.venv\Scripts\python.exe -m pip check
No broken requirements found.
EXIT=0

$ uv lock --check
Resolved 28 packages in 6ms
EXIT=0

$ git ls-files | Select-String 'uv.lock|package-lock.json'
uv.lock
console/tauri/package-lock.json
```

- `uv.lock` 已入库，含 28 个包与 sha256；`console/tauri/package-lock.json` 也在。
- `scripts/touchstone.py`：0 命中；`verify.py` 的 CREDENTIALS 也 OK。
- `check_contract_drift.py`：48 文件一致，`vendor/**` 零改动。
- `npm audit --package-lock-only --offline --json`：`total: 0`、exit 0。**但这是离线结果**，没有向 advisory 库查询，不能证明「无漏洞」；只说明本地缓存/锁文件没报。

### 7.2 P1-5：锁文件版本与本地 `.venv` 不一致

```text
uv.lock:287-288
name = "lark-oapi"
version = "1.8.0"

$ .\.venv\Scripts\python.exe -m pip list --format=freeze
lark-oapi==1.7.5
```

- `pyproject.toml:13-15` 的注释也还写着「本机实测版本 1.7.5」。
- `uv lock --check` 只校验 `pyproject.toml` 与 `uv.lock` 自洽（`>=1.7.5` 允许 1.8.0），**不校验 `.venv` 实装版本**。
- 后果：这次 1405 条测试跑在 1.7.5 上，而新机器 `uv sync --locked` 会装 1.8.0；飞书 SDK 行为若有差异，测试证据不能直接复现。

**建议**：在 CI/本机门禁加「`.venv` 版本 == `uv.lock` 版本」断言；每次验收用 `uv sync --locked` 重建环境后再跑；`pyproject.toml` 注释改为「以 `uv.lock` 为准」，不要写死 1.7.5。

### 7.3 未验证

- **Python 漏洞扫描未验证**：本机没有 `pip-audit` / `safety` / `osv-scanner` / `trivy`（`Get-Command` 无输出）；按本次边界不联网，无法查 OSV。**不写「0 漏洞」**。
- **npm 漏洞结论未验证**：离线 audit 不能证明无漏洞；要真结论必须联网查 `registry.npmjs.org`。
- **镜像源**：`uv.lock` 的来源是 `https://mirrors.aliyun.com/pypi/simple/`（如 `uv.lock:289`）；有 hash 锁定，但供应链信任面包含镜像。是否允许镜像由老大定，本报告不替决策。

---

## 8. 最近 3 天提交的「已修但证据不足 / 文档与代码不一致」

最近 3 天（2026-11-16～11-18）共 52 个提交；重点核了 7e10898、98f1e6a、788ef68、20f4364、3044d32、b6f273/19d6deb。

| 提交 | 声称 | 实际情况 | 判定 |
|---|---|---|---|
| `7e10898` fix(feishu): 入站全文持久化 + 启动重放 | 崩溃后重放，不丢单 | 重放被双键去重吃掉；测试绕过 `handle_message` | **已修但证据不足（P0-1）** |
| `98f1e6a` fix(policy): R1/R2/R6 绿 | R6 边界收口 | 把唯一真实的 `agent_adapters.py` 加进 R6 白名单，仍用 returncode/stderr | **已修但证据不足（P0-3）** |
| `788ef68` fix(p1): 早建任务绑定 run | 一单两账修好 | 代码路径确实修好；但测试只断言 recorder 收到 `task_id/run_id`，没跑 `run_sync` 验证只 1 条 | **已修，回归证据不足** |
| `20f4364` fix(p2): jobs 超时落账 | timeout 有 `finished_at` | `_effective` 落一条 timeout 后，后台线程跑完仍可能再写 `ok/failed`；且 timeout 会触发 fallback | **部分修，状态机仍不和** |
| `3044d32` chore(deps): 入库 uv.lock | 锁文件可复现 | lock 钉 1.8.0，venv 实装 1.7.5 | **锁与环境不一致（P1-5）** |
| `19d6deb` feat(orca): 失败/超时闭环 | Orca 完成/失败/超时收敛 | watcher 常驻与收敛有测试；但 CLI 入口无审批门、异常只捕 BridgeError | **功能在，边界未收口** |

补充文档不一致：

- `README.md:94-96` 仍写「重启只判新文件、`.bak` 不参与判重」，与 T17c 的 `read_jsonl_with_backups`（`gateway.py:1239-1246`）相反。
- `README.md:17` 写「938 unit / 1372 full」，`:78` 写「tests 400 条」；实际 1405 收集、1401 passed。
- `docs/status-2026-11-17.md:37` 937、`:54` 938、`:60` 1369、`:70/80/97` 1372 —— 同一文件四种数字。
- `v2/touch/cards.py:16-17` 说按钮 `value` 必须是 JSON 字符串，`:205-207` / `:216-229` 已改成 dict。
- `v2/console/worker.py:23-25` 说默认超时「与网关一致」=300s，但网关已是 900s（`scripts/feishu_gateway.py:661`）。

---

## 9. 优化清单（按 P0 / P1 / P2）

### P0（先修，再谈交付）

1. **修飞书重放（P0-1）**
   - 改 `v2/touch/gateway.py:607-608`：先 `inbox.record(msg)`，再 `_append_keys(keys)`。
   - 改 `gateway.py:531-546`：重放用独立命名空间，但派单沿用原 `event_id` 的 `dedup_key`；`mark_done` 只在 runner 成功后。
   - 补测试：完整 `handle_message` → 断点 → 重启重放 → 必须派 1 次、只 1 次。
2. **修超时/未知结果的重试（P0-2）**
   - `v2/worker/headless.py:250-252`：`timed_out` 时显式 `reason_kind="timeout"`。
   - `v2/chain.py:531-533`：把空 kind + 超时映射 `deadline_exceeded`。
   - `scripts/feishu_gateway.py:459-469`：重试改白名单，`timeout/""/outcome_unknown` 不重试。
   - `v2/console/jobs.py:968-970`：`STATUS_TIMEOUT` 不 fallback，先 `needs_human`。
3. **让 R6 门禁说真话（P0-3）**
   - 要么给本地 CLI Agent 做结构化终态归一（解析 CLI 的 JSON 终态，映射 `completed/tool_error/...`），要么在 `verify.py` 明确「R6 只覆盖 DSH headless」并移除 `agent_adapters.py` 的 R6 绿宣称。
   - 保留阴性对照：合成 `stderr + returncode` 必须仍红。

### P1（本周内）

4. **任务账转移白名单（P1-1）**：`verified` 锁定到 `signed/rejected`；终态后拒改 result/artifacts；补 `verified + completed` 回归。
5. **run_sync 非终态映射（P1-3）**：`degraded/outcome_unknown` 不改 `failed`；`outcome_unknown` 走 `needs_human/note`。
6. **Orca 审批门下沉（P1-2）**：`start_task()` 内调 `policy.orca_dispatch_blocker`，HTTP/CLI 共用。
7. **心跳 fail-closed（P1-4）**：心跳缺失/损坏 ⇒ `degraded=true`；补删文件测试。
8. **锁与环境对齐（P1-5）**：CI 加 `uv sync --locked` + 版本断言；本地验收先重建 `.venv`。

### P2（可排期）

9. 文档同步：README `.bak` 口径、测试数、`cards.py` value 形状、`worker.py` 超时注释。
10. `delivery_gate.step_scope`：TASK 卡缺 `_Boundary:_` 时 **fail**，不要 skip（`delivery_gate.py:356-358`）。
11. `feishu_api`：响应缺 `code` 或空 `message_id` 视为失败，不要记成功。
12. `agent_contract.freeze_stage`：用 `Path.is_relative_to` / `commonpath` 替 `startswith`。
13. Orca watcher：per-task `except Exception`，CLI `watch` 外层兜底；事件写失败回滚 workspace。
14. `ApprovalReminder`：坏记录跳过并计数，不让一条脏数据停掉整轮扫描。
15. `_seen_keys`：读失败不缓存空集，下一次消息重试。

---

## 10. 未验证项与风险

以下结论**没有验证**，不要当成已验：

| 项 | 为什么没验证 | 风险 |
|---|---|---|
| 真实飞书长连接、卡片点击、结果卡/审批卡真机一跳 | 本次边界「不访问外部系统、不发消息」 | 长连接断线、按钮回调、群会话权限仍可能出问题 |
| 真实飞书长单 >900 秒 | 需要老大发一条真实业务单；本次只跑本地 live worker | 900s 超时修复没有新的长单证据 |
| M1 `outcome_unknown` 人工对账真机演练 | 需要构造执行中失联；本次未做 | R4 的「停等对账」只在代码/单测层面成立 |
| Python 依赖漏洞扫描 | 本机无 `pip-audit`/`safety`/`osv-scanner`，且不联网 | 已装包是否存在已知 CVE **未知** |
| npm 漏洞结论 | `npm audit --offline` 不能查 advisory 库 | 「0 漏洞」不成立，只能写「本地未报」 |
| Orca 真机 worktree 创建/取消 | 本次不启动 Orca、不建 workspace | chat-only 拒绝 terminal 只在单测/代码层验证 |
| dsh-mnemon 0.5.47 兼容性 | 没有跑 `dsh plugin list`/长任务复验 | headless 仍可能跳过插件；本次 live 测试通过不等于插件兼容 |
| 大文件逐行全读 | `server.py`（3756 行）、`verify.py`（1023 行）、`delivery_gate.py`（810 行）、`chain.py`（1452 行）按功能段通读，不是逐行形式化审查 | 未读到的小分支仍可能有缺陷 |
| 跨时区/并发压力 | 未做多进程并发写账、未做时区边界演练 | 任务账/轮转在极端并发下可能有竞争 |

**审计边界**：本报告只做本地只读审计；没有改业务代码、没有改配置、没有提交、没有推送、没有打印任何密钥/secret、没有访问外部系统或发消息。发现的高风险问题都已记录，没有自行修复。

---

## 附录 A：本次通读/重点阅读的核心文件（≥25）

完整通读或按功能段通读的文件：

| # | 文件 | 行数 | 本次关注点 |
|---:|---|---:|---|
| 1 | `v2/console/tasks.py` | 831 | 任务账/状态折叠/四权分离 |
| 2 | `v2/console/jobs.py` | 1278 | 队列/超时/回退/取消 |
| 3 | `v2/console/server.py` | 3756 | 健康/审批/任务/Orca 路由（按段） |
| 4 | `v2/console/approvals.py` | 640 | 审批定位/幂等/M1-only |
| 5 | `v2/console/leases.py` | 197 | 租约原子性/过期回收 |
| 6 | `v2/console/policy.py` | 63 | 预算/审批/自动验收口径 |
| 7 | `v2/console/orca.py` | 941 | Orca 桥/证据门/watcher |
| 8 | `v2/console/orca_watch.py` | 169 | 心跳/线程单例 |
| 9 | `v2/console/agent_adapters.py` | 429 | 本地 Agent 适配器/R6 |
| 10 | `v2/console/agent_contract.py` | 188 | TaskContext/阶段校验/冻结 |
| 11 | `v2/console/executors.py` | 553 | 执行器只读视图 |
| 12 | `v2/console/model_catalog.py` | 240 | 模型目录/凭据不外泄 |
| 13 | `v2/console/registry.py` | 743 | 注册表/快照/回滚 |
| 14 | `v2/console/run_sync.py` | 115 | M1 run → 任务账 |
| 15 | `v2/console/schedules.py` | 495 | 调度只读视图 |
| 16 | `v2/console/worktrees.py` | 139 | per-task worktree |
| 17 | `v2/console/worker.py` | 67 | 审批 worker 工厂 |
| 18 | `v2/console/auth.py` | 181 | 写操作 token |
| 19 | `v2/bridge/client.py` | 582 | M1 HTTP/错误/不重试 |
| 20 | `v2/bridge/mapping.py` | 385 | run↔dispatch 映射/R4 |
| 21 | `v2/chain.py` | 1452 | 派单/审批/治理/结案（按段） |
| 22 | `v2/worker/headless.py` | 261 | R6 判据/超时 |
| 23 | `v2/touch/gateway.py` | 1623 | 鉴权/去重/重放/审批账 |
| 24 | `v2/touch/inbox.py` | 122 | 入站账/重放 |
| 25 | `v2/touch/rotation.py` | 483 | 轮转/跨备份读 |
| 26 | `v2/touch/events.py` | 282 | 事件解析/防自环 |
| 27 | `v2/touch/ws.py` | 460 | 长连接/心跳/SDK 适配 |
| 28 | `v2/touch/config.py` | 661 | 凭据/白名单/引导期 |
| 29 | `v2/touch/cards.py` | 414 | 卡片/审批 value |
| 30 | `v2/touch/feishu_api.py` | 272 | 发送/token 缓存 |
| 31 | `v2/touch/daily.py` | 909 | 非终态/日报口径 |
| 32 | `scripts/feishu_gateway.py` | 1098 | 网关 CLI/worker/重放接线 |
| 33 | `scripts/orca_bridge.py` | 18 | Orca CLI 兼容入口 |
| 34 | `scripts/orca_watch.py` | 12 | Orca watcher 兼容导出 |
| 35 | `scripts/agent_doctor.py` | 224 | Agent CLI 只读体检 |
| 36 | `scripts/feishu_allow.py` | 199 | 白名单锁死 |
| 37 | `scripts/check_contract_drift.py` | 162 | 契约冻结校验 |
| 38 | `scripts/delivery_gate.py` | 810 | 八步门禁（按段） |
| 39 | `scripts/verify.py` | 1023 | R1/R2/R6 制度层（按段） |
| 40 | `tests/unit/test_touch_gateway.py` | 1833 | 重放/去重/结果卡（重点段） |
| 41 | `tests/unit/test_touch_inbox.py` | 34 | inbox 单测 |
| 42 | `tests/unit/test_chain_state_calls.py` | 790 | 超时→deadline（重点段） |
| 43 | `tests/unit/test_task_sync_fixes.py` | 67 | 终态防覆盖 |
| 44 | `tests/integration/test_chain_worker.py` | 428 | 真 M1 + 真 headless |

## 附录 B：关键复现命令（可直接复制）

```powershell
# 1) 测试
.\.venv\Scripts\python.exe -m pytest tests --collect-only -q
.\.venv\Scripts\python.exe -m pytest tests\unit tests\conformance -q
.\.venv\Scripts\python.exe -m pytest tests\integration -v

# 2) 制度层 / 契约 / 凭据
.\.venv\Scripts\python.exe scripts\verify.py --level policy
.\.venv\Scripts\python.exe scripts\check_contract_drift.py
.\.venv\Scripts\python.exe scripts\touchstone.py

# 3) 依赖
.\.venv\Scripts\python.exe -m pip check
uv lock --check
.\.venv\Scripts\python.exe -m pip list --format=freeze | Select-String 'lark-oapi|pytest|jsonschema|tzdata'

# 4) 飞书重放复现（临时目录，不碰生产账）
@'
import tempfile
from pathlib import Path
from v2.touch.gateway import Gateway, GatewayConfig
from v2.touch.events import InboundMessage
class Api:
    def send_text(self,*a,**k): pass
    def send_card(self,*a,**k): pass
calls=[]
def runner(dispatch,event_id,**kw):
    calls.append(event_id); return {"run_id":"run-x"}
d=Path(tempfile.mkdtemp())
gw=Gateway(Api(),runner=runner,resolver=lambda *a:{},config=GatewayConfig(owner_open_ids=frozenset({"ou_owner"}),dedupe_path=d/"feishu-events.jsonl"))
msg=InboundMessage("evt-1","om-1","oc_1","ou_owner","hi",True)
gw._append_keys(gw._message_keys(msg)); gw._inbox.record(msg,ts=0.0)
print("replayed",gw.replay_pending(min_age_s=600),"runner_calls",calls)
'@ | .\.venv\Scripts\python.exe -
# 当前输出：replayed 1 runner_calls []

# 5) 真超时判据复现（临时 slow.cmd）
@'
import os,tempfile
from pathlib import Path
from v2.worker.headless import run_headless
p=Path(tempfile.mkdtemp())/"slow.cmd"
p.write_text("@echo off\r\nping -n 10 127.0.0.1 >nul\r\n",encoding="ascii")
os.environ["DSH_CLI"]=str(p)
r=run_headless("x",timeout_s=1.0)
print("success=",r.success,"reason_kind=",repr(r.reason_kind))
'@ | .\.venv\Scripts\python.exe -
# 当前输出：success= False reason_kind= ''

# 6) verified 被迟到 completed 推到 done（临时目录）
@'
import tempfile
from pathlib import Path
from v2.console import tasks
d=Path(tempfile.mkdtemp())
t=tasks.create_task(d,title="x",source="console",agent="claude",requested_by="owner")["task"]["id"]
tasks.append_event(d,t,"result",result={"summary":"ok","verdict":"PASS"})
tasks.append_event(d,t,"verified",actor="reviewer",evidence="checked")
print("after_verified",tasks.get_task(d,t)["status"])
tasks.append_event(d,t,"completed",note="late run_sync")
print("after_late_completed",tasks.get_task(d,t)["status"])
'@ | .\.venv\Scripts\python.exe -
# 当前输出：after_verified verified / after_late_completed done
```

## 附录 C：证据索引（file:line）

| # | 证据 | 用途 |
|---:|---|---|
| 1 | `v2/touch/gateway.py:591-593` | 先写去重键 |
| 2 | `v2/touch/gateway.py:607-608` | 后落 inbox |
| 3 | `v2/touch/gateway.py:531-542` | 重放保留 message_id |
| 4 | `v2/touch/gateway.py:1220-1226` | 双键去重 |
| 5 | `v2/touch/gateway.py:582-589` | 任意键命中即 duplicate |
| 6 | `v2/touch/inbox.py:10` | 与实现相反的文档 |
| 7 | `tests/unit/test_touch_gateway.py:1782-1794` | 重放测试绕过去重 |
| 8 | `v2/worker/headless.py:245-252` | 超时不留 reason_kind |
| 9 | `v2/chain.py:527-533` | 只认 "timeout" 子串 |
| 10 | `tests/unit/test_chain_state_calls.py:227-246` | 假 timeout 证据 |
| 11 | `scripts/feishu_gateway.py:459-469` | 失败即重试 |
| 12 | `v2/console/jobs.py:939-945` | 跑完才判 timeout |
| 13 | `v2/console/jobs.py:968-970` | timeout 也回退 |
| 14 | `README.md:105` | R4 原文 |
| 15 | `scripts/verify.py:159-167` | R6 白名单 |
| 16 | `v2/console/agent_adapters.py:355-360` | returncode/stderr 判成败 |
| 17 | `README.md:107` | R6 原文 |
| 18 | `v2/console/tasks.py:140-141` | verified 不在终态锁 |
| 19 | `v2/console/tasks.py:323-328` | 状态覆盖逻辑 |
| 20 | `v2/console/tasks.py:348-357` | 终态后仍可改 result/artifacts |
| 21 | `tests/unit/test_task_sync_fixes.py:27-33` | 只测 rejected |
| 22 | `v2/console/policy.py:41-55` | Orca 审批门 |
| 23 | `v2/console/server.py:2779-2793` | HTTP 路径调门 |
| 24 | `v2/console/orca.py:443-449` | CLI 路径未调门 |
| 25 | `scripts/orca_bridge.py:15` | CLI 直达 main |
| 26 | `v2/console/run_sync.py:26-36` | degraded/unknown→failed |
| 27 | `v2/touch/daily.py:124-132` | 非终态集合 |
| 28 | `v2/bridge/mapping.py:114-126` | R4 acknowledged |
| 29 | `v2/console/server.py:647-656` | 缺心跳不降级 |
| 30 | `v2/touch/ws.py:365-383` | 心跳写入条件 |
| 31 | `uv.lock:287-288` | 锁 1.8.0 |
| 32 | `pyproject.toml:13-15` | 注释/下限 1.7.5 |
| 33 | `README.md:94-96` | 过期 .bak 口径 |
| 34 | `v2/touch/gateway.py:1239-1246` | T17c 实际跨 .bak 读 |
| 35 | `v2/touch/cards.py:16-17` | 过期 value 形状 |
| 36 | `v2/touch/cards.py:205-207` | 实际 dict value |
| 37 | `v2/console/worker.py:23-25` | 300s 注释 |
| 38 | `scripts/feishu_gateway.py:661` | 网关 900s |
| 39 | `v2/touch/feishu_api.py:229-237` | 缺 code 当 0 |
| 40 | `v2/touch/feishu_api.py:187-193` | 空 message_id 仍返回 |
| 41 | `scripts/delivery_gate.py:348-358` | 空边界跳过 |
| 42 | `v2/console/agent_contract.py:163-166` | startswith 前缀判越界 |
| 43 | `v2/console/orca.py:796-818` | 只捕 BridgeError |
| 44 | `v2/console/orca.py:474-500` | 先建 workspace 后写事件 |
| 45 | `v2/touch/gateway.py:1548` | 坏 card_id 可抛 |
| 46 | `v2/touch/gateway.py:1460-1467` | 整轮扫描兜底 |
| 47 | `v2/touch/gateway.py:1251-1271` | 读失败缓存空集 |
| 48 | `docs/status-2026-11-17.md:9` | 重放已完成宣称 |
| 49 | `docs/status-2026-11-17.md:37,54,60,70,80,97` | 测试数矛盾 |
| 50 | `README.md:17,78` | 测试数过期 |

---

**报告结束。本次审计未修改任何业务代码；唯一新增文件是本报告。**
