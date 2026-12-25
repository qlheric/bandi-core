# 长单审计修复记录（2026-11-18）

基线：`docs/reports/bandi-long-audit-20261118.md`（`19d6deb`）。本记录只列已落代码并有回归的项。

## 验证

全量 `pytest tests -q -ra`：**1431 passed / 4 skipped**；`verify.py` 制度 **5/5**、运行 **4/4**。

## P0

- **P0-1 飞书重放丢单**：`v2/touch/gateway.py`
  - 先去重检查 → **先落 inbox → 再写去重键**；
  - 重放使用独立 `event_id/message_id`，派单仍用原 `event_id`（M1 可合并）；
  - `duplicate` 不标 done；成功同时清原记录与 replay 记录。
  - 回归：`test_replay_after_dedupe_key_was_written_still_dispatches`。
- **P0-2 超时/未知结果**：`v2/worker/headless.py` 超时显式 `reason_kind="timeout"`；
  `scripts/feishu_gateway.py` 超时不自动重试；`v2/console/jobs.py` `STATUS_TIMEOUT` 不 fallback。
  - 回归：`test_worker_headless_timeout.py`、`test_timeout_does_not_enqueue_fallback`。
- **P0-3 R6 说真话**：`scripts/verify.py` 移除 `agent_adapters.py` 的 R6 白名单，
  改为 `R6_OUT_OF_SCOPE`；输出明确“未覆盖（不宣称绿）”。
  - 回归：`test_verify_r6_marks_local_agent_adapters_out_of_scope`。
  - **边界**：本地 CLI Agent 仍没有 DSH 的 `turn_end`，未做结构化终态归一。

## P1

- **P1-1 任务状态锁**：`verified/done` 后迟到 `completed/result/artifact` 只留痕，不改状态/结果/产物。
  - 回归：`test_late_completed_does_not_bypass_signoff`、`test_done_does_not_accept_late_artifact`。
- **P1-2 Orca CLI 审批门**：`start_task()` 内调 `policy.orca_dispatch_blocker`，CLI/HTTP 共用。
  - 回归：`test_start_task_blocks_high_risk_unapproved`。
- **P1-3 非终态映射**：`degraded/outcome_unknown` → `note`，不再写 `failed`。
  - 回归：`test_degraded_and_unknown_are_notes_not_failed`。
- **P1-4 心跳 fail-closed**：心跳文件缺失/损坏 ⇒ `degraded=true`，不再沿用进程探测的绿。
  - 回归：`test_gateway_heartbeat_missing_or_bad_degrades`。
- **P1-5 锁/环境**：`pyproject.toml` 改成“以 uv.lock 为准”；实装 `lark-oapi` 同步到 1.8.0；
  `test_lock_env.py` 断言实装版本 == `uv.lock`。

## P2 代码

- `delivery_gate.step_scope`：缺 `_Boundary:_` 时 fail-closed，不再跳过；
- `feishu_api`：缺 `code` / 空 `message_id` 视为失败；
- `agent_contract.freeze_stage`：`Path.is_relative_to`，堵同前缀兄弟目录；
- Orca watcher：单任务 `Exception` 隔离，CLI `watch` 单轮异常不退出；
  `start_task` 写事件失败时回滚刚建的 worktree；
- `ApprovalReminder`：坏 `card_id` 记录跳过并计数，不再停整轮；
- `_seen_keys`：读失败不缓存空集，下一条消息重读。

## 2026-11-20 追加：控制面与历史包袱

- **去重 fail-closed**：`_seen_keys` 读失败不再拿空集硬派；消息进 `deferred`，最多 5 次后进 `dead_letter`，并告知用户“未执行”。
- **对账超时**：`degraded/outcome_unknown` 只写 note 的问题已加超时（默认 30 分钟）⇒ `needs_human`，不再永久占 `doing`。
- **迟到事件留痕**：`verified/done` 后迟到的 `completed/result/artifact` 保留在事件流，但标 `ignored=late_after_verified_or_done`。
- **Orca 活跃快照**：`/api/orca/active` 加 5 秒缓存，避免看板轮询对每条任务起一次 Orca CLI（N+1）。
- **历史清理**：删除 7 个已合并/干净 worktree、10 条旧分支；`v2/store`（零引用骨架）整体移除。
- **质量门口径**：`docs/quality-gates.md` 写死扫描根/排除项；`dep_vuln_scan` 不识别 `uv.lock`，明确标“未覆盖”，不宣称供应链已绿。

## 2026-11-22 追加：双产线与对照 PR

- **双产线**：任务级 `lane=native|orca`，默认 native；Orca 仅显式选线；**不自动跨线回退**。新增 `GET /api/lanes`、任务详情 `lane`、看板产线摘要与创建时 optgroup。详见 `docs/dual-lane.md`。
- **Codex 路径**：`_codex_fallback()` 重查 `%LOCALAPPDATA%\\OpenAI\\Codex\\bin\\<id>`，应对桌面升级换目录、PATH 仍旧的故障（对照 agent-autoloop #387/#391）。
- **历史 worktree**：7 个干净 worktree/10 条旧分支已清理；任务账/看板只展示活跃对象，避免历史目录把轮询拖慢（对照 #383）。
- **未做**：worker 磁盘失败的全链路压测、reviewer stdin 早退（#389）在班底没有同构代码；不假装已照搬。

## P2 文档

- README `.bak` 判重口径改为“重启后仍判旧键”；
- 测试数统一指向最新长单报告；
- `cards.py` 的 `value` 形状改为 dict；
- `worker.py` 注释不再声称与网关同超时。







