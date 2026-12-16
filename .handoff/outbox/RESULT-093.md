# RESULT-093　对应 TASK-093

| 项 | 值 |
|---|---|
| 执行（手） | Claude Code |
| 日期 | 2026-12-17 |
| 结论 | 完成 |

## 0. 探针与基线（先跑）

```
$ git rev-parse --show-toplevel
G:/Agentwork_v2

$ .venv/Scripts/python.exe -V
Python 3.14.7

$ git log -1 --oneline
b44d392 docs(handoff): 验收 TASK-092

$ git status --porcelain -uall
?? .handoff/inbox/TASK-093.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
```

- 分支 `master`，HEAD `b44d392`，与 TASK `_Depends:_` 一致；TASK 状态未动。
- `review-receipts` 两份未跟踪文件：未读、未改、未提交。

## 1. 改了哪些文件（仅 Boundary 内，全部新增）

| 文件 | 内容 | 大致行数 |
|---|---|---|
| `v2/fde/events.py`（新增） | append-only 事件账 + 阶段/证据投影内核：`EventLogError` / `EventError`、`event_log_path`、`append_event`、`load_events`、`verify_events`、`project_events`、`project_engagement`；线程锁 + 跨进程文件锁；哈希链与完整校验 | 约 590 行 |
| `tests/unit/test_fde_events.py`（新增） | 契约测试 93 条（真实 tmp_path 读写，不 mock 核心） | 约 890 行 |
| `docs/fde-event-ledger-kernel.md`（新增） | 设计说明：D-002/D-039 意图、路径/行结构/哈希链/锁、事件规则、投影输出、边界、迁移建议 | 约 150 行 |
| `.handoff/outbox/RESULT-093.md`（新增） | 本回执 | — |

工具副产品申报（豁免清单）：pytest 产生的 `__pycache__/`、`*.pyc`（已被 `.gitignore` 忽略，不在 `git status --porcelain -uall` 中）。另有一次内联 Python 在系统临时目录（`%TEMP%/fde_ev_nc_*`，仓外）做阴性对照真跑，`shutil.rmtree` 已自删并打印 `tmp removed: True`；一次 `_Capability_` 允许的 `.venv/Scripts/python.exe` 内联唯一命中精确替换（修正 `events.py` 空文件按损坏处理/异常类），以及测试文件几处文字修正；未新建仓内临时文件；未改 `settings.json`；未 commit/push；未调其它 agent；未联网；未读/改 `review-receipts`。

## 2. 关键实现与口径摘要

