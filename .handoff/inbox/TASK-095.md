# TASK-095　事件账只读对账与迁移预检（阶段 / 证据）

| 项 | 值 |
|---|---|
| 发起（大脑） | DSH / lead |
| 日期 | 2026-12-17 |
| 执行（手） | Claude Code：`cc 10`（词元 Claude 20x 专线 Opus 5.5） |
| 项目路径 | `G:\Agentwork_v2` |
| 状态 | 已完成（2026-12-17 脑验收：对账测试 36 passed；FDE 回归 137 passed） |
| **_Boundary:**（只许动） | `v2/fde/event_reconcile.py`（新增）、`scripts/fde_event_reconcile.py`（新增）、`tests/unit/test_fde_event_reconcile.py`（新增）、`docs/fde-event-ledger-kernel.md`、`.handoff/outbox/RESULT-095.md` |
| **_Capability:**（只许用） | 读文件、写 Boundary 内文件、`.venv/Scripts/python.exe -m pytest`、运行新脚本；允许 `.venv/Scripts/python.exe` 一次内联脚本做唯一命中精确替换并核对 diff（长脚本放仓外临时目录、跑完自删并申报）；不得 commit/push、不得联网、不得改 settings、不得调其它 agent |
| **_Depends:_**（依赖） | 当前 HEAD `7641de8`；TASK-093 事件账内核 + TASK-094 FDE API 事件投影已验收 |
| **_Commit:_**（对应提交） | c698b91 |

## 1. 目标

在做 Portal 写入事件账之前，先提供**只读对账/迁移预检**：比较一个 Engagement 的旧域对象（`Engagement.stage`、`evidence/*.json`）与事件账投影（`events.py`），明确列出：
- 事件账是否存在；
- 旧 stage 映射 vs 事件投影阶段是否一致；
- 旧 Evidence 与事件账投影的 `only_in_legacy` / `only_in_events` / 字段不匹配；
- 损坏的旧 Evidence 文件（不崩、列 `legacy_errors`）；
输出稳定 JSON 报告与 CLI，供后续迁移/接 Portal 写入前人工确认。**本单绝不写入/迁移/修复任何文件**；无事件账时不创建 events.jsonl/events.lock。

## 1.5 基线（先跑并贴入回执）

```powershell
Set-Location 'G:\Agentwork_v2'
git rev-parse --show-toplevel
.venv/Scripts/python.exe -V
git status --porcelain -uall
```

HEAD `7641de8`；未跟踪 review-receipts 不读不改不提交。

## 2. 契约

只新增/改 Boundary；不改 `events.py`/`store.py`/`models.py`/API/Portal/前端/旧测试；纯标准库。

### A. `v2/fde/event_reconcile.py`

1. 异常 `EventReconcileError(Exception)`（列出参数/给清晰消息，不在错误中吐敏感内容）；导出 `__all__`。
2. `scan_legacy_evidence(data_dir, engagement_id) -> tuple[dict[str, dict], list[dict]]` 或等价内部 helper：
   - 先 `fde_store.load_engagement` 校验 Engagement 存在/合法（不存在/非法→ `EventReconcileError("not_found", ...)` 或清晰异常；测试固定）；目录 `<data_dir>/fde/engagements/<eid>/evidence/*.json`（不存在目录→空）；
   - 每个 `*.json`：读 JSON 并尽量按 `Evidence`/等价校验（`evidence_id`/`ac_ids`/`kind`/`ref`/`sha256`/`visibility`/`invalidated_by`；旧数据缺 `visibility` 默认 internal）；若坏 JSON/非对象/字段非法/文件名与 evidence_id 不一致 → 收集到 `legacy_errors`（每项 `{"file": <相对或文件名>, "error": <简短类别>}`），不抛、不崩；合法项归一为：
     `{"ac_ids":[...], "kind", "ref", "sha256", "visibility", "valid": not bool(invalidated_by), "invalidated_by": str}`；按 evidence_id 索引（重复 id 文件可进 errors 或最后覆盖？写清，测试固定；建议重复→legacy_errors）。
   - 不修改文件；不调用 save/write。
