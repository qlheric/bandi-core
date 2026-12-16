# FDE 事件账内核（D-002 / D-039）设计说明

> 文件：`v2/fde/events.py` · 测试：`tests/unit/test_fde_events.py` · TASK-093
> 状态：**独立内核**（尚未接入旧 `stage` / Portal / API / 前端；未做旧数据迁移）

## 1. 意图（D-002 / D-039）

为后续彻底替代写死的 `Engagement.stage` 字段打地基：

- **D-002（阶段由签认事件推导）**：内部五段（`phase0`～`phase4`）的推进不再依赖手改字段，
  而是「追加一条 phase 签认事件 → 投影确定推出当前段与客户步」。阶段只前进，不能回退。
- **D-039（证据只追加、不删除只失效）**：证据先 `recorded`，过时/错误时追加 `invalidated`
  事件标记失效，原记录保留在账本里供追溯；同一 `evidence_id` 不允许重复登记。

本单只交付**内核**（事件账 + 只读投影），不改 `models.py` / `store.py` / Portal / API / 前端，
不迁移旧数据；旧 `stage` 仍走 TASK-089 的 `legacy_stage_mapping` 兼容投影。

## 2. 文件路径与行结构

- 路径：`<data_dir>/fde/engagements/<engagement_id>/events.jsonl`
  （`event_log_path()` 复用 `fde_store.engagement_dir` 的安全 id 规则：空值 / `/` / `\` / `..` 一律拒绝）。
- 每条事件一行 UTF-8 JSON（`sort_keys=True, ensure_ascii=False, separators=(",", ":")`, `allow_nan=False`），
  行尾统一 `\n`（`open(..., "a", encoding="utf-8", newline="\n")`）。
- 每行字段（固定 9 个，多一个少一个都判损坏）：

| 字段 | 说明 |
|---|---|
| `sequence` | 从 1 连续递增的整数 |
| `event_id` | `evt_` + uuid4 hex，全局唯一 |
| `engagement_id` | 归属 Engagement（必须与目录 id 一致） |
| `event_type` | `signoff.recorded` / `evidence.recorded` / `evidence.invalidated` |
| `actor` | 非空字符串，默认 `fde@local` |
| `occurred_at` | 可被 `datetime.fromisoformat` 解析的 ISO 时间；缺省 UTC `isoformat()`，可传确定值冻结测试 |
| `payload` | JSON 对象（dict），只存结构化引用/标识，不写敏感正文 |
| `prev_hash` | 上一条事件的 `hash`；第一条为 64 个 `"0"` |
| `hash` | `sha256(canonical_json(record_without_hash))` 的 64 位 hex |

## 3. 哈希链与 append-only

- `hash = sha256(canonical_json(去掉 hash 字段后的整条记录))`：`sort_keys=True`、`ensure_ascii=False`、
  `separators=(",", ":")`、`allow_nan=False`。改任何一个字段（payload / event_id / actor / occurred_at /
  sequence / event_type / engagement_id / prev_hash）都会让 `hash` 失配。
- `verify` 逐条重算 `hash`、核对 `prev_hash` 链、`sequence == 下标`、`event_id` 唯一且格式合法、
  `engagement_id` 一致、`occurred_at` 可解析、payload 语义合法。任一不满足 → `EventLogError`（fail-closed）。
- **只追加**：`append_event` 只做 `open("a")` + `write` + `flush` + `fsync`；**绝不重写/截断/删除旧行**。
- **损坏日志拒绝写入**：`append_event` 在锁内先全量读校验现有账，发现损坏（坏 JSON、空行、非对象、
  末行未换行/被截断、空文件、未知字段、重复键、链断、序号不连续、重复 event_id、非法 payload 等）
  直接抛 `EventLogError`，不覆盖、不修复、原文件字节不变。
- **缺文件 = 空账**：合法 Engagement 尚无 `events.jsonl` → `load_events` 返回 `[]`、投影为初始态；
  但 `events.jsonl` 存在且为 0 字节按「被截断」判损坏。

## 4. 并发锁

- 模块级 `threading.RLock`（`_LOCK`）+ 跨进程文件锁 `<engagement_dir>/events.lock`
  （标准库：Windows `msvcrt.locking` / 其它平台 `fcntl.flock`，与 `v2/portal/store.py` 审计锁同写法）。
- `_ledger_lock(lock_path)`：先取进程内 `_LOCK`，再取文件锁；同线程可重入（按锁路径计深度）。
- `append_event` 在锁内完成「读全量校验 → 语义校验 → 计算哈希 → append」，所以多线程/多进程并发追加
  不会产生交错半行、重复 `sequence` 或断链；`load_events` / `project_engagement` 也持同一把锁读，
  避免读到写入中的半行。

## 5. 事件类型与校验

公共 API：
- `event_log_path(data_dir, engagement_id) -> Path`
- `append_event(data_dir, engagement_id, event_type, payload, *, actor="fde@local", occurred_at=None) -> dict`
- `load_events(data_dir, engagement_id) -> list[dict]`
- `verify_events(events, engagement_id=None) -> bool`
- `project_events(engagement_id, events) -> dict`（纯函数）
- `project_engagement(data_dir, engagement_id) -> dict`（= `load_events` + `project_events`）
- 错误类：`EventLogError(code, message)`；`EventError(EventLogError)`（事件/语义/写入校验失败）。
  常用 `code`：`not_found`、`corrupt_log`、`unknown_event_type`、`invalid_payload`、`phase_out_of_order`、
  `duplicate_evidence`、`unknown_evidence`、`already_invalidated`、`payload_too_large`、`invalid_actor`、
  `invalid_occurred_at`、`invalid_engagement_id`、`io_error`。

### 5.1 `signoff.recorded`

- 必填：`scope` ∈ `{phase, ac, go_live, handover}`、`target` 非空 str、`decision` ∈ `{approved, rejected}`。
- 可选：`actor_email` 非空 str、`comment` str、`evidence_ref` str；未知字段拒绝。
- **仅 `scope=="phase"` 且 `decision=="approved"` 推进阶段**：`target` 必须等于当前内部段的下一个 key
  （`INTERNAL_PHASES` 顺序）；跳过 / 回退 / 重复当前段 / 已到 `phase4` 再推进 → `EventError("phase_out_of_order")`，
  不写入。阶段只前进，本单不支持回退事件。
- `scope=="phase"` 且 `decision=="rejected"`：记录签认历史，不推进；`target` 仍须是合法 phase key。
- `ac` / `go_live` / `handover` 签认只记录（计入 `signoff_count`），不改阶段。

### 5.2 `evidence.recorded`

- 必填：`evidence_id`（安全 id：`[A-Za-z0-9_-]{1,128}`）、`ac_ids`（非空 list[str]，元素非空，去重保序）、
  `kind`（非空）、`ref`（非空）。
- 可选：`sha256` str（缺省 `""`）、`visibility` ∈ `{internal, client}`（缺省 `internal`）；未知字段拒绝。
- 重复 `evidence_id`（无论是否已 invalidated）→ `EventError("duplicate_evidence")`。

### 5.3 `evidence.invalidated`

- 必填且恰好这三个字段：`evidence_id`、`reason`、`invalidated_by`（均非空 str）。
- `evidence_id` 必须已 `recorded` 且仍有效；重复失效 → `already_invalidated`，未知 → `unknown_evidence`。
- 只把投影中该证据标记 `valid=false`，保留原记录（`kind/ref/sha256/visibility/recorded_sequence` 不变）。
- 单个 payload 规范化 JSON 超过 `MAX_PAYLOAD_BYTES`（64 KiB）→ `payload_too_large`。
- 未知 `event_type` → `EventError("unknown_event_type")`；payload 非 dict → `invalid_payload`；均不写入。

## 6. 投影输出（`source="event_log"`）

初始：`internal_phase=phase0`、`customer_step=requirements`。映射：`phase0/phase1 → requirements`、
`phase2 → poc`、`phase3 → privatization`、`phase4 → handover`（常量见 `v2/fde/lifecycle.py`）。

```json
{
  "engagement_id": "e1",
  "source": "event_log",
  "internal_phase": {"key": "phase1", "label": "Phase 1 需求/边界", "short": "P1"},
  "customer_step": {"key": "requirements", "label": "需求拆解与边界", "short": "S1"},
  "phase_index": 1,
  "evidence": {
    "ev-1": {"evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "report", "ref": "reports/ev-1.md",
             "sha256": "", "visibility": "internal", "valid": false, "recorded_sequence": 1,
             "invalidated_by": "dba@corp", "invalidated_at": "2026-12-17T08:02:00+00:00",
             "invalidation_reason": "过期"}
  },
  "evidence_count": 1,
  "valid_evidence_count": 0,
  "signoff_count": 1,
  "last_sequence": 3,
  "last_hash": "<64hex>"
}
```

- 返回全新 dict/list，JSON 可序列化；不修改入参、不读写盘。
- `project_events` 校验事件顺序/类型/payload（不信任外部 list）；篡改/乱序抛 `EventLogError`/`EventError`。
- 证据 dict 保留被 invalidated 的条目（`valid=false`，不删除）；`evidence_count` 为总条数，
  `valid_evidence_count` 为仍有效条数。

## 7. 当前边界与限制

- **独立内核**：未接入旧 `stage`（`models.Engagement.stage` 不改）、Portal approval、API、前端；
  不改 `store.py` / `models.py`；不迁移旧数据；不写 Portal 审计、不触发客户快照/发布。
- **哈希链不能防整文件回滚 / 截尾**：若攻击者把末尾若干行整行删掉（剩余部分仍自洽）或把整份文件
  换成更早的合法版本，链本身无法发现；需要后续外部锚定（把 `last_hash` 写入受保护的检查点/审计/另一存储）。
- **旧 stage 仍走 legacy 映射**：Portal / API 现阶段仍用 `lifecycle_for(stage)`（`source="legacy_stage_mapping"`）；
  等迁移完成后才谈切换投影源。
- **阶段回退/跳段未设计**：本单只有「前进一步」的 approved 语义；回退需要新的显式事件类型与后续设计。
- **非 phase 签认无语义解析**：`ac` / `go_live` / `handover` 只记录，不改变阶段或证据状态，留给后续投影消费。

## 8. 迁移建议（后续单，不在本单执行）

1. 先读旧 `stage` / approvals / evidence 文件，生成一份 `migrate.legacy` 或首条 `signoff.recorded`
   事件作为基线（或保留旧数据只读兼容：新投影从事件账算，旧数据仍由 legacy 映射兜底）。
2. 写迁移脚本前先加检查点锚定（外部保存最新 `last_hash` + `last_sequence`），弥补整文件回滚盲区。
3. 切换读路径时，先让 Portal/API 同时输出 `event_log` 与 `legacy_stage_mapping` 两份投影做对照，
   验收一致后再下线旧 `stage` 字段的写路径。

## 9. 只读对账 / 迁移预检（TASK-095）

> 文件：`v2/fde/event_reconcile.py` · CLI：`scripts/fde_event_reconcile.py` ·
> 测试：`tests/unit/test_fde_event_reconcile.py` · 状态：只读，不改旧数据

### 9.1 用途

在 Portal 写入事件账之前，把某个 Engagement 的**旧域对象**（`Engagement.stage` 与
`evidence/*.json`）与**事件账投影**（`events.project_events`）做一次只读比较，
输出稳定 JSON 报告，供后续迁移 / 接 Portal 写入前人工确认：

- 事件账是否存在（`event_log_present` / `event_count`）；
- 旧 stage 经 `lifecycle_for(stage)` 映射的 `legacy_phase` 与事件投影 `event_phase` 是否一致；
- 旧 Evidence 与事件投影证据的 `only_in_legacy` / `only_in_events` / `field_mismatches`；
- 损坏的旧 Evidence 文件（不崩、列入 `legacy_errors`）。

**本模块/CLI 绝不写入、迁移、修复任何文件**：不创建 `events.jsonl` / `events.lock` /
报告文件，不改旧 Evidence / Engagement / 事件账；报告只返回 / 打印到 stdout。

### 9.2 行为与比较规则

- **无事件账**（`events.jsonl` 不存在）：`event_log_present=false`、`event_count=0`、
  `event_phase=null`、`phase_comparable=false`、`phase_mismatch=null`；
  **不调用 `events.load_events`**（避免创建 `events.lock`）。
- **有事件账**：`events.load_events` 完整校验（0 字节 / 损坏 / 篡改抛 `EventLogError`，
  **原样上抛**、不吞、不 fallback）；`event_projection = events.project_events(eid, events)`；
  `phase_comparable=true`、`phase_mismatch = (legacy_phase != event_phase)`。
- **阶段**：`legacy_phase = lifecycle_for(engagement.stage)["internal_phase"]["key"]`；
  `event_phase = event_projection["internal_phase"]["key"]`。
- **证据**：旧 Evidence 归一化为 `{"ac_ids", "kind", "ref", "sha256", "visibility", "valid",
  "invalidated_by"}`（旧数据缺 `visibility` 默认 `internal`；`valid = not bool(invalidated_by)`）。
  共有 evidence_id 比较 `ac_ids`（按 list 顺序）、`kind`、`ref`、`sha256`、`visibility`、`valid`、
  `invalidated_by`（比较两边原始字符串：两边都空一致；都失效且作废人相同一致）；
  差异字段名按字母排序进 `field_mismatches[evidence_id]`，无差异不出现。
- **旧 Evidence 坏文件**（不抛、不崩，收集到 `legacy_errors`，每项 `{"file": <文件名>, "error": <类别>}`）：
  `bad_json`（坏 JSON / 非 UTF-8 / 重复键）、`not_object`、`invalid_evidence`（缺字段 / 未知字段 /
  字段非法 / 空 ac_ids）、`engagement_mismatch`（`engagement_id` 不等于目标）、
  `filename_mismatch`（文件名 ≠ `<evidence_id>.json`）、`io_error`；
  重复 evidence_id（防御性分支）按文件名排序先到者保留、后者 → `duplicate_id`。
- **status / clean / migration_required**：
  - 无事件日志 → `no_event_log`、`clean=false`、`migration_required=true`
    （即使无旧证据、旧 stage 为 draft 也固定如此——仍建议迁移）；
  - 有日志且无 `legacy_errors`、无 `phase_mismatch`、无 `only_in_*`、无 `field_mismatches`
    → `consistent`、`clean=true`、`migration_required=false`；
  - 其余 → `mismatch`、`clean=false`、`migration_required=true`。
- 报告顶层字段固定为：`engagement_id`、`event_log_present`、`event_count`、`legacy_stage`、
  `legacy_phase`、`event_phase`、`phase_comparable`、`phase_mismatch`、`legacy_evidence_count`、
  `event_evidence_count`、`only_in_legacy`、`only_in_events`、`field_mismatches`、`legacy_errors`、
  `status`、`clean`、`migration_required`、`summary`（`only_in_legacy` / `only_in_events` /
  `field_mismatches` / `legacy_errors` 计数）。重复调用同输入结果一致，JSON 可序列化。

### 9.3 CLI 用法

```powershell
# 中文短摘要（默认 <repo>/var）
.venv/Scripts/python.exe scripts/fde_event_reconcile.py --engagement e1

# 机器可解析 JSON
.venv/Scripts/python.exe scripts/fde_event_reconcile.py --data-dir var --engagement e1 --json

# 预检门禁：clean=false（no_event_log 或 mismatch）时退出码 1
.venv/Scripts/python.exe scripts/fde_event_reconcile.py --data-dir var --engagement e1 --strict
```

- 参数：`--data-dir <dir>`（默认 `<repo>/var`）、`--engagement <eid>`（必填）、`--json`、`--strict`、`--help`。
- 退出码：正常 0；`--strict` 且 `clean=false` → 1；输入非法 / Engagement 不存在 / 事件账损坏 →
  stderr 简短（含错误码 `not_found` / `corrupt_log` 等）、exit 2、无 traceback。
- 摘要只打印状态/阶段/计数，不打印证据正文或敏感内容；不联网、不连数据库、不写任何文件。

### 9.4 只读边界与后续关系

- 只读：无事件账时不创建 `events.jsonl` / `events.lock`；有事件账时也不改 `events.jsonl` /
  `events.lock` 字节；不调用任何 save/write；不迁移、不修复旧 Evidence / Engagement / 事件账；
  不改 `events.py` / `store.py` / `models.py` / API / Portal / 前端。
- 后续迁移或 Portal 写入应以本报告为输入：报告 `consistent` 且 `clean=true` 才可认为旧数据与
  事件账已对齐；`no_event_log` 表示尚需迁移基线事件；`mismatch` 需人工确认 `phase_mismatch` /
  `only_in_*` / `field_mismatches` / `legacy_errors` 后再决定迁移策略。
- 本报告不是迁移本身，也不写检查点锚定；迁移仍按 §8 的步骤另行设计。