### 2.1 `v2/fde/events.py`
- **错误类**：`EventLogError(code, message)`（基类，`Exception` 子类）；`EventError(EventLogError)`（事件/语义/写入校验失败）。`code` 机器可读，message 不写敏感内容。错误码：`not_found`、`corrupt_log`、`unknown_event_type`、`invalid_payload`、`phase_out_of_order`、`duplicate_evidence`、`unknown_evidence`、`already_invalidated`、`payload_too_large`、`invalid_actor`、`invalid_occurred_at`、`invalid_engagement_id`、`io_error`。
- **路径**：`event_log_path(data_dir, engagement_id)` = `<data_dir>/fde/engagements/<eid>/events.jsonl`，复用 `fde_store.engagement_dir` 安全 id 规则（空/`/`/`\`/`..` 抛 `ValueError`）。
- **Engagement 解析**：`_resolve_engagement` 先经 `fde_store.engagement_dir`（非法 id → `EventLogError("not_found")`）再 `fde_store.load_engagement`（不存在/非法 → `not_found`）；不建目录/文件。`append_event` 对不存在/非法 id 抛 `EventError("not_found")`（`EventError` 继承 `EventLogError`）；`load_events`/`project_engagement` 抛 `EventLogError("not_found")`。
- **记录结构**（每行固定 9 键）：`sequence`、`event_id`（`evt_`+uuid4 hex）、`engagement_id`、`event_type`、`actor`、`occurred_at`、`payload`、`prev_hash`、`hash`。落盘 `canonical_json = json.dumps(sort_keys=True, ensure_ascii=False, separators=(",",":"), allow_nan=False)`，行尾 `\n`。
- **哈希链**：`hash = sha256(canonical_json(去掉 hash 的整条记录)).hexdigest()`；`prev_hash` 为上一条 `hash`，首条 `ZERO_HASH = "0"*64`。校验逐条重算 `hash`、核对 `prev_hash`、`sequence == index`（`type(seq) is int`）、`event_id` 唯一且匹配 `^evt_[0-9a-f]{8,64}$`、`engagement_id` 一致、`actor` 非空 str、`occurred_at` 可被 `datetime.fromisoformat` 解析、字段集合恰为 9 键、payload 语义合法。坏 JSON 用 `object_pairs_hook` 拒绝重复键、`parse_constant` 拒绝 NaN。
- **只追加**：`append_event` 只做 `open(path, "a", encoding="utf-8", newline="\n")` + `write` + `flush` + `os.fsync`；不重写/截断/删除旧行。锁内先 `_read_log_unlocked` 全量校验现有账，损坏（含 0 字节空文件、末行未换行/截断、空行、非对象、非 UTF-8、未知字段、链断、序号不连续、重复 event_id）→ `EventLogError`，拒绝写入，原文件字节不变。
- **缺文件 vs 空文件**：`events.jsonl` 不存在 → `load_events` 返回 `[]`（合法空账，投影初始态）；存在但 0 字节 → 按截断损坏 `corrupt_log`（fail-closed）。
- **并发锁**：模块级 `threading.RLock`（`_LOCK`）+ 跨进程文件锁 `<engagement_dir>/events.lock`（Windows `msvcrt.locking` 循环重试 / 其它平台 `fcntl.flock`，与 `v2/portal/store.py` 同写法）；`_ledger_lock(lock_path)` 同线程按路径计深度可重入。`append_event` 在锁内完成「读全量校验 → 语义校验 → 计算哈希 → append」；`load_events` / `project_engagement` 也持同锁读。
- **事件类型/语义**：
  - `signoff.recorded`：必填 `scope ∈ {phase,ac,go_live,handover}`、`target` 非空 str、`decision ∈ {approved,rejected}`；可选 `actor_email`（非空 str）/`comment`(str)/`evidence_ref`(str)；未知字段拒绝。仅 `scope=="phase" && decision=="approved"` 推进：`target` 必须等于 `INTERNAL_PHASES` 当前段的下一个 key，否则 `phase_out_of_order`（跳过/回退/重复当前段/已到 phase4 再推进都算）；`scope=="phase" && decision=="rejected"` 记录签认不推进但 target 仍须合法 phase key；`ac`/`go_live`/`handover` 只记录不改阶段。
  - `evidence.recorded`：必填 `evidence_id`（安全 id `^[A-Za-z0-9_-]{1,128}$`）、`ac_ids`（非空 list[str]、元素非空、去重保序）、`kind`（非空）、`ref`（非空）；可选 `sha256` str、`visibility ∈ {internal,client}` 缺省 `internal`；未知字段拒绝；重复 `evidence_id`（无论是否已 invalidated）→ `duplicate_evidence`。
  - `evidence.invalidated`：字段恰为 `evidence_id`、`reason`、`invalidated_by`（均非空 str）；未知 id → `unknown_evidence`，重复失效 → `already_invalidated`；投影标记 `valid=false` 并保留记录。
  - 未知 `event_type` → `unknown_event_type`；payload 非 dict → `invalid_payload`；规范化 payload 超 `MAX_PAYLOAD_BYTES`（64 KiB）→ `payload_too_large`；均不写入。
- **投影 `project_events(engagement_id, events)`**（纯函数）：先 `_validate_events` 全量校验（不信任外部 list），再输出 `engagement_id`、`source="event_log"`、`internal_phase`（lifecycle 项副本）、`customer_step`（映射 phase0/phase1→requirements、phase2→poc、phase3→privatization、phase4→handover）、`phase_index`、`evidence`（每条含 `evidence_id/ac_ids/kind/ref/sha256/visibility/valid/recorded_sequence/invalidated_by/invalidated_at/invalidation_reason`）、`evidence_count`、`valid_evidence_count`、`signoff_count`、`last_sequence`、`last_hash`（空账为 64 个 0）。`project_engagement = load_events + project_events`（只读，不改日志文件）。`verify_events(events, engagement_id=None) -> bool` 对列表做完整校验，合法 True 否则 False。
- **静态 import**：仅标准库 `__future__/contextlib/hashlib/json/os/re/threading/uuid/datetime/pathlib/typing`（+ `msvcrt`/`fcntl` 按平台）与相对导入 `.lifecycle`、`.store`；无第三方；不导入 portal / api / 前端。

### 2.2 新测试 `tests/unit/test_fde_events.py`（93 条）
覆盖：
- A. 基础：`event_log_path` 安全规则 7 种坏 id；首条 seq1/prev zeros/64hex hash 重算一致/event_id 唯一/确定 occurred_at/磁盘单行 UTF-8 `\n`；第二三事件 prev 链/hash/唯一 id；UTF-8 中文落盘无 `\u` 转义；缺省 occurred_at 为 UTC ISO；自定义 actor 与非法 actor；非法 occurred_at。
- B. 阶段：空账投影 phase0/requirements/source=event_log/last_hash=zeros；phase1/2/3/4 逐段推进与客户步映射（参数化）；全链走完 + rejected 不推进 + phase4 再推进 out_of_order；rejected 未知 target 拒绝；approved 跳过/未知 target 5 种参数化 + 推进后回退 + 重复进入 → `phase_out_of_order` 且日志字节不变；非法 signoff payload 11 种 → 不写；ac/go_live/handover 只记录不改 phase；不改 `engagement.json` 字节与 `Engagement.stage`。
- C. 证据：默认 internal / client 可选 / `ac_ids` 去重保序 / 投影条目全字段；非法 evidence payload 13 种拒绝；重复 evidence_id 拒绝（含失效后再 recorded 仍拒绝）；invalidated 后 `valid=false` 保留记录、`valid_evidence_count` 下降、`evidence_count` 不变、`invalidated_by/at/reason` 正确、事件仍 3 条；重复失效/未知 id/非法 payload 拒绝且日志不变；未知 event_type 不写；超长 payload `payload_too_large` 不写。
- D. 篡改/损坏：改 payload/event_id/prev_hash/hash/sequence/actor/occurred_at/engagement_id/event_type/加字段/删字段/坏 event_id 格式/重复 event_id（参数化 13 种）→ `load_events` 抛 `EventLogError`；`verify_events` False、`project_events`/`project_engagement` 拒绝篡改/乱序；删中间行/删首行/交换两行/追加假行/截断末行（无换行）/坏 JSON/空行/非对象/非 UTF-8/0 字节空文件/重复 JSON 键 → `EventLogError`；损坏后 `append_event` 拒绝且原文件字节不变（两种情况）；坏 JSON 后 append 拒绝且字节不变。
- E. Engagement：不存在 → `append_event` `EventError("not_found")` 且不建目录、`load_events`/`project_engagement` `EventLogError("not_found")` 且不建目录；7 种路径穿越/非法 id 拒绝且磁盘无任何变化；已有 e1 的 `engagement.json`/evidence 文件字节不变且只多 `events.jsonl`+`events.lock`；e1/e2 日志互不影响。
- F. 并发：20 线程 `Barrier` 同时 append 20 个不同 evidence → 无异常、seq 1..20 连续、prev 链完整、event_id/evidence_id 各 20 个唯一、`verify_events` True、投影 `evidence_count=20`/`last_sequence=20`/`last_hash` 一致、文件 20 行每行可解析；`events.lock` 存在；同线程锁可重入嵌套。
- G. 确定性投影/静态：重复 `project_events` 相等、`project_engagement == project_events(load)`、JSON 序列化往返一致、日志文件字节与 mtime 不变、返回副本隔离；无 data_dir 的空列表初始投影；非 list/坏 engagement_id 拒绝；`__all__`/继承关系/import 白名单/不导入 portal-api；错误对象带 `code`。

### 2.3 新测试与修复前会红的理由
新文件均为新增，无"修前"版本可回退；按 TDD 口径说明：
- 若去掉 `ac_ids` / `scope` 等必填校验 → 对应 `pytest.raises(EventError)` 红（实测阴性对照 NC1/NC2 见 §3.5）。
- 若哈希链/字段集合校验缺失 → `test_tamper_detected*`、`test_second_third_event_chain*` 红（NC3 实测）。
- 若阶段顺序校验缺失（允许跳过/重复/回退）→ `test_phase_approved_out_of_order_rejected_and_log_unchanged` 等参数化和重复/回退用例红（反向验证实测 8 failed 见 §3.4）。
- 若 `append_event` 遇损坏日志不拒绝或改写字节 → `test_corrupt_log_blocks_append_and_bytes_unchanged` 红（NC4 实测）。
- 若并发锁缺失 → 20 线程并发测试出现重复 sequence/链断/半行（`test_concurrent_appends_keep_chain_intact` 红）。
- 若 invalidated 删除记录而非标记 → `evidence_count`/保留记录断言红。

### 2.4 阴性对照（契约校验类改动）
见 §3.5：删 `ac_ids` / 删 `scope` 必填字段 → 变红；篡改 payload 后 `load_events` 红、篡改后 `append_event` 拒绝且字节不变；原例正例绿。

## 3. 我亲跑过的命令与真实输出（Git Bash 逐条单跑）

### 3.1 判据 1：新事件账/投影测试
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_events.py -q -p no:cacheprovider
........................................................................ [ 77%]
.....................                                                    [100%]
93 passed in 2.45s
```