3. `reconcile_engagement(data_dir, engagement_id) -> dict`（只读）：
   - 校验 Engagement 并读取旧 stage；
   - 事件日志路径 `events.event_log_path(data_dir,eid)`：
       * 文件不存在 → `event_log_present=False`, `events=[]`；**不要调用 `events.load_events`**（避免创建 events.lock）；`event_projection=None`；`phase_comparable=False`；`phase_mismatch=None`；
       * 文件存在 → `events.load_events(data_dir,eid)`（完整校验；0 字节/损坏/篡改抛 `EventLogError` 原样上抛，不吞、不 fallback）；`event_projection=events.project_events(eid, events)`；`phase_comparable=True`；
   - 旧阶段映射用 `lifecycle_for(engagement.stage)`，取 `legacy_phase_key = internal_phase.key`；事件阶段取 `event_projection["internal_phase"]["key"]`；`phase_mismatch = (legacy != event)`（无事件时 None）；
   - 证据比较：
       * legacy evidence dict vs event projection `evidence` dict；
       * `only_in_legacy = sorted(legacy_ids - event_ids)`、`only_in_events = sorted(event_ids - legacy_ids)`；
       * 对共有 id 比较 `ac_ids`（list 顺序一致）、`kind`、`ref`、`sha256`、`visibility`、`valid`；`invalidated_by` 可比较（若两者都有 invalidated_by；若 legacy invalidated_by 空 vs event invalidated_by 空一致；若 invalidated event 记录 invalidated_by 与旧 invalidated_by 相同则一致；规则写清并测试）；有差异 → `field_mismatches[evidence_id] = sorted(差异字段名)`；无差异不出现；
   - 输出（JSON 可序列化）：
     ```
     {
       "engagement_id": eid,
       "event_log_present": bool,
       "event_count": int,
       "legacy_stage": "...",
       "legacy_phase": "phaseN"/None, "event_phase": "phaseN"/None,
       "phase_comparable": bool, "phase_mismatch": bool|None,
       "legacy_evidence_count": int, "event_evidence_count": int,
       "only_in_legacy": [...], "only_in_events": [...],
       "field_mismatches": {...}, "legacy_errors": [{"file","error"}...],
       "status": "no_event_log" | "consistent" | "mismatch",
       "clean": bool,
       "migration_required": bool,
       "summary": {"only_in_legacy": n, "only_in_events": n, "field_mismatches": n, "legacy_errors": n}
     }
     ```
     `status/clean` 规则：无事件日志→`no_event_log`, clean False, migration_required True；有日志且无 legacy_errors、无 phase_mismatch、无 only_* 无 field_mismatches→`consistent`, clean True, migration_required False；否则 `mismatch`, clean False, migration_required True。无事件日志但无旧证据/旧阶段是否 clean？固定 `no_event_log` clean False（仍建议迁移）——测试固定。
   - 不写任何文件（含不创建 lock/log/report）；重复调用同输入结果一致。
4. 导出 `scan_legacy_evidence`（可选但最好）、`reconcile_engagement`、`EventReconcileError`。

### B. CLI `scripts/fde_event_reconcile.py`

5. `--data-dir <dir>`（默认 `<repo>/var`）、`--engagement <eid>`（必填）、`--json`、`--strict`。
   - 调 `reconcile_engagement`；`--json` 输出报告 JSON；否则中文短摘要（状态/阶段/only_*/field_mismatches/legacy_errors 计数，不打印敏感正文）。
   - 正常调用 exit 0；`--strict` 且 `not report["clean"]` → exit 1；输入/坏日志错误 → stderr 简短、exit 2 无 traceback。
   - 不写任何文件/不联网/不连 DB；`--help`。