### 3.2 判据 2：FDE 既有回归
```
$ .venv/Scripts/python.exe -m pytest tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py tests/unit/test_fde_index_review.py -q -p no:cacheprovider
........................................................................ [ 51%]
....................................................................     [100%]
140 passed in 1.30s
```

### 3.3 判据 3：边界与卫生
```
$ git status --porcelain -uall
?? .handoff/inbox/TASK-093.md
?? docs/fde-event-ledger-kernel.md
?? fde-portal/review-receipts/receipts.jsonl
?? fde-ui/review-receipts/receipts.jsonl
?? tests/unit/test_fde_events.py
?? v2/fde/events.py
```
（本回执 `.handoff/outbox/RESULT-093.md` 写入后会多一行 `?? .handoff/outbox/RESULT-093.md`；`git diff --stat` 为空——无 tracked 文件改动；`review-receipts` 两行仍在且未动。）

### 3.4 反向验证（临时禁用阶段顺序校验 → 变红 → 恢复 → 变绿）
```
$ .venv/Scripts/python.exe -X utf8 -c "...（内联：把 events.py 中 phase_out_of_order 的 raise 替换为 pass → 跑 pytest → finally 恢复原字节并核对 sha256 → 再跑 pytest）..."
变红(禁用 phase_out_of_order): 1 | 8 failed, 85 passed in 3.04s
恢复一致 sha: True
恢复后变绿: 0 | 93 passed in 2.38s
```

### 3.5 阴性对照（删必填字段 / 篡改用例，仓外临时 data_dir 跑完自删）
```
$ .venv/Scripts/python.exe -X utf8 -c "...（内联：seed Engagement e1 → 删 ac_ids / 删 scope 调 append_event → 篡改 payload 后 load_events → 篡改后 append_event → 空账投影 → rmtree）..."
NC1_del_ac_ids 红: invalid_payload | evidence.recorded 缺少必填字段
NC2_del_scope 红: invalid_payload | signoff.recorded 缺少必填字段
NC3_tamper_load 红: corrupt_log | 第 1 条事件哈希不匹配
NC4_tamper_append 拒绝且字节不变: corrupt_log | bytes_unchanged= True
正例绿: 空账投影= phase0
tmp removed: True
```

> 判据命令在 Git Bash 下以等价 `.venv/Scripts/python.exe -m pytest ...` 执行（TASK §3 的 PowerShell 等价写法见任务卡）。未遇到权限闸拦截 pytest 的情况。

## 4. 逐条对照验收判据

| # | 判据 | 我的结果 | 证据 |
|---|---|---|---|
| 1 | 新事件账/投影测试全绿 | 通过 | `93 passed in 2.45s`（§3.1） |
| 2 | FDE 既有回归全绿 | 通过 | `140 passed in 1.30s`（§3.2，含 lifecycle/api/models/index_review） |
| 3 | 边界与卫生：仅 Boundary 文件 + 既有未跟踪 receipts | 通过 | §3.3 仅 3 个新增 Boundary 业务文件 + inbox TASK-093 + 既有 receipts；`git diff --stat` 为空 |