### C. 文档更新 `docs/fde-event-ledger-kernel.md`

6. 增补“只读对账/迁移预检”一节：用途、比较字段/status 规则、CLI 用法（`--strict`）、只读边界（无事件日志不创建 lock、不改旧数据）、与后续迁移/Portal 写入的关系；保留原边界说明，不重写全文。

### D. 新测试 `tests/unit/test_fde_event_reconcile.py`

7. 覆盖：
   - seed Engagement e1 + legacy evidence（`fde_store.save_evidence` 或等价）无事件日志 → `no_event_log`, clean False, only_in_legacy 全列、event_log_present false、不创建 `events.jsonl`/`events.lock`（断言文件集合/字节前后不变）；
   - 建立合法事件账并匹配旧数据：例如 legacy stage discovery→phase1，事件 append phase1 signoff；legacy evidence ev-1 internal recorded，ev-2 invalidated（recorded + invalidated）→ `consistent`, clean True, phase_mismatch false, only_in_* 空, mismatches 空；`event_projection` 可访问或不返回但 phase/evidence 一致；
   - 差异：phase mismatch（legacy discovery vs events advance phase2）；only_in_legacy（多一条旧证据）；only_in_events（多一条事件证据）；field mismatch（改旧 visibility/ac_ids/kind/ref/sha256/valid/invalidated_by 中至少几种）；`legacy_errors`（写坏 JSON/非法 Evidence/文件名不匹配/重复 id，能收集且不崩）；`migration_required`/status 对应；
   - 损坏事件日志：写非法行/篡改/0 字节 → `EventLogError` 上抛，不返回假 consistent、不改文件；
   - 未知 engagement/路径穿越 → EventReconcileError/合理错误、不建目录；
   - 只读：操作前后目录文件集合/核心文件字节不变（有事件账时可能已有 events.lock；no-log 时不创建）；重复结果 deterministic；报告 JSON 可序列化；
   - CLI：fixture/temp data_dir `main([...])` 或 subprocess 正常 exit0/JSON 可解析；`--strict` 对 clean True exit0、no_event_log/mismatch exit1；坏 engagement/坏日志 exit2 无 traceback；`--help`；静态无 DB/网络/subprocess（脚本只 argparse/json/path；模块标准库）。
8. 旧测试全绿；不改旧断言。

## 3. 验收判据（PowerShell 单条可复制；被权限闸拦时用等价 `.venv/Scripts/python.exe -m pytest` 并说明）

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 新对账测试 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_event_reconcile.py -q -p no:cacheprovider` | 全绿 |
| 2 | 事件账/FDE 回归 | `Set-Location 'G:\Agentwork_v2'; & '.\.venv\Scripts\python.exe' -m pytest tests/unit/test_fde_events.py tests/unit/test_fde_lifecycle.py tests/unit/test_fde_api.py tests/unit/test_fde_models.py -q -p no:cacheprovider` | 全绿 |
| 3 | 边界与卫生 | `Set-Location 'G:\Agentwork_v2'; git status --porcelain -uall` | 仅 Boundary 文件 + 既有未跟踪 receipts |

## 4. 禁区

- 不 commit/push；不联网；不改 settings；不调其它 agent；不读/改/提交 review-receipts。
- 不修改/迁移/修复旧 Evidence/Engagement/事件账；不自动追加缺失事件、不改 events.py/旧 store/API/Portal/前端；不吞事件日志损坏；不写任何文件（报告 stdout 仅）；不写 raw token/OTP/key。

## 5. 回滚

删除新增模块/脚本/测试与回执，回退文档到 `7641de8`；无数据影响。

## 6. 回执要求

写 `.handoff/outbox/RESULT-095.md`：探针/基线、新增文件+关键比较/status 规则、§3 命令真实输出、新测试与修复前会红理由、只读/遗留边界、下次第一件事。禁止写 raw token/OTP/key。