## 5. 设计边界 / 遗留 / 不确定

- **独立内核**：未接入旧 `stage`（`models.Engagement.stage` 未改）、`store.py`/`models.py`/Portal/API/前端未改；不迁移旧数据；不写 Portal 审计、不触发快照/发布。
- **哈希链不能防整文件回滚/整行截尾**：删除末尾整行且剩余链自洽，或整文件换成更早的合法版本，链本身无法发现；后续需外部锚定（把 `last_hash` 写入受保护的检查点/审计/另一存储）。已在文档 §7 写明。
- **空文件口径**：`events.jsonl` 存在但 0 字节视为被截断 → `corrupt_log`（`load_events` 抛错、`append_event` 拒写）；仅「文件缺失」是合法空账。这一点是实跑中收紧的（TASK 要求尾行截断/损坏 fail-closed）。
- **`not_found` 的异常类**：`append_event` 抛 `EventError("not_found")`（契约要求），`load_events`/`project_engagement` 抛 `EventLogError("not_found")`；因 `EventError` 是 `EventLogError` 子类，二者兼容。
- **`ac_ids` 接受 tuple 也接受 list**（写入前统一存为 list）；`sha256` 只校验 str、不强制 64hex（TASK 只要求 str 可选）。
- **阶段回退/跳段未设计**：只有获批的下一段；回退需后续新事件类型。
- **非 phase 签认无语义解析**：`ac`/`go_live`/`handover` 只计入 `signoff_count`，不改阶段/证据。
- **未知字段严格拒绝**：事件记录、三类 payload 均不允许额外字段（TASK 要求「未知字段 → EventLogError / 未知字段拒绝」的口径）。
- **工具副产品**：pytest `__pycache__/`、仓外 `%TEMP%` 临时目录（自删）；未 commit/push，未读/改 review-receipts，未改 settings，未联网，未调其它 agent。

## 6. 建议下一步（给大脑，不在本单执行）

- 迁移单：先把旧 `Engagement.stage` / approvals / evidence 折算成基线事件或保留只读兼容（详见 `docs/fde-event-ledger-kernel.md` §8）。
- 检查点/锚定：把 `last_hash` + `last_sequence` 写入受保护的外部检查点，弥补整文件回滚/整行截尾盲区。
- 读路径切换前：Portal/API 同时输出 `event_log` 与 `legacy_stage_mapping` 两份投影做对照验收。
- 如需支持阶段回退/AC/GoLive 语义，另立单定义新事件类型与投影消费规则。

## 7. 下次接着做什么

- 做到哪了：TASK-093 三个 Boundary 业务文件全部完成并自测通过（`v2/fde/events.py`、`tests/unit/test_fde_events.py`、`docs/fde-event-ledger-kernel.md`、本回执）。
- 下一步第一件事：等大脑验收（手不 commit/push、不改 TASK 状态）；若被打回，按回执意见只改 Boundary 内文件并重跑 §3 三条判据。
- 要绕开的坑：① Git Bash 内联 `-c` 带 `#` 注释会被权限校验拦，内联脚本别写 `#` 注释；② 打印中文加 `-X utf8` 否则 GBK 乱码；③ 本机权限白名单无 `Edit`，改已存在文件用 `Write` 整份重写或按 `_Capability_` 用一次内联精确替换并核对；④ 不要读/改 `review-receipts/` 与 `settings.json`。
